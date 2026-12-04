"""미기록 식사 알림(SCR-NOTICE-01)과 먹은 음식 기록(SCR-INTAKE-01)의 서버 측 흐름 (담당: 조민준).

07_화면설계서의 SCR-INTAKE-01 번호와 대응한다.
 [1] 날짜·끼니·구성원·집밥/외식 모드  → start_intake (알림 문맥으로 채움, 냉장고 변화 없으면 외식·직접 입력 모드)
 [2] 텍스트·사진 입력                  → set_food_input
 [3] 외식 기준(무엇을 먹었는지)         → run_analysis (OpenAI 추정, 사용자가 누를 때만)
 [4] 구성원별 섭취량(인분·비율)          → set_member_intake
 [5] 영양정보 상태·반영 대기 사유        → summary()['members'][].nutrition
 [6] 먹지 않음·저장 전 요약·확인하고 저장 → mark_not_eaten / summary / confirm_and_save(confirmed=True)
 [7] 저장 결과 확인 중·다시 확인·재시도  → recheck / retry_save (같은 요청 식별자)
 [8] 저장된 기록·영양 현황 이동          → summary()['next']
식사 기록은 사용자의 최종 확인 없이는 만들지 않는다(FR-073). 미기록을 먹지 않음으로 바꾸지 않는다(FR-075).
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import threading
from typing import Iterable, Mapping, Protocol
import uuid

from .fridge_activity import FridgeActivity
from .meal_analysis import (DISCLAIMER, NUTRIENT_LABELS, NUTRIENTS, HealthProfile, MealAnalysis, MealAnalyzer,
                            MealInput, MealInputError, analyze_meal, prepare_input)
from .meal_reminders import MEAL_SLOTS, SLOT_LABELS, ReminderIntent, to_kst

MODES = ('home', 'eating_out')
MODE_LABELS = {'home': '집밥', 'eating_out': '외식·직접 입력'}
ACTION_LABELS = {'record': '기록하기', 'not_eaten': '먹지 않았어요', 'later': '나중에', 'decline': '이 식사 알림 그만'}


class IntakeError(ValueError):
    """화면 입력 오류. field는 오류를 표시할 항목, message는 한국어 안내."""

    def __init__(self, code: str, message: str, field: str | None = None):
        super().__init__(message)
        self.code, self.message, self.field = code, message, field

    def to_dict(self) -> dict:
        return {'code': self.code, 'message': self.message, 'field': self.field}


class MealSaveUnknown(Exception):
    """저장 요청의 결과를 알 수 없음(시간 초과·연결 끊김). 완료·미저장으로 단정하지 않는다."""


class MealSaveRejected(Exception):
    """저장소가 요청을 확실히 거절함(저장되지 않음)."""


# ---------------------------------------------------------------- SCR-NOTICE-01 알림 카드

def build_notice(intent: ReminderIntent, activity: FridgeActivity | None, member_name: str | None = None) -> dict:
    """미기록 안내 의도에 냉장고 변화 판단을 붙여 알림 카드로 만든다. 표시·재생은 화면 담당이 한다."""
    slot = SLOT_LABELS[intent.key.meal_slot]
    who = f'{member_name}님의 ' if member_name else ''
    status = activity.status if activity else 'unknown'
    if status == 'unchanged':
        body = f'{who}{slot} 기록이 아직 없어요. 냉장고 재료는 쓰지 않으신 것 같아요. 무엇을 드셨는지 글이나 사진으로 알려 주세요.'
        mode, inputs = 'eating_out', ['text', 'photo']
    elif status == 'changed':
        names = ', '.join(r.name for r in activity.removed[:3])
        body = f'{who}{slot} 기록이 아직 없어요. 냉장고에서 {names}을(를) 꺼내셨네요. 드신 음식을 기록할까요?'
        mode, inputs = 'home', ['text', 'photo', 'voice']
    else:
        body = f'{who}{slot} 기록이 아직 없어요. 드신 음식을 기록할까요?'
        mode, inputs = None, ['text', 'photo', 'voice']
    return {**intent.to_dict(), 'member_name': member_name, 'title': f'{slot} 기록 알림', 'body': body,
            'fridge': activity.to_dict() if activity else None, 'suggested_mode': mode, 'input_options': inputs,
            'action_labels': {a: ACTION_LABELS[a] for a in intent.to_dict()['actions']},
            'record_context': {**intent.record_context, 'suggested_mode': mode}}


# ---------------------------------------------------------------- 기록 초안

@dataclass(frozen=True)
class MemberIntake:
    member_id: str
    state: str | None = None          # None(미입력) | ate | not_eaten
    quantity: float | None = None
    quantity_type: str | None = None  # servings | ratio
    ratio_basis: str | None = None    # one_serving | whole_dish (ratio일 때)
    total_servings: float | None = None


@dataclass(frozen=True)
class IntakeDraft:
    draft_id: str
    household_id: str
    meal_date: date
    meal_slot: str
    mode: str
    members: tuple[MemberIntake, ...]
    source: str = 'direct'
    reminder_intent_id: str | None = None
    fridge: Mapping | None = None
    food_text: str | None = None
    has_photo: bool = False
    analysis: MealAnalysis | None = None
    menu_name: str | None = None
    request_key: str | None = None     # 첫 저장 요청 때 만들고 다시 확인·재시도에 그대로 쓴다
    save_state: str = 'editing'        # editing | saving | checking | saved | unsaved
    save_message: str | None = None
    saved_rows: tuple = ()
    revision: int = 1
    _input: MealInput | None = field(default=None, repr=False, compare=False)


def _num(value, name) -> float:
    if isinstance(value, bool):
        raise IntakeError('number_invalid', '숫자로 입력해 주세요.', name)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise IntakeError('number_invalid', '숫자로 입력해 주세요.', name) from None
    if not math.isfinite(number):
        raise IntakeError('number_invalid', '숫자로 입력해 주세요.', name)
    return number


def _editable(draft: IntakeDraft):
    if draft.save_state in ('saving', 'checking', 'saved'):
        raise IntakeError('locked', '저장 중이거나 저장된 기록은 이 화면에서 바꿀 수 없어요.', 'save')


def start_intake(context: Mapping, member_ids: Iterable, *, allowed_member_ids: Iterable, mode: str | None = None) -> IntakeDraft:
    """알림의 record_context 또는 직접 입력 문맥으로 초안을 연다([1]). 다른 가구 구성원은 받지 않는다."""
    try:
        meal_date = date.fromisoformat(str(context.get('meal_date')))
    except ValueError:
        raise IntakeError('date_required', '식사 날짜를 확인해 주세요.', 'meal_date') from None
    slot = context.get('meal_slot')
    if slot not in MEAL_SLOTS:
        raise IntakeError('slot_required', '아침·점심·저녁 중 끼니를 골라 주세요.', 'meal_slot')
    household = str(context.get('household_id') or '').strip()
    if not household:
        raise IntakeError('household_required', '가구 정보를 확인할 수 없어요. 다시 로그인해 주세요.', 'household')
    allowed = {str(m) for m in allowed_member_ids}
    members = list(dict.fromkeys(str(m) for m in member_ids))
    if not members:
        raise IntakeError('member_required', '누가 먹었는지 구성원을 골라 주세요.', 'members')
    if any(m not in allowed for m in members):
        raise IntakeError('member_forbidden', '선택한 구성원의 기록 권한이 없어요.', 'members')
    mode = mode or context.get('suggested_mode') or 'home'
    if mode not in MODES:
        raise IntakeError('mode_invalid', '집밥 또는 외식을 골라 주세요.', 'mode')
    return IntakeDraft(str(uuid.uuid4()), household, meal_date, slot, mode, tuple(MemberIntake(m) for m in members),
                       'meal_reminder' if context.get('source') == 'meal_reminder' else 'direct',
                       context.get('reminder_intent_id'), context.get('fridge'))


def set_mode(draft: IntakeDraft, mode: str) -> IntakeDraft:
    _editable(draft)
    if mode not in MODES:
        raise IntakeError('mode_invalid', '집밥 또는 외식을 골라 주세요.', 'mode')
    return replace(draft, mode=mode, revision=draft.revision + 1)


def set_food_input(draft: IntakeDraft, text: str | None = None, image: bytes | None = None) -> IntakeDraft:
    """[2] 텍스트·사진 입력. 입력이 바뀌면 이전 분석은 버린다. 사진은 메모리에만 두고 파일로 저장하지 않는다."""
    _editable(draft)
    try:
        meal_input = prepare_input(text, image)
    except MealInputError as exc:
        raise IntakeError(exc.code, exc.message, 'food_input') from None
    return replace(draft, food_text=meal_input.text, has_photo=meal_input.has_image, analysis=None,
                   menu_name=meal_input.text, _input=meal_input, revision=draft.revision + 1)


def run_analysis(draft: IntakeDraft, profiles: Iterable[HealthProfile], analyzer: MealAnalyzer) -> IntakeDraft:
    """[3] 사용자가 '분석'(또는 실패 후 '다시 분석')을 누를 때만 호출한다. 분석이 끝나면 사진은 메모리에서도 버린다."""
    _editable(draft)
    if draft._input is None:
        raise IntakeError('input_required', '먹은 음식을 글로 쓰거나 사진을 올려 주세요.', 'food_input')
    wanted = {m.member_id for m in draft.members}
    selected = [p for p in profiles if p.member_id in wanted]
    analysis = analyze_meal(draft._input, selected, analyzer)
    menu = draft.food_text
    if analysis.status == 'completed' and analysis.foods:
        menu = ', '.join(f.name for f in analysis.foods)[:160]
    kept_input = draft._input if analysis.status != 'completed' else MealInput(draft._input.text)
    return replace(draft, analysis=analysis, menu_name=menu or draft.menu_name, _input=kept_input,
                   revision=draft.revision + 1)


def set_menu_name(draft: IntakeDraft, name: str) -> IntakeDraft:
    """AI가 고른 이름이 틀리면 사용자가 직접 고친다(FR-081)."""
    _editable(draft)
    name = name.strip() if isinstance(name, str) else ''
    if not 1 <= len(name) <= 160:
        raise IntakeError('menu_required', '메뉴 이름을 1~160자로 입력해 주세요.', 'menu_name')
    return replace(draft, menu_name=name, revision=draft.revision + 1)


def _member(draft: IntakeDraft, member_id) -> int:
    for i, m in enumerate(draft.members):
        if m.member_id == str(member_id):
            return i
    raise IntakeError('member_forbidden', '이 기록에 없는 구성원이에요.', 'members')


def set_member_intake(draft: IntakeDraft, member_id, quantity, quantity_type: str = 'servings',
                      ratio_basis: str | None = None, total_servings=None) -> IntakeDraft:
    """[4] 구성원별 실제 섭취량. 균등 배분하지 않고 각자 값을 받는다(FR-069~FR-071)."""
    _editable(draft)
    index = _member(draft, member_id)
    field_name = f'members.{member_id}.quantity'
    if quantity_type not in ('servings', 'ratio'):
        raise IntakeError('quantity_type_invalid', '인분 또는 비율을 골라 주세요.', field_name)
    q = _num(quantity, field_name)
    if not 0 < q <= 100:
        raise IntakeError('quantity_range', '섭취량은 0보다 크고 100 이하로 입력해 주세요.', field_name)
    total = None
    if quantity_type == 'ratio':
        if q > 1:
            raise IntakeError('ratio_range', '비율은 0보다 크고 1 이하로 입력해 주세요(예: 0.5).', field_name)
        if ratio_basis not in ('one_serving', 'whole_dish'):
            raise IntakeError('ratio_basis_required', '1인분 대비인지 전체 요리 대비인지 골라 주세요.', f'members.{member_id}.ratio_basis')
        if ratio_basis == 'whole_dish' and total_servings not in (None, ''):
            total = _num(total_servings, f'members.{member_id}.total_servings')
            if not 0 < total <= 100:
                raise IntakeError('total_servings_range', '전체 조리 인분은 0보다 크고 100 이하로 입력해 주세요.',
                                  f'members.{member_id}.total_servings')
    else:
        ratio_basis = None
    members = list(draft.members)
    members[index] = MemberIntake(str(member_id), 'ate', q, quantity_type, ratio_basis, total)
    return replace(draft, members=tuple(members), revision=draft.revision + 1)


def mark_not_eaten(draft: IntakeDraft, member_id) -> IntakeDraft:
    """[6] 먹지 않음 선택. 요약에만 반영하고 저장은 최종 확인 때 한다."""
    _editable(draft)
    index = _member(draft, member_id)
    members = list(draft.members)
    members[index] = MemberIntake(str(member_id), 'not_eaten')
    return replace(draft, members=tuple(members), revision=draft.revision + 1)


def clear_member(draft: IntakeDraft, member_id) -> IntakeDraft:
    _editable(draft)
    index = _member(draft, member_id)
    members = list(draft.members)
    members[index] = MemberIntake(str(member_id))
    return replace(draft, members=tuple(members), revision=draft.revision + 1)


# ---------------------------------------------------------------- 요약·영양

def _servings(m: MemberIntake) -> float | None:
    if m.quantity_type == 'servings':
        return m.quantity
    if m.ratio_basis == 'one_serving':
        return m.quantity
    if m.ratio_basis == 'whole_dish' and m.total_servings:
        return m.quantity * m.total_servings
    return None                         # 분모 불명확: 비율은 보존하고 환산 보류(FR-083)


def member_nutrition(draft: IntakeDraft, m: MemberIntake) -> dict:
    """기존 meals.items[].nutrition과 같은 모양. AI 값은 status='estimated'라 영양 합계에 더해지지 않는다."""
    servings = _servings(m)
    analysis = draft.analysis
    result = {}
    for n in NUTRIENTS:
        per = analysis.nutrients.get(n) if analysis else None
        if analysis is None:
            result[n] = {'status': 'pending', 'amount': None, 'reason': 'not_analyzed'}
        elif per is None:
            result[n] = {'status': 'pending', 'amount': None, 'reason': analysis.pending_reasons.get(n, 'ai_value_missing')}
        elif servings is None:
            result[n] = {'status': 'pending', 'amount': None, 'reason': 'ratio_basis_unknown'}
        else:
            result[n] = {'status': 'estimated', 'amount': per * servings, 'reason': 'ai_estimate_unverified',
                         'source': analysis.analyzer}
    return result


def validation_errors(draft: IntakeDraft) -> list[dict]:
    """최종 저장을 막는 필수 확인값 오류. 영양 근거 부족은 저장을 막지 않는다(FR-078)."""
    errors = []
    if any(m.state == 'ate' for m in draft.members) and not draft.menu_name:
        errors.append(IntakeError('menu_required', '드신 메뉴를 입력해 주세요.', 'menu_name').to_dict())
    for m in draft.members:
        if m.state is None:
            errors.append(IntakeError('member_incomplete', '섭취량을 입력하거나 먹지 않음을 골라 주세요.',
                                      f'members.{m.member_id}').to_dict())
    return errors


def summary(draft: IntakeDraft, names: Mapping[str, str] | None = None) -> dict:
    """[5]·[6]·[8] 저장 전 요약과 저장 상태. 화면은 이 내용을 그대로 보여 주고 확인을 받는다."""
    names = names or {}
    rows = []
    for m in draft.members:
        row = {'member_id': m.member_id, 'member_name': names.get(m.member_id), 'state': m.state}
        if m.state == 'ate':
            nutrition = member_nutrition(draft, m)
            row.update(quantity=m.quantity, quantity_type=m.quantity_type, ratio_basis=m.ratio_basis,
                       total_servings=m.total_servings, nutrition=nutrition,
                       nutrition_display={n: (f'{v["amount"]:.1f}{NUTRIENT_LABELS[n][1]} (AI 추정)'
                                              if v['status'] == 'estimated' else '영양정보 반영 대기')
                                          for n, v in nutrition.items()})
        rows.append(row)
    analysis = draft.analysis.to_dict() if draft.analysis else None
    next_links = None
    if draft.save_state == 'saved':
        next_links = {'meal_detail': {'screen': 'SCR-MEAL-01', 'meal_date': draft.meal_date.isoformat(),
                                      'meal_slot': draft.meal_slot},
                      'nutrition': {'screen': 'SCR-NUTRITION-01', 'date': draft.meal_date.isoformat(),
                                    'member_ids': [m.member_id for m in draft.members]}}
    return {'draft_id': draft.draft_id, 'household_id': draft.household_id, 'meal_date': draft.meal_date.isoformat(),
            'meal_slot': draft.meal_slot, 'meal_slot_label': SLOT_LABELS[draft.meal_slot], 'mode': draft.mode,
            'mode_label': MODE_LABELS[draft.mode], 'source': draft.source, 'fridge': draft.fridge,
            'food_text': draft.food_text, 'has_photo': draft.has_photo, 'menu_name': draft.menu_name,
            'analysis': analysis, 'members': rows, 'errors': validation_errors(draft),
            'snack_notice': '간식은 아직 영양 분석에 포함하지 않아요.', 'disclaimer': DISCLAIMER,
            'save_state': draft.save_state, 'save_message': draft.save_message, 'next': next_links,
            'revision': draft.revision}


# ---------------------------------------------------------------- 저장

STORED_NUTRIENTS = NUTRIENTS[:6]          # kini_private 검증 트리거: 정확히 6종(식이섬유 제외)
_UNITS = {n: NUTRIENT_LABELS[n][1] for n in NUTRIENTS}
_ITEM_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, 'kini:meal-intake:item')


def stored_nutrition(draft: IntakeDraft, m: MemberIntake) -> tuple[dict, dict]:
    """DB 계약(validation.sql)에 맞춘 영양 상태. AI 값은 확정 근거가 아니므로 status='pending'이고
    추정값은 estimate에만 둔다. 식이섬유는 6종 밖이라 extra_nutrition에 따로 둔다."""
    out = {}
    for n, value in member_nutrition(draft, m).items():
        fact = {'status': 'pending', 'amount': None, 'unit': _UNITS[n], 'reason': value['reason']}
        if value['status'] == 'estimated':
            fact['estimate'] = {'amount': value['amount'], 'source': value['source']}
        out[n] = fact
    return {n: out[n] for n in STORED_NUTRIENTS}, {'fiber_g': out['fiber_g']}


def save_rows(draft: IntakeDraft) -> list[dict]:
    """구성원별 저장 행. kini_private.meals의 (계정, 구성원, 날짜, 끼니) 한 행씩, 항목은 DB 검증 규칙을 따른다.

    - id: 같은 요청을 다시 보내도 같은 값(요청 식별자·구성원에서 결정)
    - quantity_type: servings | whole_recipe_ratio. '1인분 대비 비율'은 그 비율만큼의 인분으로 저장
    """
    rows = []
    for m in draft.members:
        if m.state == 'not_eaten':
            rows.append({'member_id': m.member_id, 'status': 'skipped', 'items': []})
        elif m.state == 'ate':
            whole = m.quantity_type == 'ratio' and m.ratio_basis == 'whole_dish'
            nutrition, extra = stored_nutrition(draft, m)
            rows.append({'member_id': m.member_id, 'status': 'confirmed', 'items': [{
                'id': str(uuid.uuid5(_ITEM_NAMESPACE, f'{draft.request_key}:{m.member_id}:0')),
                'name': draft.menu_name, 'quantity': m.quantity,
                'quantity_type': 'whole_recipe_ratio' if whole else 'servings',
                'nutrition': nutrition, 'extra_nutrition': extra,
                'entry': {'mode': draft.mode, 'source': draft.source,
                          'input_quantity_type': m.quantity_type, 'ratio_basis': m.ratio_basis,
                          'total_servings': m.total_servings,
                          'foods': [f.name for f in draft.analysis.foods] if draft.analysis else [],
                          'analyzer': draft.analysis.analyzer if draft.analysis else None}}]})
    return rows


def payload_hash(draft: IntakeDraft, rows: list[dict]) -> str:
    body = [draft.household_id, draft.meal_date.isoformat(), draft.meal_slot, rows]
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class MealRecordStore(Protocol):
    """식사 저장 계약. save는 같은 request_key·같은 내용이면 이미 저장된 행을 돌려준다.

    결과를 알 수 없으면 MealSaveUnknown, 확실히 저장하지 않았으면 MealSaveRejected를 올린다.
    """

    def save(self, household_id: str, meal_date: date, meal_slot: str, request_key: str, digest: str,
             rows: list[dict], now: datetime) -> list[dict]: ...
    def lookup(self, household_id: str, request_key: str) -> list[dict] | None: ...


def confirm_and_save(draft: IntakeDraft, store: MealRecordStore, *, confirmed: bool, now: datetime) -> IntakeDraft:
    """[6] '확인하고 저장'. confirmed=True(사용자가 요약을 보고 누름)일 때만 저장한다."""
    if draft.save_state == 'saved':
        return draft
    if draft.save_state in ('saving', 'checking'):
        raise IntakeError('save_pending', '저장 결과를 확인하는 중이에요. "다시 확인"을 눌러 주세요.', 'save')
    if confirmed is not True:
        raise IntakeError('confirm_required', '요약을 확인한 뒤 "확인하고 저장"을 눌러 주세요.', 'save')
    errors = validation_errors(draft)
    if errors:
        raise IntakeError(errors[0]['code'], errors[0]['message'], errors[0]['field'])
    key = draft.request_key or str(uuid.uuid4())
    return _attempt_save(replace(draft, request_key=key, save_state='saving'), store, now)


def _attempt_save(draft: IntakeDraft, store: MealRecordStore, now: datetime) -> IntakeDraft:
    rows = save_rows(draft)
    try:
        saved = store.save(draft.household_id, draft.meal_date, draft.meal_slot, draft.request_key,
                           payload_hash(draft, rows), rows, to_kst(now))
    except MealSaveUnknown:
        return replace(draft, save_state='checking',
                       save_message='저장 결과를 확인하는 중이에요. "다시 확인"을 눌러 결과를 먼저 확인해 주세요.')
    except MealSaveRejected as exc:
        return replace(draft, save_state='unsaved', save_message=str(exc) or '저장하지 못했어요. 다시 시도할 수 있어요.')
    return replace(draft, save_state='saved', saved_rows=tuple(saved), save_message='기록을 저장했어요.')


def recheck(draft: IntakeDraft, store: MealRecordStore) -> IntakeDraft:
    """[7] 다시 확인: 같은 요청 식별자의 결과부터 조회한다. 조회 실패는 '확인 중'을 유지한다."""
    if draft.request_key is None:
        raise IntakeError('nothing_to_check', '아직 저장을 요청하지 않았어요.', 'save')
    try:
        found = store.lookup(draft.household_id, draft.request_key)
    except MealSaveUnknown:
        return replace(draft, save_state='checking', save_message='아직 저장 결과를 확인하지 못했어요. 잠시 후 다시 확인해 주세요.')
    if found:
        return replace(draft, save_state='saved', saved_rows=tuple(found), save_message='이미 저장된 기록이에요.')
    return replace(draft, save_state='unsaved', save_message='저장되지 않았어요. "저장 재시도"를 누르면 같은 내용으로 다시 저장해요.')


def retry_save(draft: IntakeDraft, store: MealRecordStore, *, now: datetime) -> IntakeDraft:
    """[7] 저장 재시도: 미저장이 확정된 경우에만 같은 요청 식별자로 다시 보낸다."""
    if draft.save_state != 'unsaved' or draft.request_key is None:
        raise IntakeError('retry_not_allowed', '저장되지 않은 것이 확인된 경우에만 다시 저장할 수 있어요.', 'save')
    return _attempt_save(replace(draft, save_state='saving'), store, now)


class SqliteMealRecordStore:
    """로컬 식사 기록 저장소(운영 DB에 쓰지 않음). kini_private.meals의 유일성 규칙을 그대로 따른다.

    - (가구, 구성원, 날짜, 끼니) 한 행, (가구, 요청 식별자, 구성원) 한 행
    - 같은 요청 식별자·같은 내용 → 기존 행 반환, 같은 식별자·다른 내용 → 거절
    """

    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.Lock()
        self.fail_next: str | None = None   # 시험용: 'unknown_after_commit' | 'unknown_before_commit' | 'reject'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS local_meals (
                household_id TEXT NOT NULL, member_id TEXT NOT NULL, meal_date TEXT NOT NULL, meal_slot TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('confirmed','skipped')), items TEXT NOT NULL,
                request_key TEXT NOT NULL, payload_hash TEXT NOT NULL, confirmed_at TEXT NOT NULL,
                PRIMARY KEY (household_id, member_id, meal_date, meal_slot),
                UNIQUE (household_id, request_key, member_id))''')

    def _rows(self, db, household_id, request_key):
        cur = db.execute('SELECT member_id, meal_date, meal_slot, status, items, payload_hash, confirmed_at '
                         'FROM local_meals WHERE household_id=? AND request_key=? ORDER BY member_id',
                         (household_id, request_key))
        return [{'member_id': r[0], 'meal_date': r[1], 'meal_slot': r[2], 'status': r[3], 'items': json.loads(r[4]),
                 'payload_hash': r[5], 'confirmed_at': r[6]} for r in cur.fetchall()]

    def save(self, household_id, meal_date, meal_slot, request_key, digest, rows, now):
        failure, self.fail_next = self.fail_next, None
        if failure == 'unknown_before_commit':
            raise MealSaveUnknown('connection lost before commit')
        if failure == 'reject':
            raise MealSaveRejected('저장소가 요청을 거절했어요. 다시 시도할 수 있어요.')
        with self._lock, closing(sqlite3.connect(self.path)) as db:
            try:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    existing = self._rows(db, household_id, request_key)
                    if existing:
                        if any(r['payload_hash'] != digest for r in existing):
                            raise MealSaveRejected('같은 요청 식별자로 다른 내용을 저장할 수 없어요.')
                        result = existing
                    else:
                        for row in rows:
                            taken = db.execute('SELECT status FROM local_meals WHERE household_id=? AND member_id=? '
                                               'AND meal_date=? AND meal_slot=?',
                                               (household_id, row['member_id'], meal_date.isoformat(), meal_slot)).fetchone()
                            if taken:
                                raise MealSaveRejected('이미 기록된 식사예요. 식사 상세에서 수정해 주세요.')
                            db.execute('INSERT INTO local_meals VALUES (?,?,?,?,?,?,?,?,?)',
                                       (household_id, row['member_id'], meal_date.isoformat(), meal_slot, row['status'],
                                        json.dumps(row['items'], ensure_ascii=False), request_key, digest, now.isoformat()))
                        result = self._rows(db, household_id, request_key)
            except sqlite3.Error as exc:
                raise MealSaveUnknown(type(exc).__name__) from None
        if failure == 'unknown_after_commit':
            raise MealSaveUnknown('response lost after commit')
        return result

    def lookup(self, household_id, request_key):
        with closing(sqlite3.connect(self.path)) as db:
            return self._rows(db, household_id, request_key) or None

    def list_recent(self, household_id, today: date, days: int = 7) -> list[dict]:
        """오늘 포함 days일의 기록(최신 날짜·끼니 순). 화면 목록용 요약만 돌려준다."""
        from datetime import timedelta
        since = (today - timedelta(days=days - 1)).isoformat()
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('SELECT member_id, meal_date, meal_slot, status, items, confirmed_at FROM local_meals '
                              'WHERE household_id=? AND meal_date>=? AND meal_date<=? ORDER BY meal_date DESC, '
                              "CASE meal_slot WHEN 'dinner' THEN 0 WHEN 'lunch' THEN 1 ELSE 2 END, confirmed_at DESC",
                              (str(household_id), since, today.isoformat())).fetchall()
        out = []
        for member_id, meal_date, slot, status, items, confirmed_at in rows:
            item = (json.loads(items) or [{}])[0] if status == 'confirmed' else {}
            kcal = (((item.get('nutrition') or {}).get('energy_kcal') or {}).get('estimate') or {}).get('amount')
            out.append({'member_id': member_id, 'meal_date': meal_date, 'meal_slot': slot,
                        'meal_slot_label': SLOT_LABELS[slot], 'status': status, 'menu': item.get('name'),
                        'quantity': item.get('quantity'), 'quantity_type': item.get('quantity_type'),
                        'energy_kcal_estimate': kcal, 'confirmed_at': confirmed_at})
        return out

    def meal_status(self, household_id, member_id, meal_date: date, meal_slot) -> str | None:
        """미기록 감지에 쓰는 로컬 저장 상태: 'recorded' | 'skipped' | None(로컬 기록 없음)."""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('SELECT status FROM local_meals WHERE household_id=? AND member_id=? AND meal_date=? '
                             'AND meal_slot=?', (str(household_id), str(member_id), meal_date.isoformat(), meal_slot)).fetchone()
        return None if row is None else ('recorded' if row[0] == 'confirmed' else 'skipped')
