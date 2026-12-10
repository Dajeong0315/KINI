"""주간·월간 식사 보고서의 로컬 집계 (담당: 조민준).

AI 없이 계산한다. AI가 실패해도 이 결과만으로 보고서 수치를 보여 준다(FR-103).

근거 규칙 (docs/01_제출문서 01~04)
- 주간 보고서: 지난 월~일(KST) 완료 주의 확정 식사(FR-187, USER-76). 화면의 '오늘 포함 최근 7일'과 다르다.
- 영양 보완 방향은 아침·점심·저녁이 모두 계산 가능한 날이 3일 이상인 영양소만 낸다(FR-188, USER-80).
  미달이면 기록 부족 상태로 두고 추가 기록 여부를 묻는다(FR-193).
- 미기록·반영 대기 값은 0으로 넣지 않는다(FR-104). '먹지 않음'(skipped)은 확인된 0 섭취다(13번 6.7).
- 간식은 제외하고 기록된 식사 기준이다(FR-090, USER-23). 부분 합계를 하루 전체 섭취로 단정하지 않는다.
- 반복 선호: 연속 두 완료 주에 각 1회 이상 먹은 메뉴(USER-84). 직접 입력한 선호/비선호가 추정보다 우선한다.
- 목표: app/services/nutrition_targets.profile_goals(2025 KDRIs + 저장 목표, 13번 6.2~6.6)를 그대로 쓴다.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import math
import re
from typing import Iterable, Mapping

from app.services.nutrition_targets import profile_goals
from modules.meal_record.meal_analysis import CAUTION_NUTRIENT, HealthProfile

KST = timezone(timedelta(hours=9), 'KST')
NUTRIENTS = ('energy_kcal', 'protein_g', 'carbohydrate_g', 'fat_g', 'sodium_mg', 'sugar_g', 'fiber_g')
LABELS = {'energy_kcal': ('열량', 'kcal'), 'protein_g': ('단백질', 'g'), 'carbohydrate_g': ('탄수화물', 'g'),
          'fat_g': ('지방', 'g'), 'sodium_mg': ('나트륨', 'mg'), 'sugar_g': ('당류', 'g'),
          'fiber_g': ('식이섬유', 'g')}
SLOTS = ('breakfast', 'lunch', 'dinner')
SLOT_LABELS = {'breakfast': '아침', 'lunch': '점심', 'dinner': '저녁'}
WEEKDAYS = '월화수목금토일'
MIN_COMPLETE_DAYS = 3                      # USER-80
ESTIMATE_POLICIES = ('reference', 'exclude')
# 기존 주간 보완 규칙(lg_kini_repository.weekly_memory)과 같은 방향
INCREASE_WHEN_BELOW = frozenset({'protein_g', 'fiber_g'})
DECREASE_WHEN_ABOVE = frozenset({'sodium_mg', 'sugar_g'})
LIKE_KINDS = frozenset({'like', 'favorite', 'prefer', 'preference'})
DISLIKE_KINDS = frozenset({'dislike', 'avoid'})
NOT_FOR_RECORD = '주간 기록이 충분하지 않아요. 추가 기록을 남기시겠어요?'      # FR-193 문구

_PHONE = re.compile(r'(?:\+?\d{1,3}[-. ]?)?\d{2,4}[-. ]?\d{3,4}[-. ]?\d{4}')
_EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[\w.]+')


# ---------------------------------------------------------------- 기간

@dataclass(frozen=True)
class Period:
    kind: str           # weekly | monthly
    start: date
    end: date

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]

    @property
    def label(self) -> str:
        if self.kind == 'monthly':
            return f'{self.start.year}년 {self.start.month}월'
        return f'{self.start:%Y-%m-%d}(월) ~ {self.end:%Y-%m-%d}(일)'

    def to_dict(self) -> dict:
        return {'kind': self.kind, 'start': self.start.isoformat(), 'end': self.end.isoformat(),
                'day_count': len(self.days), 'label': self.label}


def kst_today(now: datetime | None = None) -> date:
    """서버 시간대와 관계없이 한국 날짜(13번 6.7)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=KST)
    return now.astimezone(KST).date()


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def weekly_period(today: date, week_of: date | None = None) -> Period:
    """기본은 today 기준 지난 월~일 완료 주. week_of를 주면 그 날짜가 속한 주(완료된 주만 허용)."""
    start = monday_of(week_of) if week_of else monday_of(today) - timedelta(days=7)
    end = start + timedelta(days=6)
    if end >= today:
        raise ValueError('아직 끝나지 않은 주예요. 지난 월~일 완료 주만 보고서를 만들 수 있어요.')
    return Period('weekly', start, end)


def monthly_period(today: date, month: str | None = None) -> Period:
    """기본은 지난달(완료 월). month='YYYY-MM'이면 그 달(완료된 달만 허용)."""
    if month:
        try:
            year, mon = (int(x) for x in month.split('-'))
            start = date(year, mon, 1)
        except (ValueError, TypeError):
            raise ValueError('월은 YYYY-MM 형식으로 입력해 주세요.') from None
    else:
        first = today.replace(day=1)
        start = (first - timedelta(days=1)).replace(day=1)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    if end >= today:
        raise ValueError('아직 끝나지 않은 달이에요. 완료된 달만 월간 보고서를 만들 수 있어요.')
    return Period('monthly', start, end)


# ---------------------------------------------------------------- 값 읽기

def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def clean_name(value, limit: int = 40) -> str | None:
    """메뉴 이름 정리. 전화번호·이메일은 가린다(외부로 나갈 수 있으므로)."""
    if not isinstance(value, str):
        return None
    text = ' '.join(value.split())
    text = _EMAIL.sub('[가림]', _PHONE.sub('[가림]', text))
    return text[:limit] or None


def item_value(item: Mapping, nutrient: str, policy: str) -> tuple[float | None, str | None]:
    """meals.items[] 한 항목의 섭취 영양값(이미 섭취량이 곱해진 값)과 근거.

    calculated → 확정값. pending + estimate(AI 추정) → policy='reference'일 때만 '추정'으로 사용.
    식이섬유는 6종 밖이라 additional_nutrition.fiber_g와 기존 별칭에서도 찾는다.
    """
    facts = item.get('nutrition') if isinstance(item.get('nutrition'), Mapping) else {}
    fact = facts.get(nutrient)
    if nutrient == 'fiber_g' and not isinstance(fact, Mapping):
        additional = item.get('additional_nutrition') if isinstance(item.get('additional_nutrition'), Mapping) else {}
        extra = item.get('extra_nutrition') if isinstance(item.get('extra_nutrition'), Mapping) else {}
        fact = additional.get('fiber_g') or facts.get('dietary_fiber_g') or extra.get('fiber_g')
    if not isinstance(fact, Mapping):
        return None, None
    if fact.get('status') == 'calculated':
        value = _num(fact.get('amount'))
        return (value, 'calculated') if value is not None else (None, None)
    if policy == 'reference':
        estimate = fact.get('estimate')
        if isinstance(estimate, Mapping) and _num(estimate.get('amount')) is not None:
            return _num(estimate['amount']), 'estimated'
        if fact.get('status') == 'estimated' and _num(fact.get('amount')) is not None:   # 로컬 기록 모양
            return _num(fact['amount']), 'estimated'
    return None, None


def _taste(meal: Mapping, item: Mapping, item_count: int) -> str | None:
    """구성원 한 명의 식사 평가. 식사 단위 평가는 메뉴가 하나일 때만 그 메뉴 평가로 본다(기존 규칙)."""
    own = item.get('feedback') if isinstance(item.get('feedback'), Mapping) else {}
    meal_fb = meal.get('feedback') if isinstance(meal.get('feedback'), Mapping) else {}
    taste = own.get('taste')
    if 'taste' in meal_fb:
        taste = meal_fb['taste'] if item_count == 1 else taste
    return taste if taste in ('good', 'okay', 'bad') else None


# ---------------------------------------------------------------- 끼니 단위

@dataclass(frozen=True)
class MealView:
    day: date
    slot: str
    status: str                                     # confirmed | skipped
    menus: tuple[str, ...] = ()
    foods: tuple[str, ...] = ()                     # AI가 알아본 구성 음식(entry.foods)
    values: Mapping[str, float | None] = field(default_factory=dict)
    basis: Mapping[str, str | None] = field(default_factory=dict)       # calculated | estimated | skipped
    per_menu: Mapping[str, Mapping[str, float]] = field(default_factory=dict)   # 메뉴 → 영양소 → 값
    tastes: Mapping[str, str] = field(default_factory=dict)              # 메뉴 → good | okay | bad
    order: tuple = ()


def meal_view(meal: Mapping, policy: str) -> MealView | None:
    day = meal['meal_date'] if isinstance(meal['meal_date'], date) else date.fromisoformat(str(meal['meal_date']))
    if meal.get('meal_slot') not in SLOTS:
        return None
    order = (day, SLOTS.index(meal['meal_slot']), str(meal.get('updated_at') or ''), str(meal.get('id') or ''))
    if meal.get('status') == 'skipped':
        return MealView(day, meal['meal_slot'], 'skipped', values=dict.fromkeys(NUTRIENTS, 0.0),
                        basis=dict.fromkeys(NUTRIENTS, 'skipped'), order=order)
    if meal.get('status') != 'confirmed':
        return None                                                # draft = 아직 기록 안 됨
    items = [i for i in meal.get('items') or [] if isinstance(i, Mapping)]
    if not items:
        return None
    menus, foods, per_menu, tastes = [], [], defaultdict(dict), {}
    values, basis = {}, {}
    for n in NUTRIENTS:
        parts, kinds = [], set()
        for item in items:
            value, kind = item_value(item, n, policy)
            parts.append(value)
            kinds.add(kind)
            name = clean_name(item.get('name'))
            if name and value is not None:
                per_menu[name][n] = per_menu[name].get(n, 0.0) + value
        complete = all(v is not None for v in parts)
        values[n] = math.fsum(parts) if complete else None
        basis[n] = ('estimated' if 'estimated' in kinds else 'calculated') if complete else None
    for item in items:
        name = clean_name(item.get('name'))
        if name and name not in menus:
            menus.append(name)
            taste = _taste(meal, item, len(items))
            if taste:
                tastes[name] = taste
        entry = item.get('entry') if isinstance(item.get('entry'), Mapping) else {}
        for food in entry.get('foods') or []:
            food = clean_name(food, 30)
            if food and food not in foods:
                foods.append(food)
    return MealView(day, meal['meal_slot'], 'confirmed', tuple(menus), tuple(foods), values, basis,
                    {k: dict(v) for k, v in per_menu.items()}, tastes, order)


def _views(meals: Iterable[Mapping], member_id: str, start: date, end: date, policy: str) -> dict:
    """(날짜, 끼니) → MealView. 같은 칸이 여러 번 오면(수정·재전송) 마지막 한 건만 센다(FR-076·077)."""
    out = {}
    external=[]
    for meal in meals:
        if str(meal.get('member_id')) != member_id:
            continue
        view = meal_view(meal, policy)
        if view is None or not start <= view.day <= end:
            continue
        if meal.get('catalog_external'):
            external.append((str(meal['id']),view))
            continue
        key = (view.day, view.slot)
        if key not in out or view.order > out[key].order:
            out[key] = view
    # Catalog outside meals are distinct dishes, not revisions of a home meal.
    # Repeated copies of the same outside record count once.
    seen=set()
    for external_id,view in external:
        if external_id in seen:continue
        seen.add(external_id);key=(view.day,view.slot);old=out.get(key)
        if not old or old.status=='skipped':out[key]=view;continue
        values={n:old.values[n]+view.values[n] if old.values.get(n) is not None and view.values.get(n) is not None else None for n in NUTRIENTS}
        basis={n:('estimated' if 'estimated' in (old.basis.get(n),view.basis.get(n)) else 'calculated')
               if values[n] is not None else None for n in NUTRIENTS}
        per_menu={name:dict(facts) for name,facts in old.per_menu.items()}
        for name,facts in view.per_menu.items():
            for n,value in facts.items():per_menu.setdefault(name,{})[n]=per_menu.get(name,{}).get(n,0)+value
        out[key]=MealView(view.day,view.slot,'confirmed',tuple(dict.fromkeys(old.menus+view.menus)),
                         old.foods+view.foods,values,basis,per_menu,{**old.tastes,**view.tastes},max(old.order,view.order))
    return out


def _drafts(meals: Iterable[Mapping], member_id: str, start: date, end: date) -> set:
    found = set()
    for meal in meals:
        if str(meal.get('member_id')) == member_id and meal.get('status') == 'draft':
            day = meal['meal_date'] if isinstance(meal['meal_date'], date) else date.fromisoformat(str(meal['meal_date']))
            if start <= day <= end:
                found.add((day, meal.get('meal_slot')))
    return found


# ---------------------------------------------------------------- 구성원 정보

def member_profile(row: Mapping) -> dict:
    """kini_private.members 한 행 → 목표 계산용 프로필(lg_kini_repository.profile과 같은 해석)."""
    physical = row.get('profile') if isinstance(row.get('profile'), Mapping) else {}
    stored = row.get('nutrition_targets') if isinstance(row.get('nutrition_targets'), Mapping) else {}
    targets, sources = {}, {}
    for raw_key, fact in stored.items():
        key = 'fiber_g' if raw_key == 'dietary_fiber_g' else raw_key
        if key not in NUTRIENTS:
            continue
        value = _num(fact.get('amount')) if isinstance(fact, Mapping) else _num(fact)
        if value:
            targets[key] = value
            sources[key] = (fact.get('source_type') or fact.get('source') or 'configured') \
                if isinstance(fact, Mapping) else 'configured'
    profile = {'id': str(row['id']), 'name': row.get('name') or '구성원', 'age': row.get('age'),
               'targets': targets, 'target_sources': sources}
    for key in ('height_cm', 'weight_kg', 'activity_level', 'reference_sex'):
        profile[key] = physical.get(key)
    return profile


def member_goals(row: Mapping) -> dict:
    profile = member_profile(row)
    if not isinstance(profile['age'], int):
        return {'targets': dict(profile['targets']), 'target_sources': dict(profile['target_sources']),
                'target_ranges': {}}
    return profile_goals(profile)


def explicit_preferences(row: Mapping) -> tuple[list[str], list[str]]:
    prefs = row.get('preferences') if isinstance(row.get('preferences'), Mapping) else {}
    likes, dislikes = [], []
    for entry in prefs.get('food') or []:
        if not isinstance(entry, Mapping):
            continue
        value = clean_name(entry.get('value'), 30)
        if not value:
            continue
        if entry.get('kind') in LIKE_KINDS and value not in likes:
            likes.append(value)
        elif entry.get('kind') in DISLIKE_KINDS and value not in dislikes:
            dislikes.append(value)
    return likes, dislikes


# ---------------------------------------------------------------- 판정

def judge(nutrient: str, mean: float | None, target: float | None, bounds: Mapping | None,
          limited: bool) -> str:
    """목표 대비 상태. limited: 건강 정보(질환·목표)로 줄일 영양소로 지정됨."""
    if mean is None:
        return 'insufficient'
    if bounds:
        return 'below_range' if mean < bounds['min'] else 'above_range' if mean > bounds['max'] else 'within_range'
    if target is None:
        return 'no_target'
    if nutrient in DECREASE_WHEN_ABOVE or limited:
        return 'above' if mean > target else 'within_limit'
    return 'below' if mean < target else 'met'


def direction_for(nutrient: str, status: str, complete_days: int, limited: bool) -> str | None:
    if complete_days < MIN_COMPLETE_DAYS:
        return None
    if status == 'below_range' and nutrient != 'energy_kcal':
        return 'increase'
    if status in ('above_range', 'above'):
        # 열량은 체중 관리 등으로 줄일 영양소일 때만 '줄여 가기'를 낸다. 간식 제외 기록이라 '더 먹기'는 내지 않는다.
        return 'decrease' if nutrient != 'energy_kcal' or limited else None
    if status == 'below' and nutrient in INCREASE_WHEN_BELOW:
        return 'increase'
    return None


STATUS_LABELS = {'insufficient': '기록 부족', 'no_target': '목표 없음', 'below_range': '범위보다 적음',
                 'within_range': '범위 안', 'above_range': '범위보다 많음', 'above': '목표보다 많음',
                 'within_limit': '목표 이내', 'below': '목표보다 적음', 'met': '목표 도달'}


def _nutrient_summary(views: Mapping, days: list[date], goals: Mapping, limited: set[str]) -> dict:
    out = {}
    for n in NUTRIENTS:
        totals, estimated = [], False
        for day in days:
            slots = [views.get((day, s)) for s in SLOTS]
            if any(v is None or v.values.get(n) is None for v in slots):
                continue
            totals.append(math.fsum(v.values[n] for v in slots))
            estimated = estimated or any(v.basis.get(n) == 'estimated' for v in slots)
        mean = math.fsum(totals) / len(totals) if totals else None
        target = goals['targets'].get(n)
        bounds = goals.get('target_ranges', {}).get(n)
        status = judge(n, mean, target, bounds, n in limited)
        label, unit = LABELS[n]
        out[n] = {'label': label, 'unit': unit, 'complete_days': len(totals),
                  'daily_mean': mean, 'target': target, 'target_range': dict(bounds) if bounds else None,
                  'target_source': goals['target_sources'].get(n), 'status': status,
                  'status_label': STATUS_LABELS[status],
                  'basis': None if mean is None else 'includes_estimate' if estimated else 'calculated',
                  'direction': direction_for(n, status, len(totals), n in limited)}
    return out


def _gap_ratio(info: Mapping) -> float:
    """목표(범위 끝)와의 상대 차이. 정렬에만 쓰고 화면 수치로 내보내지 않는다."""
    mean, bounds, target = info['daily_mean'], info['target_range'], info['target']
    if mean is None:
        return 0.0
    if bounds:
        edge = bounds['min'] if mean < bounds['min'] else bounds['max']
    else:
        edge = target
    return abs(mean - edge) / edge if edge else 0.0


def _top_sources(views: Iterable[MealView], nutrient: str, limit: int = 3) -> list[dict]:
    """이 기간에 그 영양소를 많이 준 메뉴(기록된 값만). 줄일 음식·이미 잘 드신 음식의 근거."""
    totals, counts = defaultdict(float), Counter()
    for view in views:
        for menu, facts in view.per_menu.items():
            if nutrient in facts:
                totals[menu] += facts[nutrient]
                counts[menu] += 1
    grand = math.fsum(totals.values())
    ranked = sorted(totals, key=lambda m: (-totals[m], m))[:limit]
    return [{'menu': m, 'total': totals[m], 'count': counts[m], 'per_meal': totals[m] / counts[m],
             'share': totals[m] / grand if grand else None} for m in ranked if totals[m] > 0]


def _week_sets(views: Iterable[MealView]) -> dict:
    weeks = defaultdict(set)
    for view in views:
        for menu in view.menus:
            weeks[menu].add(monday_of(view.day))
    return weeks


def repeated_menus(views: Iterable[MealView]) -> list[dict]:
    """USER-84: 연속 두 완료 주에 각 1회 이상 먹은 메뉴."""
    out = []
    for menu, weeks in _week_sets(views).items():
        ordered = sorted(weeks)
        streak = best = 1
        for prev, cur in zip(ordered, ordered[1:]):
            streak = streak + 1 if cur - prev == timedelta(days=7) else 1
            best = max(best, streak)
        if best >= 2:
            out.append({'menu': menu, 'consecutive_weeks': best, 'weeks': len(ordered)})
    return sorted(out, key=lambda r: (-r['consecutive_weeks'], -r['weeks'], r['menu']))


def _latest_tastes(views: Iterable[MealView]) -> dict:
    latest = {}
    for view in sorted(views, key=lambda v: v.order):
        for menu, taste in view.tastes.items():
            latest[menu] = taste            # 최신 평가가 이전 평가를 대신한다
    return latest


def _contains(a: str, b: str) -> bool:
    return a in b or b in a


# ---------------------------------------------------------------- 구성원 분석

def analyze_member(row: Mapping, meals: Iterable[Mapping], period: Period, *, policy: str = 'reference',
                   history: Iterable[Mapping] = ()) -> dict:
    """한 구성원의 기간 분석. history: 반복 선호 판단용 이전 기간 식사(주간 보고서는 그 전 주)."""
    if policy not in ESTIMATE_POLICIES:
        raise ValueError(f'policy must be one of {ESTIMATE_POLICIES}')
    meals = list(meals)
    member_id = str(row['id'])
    views = _views(meals, member_id, period.start, period.end, policy)
    drafts = _drafts(meals, member_id, period.start, period.end)
    days = period.days
    goals = member_goals(row)
    health = HealthProfile.from_member({**row, 'id': member_id})
    limited = {CAUTION_NUTRIENT[c] for c in health.cautions}
    likes, dislikes = explicit_preferences(row)
    allergens = list(health.allergies) if health.allergy_status == 'declared' else []

    # 기록 현황
    by_day, slot_counts = [], {s: Counter() for s in SLOTS}
    full_days = 0
    for day in days:
        cells = {}
        for slot in SLOTS:
            view = views.get((day, slot))
            state = view.status if view else 'draft' if (day, slot) in drafts else 'unrecorded'
            state = {'confirmed': 'recorded'}.get(state, state)
            slot_counts[slot][state] += 1
            cells[slot] = {'state': state, 'menus': list(view.menus) if view else []}
        if all(cells[s]['state'] in ('recorded', 'skipped') for s in SLOTS):
            full_days += 1
        by_day.append({'date': day.isoformat(), 'weekday': WEEKDAYS[day.weekday()], 'slots': cells})

    nutrients = _nutrient_summary(views, days, goals, limited)
    period_views = list(views.values())
    directions = []
    for n, info in nutrients.items():
        if info['direction']:
            directions.append({'nutrient': n, 'label': info['label'], 'unit': info['unit'],
                               'direction': info['direction'], 'daily_mean': info['daily_mean'],
                               'target': info['target'], 'target_range': info['target_range'],
                               'status': info['status'], 'basis': info['basis'],
                               'complete_days': info['complete_days'], 'health_limited': n in limited,
                               'gap_ratio': _gap_ratio(info), 'top_sources': _top_sources(period_views, n)})
    # 건강 정보로 줄일 영양소 → 줄이기 → 채우기 순, 같은 묶음은 목표와 차이가 큰 순
    directions.sort(key=lambda d: (not d['health_limited'], d['direction'] != 'decrease', -d['gap_ratio']))
    best = max(info['complete_days'] for info in nutrients.values())

    # 음식·식습관
    menu_counts, menu_slots, menu_days = Counter(), defaultdict(Counter), defaultdict(set)
    food_counts = Counter()
    for view in period_views:
        for menu in view.menus:
            menu_counts[menu] += 1
            menu_slots[menu][view.slot] += 1
            menu_days[menu].add(view.day)
        food_counts.update(view.foods)
    menus = [{'name': m, 'count': c, 'days': len(menu_days[m]),
              'slots': {SLOT_LABELS[s]: k for s, k in menu_slots[m].items()}}
             for m, c in sorted(menu_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    history_views = list(_views(history, member_id, date.min, period.start - timedelta(days=1), policy).values())
    repeated = repeated_menus(period_views + history_views)
    repeated = [r for r in repeated if r['menu'] in menu_counts]
    tastes = _latest_tastes(history_views + period_views)

    favorites, disliked = [], []
    for name in dislikes:
        disliked.append({'name': name, 'evidence': ['직접 입력한 비선호']})
    for menu, taste in sorted(tastes.items()):
        if taste == 'bad' and not any(_contains(menu, d['name']) for d in disliked):
            disliked.append({'name': menu, 'evidence': ['맛 평가: 별로였어요']})
    blocked = [d['name'] for d in disliked]
    for name in likes:
        if not any(_contains(name, b) for b in blocked):
            favorites.append({'name': name, 'evidence': ['직접 입력한 선호'], 'count': menu_counts.get(name, 0)})
    repeat_names = {r['menu']: r['consecutive_weeks'] for r in repeated}
    for row_menu in menus:
        name = row_menu['name']
        if any(_contains(name, b) for b in blocked) or any(f['name'] == name for f in favorites):
            continue
        evidence = []
        if name in repeat_names:
            evidence.append(f'{repeat_names[name]}주 연속 매주 먹음')
        if tastes.get(name) == 'good':
            evidence.append('맛 평가: 좋았어요')
        if row_menu['count'] >= 2:
            evidence.append(f'기간 중 {row_menu["count"]}번 먹음')
        if evidence:
            favorites.append({'name': name, 'evidence': evidence, 'count': row_menu['count']})
    favorites = favorites[:8]

    weekly_trend = []
    if period.kind == 'monthly':
        week = monday_of(period.start)
        while week <= period.end:
            span = [d for d in days if week <= d <= week + timedelta(days=6)]
            part = _nutrient_summary(views, span, goals, limited)
            weekly_trend.append({'week_start': max(week, period.start).isoformat(),
                                 'week_end': min(week + timedelta(days=6), period.end).isoformat(),
                                 'complete_days': max(v['complete_days'] for v in part.values()),
                                 'daily_mean': {n: v['daily_mean'] for n, v in part.items()}})
            week += timedelta(days=7)

    recorded = sum(c['recorded'] for c in slot_counts.values())
    skipped = sum(c['skipped'] for c in slot_counts.values())
    sufficient = best >= MIN_COMPLETE_DAYS
    notices = ['간식은 제외하고 기록된 아침·점심·저녁만 분석했어요. 기록되지 않은 끼니는 0으로 계산하지 않았어요.']
    if any(info['basis'] == 'includes_estimate' for info in nutrients.values()):
        notices.append('일부 영양값은 AI가 추정한 대략적인 값이에요(확정 계산 아님).')
    if not sufficient:
        notices.append(f'아침·점심·저녁이 모두 계산 가능한 날이 {best}일이라(최소 {MIN_COMPLETE_DAYS}일 필요) '
                       '영양을 늘리거나 줄이라는 판단은 하지 않았어요.')
    if nutrients['energy_kcal']['status'] in ('below', 'below_range'):
        notices.append('열량은 간식·기록 없는 끼니가 빠져 있어 실제보다 적게 보일 수 있어 늘리기 안내는 하지 않았어요.')
    no_target = [info['label'] for info in nutrients.values() if info['status'] == 'no_target']
    if no_target:
        notices.append(f'{"·".join(no_target)}는 설정된 목표가 없어 섭취량만 보여 드려요.')
    for condition in health.unmapped_conditions:
        notices.append(f'건강 정보 "{condition}"는 아직 분석 기준이 없어 반영하지 못했어요.')

    return {
        'member': {'id': member_id, 'name': row.get('name') or '구성원'},
        'period': period.to_dict(),
        'estimate_policy': policy,
        'recording': {'full_record_days': full_days, 'recorded_meals': recorded, 'skipped_meals': skipped,
                      'unrecorded_meals': sum(c['unrecorded'] + c['draft'] for c in slot_counts.values()),
                      'slot_counts': {SLOT_LABELS[s]: dict(slot_counts[s]) for s in SLOTS}, 'by_day': by_day},
        'sufficiency': {'required_days': MIN_COMPLETE_DAYS, 'best_complete_days': best, 'sufficient': sufficient,
                        'question': None if sufficient or period.kind != 'weekly' else NOT_FOR_RECORD,
                        'record_context': None if sufficient else {
                            'screen': 'SCR-INTAKE-01', 'member_id': member_id,
                            'start': period.start.isoformat(), 'end': period.end.isoformat()}},
        'nutrients': nutrients,
        'directions': directions,
        'menus': menus,
        'foods': [{'name': f, 'count': c} for f, c in food_counts.most_common(15)],
        'repeated_menus': repeated,
        'favorites': favorites,
        'dislikes': disliked,
        'explicit_likes': likes,
        'allergens': allergens,
        'caution_codes': sorted(health.cautions),
        'weekly_trend': weekly_trend,
        'notices': notices,
    }
