from datetime import date, datetime, timezone

import pytest

from modules.report.report_data import (NOT_FOR_RECORD, analyze_member, item_value, kst_today,
                                             monthly_period, weekly_period)
from modules.report.tests.helpers import FULL, full_day, item, meal, member

TODAY = date(2026, 12, 7)                       # 월요일
WEEK = weekly_period(TODAY)


# ---------------------------------------------------------------- 기간 (FR-187, USER-76)

def test_weekly_period_is_previous_completed_monday_to_sunday():
    assert (WEEK.start, WEEK.end) == (date(2026, 11, 30), date(2026, 12, 6))
    sunday = weekly_period(date(2026, 12, 6))
    assert (sunday.start, sunday.end) == (date(2026, 11, 23), date(2026, 11, 29))


def test_unfinished_week_and_month_are_refused():
    with pytest.raises(ValueError):
        weekly_period(TODAY, week_of=TODAY)
    with pytest.raises(ValueError):
        monthly_period(TODAY, '2026-12')


def test_monthly_period_previous_month_and_year_boundary():
    nov = monthly_period(TODAY)
    assert (nov.start, nov.end) == (date(2026, 11, 1), date(2026, 11, 30))
    dec = monthly_period(date(2027, 1, 5))
    assert (dec.start, dec.end) == (date(2026, 12, 1), date(2026, 12, 31))
    assert monthly_period(TODAY, '2026-02').end == date(2026, 2, 28)


def test_kst_today_uses_korean_date():
    assert kst_today(datetime(2026, 12, 6, 15, 30, tzinfo=timezone.utc)) == date(2026, 12, 7)


# ---------------------------------------------------------------- 값 읽기

def test_item_value_calculated_estimated_and_pending():
    calc = item('a', {'energy_kcal': 100})
    est = item('b', {'energy_kcal': 200}, status='estimated')
    assert item_value(calc, 'energy_kcal', 'exclude') == (100.0, 'calculated')
    assert item_value(est, 'energy_kcal', 'reference') == (200.0, 'estimated')
    assert item_value(est, 'energy_kcal', 'exclude') == (None, None)
    assert item_value(calc, 'protein_g', 'reference') == (None, None)          # 대기 값은 0이 아니다
    assert item_value(item('c', {}, fiber=4.5), 'fiber_g', 'exclude') == (4.5, 'calculated')


def test_operational_meal_snapshot_preserves_fiber_in_report():
    from uuid import uuid4
    from app.services.lg_kini_repository import meal_snapshot
    value = meal_snapshot(str(uuid4()), '합성 음식', 1, 'servings', {'energy_kcal':100,'fiber_g':4.5},
                          basis={'source':'synthetic-integration'})
    assert 'fiber_g' not in value['nutrition']
    assert item_value(value,'fiber_g','exclude') == (4.5,'calculated')
    assert item_value(value,'protein_g','reference') == (None,None)


# ---------------------------------------------------------------- 누락·먹지 않음·중복

def test_missing_meal_is_not_zero_but_skipped_is_known_zero():
    meals = [*full_day(date(2026, 11, 30)),
             meal(date(2026, 12, 1), 'breakfast', status='skipped'),
             *full_day(date(2026, 12, 1))[1:],
             *full_day(date(2026, 12, 2))[1:]]                                # 12-02 아침 기록 없음
    a = analyze_member(member(), meals, WEEK)
    energy = a['nutrients']['energy_kcal']
    assert energy['complete_days'] == 2
    assert energy['daily_mean'] == pytest.approx((1800 + 1200) / 2)
    assert a['recording']['skipped_meals'] == 1
    day = {d['date']: d for d in a['recording']['by_day']}
    assert day['2026-12-02']['slots']['breakfast']['state'] == 'unrecorded'


def test_draft_is_not_recorded_and_duplicates_count_once():
    day = date(2026, 11, 30)
    meals = [meal(day, 'breakfast', status='draft'),
             meal(day, 'lunch', [item('라면', FULL)], updated='2026-01-01T00:00:01'),
             meal(day, 'lunch', [item('비빔밥', FULL)], updated='2026-01-01T00:00:02')]
    a = analyze_member(member(), meals, WEEK)
    cells = a['recording']['by_day'][0]['slots']
    assert cells['breakfast']['state'] == 'draft'
    assert cells['lunch']['menus'] == ['비빔밥']
    assert [m['name'] for m in a['menus']] == ['비빔밥']


# ---------------------------------------------------------------- 충분성·방향 (USER-80, FR-188·193)

def test_fewer_than_three_complete_days_gives_no_direction_and_asks_to_record():
    meals = [*full_day(date(2026, 11, 30)), *full_day(date(2026, 12, 1))]
    a = analyze_member(member(), meals, WEEK)
    assert a['directions'] == []
    assert a['sufficiency']['sufficient'] is False
    assert a['sufficiency']['question'] == NOT_FOR_RECORD
    assert a['sufficiency']['record_context']['start'] == '2026-11-30'


def test_three_complete_days_give_sodium_decrease_and_protein_increase():
    meals = [m for d in (30,) for m in full_day(date(2026, 11, d))]
    meals += [m for d in (1, 2) for m in full_day(date(2026, 12, d))]
    a = analyze_member(member(), meals, WEEK)
    directions = {d['nutrient']: d for d in a['directions']}
    assert directions['sodium_mg']['direction'] == 'decrease'            # 3600mg > 2300mg(CDRR)
    assert directions['protein_g']['direction'] == 'increase'            # 30g < 50g(RNI)
    assert directions['sodium_mg']['top_sources'][0]['menu'] == '김치찌개'
    assert 'energy_kcal' not in directions                               # 간식 제외라 열량 늘리기는 내지 않음
    assert a['sufficiency']['question'] is None


def test_energy_decrease_only_with_weight_goal():
    big = dict(FULL, energy_kcal=1000)
    meals = [m for d in (1, 2, 3) for m in full_day(date(2026, 12, d), values=big)]
    plain = analyze_member(member(), meals, WEEK)
    assert all(d['nutrient'] != 'energy_kcal' for d in plain['directions'])
    goal = member(preferences={'food': [{'kind': 'strategy', 'value': 'weight_management'}]})
    limited = analyze_member(goal, meals, WEEK)
    assert any(d['nutrient'] == 'energy_kcal' and d['direction'] == 'decrease' for d in limited['directions'])
    assert limited['directions'][0]['health_limited'] is True            # 건강 정보 관련 항목이 먼저
    assert 'limit_energy' in limited['caution_codes']


def test_estimate_policy_exclude_ignores_ai_estimates():
    meals = [m for d in (1, 2, 3) for m in full_day(date(2026, 12, d), status='estimated')]
    assert analyze_member(member(), meals, WEEK, policy='reference')['nutrients']['sodium_mg']['basis'] == 'includes_estimate'
    excluded = analyze_member(member(), meals, WEEK, policy='exclude')
    assert excluded['nutrients']['sodium_mg']['daily_mean'] is None
    assert excluded['directions'] == []


# ---------------------------------------------------------------- 식습관 (USER-84)

def test_repeated_menu_needs_two_consecutive_weeks():
    history = [meal(date(2026, 11, 25), 'dinner', [item('된장찌개', FULL)])]
    meals = [meal(date(2026, 12, 2), 'dinner', [item('된장찌개', FULL)]),
             meal(date(2026, 12, 3), 'lunch', [item('라면', FULL)])]
    a = analyze_member(member(), meals, WEEK, history=history)
    assert [r['menu'] for r in a['repeated_menus']] == ['된장찌개']
    favorites = {f['name']: f for f in a['favorites']}
    assert '2주 연속 매주 먹음' in favorites['된장찌개']['evidence']
    assert '라면' not in favorites                                       # 지난주 한 번은 참고일 뿐


def test_explicit_dislike_and_bad_rating_override_frequency():
    row = member(preferences={'food': [{'kind': 'dislike', 'value': '라면'}, {'kind': 'like', 'value': '비빔밥'}]})
    meals = [meal(date(2026, 12, d), 'lunch', [item('라면', FULL)]) for d in (1, 2, 3)]
    meals += [meal(date(2026, 12, 4), 'dinner', [item('짜장면', FULL)], feedback={'taste': 'bad'}),
              meal(date(2026, 12, 5), 'dinner', [item('짜장면', FULL)])]
    a = analyze_member(row, meals, WEEK)
    favorites = [f['name'] for f in a['favorites']]
    dislikes = {d['name']: d['evidence'] for d in a['dislikes']}
    assert '라면' not in favorites and '짜장면' not in favorites
    assert dislikes['라면'] == ['직접 입력한 비선호'] and dislikes['짜장면'] == ['맛 평가: 별로였어요']
    assert favorites[0] == '비빔밥'


def test_monthly_trend_has_partial_boundary_weeks():
    a = analyze_member(member(), full_day(date(2026, 11, 3)), monthly_period(TODAY))
    trend = a['weekly_trend']
    assert trend[0]['week_start'] == '2026-11-01' and trend[0]['week_end'] == '2026-11-01'
    assert trend[-1]['week_end'] == '2026-11-30'
    assert sum(w['complete_days'] for w in trend) == 1
