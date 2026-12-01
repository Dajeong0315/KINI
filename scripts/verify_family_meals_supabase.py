"""Explicit real-data, real-model check in an isolated release; no Supabase writes.

Only aggregate outcomes are printed. No profile, identifier, prompt, query,
provider exception or model output is logged. Paid calls use existing ledgers.
"""
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def verify(*, catalog_recipe_id, skip_family=False):
    if os.getenv('KINI_DB_BACKEND') != 'postgres' or os.getenv('KINI_PUBLIC_CATALOG_BACKEND') != 'supabase':
        raise RuntimeError('actual_supabase_required')
    from app.services.postgres_repository import connect_postgres
    from app.services.family_meals import adjustments, context_for_request, profile_context
    from app.services.substitution_discovery import discover
    from app.services.recommendation_models import FamilyMealRequest, DiscoveryRequest
    from app.services.public_catalog import service
    from app.services.ai.langchain_ranker import LangChainRanker
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    db=connect_postgres()
    try:
        db.execute('SET TRANSACTION READ ONLY')
        household=db.execute('SELECT household_id FROM members GROUP BY household_id ORDER BY count(*) DESC,household_id LIMIT 1').fetchone()
        if not household: raise RuntimeError('family_data_required')
        ids=[r[0] for r in db.execute('SELECT id FROM members WHERE household_id=? ORDER BY id LIMIT 2',(household[0],))]
        catalog=service(); pointer=catalog._pointer(db,'mfds_recipe')
        if not pointer: raise RuntimeError('approved_recipe_release_required')
        row=db.execute('''SELECT external_id FROM public.recipes WHERE release_id=?
            AND external_id=?''',(pointer['release_id'],catalog_recipe_id)).fetchone()
        if not row: raise RuntimeError('public_recipe_required')
        obj=FamilyMealRequest(household_id=household[0],participant_ids=ids,catalog_recipe_id=row[0])
        context=context_for_request(db,obj)
        from app.services.recipe_combinations import CombinationIndex
        support=CombinationIndex(db).check(context)
        _,profiles=profile_context(db,obj.household_id,ids)
        print(json.dumps({'phase':'actual_supabase_context','read_only':True,'participants':len(ids),
            'public_recipe_title':context['wire']['recipe_title'],
            'public_recipe_external_id':context['provenance']['recipe_external_id'],
            'adult_bmi_context_available':sum(p['bmi_band'] is not None for p in profiles),
            'nutrition_fields_present':sum(v is not None for v in context['wire']['nutrition_per_serving'].values()),
            'recipe_release_bound':context['provenance']['release_id']==pointer['release_id']}),flush=True)
        inspector,planner=OllamaPrivacyInspector(timeout=10),LangChainRanker()
        if not skip_family:
            started=time.monotonic()
            result=adjustments(db,obj,inspector,planner)
            print(json.dumps({'phase':'actual_family_adjustments','status':result['status'],
                'participants_returned':len(result['adjustments']),
                'all_require_confirmation':all(p['requires_confirmation'] for p in result['adjustments']),
                'elapsed_ms':round((time.monotonic()-started)*1000)}),flush=True)
        started=time.monotonic()
        discovery=DiscoveryRequest(**obj.model_dump(),goal='higher_protein',stage='plan')
        planned=discover(db,discovery,inspector,planner)
        print(json.dumps({'phase':'actual_public_search_plan','status':planned['status'],
            'public_search_plan':planned.get('search_plan'),
            'elapsed_ms':round((time.monotonic()-started)*1000)}),flush=True)
        started=time.monotonic()
        discovery=discovery.model_copy(update={'stage':'evidence'})
        evidence=discover(db,discovery,inspector,planner)
        print(json.dumps({'phase':'actual_tavily_evidence','status':evidence['status'],
            'sources':len(evidence['sources']),'cache':evidence.get('evidence_cache'),
            'elapsed_ms':round((time.monotonic()-started)*1000)}),flush=True)
        total=0
        for source_index in range(min(len(evidence['sources']),3)):
            started=time.monotonic()
            ready=discover(db,discovery.model_copy(update={'stage':'prepare','source_index':source_index}),inspector,planner)
            print(json.dumps({'phase':'actual_source_inspection','source_index':source_index,
                'status':ready['status'],'elapsed_ms':round((time.monotonic()-started)*1000)}),flush=True)
            if ready['status']!='proposal_ready': continue
            started=time.monotonic()
            result=discover(db,discovery.model_copy(update={'stage':'propose','source_index':source_index}),inspector,planner)
            if result['status']=='combination_verification_required':
                for candidate_index in range(result['pending_candidate_count']):
                    verified=discover(db,discovery.model_copy(update={'stage':'verify','source_index':source_index,
                        'candidate_index':candidate_index}),inspector,planner)
                    total+=len(verified['candidates'])
                    print(json.dumps({'phase':'actual_recipe_combination_verification','status':verified['status'],
                        'candidates':len(verified['candidates'])}),flush=True)
            total+=len(result['candidates'])
            print(json.dumps({'phase':'actual_tavily_discovery','source_index':source_index,'status':result['status'],
                'sources':len(result['sources']),'candidates':len(result['candidates']),
                'catalog_food_leads':sum(len(c['catalog_matches']) for c in result['candidates']),
                'public_target_terms':[c['target_term'] for c in result['candidates']],
                'all_require_confirmation':all(c['requires_confirmation'] for c in result['candidates']),
                'elapsed_ms':round((time.monotonic()-started)*1000)}),flush=True)
        return {'status':'passed' if total else 'no_evidence_candidate',
                'actual_supabase':True,'synthetic_data':False,'supabase_writes':0}
    finally:
        db.rollback(); db.close()


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--catalog-recipe-id',required=True,help='Explicitly chosen public recipe; no automatic scenario selection')
    parser.add_argument('--discovery-only',action='store_true')
    args=parser.parse_args()
    try:
        print(json.dumps(verify(catalog_recipe_id=args.catalog_recipe_id,skip_family=args.discovery_only)))
    except Exception as exc:
        allowed={'inspector_read_timeout','inspector_connect_timeout','inspector_connection_failed',
                 'inspector_invalid_response','inspector_unavailable','invalid_public_food',
                 'privacy_inspection_unavailable','privacy_inspection_rejected','search_not_configured',
                 'search_budget_unavailable','search_budget_exhausted','search_failed',
                 'private_meal_payload_rejected','duplicate_discovery_candidate',
                 'unsupported_discovery_evidence','invented_discovery_food','meal_inspector_rejected'}
        code=getattr(exc,'code',str(exc))
        print(json.dumps({'status':'failed','error_type':type(exc).__name__,
            'error_code':code if code in allowed else None}))
        raise SystemExit(1)
