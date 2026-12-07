"""Presentation of v2 per-profile meal snapshots; missing is never zero."""
from collections import defaultdict
from datetime import timedelta
from .lg_kini_catalog_meals import external_records, measured_records
from .lg_kini_repository import obj,number,uid,meal_nutrition,WEEK_NUTRIENTS
from .meal_reporting import _sum


def hydrate(repo,row,people=None):
    row=dict(row); people=people or {p['id']:p for p in repo.members()}
    mid=uid(row['member_id']); person=people.get(mid,{})
    raw_items=obj(row['items'],list); items=[]
    for item in raw_items:
        values=meal_nutrition([item])
        items.append({**item,'member_id':mid,'member_name':person.get('name',''),
            'servings':number(item.get('quantity')) if item.get('quantity_type')=='servings' else None,
            'nutrition':values,'data_quality':'recorded' if all(values[k] is not None for k in WEEK_NUTRIENTS[:5]) else 'incomplete'})
    return {'record_id':uid(row['id']),'household_id':repo.account_id,'meal_date':str(row['meal_date']),
        'meal_type':row['meal_slot'],'status':row['status'],'revision':row['revision'],
        'eaten_at':str(row.get('confirmed_at') or ''),
        'recipe_name':', '.join(i.get('name','식사') for i in raw_items),'items':items,
        'nutrition_totals':meal_nutrition(raw_items),'participants':[{'id':mid,'name':person.get('name','')}],
        'data_quality':'recorded' if items and all(i['data_quality']=='recorded' for i in items) else 'incomplete'}


def summary(records, outside=()):
    regular=[r for r in records if r['status']=='confirmed']
    rows=[*regular,*outside]
    totals={}
    for n in WEEK_NUTRIENTS:
        values=[r['nutrition_totals'].get(n) for r in rows]
        if outside:
            values=[v for v in values if v is not None]
            totals[n]=_sum(values) if values else None
        else:
            totals[n]=sum(values) if values and all(v is not None for v in values) else None
    return {'meal_record_count':len(rows),'nutrition_totals':totals,
        'external_nutrition_count':len(outside),
        'recorded_day_count':len({r['meal_date'] for r in rows}),
        'recorded_regular_meal_count':len({(r['meal_date'],r['meal_type']) for r in regular}),
        'data_quality':'recorded' if rows and all(r['data_quality']=='recorded' for r in rows) else 'incomplete' if rows else 'no_records'}


def report(repo,start,end,member_id=None):
    people=repo.members([member_id] if member_id else None)
    lookup={p['id']:p for p in people}
    rows=[hydrate(repo,r,lookup) for r in repo.meals(str(start),str(end),list(lookup))]
    outside=external_records(repo.db,repo.account_id,start,end,member_id=member_id)
    scoped_outside=measured_records(outside,member_id)
    members=[]
    for person in people:
        own=[r for r in rows if r['participants'][0]['id']==person['id'] and r['status']=='confirmed']
        own_outside=measured_records(outside,person['id'])
        by_day=defaultdict(list)
        for row in own: by_day[row['meal_date']].append(row)
        complete=[day for day in by_day.values() if {r['meal_type'] for r in day}=={'breakfast','lunch','dinner'}]
        balance={}
        for n in WEEK_NUTRIENTS:
            target=person['targets'].get(n)
            daily=[]
            for day in complete:
                vals=[r['nutrition_totals'][n] for r in day]
                if all(v is not None for v in vals): daily.append(sum(vals))
            balance[n]=('no_records' if not (own or own_outside) else 'no_target' if not target else
                'unavailable' if all(r['nutrition_totals'].get(n) is None for r in own + own_outside) else
                'partial' if len(daily)!=len(complete) or not daily else
                'caution' if n in {'sodium_mg','sugar_g'} and max(daily)>target else
                'met' if sum(daily)/len(daily)>=target else 'below')
        members.append({'member_id':person['id'],'member_name':person['name'],**summary(own,own_outside),
            'targets':person['targets'],'target_sources':person['target_sources'],'nutrition_balance':balance,
            'complete_day_count':len(complete),'recording_completeness':'unconfirmed'})
    daily=[]; day=start
    while day<=end:
        daily.append({'date':str(day),**summary(
            [r for r in rows if r['meal_date']==str(day)],
            [r for r in scoped_outside if r['meal_date']==str(day)],
        )})
        day+=timedelta(days=1)
    return {'household_id':repo.account_id,'start_date':str(start),'end_date':str(end),
        **summary(rows,scoped_outside),'daily':daily,'members':members,'basis':'recorded_intake_only','diagnosis':False}
