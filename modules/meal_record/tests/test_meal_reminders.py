"""미기록 식사 감지: 판단·상태 전환·시간 경계 테스트 (실제 DB·네트워크 사용 안 함)."""
from datetime import date, datetime, time, timedelta, timezone
import threading

import pytest

from modules.meal_record import meal_reminders as mr
from modules.meal_record.meal_reminders import KST, InMemoryReminderStore, MealKey, ReminderStoreError

DAY = date(2026, 12, 3)
H = 'household-a'


def at(hour, minute=0, second=0, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=KST)


def store_with(*members, household=H, times=None):
    store = InMemoryReminderStore()
    for member in members:
        store.add_member(household, member, (times or {}).get(member))
    return store


def by_slot(evaluation, member, slot):
    return next(d for d in evaluation.decisions if d.key.member_id == member and d.key.meal_slot == slot)


def key(member, slot, household=H, day=DAY):
    return MealKey(household, member, day, slot)


def evaluate(store, now, cooking_state='idle', household=H):
    return mr.evaluate_household(store, household, now=now, cooking_state=cooking_state)


def mark_breakfast_done(store, *members, household=H):
    for member in members:
        store.record_meal(household, member, 'breakfast', at(8, 10))


# ---------------------------------------------------------------- 추천·조리 이력 없음

def test_detects_unrecorded_meal_without_any_recommendation_or_cooking_history():
    store = store_with('mom')                      # 추천·조리 데이터 자체가 없는 저장소
    mark_breakfast_done(store, 'mom')
    result = evaluate(store, at(13))
    lunch = by_slot(result, 'mom', 'lunch')
    assert lunch.outcome == 'notify' and lunch.reason == 'unrecorded'
    assert [i.key for i in result.intents] == [key('mom', 'lunch')]
    assert by_slot(result, 'mom', 'dinner').reason == 'not_due_yet'
    # 감지는 기록 상태만 본다: 저장소 계약에 추천·조리 조회가 없다
    contract = {n for n in dir(mr.ReminderStore) if not n.startswith('_')}
    assert contract == {'members', 'meal_times', 'meal_status', 'get_reminder', 'list_reminders',
                        'insert_reminder', 'replace_reminder'}


def test_unrecorded_is_not_turned_into_skip_or_meal_record():
    store = store_with('mom')
    evaluate(store, at(20))
    assert store.meal_status(key('mom', 'lunch')) == 'unrecorded'
    assert store._meals == {}                       # 식사 기록·먹지 않음을 자동 생성하지 않음


# ---------------------------------------------------------------- 식사 시각 +1시간 경계

@pytest.mark.parametrize('now, outcome, reason', [
    (at(12, 59, 59), 'none', 'not_due_yet'),
    (at(13, 0, 0), 'notify', 'unrecorded'),
    (at(13, 0, 1), 'notify', 'unrecorded'),
])
def test_one_hour_after_meal_time_boundary(now, outcome, reason):
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    decision = by_slot(evaluate(store, now), 'mom', 'lunch')
    assert (decision.outcome, decision.reason) == (outcome, reason)
    if outcome == 'none':
        assert decision.next_evaluation_at == at(13)


def test_user_meal_time_overrides_default():
    store = store_with('mom', times={'mom': {'lunch': '12:30'}})
    mark_breakfast_done(store, 'mom')
    assert by_slot(evaluate(store, at(13, 29, 59)), 'mom', 'lunch').reason == 'not_due_yet'
    assert by_slot(evaluate(store, at(13, 30)), 'mom', 'lunch').outcome == 'notify'


def test_v2_reminder_settings_format_and_disabled_slot():
    store = store_with('mom', times={'mom': {'lunch': {'enabled': True, 'time': '12:30:00'},
                                             'dinner': {'enabled': False, 'time': '18:00:00'}}})
    mark_breakfast_done(store, 'mom')
    assert by_slot(evaluate(store, at(13, 29)), 'mom', 'lunch').reason == 'not_due_yet'
    result = evaluate(store, at(19))
    assert by_slot(result, 'mom', 'lunch').outcome == 'notify'
    assert by_slot(result, 'mom', 'dinner').reason == 'reminder_disabled'
    for bad in ({'enabled': 'yes', 'time': '12:00'}, {'enabled': True}, {'enabled': True, 'time': '12:00', 'x': 1}):
        with pytest.raises(mr.ReminderSettingsError):
            mr.resolve_meal_times({'lunch': bad})


def test_default_meal_times_are_08_12_18():
    assert mr.resolve_meal_times(None) == {'breakfast': time(8), 'lunch': time(12), 'dinner': time(18)}


# ---------------------------------------------------------------- 날짜 변경·허용 시간

def test_kst_date_is_used_not_utc_date():
    store = store_with('mom')
    now = datetime(2026, 12, 3, 15, 30, tzinfo=timezone.utc)          # KST 12-04 00:30
    result = evaluate(store, now)
    assert {d.key.meal_date for d in result.decisions} == {date(2026, 12, 4)}
    assert not result.intents and all(d.reason == 'not_due_yet' for d in result.decisions)


def test_record_date_uses_kst_eaten_at():
    store = store_with('mom')
    store.record_meal(H, 'mom', 'breakfast', datetime(2026, 12, 2, 23, 30, tzinfo=timezone.utc))  # KST 12-03 08:30
    assert by_slot(evaluate(store, at(10)), 'mom', 'breakfast').reason == 'recorded'


def test_previous_day_unrecorded_meal_is_not_carried_over():
    store = store_with('mom')
    next_morning = evaluate(store, at(9, 30, day=date(2026, 12, 4)))
    assert all(d.key.meal_date == date(2026, 12, 4) for d in next_morning.decisions)
    assert [i.key.meal_slot for i in next_morning.intents] == ['breakfast']


@pytest.mark.parametrize('now, outcome, reason', [
    (at(21, 0, 0), 'notify', 'unrecorded'),
    (at(21, 0, 1), 'none', 'outside_allowed_hours'),
])
def test_allowed_hours_end_boundary(now, outcome, reason):
    store = store_with('mom', times={'mom': {'breakfast': '08:00', 'lunch': '12:00', 'dinner': '20:00'}})
    store.record_meal(H, 'mom', 'breakfast', at(8)); store.record_meal(H, 'mom', 'lunch', at(12))
    decision = by_slot(evaluate(store, now), 'mom', 'dinner')
    assert (decision.outcome, decision.reason) == (outcome, reason)


def test_due_time_outside_allowed_hours_skips_that_meal():
    store = store_with('mom', times={'mom': {'breakfast': '06:30', 'dinner': '20:30'}})
    result = evaluate(store, at(10))
    assert by_slot(result, 'mom', 'breakfast').reason == 'due_outside_allowed_hours'   # 07:30 예정
    assert by_slot(result, 'mom', 'dinner').reason == 'due_outside_allowed_hours'      # 21:30 예정
    assert by_slot(result, 'mom', 'dinner').next_evaluation_at is None


def test_naive_datetime_is_rejected():
    with pytest.raises(ValueError):
        evaluate(store_with('mom'), datetime(2026, 12, 3, 13))


# ---------------------------------------------------------------- 구성원별·제외 조건

def test_members_with_different_record_states():
    store = store_with('mom', 'son')
    mark_breakfast_done(store, 'mom', 'son')
    store.record_meal(H, 'mom', 'lunch', at(12, 20))
    result = evaluate(store, at(13, 5))
    assert by_slot(result, 'mom', 'lunch').reason == 'recorded'
    assert [i.key for i in result.intents] == [key('son', 'lunch')]


def test_recorded_skipped_and_declined_meals_are_excluded():
    store = store_with('a', 'b', 'c')
    mark_breakfast_done(store, 'a', 'b', 'c')
    store.record_meal(H, 'a', 'lunch', at(12, 30))
    store.record_skip(H, 'b', DAY, 'lunch')
    evaluate(store, at(13))
    assert mr.respond(store, key('c', 'lunch'), 'decline', attempt=1, now=at(13, 1)).accepted
    result = evaluate(store, at(14))
    reasons = {m: by_slot(result, m, 'lunch').reason for m in 'abc'}
    assert reasons == {'a': 'recorded', 'b': 'skipped', 'c': 'declined'}
    assert not result.intents


def test_decline_only_stops_that_meal():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    evaluate(store, at(13))
    mr.respond(store, key('mom', 'lunch'), 'decline', attempt=1, now=at(13, 5))
    result = evaluate(store, at(19))
    assert by_slot(result, 'mom', 'lunch').reason == 'declined'
    assert [i.key.meal_slot for i in result.intents] == ['dinner']


# ---------------------------------------------------------------- 무응답·중복 방지

def test_no_response_means_no_additional_reminder():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    assert len(evaluate(store, at(13)).intents) == 1
    for later in (at(13, 30), at(14), at(16), at(20, 59)):
        decision = by_slot(evaluate(store, later), 'mom', 'lunch')
        assert (decision.outcome, decision.reason) == ('none', 'already_notified')


def test_repeating_same_evaluation_creates_one_intent():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    intents = [i for _ in range(5) for i in evaluate(store, at(13)).intents]
    assert len(intents) == 1 and intents[0].intent_id == f'{key("mom", "lunch").dedupe_key}:1'


class RacingStore(InMemoryReminderStore):
    """점심 안내 상태를 읽은 뒤 모든 스레드가 모일 때까지 기다려 동시에 쓰기를 시도하게 한다."""

    def __init__(self):
        super().__init__()
        self.barrier = None

    def get_reminder(self, k):
        current = super().get_reminder(k)
        if self.barrier is not None and k.meal_slot == 'lunch':
            self.barrier.wait(timeout=5)
        return current


def run_concurrently(store, now, count):
    store.barrier = threading.Barrier(count)
    results = []
    threads = [threading.Thread(target=lambda: results.append(evaluate(store, now))) for _ in range(count)]
    for t in threads: t.start()
    for t in threads: t.join()
    store.barrier = None
    return [by_slot(r, 'mom', 'lunch') for r in results]


def test_concurrent_first_evaluations_create_one_intent():
    store = RacingStore()
    store.add_member(H, 'mom')
    mark_breakfast_done(store, 'mom')
    lunch = run_concurrently(store, at(13), 4)
    assert sum(d.outcome == 'notify' for d in lunch) == 1
    assert sum(d.reason == 'claim_conflict' for d in lunch) == 3


def test_concurrent_re_notification_after_later_creates_one_intent():
    store = RacingStore()
    store.add_member(H, 'mom')
    mark_breakfast_done(store, 'mom')
    evaluate(store, at(13))
    mr.respond(store, key('mom', 'lunch'), 'later', attempt=1, now=at(13, 10))
    lunch = run_concurrently(store, at(13, 40), 4)                  # 조건부 갱신(revision)으로 하나만 성공
    assert [d.intent.attempt for d in lunch if d.intent] == [2]
    assert sum(d.reason == 'claim_conflict' for d in lunch) == 3


# ---------------------------------------------------------------- 나중에

def test_later_re_evaluates_after_30_minutes_and_repeats():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    evaluate(store, at(13))
    later = mr.respond(store, key('mom', 'lunch'), 'later', attempt=1, now=at(13, 10))
    assert later.accepted and later.next_evaluation_at == at(13, 40)
    waiting = by_slot(evaluate(store, at(13, 39, 59)), 'mom', 'lunch')
    assert (waiting.reason, waiting.next_evaluation_at) == ('snoozed_until', at(13, 40))
    again = evaluate(store, at(13, 40))
    assert [(i.attempt, i.key.meal_slot) for i in again.intents] == [(2, 'lunch')]
    assert by_slot(again, 'mom', 'lunch').reason == 'snooze_elapsed'
    # 다시 '나중에' 선택 가능, 재안내 후 무응답이면 추가 안내 없음
    assert mr.respond(store, key('mom', 'lunch'), 'later', attempt=2, now=at(13, 45)).accepted
    assert evaluate(store, at(14, 15)).intents[0].attempt == 3
    assert not evaluate(store, at(15)).intents


def test_later_that_lands_after_allowed_hours_is_not_carried_over():
    store = store_with('mom', times={'mom': {'dinner': '19:30'}})
    store.record_meal(H, 'mom', 'breakfast', at(8)); store.record_meal(H, 'mom', 'lunch', at(12))
    evaluate(store, at(20, 40))
    mr.respond(store, key('mom', 'dinner'), 'later', attempt=1, now=at(20, 45))  # 21:15 재평가 예정
    assert by_slot(evaluate(store, at(21, 15)), 'mom', 'dinner').reason == 'snooze_after_allowed_hours'
    assert not evaluate(store, at(9, day=date(2026, 12, 4))).decisions[2].intent


def test_record_on_other_screen_before_re_evaluation_closes_reminder():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    evaluate(store, at(13))
    mr.respond(store, key('mom', 'lunch'), 'later', attempt=1, now=at(13, 5))
    store.record_meal(H, 'mom', 'lunch', at(12, 10))         # 다른 화면에서 기록 완료
    decision = by_slot(evaluate(store, at(13, 35)), 'mom', 'lunch')
    assert (decision.outcome, decision.reason, decision.intent) == ('close', 'recorded', None)
    assert store.get_reminder(key('mom', 'lunch')).status == 'resolved'
    assert by_slot(evaluate(store, at(14)), 'mom', 'lunch').reason == 'resolved'


def test_listing_drops_notification_completed_elsewhere():
    store = store_with('mom', 'son')
    mark_breakfast_done(store, 'mom', 'son')
    evaluate(store, at(13))
    assert {i.key.member_id for i in mr.list_active(store, H, now=at(13, 1))} == {'mom', 'son'}
    store.record_skip(H, 'son', DAY, 'lunch')
    active = mr.list_active(store, H, now=at(13, 2))
    assert [i.key.member_id for i in active] == ['mom'] and active[0].voice is False
    assert store.get_reminder(key('son', 'lunch')).resolution == 'skipped'


# ---------------------------------------------------------------- 응답 계약

def test_record_action_returns_context_without_completing():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    evaluate(store, at(13))
    result = mr.respond(store, key('mom', 'lunch'), 'record', attempt=1, now=at(13, 2))
    assert result.accepted and result.record_context == {
        'target': 'meal_record', 'household_id': H, 'member_id': 'mom', 'meal_date': '2026-12-03',
        'meal_slot': 'lunch', 'source': 'meal_reminder',
        'reminder_intent_id': f'{key("mom", "lunch").dedupe_key}:1'}
    assert store.meal_status(key('mom', 'lunch')) == 'unrecorded'   # 이동만으로 저장 완료 아님
    assert by_slot(evaluate(store, at(14)), 'mom', 'lunch').reason == 'already_notified'


def test_not_eaten_returns_explicit_skip_request_for_existing_save_path():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    evaluate(store, at(13))
    first = mr.respond(store, key('mom', 'lunch'), 'not_eaten', attempt=1, now=at(13, 3))
    assert first.accepted and first.skip_request['status'] == 'skipped'
    assert first.skip_request['confirmed_by'] == 'user'
    assert store.meal_status(key('mom', 'lunch')) == 'unrecorded'   # 이 모듈은 저장하지 않음
    assert mr.list_active(store, H, now=at(13, 3)) == []             # 저장 전이어도 답한 알림은 다시 안 보임
    assert by_slot(evaluate(store, at(14)), 'mom', 'lunch').intent is None
    retry = mr.respond(store, key('mom', 'lunch'), 'not_eaten', attempt=1, now=at(13, 4))
    assert retry.skip_request['request_key'] == first.skip_request['request_key']   # 재전송 식별
    store.record_skip(H, 'mom', DAY, 'lunch')                        # 기존 저장 경로가 저장했다고 가정
    assert by_slot(evaluate(store, at(13, 10)), 'mom', 'lunch').outcome == 'close'


def test_stale_and_already_completed_responses_are_not_applied():
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    evaluate(store, at(13))
    mr.respond(store, key('mom', 'lunch'), 'later', attempt=1, now=at(13, 5))
    evaluate(store, at(13, 35))
    stale = mr.respond(store, key('mom', 'lunch'), 'decline', attempt=1, now=at(13, 36))
    assert (stale.accepted, stale.reason) == (False, 'stale_response')
    store.record_meal(H, 'mom', 'lunch', at(12))
    done = mr.respond(store, key('mom', 'lunch'), 'record', attempt=2, now=at(13, 37))
    assert (done.accepted, done.reason, done.state.status) == (False, 'already_completed', 'resolved')
    missing = mr.respond(store, key('mom', 'dinner'), 'later', attempt=1, now=at(13, 37))
    assert missing.reason == 'not_found'
    with pytest.raises(ValueError):
        mr.respond(store, key('mom', 'lunch'), 'ignore', attempt=2, now=at(13, 38))


# ---------------------------------------------------------------- 조회 실패

@pytest.mark.parametrize('failing', ['meal_status', 'get_reminder', 'meal_times'])
def test_lookup_failure_holds_reminder(failing):
    store = store_with('mom')
    store.failures.add(failing)
    result = evaluate(store, at(20))
    assert not result.intents and {d.outcome for d in result.decisions} == {'hold'}
    assert {d.reason for d in result.decisions} == {'status_unavailable'}
    store.failures.clear()
    assert len(evaluate(store, at(20)).intents) == 3                  # 복구 후 다음 평가에서 판단


def test_member_list_failure_and_write_failure_hold():
    store = store_with('mom')
    store.failures.add('members')
    assert evaluate(store, at(13)).hold_reason == 'members_unavailable'
    store.failures = {'insert_reminder'}
    result = evaluate(store, at(13))
    assert not result.intents and by_slot(result, 'mom', 'lunch').reason == 'claim_unavailable'


def test_invalid_meal_time_setting_holds_instead_of_using_default():
    store = store_with('mom', times={'mom': {'lunch': '25:00'}})
    assert {d.reason for d in evaluate(store, at(13)).decisions} == {'settings_invalid'}


# ---------------------------------------------------------------- 조리 상태와 음성

@pytest.mark.parametrize('cooking_state, voice, reason', [
    ('idle', True, None),
    ('active', False, 'cooking_active'),
    ('paused', False, 'cooking_paused'),
    ('unknown', False, 'cooking_state_unknown'),
])
def test_voice_blocked_while_cooking_or_paused_but_web_allowed(cooking_state, voice, reason):
    store = store_with('mom')
    mark_breakfast_done(store, 'mom')
    intent = evaluate(store, at(13), cooking_state=cooking_state).intents[0]
    assert (intent.role_web, intent.voice, intent.voice_suppressed_reason) == (True, voice, reason)
    assert intent.to_dict()['channels'] == {'role_web': True, 'voice': voice}


def test_invalid_cooking_state_is_rejected():
    with pytest.raises(ValueError):
        evaluate(store_with('mom'), at(13), cooking_state='cooking')


# ---------------------------------------------------------------- 가구·날짜·끼니 분리

def test_households_dates_and_slots_do_not_mix():
    store = InMemoryReminderStore()
    store.add_member('A', 'm1'); store.add_member('B', 'm1')        # 같은 구성원 ID, 다른 가구
    for hid in 'AB':
        store.record_meal(hid, 'm1', 'breakfast', at(8))
    store.record_meal('A', 'm1', 'lunch', at(12))
    store.record_meal('B', 'm1', 'lunch', at(12, day=date(2026, 12, 2)))   # 다른 날짜 점심
    store.record_meal('B', 'm1', 'dinner', at(12, 30))                       # 같은 날 다른 끼니
    results = mr.run_due_evaluations(store, ['A', 'B'], now=at(13), cooking_states={'A': 'idle', 'B': 'active'})
    a, b = results
    assert by_slot(a, 'm1', 'lunch').reason == 'recorded' and not a.intents
    assert [(i.key.household_id, i.key.meal_slot, i.voice) for i in b.intents] == [('B', 'lunch', False)]
    mr.respond(store, key('m1', 'lunch', household='B'), 'decline', attempt=1, now=at(13, 1))
    assert store.get_reminder(key('m1', 'lunch', household='A')) is None


def test_next_evaluation_time_for_scheduler():
    store = store_with('mom')
    result = evaluate(store, at(10))
    assert result.next_evaluation_at == at(13)
    assert by_slot(result, 'mom', 'breakfast').outcome == 'notify'
