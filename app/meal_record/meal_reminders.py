"""미기록 식사 감지와 안내 상태 전환 (FR-106~FR-120의 판단 로직, 담당: 조민준).

원칙
- 추천 선택·조리 세션을 조회하지 않는다. 구성원별 '날짜·끼니' 기록 상태만 본다.
- 기록이 없는 것은 '미기록'이지 '먹지 않음'이 아니다. 식사 기록을 만들거나 0 섭취로 바꾸지 않는다.
- 현재 시각은 항상 호출자가 주입한다. 시간대는 Asia/Seoul.
- 저장소 접근은 ReminderStore 프로토콜 뒤로 분리한다. 운영 DB 어댑터는 아직 없다
  (공통 DB 개편 중, 저장 계약은 docs/02_기술문서/93_미기록_식사감지.md 참고).
- 화면 표시·음성 재생은 하지 않는다. 안내 의도(intent)와 채널 허용 여부만 반환한다.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
import re
import threading
from typing import Iterable, Literal, Mapping, Protocol
import uuid
from zoneinfo import ZoneInfo

KST = ZoneInfo('Asia/Seoul')
MEAL_SLOTS = ('breakfast', 'lunch', 'dinner')
SLOT_LABELS = {'breakfast': '아침', 'lunch': '점심', 'dinner': '저녁'}
DEFAULT_MEAL_TIMES = {'breakfast': time(8), 'lunch': time(12), 'dinner': time(18)}  # FR-106
DETECTION_DELAY = timedelta(hours=1)          # FR-107: 설정 식사 시각 + 1시간(정각 포함)
SNOOZE_DELAY = timedelta(minutes=30)          # FR-114: '나중에' 선택 시점 + 30분
ALLOWED_START, ALLOWED_END = time(8), time(21)  # FR-108: 08:00~21:00, 양 끝 포함
ACTIONS = ('record', 'not_eaten', 'later', 'decline')
COOKING_STATES = ('idle', 'active', 'paused', 'unknown')
_VOICE_BLOCK = {'active': 'cooking_active', 'paused': 'cooking_paused', 'unknown': 'cooking_state_unknown'}
_SKIP_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, 'kini:meal-reminder:not-eaten')

MealStatus = Literal['recorded', 'skipped', 'unrecorded', 'draft', 'deleted']
ReminderStatus = Literal['notified', 'snoozed', 'declined', 'resolved']


class ReminderStoreError(Exception):
    """기록·안내 상태 조회 또는 저장 실패. 어댑터는 DB 오류를 이 예외로 바꿔 올린다."""


class ReminderSettingsError(ValueError):
    """식사 시각 설정값을 해석할 수 없음."""


def _identifier(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, str, uuid.UUID)) or not str(value).strip():
        raise ValueError(f'{name} must be a non-empty int, str or UUID')
    return str(value).strip()


def to_kst(value: datetime, name: str = 'now') -> datetime:
    """시간대 정보가 있는 시각만 받아 KST로 바꾼다. 시간대 없는 시각은 추정하지 않는다."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f'{name} must be a timezone-aware datetime')
    return value.astimezone(KST)


@dataclass(frozen=True)
class MealKey:
    """중복 판단 기준: 가구/계정 + 구성원 + 식사 날짜(KST) + 끼니."""
    household_id: str
    member_id: str
    meal_date: date
    meal_slot: str

    def __post_init__(self):
        object.__setattr__(self, 'household_id', _identifier(self.household_id, 'household_id'))
        object.__setattr__(self, 'member_id', _identifier(self.member_id, 'member_id'))
        if type(self.meal_date) is not date:
            raise ValueError('meal_date must be a date')
        if self.meal_slot not in MEAL_SLOTS:
            raise ValueError(f'meal_slot must be one of {MEAL_SLOTS}')

    @property
    def dedupe_key(self) -> str:
        return f'meal_reminder:{self.household_id}:{self.member_id}:{self.meal_date.isoformat()}:{self.meal_slot}'

    def to_dict(self) -> dict:
        return {'household_id': self.household_id, 'member_id': self.member_id,
                'meal_date': self.meal_date.isoformat(), 'meal_slot': self.meal_slot}


@dataclass(frozen=True)
class ReminderState:
    """식사 하나(MealKey)의 안내 상태. 저장소에 한 행으로 보관된다."""
    key: MealKey
    status: ReminderStatus
    attempt: int                       # 안내 회차. 최초 1, '나중에' 후 재안내마다 +1
    revision: int                      # 조건부 갱신(낙관적 잠금)용
    updated_at: datetime
    next_due_at: datetime | None = None   # status='snoozed'일 때만 값이 있음
    last_action: str | None = None        # 마지막 사용자 응답
    resolution: str | None = None         # status='resolved'일 때 'recorded' 또는 'skipped'

    def __post_init__(self):
        if self.status not in ('notified', 'snoozed', 'declined', 'resolved'):
            raise ValueError('invalid reminder status')
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or self.attempt < 1:
            raise ValueError('attempt must be >= 1')
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 1:
            raise ValueError('revision must be >= 1')
        to_kst(self.updated_at, 'updated_at')
        if (self.status == 'snoozed') != (self.next_due_at is not None):
            raise ValueError('next_due_at is required only for snoozed reminders')
        if self.next_due_at is not None:
            to_kst(self.next_due_at, 'next_due_at')
        if (self.status == 'resolved') != (self.resolution in ('recorded', 'skipped')):
            raise ValueError('resolution is required only for resolved reminders')
        if self.last_action is not None and self.last_action not in ACTIONS:
            raise ValueError('invalid last_action')


@dataclass(frozen=True)
class ReminderIntent:
    """화면(원준님)에 넘길 안내 의도. 실제 표시·재생은 하지 않는다."""
    intent_id: str
    key: MealKey
    attempt: int
    role_web: bool
    voice: bool
    voice_suppressed_reason: str | None
    created_at: datetime

    @property
    def record_context(self) -> dict:
        return record_context(self.key, self.intent_id)

    def to_dict(self) -> dict:
        return {'intent_id': self.intent_id, **self.key.to_dict(),
                'meal_slot_label': SLOT_LABELS[self.key.meal_slot], 'attempt': self.attempt,
                'channels': {'role_web': self.role_web, 'voice': self.voice},
                'voice_suppressed_reason': self.voice_suppressed_reason,
                'actions': list(ACTIONS), 'record_context': self.record_context,
                'created_at': self.created_at.isoformat()}


@dataclass(frozen=True)
class Decision:
    """식사 하나에 대한 평가 결과. outcome: notify | close | none | hold."""
    key: MealKey
    outcome: str
    reason: str
    next_evaluation_at: datetime | None = None
    intent: ReminderIntent | None = None

    def to_dict(self) -> dict:
        return {**self.key.to_dict(), 'outcome': self.outcome, 'reason': self.reason,
                'next_evaluation_at': self.next_evaluation_at.isoformat() if self.next_evaluation_at else None,
                'intent': self.intent.to_dict() if self.intent else None}


@dataclass(frozen=True)
class HouseholdEvaluation:
    household_id: str
    evaluated_at: datetime
    cooking_state: str
    decisions: tuple[Decision, ...]
    hold_reason: str | None = None     # 구성원 목록조차 못 읽은 경우

    @property
    def intents(self) -> list[ReminderIntent]:
        return [d.intent for d in self.decisions if d.intent is not None]

    @property
    def closures(self) -> list[Decision]:
        return [d for d in self.decisions if d.outcome == 'close']

    @property
    def next_evaluation_at(self) -> datetime | None:
        times = [d.next_evaluation_at for d in self.decisions if d.next_evaluation_at]
        return min(times) if times else None


@dataclass(frozen=True)
class ResponseResult:
    key: MealKey
    action: str
    accepted: bool
    reason: str
    state: ReminderState | None = None
    record_context: dict | None = None     # 'record': 기존 기록 화면으로 넘길 문맥
    skip_request: dict | None = None       # 'not_eaten': 기존 저장 경로로 넘길 명시적 확인
    next_evaluation_at: datetime | None = None


class ReminderStore(Protocol):
    """판단 로직이 요구하는 저장소 계약. 실패는 ReminderStoreError로 올린다."""

    def members(self, household_id: str) -> list[str]: ...
    def meal_times(self, household_id: str, member_id: str) -> Mapping[str, object]: ...
    def meal_status(self, key: MealKey) -> MealStatus: ...
    def get_reminder(self, key: MealKey) -> ReminderState | None: ...
    def list_reminders(self, household_id: str, meal_date: date) -> list[ReminderState]: ...
    def insert_reminder(self, state: ReminderState) -> bool: ...
    def replace_reminder(self, state: ReminderState, expected_revision: int) -> bool: ...


# ---------------------------------------------------------------- 시간 계산

def parse_meal_time(value) -> time:
    """'HH:MM', 'HH:MM:SS'(v2 reminder_settings 형식) 또는 시간대 없는 time만 받는다."""
    if isinstance(value, time) and value.tzinfo is None:
        return value
    match = isinstance(value, str) and re.fullmatch(r'([01][0-9]|2[0-3]):([0-5][0-9])(?::([0-5][0-9]))?', value)
    if match:
        return time(int(match[1]), int(match[2]), int(match[3] or 0))
    raise ReminderSettingsError(f'invalid meal time: {value!r}')


def _setting(value) -> time | None:
    """끼니 설정 하나. v2 형식 {"enabled": bool, "time": "HH:MM:SS"}이면 enabled=false를 None(안내 끔)으로."""
    if isinstance(value, Mapping):
        enabled = value.get('enabled', True)
        if not isinstance(enabled, bool) or set(value) - {'enabled', 'time'}:
            raise ReminderSettingsError(f'invalid meal setting: {value!r}')
        if not enabled:
            return None
        if 'time' not in value:
            raise ReminderSettingsError('meal setting needs time')
        return parse_meal_time(value['time'])
    return parse_meal_time(value)


def resolve_meal_times(overrides: Mapping[str, object] | None) -> dict[str, time | None]:
    """기본 08:00·12:00·18:00에 사용자 설정값을 덮어쓴다. None은 그 끼니 안내를 끈 상태.

    해석 불가 값은 기본값으로 대체하지 않고 ReminderSettingsError를 올린다.
    """
    overrides = dict(overrides or {})
    unknown = set(overrides) - set(MEAL_SLOTS)
    if unknown:
        raise ReminderSettingsError(f'unknown meal slots: {sorted(unknown)}')
    return {**DEFAULT_MEAL_TIMES, **{slot: _setting(v) for slot, v in overrides.items()}}


def detection_due_at(meal_date: date, meal_time: time) -> datetime:
    return datetime.combine(meal_date, meal_time, tzinfo=KST) + DETECTION_DELAY


def within_allowed_hours(moment: datetime, meal_date: date) -> bool:
    """같은 식사 날짜의 08:00:00~21:00:00(KST, 양 끝 포함)인지. 다음 날로 이월하지 않는다."""
    moment = to_kst(moment, 'moment')
    return moment.date() == meal_date and ALLOWED_START <= moment.time() <= ALLOWED_END


def voice_policy(cooking_state: str) -> tuple[bool, str | None]:
    """조리 대화 중·일시정지·상태 불명이면 선제 음성을 막는다. 화면 알림은 항상 허용."""
    if cooking_state not in COOKING_STATES:
        raise ValueError(f'cooking_state must be one of {COOKING_STATES}')
    return (True, None) if cooking_state == 'idle' else (False, _VOICE_BLOCK[cooking_state])


def record_context(key: MealKey, intent_id: str | None = None) -> dict:
    return {'target': 'meal_record', **key.to_dict(), 'source': 'meal_reminder',
            'reminder_intent_id': intent_id}


def skip_request(key: MealKey, intent_id: str, now: datetime) -> dict:
    """'먹지 않음' 명시 확인. 저장은 기존 저장 경로가 하며, 같은 안내 회차의 재전송은 같은 키를 가진다."""
    return {**key.to_dict(), 'status': 'skipped', 'confirmed_by': 'user', 'source': 'meal_reminder',
            'reminder_intent_id': intent_id,
            'request_key': str(uuid.uuid5(_SKIP_NAMESPACE, intent_id)),
            'requested_at': to_kst(now).isoformat()}


def intent_id(key: MealKey, attempt: int) -> str:
    return f'{key.dedupe_key}:{attempt}'


# ---------------------------------------------------------------- 순수 판단

def decide(key: MealKey, *, now: datetime, meal_time: time | None, meal_status: MealStatus | None,
           reminder: ReminderState | None) -> tuple[str, str, datetime | None]:
    """저장소 없이 (outcome, reason, next_evaluation_at)를 계산한다.

    meal_status는 reminder가 declined/resolved면 None이어도 된다(조회 생략).
    meal_time이 None이면 사용자가 그 끼니 안내를 끈 상태다(진행 중 안내의 종료는 그대로 처리).
    """
    now = to_kst(now)
    if reminder is not None and reminder.status == 'declined':
        return 'none', 'declined', None
    if reminder is not None and reminder.status == 'resolved':
        return 'none', 'resolved', None
    if meal_status == 'draft':
        return 'hold', 'draft_in_progress', None
    if meal_status == 'deleted':
        return 'none', 'record_deleted', None
    if meal_status not in ('recorded', 'skipped', 'unrecorded'):
        raise ValueError('meal_status is required unless the reminder is declined or resolved')
    if meal_status != 'unrecorded':
        active = reminder is not None and reminder.status in ('notified', 'snoozed')
        return ('close' if active else 'none'), meal_status, None
    if meal_time is None:
        return 'none', 'reminder_disabled', None
    if reminder is not None and reminder.status == 'notified':
        return 'none', 'already_notified', None        # 무응답에는 추가 안내하지 않음(FR-113)
    if key.meal_date != now.date():
        return 'none', 'not_today', None                # 지난 식사는 이월하지 않음(USER-41)

    if reminder is not None:                            # snoozed
        target = to_kst(reminder.next_due_at, 'next_due_at')
        if not within_allowed_hours(target, key.meal_date):
            return 'none', 'snooze_after_allowed_hours', None
        if now < target:
            return 'none', 'snoozed_until', target
    else:
        due = detection_due_at(key.meal_date, meal_time)
        if not within_allowed_hours(due, key.meal_date):
            return 'none', 'due_outside_allowed_hours', None
        if now < due:
            return 'none', 'not_due_yet', due
    if not within_allowed_hours(now, key.meal_date):
        return 'none', 'outside_allowed_hours', None
    return 'notify', 'unrecorded', None


# ---------------------------------------------------------------- 실행 진입점

def evaluate_household(store: ReminderStore, household_id, *, now: datetime,
                       cooking_state: str = 'unknown') -> HouseholdEvaluation:
    """가구 하나의 오늘(KST) 식사를 구성원별로 평가한다. 주기 호출용 진입점.

    같은 평가를 반복하거나 동시에 실행해도 저장소의 조건부 쓰기에 성공한 호출만 안내 의도를 만든다.
    """
    household_id = _identifier(household_id, 'household_id')
    now = to_kst(now)
    voice, voice_reason = voice_policy(cooking_state)
    try:
        members = [_identifier(m, 'member_id') for m in store.members(household_id)]
    except ReminderStoreError:
        return HouseholdEvaluation(household_id, now, cooking_state, (), 'members_unavailable')

    decisions = []
    for member_id in members:
        keys = [MealKey(household_id, member_id, now.date(), slot) for slot in MEAL_SLOTS]
        try:
            times = resolve_meal_times(store.meal_times(household_id, member_id))
        except ReminderStoreError:
            decisions += [Decision(k, 'hold', 'status_unavailable') for k in keys]
            continue
        except ReminderSettingsError:
            decisions += [Decision(k, 'hold', 'settings_invalid') for k in keys]
            continue
        for key in keys:
            decisions.append(_evaluate_meal(store, key, now, times[key.meal_slot], voice, voice_reason))
    return HouseholdEvaluation(household_id, now, cooking_state, tuple(decisions))


def _evaluate_meal(store, key, now, meal_time, voice, voice_reason) -> Decision:
    try:
        reminder = store.get_reminder(key)
        status = None if reminder and reminder.status in ('declined', 'resolved') else store.meal_status(key)
    except ReminderStoreError:
        return Decision(key, 'hold', 'status_unavailable')     # FR-119: 확정 못 하면 보류
    outcome, reason, next_at = decide(key, now=now, meal_time=meal_time, meal_status=status, reminder=reminder)

    try:
        if outcome == 'notify':
            attempt = 1 if reminder is None else reminder.attempt + 1
            new = ReminderState(key, 'notified', attempt, 1 if reminder is None else reminder.revision + 1, now)
            claimed = (store.insert_reminder(new) if reminder is None
                       else store.replace_reminder(new, reminder.revision))
            if not claimed:
                return Decision(key, 'none', 'claim_conflict')
            intent = ReminderIntent(intent_id(key, attempt), key, attempt, True, voice, voice_reason, now)
            return Decision(key, 'notify', 'unrecorded' if attempt == 1 else 'snooze_elapsed', intent=intent)
        if outcome == 'close':
            if not store.replace_reminder(_resolved(reminder, status, now), reminder.revision):
                return Decision(key, 'none', 'claim_conflict')
    except ReminderStoreError:
        return Decision(key, 'hold', 'claim_unavailable')       # 저장 확인 전에는 안내 의도를 만들지 않음
    return Decision(key, outcome, reason, next_at)


def _resolved(reminder: ReminderState, status: str, now: datetime) -> ReminderState:
    return replace(reminder, status='resolved', resolution=status, next_due_at=None,
                   revision=reminder.revision + 1, updated_at=now)


def run_due_evaluations(store: ReminderStore, household_ids: Iterable, *, now: datetime,
                        cooking_states: Mapping[str, str] | None = None) -> list[HouseholdEvaluation]:
    """외부 스케줄러가 주기적으로 부르는 일괄 진입점. 가구별 조리 상태가 없으면 'unknown'(음성 차단)."""
    cooking_states = {str(k): v for k, v in (cooking_states or {}).items()}
    return [evaluate_household(store, hid, now=now, cooking_state=cooking_states.get(str(hid), 'unknown'))
            for hid in household_ids]


def respond(store: ReminderStore, key: MealKey, action: str, *, attempt: int, now: datetime) -> ResponseResult:
    """안내에 대한 사용자 응답을 반영한다. 응답이 없으면 이 함수는 호출되지 않는다(무응답 = 상태 유지)."""
    if action not in ACTIONS:
        raise ValueError(f'action must be one of {ACTIONS}')
    now = to_kst(now)
    try:
        reminder = store.get_reminder(key)
    except ReminderStoreError:
        return ResponseResult(key, action, False, 'status_unavailable')
    if reminder is None:
        return ResponseResult(key, action, False, 'not_found')
    if reminder.attempt != attempt:
        return ResponseResult(key, action, False, 'stale_response', reminder)
    if reminder.status == 'declined':
        return ResponseResult(key, action, False, 'already_declined', reminder)
    if reminder.status == 'resolved':
        return ResponseResult(key, action, False, 'already_completed', reminder)
    try:
        status = store.meal_status(key)
    except ReminderStoreError:
        status = None          # 완료 여부 확인만 생략하고 사용자 응답은 반영한다
    try:
        if status == 'draft':
            return ResponseResult(key, action, False, 'draft_in_progress', reminder)
        if status == 'deleted':
            return ResponseResult(key, action, False, 'record_deleted', reminder)
        if status in ('recorded', 'skipped'):       # FR-115: 다른 화면에서 이미 완료
            closed = _resolved(reminder, status, now)
            if not store.replace_reminder(closed, reminder.revision):
                return ResponseResult(key, action, False, 'conflict', reminder)
            return ResponseResult(key, action, False, 'already_completed', closed)
        if reminder.status != 'notified':
            return ResponseResult(key, action, False, 'not_active', reminder)

        changes = {'last_action': action, 'revision': reminder.revision + 1, 'updated_at': now}
        if action == 'later':
            changes.update(status='snoozed', next_due_at=now + SNOOZE_DELAY)
        elif action == 'decline':
            changes.update(status='declined')
        new = replace(reminder, **changes)
        if not store.replace_reminder(new, reminder.revision):
            return ResponseResult(key, action, False, 'conflict', reminder)
    except ReminderStoreError:
        return ResponseResult(key, action, False, 'store_unavailable', reminder)

    iid = intent_id(key, reminder.attempt)
    return ResponseResult(
        key, action, True, action, new,
        record_context=record_context(key, iid) if action == 'record' else None,
        skip_request=skip_request(key, iid, now) if action == 'not_eaten' else None,
        next_evaluation_at=new.next_due_at)


def list_active(store: ReminderStore, household_id, *, now: datetime) -> list[ReminderIntent]:
    """열린 화면이 조회할 현재 안내 목록. 조회 시점에 기록 완료된 식사는 닫고 제외한다.

    음성은 조회 시 재생 대상이 아니므로 voice=False로 반환한다(선제 음성은 evaluate의 intent에서만).
    목록 자체를 못 읽으면 ReminderStoreError를 올리고, 항목별 상태를 못 읽으면 그 항목만 보류(제외)한다.
    """
    household_id = _identifier(household_id, 'household_id')
    now = to_kst(now)
    result = []
    for reminder in store.list_reminders(household_id, now.date()):
        if reminder.status != 'notified' or reminder.last_action == 'not_eaten':
            continue        # '먹지 않음'으로 답한 식사는 저장 완료 전이어도 다시 보이지 않게 한다
        try:
            status = store.meal_status(reminder.key)
            if status in ('draft','deleted'):
                continue
            if status in ('recorded', 'skipped'):
                store.replace_reminder(_resolved(reminder, status, now), reminder.revision)
                continue
        except ReminderStoreError:
            continue
        result.append(ReminderIntent(intent_id(reminder.key, reminder.attempt), reminder.key,
                                     reminder.attempt, True, False, 'listing_only', reminder.updated_at))
    return result


# ---------------------------------------------------------------- 테스트·시연용 저장소

class InMemoryReminderStore:
    """테스트용 저장소. 운영 저장소가 지켜야 할 원자적 조건(삽입 유일성·조건부 갱신)을 잠금으로 흉내 낸다."""

    def __init__(self):
        self._lock = threading.Lock()
        self._members: dict[str, list[str]] = {}
        self._times: dict[tuple[str, str], dict] = {}
        self._meals: dict[MealKey, MealStatus] = {}
        self._reminders: dict[MealKey, ReminderState] = {}
        self.failures: set[str] = set()     # 실패시킬 메서드 이름

    def _check(self, name):
        if name in self.failures:
            raise ReminderStoreError(name)

    # 시험 데이터 준비
    def add_member(self, household_id, member_id, meal_times: Mapping | None = None):
        hid, mid = str(household_id), str(member_id)
        self._members.setdefault(hid, []).append(mid)
        self._times[(hid, mid)] = dict(meal_times or {})

    def record_meal(self, household_id, member_id, meal_slot, eaten_at: datetime):
        """식사 기록 완료. 날짜는 eaten_at의 KST 날짜(기존 meal_reporting과 같은 기준)."""
        self._meals[MealKey(household_id, member_id, to_kst(eaten_at, 'eaten_at').date(), meal_slot)] = 'recorded'

    def record_skip(self, household_id, member_id, meal_date: date, meal_slot):
        """사용자가 '먹지 않음'을 명시 확인한 식사."""
        self._meals[MealKey(household_id, member_id, meal_date, meal_slot)] = 'skipped'

    # ReminderStore 계약
    def members(self, household_id):
        self._check('members')
        return list(self._members.get(str(household_id), []))

    def meal_times(self, household_id, member_id):
        self._check('meal_times')
        return dict(self._times.get((str(household_id), str(member_id)), {}))

    def meal_status(self, key):
        self._check('meal_status')
        return self._meals.get(key, 'unrecorded')

    def get_reminder(self, key):
        self._check('get_reminder')
        return self._reminders.get(key)

    def list_reminders(self, household_id, meal_date):
        self._check('list_reminders')
        return [r for k, r in self._reminders.items()
                if k.household_id == str(household_id) and k.meal_date == meal_date]

    def insert_reminder(self, state):
        self._check('insert_reminder')
        with self._lock:
            if state.key in self._reminders:
                return False
            self._reminders[state.key] = state
            return True

    def replace_reminder(self, state, expected_revision):
        self._check('replace_reminder')
        with self._lock:
            current = self._reminders.get(state.key)
            if current is None or current.revision != expected_revision:
                return False
            self._reminders[state.key] = state
            return True
