"""Real dependency probe with public DB reads and a synthetic in-memory family.

Never creates recommendations, cooking sessions, inventory or meal records.
Existing provider budgets remain authoritative. No keys/profiles/prompts logged.
"""
import argparse
from collections import Counter
from copy import deepcopy
import json
import os
import re
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class MemoryCache:
    def __init__(self): self.rows = {}
    def get(self, key): return self.rows.get(key)
    def set(self, key, value, ttl): self.rows[key] = value


def emit(**data):
    print(json.dumps(data, ensure_ascii=True, default=str), flush=True)


def run(output, *, catalog_only=False, sample_size=3, diagnostic_external=False, plan=False, only_plans=None, reuse_proposals=None,recipe_id=None):
    from app.services import pre_cooking_substitutions as feature
    from app.services.lg_kini_repository import Repository, nutrients, WEEK_NUTRIENTS
    from app.services.lg_kini_api import Conditions
    from app.services.lg_kini_recommendations import reference
    from app.services.postgres_repository import connect_postgres
    from app.services.recipe_combinations import family, canonical, NON_ANCHORS
    from app.services.ai.langchain_ranker import LangChainRanker
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    from app.services.family_meals import inspect_payload
    from app.services.substitution_search import TavilyPublicFoodSearch

    account = '10000000-0000-4000-8000-000000000001'
    person = '10000000-0000-4000-8000-000000000002'
    request_id = '10000000-0000-4000-8000-000000000003'
    db = connect_postgres()
    db.execute('SET TRANSACTION READ ONLY')
    public = Repository(db, account)
    recipes, ingredients = public.recipes(), public.ingredients()

    class ProbeRepository:
        def __init__(self, recipe):
            self.db = db
            self.account_id = account
            self.original = recipe
            self.allergies = ['새우']
        def recipes(self, ids=None, limit=None):
            found=[r for r in recipes if ids is None or r['id'] in ids]
            return found[:limit] if limit is not None else found
        def ingredients(self, **kwargs): return ingredients
        def inventory(self, **kwargs): return []
        def release(self): return public.release()
        def members(self, ids=None):
            return [{'id': person, 'name': 'synthetic-only', 'age': 30, 'allergy_status': 'declared',
                'allergies': self.allergies, 'constraints': [], 'preferences': [], 'targets': {}}]
        def recommendation(self, identifier):
            conditions = Conditions.model_validate({'household_id': account, 'participant_ids': [person],
                'meal_type': 'dinner', 'purchase_allowed': True}).model_dump(mode='json')
            return {'id': request_id, 'status': 'completed', 'participant_ids': [person], 'conditions': conditions,
                'candidates': [{'id': '10000000-0000-4000-8000-000000000004',
                    'recipe_id': self.original['id'], 'recipe_ref': reference(self.original)}]}

    candidates = []
    gates = Counter()
    specs=[('볶음밥','새우','새우'),('(국$|탕$|수프|스프)','새우','새우'),('(파스타|스파게티)','새우','새우'),
        ('만두','새우','새우'),('샐러드','새우','새우'),('볶음밥','(달걀|계란)','달걀'),
        ('(전$|부침)','(달걀|계란)','달걀'),('(수프|스프)','우유','우유'),('(파스타|스파게티)','우유','우유'),
        ('(국수|면)','(밀|국수|면)','밀'),('(전$|부침)','밀가루','밀'),('(면|라면|국수|우동)','땅콩','땅콩'),
        ('두부.*조림','두부','대두'),('(찌개|탕$)','(대구|동태|명태|고등어|연어|조기)','생선'),
        ('볶음','참기름','참깨')]
    selected=[]
    if plan:
        for n,(dish,source_term,allergy) in enumerate(specs,1):
            if only_plans and n not in only_plans:continue
            choices=[r for r in recipes if re.search(dish,r['name']) and any(re.search(source_term,i.get('name') or '') for i in r['ingredients'])]
            if recipe_id:choices=[r for r in choices if r['id']==recipe_id]
            # Do not silently replace a main-shrimp soup/dumpling or peanut
            # sauce case with a dish that uses shrimp paste/peanut garnish.
            if n in (2,4):
                choices=[r for r in choices if '새우' in r['name'] and any('새우' in (i.get('name') or '')
                    and not re.search('젓|건새우|새우가루',i.get('name') or '') for i in r['ingredients'])]
            if n==12:
                choices=[r for r in choices if '땅콩' in r['name'] and '땅콩' in (r.get('ingredients_text') or '')]
            if choices:
                recipe=min(choices,key=lambda r:(sum(not i.get('ingredient_id') for i in r['ingredients']),sum(not i.get('quantity_g') for i in r['ingredients']),r['id']))
                selected.append((recipe,n,source_term,allergy))
            else:
                candidates.append({'plan_id':f'PLAN-{n:02d}','context_ok':False,'variants':0,
                    'context_reason':'public_recipe_not_found','public_recipe_id':None,'public_recipe_title':None,'dish_family':None})
    else: selected=[(r,None,'새우','새우') for r in recipes]
    for recipe,plan_number,source_term,allergy in selected:
        sources = [i for i in recipe['ingredients'] if re.search(source_term,str(i.get('name', '')))]
        if not sources: continue
        gates['shrimp_recipes'] += 1
        source = sources[0]
        gates['data:servings_status:' + str(recipe.get('servings_status'))] += 1
        if any(i.get('quantity_g') is None for i in recipe['ingredients']):
            gates['data:recipes_with_missing_ingredient_grams'] += 1
        if any(i.get('ingredient_id') not in ingredients for i in recipe['ingredients']):
            gates['data:recipes_with_missing_ingredient_link'] += 1
        if source.get('ingredient_id') in ingredients:
            nutrients_before, basis, unit = nutrients(ingredients[source['ingredient_id']]['nutrition'])
            if unit != 'g' or not basis or any(nutrients_before[n] is None for n in WEEK_NUTRIENTS[:5]):
                gates['data:recipes_with_missing_source_nutrition_baseline'] += 1
        repo = ProbeRepository(recipe)
        repo.allergies=[allergy]
        facts = {'public_recipe_id': recipe['id'], 'public_recipe_title': recipe['name'],
            'source_id': source['ingredient_id'], 'source_name': source['name'],
            'servings_status': recipe.get('servings_status'), 'dish_family': family(recipe['name'])}
        if plan_number: facts.update(plan_id=f'PLAN-{plan_number:02d}',synthetic_allergies=[allergy])
        facts['allergy_conflicts']=feature.mentioned_allergies(recipe,ingredients,{allergy:feature.allergy_key(allergy)})
        try:
            try:
                feature.context(repo, request_id, recipe['id'])
                gates['fully_confirmed_context'] += 1
            except ValueError: gates['fully_confirmed_context_pending'] += 1
            ctx = feature.context(repo, request_id, recipe['id'], allow_pending=True)
            source_index=recipe['ingredients'].index(source)
            source=ctx['recipe']['ingredients'][source_index]
            if source.get('ingredient_id') not in ingredients: raise ValueError('source_mapping_confirmation_required')
            facts['source_id']=source['ingredient_id']
        except Exception as error:
            reason = str(error.args[0]) if type(error) is ValueError else type(error).__name__
            gates['context:' + reason] += 1
            facts.update(context_ok=False, context_reason=reason, variants=0)
        else:
            variants = feature.variants(repo, ctx, source['ingredient_id'])
            facts.update(context_ok=True, variants=len(variants),
                variant_targets=sorted({i['target_name'] for i in variants}))
            gates['context_eligible'] += 1
            gates['with_variants' if variants else 'without_variants'] += 1
            retained = {i['ingredient_id'] for i in recipe['ingredients']
                if i['ingredient_id'] != source['ingredient_id'] and canonical(i['name']) not in NON_ANCHORS}
            same = [r for r in recipes if r['id'] != recipe['id'] and family(r['name']) == family(recipe['name'])]
            removed = [r for r in same if source['ingredient_id'] not in {i['ingredient_id'] for i in r['ingredients']}]
            preserved = [r for r in removed if retained <= {i['ingredient_id'] for i in r['ingredients']}]
            failures = Counter()
            for alternative in preserved:
                try: feature.validate_final(repo, ctx, alternative)
                except ValueError as error: failures[str(error.args[0])] += 1
            facts['db_funnel'] = {'same_family': len(same), 'source_removed': len(removed),
                'all_retained_ingredients_preserved': len(preserved), 'final_rejections': dict(failures)}
        candidates.append(facts)
    candidates.sort(key=lambda c: (-int(c['context_ok']), -c['variants'], not bool(c['dish_family']), c['public_recipe_id']))
    sample = []
    if plan: sample=sorted(candidates,key=lambda c:c['plan_id'])
    if diagnostic_external:
        # Public source terms are chosen explicitly for interpretable diagnostics.
        # This does not turn estimated recipe portions into confirmed portions.
        for dish in ('fried_rice', 'pasta', 'soup'):
            choices = [c for c in candidates if c['dish_family'] == dish and c['source_name'] == '새우']
            if choices: sample.append(choices[0])
            if len(sample) >= sample_size: break
    used_families = set()
    if not sample:
        for case in candidates:
            if case['dish_family'] not in used_families:
                sample.append(case); used_families.add(case['dish_family'])
            if len(sample) >= sample_size: break
    for case in candidates:
        if len(sample) >= sample_size: break
        if case not in sample: sample.append(case)
    report = {'read_only_database': True, 'synthetic_family': True, 'database_writes': 0,
        'policy_version':feature.policy_version(), 'runtime_deadline_seconds':os.getenv('KINI_B_DEADLINE_SECONDS','15'),
        'catalog_recipes': len(recipes), 'catalog_ingredients': len(ingredients),
        'catalog_gates': dict(gates), 'sample_selection': 'purposive_best_grounded_then_dish_diversity_not_random',
        'sample': sample, 'cases': [], 'actual_openai_attempts': 0, 'actual_tavily_attempts': 0}
    prior_proposals={c.get('plan_id'):c for c in json.loads(reuse_proposals.read_text(encoding='utf-8'))['cases']} if reuse_proposals else {}
    emit(phase='catalog', **{k: report[k] for k in ('catalog_recipes', 'catalog_ingredients', 'catalog_gates', 'sample')})
    if catalog_only:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        db.rollback(); db.close(); return report

    real_inspector = OllamaPrivacyInspector(timeout=10)
    class ObservedInspector:
        model = real_inspector.model
        def inspect(self, payload):
            kind = next((k for k in ('sources','public_food_terms','steps','ingredients','alternative_steps') if k in payload), 'metadata')
            try: allowed = real_inspector.inspect(payload)
            except Exception as error:
                report.setdefault('inspection_failures',[]).append({'frame':kind,'error_type':type(error).__name__})
                raise
            if allowed is not True:
                report.setdefault('inspection_rejections',[]).append({'frame':kind,'schema':payload.get('schema_version')})
                emit(phase='inspection_rejection',frame=kind,schema=payload.get('schema_version'))
            return allowed
    inspector = ObservedInspector()
    original_inspect = feature.inspect_payload
    def tracked_inspect(payload,*args,**kwargs):
        try: return original_inspect(payload,*args,**kwargs)
        except Exception as e:
            report.setdefault('boundary_failures',[]).append({'type':type(e).__name__,
                'frame':getattr(e,'frame_kind',None),'code':getattr(e,'code',None)})
            raise
    feature.inspect_payload=tracked_inspect
    real_planner = LangChainRanker()
    search = TavilyPublicFoodSearch(cache=MemoryCache())
    transport = search._search
    def observed_search(query, **options):
        report['actual_tavily_attempts'] += 1
        return transport(query, **options)
    search._search = observed_search
    if diagnostic_external:
        from app.services.ai.pre_cooking_schema import PublicCulinaryPayload, PublicCulinaryEvidencePayload
        from app.services.substitution_discovery import excerpt
        for case in sample:
            recipe = next(r for r in recipes if r['id'] == case['public_recipe_id'])
            record = {**case, 'mode': 'diagnostic_only_no_acceptance_or_portion_override',
                      'model_leads': [], 'searches': [], 'assessments': [], 'approved_candidates': 0}
            report['cases'].append(record)
            payload = PublicCulinaryPayload.model_validate({'schema_version':'pre-cooking-public-v1',
                'recipe_title':recipe['name'], 'source_term':case['source_name'],
                'ingredients':[i['name'] for i in recipe['ingredients'] if i.get('name')],
                'steps':recipe['steps'], 'available_replacements':[]}).model_dump()
            started=time.monotonic()
            try:
                inspect_payload(payload, inspector)
                report['actual_openai_attempts'] += 1
                raw, metadata=real_planner.pre_cooking_leads(deepcopy(payload))
                record['proposal_usage']=metadata.get('usage')
                for lead in raw['candidates']:
                    row={k:lead[k] for k in ('target_term','role_compatible','method_compatible','texture_similarity')}
                    row['exact_nutrition_catalog_matches']=sum(canonical(i['name'])==canonical(lead['target_term']) for i in ingredients.values())
                    record['model_leads'].append(row)
                emit(phase='diagnostic_leads',recipe=recipe['name'],leads=record['model_leads'])
                lead=next((l for l in record['model_leads'] if l['role_compatible'] and l['method_compatible'] and l['texture_similarity']=='similar'),None)
                if lead is None:
                    record['status']='no_compatible_model_lead';continue
                found=search.replacement_evidence(recipe['name'],case['source_name'],lead['target_term'],inspector)
                record['searches'].append({'target':lead['target_term'],'sources':len(found.get('sources',[])),
                    'urls':[s['url'] for s in found.get('sources',[])]})
                trimmed=[{**s,'snippet':excerpt(s['snippet'],1000,culinary=True)} for s in found.get('sources',[])[:3]]
                alternatives = [r for r in recipes if family(r['name']) == family(recipe['name'])
                    and r['steps'] and any(canonical(i.get('name') or '') == canonical(lead['target_term']) for i in r['ingredients'])
                    and not any('새우' in str(i.get('name','')) for i in r['ingredients'])]
                if not alternatives:
                    record['status'] = 'diagnostic_no_published_alternative_for_method_comparison'
                    continue
                source_names = {canonical(i['name']) for i in recipe['ingredients'] if i.get('name')}
                alternative = max(alternatives, key=lambda r: len(source_names & {
                    canonical(i['name']) for i in r['ingredients'] if i.get('name')}))
                record['diagnostic_alternative_recipe_id'] = alternative['id']
                # Actual public instructions only. This comparison still cannot
                # approve an estimated portion or an unverified ingredient link.
                evidence_payload=PublicCulinaryEvidencePayload.model_validate({**payload,'target_term':lead['target_term'],
                    'alternative_recipe':{'recipe_title':alternative['name'],
                        'ingredients':[i['name'] for i in alternative['ingredients'] if i.get('name')],'steps':alternative['steps']},
                    'sources':[{'source_code':f'source_{j}','title':s['title'],'snippet':s['snippet']} for j,s in enumerate(trimmed,1)]}).model_dump()
                inspect_payload(evidence_payload,inspector)
                report['actual_openai_attempts'] += 1
                judged,metadata=real_planner.pre_cooking_evidence(deepcopy(evidence_payload))
                claims=judged['claims'];exact=[]
                for claim in claims:
                    code=claim['source_code'];index=int(code.split('_')[1])-1
                    if 0<=index<len(trimmed) and claim['quote'] in trimmed[index]['snippet']:exact.append(claim['kind'])
                record['assessments'].append({k:judged[k] for k in ('role_compatible','method_compatible','texture_similarity')}|{
                    'claim_kinds':[c['kind'] for c in claims],'exact_quote_kinds':exact,
                    'full_excerpt_bytes':sum(len(s['snippet'].encode()) for s in found.get('sources',[])),
                    'inspected_excerpt_bytes':sum(len(s['snippet'].encode()) for s in trimmed)})
                record['assessment_usage']=metadata.get('usage')
                record['status']='diagnostic_complete_not_approved'
            except Exception as error:
                record['status']='diagnostic_failed';record['error_type']=type(error).__name__
                record['error_code']=getattr(error,'code',None)
                if hasattr(error,'diagnostics'):record['safe_provider_diagnostics']=error.diagnostics
                if type(error) is ValueError:record['local_validation_code']=error.args[0]
                if type(error).__name__=='SearchUnavailable':record['search_error_code']=error.args[0]
            finally:
                record['elapsed_ms']=round((time.monotonic()-started)*1000)
                emit(phase='diagnostic_complete',**record)
                output.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
        db.rollback();db.close()
        emit(phase='complete',actual_openai_attempts=report['actual_openai_attempts'],actual_tavily_attempts=report['actual_tavily_attempts'])
        return report
    for case in sample:
        if not case.get('public_recipe_id'):
            report['cases'].append({**case,'status':'blocked_before_external_calls','stages':[]});continue
        original = next(r for r in recipes if r['id'] == case['public_recipe_id'])
        repo = ProbeRepository(original)
        repo.allergies=case.get('synthetic_allergies',['새우'])
        record = {**case, 'stages': [], 'model_leads': [], 'evidence_assessments': [], 'searches': [], 'verification': []}
        report['cases'].append(record)
        cache = MemoryCache()
        class Planner:
            def pre_cooking_leads(self, payload):
                prior=prior_proposals.get(case.get('plan_id'))
                if prior is not None:
                    if (prior.get('public_recipe_id'),prior.get('source_id'))!=(case['public_recipe_id'],case['source_id']):
                        raise ValueError('proposal_replay_public_recipe_mismatch')
                    record['model_leads']=deepcopy(prior.get('model_leads',[]))
                    record['proposal_mode']='reused_actual_model_fields_comparison_not_retained'
                    record['proposal_source_policy']=json.loads(reuse_proposals.read_text(encoding='utf-8')).get('policy_version')
                    return {'candidates':[{**c,'comparison':''} for c in record['model_leads']]},{'cache':'measurement_replay'}
                report['actual_openai_attempts'] += 1
                try: raw, metadata = real_planner.pre_cooking_leads(payload)
                except Exception as e:
                    if getattr(e,'code',None)=='verification_budget_exhausted':report['actual_openai_attempts']-=1
                    record.setdefault('provider_failures',[]).append({'stage':'leads','type':type(e).__name__,'code':getattr(e,'code',None),
                        'diagnostics':{k:v for k,v in getattr(e,'diagnostics',{}).items() if k in {
                            'provider_status','provider_code','provider_param','schema_keywords','exception_type','token_limit_reached','output_tokens','output_limit'}}})
                    raise
                record['model_leads'] = [{k: c[k] for k in ('target_term','role_compatible','method_compatible','texture_similarity')}
                                         for c in raw['candidates']]
                record.setdefault('usage', []).append(metadata.get('usage'))
                return raw, metadata
            def pre_cooking_evidence(self, payload):
                report['actual_openai_attempts'] += 1
                try: raw, metadata = real_planner.pre_cooking_evidence(payload)
                except Exception as e:
                    if getattr(e,'code',None)=='verification_budget_exhausted':report['actual_openai_attempts']-=1
                    record.setdefault('provider_failures',[]).append({'stage':'evidence','type':type(e).__name__,'code':getattr(e,'code',None),
                        'diagnostics':{k:v for k,v in getattr(e,'diagnostics',{}).items() if k in {
                            'provider_status','provider_code','provider_param','schema_keywords','exception_type','token_limit_reached','output_tokens','output_limit'}}})
                    raise
                record['evidence_assessments'].append({k: raw[k] for k in
                    ('role_compatible', 'method_compatible', 'texture_similarity')} | {
                    'claim_kinds': [c['kind'] for c in raw['claims']], 'claims_count': len(raw['claims'])})
                record.setdefault('usage', []).append(metadata.get('usage'))
                return raw, metadata
        planner = Planner()
        proof_validator = feature.verify_evidence
        def observed_validation(ctx, source_id, item, found, assessment):
            try: proof = proof_validator(ctx, source_id, item, found, assessment)
            except Exception as error:
                record['verification'].append({'target': item['target_name'], 'accepted': False,
                    'reason': error.args[0] if type(error) is ValueError else type(error).__name__})
                raise
            record['verification'].append({'target': item['target_name'], 'accepted': True,
                'verified_claim_kinds': sorted({c['kind'] for c in proof['verified_claims']})})
            return proof
        feature.verify_evidence = observed_validation
        original_replacement = search.replacement_evidence
        def observed_replacement(*args):
            try: result = original_replacement(*args)
            except Exception as e:
                record.setdefault('search_failures',[]).append({'type':type(e).__name__,'code':getattr(e,'code',None),
                    'reason':e.args[0] if type(e).__name__=='SearchUnavailable' and len(e.args)==1 else None})
                raise
            record['searches'].append({'target': args[2], 'sources': len(result.get('sources', [])),
                'urls': [s['url'] for s in result.get('sources', [])]})
            return result
        search.replacement_evidence = observed_replacement
        started = time.monotonic()
        try:
            if not case['context_ok']:
                record['status'] = 'blocked_before_external_calls'
                continue
            if plan and case.get('dish_family') is None:
                record['status']='blocked_before_external_calls'
                record['context_reason']='dish_family_unconfirmed'
                continue
            stage, token = 'cache', None
            for _ in range(12):
                before = time.monotonic()
                result = feature.candidates(repo, request_id, original['id'], case['source_id'], stage=stage,
                    work_token=token, cache=cache, dependencies=lambda: (inspector, planner), search=search)
                row = {'stage': stage, 'status': result['status'], 'reason': result['reason_code'],
                       'candidates': len(result['candidates']), 'elapsed_ms': round((time.monotonic()-before)*1000)}
                record['stages'].append(row); emit(phase='stage', recipe=original['name'], **row)
                record['review_materials']=result.get('review_materials',[])
                if result['status'] != 'research_required':
                    record['status'] = result['status']
                    record['candidate_names'] = [c['name'] for c in result['candidates']]
                    break
                stage, token = result['next_stage'], result['work_token']
            if 'status' not in record: record['status']='partial_first_candidate_only';record['remaining_queue_not_run']=True
        except Exception as error:
            record['status'] = 'probe_error'; record['error_type'] = type(error).__name__
            record['error_code'] = getattr(error, 'code', None)
        finally:
            record['elapsed_ms'] = round((time.monotonic()-started)*1000)
            feature.verify_evidence = proof_validator
            search.replacement_evidence = original_replacement
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        emit(phase='case_complete', recipe=original['name'], status=record.get('status'), candidates=record.get('candidate_names', []))
    db.rollback(); db.close()
    emit(phase='complete', actual_openai_attempts=report['actual_openai_attempts'],
         actual_tavily_attempts=report['actual_tavily_attempts'], cases=len(report['cases']))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--catalog-only', action='store_true')
    parser.add_argument('--diagnostic-external', action='store_true')
    parser.add_argument('--plan',action='store_true')
    parser.add_argument('--only-plans',type=lambda v:[int(n) for n in v.split(',')])
    parser.add_argument('--reuse-proposals',type=Path)
    parser.add_argument('--recipe-id')
    parser.add_argument('--sample-size', type=int, default=3, choices=range(1,4))
    args = parser.parse_args()
    try: run(args.output, catalog_only=args.catalog_only, sample_size=args.sample_size, diagnostic_external=args.diagnostic_external,plan=args.plan,only_plans=args.only_plans,reuse_proposals=args.reuse_proposals,recipe_id=args.recipe_id)
    except Exception as error:
        import traceback
        emit(phase='probe_failed', error_type=type(error).__name__, error_code=getattr(error,'code',None),
             missing_module=getattr(error,'name',None) if isinstance(error,ModuleNotFoundError) else None,
             locations=[{'file':Path(f.filename).name,'function':f.name,'line':f.lineno}
                        for f in traceback.extract_tb(error.__traceback__)[-5:]])
        raise SystemExit(1)
