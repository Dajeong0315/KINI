"""Confirmed public-food/portion comparison. No AI transmission or DB writes."""
import json
import secrets

from .family_meals import context_for_request,known_food_conflict,NUTRIENTS,number
from .recommendation_repository import members
from .substitution_discovery import fingerprint,cache_json,validate_participants,workflow_catalog
from .substitution_search import PublicEvidenceCache,recipe_support
from .public_catalog import service
from .recipe_combinations import core_combination,canonical,CombinationIndex


def scope(obj,context):
    return fingerprint([obj.household_id,sorted(obj.participant_ids),obj.recipe_id,obj.catalog_recipe_id,
        obj.cooking_session_id,context['wire'],context['provenance']])


def issue(cache,obj,context,candidate):
    token=secrets.token_hex(32)
    # Approved public terms/evidence only; private facts are represented by a
    # hash bound to this household, selection and current meal, never stored.
    value={'scope':scope(obj,context),'candidate':candidate,'goal':obj.goal}
    try:cache.set('kini:v1:preview:'+token,json.dumps(value,ensure_ascii=False).encode(),300)
    except Exception:return None
    return token


def per_100g(food):
    basis=number(food['basis_amount'])
    from .lg_kini_repository import enabled
    keys=(*NUTRIENTS,'fiber_g') if enabled() else NUTRIENTS
    return {n:round(value*100/basis,4) if basis and food['basis_unit']=='g' and
        (value:=number(food['nutrients'].get(n))) is not None else None for n in keys}


def preview(db,obj,cache=None):
    validate_participants(db,obj)
    cache=cache if cache is not None else PublicEvidenceCache()
    catalog=workflow_catalog(service(),cache)
    context=context_for_request(db,obj,catalog=catalog)
    stored=cache_json(cache,'kini:v1:preview:'+obj.proposal_token)
    if not stored or stored.get('scope')!=scope(obj,context):
        raise ValueError('대체 후보가 만료되었거나 가족·메뉴가 변경됐습니다. 다시 검색해 주세요.')
    candidate=stored['candidate'];support=candidate['combination_support']
    if support.get('evidence_type')=='external_recipe_excerpts':
        core=core_combination(context,source_term=candidate['source_term'],target_term=candidate['target_term'])
        target=canonical(candidate['target_term'])
        anchor=next((n for n in core['matched_ingredients'] if n!=target),None)
        refs=[{'url':r.get('url'),'title':r.get('recipe_name',''),'snippet':r.get('excerpt','')} for r in support['references']]
        support=recipe_support(refs,core['dish_family'],target,anchor) if anchor else {'supported':False}
    else:
        support=CombinationIndex(db).check(context,source_term=candidate['source_term'],target_term=candidate['target_term'])
    if not support['supported']:raise ValueError('반복 레시피 근거를 다시 확인할 수 없습니다. 다시 검색해 주세요.')
    query=obj.source_food_query or candidate['source_term']
    original=catalog.food_matches(db,query) if hasattr(catalog,'food_matches') else []
    targets=[]
    for match in candidate['catalog_matches']:
        item=catalog.read(db,'mfds_nutrition','food',match['food_id']).item
        if item['release_id']==match['release_id']:
            targets.append({'food_id':item['external_id'],'name':item['name'],'release_id':item['release_id']})
    if not obj.confirmed:
        return {'status':'food_selection_required','source_term':candidate['source_term'],'target_term':candidate['target_term'],
            'source_options':original,'target_options':targets,
            'message':'실제 사용한 식품·제품과 개인 1회 사용량(g)을 확인해 선택하세요. 검색어는 DB 조회에만 사용합니다.'}
    if (obj.source_food_id not in {m['food_id'] for m in original} or
        obj.target_food_id not in {m['food_id'] for m in targets} or
        obj.source_quantity_g is None or obj.target_quantity_g is None):
        raise ValueError('실제 식품 두 개와 개인 사용량을 모두 확인해 주세요.')
    foods=[catalog.read(db,'mfds_nutrition','food',fid).item for fid in (obj.source_food_id,obj.target_food_id)]
    facts=[per_100g(food) for food in foods]
    portions=[{n:round(v*q/100,4) if v is not None else None for n,v in row.items()}
        for row,q in zip(facts,(obj.source_quantity_g,obj.target_quantity_g))]
    delta={n:round(portions[1][n]-portions[0][n],4) if portions[0][n] is not None and portions[1][n] is not None else None for n in facts[0]}
    baseline_verified=any(e.get('public_title')==foods[0]['name'] and
        e.get('grams_per_serving') is not None and abs(e['grams_per_serving']-obj.source_quantity_g)<1e-6
        for e in context.get('ingredients',[]))
    baseline=dict(context['wire']['nutrition_per_serving'])
    if 'fiber_g' in delta: baseline['fiber_g']=context.get('fiber_per_serving')
    after={n:round(v+delta[n],4) if baseline_verified and v is not None and delta[n] is not None and v+delta[n]>=0 else None
        for n,v in baseline.items()}
    people=members(db,obj.household_id,obj.participant_ids);checks=[]
    for person in people:
        tags={'allergen_label_confirmation_required'}
        blocked=known_food_conflict(db,person,[foods[1]['name'],candidate['target_term']])
        if blocked:tags.add('ingredient_constraint_conflict')
        if known_food_conflict(db,person,[context['wire']['ingredients_text']]):tags.add('base_meal_allergen_or_exclusion_conflict');blocked=True
        for c in person['constraints']:
            if c['kind']=='meal_sodium_max_mg':
                limit=number(c['value'])
                if not limit or after['sodium_mg'] is None:tags.add('sodium_limit_check_pending')
                elif after['sodium_mg']>limit:tags.add('sodium_limit_exceeded');blocked=True
            elif c['kind']!='excluded_ingredient':tags.add('unsupported_constraint_review_required')
        checks.append({'member_id':person['id'],'known_conflict':blocked,'tags':sorted(tags)})
    goal=stored['goal'];direction={'higher_protein':('protein_g',1),'lower_carbohydrate':('carbohydrate_g',-1),'lower_sodium':('sodium_mg',-1)}
    goal_met=None
    if goal in direction:
        nutrient,sign=direction[goal]
        if delta[nutrient] is not None:goal_met=delta[nutrient]*sign>0
    return {'status':'substitution_preview','source_food':{'name':foods[0]['name'],'quantity_g':obj.source_quantity_g},
        'target_food':{'name':foods[1]['name'],'quantity_g':obj.target_quantity_g},
        'nutrition_per_100g_before':facts[0],'nutrition_per_100g_after':facts[1],
        'selected_portion_before':portions[0],'selected_portion_after':portions[1],
        'nutrition_change':delta,'meal_nutrition_after':after,'participant_checks':checks,
        'goal':goal,'goal_direction_met':goal_met,'nutrition_equivalence':'not_verified',
        'tags':[] if baseline_verified else ['meal_portion_baseline_pending'],
        'can_auto_apply':False,'requires_confirmation':True,
        'message':'선택한 DB 식품과 개인 사용량으로 다시 계산했습니다. 확인되지 않은 영양값은 비워 두며 조리안·재고·섭취 기록은 변경하지 않습니다.'}
