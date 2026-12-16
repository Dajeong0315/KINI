"""Presentation of v2 per-profile meal snapshots; missing is never zero."""
from datetime import timedelta
from .lg_kini_catalog_meals import external_records, measured_records, recorded_totals
from .lg_kini_cooking_review import legacy_recipe_estimate, preload_legacy_estimates
from .lg_kini_ids import entity_id
from .lg_kini_repository import obj,number,meal_nutrition,WEEK_NUTRIENTS
from .meal_reporting import _number
from .nutrition_targets import profile_goals


def hydrate(repo,row,people=None):
    row=dict(row); people=people or {p['id']:p for p in repo.members()}
    mid=entity_id(row['member_id']); person=people.get(mid,{})
    raw_items = [legacy_recipe_estimate(repo, item) for item in obj(row['items'], list)]
    items = []
    for item in raw_items:
        if 'entry_type' in item:
            item={**item,'quantity_type':'servings'}
        values=meal_nutrition([item])
        items.append({**item,'quantity_type':'ratio' if item.get('quantity_type')=='whole_recipe_ratio' else item.get('quantity_type'),'member_id':mid,'member_name':person.get('name',''),
            'servings':number(item.get('quantity')) if item.get('quantity_type')=='servings' else None,
            'nutrition':values,'data_quality':'recorded' if all(values[k] is not None for k in WEEK_NUTRIENTS[:5]) else 'incomplete'})
    return {'record_id':entity_id(row['id']),'household_id':repo.account_id,'meal_date':str(row['meal_date']),
        'meal_type':row['meal_slot'],'status':row['status'],'revision':row['revision'],
        'eaten_at':str(row.get('confirmed_at') or ''),
        'recipe_name':', '.join(i.get('name','식사') for i in raw_items),'items':items,
        'nutrition_totals':meal_nutrition(raw_items),'participants':[{'id':mid,'name':person.get('name','')}],
        'data_quality':'recorded' if items and all(i['data_quality']=='recorded' for i in items) else 'incomplete'}


def summary(records, outside=()):
    regular=[r for r in records if r['status']=='confirmed']
    rows=[*regular,*outside]
    # Use individual foods here. History still carries the original, possibly
    # incomplete, snapshot for the whole meal.
    totals = recorded_totals([item for row in rows for item in row['items']])
    return {'meal_record_count':len(rows),'nutrition_totals':totals,
        'external_nutrition_count':len(outside),
        'recorded_day_count':len({r['meal_date'] for r in rows}),
        'recorded_regular_meal_count':len({(r['meal_date'],r['meal_type']) for r in regular}),
        'data_quality':'recorded' if rows and all(r['data_quality']=='recorded' for r in rows) else 'incomplete' if rows else 'no_records'}


def recorded_comparison(regular, outside, member_id, goals):
    # Each confirmed household cooking record is already scoped to one member.
    meals = [record['items'] for record in regular]
    meals.extend([item] for record in outside for item in record['items']
                 if item['member_id'] == member_id)
    count = len(meals)
    totals = recorded_totals([item for meal in meals for item in meal])
    # Several foods with the same nutrient still represent just one meal.
    counts = {key: sum(any(_number(item['nutrition'].get(key)) for item in meal) for meal in meals)
              for key in WEEK_NUTRIENTS}
    targets = {key: round(value * counts[key] / 3, 2)
               for key, value in goals['targets'].items() if counts.get(key)}
    ranges = {key: {limit: round(value * counts[key] / 3, 2) for limit, value in bounds.items()}
              for key, bounds in goals['target_ranges'].items() if counts.get(key)}
    balance = {}
    for key, intake in totals.items():
        target = targets.get(key)
        bounds = ranges.get(key)
        if not count:
            balance[key] = 'no_records'
        elif intake is None:
            balance[key] = 'unavailable'
        elif not (target or bounds):
            balance[key] = 'no_target'
        elif bounds:
            balance[key] = 'below_range' if intake < bounds['min'] else 'above_range' if intake > bounds['max'] else 'within_range'
        elif key in ('sodium_mg', 'sugar_g'):
            balance[key] = 'caution' if intake > target else 'met'
        else:
            balance[key] = 'below' if intake < target else 'met'
    return {
        'meal_comparison': {'meal_count': count, 'nutrient_meal_counts': counts,
                            'targets': targets, 'target_ranges': ranges, 'nutrition_totals': totals},
        'nutrition_balance': balance,
    }


def history_page(account_id, records, outside, limit, offset):
    rows = [row for row in reversed(records) if row['status'] == 'confirmed']
    rows.extend(outside)
    rows.sort(key=lambda row: (row['meal_date'], row['eaten_at']), reverse=True)
    return {'household_id': account_id, 'records': rows[offset:offset + limit],
            'total': len(rows), 'offset': offset, 'limit': limit,
            'has_more': offset + limit < len(rows)}


def report(repo,start,end,member_id=None, *, include_history=False, limit=20, offset=0):
    if hasattr(repo, 'report_inputs'):
        people, stored, available = repo.report_inputs(str(start), str(end), member_id)
    else:
        people=repo.members([member_id] if member_id else None)
        stored=list(repo.meals(str(start),str(end),[p['id'] for p in people]))
        available=None
    lookup={p['id']:p for p in people}
    preload_legacy_estimates(repo, stored)
    rows=[hydrate(repo,r,lookup) for r in stored]
    outside=external_records(repo.db,repo.account_id,start,end,member_id=member_id,available=available)
    scoped_outside=measured_records(outside,member_id)
    members=[]
    for person in people:
        goals=profile_goals(person)
        own=[r for r in rows if r['participants'][0]['id']==person['id'] and r['status']=='confirmed']
        own_outside=measured_records(outside,person['id'])
        members.append({'member_id':person['id'],'member_name':person['name'],**summary(own,own_outside),
            **goals, **recorded_comparison(own,outside,person['id'],goals),
            'recording_completeness':'unconfirmed'})
    daily=[]; day=start
    while day<=end:
        daily.append({'date':str(day),**summary(
            [r for r in rows if r['meal_date']==str(day)],
            [r for r in scoped_outside if r['meal_date']==str(day)],
        )})
        day+=timedelta(days=1)
    value = {'household_id':repo.account_id,'start_date':str(start),'end_date':str(end),
        **summary(rows,scoped_outside),'daily':daily,'members':members,'basis':'recorded_intake_only','diagnosis':False}
    if include_history:
        value['history'] = history_page(repo.account_id, rows, outside, limit, offset)
    return value
