"""Local recommendation facts. SELECT only; explicit profiles are never edited."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
import json
import math
import re

from .meal_reporting import eaten_time, kst_today
from .recipe_combinations import canonical

WEEK_NUTRIENTS = ('energy_kcal', 'protein_g', 'carbohydrate_g', 'fat_g', 'sodium_mg', 'sugar_g', 'fiber_g')
REGULAR_MEALS = {'breakfast', 'lunch', 'dinner'}


def valid_number(value):
    return type(value) in (int, float, Decimal) and math.isfinite(value) and value >= 0


def missing_required(required, ingredient_names):
    """Whole culinary names only: 고추 != 고추장, 브로콜리 != 브로콜리소스.

    These identities establish presence, never allergen clearance or nutrition
    mapping. Unknown/ambiguous source parsing cannot establish inclusion.
    """
    names = {canonical(name) for name in ingredient_names}
    # A stated peanut ingredient can be present as peanut butter. Keep this
    # narrow: generic substring matching would conflate 고추 and 고추장.
    contained = {'땅콩': {'땅콩버터'}}
    return [name for name in required if canonical(name) not in names
            and not names.intersection(contained.get(canonical(name), set()))]


def featured_ingredient_evidence(recipe_name, ingredients, requested):
    """Conservative v1: title plus an explicit main section or largest food weight.

    Missing weights never become zero; main-section labels alone never promote
    a garnish in a dish whose title features something else.
    """
    if not isinstance(recipe_name,str) or any(not isinstance(line,dict) or not isinstance(line.get('name'),str) for line in ingredients):
        return []
    title=canonical(recipe_name)
    def secondary(line):
        return line.get('source_role') in {'garnish','auxiliary'} or any(
            word in str(line.get('original_text') or '') for word in ('장식','고명','곁들임','가니시','가니쉬'))
    evidence=[]
    for food in requested:
        key=canonical(food)
        matching=[line for line in ingredients if canonical(line.get('name') or '')==key and not secondary(line)]
        if (not key or key not in title or re.search(re.escape(key)+r'(?:을|를)?(?:곁들인|장식|고명|가니시|가니쉬|소스|가루|분말|즙|추출물)',title)
                or not matching): return []
        positive=[line for line in matching if line.get('quantity_g') is None or
                  (valid_number(line['quantity_g']) and line['quantity_g']>0)]
        if not positive: return []
        if any(line.get('source_role')=='main' for line in positive):
            evidence.append({'ingredient':food,'basis':'recipe_title_and_main_section'})
            continue
        core=[line for line in ingredients if not secondary(line) and
              canonical(line.get('name') or '') not in {'물','생수','정제수'}]
        if (not core or any(not valid_number(line.get('quantity_g')) or
                any(word in str(line.get('quantity_status','')) for word in ('추정','미확인','확인 필요','estimated','unverified')) for line in core)):
            return []
        totals=defaultdict(float)
        for line in core: totals[canonical(line.get('name') or '')]+=float(line['quantity_g'])
        grams=totals.get(key,0.)
        if grams<=0 or not math.isclose(grams,max(totals.values()),rel_tol=1e-9): return []
        evidence.append({'ingredient':food,'basis':'recipe_title_and_largest_weight','quantity_g':grams})
    return evidence


def storage_priority(item, today=None):
    """Adapter contract for the upcoming schema; unknown class stays pending.

    An inventory/user override wins over the ingredient default. No ingredient
    name heuristic, expiry-derived priority or unsafe-food clearance is used.
    """
    today = today or kst_today()
    group = item.get('storage_class_override') or item.get('storage_class')
    if not isinstance(group, str) or group not in {'regular', 'long_term'}:
        group = 'unclassified'
    stored = eaten_time(item.get('received_at'))
    days = (today - stored.date()).days if stored else None
    if days is not None and days < 0:
        days = None
    return {'storage_class': group, 'storage_days': days,
            'ranking_days': days if days is not None and group == 'regular' else 0,
            'status': 'known' if days is not None and group != 'unclassified' else 'pending'}


def bind_storage_classes(db, stock):
    """Read future attributes without assuming new SQL columns exist today."""
    ingredients = {row['id']: dict(row) for row in db.execute('SELECT * FROM ingredients')}
    for item in stock:
        ingredient = ingredients.get(item['ingredient_id'], {})
        item['storage_class'] = ingredient.get('storage_class')
        try:
            details = json.loads(item.get('quantity_details_json') or '{}')
        except (ValueError, TypeError):
            details = {}
        override = item.get('storage_class_override') or (details.get('storage_class_override') if isinstance(details, dict) else None)
        item['storage_class_override'] = override
    return stock


def weekly_memory(db, household_id, people, *, today=None, include_learning=True):
    """Previous completed Monday-Sunday KST week; rebuild current records.

    Rebuilding makes corrections/deletions effective on the next request and
    avoids a second profile or a durable copy of private meal history. A daily
    nutrient signal requires all three recorded meal slots, known nutrient
    values and at least three complete days. Missing meals are not zero intake.
    This is a comparison with current explicit targets, not a diagnosis.
    """
    today = today or kst_today()
    this_monday = today - timedelta(days=today.weekday())
    start, end = this_monday - timedelta(days=7), this_monday - timedelta(days=1)
    ids = [p['id'] for p in people]
    result = {'window_start': start.isoformat(), 'window_end': end.isoformat(),
              'basis': 'previous_completed_kst_calendar_week', 'participants': [],
              'directions': [], 'recipe_counts': {}, 'recent_recipe_counts': {}, 'ingredient_counts': {}, 'learned': []}
    if not ids:
        return result
    marks = ','.join('?' for _ in ids)
    rows = db.execute(f'''SELECT r.id AS record_id,r.recipe_id,r.eaten_at,s.meal_type,
        i.id AS item_id,i.member_id,i.servings,n.nutrient,n.amount
        FROM meal_records r JOIN meal_sessions s ON s.id=r.session_id
        JOIN meal_record_items i ON i.record_id=r.id
        LEFT JOIN nutrition_intakes n ON n.record_item_id=i.id
        WHERE s.household_id=? AND i.member_id IN ({marks})
        AND substr(r.eaten_at,1,10)>=? AND substr(r.eaten_at,1,10)<=?
        ORDER BY i.id,n.nutrient''', (household_id, *ids,
            (start-timedelta(days=1)).isoformat(), today.isoformat()))
    items = {}
    recent_records = {}
    for raw in rows:
        row = dict(raw)
        at = eaten_time(row['eaten_at'])
        if (not at or row['meal_type'] not in REGULAR_MEALS
                or not valid_number(row['servings']) or row['servings'] <= 0):
            continue
        if today-timedelta(days=6) <= at.date() <= today:
            recent_records[row['record_id']] = row['recipe_id']
        if not start <= at.date() <= end:
            continue
        item = items.setdefault(row['item_id'], {**row, 'day': at.date().isoformat(), 'nutrition': {}})
        if row['nutrient'] in WEEK_NUTRIENTS:
            item['nutrition'][row['nutrient']] = float(row['amount']) if valid_number(row['amount']) else None
    unique_meals = {item['record_id']: item for item in items.values()}
    recipes = Counter(item['recipe_id'] for item in unique_meals.values())
    result['recipe_counts'] = dict(recipes)
    result['recent_recipe_counts'] = dict(Counter(recent_records.values()))
    recipe_names = {}
    if recipes:
        recipe_ids = sorted(recipes)
        for row in db.execute(f'''SELECT ri.recipe_id,i.name FROM recipe_ingredients ri
            JOIN ingredients i ON i.id=ri.ingredient_id
            WHERE ri.recipe_id IN ({','.join('?' for _ in recipe_ids)})''', recipe_ids):
            recipe_names.setdefault(row['recipe_id'], set()).add(canonical(row['name']))
    counts = Counter()
    for item in unique_meals.values():
        counts.update(recipe_names.get(item['recipe_id'], ()))
    result['ingredient_counts'] = dict(counts)
    signals = defaultdict(set)
    for person in people:
        by_day = defaultdict(list)
        for item in items.values():
            if item['member_id'] == person['id']:
                by_day[item['day']].append(item)
        directions = {}
        counts_by_nutrient = {}
        for nutrient, target in person.get('targets', {}).items():
            if nutrient not in WEEK_NUTRIENTS or not valid_number(target) or target <= 0:
                continue
            totals = []
            for daily in by_day.values():
                if {i['meal_type'] for i in daily} != REGULAR_MEALS:
                    continue
                values = [i['nutrition'].get(nutrient) for i in daily]
                if all(valid_number(v) for v in values):
                    totals.append(math.fsum(values))
            counts_by_nutrient[nutrient] = len(totals)
            if len(totals) < 3:
                continue
            average = math.fsum(totals) / len(totals)
            # No invented clinical threshold: compare recorded complete days
            # with the user's currently stored reference only.
            if nutrient in {'protein_g', 'fiber_g'} and average < target:
                directions[nutrient] = 'increase'
            elif nutrient in {'sodium_mg', 'sugar_g'} and average > target:
                directions[nutrient] = 'decrease'
            if nutrient in directions:
                signals[nutrient].add(directions[nutrient])
        result['participants'].append({'member_id': person['id'], 'recorded_days': len(by_day),
            'complete_days_by_nutrient': counts_by_nutrient, 'directions': directions})
    result['directions'] = [{'nutrient': n, 'direction': next(iter(ds))}
        for n, ds in sorted(signals.items()) if len(ds) == 1]
    if not include_learning:
        result['preference_policy'] = 'weekly-preferences-v1'
        return result
    # Preserve user dismiss decisions, but do not inherit the older projection's
    # assumption that every selection/consumption is proof of liking.
    for row in db.execute('''SELECT member_id,feature_type,feature_value,inference,
        confidence,evidence_count,status,expires_at FROM inferred_preferences
        WHERE household_id=? AND (status='active' OR status='dismissed')''', (household_id,)):
        row = dict(row)
        if row['member_id'] is not None and row['member_id'] not in ids:
            continue
        if row['status'] == 'dismissed':
            result['learned'].append(row)
    result['learned'].extend(conversation_learning(db, household_id, ids, today, result['learned']))
    from .meal_feedback_personalization import evaluation_learning
    evaluated, observations = evaluation_learning(db, household_id, ids, today, result['learned'])
    result['learned'].extend(evaluated)
    result['evaluation_observations'] = observations
    result['preference_policy'] = 'conversation-and-meal-taste-draft-v1'
    return result


def conversation_learning(db, household_id, member_ids, today, dismissed):
    """Conservative adapter until independent taste-event keys are available.

    Existing conversation evidence is produced by an exact food-like/dislike
    parser. Other legacy sources do not distinguish taste from convenience.
    Count at most one direction per food/person/KST day to avoid replay gain.
    """
    suppressed = {(r['member_id'], r['feature_type'], canonical(r['feature_value'])) for r in dismissed}
    groups = defaultdict(dict)
    for raw in db.execute('''SELECT * FROM preference_evidence
            WHERE household_id=? AND source_type='conversation' ORDER BY id''', (household_id,)):
        row = dict(raw)
        if (row['member_id'] is not None and row['member_id'] not in member_ids) or row['feature_type'] != 'ingredient':
            continue
        observed = eaten_time(row['observed_at'])
        age = (today-observed.date()).days if observed else None
        key = (row['member_id'],row['feature_type'],canonical(row['feature_value']))
        expiry = eaten_time(row['expires_at']) if row['expires_at'] else None
        if (age is None or not 0 <= age < 90 or key in suppressed or
                (row['expires_at'] and (not expiry or expiry.date() <= today))):
            continue
        if row['signal'] in {'prefer','avoid'}:
            groups[key][observed.date()] = row  # latest explicit statement per day
    learned = []
    for (member_id,feature,value), days in groups.items():
        if len(days) < 5:
            continue
        positive = math.fsum(2 ** (-(today-day).days/28) for day,r in days.items() if r['signal']=='prefer')
        negative = math.fsum(2 ** (-(today-day).days/28) for day,r in days.items() if r['signal']=='avoid')
        total = positive+negative
        agreement = max(positive,negative)/total
        confidence = total/(total+3)*agreement
        if agreement >= .8 and confidence >= .6:
            learned.append({'member_id':member_id,'feature_type':feature,'feature_value':value,
                'inference':'prefer' if positive >= negative else 'avoid',
                'confidence':confidence,'evidence_count':len(days),'status':'active'})
    return learned


def candidate_memory(memory, nutrition, names, *, recipe_id=None, people=()):
    names = {canonical(n) for n in names}
    explicit_dislikes = {canonical(p['value']) for person in people
        for p in person.get('preferences', []) if p['kind'] == 'dislike'}
    explicit_likes = {canonical(p['value']) for person in people
        for p in person.get('preferences', []) if p['kind'] == 'like'}
    fit = 0.0
    supported = 0
    for signal in memory['directions']:
        value = nutrition.get(signal['nutrient'])
        energy = nutrition.get('energy_kcal')
        if valid_number(value) and valid_number(energy) and energy > 0:
            # Compare nutrient density; never prefer tiny portions as whole meals.
            grams = value / 1000 if signal['nutrient'].endswith('_mg') else value
            fit += (1 if signal['direction'] == 'increase' else -1) * math.log1p(grams / energy)
            supported += 1
    if 'preference_scores' in memory:
        preference = memory['preference_scores'].get(recipe_id,{})
        return {'recent_meals_7d':memory['recent_recipe_counts'].get(recipe_id,0),
            'weekly_fit_score':round(fit,6),'weekly_nutrients_compared':supported,
            'learned_preference_score':preference.get('points',0),
            'recurring_weekly':preference.get('recurring_weekly',False)}
    learned = 0.0
    dismissed = {canonical(r['feature_value']) for r in memory['learned']
        if r['status'] == 'dismissed' and r['feature_type'] == 'ingredient'}
    for row in memory['learned']:
        if row['status'] != 'active':
            continue
        if row['feature_type'] == 'recipe':
            if (recipe_id is not None and row['feature_value']==str(recipe_id)
                    and not (row['inference']=='prefer' and names & explicit_dislikes)):
                learned += (1 if row['inference']=='prefer' else -1)*row['confidence']
            continue
        if row['feature_type'] != 'ingredient':
            continue
        name = canonical(row['feature_value'])
        overridden = ((row['inference'] == 'prefer' and name in explicit_dislikes)
            or (row['inference'] == 'avoid' and name in explicit_likes))
        if name in names and not overridden:
            if valid_number(row['confidence']) and row['evidence_count'] >= 5:
                learned += (1 if row['inference'] == 'prefer' else -1) * min(1, float(row['confidence']))
    # Repeated consumption is familiarity, not proof of liking. Weak and capped.
    familiar = sum(memory['ingredient_counts'].get(n, 0) >= 3
                   for n in names - explicit_dislikes - dismissed)
    return {'recent_meals_7d': memory['recent_recipe_counts'].get(recipe_id, 0),
        'weekly_fit_score': round(fit, 6), 'weekly_nutrients_compared': supported,
        'learned_preference_score': round(max(-5, min(5, learned + min(1, familiar * .25))), 4)}


def focus_score(nutrition, focus):
    directions = {'higher_protein': ('protein_g', 1), 'higher_fiber': ('fiber_g', 1),
                  'lower_sodium': ('sodium_mg', -1), 'lower_carbohydrate': ('carbohydrate_g', -1)}
    energy = nutrition.get('energy_kcal')
    if not valid_number(energy) or energy <= 0:
        return 0.0
    values = []
    for code in set(focus):
        nutrient, sign = directions[code]
        value = nutrition.get(nutrient)
        if valid_number(value):
            grams = value / 1000 if nutrient.endswith('_mg') else value
            values.append(sign * math.log1p(grams / energy))
    return round(100 * math.fsum(values) / len(values), 6) if values else 0.0
