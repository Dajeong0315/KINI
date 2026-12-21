"""HTTP adapter for the LG_KINI database contract.

Opt in explicitly with KINI_DB_CONTRACT=lg_kini_v2. This module never changes
schema, permissions, deployment settings, or a connection URL.
"""
from .meal_storage import items_json
from .private_nonces import server_key
from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from functools import wraps
import json
import os
import time
from uuid import UUID, uuid4

from flask import Blueprint, current_app, jsonify, request
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, BeforeValidator, model_validator
from typing import Annotated,Literal
from werkzeug.security import check_password_hash, generate_password_hash

from .lg_kini_ids import entity_id
from .lg_kini_repository import Repository, EntityID, uid, obj, number, recipe_source, recipe_ingredient_ids, CONTRACT
from .lg_kini_repository import profile as stored_profile
from .recommendation_models import RecommendationRequest, FamilyMealRequest, DiscoveryRequest, DiscoveryPreviewRequest
from .recommendation_conditions import compact_conditions
from .recipe_taste_fit import MenuPreference, OPPOSITES
from .recommendation_repository import open_db
from .meal_reporting import kst_today
from .local_identity import AuthenticationError, MIN_PASSWORD_LENGTH
from .nutrition_targets import profile_goals

api=Blueprint('lg_kini_v2',__name__)


@api.after_request
def meal_service_no_cache(response):
    if request.endpoint in {'lg_kini_v2.register_household', 'lg_kini_v2.login_name_availability',
                            'lg_kini_v2.period_report', 'lg_kini_v2.meal_reminders',
                            'lg_kini_v2.meal_reminder_response', 'lg_kini_v2.reminder_voice_claim',
                            'lg_kini_v2.reminder_voice_result', 'lg_kini_v2.reminder_voice_transcribe',
                            'lg_kini_v2.profile_save', 'lg_kini_v2.deletion_preview',
                            'lg_kini_v2.deletion_confirm','lg_kini_v2.restoration_offers',
                            'lg_kini_v2.restoration_respond', 'lg_kini_v2.fridge_latest_photos',
                            'lg_kini_v2.fridge_unknown_objects', 'lg_kini_v2.fridge_inventory_photos',
                            'lg_kini_v2.inventory_question', 'lg_kini_v2.transcribe', 'lg_kini_v2.speech'}:
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Pragma'] = 'no-cache'
    return response


COOKIE='kini_household_session'
from .private_ids import uuid_id, inventory_item_id, inventory_event_id, cooking_id, recommendation_id
UUIDString=Annotated[str,BeforeValidator(uuid_id)]
CookingID=Annotated[str,BeforeValidator(cooking_id)]
OpaqueId=Annotated[str,Field(pattern=r'^[A-Za-z0-9_:.-]{1,160}$')]
from .cooking_dialogue import DraftQuantity,DialogueState,DialogueRequest
from .substitutions import Pair


class ReviewedPair(Pair):
    source_ingredient_id: OpaqueId
    target_ingredient_id: OpaqueId
    recipe_id: OpaqueId


class CookingDraft(DraftQuantity):
    ingredient_id: OpaqueId


class CookingState(DialogueState):
    cooking_session_id: CookingID
    draft: list[CookingDraft]=Field(default_factory=list,max_length=100)
    pending_ingredient_id: OpaqueId | None=None
    pending_ai_change: CookingDraft | None=None


class CookingDialogueInput(DialogueRequest):
    state: CookingState | None=None


class Conditions(RecommendationRequest):
    model_config=ConfigDict(extra='forbid')

    @model_validator(mode='before')
    @classmethod
    def normalize_compact_conditions(cls, value):
        return compact_conditions(value)

    household_id: EntityID
    participant_ids: list[EntityID]=Field(min_length=1,max_length=8)
    excluded_catalog_recipe_ids: list[str]=Field(default_factory=list,max_length=200)
    meal_type: Literal['breakfast','lunch','dinner','snack']
    cook_time_limit_minutes: int | None=Field(default=None,ge=1,le=600)
    inventory_recipe_external_id: OpaqueId | None=None
    ranking_preferences: list[MenuPreference] = Field(default_factory=list, max_length=8)

    @model_validator(mode='after')
    def unique_members(self):
        if len(self.participant_ids)!=len(set(self.participant_ids)): raise ValueError('중복 참여자입니다.')
        prefs = self.ranking_preferences
        if len(set(prefs)) != len(prefs) or any(OPPOSITES.get(p) in prefs for p in prefs):
            raise ValueError('이번 추천의 취향 조건이 서로 충돌합니다.')
        return self


class RecommendationListInput(Conditions):
    result_limit: int | None = Field(default=None, strict=True, ge=3, le=30)


class FamilyInput(FamilyMealRequest):
    household_id: EntityID
    participant_ids: list[EntityID]=Field(min_length=1,max_length=8)
    recipe_id: None = None
    catalog_recipe_id: OpaqueId | None = None
    cooking_session_id: CookingID | None = None


class DiscoveryInput(DiscoveryRequest,FamilyInput):
    household_id: EntityID
    participant_ids: list[EntityID]=Field(min_length=1,max_length=8)
    recipe_id: None = None
    catalog_recipe_id: OpaqueId | None = None
    cooking_session_id: CookingID | None = None
    source_ingredient_id: OpaqueId | None = None


class PreviewInput(DiscoveryPreviewRequest,FamilyInput):
    household_id: EntityID
    participant_ids: list[EntityID]=Field(min_length=1,max_length=8)
    recipe_id: None = None
    catalog_recipe_id: OpaqueId | None = None
    cooking_session_id: CookingID | None = None
    source_food_id: OpaqueId | None = None
    target_food_id: OpaqueId | None = None


class HouseholdMealTime(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool
    time: Annotated[str, StringConstraints(pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')] | None

    @model_validator(mode='after')
    def time_for_enabled_meal(self):
        if self.enabled and self.time is None:
            raise ValueError('먹는 끼니의 시간을 설정해 주세요.')
        return self


HouseholdMealTimes = Annotated[dict[Literal['breakfast', 'lunch', 'dinner'], HouseholdMealTime],
                               Field(min_length=3, max_length=3)]


class HouseholdSetup(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    meal_times: HouseholdMealTimes


class SignupLoginName(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    login_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class HouseholdRegistration(SignupLoginName):
    household_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=4096)
    meal_times: HouseholdMealTimes | None = None


def household_setup_settings(setup, *, compact):
    if not compact:
        return {'household_setup': setup}
    return {'household_meals': [
        {'meal_type': key, 'enabled': setup['meal_times'][key]['enabled'], 'meal_time': setup['meal_times'][key]['time']}
        for key in ('breakfast', 'lunch', 'dinner')
    ]}


def permitted_route(method,path):
    # Match this blueprint's actual rule set rather than legacy integer-only
    # patterns. This also keeps unimplemented legacy mutation routes closed.
    return _route_map().bind('localhost').test(path,method=method)


from functools import lru_cache
@lru_cache(maxsize=1)
def _route_map():
    from flask import Flask
    app=Flask('lg_contract_routes'); app.register_blueprint(api)
    return app.url_map


def signer():
    key=os.getenv('KINI_SESSION_SECRET','')
    if len(key)<32: raise RuntimeError('A protected session signing secret is required')
    return URLSafeTimedSerializer(key,salt='kini-lg-v2-session')


def payload():
    value=request.get_json(silent=True)
    if not isinstance(value,dict): raise ValueError('요청 형식을 확인해 주세요.')
    return value


def identity(db,token=None):
    if token is None:
        scheme,_,token=request.headers.get('Authorization','').partition(' ')
        if scheme.lower()!='bearer': raise AuthenticationError('로그인이 필요합니다.')
    try:
        claims=signer().loads(token,max_age=3600)
        account_id=entity_id(claims['account_id'])
    except (BadSignature,SignatureExpired,ValueError,KeyError,TypeError):
        raise AuthenticationError('다시 로그인해 주세요.') from None
    query='SELECT id,household_name,settings,auth_version,active FROM kini_private.accounts WHERE id=?'
    if hasattr(db, 'scoped_query'):
        row=db.scoped_query(query,(account_id,),account_id=account_id).fetchone()
    else:
        db.set_lg_scope(account_id=account_id)
        row=db.execute(query,(account_id,)).fetchone()
    if not row or not row['active'] or claims.get('auth_version')!=row['auth_version']:
        raise AuthenticationError('다시 로그인해 주세요.')
    return dict(row)


def scoped(fn):
    @wraps(fn)
    def wrapper(*args,**kwargs):
        try:
            with closing(open_db()) as db:
                if fn.__name__ == 'prepare_recommendation' and getattr(db, 'is_postgres', False):
                    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                account=identity(db); repo=Repository(db,account['id'])
                if fn.__name__ in {'recommendations', 'conversation_turn'}:
                    repo.prepared_history = current_app.config.pop('B_PREPARED_HISTORY', None)
                # This snapshot belongs only to this authenticated request.
                if request.method == 'GET':
                    repo.account_settings = obj(account.get('settings'))
                db.lg_account_id=repo.account_id
                data=request.get_json(silent=True) if request.is_json else {}
                hid=(data or {}).get('household_id',request.args.get('household_id')) if isinstance(data or {},dict) else None
                if hid is not None and entity_id(hid)!=repo.account_id: raise PermissionError('다른 가구에 접근할 수 없습니다.')
                if kwargs.get('session_id') is not None and request.path.startswith('/api/cooking-sessions/'):
                    from .lg_kini_cooking import canonical_cooking_reference
                    kwargs['session_id']=canonical_cooking_reference(repo,kwargs['session_id'])
                    from .historical_references import archived_cooking, permits_replay
                    archived = archived_cooking(repo, kwargs['session_id'])
                    if archived and request.method != 'GET' and not permits_replay(archived, fn.__name__, data):
                        return jsonify(error='현재 제공하지 않는 레시피의 과거 조리 기록입니다. 새 추천으로 시작해 주세요.',
                                       code='historical_recipe_unavailable', requires_new_recommendation=True),409
                return fn(repo,account,*args,**kwargs)
        except AuthenticationError:
            return jsonify(error='다시 로그인해 주세요.'),401
        except PermissionError:
            return jsonify(error='로그인 또는 접근 권한을 확인해 주세요.'),403
        except (ValueError,ValidationError,KeyError,TypeError) as exc:
            from .recipe_adaptation import AdaptationUnavailable
            from .lg_kini_recommendations import RecipeCatalogUnavailable
            if isinstance(exc, RecipeCatalogUnavailable):
                return jsonify(error=str(exc),code='recipe_catalog_unavailable'),503
            if isinstance(exc, AdaptationUnavailable):
                return jsonify(error=str(exc),code=exc.code),503 if exc.code.startswith(('ai_','privacy_')) or exc.code=='verification_budget_exhausted' else 400
            return jsonify(error='요청 항목과 조건을 확인해 주세요.'),400
    return wrapper


@api.get('/api/fridges/latest-photos')
@scoped
def fridge_latest_photos(repo, account):
    from psycopg import Error as PostgresError
    from .fridge_photos import latest_photos, PhotoUnavailable
    if request.args:
        return jsonify(error='현재 가구의 냉장고 사진만 조회할 수 있습니다.'), 400
    try:
        return jsonify(latest_photos(repo))
    except (PhotoUnavailable, PostgresError):
        return jsonify(error='냉장고 사진을 불러오지 못했어요. 잠시 후 다시 시도해 주세요.',
                       code='fridge_photo_unavailable'), 503


@api.get('/api/fridges/inventory-photos')
@scoped
def fridge_inventory_photos(repo, account):
    from .fridge_photos import inventory_photos, PhotoUnavailable
    if set(request.args) != {'items'} or len(request.args.getlist('items')) != 1:
        raise ValueError()
    ids = request.args['items'].split(',')
    if not 1 <= len(ids) <= 10:
        raise ValueError()
    try:
        return jsonify(photos=inventory_photos(repo, [inventory_item_id(i) for i in ids]))
    except PhotoUnavailable:
        return jsonify(photos={})


def inventory_label(value):
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not 1 <= len(name) <= 150 or name.casefold() == 'unknown' or not name.isprintable():
        return None
    return name


@api.route('/api/fridges/unknown-objects', methods=['GET', 'POST'])
@scoped
def fridge_unknown_objects(repo, account):
    from .fridge_photos import unknown_objects, object_photo, PhotoUnavailable, shared_queue, review_object, register_object
    if request.method == 'GET':
        if not request.args:
            items = unknown_objects(repo)
            needs_name = {k: v.get('needs_name') is True and not v.get('deferred') for k, v in items.items()}
            return jsonify(objects=list(items), shared=shared_queue(repo),
                           needs_name=needs_name, new_unknown_count=sum(needs_name.values()),
                           captured_at={k: v.get('captured_at') for k, v in items.items()},
                           deferred=[k for k, v in items.items() if v.get('deferred')])
        if set(request.args) != {'photo'} or len(request.args.getlist('photo')) != 1:
            raise ValueError()
        item = unknown_objects(repo).get(request.args['photo'])
        if not item:
            return jsonify(error='이미 등록됐거나 촬영 정보가 바뀌었어요.'), 409
        try:
            return jsonify(url=object_photo(item))
        except PhotoUnavailable:
            return jsonify(error='물건 사진을 불러오지 못했어요.'), 503
    data = payload()
    if request.args or not isinstance(data.get('object_id'), str):
        raise ValueError()
    if set(data) == {'object_id', 'action'} and data['action'] in ('defer', 'dismiss'):
        if not shared_queue(repo):
            return jsonify(error='이 냉장고의 확인 대기 저장 기능이 아직 연결되지 않았어요.'), 503
        try:
            if not review_object(repo, data['object_id'], data['action']):
                return jsonify(error='이미 처리됐거나 촬영 정보가 바뀌었어요.'), 409
        except PhotoUnavailable:
            return jsonify(error='대기 목록에 사진을 저장하지 못했어요. 다시 시도해 주세요.'), 503
        return jsonify(status='deferred' if data['action'] == 'defer' else 'dismissed')
    if set(data) == {'object_id', 'name', 'count'} and type(data['count']) is int:
        quantity, unit = Decimal(data['count']), '개'
    elif set(data) - {'package_capacity'} == {'object_id', 'name', 'quantity', 'unit'}:
        unit = data['unit']
        quantity = inventory_amount(data['quantity'], unit)
    else:
        raise ValueError()
    name = inventory_label(data['name'])
    if not name:
        return jsonify(error='등록할 물건 이름을 입력해 주세요.'), 400
    limit = 1000 if unit == 'kg' else 1000000
    if not quantity.is_finite() or not Decimal('0.001') <= quantity <= limit:
        return jsonify(error=f'수량은 0.001~{limit:,}{unit} 사이로 입력해 주세요.'), 400
    item = unknown_objects(repo).get(data['object_id'])
    if not item:
        return jsonify(error='이미 등록됐거나 촬영 정보가 바뀌었어요.'), 409
    from .lg_kini_cooking import inventory_label_id
    ingredient_id = inventory_label_id(repo, name)
    result = register_object(repo, data['object_id'], item, ingredient_id,
                             quantity, unit, custom_name=None if ingredient_id else name,
                             **inventory_capacity(data, unit))
    if result is None:
        return jsonify(error='이미 다른 내용으로 등록된 물건이에요.'), 409
    return jsonify(result)


@api.get('/api/purchase-suggestions')
@scoped
def purchase_suggestions(repo, account):
    from .purchase_suggestions import lg_suggestions
    if request.args:
        return jsonify(error='구매 제안은 현재 가구의 최근 30일 기준으로 조회합니다.'), 400
    return jsonify(lg_suggestions(repo))


def session_response(account, *, household_profile=None):
    account_id = entity_id(account['id'])
    token=signer().dumps({'account_id':account_id,'auth_version':account['auth_version']})
    response=jsonify(access_token=token,token_type='Bearer',expires_in=3600,
        expires_at=int(time.time())+3600,household_id=account_id,role='owner',db_contract=CONTRACT,
        **({'household': household_profile} if household_profile is not None else {}))
    response.set_cookie(COOKIE,token,max_age=3600,path='/api/auth',httponly=True,
        secure=request.is_secure,samesite='Strict')
    return response


@api.post('/api/auth/login-name-availability')
def login_name_availability():
    from psycopg import Error as PostgresError

    try:
        name = SignupLoginName.model_validate(payload()).login_name
        if '\x00' in name:
            raise ValueError()
    except ValueError:
        return jsonify(error='로그인 ID를 확인해 주세요.'), 400
    try:
        with closing(open_db()) as db:
            row = db.scoped_query(
                'SELECT 1 FROM kini_private.accounts WHERE lower(login_name)=lower(?)',
                (name,), login_name=name,
            ).fetchone()
    except PostgresError:
        return jsonify(error='로그인 ID를 확인하지 못했어요. 잠시 후 다시 시도해 주세요.'), 503
    return jsonify(available=row is None)


@api.post('/api/auth/register')
def register_household():
    from psycopg.errors import InsufficientPrivilege, ReadOnlySqlTransaction, UndefinedFunction, UniqueViolation

    try:
        registration = HouseholdRegistration.model_validate(payload())
        if any('\x00' in value for value in (registration.login_name, registration.household_name, registration.password)):
            raise ValueError()
    except ValueError:
        return jsonify(error='가입 정보와 식사 시간을 확인해 주세요.'), 400

    setup_settings = {}
    if registration.meal_times is not None:
        setup = HouseholdSetup(name=registration.household_name, meal_times=registration.meal_times).model_dump()
        compact = os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1', 'compact_v2'}
        setup_settings = household_setup_settings(setup, compact=compact)
    try:
        with closing(open_db()) as db, db:
            account = db.execute('SELECT * FROM kini_private.register_household(?,?,?,?::jsonb,?::jsonb)', (
                registration.login_name, generate_password_hash(registration.password),
                registration.household_name, '{}', json.dumps(setup_settings),
            )).fetchone()
            profile = household(Repository(db, account['id']), {
                'household_name': registration.household_name, 'settings': setup_settings,
            }, members=[])
            response = session_response(account, household_profile=profile)
    except UniqueViolation:
        return jsonify(error='사용할 수 없는 로그인 ID예요. 다른 ID를 입력해 주세요.', code='login_name_taken'), 409
    except (UndefinedFunction, InsufficientPrivilege, ReadOnlySqlTransaction):
        return jsonify(error='현재 연결에서는 가구 계정 만들기를 이용할 수 없어요.', code='signup_unavailable'), 503
    return response, 201


@api.post('/api/auth/login')
@api.post('/api/auth/account-login')
def login():
    try:
        data=payload()
        if set(data)-{'login_name','password','household_id'}: raise ValueError()
        name,password=data['login_name'],data['password']
        if not isinstance(name,str) or not 0<len(name)<=100 or not isinstance(password,str) or not 0<len(password)<=4096: raise ValueError()
        with closing(open_db()) as db:
            query=('SELECT id,login_name,password_hash,household_name,active,auth_version '
                   'FROM kini_private.accounts WHERE lower(login_name)=lower(?) AND active=TRUE')
            if hasattr(db, 'scoped_query'):
                row=db.scoped_query(query,(name.strip(),),login_name=name.strip().lower()).fetchone()
            else:
                db.set_lg_scope(login_name=name.strip().lower())
                row=db.execute(query,(name.strip(),)).fetchone()
            from .local_identity import _DUMMY_HASH
            valid=check_password_hash(row['password_hash'] if row else _DUMMY_HASH,password)
            if not row or not valid: raise PermissionError()
            if data.get('household_id') is not None and entity_id(data['household_id'])!=entity_id(row['id']): raise PermissionError()
            return session_response(row)
    except PermissionError: return jsonify(error='로그인 정보를 확인해 주세요.'),401
    except (ValueError,KeyError,TypeError): return jsonify(error='로그인 요청 형식을 확인해 주세요.'),400


@api.get('/api/auth/session')
def restore():
    try:
        with closing(open_db()) as db:
            account = identity(db, request.cookies.get(COOKIE))
            profile = (household(Repository(db, account['id']), account)
                       if request.args.get('include_household') == '1' else None)
            return session_response(account, household_profile=profile)
    except PermissionError: return jsonify(error='다시 로그인해 주세요.'),401


@api.post('/api/auth/logout')
def logout():
    if not request.is_json: return jsonify(error='요청 형식을 확인해 주세요.'),400
    try:
        with closing(open_db()) as db:
            account=identity(db,request.cookies.get(COOKIE))
            # Existing schema supports account-wide revocation, not per-device
            # sessions. Old bearer/cookie copies must not survive logout.
            with db: db.execute('UPDATE kini_private.accounts SET auth_version=auth_version+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(account['id'],))
    except PermissionError: pass
    response=jsonify(signed_out=True)
    response.delete_cookie(COOKIE,path='/api/auth',secure=request.is_secure,httponly=True,samesite='Strict')
    return response


def member_profile_view(person):
    return {**person, 'stored_targets': person['targets'], **profile_goals(person)}


def household(repo,account,*,members=None):
    from .lg_kini_reminders import configuration
    settings = obj(account.get('settings'))
    setup = obj(settings.get('household_setup'))
    meal_times = {x['meal_type']:{'enabled':x['enabled'],'time':x.get('meal_time')}
                  for x in settings.get('household_meals',[]) if isinstance(x,dict) and x.get('meal_type') in {'breakfast','lunch','dinner'}}
    return {'id':repo.account_id,'name':setup.get('name') or account['household_name'],
        'meal_times':meal_times or obj(setup.get('meal_times')),
        'activity_level_supported':True, 'nutrition_profile_supported':True,
        'external_dialogue_consent': dialogue_consent(account),
        'meal_reminders_enabled':configuration() is not None,
        'meal_reminder_voice_enabled':configuration() is not None and os.getenv('KINI_REMINDER_VOICE_ENABLED') == '1',
        'period_reports_enabled':os.getenv('KINI_PERIOD_REPORTS_ENABLED') == '1',
        'members':[member_profile_view(person) for person in (repo.members(include_feature_consents=True) if members is None else members)]}


DIALOGUE_CONSENT_VERSION = 'openai-dialogue-v1'


def dialogue_consent(account):
    settings = obj(account.get('settings'))
    value = settings.get('external_dialogue_consent')
    return isinstance(value, dict) and value.get('decision') == 'granted' and value.get('version') == DIALOGUE_CONSENT_VERSION


@api.put('/api/account/dialogue-consent')
@scoped
def dialogue_consent_update(repo, account):
    data = payload()
    if set(data) != {'granted'} or type(data['granted']) is not bool:
        raise ValueError('동의 변경 형식을 확인해 주세요.')
    change = {}
    if data['granted']:
        from datetime import datetime, timezone
        change['external_dialogue_consent'] = {
            'decision': 'granted', 'version': DIALOGUE_CONSENT_VERSION,
            'decided_at': datetime.now(timezone.utc).isoformat(),
        }
    with repo.db:
        repo.db.execute("""UPDATE kini_private.accounts
            SET settings=(settings-'external_dialogue_consent') || ?::jsonb, updated_at=CURRENT_TIMESTAMP
            WHERE id=?""", (json.dumps(change), repo.account_id))
    return jsonify(external_dialogue_consent=data['granted'])


@api.get('/api/households')
@scoped
def households(repo,account): return jsonify(households=[household(repo,account)])


@api.get('/api/households/<household_id>')
@scoped
def household_get(repo,account,household_id):
    if entity_id(household_id)!=repo.account_id: raise PermissionError()
    return jsonify(household(repo,account))


@api.put('/api/households/<household_id>/settings')
@scoped
def household_settings_update(repo, account, household_id):
    if entity_id(household_id) != repo.account_id:
        raise PermissionError()
    setup = HouseholdSetup.model_validate(payload()).model_dump()
    compact = os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1', 'compact_v2'}
    with repo.db:
        row = repo.db.execute(
            'SELECT settings FROM kini_private.accounts WHERE id=? FOR UPDATE', (repo.account_id,),
        ).fetchone()
        if row is None:
            raise PermissionError()
        settings = obj(row['settings'])
        if compact:
            settings.pop('household_setup', None)
        settings.update(household_setup_settings(setup, compact=compact))
        repo.db.execute('UPDATE kini_private.accounts SET settings=?::jsonb,updated_at=CURRENT_TIMESTAMP'+
                        (',household_name=?' if compact else '')+' WHERE id=?',
                        (json.dumps(settings, ensure_ascii=False), *((setup['name'],) if compact else ()), repo.account_id))
    return jsonify(setup)


@api.post('/api/households/<household_id>/nutrition-targets/preview')
@scoped
def preview_nutrition_targets(repo,account,household_id):
    from .family_api import NutritionPreview
    if entity_id(household_id)!=repo.account_id: raise PermissionError()
    return jsonify(profile_goals(NutritionPreview.model_validate(payload()).model_dump()))


@api.get('/api/members')
@api.get('/api/households/<household_id>/members')
@scoped
def members(repo,account,household_id=None):
    if household_id is not None and entity_id(household_id)!=repo.account_id: raise PermissionError()
    return jsonify(members=repo.members(include_feature_consents=True))


@api.post('/api/recommendations/prepare')
@scoped
def prepare_recommendation(repo, account):
    from .recommendation_preparation import prepare_history
    data = payload()
    ids = data.get('participant_ids')
    if (set(data) != {'household_id', 'participant_ids'} or not isinstance(ids, list)
            or not 1 <= len(ids) <= 8 or len({entity_id(i) for i in ids}) != len(ids)):
        raise ValueError()
    if entity_id(data['household_id']) != repo.account_id:
        raise PermissionError()
    if not current_app.config.get('B_PREPARING_RECOMMENDATION'):
        return jsonify(prepared=False)
    current_app.config['B_PREPARED_HISTORY'] = prepare_history(repo, ids)
    return jsonify(prepared=True)


@api.post('/api/recommendations')
@scoped
def recommendations(repo,account):
    form = RecommendationListInput.model_validate(payload())
    conditions = form.model_dump(mode='json', exclude={'result_limit'})
    if conditions['household_id']!=repo.account_id: raise PermissionError()
    if conditions['excluded_recipe_ids']: raise ValueError('공개 레시피 ID를 사용해 주세요.')
    return jsonify(publish_recommendation(repo,conditions,result_limit=form.result_limit)),201


def publish_recommendation(repo,conditions, *, request_key=None, result_limit=None):
    from .lg_kini_recommendations import recommend
    from .recommendation_progress import report
    result=recommend(repo,conditions,only_recipe_id=conditions.get('inventory_recipe_external_id'),result_limit=result_limit)
    recommendations = result.get('recommendations', [])
    chosen=[*recommendations,*result.get('allergy_review_candidates',[])]
    previews = {}
    if chosen:
        report('candidate_revalidation')
        fresh=recommend(repo,conditions,only_recipe_id=[c['catalog_recipe_id'] for c in chosen],
                        ranker=lambda req,value:value,result_limit=max(4,len(recommendations)),
                        revalidate_only=True, recheck_ingredient_ids=recipe_ingredient_ids(chosen))
        by_id={c['catalog_recipe_id']:c for c in [*fresh['recommendations'],*fresh.get('allergy_review_candidates',[])]}
        if any(c['catalog_recipe_id'] not in by_id or any(c.get(k)!=by_id[c['catalog_recipe_id']].get(k)
            for k in ('recipe_ref','nutrition_per_serving','ingredients','cook_time_minutes','stock_status','can_start_cooking','allergen_conflicts')) for c in chosen):
            result.update(status='stale_unvalidated',recommendations=[],allergy_review_candidates=[],requires_confirmation=True)
        else:
            for item in recommendations:
                verified = by_id[item['catalog_recipe_id']]
                if verified.get('source_preview') and all(item.get(k) == verified.get(k) for k in ('steps', 'name', 'servings')):
                    previews[item['catalog_recipe_id']] = verified['source_preview']
    # Recheck public release immediately before publishing; never persist a
    # raw profile, history, weekly memory or a model prompt in conditions JSON.
    from .lg_kini_recommendations import references_current
    if not references_current(repo,[*result.get('recommendations',[]),*result.get('allergy_review_candidates',[])]):
        result.update(status='stale_unvalidated',recommendations=[],allergy_review_candidates=[],requires_confirmation=True)
    result.pop('profile_snapshot',None); result.pop('weekly_memory',None)
    report('saving_recommendation')
    saved = repo.save_recommendation(conditions,result,request_key=request_key)
    # Only the fresh HTTP result carries this hint, never stored history or the AI prompt.
    if previews:
        from .pre_cooking_substitutions import fingerprint
        for item in saved['recommendations']:
            preview = previews.get(item['catalog_recipe_id'])
            if preview:
                item['source_preview'] = {**preview, 'snapshot':fingerprint([saved['request_id'], preview['snapshot']])}
    return saved


@api.get('/api/recommendations/<request_id>')
@scoped
def recommendation_get(repo,account,request_id):
    row=repo.recommendation(request_id)
    candidates=row['candidates']
    from .lg_kini_recommendations import references_current, restore_manre_photos
    stale=not references_current(repo,candidates)
    if not stale:
        restore_manre_photos(repo,candidates)
    result={**row['conditions'].get('_outcome',{}),'request_id':row['id'],'participant_ids':row['participant_ids'],
        'recommendations':[] if stale else [c for c in candidates if c.get('can_start_cooking') is not False],
        'allergy_review_candidates':[] if stale else [c for c in candidates if c.get('can_start_cooking') is False]}
    if stale: result['status']='stale_unvalidated'
    elif result.get('status')=='recommendations_available' and not result['recommendations'] and result['allergy_review_candidates']:
        result['status']='no_safe_recommendation'
    return jsonify(result)


@api.post('/api/recommendations/refine')
@scoped
def refine_recommendation(repo,account):
    from .recommendation_refinement import refine, pending_base
    data=payload()
    if set(data)-{'request_id','text','prior_turns','pending_conditions','prior_answers','awaiting_clarification','external_dialogue_consent'}: raise ValueError()
    source_id=recommendation_id(data['request_id'])
    source_conditions=repo.recommendation_conditions(source_id)
    effective_consent = data.get('external_dialogue_consent') is True or dialogue_consent(account)
    if os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')=='openai' and not effective_consent:
        return jsonify(code='dialogue_consent_required',error='대화 텍스트의 OpenAI 전달 안내를 확인하고 동의해 주세요.'),403
    stored={k:v for k,v in source_conditions.items() if k in Conditions.model_fields}
    conditions=pending_base(stored,data.get('pending_conditions'),model=Conditions)
    try:
        result=refine(conditions,data['text'],prior_turns=data.get('prior_turns',[]),
            parser=current_app.config.get('B_REFINEMENT_PARSER'),model=Conditions,
            prior_answers=data.get('prior_answers',[]),source_conditions=stored,
            proposal_ready=data.get('pending_conditions') is not None,
            awaiting_clarification=data.get('awaiting_clarification',False),
            external_dialogue_consent=effective_consent)
    except Exception:
        return jsonify(status='refinement_unavailable',message='조건 해석이 지연되고 있어요. 기존 조건은 유지됩니다. 다시 말씀해 주세요.'),503
    if result['status']=='conditions_proposed' and 'different' in result['conditions'].get('ranking_preferences', []):
        from .recommendation_refinement import exclude_prior_menus
        exclude_prior_menus(result['conditions'],repo.recommendation(source_id))
    return jsonify(source_request_id=source_id,**result)


def conversation_route(fn):
    @wraps(fn)
    def wrapper(*args,**kwargs):
        from .recommendation_conversations import enabled, ConversationError
        if not enabled():
            return jsonify(error='대화 기록 저장은 아직 활성화되지 않았습니다.',code='conversation_storage_disabled'),404
        try:
            return fn(*args,**kwargs)
        except ConversationError as error:
            return jsonify(error='대화 처리 상태를 확인해 주세요. 기존 메뉴와 조건은 유지됩니다.',code=error.code),error.status
    return wrapper


def conversations(repo):
    from .recommendation_conversations import Conversations
    return Conversations(repo,Conditions,parser=current_app.config.get('B_REFINEMENT_PARSER'),
        execute=lambda conditions,key:publish_recommendation(repo,conditions,request_key=key))


@api.route('/api/recommendation-conversations',methods=['GET','POST'])
@conversation_route
@scoped
def conversation_sessions(repo,account):
    if request.method=='POST':
        return jsonify(conversations(repo).start(payload())),201
    limit=30; offset=int(request.args.get('offset',0))
    if offset<0: raise ValueError()
    with repo.db:
        rows=repo.db.execute('SELECT s.id,s.source_recommendation_id,s.status,s.current_revision,s.started_at,s.last_activity_at '
            'FROM kini_private.conversation_sessions s WHERE s.account_id=? AND ('
            'EXISTS (SELECT 1 FROM kini_private.conversation_turns t '
            'WHERE t.account_id=s.account_id AND t.session_id=s.id AND t.expires_at>CURRENT_TIMESTAMP) '
            "OR (s.status='active' AND s.current_revision=0 AND s.last_activity_at>CURRENT_TIMESTAMP-interval '720 hours')) "
            'ORDER BY s.started_at DESC,s.id LIMIT ? OFFSET ?', (repo.account_id,limit+1,offset)).fetchall()
    return jsonify(sessions=[dict(r) for r in rows[:limit]],has_more=len(rows)>limit,offset=offset)


@api.route('/api/recommendation-conversations/<session_id>',methods=['GET','DELETE'])
@conversation_route
@scoped
def conversation_detail(repo,account,session_id):
    service=conversations(repo)
    if request.method=='DELETE': return jsonify(service.delete(session_id))
    return jsonify(service.history(session_id,after_revision=int(request.args.get('after_revision',0))))


@api.post('/api/recommendation-conversations/<session_id>/turns')
@conversation_route
@scoped
def conversation_turn(repo,account,session_id):
    return jsonify(conversations(repo).apply(session_id,payload()))


@api.get('/api/recommendation-conversations/<session_id>/turns/<turn_id>')
@conversation_route
@scoped
def conversation_turn_status(repo,account,session_id,turn_id):
    service=conversations(repo)
    with repo.db:
        service.session(session_id)
        turn=service.read_turn(session_id,turn_id)
        if not turn: return jsonify(error='발화가 없거나 보관기간이 만료됐습니다.'),404
        return jsonify(service.response(turn))


@api.post('/api/recommendations/transcribe')
@scoped
def transcribe(repo,account):
    if set(request.args)=={'scope'} and request.args.getlist('scope')==['inventory']:
        source={'scope':'inventory'}
    elif set(request.args)=={'request_id'} and len(request.args.getlist('request_id'))==1:
        source={'source_request_id':repo.recommendation_identity(request.args['request_id'])['id']}
    else: raise ValueError()
    if request.mimetype not in {'audio/webm','audio/mp4','audio/ogg','audio/wav','audio/x-wav','audio/mpeg'}: raise ValueError()
    data=request.stream.read(2*1024*1024+1)
    if not 0<len(data)<=2*1024*1024: return jsonify(error='음성은 2MB 이하로 보내 주세요.'),413
    try:
        from .local_stt import transcribe_bytes_bounded
        text=(current_app.config.get('B_STT_TRANSCRIBER') or transcribe_bytes_bounded)(data)
        if not isinstance(text,str) or not 0<len(text.strip())<=1000: raise ValueError()
        return jsonify(**source,transcript=text.strip())
    except TimeoutError: return jsonify(error='음성 인식 시간이 초과됐습니다. 다시 말씀해 주세요.'),504
    except Exception: return jsonify(error='음성을 인식하지 못했습니다. 다시 말씀해 주세요.'),503


@api.post('/api/recommendations/speech')
@scoped
def speech(repo,account):
    import base64
    from .local_tts import synthesize_speech_bytes
    data=payload()
    if not isinstance(data.get('text'),str) or not 0<len(data['text'])<=500: raise ValueError()
    if set(data)=={'scope','text'} and data['scope']=='inventory':
        source={'scope':'inventory'}
    elif set(data)=={'request_id','text'}:
        source={'source_request_id':repo.recommendation_identity(data['request_id'])['id']}
    else: raise ValueError()
    audio=(current_app.config.get('B_TTS_SYNTHESIZER') or synthesize_speech_bytes)(data['text'])
    return jsonify(**source,audio_base64=base64.b64encode(audio).decode('ascii'),mime_type='audio/wav')


@api.get('/api/data/inventory')
@scoped
def inventory(repo,account):
    from .recommendation_context import storage_priority
    items = repo.inventory(include_nutrition_status=True)
    return jsonify(household_id=repo.account_id,items=[{**i,'storage_priority':storage_priority(i)} for i in items])


@api.post('/api/inventory/questions')
@scoped
def inventory_question(repo, account):
    from .inventory_questions import answer_inventory_question
    data = payload()
    question = data.get('question')
    if set(data) != {'question'} or not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
        return jsonify(error='질문은 1~500자로 입력해 주세요.'), 400
    repo.account_settings = obj(account.get('settings'))
    return jsonify(household_id=repo.account_id, **answer_inventory_question(question.strip(), repo.inventory()))


INVENTORY_UNITS = {'g', 'kg', 'ml', 'mL', 'L', 'l', '개', '알', '팩', '봉', '통', '병', '모', '장', '줄기', '송이', '쪽'}


def inventory_amount(value, unit):
    if not isinstance(unit, str) or unit not in INVENTORY_UNITS or type(value) not in (int, float):
        raise ValueError()
    return Decimal(str(value))


def inventory_capacity(data, unit):
    from .quantity_models import PackageCapacity
    if 'package_capacity' not in data:
        return {}
    capacity = PackageCapacity.model_validate(data['package_capacity'])
    if capacity.unit != 'g' or (unit is not None and capacity.per_unit != unit):
        raise ValueError('선택한 단위 1개당 중량을 g으로 입력해 주세요.')
    return {'package_capacity': capacity.model_dump()}


@api.post('/api/data/inventory/stock-in')
@scoped
def inventory_stock_in(repo, account):
    from .lg_kini_cooking import receive_inventory

    data = payload()
    amount_keys = set(data) - {'client_event_id', 'ingredient_id', 'expiry_date', 'package_capacity'}
    if amount_keys not in ({'quantity_g'}, {'quantity', 'unit'}):
        raise ValueError()
    ingredient_id = data['ingredient_id']
    if not isinstance(ingredient_id, str) or not 0 < len(ingredient_id) <= 160:
        raise ValueError()
    unit = data.get('unit', 'g')
    quantity = inventory_amount(data.get('quantity', data.get('quantity_g')), unit)
    limit = 1000 if unit == 'kg' else 1000000
    if not quantity.is_finite() or not 0 < quantity <= limit:
        return jsonify(error=f'입고 수량을 0보다 크고 {limit:,}{unit} 이하로 입력해 주세요.'), 400
    expiry_date = date.fromisoformat(data['expiry_date']) if data.get('expiry_date') is not None else None
    result = receive_inventory(repo, uid(data['client_event_id']), ingredient_id, quantity, expiry_date, unit=unit,
                               **inventory_capacity(data, unit))
    if result is None:
        return jsonify(error='이미 다른 내용으로 처리된 입고 요청이에요. 재고를 다시 조회해 주세요.'), 409
    return jsonify(result)


@api.delete('/api/data/inventory/items/<item_id>')
@scoped
def inventory_remove(repo, account, item_id):
    from .lg_kini_cooking import remove_inventory_item
    remove_inventory_item(repo, item_id)
    return jsonify(status='removed', inventory_item_id=inventory_item_id(item_id))


@api.patch('/api/data/inventory/items/<item_id>')
@scoped
def inventory_quantity_update(repo, account, item_id):
    from .lg_kini_cooking import update_inventory_quantity

    data = payload()
    if set(data) - {'quantity', 'unit', 'client_event_id', 'name', 'package_capacity'}:
        raise ValueError()
    name = inventory_label(data.get('name'))
    if 'name' in data and (not name or 'client_event_id' not in data):
        return jsonify(error='식재료 이름과 수정 요청을 확인해 주세요.'), 400
    quantity = inventory_amount(data['quantity'], data.get('unit', 'g'))
    if not quantity.is_finite() or not 0 < quantity <= 1000000:
        return jsonify(error='수량을 0보다 크고 1,000,000 이하로 입력해 주세요.'), 400
    request_id = uid(data['client_event_id']) if 'client_event_id' in data else None
    result = update_inventory_quantity(repo, item_id, quantity, unit=data.get('unit'), request_id=request_id,
                                       name=name, **inventory_capacity(data, data.get('unit')))
    if result is None:
        return jsonify(error='재고가 이미 변경됐어요. 재고를 다시 조회해 주세요.'), 409
    return jsonify(status='saved', inventory_item_id=result)


@api.put('/api/data/inventory/items/<item_id>/storage-class')
@scoped
def storage_class(repo,account,item_id):
    data=payload()
    if set(data)!={'storage_class'} or data['storage_class'] not in {'regular','long_term',None}: raise ValueError()
    # Use the existing settings object; no new DB column is necessary. The
    # account row lock prevents two simultaneous override edits losing updates.
    with repo.db:
        row=repo.db.execute('SELECT settings FROM kini_private.accounts WHERE id=? FOR UPDATE',(repo.account_id,)).fetchone()
        item=repo.db.execute('SELECT id FROM kini_private.inventory_items WHERE account_id=? AND id=?',(repo.account_id,inventory_item_id(item_id))).fetchone()
        if not item: raise PermissionError()
        settings=obj(row['settings']); overrides=obj(settings.get('inventory_storage_classes'))
        if data['storage_class'] is None: overrides.pop(inventory_item_id(item_id),None)
        else: overrides[inventory_item_id(item_id)]=data['storage_class']
        settings['inventory_storage_classes']=overrides
        repo.db.execute('UPDATE kini_private.accounts SET settings=?::jsonb,updated_at=CURRENT_TIMESTAMP WHERE id=?',
            (json.dumps(settings),repo.account_id))
    return jsonify(status='saved',storage_class=data['storage_class'])


@api.get('/api/data/catalog/recipes')
@scoped
def catalog(repo,account):
    term=request.args.get('q','')
    if len(term)>100: raise ValueError()
    limit=min(100,max(1,int(request.args.get('limit',30))))
    offset=max(0,int(request.args.get('offset',0)))
    view=request.args.get('view','full')
    if view not in {'full','summary'}: raise ValueError('목록 표시 형식을 확인해 주세요.')
    rows,total,release=repo.recipe_page(term,limit,offset,summary=view == 'summary')
    if view == 'summary':
        from .lg_kini_repository import recipe_summary
        rows=[recipe_summary(row) for row in rows]
    else:
        from .lg_kini_catalog import display_recipes
        rows=display_recipes(repo.db, rows)
    return jsonify(items=[{**r,'external_id':r['id'],'source_external_id':r['external_id'],
        'estimated_cook_time_minutes':r['cook_time_minutes'] if r['cook_time_status']=='estimated' else None}
        for r in rows],total=total,release=release,offset=offset,limit=limit,has_more=offset+limit<total)


@api.get('/api/data/catalog/recipes/<path:recipe_id>')
@scoped
def recipe_get(repo,account,recipe_id):
    from .lg_kini_catalog import LGPublicCatalog
    from .public_catalog import PublicRecordMissing
    try:
        item=LGPublicCatalog().read(repo.db,recipe_source(),'recipe',recipe_id).item
    except PublicRecordMissing:
        return jsonify(error='레시피를 찾지 못했습니다.'),404
    return jsonify(item=item,cooking_available=True)


def period():
    today=kst_today(); kind=request.args.get('period','week')
    start=request.args.get('start_date'); end=request.args.get('end_date')
    start=date.fromisoformat(start) if start else today-timedelta(days=6 if kind=='week' else 29 if kind=='month' else 0)
    end=date.fromisoformat(end) if end else today
    if not 0<=(end-start).days<=366: raise ValueError()
    return start,end


@api.get('/api/meal-records')
@scoped
def meal_records(repo,account):
    from .lg_kini_catalog_meals import external_records
    from .lg_kini_reporting import hydrate, history_page
    from .lg_kini_cooking_review import preload_legacy_estimates

    start,end=period(); mid=request.args.get('member_id')
    limit=min(100,max(1,int(request.args.get('limit',20)))); offset=max(0,int(request.args.get('offset',0)))
    members, stored, available = repo.report_inputs(str(start),str(end),mid)
    people={p['id']:p for p in members}
    preload_legacy_estimates(repo, stored)
    rows=[hydrate(repo,r,people) for r in stored
          if r['status']=='confirmed']
    outside=external_records(repo.db,repo.account_id,start,end,member_id=mid,available=available)
    return jsonify(history_page(repo.account_id, rows, outside, limit, offset))


@api.get('/api/meal-records/<record_id>')
@scoped
def meal_detail(repo,account,record_id):
    record_id = entity_id(record_id)
    row=repo.db.execute('SELECT * FROM kini_private.meals WHERE account_id=? AND id=?',(repo.account_id,record_id)).fetchone()
    if not row:
        from .lg_kini_catalog_meals import external_records
        outside=external_records(repo.db,repo.account_id,record_id=record_id)
        if outside:
            return jsonify(outside[0])
        raise PermissionError()
    from .lg_kini_reporting import hydrate
    result = hydrate(repo,row)
    if 'cooking_origin' in row.keys():
        origins = row['cooking_origin']
        if origins is None:
            # Legacy items are protected by the existing same-household
            # validation. The trigger captures these before the next edit.
            candidates = sorted({
                item['cooking_session_id']
                for item in obj(row['items'],list)
                if isinstance(item,dict) and isinstance(item.get('cooking_session_id'),str)
            })
            origins = [str(source['id']) for source in repo.db.execute(
                'SELECT id FROM kini_private.cooking_sessions WHERE account_id=? AND id::text=ANY(?::text[]) ORDER BY id::text',
                (repo.account_id,candidates)).fetchall()] if candidates else []
        result['original_cooking_session_ids'] = obj(origins,list)
    return jsonify(result)


@api.route('/api/meal-records/<record_id>/feedback',methods=['GET','POST'])
@scoped
def meal_feedback(repo,account,record_id):
    data = payload() if request.method == 'POST' else None
    with repo.db:
        feedback = repo.meal_feedback(record_id, data)
    if feedback is None:
        return jsonify(error='평가할 조리 식사 기록을 찾을 수 없어요.'),404
    if data is None:
        return jsonify(feedback=feedback or None)
    return jsonify(status='saved',feedback=feedback)


@api.get('/api/reports/nutrition')
@api.get('/api/reports/nutrition/needs')
@scoped
def nutrition_report(repo,account):
    from .lg_kini_reporting import report
    include_history=request.args.get('include_history')
    include_pending=request.args.get('include_pending')
    if include_pending not in {None, '1'} or (include_pending and not include_history):
        raise ValueError('섭취량 대기 조회 옵션을 확인해 주세요.')
    if include_history not in {None, '1'} or (include_history and request.path.endswith('/needs')):
        raise ValueError('식사 기록 조회 옵션을 확인해 주세요.')
    options = {}
    if include_history:
        options = {'include_history': True, 'limit': min(100,max(1,int(request.args.get('limit',20)))),
                   'offset': max(0,int(request.args.get('offset',0)))}
    start,end=period(); value=report(repo,start,end,request.args.get('member_id'),**options)
    value['period']=request.args.get('period','week')
    if include_pending:
        from .lg_kini_cooking_review import pending_intakes
        value['pending_cooking'] = pending_intakes(repo, request.args.get('member_id'))
    if request.path.endswith('/needs'):
        value.update(date=str(end),notice='영양소별로 값이 있는 끼니마다 하루 기준의 1/3을 적용합니다.')
        for person in value['members']:
            comparison = person['meal_comparison']
            nutrients = {}
            for name, intake in comparison['nutrition_totals'].items():
                target = comparison['targets'].get(name)
                bounds = comparison['target_ranges'].get(name)
                nutrients[name] = {'target':target,'recorded_intake':intake,
                    'remaining':round(max(0,target-intake),2) if intake is not None and target is not None else None,
                    'status':'no_records' if not comparison['meal_count'] else 'unavailable' if intake is None
                             else 'no_target' if target is None and not bounds else 'recorded',
                    'target_range':bounds,
                    'remaining_range':{key:round(max(0,value-intake),2) for key,value in bounds.items()}
                                      if bounds and intake is not None else None,
                    'target_source':person['target_sources'].get(name) or ('kini_amdr_planning' if bounds else None)}
            person['nutrients'] = nutrients
    return jsonify(value)


@api.post('/api/meal-plans/adjustments')
@scoped
def family_adjustments(repo,account):
    from .family_meals import adjustments
    from .recommendation_api import meal_planning_dependencies
    value=FamilyInput.model_validate(payload())
    inspector,planner=meal_planning_dependencies()
    return jsonify(adjustments(repo.db,value,inspector,planner))


@api.post('/api/meal-plans/substitutions')
@scoped
def substitutions(repo,account):
    from .substitution_discovery import discover
    from .recommendation_api import meal_planning_dependencies
    value=DiscoveryInput.model_validate(payload())
    inspector,planner=meal_planning_dependencies()
    return jsonify(request_stage=value.stage,**discover(repo.db,value,inspector,planner,
        search=current_app.config.get('B_PUBLIC_FOOD_SEARCH')))


@api.post('/api/meal-plans/substitutions/preview')
@scoped
def substitution_preview(repo,account):
    from .substitution_preview import preview
    return jsonify(preview(repo.db,PreviewInput.model_validate(payload())))


@api.post('/api/households/<household_id>/members')
@api.patch('/api/households/<household_id>/members/<member_id>')
@scoped
def profile_save(repo,account,household_id,member_id=None):
    from .feature_consents import decision, now_utc
    from .family_api import MemberInput,MemberUpdate
    from .member_health import validated_conditions
    from .member_tastes import take_taste_changes
    if entity_id(household_id)!=repo.account_id: raise PermissionError()
    data=payload(); targets=data.pop('nutrition_targets',None)
    taste_changes = take_taste_changes(data)
    health_values = ()
    if 'health_status' in data or 'health_conditions' in data:
        health_status = data.pop('health_status', None)
        conditions = validated_conditions(health_status, data.pop('health_conditions', None))
        health_values = (health_status, json.dumps(conditions))
    choices = data.pop('feature_consents', {})
    if not isinstance(choices, dict) or (choices and member_id is None):
        raise ValueError('가족별 이용 동의 항목을 확인해 주세요.')
    now = now_utc()
    consent_updates = {scope: decision(scope, granted, now=now) for scope, granted in choices.items()}
    usual = data.pop('habitual_servings', ...)
    if usual is not ... and usual is not None and (number(usual) is None or not 0 < usual <= 10):
        raise ValueError('평소 식사량은 0 초과 10인분 이하로 입력해 주세요.')
    likes=data.pop('likes',None); goals=data.pop('nutrition_goals',None); constraints=data.pop('health_constraints',None)
    value=(MemberInput if member_id is None else MemberUpdate).model_validate(data)
    changes=value.model_dump(exclude_unset=True)
    identifier = entity_id(member_id) if member_id is not None else None
    old=repo.db.execute('SELECT * FROM kini_private.members WHERE account_id=? AND id=? FOR UPDATE',
        (repo.account_id,identifier)).fetchone() if identifier is not None else None
    if member_id and not old: raise PermissionError()
    profile=obj(old['profile']) if old else {}; preferences=obj(old['preferences']) if old else {}
    preferences.update(taste_changes)
    if health_values and 'food' in preferences:
        preferences['food'] = [entry for entry in preferences['food'] if entry.get('kind') != 'health_condition']
    if consent_updates:
        profile['feature_consents'] = {**obj(profile.get('feature_consents')), **consent_updates}
    if os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1','compact_v2'} and 'food' not in preferences:
        preferences['food']=[{'kind':kind,'value':value} for kind,key in (('like','likes'),('dislike','dislikes'))
                             for value in obj(preferences.get('food_preferences')).get(key,[])]
    if usual is not ...:
        profile['habitual_servings'] = 1 if usual is None else usual
    elif profile.get('habitual_servings') is None:
        profile['habitual_servings'] = 1
    for k in ('height_cm','weight_kg','activity_level','reference_sex'):
        if k in changes: profile[k]=changes[k]
    if 'dislikes' in changes:
        preferences['food']=[p for p in obj(preferences.get('food'),list) if p.get('kind')!='dislike']+[
            {'kind':'dislike','value':v} for v in changes['dislikes']]
    for kind,values in (('like',likes),('nutrition_goal',goals)):
        if values is not None:
            if not isinstance(values,list) or len(values)>32 or any(not isinstance(v,str) or not 0<len(v)<=100 for v in values): raise ValueError()
            preferences['food']=[p for p in obj(preferences.get('food'),list) if p.get('kind')!=kind]+[{'kind':kind,'value':v} for v in dict.fromkeys(values)]
    if constraints is not None:
        if not isinstance(constraints,list) or len(constraints)>32: raise ValueError()
        for c in constraints:
            if not isinstance(c,dict) or set(c)!={'kind','value'} or c['kind'] not in {'excluded_ingredient','meal_sodium_max_mg'}: raise ValueError()
            if c['kind']=='excluded_ingredient' and (not isinstance(c['value'],str) or not 0<len(c['value'])<=100): raise ValueError()
            if c['kind']=='meal_sodium_max_mg':
                from .lg_kini_repository import valid_number
                if not valid_number(c['value']) or not 0<c['value']<=100000: raise ValueError()
        preferences['health_constraints']=constraints
    allergy=changes.get('allergies',obj(old['allergies'],list) if old else [])
    status=('declared' if allergy else 'none') if 'allergies' in changes else (old['allergy_status'] if old else 'unknown')
    nutrition=obj(old['nutrition_targets']) if old else {}
    if targets is not None:
        from .lg_kini_repository import WEEK_NUTRIENTS,valid_number
        if not isinstance(targets,dict) or set(targets)-set(WEEK_NUTRIENTS): raise ValueError()
        if any(not valid_number(v) or v>1000000 for v in targets.values()): raise ValueError()
        nutrition={k:(nutrition[k] if isinstance(nutrition.get(k),dict) and nutrition[k].get('amount')==v else
            {'amount':float(v),'source_type':'configured'}) for k,v in targets.items()}
    compact = os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1','compact_v2'}
    diet_goal = dict(old).get('diet_goal') if old else None
    if compact:
        if goals is not None:
            # The shared onboarding wizard sends these established display names.
            # Persist only the same five canonical compact goal codes.
            aliases={'영양 균형':'balanced_nutrition','체중·열량 관리':'weight_energy_management',
                     '나트륨 줄이기':'sodium_management','단백질 관리':'protein_management',
                     '채소 섭취 확대':'vegetable_intake'}
            goals=[aliases.get(goal,goal) for goal in goals]
            allowed={'vegetable_intake','protein_management','sodium_management','weight_energy_management',
                     'balanced_nutrition'}
            if len(goals)>1 or (goals and goals[0] not in allowed):
                raise ValueError('등록된 식사 관리 목표 중 하나를 선택해 주세요.')
            diet_goal=goals[0] if goals else None
        if 'reference_sex' in profile: profile['sex']=profile.pop('reference_sex')
        food=preferences.pop('food',[])
        preferences['food_preferences']={key:[x['value'] for x in food if x.get('kind')==kind]
                                         for kind,key in (('like','likes'),('dislike','dislikes'))}
        nutrition={('dietary_fiber_g' if k=='fiber_g' else k):{
            'amount':v.get('amount') if isinstance(v,dict) else v,
            'source':v.get('source',v.get('source_type','configured')) if isinstance(v,dict) else 'configured',
            'unit':'kcal' if k=='energy_kcal' else 'mg' if k=='sodium_mg' else 'g'} for k,v in nutrition.items()}
    values=(changes.get('name',old['name'] if old else None),changes.get('age',old['age'] if old else None),
        json.dumps(profile),status,json.dumps(allergy),json.dumps(preferences),json.dumps(nutrition),
        *((diet_goal,) if compact else ()), *health_values)
    with repo.db:
        if old:
            row=repo.db.execute('''UPDATE kini_private.members SET name=?,age=?,profile=?::jsonb,allergy_status=?,allergies=?::jsonb,
                preferences=?::jsonb,nutrition_targets=?::jsonb,updated_at=CURRENT_TIMESTAMP'''+
                (',diet_goal=?' if compact else '')+
                (',health_status=?,health_conditions=?::jsonb' if health_values else '')+
                ' WHERE account_id=? AND id=? RETURNING *', (*values,repo.account_id,identifier)).fetchone()
            if not row: raise PermissionError()
        else:
            row = repo.db.execute('''INSERT INTO kini_private.members
                (account_id,name,age,profile,allergy_status,allergies,preferences,nutrition_targets'''+
                (',diet_goal' if compact else '')+(',health_status,health_conditions' if health_values else '')+''')
                VALUES (?,?,?,?::jsonb,?,?::jsonb,?::jsonb,?::jsonb'''+(',?' if compact else '')+
                (',?,?::jsonb' if health_values else '')+') RETURNING *', (repo.account_id,*values)).fetchone()
            identifier = entity_id(row['id'])
    return jsonify(member_profile_view(stored_profile(row, include_feature_consents=True))),200 if old else 201


@api.post('/api/meal-records')
@scoped
def meal_save(repo,account):
    """Confirmed per-profile meal snapshots with revision and idempotency keys."""
    import hashlib
    from .lg_kini_repository import valid_number
    data=payload()
    if set(data)-{'household_id','member_id','meal_date','meal_slot','status','items','request_key','revision'}: raise ValueError()
    mid=entity_id(data['member_id']); repo.members([mid])
    day=str(date.fromisoformat(data['meal_date'])); slot=data['meal_slot']; status=data['status']
    items=data.get('items',[])
    if slot not in {'breakfast','lunch','dinner'} or status not in {'confirmed','skipped'}: raise ValueError()
    if not isinstance(items,list) or len(items)>20 or (status=='skipped' and items) or (status=='confirmed' and not items): raise ValueError()
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get('name'),str) or not 0<len(item['name'])<=160: raise ValueError()
        if not valid_number(item.get('quantity')) or not 0<item['quantity']<=100: raise ValueError()
        if item.get('quantity_type') not in {'servings','ratio'}: raise ValueError()
        if item['quantity_type']=='ratio' and item['quantity']>1: raise ValueError()
    # Nutrition supplied by a browser is not trusted as a verified intake.
    # Recompute from the current release/recipe, or store explicit pending facts.
    ids={ref for item in items if isinstance(ref:=obj(item.get('recipe_ref')).get('id'),str)}
    recipes={r['id']:r for r in repo.recipes(ids=sorted(ids))}
    from .lg_kini_recommendations import reference,fiber_from_ingredients
    from .lg_kini_repository import WEEK_NUTRIENTS, recipe_ingredient_ids
    ingredient_rows=repo.ingredients(include_images=False, ids=sorted(recipe_ingredient_ids(recipes.values())))
    from uuid import uuid5, NAMESPACE_URL
    from .lg_kini_repository import meal_snapshot
    key=uid(data['request_key'])
    clean=[]
    for index,item in enumerate(items):
        ref=obj(item.get('recipe_ref')); recipe=recipes.get(ref.get('id'))
        facts=dict.fromkeys(WEEK_NUTRIENTS)
        quantity=item['quantity']
        if recipe and ref==reference(recipe) and recipe.get('nutrition_status') != 'estimated':
            basis=recipe['nutrition_basis']
            servings=quantity if item['quantity_type']=='servings' else quantity*recipe['servings'] if recipe['servings'] else None
            if servings is not None and basis['unit']=='serving' and basis['amount']:
                facts={k:v*servings/basis['amount'] if v is not None else None for k,v in recipe['nutrition'].items()}
                fiber=fiber_from_ingredients(recipe,ingredient_rows)
                if facts['fiber_g'] is None and fiber is not None: facts['fiber_g']=fiber*servings
        else: recipe=None
        snapshot=meal_snapshot(str(uuid5(NAMESPACE_URL,key+'/'+str(index))),recipe['name'] if recipe else item['name'],
            quantity,item['quantity_type'],facts,recipe_ref=ref if recipe else None,
            basis={'source':'published_recipe','recipe_ref':ref,'quantity':quantity,'quantity_type':item['quantity_type']})
        snapshot['ingredients']=[]
        if recipe:
            scale=servings/recipe['servings'] if recipe.get('servings') else None
            snapshot['ingredients']=[{**line,'quantity_g':
                number(line.get('quantity_g'))*scale
                if number(line.get('quantity_g')) is not None and scale is not None else None}
                for line in recipe['ingredients']]
            if os.getenv('KINI_PRIVATE_STORAGE_VERSION') in {'compact_v1','compact_v2'}:
                snapshot['quantity']=servings
        clean.append(snapshot)
    items=clean
    key=uid(data['request_key']); digest=hashlib.sha256(json.dumps([mid,day,slot,status,items],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    with repo.db:
        # Serialize a household's writes using an existing account row. This
        # protects absent-slot inserts too, without adding a lock table.
        locked=repo.db.execute('SELECT settings FROM kini_private.accounts WHERE id=? FOR UPDATE',(repo.account_id,)).fetchone()
        from .private_deletion import assert_not_deleted
        account_settings=obj(locked['settings'])
        assert_not_deleted(repo,key,account_settings=account_settings)
        replay=repo.db.execute('SELECT id,payload_hash FROM kini_private.meals WHERE account_id=? AND member_id=? AND save_request_key=?',(repo.account_id,mid,server_key(key))).fetchone()
        if replay:
            if replay['payload_hash']!=digest: return jsonify(error='같은 저장 키로 다른 식사를 저장할 수 없습니다.'),409
            return jsonify(record_id=entity_id(replay['id']),status='saved',replayed=True)
        old=repo.db.execute('SELECT id,revision,save_request_key FROM kini_private.meals WHERE account_id=? AND member_id=? AND meal_date=? AND meal_slot=?',
            (repo.account_id,mid,day,slot)).fetchone()
        if old:
            if data.get('revision')!=old['revision']: return jsonify(error='식사 기록이 변경됐습니다. 다시 열어 주세요.'),409
            identifier=entity_id(old['id'])
            from .private_deletion import remember_replaced_request
            remember_replaced_request(repo,old['save_request_key'],account_settings=account_settings)
            repo.db.execute('''UPDATE kini_private.meals SET status=?,items=?::jsonb,feedback='{}'::jsonb,
                save_request_key=?,payload_hash=?,revision=revision+1,confirmed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                WHERE account_id=? AND id=?''',(status,items_json(items),server_key(key),digest,repo.account_id,identifier))
        else:
            row = repo.db.execute('''INSERT INTO kini_private.meals
                (account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
                VALUES (?,?,?,?,?,?::jsonb,?,?,CURRENT_TIMESTAMP) RETURNING id''',
                (repo.account_id,mid,day,slot,status,items_json(items),server_key(key),digest)).fetchone()
            identifier = entity_id(row['id'])
    return jsonify(record_id=identifier,status='saved'),201


@api.get('/api/data/status')
@scoped
def data_status(repo,account):
    return jsonify(dataset_mode='live_database',db_contract=CONTRACT,meal_feedback_enabled=False,
        catalog_projection='lg_kini_v2',authentication={'http_enforced':True},
        supabase={'automatic_export_enabled':False})


@api.get('/api/data-releases')
@scoped
def releases(repo,account):
    return jsonify(releases=[p for source in (recipe_source(),'mfds_food_csv') if (p:=repo.release(source))])


@api.get('/api/data-quality/summary')
@scoped
def quality(repo,account):
    if recipe_source() == '10000recipe':
        release = repo.release()
        if not release:
            return jsonify(recipes=0,estimated_cook_time_count=0,missing_cook_time_count=0,recipe_fiber_count=0)
        row = repo.db.execute('''SELECT count(*) AS recipes,
            count(*) FILTER (WHERE estimated_cook_time_minutes BETWEEN 1 AND 600) AS estimated_cook_time_count,
            count(*) FILTER (WHERE COALESCE(estimated_cook_time_minutes,0) NOT BETWEEN 1 AND 600) AS missing_cook_time_count,
            count(*) FILTER (WHERE COALESCE(nutrition->>'식이섬유_g',nutrition->>'fiber_g',nutrition->>'dietary_fiber_g') IS NOT NULL) AS recipe_fiber_count
            FROM public.recipes WHERE release_id=?''', (release['release_id'],)).fetchone()
        return jsonify(dict(row))
    recipes=repo.recipes()
    return jsonify(recipes=len(recipes),estimated_cook_time_count=sum(r['cook_time_status']=='estimated' for r in recipes),
        missing_cook_time_count=sum(r['cook_time_minutes'] is None for r in recipes),
        recipe_fiber_count=sum(r['nutrition']['fiber_g'] is not None for r in recipes))


@api.get('/api/data/inventory/recipes')
@scoped
def inventory_recipes(repo,account):
    from .inventory_recipes import (
        COLD_STORAGE_TYPES, UNCONFIRMED_LINKS, inventory_review_key, is_inventory_dessert, match_catalog_recipe_stock,
    )
    from .lg_kini_recommendations import verified_grams
    from .lg_kini_repository import recipe_ingredient_ids

    view=request.args.get('view','full')
    if view not in {'full','summary'}: raise ValueError('목록 표시 형식을 확인해 주세요.')
    available = defaultdict(Decimal)
    unknown_weight = set()
    today = kst_today()
    stock, release = repo.inventory_recipe_inputs()
    for lot in stock:
        if lot['storage_type'] not in COLD_STORAGE_TYPES or (
            lot['expires_on'] and date.fromisoformat(str(lot['expires_on'])) < today
        ):
            continue
        grams = verified_grams(lot)
        if grams is None:
            unknown_weight.add(lot['ingredient_id'])
        else:
            available[lot['ingredient_id']] += Decimal(str(grams))
    stock_ids = available.keys() | unknown_weight

    ready, review = [], []
    recipes = repo.inventory_recipe_candidates(sorted(stock_ids), release)
    catalog = repo.ingredients(include_images=False, ids=sorted(recipe_ingredient_ids(recipes)))
    for recipe in recipes:
        lines = []
        for line in recipe['ingredients']:
            ingredient = catalog.get(line['ingredient_id'], {})
            lines.append({
                **line,
                'ingredient_label': ingredient.get('name') or line['name'] or line.get('original_text'),
                'storage_type': ingredient.get('storage_type'),
            })
        if not any(line['ingredient_id'] in stock_ids and line['mapping_status'] not in UNCONFIRMED_LINKS
                   for line in lines):
            continue
        scale = Decimal(1) / Decimal(str(recipe['servings'])) if recipe['servings'] else None
        match = match_catalog_recipe_stock(lines, available, unknown_weight, scale=scale)
        target = review if match['missing'] or match['unverified'] else ready
        if view == 'summary':
            from .lg_kini_repository import recipe_summary
            recipe = recipe_summary(recipe)
        target.append({**recipe, 'external_id': recipe['id'], **match})
    ready.sort(key=lambda item: is_inventory_dessert(item['name'], item.get('category')))
    review.sort(key=inventory_review_key)
    return jsonify(catalog_available=bool(recipes), ready=ready[:10], needs_review=review[:10])


def cooking_response(result, status=200):
    from .pre_cooking_substitutions import META
    ingredients = []
    for line in result['ingredients']:
        plan = line.get(META)
        if isinstance(plan, dict) and 'evidence' in plan:
            line = {**line, META: {key: value for key, value in plan.items() if key != 'evidence'}}
        ingredients.append(line)
    return jsonify({**result, 'ingredients': ingredients}), status


@api.post('/api/cooking-sessions')
@scoped
def cooking_create(repo,account):
    from .lg_kini_cooking import CookingWeightError, create
    try:
        return cooking_response(create(repo,payload()), 201)
    except CookingWeightError as error:
        return jsonify(error=str(error), code='cooking_weight_confirmation_required'),400


@api.post('/api/recommendations/<request_id>/pre-cooking-substitutions')
@scoped
def pre_cooking_candidates(repo, account, request_id):
    from .pre_cooking_substitutions import candidates
    from .recommendation_api import meal_planning_dependencies
    data = payload()
    if set(data) - {'recipe_id', 'source_ingredient_id', 'stage', 'work_token', 'planned_servings', 'preparation_token','food_choices'}:
        raise ValueError()
    return jsonify(candidates(repo, str(request_id), data['recipe_id'], data['source_ingredient_id'],
        stage=data.get('stage', 'cache'), work_token=data.get('work_token'), servings=data.get('planned_servings'),
        dependencies=meal_planning_dependencies, cache=current_app.config.get('B_PRE_COOKING_CACHE'),
        search=current_app.config.get('B_PUBLIC_FOOD_SEARCH'), preparation_token=data.get('preparation_token'),food_choices=data.get('food_choices')))


@api.post('/api/recommendations/<request_id>/pre-cooking-substitutions/preview')
@scoped
def pre_cooking_preview(repo, account, request_id):
    from .pre_cooking_substitutions import preview
    from .recommendation_api import meal_planning_dependencies
    data = payload()
    if set(data) - {'recipe_id', 'selection_token', 'planned_servings', 'preparation_token', 'alternative_preparation_token','food_choices','stage'}: raise ValueError()
    return jsonify(preview(repo, str(request_id), data['recipe_id'], data['selection_token'],
        servings=data.get('planned_servings'), cache=current_app.config.get('B_PRE_COOKING_CACHE'),
        preparation_token=data.get('preparation_token'), alternative_preparation_token=data.get('alternative_preparation_token'), dependencies=meal_planning_dependencies,food_choices=data.get('food_choices'),stage=data.get('stage','generate')))


@api.post('/api/recommendations/<request_id>/preparation')
@scoped
def pre_cooking_preparation(repo, account, request_id):
    from .pre_cooking_preparation import endpoint
    from .substitution_search import PublicEvidenceCache
    data = payload()
    if set(data) - {'recipe_id','action','target','selection_token','preparation_token','confirmation','line_index','ingredient_id'}:
        raise ValueError()
    cache = current_app.config.get('B_PRE_COOKING_CACHE')
    return jsonify(endpoint(repo, str(request_id), cache=cache if cache is not None else PublicEvidenceCache(), **data))


@api.get('/api/cooking-sessions/<session_id>')
@scoped
def cooking_get(repo,account,session_id):
    from .lg_kini_cooking import session
    result=session(repo,session_id)
    from .historical_references import archived_cooking
    if archived_cooking(repo,session_id):
        result.update(catalog_reference_status='archived_unavailable', requires_new_recommendation=True)
    return cooking_response(result)


@api.post('/api/cooking-sessions/<session_id>/ingredients')
@scoped
def cooking_change(repo,account,session_id):
    from .lg_kini_cooking import change
    return cooking_response(change(repo,session_id,payload()))


@api.post('/api/cooking-sessions/<session_id>/complete')
@scoped
def cooking_complete(repo,account,session_id):
    from .lg_kini_cooking import complete
    return cooking_response(complete(repo,session_id,payload()), 201)


@api.post('/api/data/inventory/events')
@scoped
def event_create(repo,account):
    from .lg_kini_cooking import event_create
    return jsonify(event_create(repo,payload())),201


@api.post('/api/data/inventory/events/<event_id>/confirm')
@scoped
def event_confirm(repo,account,event_id):
    from .lg_kini_cooking import confirm_event
    return jsonify(confirm_event(repo,event_id,payload()))


@api.post('/api/data/inventory/events/<event_id>/reject')
@scoped
def event_reject(repo,account,event_id):
    with repo.db:
        row=repo.db.execute('SELECT status FROM kini_private.inventory_events WHERE account_id=? AND id=? FOR UPDATE',(repo.account_id,inventory_event_id(event_id))).fetchone()
        if not row: raise PermissionError()
        if row['status']!='pending': raise ValueError('이미 반영된 출고는 취소할 수 없습니다.')
        repo.db.execute("UPDATE kini_private.inventory_events SET status='rejected' WHERE account_id=? AND id=?",(repo.account_id,inventory_event_id(event_id)))
    return jsonify(event_id=inventory_event_id(event_id),status='rejected')


@api.get('/api/recipes/<path:recipe_id>/instructions')
@scoped
def instructions(repo,account,recipe_id):
    r=next(iter(repo.recipes(ids=[recipe_id])),None)
    if not r: raise ValueError()
    from .lg_kini_recommendations import reference
    ref=reference(r)
    return jsonify(recipe_id=recipe_id,status='linked' if r['steps'] else 'unavailable',steps=r['steps'],
        available=bool(r['steps']),source=ref['source'],external_id=r['id'],release_id=ref['release_id'])


@api.post('/api/cooking-sessions/<session_id>/dialogue')
@scoped
def cooking_dialogue(repo,account,session_id):
    from .lg_kini_cooking import cooking_draft,dialogue_context
    from .cooking_dialogue import advance
    from .cooking_dialogue_ai import understand,select_step,understand_capture
    draft, recipe = cooking_draft(repo, session_id)
    if draft['status'] == 'cancelled':
        return jsonify(error='이미 취소한 조리입니다. 메뉴를 다시 추천받아 주세요.', code='cooking_not_active'), 409
    if draft['status']!='active': return jsonify(error='이미 완료한 조리입니다.',code='cooking_not_active'),409
    if draft.get('cooking_review'):
        return jsonify(error='조리 요약을 이미 저장했어요. 식사 완료를 알려 주세요.',code='cooking_review_saved'),409
    value=CookingDialogueInput.model_validate(payload())
    people = repo.members(repo.cooking_scope(draft['request_id'])['participant_ids'])
    context = dialogue_context(repo, draft, recipe=recipe, people=people)
    if value.purpose == 'change_tracking':
        from .cooking_context_ai import public_spellings
        from .family_meals import known_food_conflict
        context['base_ingredients'] = list(context['ingredients'])
        # Only speech/text matching requires the full dictionary. Existing changes
        # and conversation pointers on resume must still be validated.
        changes = value.state.capture.changes if value.state and value.state.capture else []
        memory = value.state.conversation_context if value.state else None
        linked = {c.ingredient_id for c in changes}
        linked.update(c.replacement_source_id for c in changes if c.replacement_source_id is not None)
        if memory:
            linked.update(t.ingredient_id for t in [memory.pending_question, memory.last_target,
                                                    *memory.quantity_skipped] if t)
        if value.action == 'utterance' or linked:
            sql, args = 'SELECT id,name FROM public.ingredients', ()
            if value.action != 'utterance':
                args = tuple(linked)
                sql += ' WHERE id IN (' + ','.join('?' for _ in args) + ')'
            rows = repo.db.execute(sql + ' ORDER BY id', args)
            context['ingredients'] = [{'ingredient_id': i['id'], 'name': i['name'], 'aliases': [i['name']]} for i in rows]
        context['public_spellings'] = public_spellings
        context['participants'] = people
        context['blocked_ids'] = []
        context['safety_check'] = lambda ingredient: any(known_food_conflict(repo.db, p, [ingredient['name']], ingredient['ingredient_id']) for p in people)
    return jsonify(advance(context,value,interpret=understand,select_step=select_step,interpret_capture=understand_capture,
        state_factory=CookingState,quantity_factory=CookingDraft))


@api.get('/api/ingredients/search')
@scoped
def ingredient_search(repo,account):
    query=request.args.get('q','').strip()
    if not 0<len(query)<=150: raise ValueError()
    # Search metadata in SQL: never transfer the entire nutrition/details
    # catalog to find thirty labels. Escape LIKE metacharacters as literals.
    pattern = '%' + query.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
    rows = repo.db.execute('''SELECT id,name,category,image_url FROM public.ingredients
        WHERE lower(name) LIKE lower(?) ESCAPE '!' ORDER BY id LIMIT 30''', (pattern,))
    return jsonify(ingredients=[{'id':r['id'],'ingredient_id':r['id'],
        'canonical_name':r['name'],'category':r['category'],'image_url':r['image_url']} for r in rows])


def _match_inventory_name(repo, raw_name):
    from .recipe_combinations import canonical
    ingredients=repo.db.execute('SELECT id,name FROM public.ingredients ORDER BY id').fetchall()
    name=canonical(raw_name)
    # Preparation labels can share a canonical name (e.g. 양파 and 양파 (건조)).
    # A user-entered catalog name must select its own ingredient before aliases.
    rows=[r for r in ingredients if raw_name.strip()==r['name']]
    if not rows:
        rows=[r for r in ingredients if name==canonical(r['name'])]
    if not rows and name=='계란':
        rows=[r for r in ingredients if r['name']=='달걀']
    return rows[0] if len(rows)==1 else None


@api.post('/api/inventory/normalize')
@scoped
def normalize(repo,account):
    from .recommendation_models import InventoryNormalizeRequest
    from .unit_conversion import convert_quantity
    value=InventoryNormalizeRequest.model_validate(payload())
    row=_match_inventory_name(repo, value.name)
    conversion=convert_quantity(repo.db,value.quantity,value.unit,row['id'] if row else None,
        package_capacity=value.package_capacity.model_dump() if value.package_capacity else None,
        input_status=value.input_status,preparation_state=value.preparation_state)
    return jsonify(ingredient={'ingredient_id':row['id'] if row else None,'canonical_name':row['name'] if row else None,
        'match_status':'matched' if row else 'unmatched','warning':None if row else '표준 재료명을 선택해 주세요.'},
        conversion=conversion,requires_confirmation=not row or conversion['quantity_status']!='EXACT')


@api.get('/api/nutrition')
@scoped
def ingredient_nutrition(repo,account):
    from .lg_kini_repository import nutrients
    ingredient_id = request.args.get('ingredient_id')
    if ingredient_id:
        rows = repo.db.execute(
            'SELECT id, name, nutrition FROM public.ingredients WHERE id = ?', (ingredient_id,),
        ).fetchall()
    else:
        rows = repo.db.execute(
            'SELECT id, name, nutrition FROM public.ingredients WHERE name = ? LIMIT 2',
            (request.args.get('food_name'),),
        ).fetchall()
    if len(rows) != 1:
        return jsonify(error='표준 식재료 하나를 선택해 주세요.'), 404
    row = rows[0]
    facts, basis, unit = nutrients(row['nutrition'])
    return jsonify(ingredient_id=row['id'],food_name=row['name'],**facts,serving_size=f'{basis:g} {unit}' if basis else '기준 미확인',
        source='DB 식재료 영양',match_note='현재 DB의 해당 식재료와 기준량을 조회했습니다. 개별 제품 영양은 확인이 필요합니다.')


@api.put('/api/data/inventory/items/<item_id>/capacity')
@scoped
def capacity(repo,account,item_id):
    from .quantity_models import CapacityConfirmation
    from .lg_kini_cooking import save_lot_capacity
    value=CapacityConfirmation.model_validate(payload())
    capacity = value.package_capacity.model_dump()
    with repo.db:
        save_lot_capacity(repo, inventory_item_id(item_id), capacity)
    return jsonify(inventory_item_id=inventory_item_id(item_id),package_capacity=capacity,stock_quantity_unchanged=True)


@api.post('/api/inventory/usage-preview')
@scoped
def usage(repo,account):
    from .quantity_models import QuantityInput
    from .unit_conversion import convert_quantity
    from .lg_kini_repository import nutrients,WEEK_NUTRIENTS
    data=payload(); item_id=inventory_item_id(data.pop('inventory_item_id'))
    value=QuantityInput.model_validate(data)
    item=next((i for i in repo.inventory() if i['id']==item_id),None)
    if not item: raise PermissionError()
    package=value.package_capacity.model_dump() if value.package_capacity else obj(item['weight_info']).get('package_capacity')
    conversion=convert_quantity(repo.db,value.quantity,value.unit,item['ingredient_id'],package_capacity=package,
        input_status=value.input_status,preparation_state=value.preparation_state)
    ingredient=repo.db.execute('SELECT nutrition FROM public.ingredients WHERE id=?',
                               (item['ingredient_id'],)).fetchone()
    values=dict.fromkeys(WEEK_NUTRIENTS)
    if ingredient:
        facts,basis,unit=nutrients(ingredient['nutrition'])
        if basis and conversion['quantity'] is not None and conversion['unit']==unit:
            values={n:v*conversion['quantity']/basis if v is not None else None for n,v in facts.items()}
    missing=[n for n,v in values.items() if v is None]
    return jsonify(inventory_item_id=item_id,conversion=conversion,nutrition_per_usage=values,
        nutrition_status='pending' if len(missing)==len(values) else 'partially_available' if missing else 'calculated',
        nutrition_is_estimated=conversion['quantity_status'] in {'SYSTEM_ESTIMATED','USER_ESTIMATED'},pending_nutrients=missing,
        nutrition_pending_reason='nutrition_or_conversion_missing' if missing else None,
        message='입력 사용량으로 계산한 영양입니다. 미확인 값은 비워 두었습니다.')


@api.post('/api/cooking-sessions/<session_id>/substitutions')
@scoped
def cooking_substitutions(repo,account,session_id):
    from .lg_kini_cooking import substitution_candidates
    data=payload()
    if set(data)!={'source_ingredient_id','goal'}: raise ValueError()
    result=substitution_candidates(repo,session_id,data['source_ingredient_id'],data['goal'])
    for c in result['candidates']: c.pop('_ingredients',None)
    return jsonify(result)


@api.post('/api/cooking-sessions/<session_id>/substitutions/apply')
@scoped
def apply_substitution(repo,account,session_id):
    from .lg_kini_cooking import substitution_candidates,lock_account,session
    from .lg_kini_cooking_review import stored_review
    data=payload()
    if set(data)!={'source_ingredient_id','target_ingredient_id','goal','snapshot','confirmed'} or data['confirmed'] is not True: raise ValueError()
    with repo.db:
        lock_account(repo)
        if stored_review(session(repo, session_id)):
            raise ValueError('확정한 조리 요약은 대체안으로 덮어쓸 수 없습니다.')
        result=substitution_candidates(repo,session_id,data['source_ingredient_id'],data['goal'])
        if data['snapshot']!=result['snapshot']: return jsonify(error='조리안 또는 대체 조건이 바뀌었습니다. 다시 조회해 주세요.'),409
        choice=next((c for c in result['candidates'] if c['ingredient_id']==data['target_ingredient_id']),None)
        if choice is None: raise ValueError('검토된 대체안이 아닙니다.')
        from .cooking_storage import update_ingredients
        update_ingredients(repo, uid(session_id), choice['_ingredients'])
    return cooking_response(session(repo,session_id))


@api.post('/api/cooking-sessions/<session_id>/substitutions/evidence')
@scoped
def substitution_evidence(repo,account,session_id):
    from .lg_kini_cooking import substitution_candidates
    from .substitution_search import TavilyPublicFoodSearch
    from .family_meals import inspect_payload
    from .recommendation_api import meal_planning_dependencies
    data=payload()
    if set(data)!={'source_ingredient_id','target_ingredient_id','goal'}: raise ValueError()
    result=substitution_candidates(repo,session_id,data['source_ingredient_id'],data['goal'])
    choice=next((c for c in result['candidates'] if c['ingredient_id']==data['target_ingredient_id']),None)
    if choice is None: raise ValueError()
    inspector,_=meal_planning_dependencies()
    inspect_payload({'public_food_name':choice['name']},inspector)
    search=current_app.config.get('B_PUBLIC_FOOD_SEARCH') or TavilyPublicFoodSearch()
    return jsonify(search.search(choice['name']))


# Register authenticated operational adapters before the blueprint is mounted.
from . import lg_kini_external_meals, lg_kini_readiness  # noqa: E402,F401


@api.post('/api/cooking-sessions/<session_id>/cancel')
@scoped
def cooking_cancel(repo, account, session_id):
    from .lg_kini_cooking_review import CookingReviewError, cancel_cooking
    try:
        return jsonify(cancel_cooking(repo, session_id, payload()))
    except CookingReviewError as error:
        return jsonify(error=str(error), code=error.code), error.status


@api.post('/api/cooking-sessions/<session_id>/review')
@scoped
def cooking_review_save(repo, account, session_id):
    from .lg_kini_cooking_review import CookingReviewError, save_review
    try:
        return jsonify(save_review(repo, session_id, payload()))
    except CookingReviewError as error:
        return jsonify(error=str(error), code=error.code), error.status


@api.post('/api/cooking-sessions/<session_id>/eat')
@scoped
def cooking_review_eat(repo, account, session_id):
    from .lg_kini_cooking_review import CookingReviewError, eat_review
    try:
        return jsonify(eat_review(repo, session_id, payload())), 201
    except CookingReviewError as error:
        return jsonify(error=str(error), code=error.code), error.status


@api.route('/api/reports/period/<kind>', methods=['GET','POST'])
@scoped
def period_report(repo, account, kind):
    from app.report.meal_report_service import build_reports
    from .lg_kini_period_reports import ReportSource
    if os.getenv('KINI_PERIOD_REPORTS_ENABLED') != '1':
        return jsonify(error='기간 보고서 연결이 아직 활성화되지 않았어요.', code='period_reports_disabled'),503
    allowed = {'household_id', 'member_id', 'estimate_policy'}
    if (kind not in ('weekly', 'monthly') or set(request.args)-allowed
            or any(len(request.args.getlist(k)) != 1 for k in request.args)):
        raise ValueError()
    data=dict(request.args) if request.method=='GET' else payload()
    if request.method=='POST':
        if set(data)-{'member_id','estimate_policy','report_ai_consent'} or data.get('report_ai_consent') is not True:
            return jsonify(error='보고서 AI 해설의 외부 전달 안내를 확인하고 동의해 주세요.'),403
    mid = entity_id(data['member_id'])  # one member per bounded request
    if request.method == 'POST' and not repo.member_feature_consent(mid, 'report_ai'):
        return jsonify(error='이 구성원의 상세 보기에서 보고서 AI 해설 동의를 설정하거나 갱신해 주세요.',code='report_consent_required'),403
    policy = data.get('estimate_policy', 'reference')
    if policy not in ('reference', 'exclude'):
        raise ValueError('추정값 포함 방식을 명시해 주세요.')
    writer=None
    if (request.method=='POST' and os.getenv('KINI_PERIOD_REPORT_AI_ENABLED')=='1'
            and os.getenv('KINI_B_EXTERNAL_APPROVED')=='1' and os.getenv('KINI_B_AI_MODE')=='real'):
        from .period_report_ai import RuntimeReportWriter
        writer=RuntimeReportWriter(p['name'] for p in repo.members())
    repo.db.execute('SET TRANSACTION READ ONLY')
    values = build_reports(kind, ReportSource(repo), repo.account_id, mid,
                           today=kst_today(), writer=writer, policy=policy)
    return jsonify(reports=values, persisted=False, automatic_generation=False,
                   external_meals_included=True,
                   notice='끼니가 지정된 외식은 해당 끼니에 합산해요. 기존 끼니 미지정 외식은 별도로 표시해요.')


@api.route('/api/meal-reminders', methods=['GET', 'POST'])
@scoped
def meal_reminders(repo, account):
    from datetime import datetime, timezone
    from .lg_kini_reminders import configuration, evaluate, active, ReminderStoreError
    config = configuration()
    if config is None:
        return jsonify(enabled=False, reminders=[], code='reminder_policy_pending')
    if request.method == 'GET':
        if set(request.args)-{'household_id'} or any(len(request.args.getlist(k)) != 1 for k in request.args):
            raise ValueError()
    elif set(payload())-{'household_id'}:
        raise ValueError()
    now = datetime.now(timezone.utc)
    try:
        with repo.db:
            if request.method == 'POST':
                result = evaluate(repo, config, now=now)
                if result.hold_reason or any(d.outcome == 'hold' and d.reason != 'draft_in_progress' for d in result.decisions):
                    raise ReminderStoreError()
            reminders = active(repo, config, now=now)
        return jsonify(enabled=True, reminders=reminders,
                       voice_delivery_enabled=os.getenv('KINI_REMINDER_VOICE_ENABLED') == '1')
    except ReminderStoreError:
        return jsonify(error='식사 알림 상태를 확인하지 못했어요. 잠시 후 다시 시도해 주세요.',
                       code='reminder_storage_unavailable'),503


@api.post('/api/meal-reminders/respond')
@scoped
def meal_reminder_response(repo, account):
    from datetime import datetime, timezone
    from app.meal_record.meal_reminders import MealKey, respond
    from .lg_kini_reminders import configuration, ReminderStore, ReminderStoreError
    from .lg_kini_cooking import lock_account, digest
    config = configuration()
    if config is None:
        return jsonify(error='식사 알림 정책 확인이 필요해요.', code='reminder_policy_pending'),503
    data = payload()
    if (set(data)-{'household_id','member_id','meal_date','meal_slot','action','attempt'}
            or type(data.get('attempt')) is not int or data['attempt'] < 1):
        raise ValueError()
    mid = entity_id(data['member_id']); repo.members([mid])
    key = MealKey(repo.account_id, mid, date.fromisoformat(data['meal_date']), data['meal_slot'])
    now = datetime.now(timezone.utc)
    from app.meal_record.meal_reminders import KST
    if key.meal_date != now.astimezone(KST).date():
        return jsonify(error='지난 날짜 알림은 기록 화면에서 확인해 주세요.'),409
    try:
        with repo.db:
            lock_account(repo)
            store = ReminderStore(repo, draft_policy=config['draft'])
            store.meal_status(key)  # runtime responses fail closed on a source outage
            result = respond(store, key,
                             data['action'], attempt=data['attempt'], now=now)
            if not result.accepted:
                if result.reason in ('store_unavailable','status_unavailable'):
                    raise ReminderStoreError()
                return jsonify(accepted=False, reason=result.reason),409
            if result.skip_request:
                # Explicit not-eaten confirmation and reminder transition commit
                # together. Never overwrite a concurrently confirmed meal/draft.
                old = repo.db.execute('''SELECT id FROM kini_private.meals WHERE account_id=?
                    AND member_id=? AND meal_date=? AND meal_slot=?''',
                    (repo.account_id, mid, str(key.meal_date), key.meal_slot)).fetchone()
                if old:
                    raise ValueError('기존 식사 기록을 먼저 확인해 주세요.')
                repo.db.execute('''INSERT INTO kini_private.meals
                    (account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
                    VALUES (?,?,?,?,'skipped','[]'::jsonb,?,?,CURRENT_TIMESTAMP)''',
                    (repo.account_id, mid, str(key.meal_date), key.meal_slot,
                     server_key(result.skip_request['request_key']), digest(result.skip_request)))
        return jsonify(accepted=True, reason=result.reason, record_context=result.record_context)
    except ReminderStoreError:
        return jsonify(error='응답을 저장하지 못했어요. 다시 확인해 주세요.', code='reminder_storage_unavailable'),503


from . import meal_reminder_voice_api  # noqa: E402,F401
from . import private_deletion_api  # noqa: E402,F401
