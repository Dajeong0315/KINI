"""Authenticated outside-meal review and explicit save, using meal_record domain logic."""
from .meal_storage import items_json
from .private_nonces import server_key
import base64
from dataclasses import replace
from datetime import date, datetime
from functools import partial
import json
import os
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from flask import current_app, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt

from app.meal_record import meal_analysis as analysis_domain
from app.meal_record import meal_intake as intake

from .lg_kini_api import api, scoped, payload
from . import lg_kini_catalog_meals as catalog
from .lg_kini_ids import entity_id
from .lg_kini_repository import EntityID, obj
from .meal_reporting import kst_today

MAX_PHOTO_BYTES = 900 * 1024
MAX_ANALYSIS_BYTES = 2 * 1024 * 1024


def external_analysis_model():
    return os.getenv('OPENAI_MEAL_ANALYSIS_MODEL') or os.getenv('OPENAI_RECOMMENDATION_MODEL', '')


def external_analysis_enabled(*, catalog_only=False):
    mode = os.getenv('KINI_B_AI_MODE')
    local_catalog = (catalog_only and mode == 'rules-only'
                     and os.getenv('KINI_LOCAL_MEAL_CATALOG_AI') == '1'
                     and os.getenv('KINI_DB_CONTRACT') == 'lg_kini_v2'
                     and os.getenv('KINI_OPENAI_BUDGET_MODE', 'limited') == 'limited'
                     and bool(os.getenv('OPENAI_MEAL_ANALYSIS_MODEL', '').strip()))
    return (os.getenv('KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED') == '1'
            and os.getenv('KINI_B_EXTERNAL_APPROVED') == '1'
            and (mode == 'real' or local_catalog)
            and bool(os.getenv('OPENAI_API_KEY', '').strip()))


class Context(BaseModel):
    model_config = ConfigDict(extra='forbid')
    household_id: EntityID | None = None
    meal_date: date
    meal_slot: Literal['breakfast','lunch','dinner']
    participant_ids: list[EntityID] = Field(min_length=1,max_length=8)


class AnalysisInput(Context):
    text: str | None = Field(default=None,max_length=1000)
    photo_base64: str | None = Field(default=None,max_length=1250000)
    analysis_consent: StrictBool = False


class Portion(BaseModel):
    model_config = ConfigDict(extra='forbid')
    member_id: EntityID
    quantity: StrictFloat | StrictInt = Field(gt=0,le=100)
    quantity_type: Literal['servings','ratio'] = 'servings'
    ratio_basis: Literal['one_serving','whole_dish'] | None = None
    total_servings: StrictFloat | StrictInt | None = Field(default=None,gt=0,le=100)


class SaveInput(Context):
    request_id: UUID
    menu_name: str = Field(min_length=1,max_length=160)
    input_method: Literal['text','photo'] = 'text'
    confirmed: StrictBool
    portions: list[Portion] = Field(min_length=1,max_length=8)
    analysis_token: str | None = Field(default=None,max_length=16000)


def selected_profiles(repo, body):
    ids = [str(i) for i in body.participant_ids]
    if len(ids) != len(set(ids)) or body.meal_date > kst_today():
        raise ValueError()
    if body.household_id is not None and str(body.household_id) != repo.account_id:
        raise PermissionError()
    # Check ownership before preparing a photo, reserving a budget, or calling AI.
    return repo.members(ids)


def new_draft(repo, body, profiles):
    return intake.start_intake({'household_id':repo.account_id,'meal_date':str(body.meal_date),
        'meal_slot':body.meal_slot}, sorted(str(i) for i in body.participant_ids),
        allowed_member_ids=[p['id'] for p in profiles], mode='eating_out')


def ticket_signer():
    key = os.getenv('KINI_SESSION_SECRET','')
    if len(key) < 32:
        raise RuntimeError('Protected session signing secret required')
    # A review ticket must never be accepted as an authentication bearer.
    return URLSafeTimedSerializer(key,salt='kini-external-meal-review-v1')


class BudgetedMealAnalyzer(analysis_domain.HttpOpenAIMealAnalyzer):
    @property
    def model(self):
        return external_analysis_model()

    def analyze(self, data, meal_input):
        from .ai.call_budget import reserve
        from .ai.openai_client import OpenAIClientError
        if not external_analysis_enabled():
            raise analysis_domain.MealAnalysisError('config')
        # Count base64 and instruction/schema overhead; unknown model prices fail closed.
        wire_size = len(json.dumps(data,ensure_ascii=False).encode()) + 32000
        if meal_input.has_image:
            wire_size += ((len(meal_input.image_bytes)+2)//3)*4
        try:
            reserve(wire_size,4000,self.model)
        except OpenAIClientError:
            raise analysis_domain.MealAnalysisError('config') from None
        return super().analyze(data,meal_input)


def analyzer():
    # Synthetic analyzers cannot be enabled on a production Flask app.
    injected = current_app.config.get('EXTERNAL_MEAL_TEST_ANALYZER')
    return injected if current_app.testing and injected is not None else BudgetedMealAnalyzer(timeout_seconds=10)


@api.post('/api/external-meals/analyze')
@api.post('/api/external-meals/identify')
@scoped
def analyze_external_meal(repo, account):
    if request.content_length and request.content_length > MAX_ANALYSIS_BYTES:
        return jsonify(error='사진 입력은 2MB 이하로 보내 주세요.'),413
    body = AnalysisInput.model_validate(payload())
    profiles = selected_profiles(repo,body)
    if not body.analysis_consent:
        raise ValueError('분석 요청을 명시적으로 확인해 주세요.')
    image = None
    if body.photo_base64 is not None:
        try:
            image = base64.b64decode(body.photo_base64,validate=True)
        except (ValueError,TypeError):
            raise ValueError('사진 형식을 확인해 주세요.') from None
        if not image or len(image) > MAX_PHOTO_BYTES:
            return jsonify(error='사진은 900KiB 이하로 보내 주세요.'),413
    if request.path.endswith('/identify') and image is None:
        raise ValueError('사진을 선택해 주세요.')
    draft = intake.set_food_input(new_draft(repo,body,profiles),body.text,image)
    raw_profiles = [dict(row) for row in repo.db.execute(
        'SELECT id,name,allergy_status,allergies,preferences FROM kini_private.members WHERE account_id=?',
        (repo.account_id,))]
    for row in raw_profiles:
        row['allergies'], row['preferences'] = obj(row['allergies'],list), obj(row['preferences'])
    draft = intake.run_analysis(draft,[analysis_domain.HealthProfile.from_member(p) for p in raw_profiles],analyzer())
    if draft.analysis.status != 'completed':
        return jsonify(analysis=draft.analysis.to_dict(),error='분석을 완료하지 못했습니다. 직접 입력하거나 다시 요청해 주세요.'),503
    method = 'photo' if image else 'text'
    # No raw photo, free-text original, health profile, or warning identities in the ticket.
    claims = {'household_id':repo.account_id,'participant_ids':sorted(str(i) for i in body.participant_ids),
        'meal_date':str(body.meal_date),'meal_slot':body.meal_slot,'input_method':method,
        'menu_name':draft.menu_name,'analysis':{'analyzer':draft.analysis.analyzer,
            'nutrients':dict(draft.analysis.nutrients),'pending_reasons':dict(draft.analysis.pending_reasons),
            'foods':[f.__dict__ for f in draft.analysis.foods]}}
    return jsonify(menu_name=draft.menu_name,analysis_token=ticket_signer().dumps(claims),
        token_expires_in=1800,review=intake.summary(draft,{p['id']:p['name'] for p in profiles}),
        saved=False,input_method=method)


class ScopedMealStore:
    """Existing runtime connection and scope; atomic multi-member save without new tables."""
    def __init__(self,repo):
        self.repo = repo

    def lookup(self, household_id, request_key):
        if household_id != self.repo.account_id:
            raise PermissionError()
        return [dict(r) for r in self.repo.db.execute(
            'SELECT id,member_id,payload_hash,status FROM kini_private.meals WHERE account_id=? AND save_request_key=? ORDER BY member_id',
            (household_id,server_key(request_key)))] or None

    def save(self, household_id, meal_date, meal_slot, request_key, digest, rows, now):
        from psycopg import OperationalError, Error
        try:
            with self.repo.db:
                self.repo.db.execute('SELECT id FROM kini_private.accounts WHERE id=? FOR UPDATE',(household_id,)).fetchone()
                from .private_deletion import assert_not_deleted
                assert_not_deleted(self.repo,request_key)
                existing = self.lookup(household_id,request_key)
                if existing:
                    if ({entity_id(r['member_id']) for r in existing} != {r['member_id'] for r in rows}
                            or any(r['payload_hash'] != digest for r in existing)):
                        raise intake.MealSaveRejected('같은 요청 번호의 저장 내용이 달라요.')
                    return existing
                # Ownership is rechecked at the write boundary, not just during analysis.
                self.repo.members([r['member_id'] for r in rows])
                for row in rows:
                    old = self.repo.db.execute('SELECT id FROM kini_private.meals WHERE account_id=? AND member_id=? AND meal_date=? AND meal_slot=?',
                        (household_id,row['member_id'],str(meal_date),meal_slot)).fetchone()
                    if old:
                        raise intake.MealSaveRejected('이미 기록된 끼니입니다. 기존 기록을 확인해 주세요.')
                    self.repo.db.execute('''INSERT INTO kini_private.meals
                        (account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
                        VALUES (?,?,?,?,?,?::jsonb,?,?,CURRENT_TIMESTAMP)''',
                        (household_id,row['member_id'],str(meal_date),meal_slot,row['status'],
                         items_json(row['items']),server_key(request_key),digest))
                result = self.lookup(household_id,request_key)
            return result
        except OperationalError:
            raise intake.MealSaveUnknown('save_result_unknown') from None
        except Error:
            # Driver details can contain row data; keep failure messages generic.
            raise intake.MealSaveRejected('저장 권한과 식사 입력 상태를 확인해 주세요.') from None


@api.post('/api/external-meals')
@scoped
def save_external_meal(repo, account):
    body = SaveInput.model_validate(payload())
    profiles = selected_profiles(repo,body)
    draft = intake.set_menu_name(new_draft(repo,body,profiles),body.menu_name)
    draft = replace(draft,request_key=str(body.request_id),has_photo=body.input_method == 'photo')
    if body.analysis_token:
        try:
            claims = ticket_signer().loads(body.analysis_token,max_age=1800)
        except BadData:
            raise ValueError('분석 확인 시간이 만료됐거나 확인 정보가 잘못됐습니다.') from None
        context = {'household_id':repo.account_id,'participant_ids':sorted(str(i) for i in body.participant_ids),
                   'meal_date':str(body.meal_date),'meal_slot':body.meal_slot,'input_method':body.input_method}
        if any(claims.get(k) != v for k,v in context.items()):
            raise PermissionError('분석 대상 가구·날짜·구성원이 다릅니다.')
        if draft.menu_name == claims['menu_name']:
            facts = claims['analysis']
            draft = replace(draft,analysis=analysis_domain.MealAnalysis('completed',facts['analyzer'],
                foods=tuple(analysis_domain.FoodGuess(**f) for f in facts['foods']),
                nutrients=facts['nutrients'],pending_reasons=facts['pending_reasons']))
    elif body.input_method == 'photo':
        raise ValueError('사진 입력은 분석 결과를 먼저 확인해 주세요.')
    ids = [str(p.member_id) for p in body.portions]
    if len(ids) != len(set(ids)) or set(ids) != {str(i) for i in body.participant_ids}:
        raise ValueError('구성원별 섭취량을 확인해 주세요.')
    for portion in body.portions:
        draft = intake.set_member_intake(draft,str(portion.member_id),portion.quantity,
            portion.quantity_type,portion.ratio_basis,portion.total_servings)
    store = ScopedMealStore(repo)
    saved = intake.confirm_and_save(draft,store,confirmed=body.confirmed,now=datetime.now(ZoneInfo('Asia/Seoul')))
    if saved.save_state == 'unsaved':
        return jsonify(request_id=str(body.request_id),status='rejected',error=saved.save_message),409
    if saved.save_state != 'saved':
        return jsonify(request_id=str(body.request_id),status='checking',
                       recovery_url='/api/external-meals/'+str(body.request_id)),503
    return jsonify(request_id=str(body.request_id),status='saved',
        record_ids=[entity_id(r['id']) for r in saved.saved_rows],
        review=intake.summary(saved,{p['id']:p['name'] for p in profiles})),200


@api.get('/api/external-meals/<uuid:request_id>')
@scoped
def external_meal_result(repo, account, request_id):
    rows = ScopedMealStore(repo).lookup(repo.account_id,str(request_id))
    if not rows:
        return jsonify(status='not_found',request_id=str(request_id)),404
    return jsonify(status='saved',request_id=str(request_id),record_ids=[entity_id(r['id']) for r in rows])


def catalog_ai():
    if not external_analysis_enabled(catalog_only=True):
        return None
    from .ai.call_budget import reserve
    from .ai.openai_client import OpenAIBudgetExceeded, OpenAIClientError

    model = external_analysis_model()

    def reserve_request(input_bytes, output_tokens):
        try:
            reserve(input_bytes, output_tokens, model)
        except OpenAIBudgetExceeded as error:
            raise catalog.CatalogMealError("외식 AI 호출 한도에 도달했어요.", 429) from error
        except OpenAIClientError as error:
            raise catalog.CatalogMealError("외식 AI 분석을 사용할 수 없어요.", 503) from error

    return partial(catalog.ask_openai, os.environ["OPENAI_API_KEY"], model, permit=reserve_request)


@api.post("/api/external-meals/catalog/nutrition")
@scoped
def catalog_nutrition(repo, account):
    try:
        result = catalog.lookup_external_nutrition(
            repo.db, catalog.NutritionLookup.model_validate(payload()), catalog_ai(),
        )
    except catalog.CatalogMealError as error:
        return jsonify(error=str(error)), error.status
    return jsonify(result)


@api.post("/api/external-meals/catalog/identify")
@scoped
def catalog_photo(repo, account):
    try:
        result = catalog.identify_external_meal(
            request.stream.read(catalog.MAX_PHOTO_BYTES + 1), request.mimetype, catalog_ai(),
        )
    except catalog.CatalogMealError as error:
        return jsonify(error=str(error)), error.status
    return jsonify(result)


@api.post("/api/external-meals/catalog/records")
@scoped
def save_catalog_meal(repo, account):
    body = catalog.ExternalMealInput.model_validate(payload())
    try:
        with repo.db:
            result, status = catalog.save_external_meal(repo.db, repo.account_id, body)
    except catalog.CatalogMealError as error:
        return jsonify(error=str(error)), error.status
    return jsonify(result), status
