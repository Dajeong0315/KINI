"""AI culinary drafts are proposals; food identities and nutrition stay local."""
from copy import deepcopy
import os
import re
from pydantic import Field
from typing import Annotated
from .ai.private_ranking import StrictModel
from .lg_kini_repository import obj, WEEK_NUTRIENTS
from .pre_cooking_preparation import complete_nutrition


class AdaptationLine(StrictModel):
    source_index: int | None = Field(ge=0, le=99)
    food_code: str = Field(pattern=r'^food_[1-9][0-9]*$')
    quantity_g: float = Field(gt=0, le=1000000, allow_inf_nan=False)
    preparation: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=500)


class Adaptation(StrictModel):
    role_compatible: bool
    method_compatible: bool
    compatibility_reason: str = Field(min_length=1, max_length=500)
    servings: float = Field(gt=0, le=80, allow_inf_nan=False)
    cook_time_minutes: int = Field(gt=0, le=600)
    ingredients: list[AdaptationLine] = Field(min_length=1, max_length=100)
    steps: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(min_length=1, max_length=60)
    texture_change: str = Field(min_length=1, max_length=500)


class AdaptationUnavailable(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def database_proof(ctx, source_id, item):
    """An active official DB recipe is already culinary evidence, not a web lead."""
    from .pre_cooking_substitutions import policy_version, fingerprint, retained_core, recipe_role
    from .lg_kini_recommendations import reference
    from .recipe_combinations import family, canonical
    recipe = item['variant']
    # The official MFDS importer uses numeric recipe external IDs. Other
    # sources use their own reviewed citation contracts, without promotion.
    menu_alternative=bool(item.get('menu_alternative'))
    if recipe.get('_ai_adaptation') or recipe.get('_adaptation_draft'):
        return None
    if menu_alternative:
        if (reference(recipe)['source']!='10000recipe' or recipe.get('servings_status')!='source_confirmed' or
            '땅콩' not in next((i['name'] for i in ctx['recipe']['ingredients'] if i['ingredient_id']==source_id),'') or
            '볶음우동' not in ctx['recipe']['name'] or '볶음우동' not in recipe['name'] or
            not {i['ingredient_id'] for i in ctx['recipe']['ingredients'] if '우동면' in i['name']} <=
                {i['ingredient_id'] for i in recipe['ingredients']}):return None
    elif not str(recipe.get('external_id','')).isdigit() or reference(recipe)['source'] != 'mfds_recipe':return None
    if not recipe.get('steps'):
        return None
    original = next((r for r in ctx['recipes'] if r['id']==recipe['id']),None)
    if original is None or reference(original)!=reference(recipe):return None
    if family(recipe['name']) != family(ctx['recipe']['name']):return None
    if source_id in {i['ingredient_id'] for i in recipe['ingredients']}:return None
    if item['target_id'] not in {i['ingredient_id'] for i in recipe['ingredients']}:return None
    if not retained_core(ctx,source_id) <= {canonical(i['name']) for i in recipe['ingredients']}:return None
    a=recipe_role(ctx['ingredients'][source_id],ctx['recipe'])
    b=recipe_role(ctx['ingredients'][item['target_id']],recipe)
    if not menu_alternative and a!='unknown' and b!='unknown' and a!=b:return None
    return {'policy':policy_version(),'assessment_origin':'published_database',
        'menu_alternative':menu_alternative,
        'application_basis':'verified_database_alternative','sources':[],
        'database_reference':reference(original),'database_digest':fingerprint(original),
        'assessment':{'role_compatible':True,'method_compatible':True,'texture_similarity':'unknown',
            'comparison':'공개 DB의 같은 요리 유형·핵심 재료·조리 순서 근거이며 동일 식감·영양 동등성 주장은 아닙니다.','claims':[]},
        'portion_method_evidence':{'type':'published_recipe','recipe_ref':reference(original),
            'ingredients':recipe['ingredients'],'steps':recipe['steps']}}


def verify_proof(ctx, source_id, item, proof):
    from .pre_cooking_substitutions import verify_evidence, fingerprint, policy_version
    if proof.get('application_basis')!='verified_database_alternative':
        return verify_evidence(ctx,source_id,item,{'sources':proof['sources']},proof['assessment'])
    raw=next((r for r in ctx['recipes'] if r['id']==proof['database_reference']['id']),None)
    if raw is None or fingerprint(raw)!=proof['database_digest'] or proof['policy']!=policy_version():
        raise AdaptationUnavailable('recipe_basis_missing','공개 DB 조리 근거가 변경됐어요. 다시 조회해 주세요.')
    checked=database_proof(ctx,source_id,{**item,'variant':raw})
    if checked is None:raise AdaptationUnavailable('recipe_basis_missing','공개 DB 조리 근거를 확인할 수 없어요.')
    if item['variant'].get('_ai_adaptation'):
        from .external_recipe_reviews import recipe_reference
        checked['portion_method_evidence']={'type':'ai_recipe_adaptation','recipe_ref':recipe_reference(item['variant']),
            'ingredients':item['variant']['ingredients'],'steps':item['variant']['steps']}
    return checked


def generate(repo, ctx, source_id, item, proof, cache, inspector, planner):
    """Reuse a context-bound draft before reserving another paid model call."""
    from .pre_cooking_substitutions import fingerprint, validate_final
    from .substitution_discovery import cache_json
    from .family_meals import inspect_payload
    key='kini:v1:pre-cooking:adapted:'+fingerprint([ctx['scope'],source_id,item,ctx.get('food_choices',{})])
    cached=cache_json(cache,key)
    if cached:
        generated=cached['item']
        checked=verify_proof(ctx,source_id,generated,cached['proof'])
        validate_final(repo,ctx,generated['variant'])
        return generated,checked
    payload,mapping=payload_for(repo,ctx,source_id,item,proof)
    inspect_payload(payload,inspector)
    try:
        raw,_=planner.adapt_recipe(deepcopy(payload))
    except Exception as exc:
        code=getattr(exc,'code','ai_unavailable')
        allowed={'ai_timeout','ai_connection_error','ai_output_invalid','ai_output_incomplete','verification_budget_exhausted'}
        raise AdaptationUnavailable(code if code in allowed else 'ai_unavailable',
            'AI 조리 조정을 완료하지 못했어요. 잠시 후 다시 확인해 주세요.') from None
    generated=materialize(repo,ctx,source_id,item,proof,raw,mapping)
    checked=verify_proof(ctx,source_id,generated,proof)
    checked['portion_method_evidence']['type']='ai_recipe_adaptation'
    import json
    cache.set(key,json.dumps({'item':generated,'proof':checked},ensure_ascii=False).encode(),300)
    return generated,checked


def prepare_inspection(repo,ctx,source_id,item,proof,inspector):
    """Inspect at most two uncached frames; the model runs in a later request.

    inspect_payload retains its complete deterministic check and exact frame
    approval cache. A checkpoint is never approval or permission to call AI.
    """
    from .family_meals import inspect_payload
    from .ai.private_ranking import InspectionUnavailable
    payload,_=payload_for(repo,ctx,source_id,item,proof)
    from .substitution_search import PublicEvidenceCache
    public_cache=PublicEvidenceCache()
    try:
        public_cache.set('kini:v1:public:privacy-cache-ready',b'{"cache_ready":true}',10)
        if public_cache.get('kini:v1:public:privacy-cache-ready')!=b'{"cache_ready":true}':
            raise ValueError()
    except Exception:
        raise AdaptationUnavailable('privacy_cache_unavailable',
            '개인정보 검사 결과 캐시를 사용할 수 없어요. 연결 설정을 확인해 주세요.') from None
    class Window:
        model=getattr(inspector,'model',type(inspector).__name__)
        count=0
        checkpoint=False
        def inspect(self,frame):
            if self.count>=2:
                self.checkpoint=True
                raise RuntimeError('public_inspection_checkpoint')
            self.count+=1
            return inspector.inspect(frame)
    window=Window()
    try:inspect_payload(payload,window)
    except InspectionUnavailable:
        if window.checkpoint:return False
        raise
    return True


def compound_ingredient(row):
    details = obj(row.get('details'))
    return bool(details.get('compound') or details.get('component_ingredient_ids')
                or details.get('reviewed_product_composition') or re.search(
                    r'소스|육수|드레싱|카레|장국|시판|가공|혼합|간장|된장|고추장|굴소스|어묵|맛살|햄|치즈|마가린|양념|통조림|고추참치',
                    row['name'].replace(' ', '')))


def check_composition(repo, ctx, recipe, *, original=False):
    """Unknown compound labels cannot establish absence of a family restriction.

    Missing composition on a user-selected original is advisory. An AI
    substitution still needs verified evidence. Always inspect known components.
    Optional components contract is server catalog data, never model/client data.
    It describes the actual product, including nested sauces and broth.
    """
    from .family_meals import known_food_conflict
    catalog = {**ctx['ingredients'],**recipe.get('_nutrition_overrides',{})}
    active = bool(ctx['recommendation']['conditions'].get('excluded_ingredients')) or any(p['allergies'] or p['constraints'] for p in ctx['people'])
    demo_allow_unknown = os.getenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION') == '1'
    def visit(row, trail):
        if row['id'] in trail:
            if demo_allow_unknown: return
            raise AdaptationUnavailable('composition_unknown', '복합 재료의 성분 연결을 확인해 주세요.')
        details = obj(row.get('details'))
        from .reviewed_food_references import verify_snapshot
        verify_snapshot(row)
        label=details.get('reviewed_product_composition')
        if label is not None:
            text=[*label['ingredients'],*label['declared_allergens'],*label['may_contain']]
            if any(known_food_conflict(repo.db,p,text) for p in ctx['people']):
                raise AdaptationUnavailable('family_condition_conflict',label['product_name']+'의 성분·혼입 표시가 가족 제한과 충돌해요.')
            from .allergen_terms import positive_match
            if any(positive_match(t,[v.replace(' ','').casefold() for v in text]) for t in ctx['recommendation']['conditions'].get('excluded_ingredients',[])):
                raise AdaptationUnavailable('family_condition_conflict','선택 제품에 제외한 성분·혼입 표시가 있어요.')
            if label['status']!='complete' or label['unresolved_components']:
                if demo_allow_unknown: return
                raise AdaptationUnavailable('composition_unknown',label['product_name']+'의 '+', '.join(label['unresolved_components'])+' 확인이 필요해요.')
            return
        from .allergen_terms import positive_match
        if any(positive_match(t,[row['name'].replace(' ','').casefold()]) for t in ctx['recommendation']['conditions'].get('excluded_ingredients', [])):
            raise AdaptationUnavailable('family_condition_conflict','복합 재료에 제외한 성분이 남아 있어요.')
        if any(known_food_conflict(repo.db, p, [row['name']]) for p in ctx['people']):
            raise AdaptationUnavailable('family_condition_conflict', '최종 재료에 가족의 제한 성분이 남아 있어요.')
        if not active or not compound_ingredient(row): return
        ids = details.get('component_ingredient_ids')
        if details.get('composition_status') != 'verified' or not isinstance(ids, list) or not ids or not details.get('composition_source'):
            if not (original or demo_allow_unknown):
                raise AdaptationUnavailable('composition_unknown', row['name'] + '의 제품·전체 성분표 확인이 필요해요.')
        if not isinstance(ids, list): return
        # A focused original lookup may omit ingredients of a nested sauce.
        missing = [iid for iid in ids if iid not in catalog]
        if missing and original:
            catalog.update(repo.ingredients(include_images=False, ids=missing))
        for iid in ids:
            if iid not in catalog:
                if demo_allow_unknown: continue
                raise AdaptationUnavailable('composition_unknown', row['name'] + '의 성분 연결이 부족해요.')
            visit(catalog[iid], trail | {row['id']})
    for line in recipe['ingredients']:
        row = catalog.get(line.get('ingredient_id'))
        if row is None: raise AdaptationUnavailable('nutrition_mapping_missing', '실제 식품 연결이 부족해요.')
        visit(row, set())


def payload_for(repo, ctx, source_id, item, proof):
    """Use the existing typed public privacy envelope; no household fields."""
    from .pre_cooking_substitutions import public_payload
    recipe = ctx['recipe']
    catalog = {**ctx['ingredients'], **recipe.get('_nutrition_overrides',{})}
    target = catalog[item['target_id']]
    rows = [catalog.get(i.get('ingredient_id')) for i in recipe['ingredients']]
    if any(r is None for r in rows):
        raise AdaptationUnavailable('nutrition_mapping_missing', '원본 재료의 식품 연결이 부족해요.')
    # The draft may use only original foods and the selected replacement. A
    # model cannot add a new sauce, omit an allergen silently or choose a form
    # unrelated to the linked catalog food.
    # Foods explicitly present in published instructions may be absent from a
    # scraped ingredient list (e.g. soup water). They are allowed additions,
    # with model-proposed grams and an explanation, never hidden ingredients.
    instructions = ' '.join(recipe['steps'])
    extras = [r for r in ctx['ingredients'].values() if r['id'] not in {i['ingredient_id'] for i in recipe['ingredients']} and re.search(
        r'(?<![가-힣A-Za-z])'+re.escape(r['name'])+r'(?=에|을|를|과|와|[\s,0-9]|$)', instructions)]
    foods = list({r['id']:r for r in [*rows, target, *extras]}.values())
    from .pre_cooking_preparation import food_options
    from . import reviewed_food_references as references
    questions=[]
    selected_codes=references.validate_choices(ctx.get('food_choices'))
    allowed_ids={r['id'] for r in foods if r['id']!=source_id}
    if set(selected_codes)-allowed_ids:raise ValueError('현재 조리 재료의 식품 종류·제품을 선택해 주세요.')
    for index,row in enumerate(foods):
        if row['id']==source_id:continue
        choices=references.options(row)
        if not choices:continue
        code=selected_codes.get(row['id']) or obj(row.get('details')).get('selected_food_reference')
        if code is None:
            questions.append(references.question(row,choices));continue
        foods[index]=references.selected(row,code)
        check_composition(repo,ctx,{'ingredients':[{'ingredient_id':row['id']}],
            '_nutrition_overrides':{row['id']:foods[index]}})
    if questions:raise references.FoodIdentityRequired(questions)
    for index, row in enumerate(foods):
        if complete_nutrition(row) or row['id']==source_id:continue
        try:options=food_options(repo,row)
        except ValueError:options=[]
        # One exact DB option can define a proposed target/extra food form.
        # Ambiguous products/species remain a short, item-specific question.
        if len(options)!=1:continue
        option=options[0]
        if option.get('identity_confirmation_required') and row['id'] not in {target['id'],*(r['id'] for r in extras)}:continue
        foods[index]={**row,'nutrition':{**option['nutrition'],'basis_amount':option['basis_amount'],'basis_unit':option['basis_unit'],'기준형태':option['name']},
            '_food_reference':{k:option[k] for k in ('food_id','release_id','name','source')}}
    mapping = {f'food_{n}':r for n,r in enumerate(foods, 1)}
    payload = public_payload(ctx, source_id, [item])
    payload['ingredients'] = [f"line_{n}: {i['name']}; {i.get('quantity_g')} g; source servings {recipe.get('servings')}; planned recipe servings {ctx['servings']}" for n,i in enumerate(recipe['ingredients'])]
    payload.update(target_term=item['target_name'], alternative_recipe={
        'recipe_title': item['variant']['name'],
        'ingredients':[f"{code}: {r['name']} | DB form: {obj(r['nutrition']).get('기준형태',r['name'])}" for code,r in mapping.items()],
        'steps':item['variant']['steps']},
        sources=[{'source_code':f'source_{n}','title':s['title'],'snippet':s['snippet']} for n,s in enumerate(proof['sources'][:3],1)])
    product_sources=[]
    for row in mapping.values():
        reference=row.get('_food_reference',{})
        usage=reference.get('usage')
        if usage:
            product_sources.append({'title':reference['name'],'snippet':'제조사 사용법 요약(농축 제품 기준): '+usage['instructions']})
    if product_sources:
        sources=(product_sources+[{'title':s['title'],'snippet':s['snippet']} for s in proof['sources']])[:3]
        payload['sources']=[{'source_code':f'source_{n}',**s} for n,s in enumerate(sources,1)]
    return payload, mapping


def materialize(repo, ctx, source_id, item, proof, raw, mapping):
    from .pre_cooking_substitutions import fingerprint, validate_final
    draft = Adaptation.model_validate(raw)
    if not draft.role_compatible or not draft.method_compatible:
        raise AdaptationUnavailable('recipe_basis_missing','대체 식품의 요리 역할·조리 방법을 뒷받침하는 근거가 부족해요.')
    original = ctx['recipe']
    if sorted(i.source_index for i in draft.ingredients if i.source_index is not None) != list(range(len(original['ingredients']))):
        raise AdaptationUnavailable('recipe_basis_missing', '빠짐없는 전체 재료가 필요해요.')
    if draft.servings != ctx['servings']:
        raise AdaptationUnavailable('recipe_basis_missing', '조리할 인분에 맞춘 분량·조리법이 필요해요.')
    lines = []
    overrides = {k:v for k,v in original.get('_nutrition_overrides',{}).items() if k!=source_id}
    for value in sorted(draft.ingredients, key=lambda i:i.source_index if i.source_index is not None else 100):
        food = mapping.get(value.food_code)
        if value.source_index is None:
            if not food or food['id'] in {i['ingredient_id'] for i in original['ingredients']} | {item['target_id']}:
                raise AdaptationUnavailable('recipe_basis_missing', '추가 재료의 원본 조리법 근거를 확인해 주세요.')
            old = {'ingredient_id':food['id'], 'name':food['name'], 'quantity_g':None}
        else:
            old = original['ingredients'][value.source_index]
        expected = item['target_id'] if old['ingredient_id']==source_id else old['ingredient_id']
        if not food or food['id'] != expected:
            raise AdaptationUnavailable('recipe_basis_missing', '대체와 무관한 재료 변경은 적용할 수 없어요.')
        if not complete_nutrition(food):
            raise AdaptationUnavailable('nutrition_mapping_missing', food['name'] + '의 실제 형태에 맞는 영양 DB 연결이 필요해요.')
        if food.get('_food_reference'):
            overrides[food['id']]=food
        source_scale = ctx['servings']/original['servings'] if original.get('servings') else None
        original_g = old.get('quantity_g')
        from .pre_cooking_preparation import label_key
        product_form_changed = bool(food.get('_food_reference',{}).get('reference_code')) and label_key(old['name'])!=label_key(food['name'])
        unchanged = not product_form_changed and expected == old['ingredient_id'] and original_g is not None and source_scale is not None and abs(value.quantity_g-original_g*source_scale)<1e-8
        lines.append({**old, 'ingredient_id':food['id'], 'name':food['name'],
            'quantity_g':value.quantity_g, 'quantity':value.quantity_g,'unit':'g',
            'mapping_status':'catalog_linked', 'quantity_status':'published' if unchanged else 'ai_proposed',
            'quantity_basis':'original_recipe' if unchanged else 'ai_adjustment',
            'preparation':value.preparation, 'change_reason':value.reason,
            'original_text':food['name'], 'declared_name':food['name'],
            'original_name':old['name'], 'original_quantity_g':old.get('quantity_g'),
            'nutrition_reference':{**({'name':food['name'], 'food_form':obj(food['nutrition']).get('기준형태',food['name']), 'source':obj(food.get('details')).get('source','ingredient_catalog'),
                'release_id':obj(food.get('details')).get('release_id'), 'food_id':obj(food.get('details')).get('external_id',food['id'])}),**food.get('_food_reference',{})}})
    recipe = deepcopy(original)
    recipe.update(id='adaptation:'+fingerprint([original['id'],original.get('version'),draft.model_dump(),[(i['ingredient_id'],i['quantity_g']) for i in lines]]), name=original['name']+' ('+item['target_name']+' 대체)',
        ingredients=lines, ingredients_text=', '.join(i['name'] for i in lines), steps=draft.steps,
        servings=draft.servings, servings_status='ai_proposed' if not original.get('servings') or original.get('servings_status') in {'estimated','needs_review'} else original.get('servings_status'),
        cook_time_minutes=draft.cook_time_minutes, _preparation_pending=False,
        _ai_adaptation={'texture_change':draft.texture_change,'steps_basis':'ai_adjustment',
            'compatibility_reason':draft.compatibility_reason,
            'sources':proof['sources'],'database_reference':proof.get('database_reference'),'original_steps':original['steps'],
            'servings_basis':'ai_estimate' if original.get('servings_status') in {'estimated','needs_review'} or not original.get('servings') else 'original_recipe',
            'source_servings_status':original.get('servings_status'),'cook_time_basis':'ai_estimate',
            'source_unquantified_foods':[r['name'] for r in mapping.values() if r['id'] not in {i['ingredient_id'] for i in original['ingredients']} | {item['target_id']}],
            'limits':'식품 DB 기반 추정치이며 조리 손실·제품별 차이는 반영하지 않습니다.'})
    # A replaced food must not inherit the original food's nutrition override.
    recipe['_nutrition_overrides'] = overrides
    from .family_meals import known_food_conflict
    if any(known_food_conflict(repo.db,p,recipe['steps']) for p in ctx['people']):
        raise AdaptationUnavailable('family_condition_conflict','변경 조리법에 제한 성분이 남아 있어요.')
    from .allergen_terms import positive_match
    if any(positive_match(t,[s.replace(' ','').casefold() for s in recipe['steps']]) for t in ctx['recommendation']['conditions'].get('excluded_ingredients', [])):
        raise AdaptationUnavailable('family_condition_conflict','조리법에 제외한 성분이 남아 있어요.')
    declared={i['name'] for i in lines}
    # Reject a directly named mass larger than the entire measured ingredient.
    # Smaller split additions and natural-language doneness stay model proposals;
    # this guard never equates volume units with grams or infers product density.
    for name in declared:
        total=sum(i['quantity_g'] for i in lines if i['name']==name)
        for amount,unit in re.findall(r'(?<![가-힣A-Za-z])'+re.escape(name)+r'\s*(\d+(?:\.\d+)?)\s*(kg|g)(?![A-Za-z])',' '.join(recipe['steps'])):
            if float(amount)*(1000 if unit=='kg' else 1)>total+1e-8:
                raise AdaptationUnavailable('recipe_basis_missing',name+'의 조리 단계 분량이 전체 계량량보다 커요. 변경안을 다시 작성해 주세요.')
    for row in ctx['ingredients'].values():
        if row['name'] in declared:continue
        if re.search(r'(?<![가-힣A-Za-z])'+re.escape(row['name'])+r'(?=에|을|를|과|와|[\s,0-9]|$)', ' '.join(recipe['steps'])):
            raise AdaptationUnavailable('recipe_basis_missing',row['name']+'이 조리법에 있지만 전체 재료·분량에 없어요.')
    validate_final(repo, ctx, recipe)
    return {**item,'variant':recipe}


def nutrition_summary(repo, ctx, recipe):
    from .lg_kini_cooking import cooking_nutrition
    catalog = {**ctx['ingredients'], **recipe.get('_nutrition_overrides',{})}
    servings = recipe.get('servings')
    if not servings: return {'per_serving':dict.fromkeys(WEEK_NUTRIENTS),'total':dict.fromkeys(WEEK_NUTRIENTS)}
    lines = [{**i,'quantity_g':i['quantity_g']*ctx['servings']/servings if i.get('quantity_g') is not None else None} for i in recipe['ingredients']]
    values, _ = cooking_nutrition(repo, {'ingredients':lines,'planned_servings':ctx['servings']},ingredient_catalog=catalog)
    return {'per_serving':values,'total':{n:v*ctx['servings'] if v is not None else None for n,v in values.items()}}
