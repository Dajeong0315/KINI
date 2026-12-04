"""냉장고 재료 변화 판단 시험 (더미 Vision 결과)."""
from datetime import date, datetime, time, timedelta, timezone

import pytest

from modules.meal_record.fridge_activity import (DummyFridgeVisionSource, assess_fridge_activity, demo_captures,
                                                 parse_capture)
from modules.meal_record.meal_reminders import KST

DAY = date(2026, 12, 4)
NOON = time(12)
H = 'house-1'


def capture(cid, at, added=(), removed=()):
    return {'capture_id': cid, 'source': 'dummy', 'captured_at': at.isoformat(),
            'added': [dict(item_id=i, name=n, quantity=q) for i, n, q in added],
            'removed': [dict(item_id=i, name=n, quantity=q) for i, n, q in removed]}


def at(h, m=0, day=DAY):
    return datetime.combine(day, time(h, m), tzinfo=KST)


def assess(source, now=at(13)):
    return assess_fridge_activity(source, H, meal_date=DAY, meal_slot='lunch', meal_time=NOON, now=now)


def test_removed_ingredients_in_window_mean_changed_and_are_summed():
    src = DummyFridgeVisionSource({H: [capture('a', at(11, 20), removed=[('egg', '달걀', 2)]),
                                       capture('b', at(12, 10), removed=[('egg', '달걀', 1), ('kimchi', '김치·묵은지', 1)])]})
    result = assess(src)
    assert result.status == 'changed'
    assert {(r.name, r.quantity) for r in result.removed} == {('달걀', 3), ('김치', 1)}
    assert result.captures_checked == 2


def test_only_added_items_is_not_a_meal_signal():
    src = DummyFridgeVisionSource({H: [capture('a', at(11), added=[('milk', '우유', 2)])]})
    result = assess(src)
    assert (result.status, result.reason) == ('unchanged', 'no_removal_in_window')


def test_no_capture_is_unchanged_but_vision_failure_is_unknown():
    src = DummyFridgeVisionSource({})
    assert (assess(src).status, assess(src).reason) == ('unchanged', 'no_capture_in_window')
    src.unavailable = True
    assert (assess(src).status, assess(src).reason) == ('unknown', 'vision_unavailable')


def test_window_is_two_hours_before_meal_until_detection_time_inclusive():
    src = DummyFridgeVisionSource({H: [
        capture('early', at(9, 59), removed=[('a', '두부', 1)]),     # 구간 전
        capture('late', at(13, 1), removed=[('b', '대파', 1)])]})    # 감지 시점 뒤
    src.add('house-2', capture('x', at(12), removed=[('d', '치즈', 1)]))   # 다른 가구
    assert assess(src).status == 'unchanged'
    src.add(H, capture('start', at(10), removed=[('e', '양파', 1)]))   # 시작 시각 포함
    assert assess(src).status == 'changed'


def test_window_end_never_passes_now():
    src = DummyFridgeVisionSource({H: [capture('a', at(12, 40), removed=[('a', '두부', 1)])]})
    assert assess(src, now=at(12, 30)).status == 'unchanged'
    assert assess(src, now=at(12, 45)).status == 'changed'


def test_window_uses_kst_even_for_utc_capture_times():
    utc = at(11, 30).astimezone(timezone.utc)
    src = DummyFridgeVisionSource({H: [{**capture('a', at(11, 30), removed=[('a', '두부', 1)]), 'captured_at': utc.isoformat()}]})
    assert assess(src).status == 'changed'


@pytest.mark.parametrize('bad', [
    {'captured_at': '2026-12-04T12:00:00'},                                  # 시간대 없음
    {'removed': [{'item_id': 'a', 'name': '두부', 'quantity': 1.5}]},        # 개수가 아님(질량 금지)
    {'removed': [{'item_id': 'a', 'quantity': 1}, {'item_id': 'a', 'quantity': 1}]},
    {'capture_id': ''},
])
def test_invalid_capture_is_rejected(bad):
    with pytest.raises(ValueError):
        parse_capture({**capture('ok', at(12)), **bad})


def test_unknown_objects_and_zero_counts_are_not_changes():
    parsed = parse_capture(capture('a', at(12), removed=[('unknown_3', '', 1), ('tofu', '두부', 0)]))
    assert parsed.removed == ()


def test_duplicate_capture_id_is_rejected():
    src = DummyFridgeVisionSource({H: [capture('a', at(12))]})
    with pytest.raises(ValueError):
        src.add(H, capture('a', at(12, 5)))


def test_demo_day_uses_fridge_only_for_dinner(tmp_path):
    import json
    path = tmp_path / 'dummy.json'
    path.write_text(json.dumps({H: demo_captures(DAY)}, ensure_ascii=False), encoding='utf-8')
    src = DummyFridgeVisionSource.from_file(path)
    status = {slot: assess_fridge_activity(src, H, meal_date=DAY, meal_slot=slot, meal_time=t, now=at(21)).status
              for slot, t in (('breakfast', time(8)), ('lunch', time(12)), ('dinner', time(18)))}
    assert status == {'breakfast': 'unchanged', 'lunch': 'unchanged', 'dinner': 'changed'}


def test_lookback_constant_is_documented_value():
    from modules.meal_record import fridge_activity
    assert fridge_activity.LOOKBACK == timedelta(hours=2)
