"""Read stored intake snapshots. No recipe nutrition recalculation or private cache."""
from datetime import date, datetime, time, timedelta
import json
import math
from zoneinfo import ZoneInfo

from .recommendation_provider import NUTRIENTS
from .nutrition_targets import macronutrient_ranges, nutrition_profiles

KST = ZoneInfo('Asia/Seoul')
PERIOD_DAYS = {'today': 1, 'week': 7, 'month': 30}
UNITS = {'energy_kcal':'kcal', 'protein_g':'g', 'carbohydrate_g':'g', 'fat_g':'g', 'sodium_mg':'mg'}
REGULAR_MEALS = {'breakfast', 'lunch', 'dinner'}


def kst_today():
    return datetime.now(KST).date()


def eaten_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z','+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=KST)
        return parsed.astimezone(KST)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def _number(value):
    return type(value) in (int,float) and math.isfinite(value) and value >= 0


def _sum(values):
    values = list(values)
    if not all(_number(v) for v in values):
        return None
    try:
        return round(math.fsum(values),2)
    except OverflowError:
        return None


def _nutrition(items):
    return {n:_sum(item['nutrition'][n] for item in items) for n in NUTRIENTS}


def _known_nutrition(items):
    return {n:_sum(item['nutrition'][n] for item in items if _number(item['nutrition'][n])) for n in NUTRIENTS}


def _name(row):
    try:
        saved = json.loads(row['result_json'] or '{}')
        candidates = saved.get('recommendations', [])
        for candidate in candidates:
            if isinstance(candidate,dict) and candidate.get('recipe_id') == row['recipe_id'] and isinstance(candidate.get('name'),str):
                return candidate['name'], 'recommendation_snapshot'
    except (ValueError, TypeError, AttributeError):
        pass
    return row['current_recipe_name'], 'current_catalog' if row['current_recipe_name'] else 'unavailable'


def _base(db, household_id, *, member_id=None, record_id=None):
    query = '''SELECT r.id AS record_id,r.session_id AS meal_session_id,r.recipe_id,r.eaten_at,
        s.meal_type,c.id AS cooking_session_id,c.ingredients_json,q.result_json,p.name AS current_recipe_name
        FROM meal_records r JOIN meal_sessions s ON s.id=r.session_id
        LEFT JOIN cooking_sessions c ON c.id=(SELECT MIN(c2.id) FROM cooking_sessions c2
            WHERE c2.meal_record_id=r.id AND c2.household_id=s.household_id
                AND c2.meal_session_id=r.session_id AND c2.recipe_id=r.recipe_id)
        LEFT JOIN recommendation_requests q ON q.id=c.request_id AND q.household_id=s.household_id
        LEFT JOIN recipes p ON p.id=r.recipe_id WHERE s.household_id=?'''
    params = [household_id]
    if record_id is not None:
        query += ' AND r.id=?'; params.append(record_id)
    if member_id is not None:
        query += ' AND EXISTS (SELECT 1 FROM meal_record_items m WHERE m.record_id=r.id AND m.member_id=?)'
        params.append(member_id)
    return [dict(row) for row in db.execute(query,params)]


def _hydrate(db, household_id, rows, member_id=None):
    by_record = {row['record_id']:[] for row in rows}
    ids = list(by_record)
    for start in range(0,len(ids),200):
        chunk = ids[start:start+200]
        query = f'''SELECT i.id,i.record_id,i.member_id,i.servings,m.name AS member_name,n.nutrient,n.amount
            FROM meal_record_items i JOIN meal_records r ON r.id=i.record_id
            JOIN meal_sessions s ON s.id=r.session_id
            JOIN members m ON m.id=i.member_id AND m.household_id=s.household_id
            LEFT JOIN nutrition_intakes n ON n.record_item_id=i.id
            WHERE s.household_id=? AND i.record_id IN ({','.join('?' for _ in chunk)})'''
        params = [household_id,*chunk]
        if member_id is not None:
            query += ' AND i.member_id=?'; params.append(member_id)
        query += ' ORDER BY i.record_id,i.member_id,i.id,n.nutrient'
        by_item = {}
        for row in db.execute(query,params):
            item = by_item.get(row['id'])
            if item is None:
                item = {'intake_item_id':row['id'], 'member_id':row['member_id'],
                        'member_name':row['member_name'], 'servings':row['servings'] if _number(row['servings']) else None,
                        'nutrition':dict.fromkeys(NUTRIENTS), '_seen':set()}
                by_item[row['id']] = item
                by_record[row['record_id']].append(item)
            nutrient = row['nutrient']
            if nutrient in NUTRIENTS:
                valid = nutrient not in item['_seen'] and _number(row['amount'])
                item['nutrition'][nutrient] = row['amount'] if valid else None
                item['_seen'].add(nutrient)
        for item in by_item.values():
            item.pop('_seen')
            item['data_quality'] = 'recorded' if item['servings'] is not None and all(v is not None for v in item['nutrition'].values()) else 'incomplete'
    result = []
    for row in rows:
        meal = dict(row)
        items = by_record[row['record_id']]
        at = eaten_time(row['eaten_at'])
        name, source = _name(row)
        for key in ('result_json','ingredients_json','current_recipe_name'): meal.pop(key,None)
        meal.update(recipe_name=name, recipe_name_source=source, eaten_at_kst=at.isoformat() if at else None,
                    meal_date=at.date().isoformat() if at else None, items=items,
                    nutrition_totals=_nutrition(items) if items else dict.fromkeys(NUTRIENTS),
                    known_nutrition_totals=_known_nutrition(items),
                    data_quality='recorded' if at and items and all(i['data_quality']=='recorded' for i in items) else 'incomplete')
        result.append(meal)
    return result


def history(db, household_id, start_date, end_date, *, member_id=None, limit=20, offset=0):
    rows, invalid = _period_rows(db,household_id,start_date,end_date,member_id)
    return {'total':len(rows),'limit':limit,'offset':offset,'has_more':offset+limit<len(rows),
            'excluded_invalid_timestamp_count':invalid,
            'records':_hydrate(db,household_id,rows[offset:offset+limit],member_id)}


def detail(db, household_id, record_id):
    rows = _base(db,household_id,record_id=record_id)
    if not rows:
        return None
    result = _hydrate(db,household_id,rows)[0]
    result['participants'] = [dict(row) for row in db.execute('''SELECT m.id,m.name
        FROM meal_session_participants p JOIN members m ON m.id=p.member_id
        WHERE p.session_id=? AND m.household_id=? ORDER BY m.id''',
        (result['meal_session_id'], household_id))]
    return result


def _period_rows(db, household_id, start_date, end_date, member_id):
    begin = datetime.combine(start_date,time.min,tzinfo=KST)
    until = datetime.combine(end_date+timedelta(days=1),time.min,tzinfo=KST)
    rows = []; invalid = 0
    for row in _base(db,household_id,member_id=member_id):
        at = eaten_time(row['eaten_at'])
        if at is None: invalid += 1
        elif begin <= at < until: rows.append((at,row))
    rows.sort(key=lambda pair:(pair[0],pair[1]['record_id']),reverse=True)
    return [row for _,row in rows], invalid


def _has_servings(record):
    return any((item['servings'] or 0) > 0 for item in record['items'])


def _summary(records):
    items = [item for record in records for item in record['items']]
    empty_records = any(not record['items'] for record in records)
    totals = dict.fromkeys(NUTRIENTS) if empty_records else _nutrition(items)
    incomplete = any(record['data_quality']!='recorded' for record in records) or any(v is None for v in totals.values())
    return {'meal_record_count':len(records), 'intake_item_count':len(items),
            'consumed_meal_count':sum(_has_servings(record) for record in records),
            'zero_serving_item_count':sum(i['servings']==0 for i in items),
            'total_servings':_sum(i['servings'] for i in items),
            'nutrition_totals':totals,
            'known_nutrition_totals':_known_nutrition(items),
            'incomplete_item_count':sum(i['data_quality']!='recorded' for i in items),
            'data_quality':'incomplete' if incomplete else 'recorded' if records else 'empty'}


def _balance(records, targets, sodium_limits, *, target_ranges=None):
    target_ranges = target_ranges or {}
    meals_by_day = {}
    for record in records:
        if _has_servings(record):
            meals_by_day.setdefault(record['meal_date'], []).append(record)
    complete_days = [
        [item for meal in meals for item in meal['items']]
        for meals in meals_by_day.values()
        if REGULAR_MEALS <= {meal['meal_type'] for meal in meals}
    ]
    results = {}
    for nutrient in (*NUTRIENTS, 'fiber_g'):
        target = targets.get(nutrient)
        bounds = target_ranges.get(nutrient)
        if not records:
            results[nutrient] = 'no_records'
        elif nutrient == 'fiber_g' or all(
            item['nutrition'][nutrient] is None for record in records for item in record['items']
        ):
            results[nutrient] = 'unavailable'
        elif nutrient == 'sodium_mg':
            results[nutrient] = _sodium_balance(meals_by_day, complete_days, target, sodium_limits)
        elif bounds is None and (not _number(target) or not target):
            results[nutrient] = 'no_target'
        else:
            totals = [_sum(item['nutrition'][nutrient] for item in day) for day in complete_days]
            if not totals or any(amount is None for amount in totals):
                results[nutrient] = 'partial'
            else:
                average = math.fsum(amount / len(totals) for amount in totals)
                if bounds is None:
                    results[nutrient] = 'below' if average < target else 'met'
                elif average < bounds['min']:
                    results[nutrient] = 'below_range'
                elif average > bounds['max']:
                    results[nutrient] = 'above_range'
                else:
                    results[nutrient] = 'within_range'
    return results, len(complete_days)


def _sodium_balance(meals_by_day, complete_days, target, meal_limits):
    nutrient = 'sodium_mg'
    target = target if _number(target) and target > 0 else None
    if target is None and not meal_limits:
        return 'no_target'
    meal_limit = min(meal_limits) if meal_limits else None
    for meals in meals_by_day.values():
        meal_totals = [_sum(item['nutrition'][nutrient] for item in meal['items']
                            if _number(item['nutrition'][nutrient])) for meal in meals]
        if meal_limit is not None and any(amount is not None and amount > meal_limit for amount in meal_totals):
            return 'caution'
        day_total = _sum(meal_totals)
        if target is not None and day_total is not None and day_total > target:
            return 'caution'
    if not complete_days or any(_sum(item['nutrition'][nutrient] for item in day) is None for day in complete_days):
        return 'partial'
    return 'met'


def _member_goals(db, household_id):
    targets, ranges = {}, {}
    for profile in nutrition_profiles(db, household_id):
        member_id = profile['id']
        targets[member_id] = profile['targets']
        ranges[member_id] = {
            key: bounds for key, bounds in macronutrient_ranges(profile).items()
            if key in ('carbohydrate_g', 'fat_g')
        }
    limits = {}
    for row in db.execute('''SELECT c.member_id,c.value FROM member_health_constraints c
        JOIN members m ON m.id=c.member_id WHERE m.household_id=? AND c.kind='meal_sodium_max_mg' ''', (household_id,)):
        try:
            value = float(row['value'])
        except (TypeError, ValueError, OverflowError):
            continue
        if _number(value):
            limits.setdefault(row['member_id'], []).append(value)
    return targets, limits, ranges


def daily_needs(db, household_id, day, *, member_id=None):
    """Section 6.7 of the recommendation standard: recorded facts, not diagnosis.

    There is no confirmed meal/snack completeness model yet. Never label a day
    complete or treat an unrecorded intake as an observed zero.
    """
    report = nutrition_report(db, household_id, day, day, member_id=member_id)
    profiles = {profile['id']: profile for profile in nutrition_profiles(db, household_id)}
    result = []
    for person in report['members']:
        profile = profiles[person['member_id']]
        ranges = macronutrient_ranges(profile)
        nutrients = {}
        for nutrient in NUTRIENTS:
            target = profile['targets'].get(nutrient)
            consumed = person['nutrition_totals'].get(nutrient) if person['meal_record_count'] else None
            valid_target = _number(target) and target > 0
            valid_intake = _number(consumed)
            bounds = ranges.get(nutrient) if nutrient in ('carbohydrate_g', 'fat_g') and not valid_target else None
            valid_reference = valid_target or bounds is not None
            nutrients[nutrient] = {
                'target': target if valid_target else None,
                'target_range': bounds,
                'recorded_intake': consumed if valid_intake else None,
                'remaining': round(max(0, target - consumed), 2) if valid_target and valid_intake else None,
                'remaining_range': {key: round(max(0, value - consumed), 2) for key, value in bounds.items()} if bounds and valid_intake else None,
                'status': 'no_target' if not valid_reference else 'no_records' if not person['meal_record_count'] else 'unavailable' if not valid_intake else 'recorded',
                'kind': 'management_budget' if nutrient == 'sodium_mg' else 'planning_target',
                'target_source': profile['target_sources'].get(nutrient) or ('kini_amdr_planning' if bounds else None),
            }
        result.append({'member_id': person['member_id'], 'member_name': person['member_name'],
                       'meal_record_count': person['meal_record_count'], 'nutrients': nutrients,
                       'recording_completeness': 'unconfirmed'})
    return {'date': day.isoformat(), 'timezone': 'Asia/Seoul', 'members': result,
            'basis': 'recorded_intake_only', 'diagnosis': False,
            'notice': '오늘 기록된 섭취량 기준입니다. 미기록 식사·간식은 포함되지 않으며 결핍이나 안전한 추가 섭취량을 의미하지 않습니다.'}


def nutrition_report(db, household_id, start_date, end_date, *, member_id=None):
    rows, invalid = _period_rows(db,household_id,start_date,end_date,member_id)
    records = _hydrate(db,household_id,rows,member_id)
    result = _summary(records)
    if member_id is not None:
        recorded_regular_meals = {
            (record['meal_date'], record['meal_type'])
            for record in records
            if record['meal_type'] in REGULAR_MEALS and _has_servings(record)
        }
        result['recorded_regular_meal_count'] = len(recorded_regular_meals)
    days = []; day = start_date
    while day <= end_date:
        days.append({'date':day.isoformat(),**_summary([r for r in records if r['meal_date']==day.isoformat()])})
        day += timedelta(days=1)
    members = []
    targets, limits, ranges = _member_goals(db, household_id) if member_id is None else ({}, {}, {})
    for person in db.execute('SELECT id,name FROM members WHERE household_id=? ORDER BY id',(household_id,)):
        if member_id is not None and person['id']!=member_id: continue
        own = []
        for record in records:
            items = [i for i in record['items'] if i['member_id']==person['id']]
            if items:
                own.append({**record,'items':items,'data_quality':'recorded' if all(i['data_quality']=='recorded' for i in items) else 'incomplete'})
        member_summary = {'member_id':person['id'],'member_name':person['name'],**_summary(own)}
        if member_id is None:
            balance, complete_day_count = _balance(
                own, targets.get(person['id'], {}), limits.get(person['id'], []),
                target_ranges=ranges.get(person['id']),
            )
            member_summary.update(nutrition_balance=balance, complete_day_count=complete_day_count)
        members.append(member_summary)
    if invalid: result['data_quality'] = 'incomplete'
    return {**result,'daily':days,'members':members,'excluded_invalid_timestamp_count':invalid}
