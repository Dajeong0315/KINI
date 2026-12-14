"""Read-only family/meal recommendation verification, without external AI calls.

Run with the deployed environment and --credential-file pointing to the existing
protected test-account descriptor. Only its login_name is used to obtain the
normal RLS scope. Credentials, raw profiles and meal history are never printed.
The snapshot and memoization live only in this process and are not production
caches. SQL reads and the production local filtering/ranking function are real;
this is not an external-model or physical-phone verification.
"""
import argparse
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import sys
import time
from functools import lru_cache

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def verify(db, account_id, *, quick=False):
    from app.services.lg_kini_repository import Repository, recipe_ingredient_ids
    from app.services import lg_kini_recommendations as engine
    from app.services.lg_kini_api import Conditions
    from app.services.ai.private_ranking import profile_goal_codes
    from app.services.recipe_cuisine import matches_cuisine
    from app.services.recipe_meal_roles import meal_priority
    from app.services.recommendation_context import missing_required

    repo=Repository(db,account_id)
    started=time.monotonic()
    people=repo.members()
    if not 1 <= len(people) <= 8: raise ValueError('verification_requires_one_to_eight_members')
    release=repo.release()
    recipes=repo.recipes(release=release,search=True)
    recipes_by_id={r['id']:r for r in recipes}
    catalog=repo.ingredients(include_images=False,ids=sorted(recipe_ingredient_ids(recipes)))
    inventory=repo.inventory()
    details={}

    class Snapshot:
        def __init__(self): self.db=db; self.account_id=account_id
        def members(self,ids): return [p for p in people if p['id'] in ids]
        def inventory(self): return inventory
        def release(self): return release
        def ingredients(self,**_): return catalog
        def meals(self,*args): return repo.meals(*args)
        def recipes(self,ids=None,term='',max_minutes=None,cuisine=None,required_names=(),**_):
            if ids is not None:
                absent=[i for i in ids if i not in details]
                if absent: details.update({r['id']:r for r in repo.recipes(ids=absent,release=release)})
                return [details[i] for i in ids if i in details]
            return [r for r in recipes if (not term or term in r['name'])
                and (max_minutes is None or (r['cook_time_minutes'] is not None and r['cook_time_minutes']<=max_minutes))
                and matches_cuisine(r['name'],cuisine)
                and not missing_required(required_names,[i['name'] for i in r['ingredients']])]

    snapshot=Snapshot()
    # Reuse the exact read-only history calculations for each participant set.
    memory={}; original_memory=engine.weekly_memory
    def weekly_memory(repo,group):
        key=tuple(p['id'] for p in group)
        if key not in memory: memory[key]=original_memory(repo,group)
        return memory[key]
    engine.weekly_memory=weekly_memory
    # Memoize only invariant calculations of this frozen snapshot. This does
    # not bypass any filter and changes neither the production engine nor DB.
    originals={name:getattr(engine,name) for name in ('stock_for','fiber_from_ingredients','canonical')}
    stock_cache={};fiber_cache={}
    def stock_for(recipe,stock,servings,**kw):
        key=(recipe['id'],servings)
        if key not in stock_cache: stock_cache[key]=originals['stock_for'](recipe,stock,servings,**kw)
        return stock_cache[key]
    def fiber_from_ingredients(recipe,ingredients):
        key=recipe['id']
        if key not in fiber_cache: fiber_cache[key]=originals['fiber_from_ingredients'](recipe,ingredients)
        return fiber_cache[key]
    engine.stock_for=stock_for
    engine.fiber_from_ingredients=fiber_from_ingredients
    engine.canonical=lru_cache(maxsize=65536)(originals['canonical'])
    failures=[];counts=Counter();empty=Counter();samples=[];elapsed=[]
    family_count=0
    times=[5,10,15,20,30,60,None] if not quick else [30]
    options=[('base',{})]
    if not quick:
        options += [(code,{'nutrition_focus':[code]}) for code in
                    ('higher_protein','higher_fiber','lower_sodium','lower_carbohydrate')]
        options += [(c,{'cuisine':c}) for c in ('western','chinese','japanese')]
        options += [
            ('required',{'required_ingredients':['닭가슴살']}),
            ('main',{'featured_ingredients':['닭가슴살']}),
            ('exclude',{'excluded_ingredients':['달걀']}),
            ('optional',{'ingredient_preferences':[{'name':'브로콜리','role':'optional','priority':None}]}),
            ('use_first',{'ingredient_preferences':[{'name':'브로콜리','role':'optional',
                'priority':{'reason':'user_priority','use_within_days':1}}]}),
        ]
    try:
        for size in range(1,len(people)+1):
            for group in combinations(people,size):
                family_count+=1
                cases=[('dinner',t,p,'base',{}) for t in times for p in (False,True)]
                if not quick:
                    cases += [(meal,30,p,label,opt) for meal in ('breakfast','lunch','dinner','snack')
                        for p in (False,True) for label,opt in options if label!='base' or meal!='dinner']
                for meal,minutes,purchase,label,opt in cases:
                    request=Conditions.model_validate(dict(household_id=account_id,
                        participant_ids=[p['id'] for p in group],meal_type=meal,
                        cook_time_limit_minutes=minutes,purchase_allowed=purchase,**opt)).model_dump(mode='json')
                    start=time.monotonic()
                    result=engine.recommend(snapshot,request,ranker=lambda _,r:r,result_limit=30)
                    elapsed.append(time.monotonic()-start)
                    counts[label]+=1
                    selected=result['recommendations']
                    if not selected: empty[label]+=1
                    problem=[]
                    for person in result['profile_snapshot']:
                        if person.get('diet_goal') and not profile_goal_codes(person): problem.append('goal_missing')
                    for candidate in selected:
                        row=recipes_by_id[candidate['recipe_id']]
                        if meal_priority(row['category'],request,row['name'])==3: problem.append('nonmeal')
                        if minutes is not None and candidate['cook_time_minutes']>minutes: problem.append('time_limit')
                        if not purchase and candidate['stock_status']!='complete': problem.append('stock')
                        if not matches_cuisine(candidate['name'],request.get('cuisine')): problem.append('cuisine')
                        if not candidate['steps']: problem.append('instructions')
                        if candidate.get('can_start_cooking') is False: problem.append('allergy_conflict')
                        names=[i['name'] for i in candidate['ingredients']]
                        if missing_required(request.get('required_ingredients',[]),names): problem.append('required')
                        if missing_required(request.get('featured_ingredients',[]),names) or (
                            request.get('featured_ingredients') and not candidate.get('featured_ingredient_evidence')):
                            problem.append('featured')
                        if any(term in ''.join(names) for term in request.get('excluded_ingredients',[])):
                            problem.append('exclusion')
                    if problem: failures.append({'family_size':size,'meal':meal,'minutes':minutes,
                        'purchase':purchase,'option':label,'errors':sorted(set(problem))})
                    if (size==len(people) or {p['name'] for p in group}=={'아들','아빠'}) and (
                            label=='base' and minutes==30 and meal=='dinner'):
                        samples.append({'family':'father_son' if {p['name'] for p in group}=={'아들','아빠'} else 'all_members',
                            'family_size':size,'purchase':purchase,
                            'names':[c['name'] for c in selected[:3]],
                            'goals':sorted(set().union(*(profile_goal_codes(p) for p in group)))})
                print(json.dumps({'progress_families':family_count,'cases':sum(counts.values()),
                    'failures':len(failures)},ensure_ascii=False),flush=True)
    finally:
        engine.weekly_memory=original_memory
        for name,original in originals.items(): setattr(engine,name,original)
    ordered=sorted(elapsed)
    return {'kind':'actual_db_snapshot_local_rules','external_ai_calls':0,'database_writes':0,
        'families':family_count,'catalog_size':len(recipes),'cases':sum(counts.values()),
        'case_counts':dict(counts),'empty_counts':dict(empty),'failures':failures,
        'samples':samples,'seconds':round(time.monotonic()-started,3),
        'local_case_p95_seconds':round(ordered[min(len(ordered)-1,int(len(ordered)*.95))],3)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credential-file',type=Path,required=True)
    parser.add_argument('--quick',action='store_true')
    args=parser.parse_args()
    from app.services.postgres_repository import connect_postgres
    login=json.loads(args.credential_file.read_text(encoding='utf-8'))['login_name']
    db=connect_postgres()
    try:
        db.execute('SET TRANSACTION READ ONLY')
        db.set_lg_scope(login_name=login)
        account=db.execute('SELECT id FROM kini_private.accounts WHERE login_name=?',(login,)).fetchone()
        if not account: raise ValueError('existing_test_account_required')
        db.set_lg_scope(account_id=account['id'])
        result=verify(db,account['id'],quick=args.quick)
        print(json.dumps(result,ensure_ascii=False),flush=True)
        return bool(result['failures'])
    finally:
        db.rollback();db.close()


if __name__=='__main__': sys.exit(main())
