from __future__ import annotations
import json
import hashlib
import math
import os
from datetime import date
from .recommendation_repository import members, recipe_candidates, recipe_ingredient_rows
from .personalization import score_personalization
from .weekly_preferences import load_preferences, POLICY_VERSION as PREFERENCE_POLICY
from .meal_reporting import kst_today
from .freshness import assess_inventory
from .recommendation_llm import PROMPT_VERSION
from .data_quality import inspect_ingredient
from .ingredient_normalization import normalize_ingredient
from .recommendation_provider import RecommendationNutritionProvider, per_serving_nutrition, catalog_context
from .meal_feedback_personalization import current_facts, recipe_effect, POLICY_VERSION as FEEDBACK_POLICY
from .recommendation_context import missing_required, weekly_memory, candidate_memory, storage_priority, bind_storage_classes, focus_score, featured_ingredient_evidence

RULES_VERSION='1.5-weekly-preferences'
NUTRIENTS=('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg')

def recommend(db, req, *, persist=True, only_recipe_id=None):
    model_ranking = os.getenv('KINI_RECOMMENDATION_PIPELINE', 'legacy') == 'langchain'
    nutrition_provider = RecommendationNutritionProvider()
    initial_catalog = catalog_context(db)
    release_pointer=db.execute('SELECT nutrition_release_id,allergen_reference_version_id FROM data_release_pointers WHERE id=1').fetchone()
    nutrition_release_id=release_pointer['nutrition_release_id'] if release_pointer else None
    allergen_reference_version_id=release_pointer['allergen_reference_version_id'] if release_pointer else None
    ids=sorted(set(req['participant_ids']))
    people=members(db,req['household_id'],ids,include_physical_profile=model_ranking)
    if not ids or len(people)!=len(ids): raise ValueError('참여자는 해당 가구의 구성원이어야 합니다.')
    if model_ranking and only_recipe_id is None and getattr(db, 'is_postgres', False):
        from .catalog_recommendations import recommend_catalog
        return_value = recommend_catalog(db, req, people, nutrition_context=initial_catalog, release_pointer=release_pointer)
        return persist_recommendation(db, req, return_value) if persist else return_value
    dislikes_by_member = [
        {pref['value'] for pref in person['preferences'] if pref['kind'] == 'dislike'}
        for person in people
    ]
    spicy_dislikes = sum('매운 음식' in dislikes for dislikes in dislikes_by_member)
    ingredient_dislikes = set().union(*dislikes_by_member) - {'매운 음식'}
    resolved_dislikes = {}
    for value in ingredient_dislikes:
        match = normalize_ingredient(db, value)
        resolved_dislikes[value] = match['ingredient_id'] if match['match_status'] == 'matched' else value
    disliked_ingredients_by_member = [
        {resolved_dislikes[value] for value in dislikes if value in resolved_dislikes}
        for dislikes in dislikes_by_member
    ]
    for person in people:
        if any(c['kind'] not in ('meal_sodium_max_mg', 'excluded_ingredient') for c in person['constraints']):
            raise ValueError('지원하지 않는 건강 제한이 있어 안전하게 추천할 수 없습니다.')
    inventory=[dict(r) for r in db.execute('SELECT inventory_items.*, ingredients.name FROM inventory_items JOIN ingredients ON ingredients.id=ingredient_id WHERE household_id=? ORDER BY inventory_items.id',(req['household_id'],))]
    bind_storage_classes(db, inventory)
    today=kst_today().isoformat()
    memory = weekly_memory(db, req['household_id'], people, today=date.fromisoformat(today), include_learning=False)
    preference_state = load_preferences(db, req['household_id'], people, today=today)
    feedback_facts = current_facts(db, req['household_id'], ids)
    remaining={}
    for p in people:
        consumed={r['nutrient']:r['total'] for r in db.execute('SELECT nutrient,SUM(amount) total FROM nutrition_intakes JOIN meal_record_items ON meal_record_items.id=record_item_id JOIN meal_records ON meal_records.id=record_id WHERE member_id=? AND substr(eaten_at,1,10)=? GROUP BY nutrient',(p['id'],today))}
        remaining[p['id']]={n:round(max(0,v-consumed.get(n,0)),2) for n,v in p['targets'].items()}
    candidates=[]; excluded=[]
    if model_ranking:
        from .recipe_combinations import CombinationIndex
        from .family_meals import meal_context
        combinations=CombinationIndex(db)
    for recipe_row in recipe_candidates(db):
        recipe=dict(recipe_row)
        if only_recipe_id is not None and recipe['id'] != only_recipe_id:
            continue
        combination_support=None
        if model_ranking:
            combination_support=combinations.check(meal_context(db,recipe_id=recipe['id']))
            if not combination_support['supported']:
                excluded.append({'recipe_id':recipe['id'],'name':recipe['name'],
                    'reasons':['다른 레시피에서 반복된 조합 근거 부족'],
                    'reason_codes':['meal_combination_unverified'],'combination_support':combination_support})
                continue
        if recipe['id'] in req.get('excluded_recipe_ids', []):
            excluded.append({'recipe_id':recipe['id'],'name':recipe['name'],'reasons':['이전에 표시한 메뉴 제외']})
            continue
        if not recipe['servings'] or not math.isfinite(recipe['servings']) or recipe['servings']<=0:
            excluded.append({'recipe_id':recipe['id'],'name':recipe['name'],'reasons':['인분 확인 필요'],'reason_codes':['unit_confirmation_required']})
            continue
        if (type(recipe['cook_time_minutes']) is not int or
                not 0 < recipe['cook_time_minutes'] <= 600):
            excluded.append({'recipe_id':recipe['id'],'name':recipe['name'],
                'reasons':['조리 시간 확인 필요'],'reason_codes':['unit_confirmation_required']})
            continue
        ingredients=recipe_ingredient_rows(db, recipe['id'])
        if req.get('featured_ingredients') and not featured_ingredient_evidence(recipe['name'],ingredients,req['featured_ingredients']):
            excluded.append({'recipe_id':recipe['id'],'name':recipe['name'],
                'reasons':['주재료 근거 확인 불가'],'reason_codes':['required_ingredient_missing']})
            continue
        absent = missing_required(req.get('required_ingredients', []), [i['name'] for i in ingredients])
        if absent:
            excluded.append({'recipe_id':recipe['id'], 'name':recipe['name'],
                'reasons':['필수 포함 재료 확인 불가: ' + ', '.join(absent)], 'reason_codes':['required_ingredient_missing']})
            continue
        reasons=[]; reason_codes=[]; warnings=[]; qualities=[]; usage=[]; missing=0; urgency=0
        for item in ingredients:
            name=item['name']; matching=[x for x in inventory if x['ingredient_id']==item['id']]
            codes, item_warnings, quality=inspect_ingredient(db,item['id'],people,matching,nutrition_provider)
            reason_codes.extend(codes); warnings.extend(item_warnings)
            if quality: qualities.append(quality)
            if codes: reasons.extend({'allergen_conflict':f'{name}: 알레르기','label_confirmation_required':f'{name}: 성분표 확인 필요','nutrition_unknown':f'{name}: 영양 정보 부족','ingredient_unknown':f'{name}: 재료 정보 부족'}.get(code,code) for code in codes)
            if item['quantity_g'] is None or not math.isfinite(item['quantity_g']) or item['quantity_g'] <= 0:
                reasons.append(f'{name}: 중량 확인 필요'); reason_codes.append('unit_confirmation_required'); continue
            guideline_order = 'id' if getattr(db, 'is_postgres', False) else 'rowid'
            guideline_row=db.execute(f'SELECT * FROM ingredient_storage_guidelines WHERE ingredient_id=? ORDER BY {guideline_order} DESC LIMIT 1',(item['id'],)).fetchone()
            guideline=dict(guideline_row) if guideline_row else None
            assessed=[(x, assess_inventory(x, date.fromisoformat(today), guideline)) for x in matching]
            safe=[x for x,assessment in assessed if assessment['usable']]
            if matching and len(safe)!=len(matching): reasons.append(f'{name}: 안전 또는 기한 확인 필요'); reason_codes.append('food_safety_confirmation_required')
            available=sum(x['quantity_g'] or 0 for x in safe)
            needed=item['quantity_g']*len(ids)/recipe['servings']
            missing+=max(0,needed-available)
            age_days=max((storage_priority(x, date.fromisoformat(today))['ranking_days'] for x in safe),default=0)
            priority=age_days / (age_days + 1) if age_days else 0
            urgency+=priority*min(needed/available,1) if available else 0
            usage.append({'ingredient':name,'needed_g':round(needed,2),'available_g':available,'priority':priority,
                          'nutrition_source': quality.get('nutrition_source') if quality else None,
                          'nutrition_release_id': quality.get('nutrition_release_id') if quality else None,
                          'nutrition_food_id': quality.get('nutrition_food_id') if quality else None,
                          'uncertainty_flags':sorted({flag for _,assessment in assessed for flag in assessment['flags']})})
            if name in req.get('excluded_ingredients',[]): reasons.append(f'{name}: 사용자 제외'); reason_codes.append('user_exclusion')
            for p in people:
                if name in p['allergies'] or item['category'] in p['allergies']: reasons.append(f'{name}: 알레르기')
                for c in p['constraints']:
                    if c['kind']=='excluded_ingredient' and c['value'] in (name,item['category']): reasons.append(f'{name}: 식이 제한'); reason_codes.append('dietary_constraint')
        if not ingredients: reasons.append('영양 정보 부족'); reason_codes.append('nutrition_unknown')
        nutrition = per_serving_nutrition(((q, x['quantity_g']/recipe['servings']) for x,q in zip(ingredients,qualities)), include_fiber=True) if not reasons else dict.fromkeys(NUTRIENTS, 0)
        for p in people:
            for c in p['constraints']:
                if c['kind']=='meal_sodium_max_mg':
                    limit=float(c['value'])
                    if not math.isfinite(limit) or limit<=0:
                        raise ValueError('식사 나트륨 제한 값을 확인해 주세요.')
                    if nutrition['sodium_mg']>limit: reasons.append('식사 나트륨 제한 초과'); reason_codes.append('health_constraint')
        if req.get('cook_time_limit_minutes') and recipe['cook_time_minutes']>req['cook_time_limit_minutes']: reasons.append('조리 시간 초과'); reason_codes.append('cook_time_limit')
        if missing and not req.get('purchase_allowed',False): reasons.append('재료 부족'); reason_codes.append('inventory_insufficient')
        if reasons:
            excluded.append({'recipe_id':recipe['id'],'name':recipe['name'],'reasons':sorted(set(reasons)), 'reason_codes':sorted(set(reason_codes))}); continue
        inv=100*urgency/len(ingredients)
        protein=sum(min(1,nutrition['protein_g']/max(1,remaining[p['id']].get('protein_g',1)/3)) for p in people)/len(people)*100
        recipe_ingredients = {item['id'] for item in ingredients} | {item['name'] for item in ingredients}
        dislike_count = sum(len(dislikes & recipe_ingredients) for dislikes in disliked_ingredients_by_member)
        if recipe['spicy']:
            dislike_count += spicy_dislikes
        pref = max(0, 100 - 20 * dislike_count)
        if req.get('desired_menu'):
            pref = min(100, pref + 20) if req['desired_menu'] in recipe['name'] else max(0, pref - 20)
        remembered = candidate_memory(memory, nutrition, [i['name'] for i in ingredients], recipe_id=recipe['id'], people=people)
        recent=remembered['recent_meals_7d']
        personal_score, applied, ignored = score_personalization(db, req['household_id'], people, recipe, ingredients, today, preference_state)
        recurring = any(signal.get('inference') == 'weekly_repeat' for signal in applied)
        variety=100 if not recent or recurring else 30
        imminent=any(x['priority']>0 for x in usage)
        weights=(.30,.15,.25,.10,.08,.07,.05) if imminent else (.15,.15,.30,.15,.10,.10,.05)
        balance=protein; primary=protein; secondary=protein; feasibility=max(0,100-missing/10)
        score=round(sum(a*b for a,b in zip(weights,(inv,balance,primary,secondary,pref,feasibility,variety))),4)
        feedback_score, feedback_evidence, cooking_guidance = recipe_effect(feedback_facts, recipe['id'])
        # Taste is already included by the current-fact weekly policy. Keep
        # seasoning/difficulty guidance without counting the same rating twice.
        score = round(score + personal_score + remembered['weekly_fit_score'] + focus_score(nutrition, req.get('nutrition_focus', [])), 4)
        official_used=any(q.get('nutrition_source') in ('official_imported','catalog_published') for q in qualities)
        candidates.append({'recipe_id':recipe['id'],'name':recipe['name'],'cook_time_minutes':recipe['cook_time_minutes'],'nutrition_per_serving':nutrition,'nutrition_confidence':'official imported (explicit mapping)' if official_used else '데모 추정치','inventory_usage':usage,'scores':{'inventory':round(inv,2),'nutrition_balance':round(balance,2),'primary_strategy':round(primary,2),'secondary_strategy':round(secondary,2),'preference':pref,'feasibility':round(feasibility,2),'variety':variety,'total':score},'purchase_missing_g':round(missing,2),'adjustments':[{'member_id':p['id'],'servings':1,'sauce':'기본 분량','topping':'기본 구성','nutrition':nutrition,'remaining_targets':remaining[p['id']]} for p in people]})
        candidates[-1].update({'personalization_score':personal_score, 'applied_preference_signals':applied, 'ignored_preference_signals':ignored, 'explanation_facts':{'personalization_score':personal_score, 'preference_signals':applied}, 'recommendation_reason_codes':['PERSONALIZED'] if applied else []})
        quality_status='demo_data' if any(q['source_type']=='demo' or q['nutrition_source']=='demo' for q in qualities) else 'confirmation_required' if warnings else 'verified'
        candidates[-1].update({'data_quality':quality_status,'warnings':sorted(set(warnings)),'requires_confirmation':bool(warnings)})
        candidates[-1]['cooking_guidance'] = cooking_guidance
        candidates[-1]['required_ingredients_verified'] = True
        candidates[-1]['ranking_facts'] = {'disliked_matches': dislike_count, **remembered,
            'history_known': bool(memory['recent_recipe_counts']),
            'storage_age_days': max((storage_priority(x,date.fromisoformat(today))['ranking_days']
                for x in inventory if any(i['id']==x['ingredient_id'] for i in ingredients)), default=0)}
        candidates[-1]['ranking_facts'].update(learned_preference_score=personal_score, recurring_weekly=recurring)
        if combination_support is not None: candidates[-1]['combination_support']=combination_support
    if model_ranking:
        # Model ranking receives every eligible DB candidate up to the explicit
        # wire budget. Never use the legacy weighted score as a hidden shortlist.
        candidates.sort(key=lambda c: c['recipe_id'])
    else:
        candidates.sort(key=lambda c:(-c['scores']['total'],-sum(x['needed_g'] for x in c['inventory_usage'] if x['priority']==1),-c['scores']['primary_strategy'],c['purchase_missing_g'],c['cook_time_minutes'],c['recipe_id']))
    for candidate in candidates:
        for adjustment in candidate['adjustments']:
            adjustment['meal_target_estimate']={n:round(v/3,2) for n,v in adjustment['remaining_targets'].items()}
    snapshot = {'request':req,'as_of':today,'participants':people,'inventory':inventory,'recipes':[dict(r) for r in db.execute('SELECT * FROM recipes ORDER BY id')], 'recipe_ingredients':[dict(r) for r in db.execute('SELECT * FROM recipe_ingredients ORDER BY recipe_id,ingredient_id')], 'nutrition':[dict(r) for r in db.execute('SELECT * FROM ingredient_nutrition ORDER BY ingredient_id')], 'storage_guidelines':[dict(r) for r in db.execute('SELECT * FROM ingredient_storage_guidelines ORDER BY ingredient_id,guideline,unopened_days,opened_days,frozen_days,recommended_storage')], 'remaining':remaining, 'excluded':excluded, 'scores':[(c['recipe_id'],c['scores'],c['personalization_score']) for c in candidates]}
    snapshot['ingredients']=[dict(r) for r in db.execute('SELECT * FROM ingredients ORDER BY id')]
    snapshot['preference_policy'] = PREFERENCE_POLICY
    if feedback_facts:
        snapshot['meal_feedback'] = feedback_facts
        snapshot['feedback_policy'] = FEEDBACK_POLICY
    snapshot['allergen_tags']=[dict(r) for r in db.execute('SELECT * FROM ingredient_allergen_tags ORDER BY ingredient_id,allergen_code')]
    snapshot['allergen_aliases']=[dict(r) for r in db.execute('SELECT * FROM allergen_aliases ORDER BY alias')]
    fingerprint=hashlib.sha256(json.dumps(snapshot,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()
    catalog_count=sum(1 for c in candidates for q in c.get('inventory_usage', []) if q.get('nutrition_source')=='catalog_published')
    provenance=('approved published public catalog and explicit ingredient links' if catalog_count else
                'published official nutrition is available only through explicit approved mappings' if nutrition_release_id else
                'demo/local nutrition; not official data')
    validated_constraint_codes=[]
    for raw_ingredient in req.get('excluded_ingredients',[]):
        if not isinstance(raw_ingredient,str): continue
        row=db.execute('SELECT id FROM ingredients WHERE name=? AND active=TRUE',(raw_ingredient,)).fetchone()
        if row: validated_constraint_codes.append(f'exclude_ingredient:ingredient_{row[0]}')
    if candidates: validated_constraint_codes.append('nutrition:locally_validated')
    result={'rules_version':RULES_VERSION,'prompt_version':PROMPT_VERSION,'db_version':db.execute("SELECT value FROM metadata WHERE key='db_version'").fetchone()[0], 'input_snapshot_hash':fingerprint, 'participant_ids':ids,'profile_snapshot':people,'inventory_snapshot':inventory,'recommendations':candidates[:3],'excluded':excluded,'as_of':today,'nutrition_data_release_id':nutrition_release_id,'allergen_reference_version_id':allergen_reference_version_id,'data_provenance_summary':provenance,'validated_constraint_codes':sorted(set(validated_constraint_codes))}
    result.update({'status':'recommendations_available' if candidates else 'no_safe_recommendation', 'data_quality':'demo_data' if any(c['data_quality']=='demo_data' for c in candidates[:3]) else 'confirmation_required' if not candidates or any(c['requires_confirmation'] for c in candidates[:3]) else 'verified', 'requires_confirmation':not candidates or any(c['requires_confirmation'] for c in candidates[:3]), 'warnings':sorted({w for c in candidates[:3] for w in c['warnings']}), 'excluded_candidates':excluded})
    result['_catalog_context'] = initial_catalog
    result['weekly_memory'] = memory
    result['weekly_nutrition_directions'] = memory['directions']
    if model_ranking:
        result['recommendations'] = candidates
        result['candidate_pool_count'] = len(candidates)
        result['ranking_source'] = 'pending_langchain'
        # Legacy scores remain compatibility facts only; they do not select the
        # model's pool/order. Do not expose the old total as an AI ranking score.
        for candidate in candidates:
            candidate['scores'] = {}
    return persist_recommendation(db, req, result) if persist else result


def persist_recommendation(db, req, result):
    """Publish only the final AI-chain outcome, atomically with visible candidates."""
    result = dict(result)
    if result.get('status') == 'recommendations_available':
        pointer = db.execute('SELECT nutrition_release_id,allergen_reference_version_id FROM data_release_pointers WHERE id=1').fetchone()
        changed = result.get('_catalog_context') != catalog_context(db)
        if '_recipe_catalog_context' in result:
            from .catalog_recommendations import recipe_context
            changed = changed or result['_recipe_catalog_context'] != recipe_context(db)
        changed = changed or (pointer is not None and (
            result.get('nutrition_data_release_id') != pointer['nutrition_release_id'] or
            result.get('allergen_reference_version_id') != pointer['allergen_reference_version_id']))
        if changed:
            result.update(status='stale_unvalidated', recommendations=[], requires_confirmation=True)
            result.setdefault('warnings', []).append('Reference release changed before saving; request a new recommendation.')
    candidates = result.get('recommendations', []) if result.get('status') == 'recommendations_available' else []
    with db:
        cur=db.execute('INSERT INTO recommendation_requests(household_id,request_json,result_json,nutrition_data_release_id,allergen_reference_version_id) VALUES (?,?,?,?,?)',(req['household_id'],json.dumps(req,ensure_ascii=False),'',result.get('nutrition_data_release_id'),result.get('allergen_reference_version_id')))
        result['request_id']=cur.lastrowid
        stored = dict(result)
        # Derived private memory is rebuilt from current records, never retained
        # as another durable copy in recommendation snapshots.
        stored.pop('weekly_memory', None)
        result.pop('_catalog_context', None)
        result.pop('_recipe_catalog_context', None)
        db.execute('UPDATE recommendation_requests SET result_json=? WHERE id=?',(json.dumps(stored,ensure_ascii=False),cur.lastrowid))
        # Catalog IDs are not private recipe FKs. Preserve catalog candidates
        # with their release in result_json; never invent an internal recipe ID.
        internal = [(i,c) for i,c in enumerate(candidates,1) if c.get('recipe_id') is not None]
        db.executemany('INSERT INTO recommendation_candidates VALUES (?,?,?,?)',[(cur.lastrowid,c['recipe_id'],i,json.dumps(c,ensure_ascii=False)) for i,c in internal])
        db.executemany("INSERT INTO recommendation_feedback(recommendation_request_id,candidate_recipe_id,action) VALUES (?,?,'shown')", [(cur.lastrowid,c['recipe_id']) for _,c in internal])
    return result
