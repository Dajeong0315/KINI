"""식사 시간 전후 냉장고 재료 변화 판단 (Vision 연결부, 담당: 조민준).

- 입력은 Vision 비교 결과(`modules/vision/kini_result_bridge.py`의 `capture_id·source·added·removed`)에
  촬영 시각 `captured_at`을 더한 형식이다. 지금은 더미 데이터로 동작하고, 실제 Vision 연결은 이후 작업이다.
- '꺼냄(removed)'만 식사 재료 사용 신호로 본다. '넣음(added)'은 장보기·보관이라 식사 신호가 아니다.
- 냉장고 변화는 기록 안내의 입력 방식을 고르는 참고 정보다. 식사 기록·먹지 않음·섭취량을 만들지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from typing import Iterable, Literal, Mapping, Protocol

from .meal_reminders import DETECTION_DELAY, KST, MEAL_SLOTS, to_kst

# [설계 선택·검수 대상] 식사 시각 2시간 전부터 감지 시점(식사 시각 + 1시간)까지를 그 끼니의 재료 사용 구간으로 본다.
LOOKBACK = timedelta(hours=2)
MAX_CAPTURES = 500

ActivityStatus = Literal['changed', 'unchanged', 'unknown']


class FridgeVisionUnavailable(Exception):
    """Vision 결과를 읽지 못함. 냉장고 변화 여부를 '변화 없음'으로 추정하지 않는다."""


@dataclass(frozen=True)
class FridgeItemChange:
    item_id: str
    name: str
    quantity: int


@dataclass(frozen=True)
class FridgeCapture:
    capture_id: str
    captured_at: datetime
    source: str
    added: tuple[FridgeItemChange, ...]
    removed: tuple[FridgeItemChange, ...]


def _changes(entries, label) -> tuple[FridgeItemChange, ...]:
    if not isinstance(entries, list) or len(entries) > 100:
        raise ValueError(f'{label} must be a list of at most 100 items')
    result, seen = [], set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError(f'{label} entries must be objects')
        item = entry.get('item_id')
        if not isinstance(item, str) or not item.strip() or item in seen:
            raise ValueError(f'{label} item_id must be unique non-empty text')
        seen.add(item)
        count = entry.get('quantity')
        if type(count) is not int or not 0 <= count <= 100:
            raise ValueError('quantity must be an integer count 0..100 (never grams)')
        if item.lower().startswith('unknown') or count == 0:
            continue                  # 이름 없는 물체·0개는 변화로 세지 않는다(Vision 전송 규칙과 같음)
        name = str(entry.get('name') or item).split('·')[0].strip()[:100] or item
        result.append(FridgeItemChange(item, name, count))
    return tuple(result)


def parse_capture(value: Mapping) -> FridgeCapture:
    """Vision 비교 결과 한 건을 검증한다. 형식이 틀리면 ValueError."""
    if not isinstance(value, Mapping):
        raise ValueError('capture must be an object')
    capture_id = value.get('capture_id')
    if not isinstance(capture_id, str) or not 1 <= len(capture_id) <= 200:
        raise ValueError('capture_id is required')
    source = value.get('source')
    if not isinstance(source, str) or not source.strip():
        raise ValueError('source is required')
    try:
        captured_at = to_kst(datetime.fromisoformat(value.get('captured_at')), 'captured_at')
    except (TypeError, ValueError):
        raise ValueError('captured_at must be an ISO datetime with timezone') from None
    return FridgeCapture(capture_id, captured_at, source.strip(),
                         _changes(value.get('added', []), 'added'), _changes(value.get('removed', []), 'removed'))


class FridgeVisionSource(Protocol):
    """Vision 결과 조회 계약. 조회 실패는 FridgeVisionUnavailable로 올린다."""

    def captures(self, household_id: str, start: datetime, end: datetime) -> list[FridgeCapture]: ...


class DummyFridgeVisionSource:
    """더미 Vision 결과. 가구별 비교 결과 목록을 메모리에 두고 구간으로 조회한다."""

    def __init__(self, captures_by_household: Mapping[str, Iterable[Mapping]] | None = None):
        self._data: dict[str, list[FridgeCapture]] = {}
        self.unavailable = False          # True면 조회 실패를 흉내 낸다
        for household, captures in (captures_by_household or {}).items():
            for capture in captures:
                self.add(household, capture)

    @classmethod
    def from_file(cls, path) -> 'DummyFridgeVisionSource':
        """{"<가구 UUID>": [비교 결과, ...]} 형식 JSON 파일."""
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('dummy file must map household ids to capture lists')
        return cls(data)

    def add(self, household_id, capture: Mapping | FridgeCapture):
        parsed = capture if isinstance(capture, FridgeCapture) else parse_capture(capture)
        bucket = self._data.setdefault(str(household_id), [])
        if any(c.capture_id == parsed.capture_id for c in bucket):
            raise ValueError(f'duplicate capture_id {parsed.capture_id}')
        bucket.append(parsed)

    def captures(self, household_id, start, end):
        if self.unavailable:
            raise FridgeVisionUnavailable('dummy vision source is marked unavailable')
        start, end = to_kst(start, 'start'), to_kst(end, 'end')
        found = [c for c in self._data.get(str(household_id), []) if start <= c.captured_at <= end]
        return sorted(found, key=lambda c: c.captured_at)[:MAX_CAPTURES]


@dataclass(frozen=True)
class FridgeActivity:
    status: ActivityStatus
    reason: str
    window_start: datetime
    window_end: datetime
    removed: tuple[FridgeItemChange, ...] = ()
    captures_checked: int = 0

    def to_dict(self) -> dict:
        return {'status': self.status, 'reason': self.reason,
                'window_start': self.window_start.isoformat(), 'window_end': self.window_end.isoformat(),
                'removed': [{'name': r.name, 'quantity': r.quantity} for r in self.removed],
                'captures_checked': self.captures_checked}


def activity_window(meal_date: date, meal_time: time, now: datetime) -> tuple[datetime, datetime]:
    meal_at = datetime.combine(meal_date, meal_time, tzinfo=KST)
    return meal_at - LOOKBACK, min(to_kst(now), meal_at + DETECTION_DELAY)


def assess_fridge_activity(source: FridgeVisionSource, household_id, *, meal_date: date, meal_slot: str,
                           meal_time: time, now: datetime) -> FridgeActivity:
    """그 끼니 구간에 재료를 꺼낸 기록이 있는지 판단한다.

    changed: 꺼냄이 1건 이상 / unchanged: 조회는 됐고 꺼냄이 없음 / unknown: 조회 실패·구간 없음.
    """
    if meal_slot not in MEAL_SLOTS:
        raise ValueError(f'meal_slot must be one of {MEAL_SLOTS}')
    start, end = activity_window(meal_date, meal_time, now)
    if end <= start:
        return FridgeActivity('unknown', 'window_not_started', start, end)
    try:
        captures = source.captures(str(household_id), start, end)
    except FridgeVisionUnavailable:
        return FridgeActivity('unknown', 'vision_unavailable', start, end)
    removed: dict[str, list] = {}
    for capture in captures:
        for change in capture.removed:
            entry = removed.setdefault(change.item_id, [change.name, 0])
            entry[1] += change.quantity
    items = tuple(FridgeItemChange(item, name, count) for item, (name, count) in removed.items())
    if items:
        return FridgeActivity('changed', 'ingredients_removed', start, end, items, len(captures))
    reason = 'no_removal_in_window' if captures else 'no_capture_in_window'
    return FridgeActivity('unchanged', reason, start, end, (), len(captures))


def demo_captures(meal_date: date, *, used_slots: Iterable[str] = ('dinner',),
                  restock_slots: Iterable[str] = ('breakfast',)) -> list[dict]:
    """시연용 더미 Vision 결과. used_slots 끼니에는 재료를 꺼내고, restock_slots 끼니에는 장보기(넣음)만 한다.

    기본값은 점심·아침에 꺼냄이 없고(=냉장고 재료를 쓰지 않음) 저녁에만 두부·대파를 꺼낸 하루다.
    """
    stamp = meal_date.isoformat()
    plan = {'breakfast': time(7, 20), 'lunch': time(11, 30), 'dinner': time(17, 30)}
    captures = []
    for slot in restock_slots:
        captures.append({'capture_id': f'dummy-{stamp}-{slot}-restock', 'source': 'dummy',
                         'captured_at': datetime.combine(meal_date, plan[slot], tzinfo=KST).isoformat(),
                         'added': [{'item_id': 'milk', 'name': '우유', 'quantity': 1}], 'removed': []})
    for slot in used_slots:
        captures.append({'capture_id': f'dummy-{stamp}-{slot}-cook', 'source': 'dummy',
                         'captured_at': datetime.combine(meal_date, plan[slot], tzinfo=KST).isoformat(),
                         'added': [], 'removed': [{'item_id': 'tofu', 'name': '두부', 'quantity': 1},
                                                  {'item_id': 'green_onion', 'name': '대파', 'quantity': 1}]})
    return captures
