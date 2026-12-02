"""Read-only real Supabase/Ollama/OpenAI checks, with sanitized output only.

Run in an isolated source copy with the protected runtime environment loaded.
Never deploy, mutate profiles/stock, persist raw prompts, or fabricate AI success.
"""
from copy import deepcopy
import hashlib
import json
import os
import time


def emit(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


def fingerprint(db):
    result = {}
    for table in ('members','member_preferences','member_allergies','member_health_constraints',
                  'member_nutrition_targets','inventory_items','meal_records','nutrition_intakes'):
        columns = ("id, household_id, name, age, height_cm, weight_kg, activity_level, reference_sex"
                   if table == 'members' else '*')
        rows = [dict(r) for r in db.execute(f'SELECT {columns} FROM {table}')]
        rows.sort(key=lambda r: json.dumps(r,sort_keys=True,default=str))
        result[table] = hashlib.sha256(json.dumps(rows,sort_keys=True,default=str).encode()).hexdigest()
    return result


def verify(household_id, groups, *, discovery=False, ranking=True):
    if os.getenv('KINI_DB_BACKEND') != 'postgres' or os.getenv('KINI_PUBLIC_CATALOG_BACKEND') != 'supabase':
        raise RuntimeError('actual_supabase_required')
    from app.services.postgres_repository import connect_postgres
    from app.services.family_meals import adjustments, preference_matches
    from app.services.catalog_recommendations import recommend_catalog
    from app.services.recommendation_repository import members
    from app.services.ai.private_ranking import prepare_payload, apply_selection
    from app.services.ai.langchain_ranker import LangChainRanker
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    from app.services.recommendation_models import FamilyMealRequest, DiscoveryRequest
    from app.services.family_planning_errors import failure, discovery_failure
    from app.services.substitution_discovery import discover
    db = connect_postgres()
    failed = False
    try:
        db.execute('SET TRANSACTION READ ONLY')
        baseline = fingerprint(db)
        inspector,planner = OllamaPrivacyInspector(timeout=10),LangChainRanker()
        for index,ids in enumerate(groups,1):
            people=members(db,household_id,ids,include_physical_profile=True)
            assert len(people)==len(ids)
            req={'household_id':household_id,'participant_ids':ids,'meal_type':'dinner','purchase_allowed':True}
            started=time.monotonic()
            rules=recommend_catalog(db,req,people)
            pool=[c['catalog_recipe_id'] for c in rules['recommendations']]
            try:
                if ranking:
                    payload=prepare_payload(req,rules,inspector)
                    raw,_=planner.rank(deepcopy(payload))
                    ranked=apply_selection(rules,payload,raw)
                    selected=[c['catalog_recipe_id'] for c in ranked['recommendations']]
                    assert len(selected)==min(3,len(pool)) and set(selected)<=set(pool)
                    emit(phase='ranking',group=index,pool=pool,eligible=rules['eligible_catalog_count'],selected=selected,
                        actual_supabase=True,actual_openai=True,elapsed_ms=round((time.monotonic()-started)*1000))
            except Exception as exc:
                body,_=failure(exc);failed=True
                emit(phase='ranking',group=index,status='failed',code=body['ai_error_code'],stage=body['failure_stage'])
            obj=FamilyMealRequest(household_id=household_id,participant_ids=ids,catalog_recipe_id='3279')
            started=time.monotonic()
            try:
                result=adjustments(db,obj,inspector,planner)
                assert result['status']=='adjustments_proposed' and len(result['adjustments'])==len(ids)
                for person in result['adjustments']:
                    profile=next(p for p in people if p['id']==person['member_id'])
                    assert all(not(a['kind'].startswith('increase_') and a['ingredient_name'] and
                        preference_matches(profile,a['ingredient_name'],'dislike')) for a in person['actions'])
                    assert all(a['delta_g'] is None and a['portion_multiplier'] is None for a in person['actions'])
                    assert sum(v is not None for v in person['nutrition_per_serving_before'].values())==5
                    emit(phase='family_action',group=index,slot=ids.index(person['member_id'])+1,
                        actions=[{'kind':a['kind'],'ingredient':a['ingredient_name'],'reason':a['reason_text']} for a in person['actions']],
                        nutrition_status=person['nutrition_status'],calculation_gaps=person['calculation_gaps'])
                emit(phase='family',group=index,status=result['status'],elapsed_ms=round((time.monotonic()-started)*1000))
            except Exception as exc:
                body,_=failure(exc);failed=True
                emit(phase='family',group=index,status='failed',code=body['ai_error_code'],stage=body['failure_stage'],rule=body.get('validation_rule'))
        if discovery:
            # Separate temporary public cache tests the full workflow with no
            # production search cache or expired handoff affecting reproduction.
            from app.services.integrations.cache import MemoryCache
            cache=MemoryCache()
            from app.services.substitution_search import TavilyPublicFoodSearch
            search=TavilyPublicFoodSearch(cache)
            obj=DiscoveryRequest(household_id=household_id,participant_ids=groups[-1],catalog_recipe_id='3279',goal='higher_protein')
            def stage(name,source_index=0,candidate_index=0):
                nonlocal failed
                started=time.monotonic()
                try:
                    r=discover(db,obj.model_copy(update={'stage':name,'source_index':source_index,'candidate_index':candidate_index}),
                        inspector,planner,search,cache)
                    emit(phase='discovery',stage=name,source_index=source_index,status=r['status'],candidates=len(r['candidates']),
                        source_count=len(r['sources']),rejection_code=r.get('rejection_code'),elapsed_ms=round((time.monotonic()-started)*1000))
                    return r
                except Exception as exc:
                    body,_=discovery_failure(exc,name);failed=True
                    emit(phase='discovery',stage=name,status='failed',code=body['ai_error_code'],dependency=body['failure_stage'])
                    return None
            if stage('plan'):
                evidence=stage('evidence')
                for i in range(min(len(evidence['sources']) if evidence else 0,3)):
                    ready=stage('prepare',i)
                    if not ready or ready['status']!='proposal_ready':continue
                    proposal=stage('propose',i)
                    if proposal and proposal['status']=='combination_verification_required':
                        for j in range(proposal['pending_candidate_count']):stage('verify',i,j)
        assert fingerprint(db)==baseline
        emit(phase='integrity',read_only=True,unchanged_tables=len(baseline),production_deployed=False)
    finally:
        db.rollback();db.close()
    return not failed
