"""Pre-session substitutions, grounded in published recipe portions/instructions.

Shared cache: public evidence and policy hashes only. Selection tokens bind a
hash of private context; profiles, restrictions and user text never cross wire.
AI grams/instructions are explicit proposals. Food identity, composition and
nutrition must be grounded locally before a proposal can start cooking.
"""
from .cooking_storage import insert_cooking
from copy import deepcopy
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

from .ai.pre_cooking_schema import CulinaryEvidence, CulinaryLeads, PublicCulinaryPayload, PublicCulinaryEvidencePayload
from .ai.privacy_gateway import _contains_forbidden
from .family_meals import inspect_payload, known_food_conflict, food_category
from .lg_kini_repository import number, nutrients, obj, WEEK_NUTRIENTS
from .lg_kini_recommendations import reference, stock_for, mentioned_allergies, allergy_key
from .recommendation_context import missing_required, featured_ingredient_evidence
from .recipe_combinations import canonical, family, NON_ANCHORS, core_combination
from .substitution_discovery import cache_json
from .substitution_search import PublicEvidenceCache, SearchUnavailable, approved_recipe_url, DISH_TERMS, term_present
from .culinary_terms import canonical_food

LOG = logging.getLogger(__name__)
META = '_pre_cooking_plan'
TTL = 300  # Existing short-lived confirmation convention; not a safety score.
PEANUT_UDON_MENU_IDS = ('10000recipe:6934543',)


def functional_role(row):
    known = {'protein','vegetable','grain','fruit','seasoning','dairy','sauce','binder'}
    if row.get('category') in known: return row['category']
    name = re.sub(r'\[[^]]*\]', '', row['name']).strip()
    if name.endswith(('젓','액젓','소스')): return 'seasoning'
    if name.endswith(('육수','스톡','브로스')):return 'sauce'
    category = str(row.get('category','')).replace(' ','')
    if category in {'육류','어패류및기타수산물','어패류','패류','갑각류','수산물','어류','난류','두류'}: return 'protein'
    groups={'과일류':'fruit','곡류':'grain','곡류및그제품':'grain','곡류가공품':'grain','서류':'grain',
            '채소류':'vegetable','유지류':'seasoning','장류':'seasoning','조미료류':'seasoning',
            '유류':'dairy','우유및유제품':'dairy','유제품류':'dairy','유제품':'dairy'}
    if category in groups:return groups[category]
    if re.search('우유|두유|요거트|요구르트|크림|치즈|버터',name):return 'dairy'
    group = food_category(name)
    if group != 'unknown': return group
    return 'unknown'


def recipe_role(row,recipe):
    """Conservative contextual hints; never verified culinary facts by themselves."""
    name=row['name'];dish=family(recipe['name'])
    if re.search('우유|두유|음료|크림',name):return 'liquid_sauce'
    if dish=='latte' and (functional_role(row) in {'fruit','grain'} or
            str(row.get('category','')).replace(' ','') in {'견과류','견과류및종실류'}):
        return 'blended_body'
    if name.endswith('면') or name in {'스파게티','파스타'}:return 'finished_noodle'
    if dish=='pancake' and re.search('달걀|계란|밀가루|전분|녹말',name):return 'binder'
    if dish=='dumpling' and re.search('만두피|밀가루',name):return 'dough'
    group=functional_role(row)
    return {'protein':'solid_protein','grain':'staple','dairy':'liquid_sauce',
            'vegetable':'vegetable','fruit':'fruit','seasoning':'seasoning',
            'sauce':'liquid_sauce','binder':'binder'}.get(group,'unknown')


def fingerprint(value):
    # PostgreSQL inventory/public rows may contain native dates and Decimals.
    from datetime import date, datetime
    from decimal import Decimal
    from uuid import UUID
    def encode(item):
        if isinstance(item, (date, datetime)): return item.isoformat()
        if isinstance(item, Decimal): return float(item)
        if isinstance(item, UUID): return str(item)
        # Public PostgreSQL catalog rows may carry bytea provenance digests.
        # Bind the bytes without putting binary values in the external payload.
        if isinstance(item, (bytes, bytearray, memoryview)):
            return {'binary_sha256': hashlib.sha256(bytes(item)).hexdigest()}
        raise TypeError('Unsupported context value')
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), default=encode, allow_nan=False).encode()).hexdigest()


def policy_version():
    directory = Path(__file__).resolve().parent
    files = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (
        Path(__file__), directory/'ai/pre_cooking_schema.py', directory/'ai/langchain_ranker.py',
        directory/'family_meals.py', directory/'ai/runtime_inspector.py',
        directory/'pre_cooking_preparation.py', directory/'recipe_adaptation.py', directory/'reviewed_food_references.py',
        directory.parent/'config/reviewed_food_references.json', directory/'public_recipe_evidence.py',
        directory/'allergen_terms.py',directory/'lg_kini_recommendations.py',
        directory/'culinary_terms.py',directory/'external_recipe_reviews.py',
        directory/'recipe_combinations.py',
        directory.parent/'config/reviewed_external_recipes.json')]
    return fingerprint([files, os.getenv('OPENAI_RECOMMENDATION_MODEL',''), os.getenv('OLLAMA_MODEL','')])


def outcome(status, reason, candidates=None, **extra):
    # Counts/fixed reason codes only: no IDs, ingredients, profile vectors or text.
    items = candidates or []
    complete = status != 'research_required'
    technical=status=='substitution_unavailable'
    LOG.info('pre_cooking_outcome status=%s reason=%s shown=%d complete=%d shortage=%d technical_failure=%d',
             status, reason, len(items), int(complete), int(complete and not items and not technical),int(technical))
    messages={'insufficient_verified_evidence':'대체 요리의 재료 조합·조리 근거가 부족해요.',
        'search_failed':'레시피 검색에 실패했어요. 잠시 후 다시 조회해 주세요.',
        'search_not_configured':'레시피 검색 연결 설정을 확인해 주세요.',
        'external_budget_exhausted':'승인된 외부 호출 예산이 소진되어 검색·조리 조정을 보류했어요.',
        'food_identity_required':'대체 식품의 제품·형태를 확인할 수 있는 영양 DB 연결이 필요해요.'}
    if reason in messages and 'message' not in extra:extra['message']=messages[reason]
    return {'status': status, 'reason_code': reason, 'candidates': items,
            'message': '' if items else '대체안 검증을 완료하지 못했어요. 선택은 유지됩니다. 다른 메뉴를 선택하거나 잠시 후 다시 조회해 주세요.'
            if technical else '확인된 대체 재료가 부족해요. 다른 메뉴를 선택하거나 다시 조회해 주세요.', **extra}


def context(repo, request_id, recipe_id, servings=None, *, allow_pending=False, preparation_token=None, cache=None,
            include_recipe_candidates=True, stored=None):
    recommendation, recipe, ingredients, stock, people = repo.preparation_inputs(
        request_id, recipe_id, stored=stored, with_people=True, source_only=not include_recipe_candidates)
    candidate = next((c for c in recommendation['candidates'] if c['recipe_id'] == recipe_id), None)
    from .lg_kini_repository import MANRE_CANDIDATE_LIMIT, recipe_source
    if not candidate or not recipe or candidate['recipe_ref'] != reference(recipe):
        raise ValueError('레시피가 변경됐습니다. 다시 추천해 주세요.')
    recipes = []
    if include_recipe_candidates:
        recipes = repo.recipes(limit=MANRE_CANDIDATE_LIMIT) if recipe_source() == '10000recipe' else repo.recipes()
        if '땅콩' in recipe['name'] and '볶음우동' in recipe['name']:
            known={row['id'] for row in recipes}
            recipes.extend(row for row in repo.recipes(ids=list(PEANUT_UDON_MENU_IDS)) if row['id'] not in known)
    if not people or any(p['allergy_status'] == 'unknown' for p in people):
        raise ValueError('함께 먹을 가족의 알레르기 정보를 확인해 주세요.')
    count = number(len(people) if servings is None else servings)
    if not count or not 0 < count <= 80: raise ValueError('조리 인분을 확인해 주세요.')
    if not allow_pending and not preparation_token and (not recipe['servings'] or not recipe['ingredients'] or recipe.get('servings_status') in {'estimated', 'needs_review'}):
        raise ValueError('확인된 레시피 인분과 중량이 필요합니다.')
    if not allow_pending and not preparation_token and any(i.get('ingredient_id') not in ingredients or i.get('quantity_g') is None for i in recipe['ingredients']):
        raise ValueError('재료별 식품 연결과 실제 중량을 먼저 확인해 주세요.')
    # The selected recipe already came from the current approved release.
    release = {'source':recipe.get('catalog_source', 'mfds_recipe'), 'release_id':recipe['release_id'],
               'version':recipe['version']}
    # The same live version binds all visible catalog rows for the small
    # source preview, a full substitution search and the final start check.
    catalog_version = recommendation.pop('_preparation_catalog_digest', None)
    scope = fingerprint([repo.account_id, request_id, recipe, people, count,
                         recommendation['conditions'], catalog_version or ingredients,
                         stock, release, policy_version()])
    ctx = {'recommendation': recommendation, 'candidate': candidate, 'recipe': recipe, 'raw_recipe':recipe, 'people': people,
           'servings': count, 'ingredients': ingredients, 'stock': stock, 'scope': scope, 'base_scope': scope, 'recipes': recipes,
           'preparation_token': preparation_token, 'allow_pending': allow_pending}
    from .pre_cooking_preparation import propose, apply_token, name_index
    ctx['mapping_index'] = name_index(ingredients)
    if allow_pending: ctx['recipe'] = propose(recipe, ingredients, ctx['mapping_index'])
    if preparation_token:
        if cache is None: cache = PublicEvidenceCache()
        ctx['recipe'] = apply_token(repo, ctx, ctx['recipe'], preparation_token, cache)
        count = ctx['recipe']['_planned_servings']
        if servings is not None and count != number(servings): raise ValueError('확인한 조리 인분이 변경됐습니다.')
        ctx.update(servings=count, scope=fingerprint([scope, preparation_token, ctx['recipe']]))
    return ctx


def original_only_requirements(ctx, source_id):
    source = next((i for i in ctx['recipe']['ingredients'] if i['ingredient_id'] == source_id), None)
    if source is None:
        return set()
    conditions = ctx['recommendation']['conditions']
    return {canonical(term) for term in [*conditions.get('required_ingredients', []),
             *conditions.get('featured_ingredients', [])] if not missing_required([term], [source['name']])}


def validate_final(repo, ctx, recipe, *, family_source_id=None, original=False):
    """Local final-composition check, also used inside the start transaction."""
    conditions = ctx['recommendation']['conditions']
    catalog = {**ctx['ingredients'], **recipe.get('_nutrition_overrides', {})}
    names = [i['name'] for i in recipe['ingredients']]
    if (not recipe['servings'] or recipe.get('servings_status') in {'estimated', 'needs_review'} or not recipe['steps'] or not names or
        any(i.get('ingredient_id') not in ctx['ingredients'] or number(i.get('quantity_g')) is None
            or i['quantity_g'] <= 0 for i in recipe['ingredients'])):
        raise ValueError('변경 재료의 중량과 조리법 근거가 부족합니다.')
    terms = {a: allergy_key(a) for p in ctx['people'] for a in p['allergies']}
    if mentioned_allergies(recipe, ctx['ingredients'], terms):
        raise ValueError('변경 후에도 알레르기 충돌 재료가 남아 있습니다.')
    for p in ctx['people']:
        catalog_names = [catalog[i['ingredient_id']]['name'] for i in recipe['ingredients']]
        catalog_names += [i['declared_name'] for i in recipe['ingredients'] if i.get('declared_name')]
        catalog_names += [i['nutrition_reference']['name'] for i in recipe['ingredients'] if i.get('nutrition_reference')]
        if known_food_conflict(repo.db, p, [recipe.get('ingredients_text', ''), *names, *catalog_names]):
            raise ValueError('변경 재료에 알레르기 또는 섭취 제한이 있습니다.')
    original_only = original_only_requirements(ctx, family_source_id) if family_source_id else set()
    required = [term for term in conditions.get('required_ingredients', []) if canonical(term) not in original_only]
    featured = [term for term in conditions.get('featured_ingredients', []) if canonical(term) not in original_only]
    required_names = list(names)
    if recipe is ctx['recipe'] and (ctx.get('preparation_token') or ctx.get('source_confirmed')):
        # Preparation may display the same linked food under its catalog name
        # (e.g. 참치 -> 참치통조림). Keep the source identity only when its
        # ingredient ID is unchanged; a replacement cannot inherit it.
        for source, confirmed in zip(ctx['raw_recipe']['ingredients'], recipe['ingredients']):
            if source.get('ingredient_id') and source['ingredient_id'] == confirmed.get('ingredient_id'):
                required_names.append(source['name'])
    if missing_required(required, required_names):
        raise ValueError('필수 재료 조건과 충돌합니다. 추천 조건을 먼저 변경해 주세요.')
    if featured and not featured_ingredient_evidence(
        recipe['name'], recipe.get('role_ingredients', recipe['ingredients']), featured):
        raise ValueError('주재료 조건과 충돌합니다. 추천 조건을 먼저 변경해 주세요.')
    if any(canonical(t) in canonical(' '.join(names)) for t in conditions.get('excluded_ingredients', [])):
        raise ValueError('제외 재료 조건과 충돌합니다.')
    minutes = recipe.get('cook_time_minutes')
    if minutes is None or (conditions.get('cook_time_limit_minutes') and minutes > conditions['cook_time_limit_minutes']):
        raise ValueError('조리 시간 조건을 확인해 주세요.')
    if not conditions.get('purchase_allowed') and stock_for(
            recipe, ctx['stock'], ctx['servings'], storage_catalog=ctx['ingredients'])['status'] != 'complete':
        raise ValueError('구매 불가 조건을 충족하지 못합니다. 재고 또는 추천 조건을 확인해 주세요.')
    from .lg_kini_cooking import CookingWeightError
    from .pre_cooking_preparation import prepared_nutrition_per_serving
    scaled = [{**i, 'quantity_g': i['quantity_g'] * ctx['servings'] / recipe['servings']} for i in recipe['ingredients']]
    nutrition = prepared_nutrition_per_serving(repo, recipe, ctx['ingredients'])
    pending = {n for n in WEEK_NUTRIENTS[:5] if nutrition[n] is None}
    if pending and not (recipe.get('_water_sodium_unknown') and pending == {'sodium_mg'}):
        raise ValueError('영양 DB와 확인된 분량으로 계산할 수 없습니다.')
    for p in ctx['people']:
        for c in p['constraints']:
            if c['kind'] == 'excluded_ingredient': continue
            limit = number(c.get('value'))
            if c['kind'] == 'meal_sodium_max_mg' and nutrition['sodium_mg'] is None:
                raise CookingWeightError('물의 나트륨 값이 없어 등록한 나트륨 제한을 확인할 수 없어요.')
            if c['kind'] != 'meal_sodium_max_mg' or not limit or nutrition['sodium_mg'] > limit:
                raise ValueError('변경안이 등록된 영양 제한을 충족하지 못합니다.')
    from .recipe_adaptation import check_composition
    check_composition(repo, ctx, recipe, original=original)
    return scaled, nutrition


def retained_core(ctx, source_id):
    source = next(i for i in ctx['recipe']['ingredients'] if i['ingredient_id'] == source_id)
    recipe = ctx['recipe']
    # Preserve explicitly named defining foods even when a processing qualifier
    # prevented the legacy exact-title heuristic from finding them. Keep the
    # full ingredient identity; this is not a canned/fresh nutrition mapping.
    named=[]
    for line in recipe['ingredients']:
        if line['ingredient_id']==source_id:continue
        key=canonical(line['name'])
        root=re.sub(r'통조림|생것|삶은것|익힌것|냉동|말린것','',key)
        if len(root)>=2 and root in canonical(recipe['name']) and key not in NON_ANCHORS:
            named.append(key)
    if named:return set(named)
    view = {'ingredients':[{'public_title':i['name'], 'grams_per_serving':
        (i.get('quantity_g') or 0)/(recipe.get('servings') or 1)} for i in recipe['ingredients']],
        'wire':{'recipe_title':recipe['name'],'ingredients_text':recipe.get('ingredients_text','')}}
    core = core_combination(view, source_term=source['name'], target_term=source['name'])
    return set(core['matched_ingredients']) - {canonical(source['name'])} if core['search_eligible'] else set()


def variants(repo, ctx, source_id, target_term=None):
    from .pre_cooking_preparation import propose
    source = next((i for i in ctx['recipe']['ingredients'] if i['ingredient_id'] == source_id), None)
    if source is None: raise ValueError('선택 메뉴의 재료를 지정해 주세요.')
    baseline_catalog = {**ctx['ingredients'], **ctx['recipe'].get('_nutrition_overrides', {})}
    baseline, basis, unit = nutrients(baseline_catalog[source_id]['nutrition'])
    if not ctx.get('allow_pending') and (unit != 'g' or not basis or any(baseline[n] is None for n in WEEK_NUTRIENTS[:5])):
        return []  # No nutritional-closeness claim without a DB baseline.
    dish = family(ctx['recipe']['name'])
    if not dish: return []
    anchors = retained_core(ctx, source_id)
    results = []
    seen = set()
    from .external_recipe_reviews import reviewed_variants
    public_recipes=[*ctx['recipes'],*reviewed_variants(repo,ctx,source_id)]
    for raw in public_recipes:
        if raw['id'] == ctx['recipe']['id'] or family(raw['name']) != dish: continue
        recipe = propose(raw, ctx['ingredients'], ctx.get('mapping_index')) if ctx.get('allow_pending') else raw
        ids = {i['ingredient_id'] for i in recipe['ingredients']}
        if recipe['id'] == ctx['recipe']['id'] or family(recipe['name']) != dish or source_id in ids:
            continue
        if not anchors <= {canonical(i['name']) for i in recipe['ingredients']}: continue
        if ctx.get('allow_pending'):
            # Search leads may need measured grams or a food variant. Known
            # allergy/exclusion conflicts still veto them before any AI call.
            terms = {a: allergy_key(a) for p in ctx['people'] for a in p['allergies']}
            if mentioned_allergies(recipe, ctx['ingredients'], terms): continue
            if any(known_food_conflict(repo.db, p, [recipe.get('ingredients_text',''),
                *(i['name'] for i in recipe['ingredients'])]) for p in ctx['people']): continue
            conditions = ctx['recommendation']['conditions']
            names = [i['name'] for i in recipe['ingredients']]
            if missing_required(conditions.get('required_ingredients', []), names): continue
            if any(canonical(t) in canonical(' '.join(names)) for t in conditions.get('excluded_ingredients', [])): continue
            if conditions.get('cook_time_limit_minutes') and (recipe.get('cook_time_minutes') is None or
                recipe['cook_time_minutes'] > conditions['cook_time_limit_minutes']): continue
            from .pre_cooking_preparation import needed
            if not needed(recipe, ctx['ingredients']):
                try: validate_final(repo, ctx, recipe)
                except ValueError: continue
        else:
            try: validate_final(repo, ctx, recipe)
            except ValueError: continue
        for item in recipe['ingredients']:
            if item.get('ingredient_id') not in ctx['ingredients']: continue
            if item['ingredient_id'] in {i['ingredient_id'] for i in ctx['recipe']['ingredients']}: continue
            if canonical(item['name']) in NON_ANCHORS: continue
            if target_term and canonical_food(item['name']) != canonical_food(target_term): continue
            # Reuse catalog categories as a coarse veto, not a substitution table.
            # A protein main cannot silently turn into a dairy liquid/sauce.
            a = recipe_role(ctx['ingredients'][source_id],ctx['recipe'])
            b = recipe_role(ctx['ingredients'][item['ingredient_id']],recipe)
            if a!='unknown' and b!='unknown' and a!=b: continue
            # Duplicate published copies do not increase support or candidate count.
            key = fingerprint([sorted((str(i.get('ingredient_id') or ''), i['name'], str(i.get('quantity_g'))) for i in recipe['ingredients']), recipe['steps']])
            identity = (item['ingredient_id'], key)
            if identity not in seen:
                seen.add(identity)
                results.append({'target_id': item['ingredient_id'], 'target_name': item['name'], 'variant': recipe})
    # A published peanut-free 볶음우동 can be offered as a different menu.
    # It is not represented as an equivalent ingredient swap.
    if not results and not target_term and '땅콩' in source['name'] and '볶음우동' in ctx['recipe']['name']:
        original_ids={i['ingredient_id'] for i in ctx['recipe']['ingredients']}
        noodles={i['ingredient_id'] for i in ctx['recipe']['ingredients'] if '우동면' in i['name']}
        for raw in ctx['recipes']:
            if (raw['id']==ctx['recipe']['id'] or '볶음우동' not in raw['name'] or
                not str(raw['id']).startswith('10000recipe:') or raw.get('servings_status')!='source_confirmed'):
                continue
            ids={i['ingredient_id'] for i in raw['ingredients']}
            if source_id in ids or not noodles or not noodles <= ids:continue
            added=next((i for i in raw['ingredients'] if i['ingredient_id'] not in original_ids),None)
            if not added or canonical_food(added['name'])!=canonical_food('고추참치'):continue
            from .reviewed_food_references import options, selected
            row=ctx['ingredients'][added['ingredient_id']]
            for reference in options(row):
                checked=deepcopy(raw)
                checked['_nutrition_overrides']={added['ingredient_id']:selected(row,reference['code'])}
                try:validate_final(repo,ctx,checked,family_source_id=source_id)
                except ValueError:continue
                break
            else:continue
            results.append({'target_id':added['ingredient_id'],
                            'target_name':'메뉴 변경: '+raw['name']+' (제품 확인 필요)',
                            'variant':raw,'menu_alternative':True})
            break
    return results


def nutrition_distance(ctx, source_id, item):
    """Per-person quantities from both published recipes, no model nutrient values."""
    if item.get('menu_alternative'):return {}
    def portion(recipe, identifier):
        rows = [i for i in recipe['ingredients'] if i['ingredient_id'] == identifier]
        if not recipe.get('servings') or any(i.get('quantity_g') is None for i in rows): return {}
        grams = sum(i['quantity_g'] for i in rows) / recipe['servings']
        catalog = {**ctx['ingredients'], **recipe.get('_nutrition_overrides', {})}
        facts, basis, unit = nutrients(catalog[identifier]['nutrition'])
        return {n: facts[n] * grams / basis for n in WEEK_NUTRIENTS[:5]
                if unit == 'g' and basis and facts[n] is not None}
    before = portion(ctx['recipe'], source_id)
    after = portion(item['variant'], item['target_id'])
    return {n: abs(before[n] - after[n]) for n in before.keys() & after.keys()}


def rank_items(ctx, source_id, items):
    distances = [nutrition_distance(ctx, source_id, i) for i in items]
    def dominated(index):
        v = distances[index]
        # Unknown baseline nutrition does not establish nutritional closeness.
        if len(v) != 5: return len(items)
        return sum(len(other) == 5 and all(other[n] <= v[n] for n in v)
                   and any(other[n] < v[n] for n in v) for other in distances)
    source_role = functional_role(ctx['ingredients'][source_id])
    return [items[j] for j in sorted(range(len(items)), key=lambda j: (
        functional_role(ctx['ingredients'][items[j]['target_id']]) != source_role,
        dominated(j), items[j]['target_name'], items[j]['variant']['id']))]


def reviewed_proofs(ctx, source_id, items, cache):
    from .recipe_adaptation import database_proof
    for item in items:
        proof=database_proof(ctx,source_id,item)
        if proof:cache.set(proof_key(ctx,source_id,item),json.dumps(proof,ensure_ascii=False).encode(),86400)
    from .substitutions import reviewed_pairs
    from .lg_kini_api import ReviewedPair
    for item in items:
        review=item['variant'].get('_external_review')
        if not review or review['target_id']!=item['target_id']:continue
        try:proof=verify_evidence(ctx,source_id,item,{'sources':review['sources']},review['assessment'])
        except ValueError:continue
        proof.update(assessment_origin='human_reviewed',reviewed_by=review['reviewed_by'],reviewed_at=review['reviewed_at'])
        cache.set(proof_key(ctx,source_id,item),json.dumps(proof,ensure_ascii=False).encode(),86400)
    for pair in reviewed_pairs(model=ReviewedPair):
        if pair.recipe_id != ctx['recipe']['id'] or pair.source_ingredient_id != source_id or not pair.pre_cooking:
            continue
        item = next((i for i in items if i['target_id'] == pair.target_ingredient_id
                     and i['variant']['id'] == pair.pre_cooking.variant_recipe_id), None)
        if item is None: continue
        try:
            proof = verify_evidence(ctx, source_id, item,
                {'sources': [s.model_dump() for s in pair.pre_cooking.sources]}, pair.pre_cooking.assessment)
        except ValueError: continue
        proof['reviewed_at'] = pair.reviewed_at
        cache.set(proof_key(ctx, source_id, item), json.dumps(proof, ensure_ascii=False).encode(), 86400)


def proof_key(ctx, source_id, item):
    # This is culinary evidence, not approval of a private measured portion.
    # Portions/food variants are checked separately on every preview/start.
    return 'kini:v1:public:pre-cooking-proof:' + fingerprint([
        ctx.get('raw_recipe',ctx['recipe']), source_id, item['target_id'], item['variant'], policy_version()])


def public_payload(ctx, source_id, items):
    recipe = ctx['recipe']
    source = next(i for i in recipe['ingredients'] if i['ingredient_id'] == source_id)
    ordered=rank_items(ctx,source_id,items)
    names=list(dict.fromkeys(i['target_name'] for i in ordered))[:24]
    roles=[{'candidate_code':f'replacement_{n+1}','role':recipe_role(ctx['ingredients'][next(i['target_id'] for i in ordered if i['target_name']==name)],recipe),
            'basis':'recipe_context_inferred'} for n,name in enumerate(names)]
    return PublicCulinaryPayload.model_validate({'schema_version': 'pre-cooking-public-v1', 'recipe_title': recipe['name'],
            'source_term': source['name'], 'ingredients': [i['name'] for i in recipe['ingredients']],
            'steps': recipe['steps'],
            'available_replacements':names,'source_role':recipe_role(ctx['ingredients'][source_id],recipe),'replacement_roles':roles}).model_dump()


def verify_evidence(ctx, source_id, item, found, assessment):
    """Verify an actual alternative recipe; record direct/texture support separately.

    A recipe-level change (shrimp rice -> squid rice) need not have an author
    explicitly say those ingredients are interchangeable. Missing comparison
    evidence must never be promoted to a proven direct swap or equal texture.
    Final food identity, portions, restrictions and nutrition remain mandatory.
    """
    assessment = CulinaryEvidence.model_validate(assessment).model_dump()
    if not (assessment['role_compatible'] and assessment['method_compatible']):
        raise ValueError('role_or_method_unverified')
    source = next(i['name'] for i in ctx['recipe']['ingredients'] if i['ingredient_id'] == source_id)
    target = item['target_name']; dish = family(ctx['recipe']['name'])
    anchor_keys = retained_core(ctx, source_id)
    anchors = [i['name'] for i in ctx['recipe']['ingredients'] if canonical(i['name']) in anchor_keys]
    sources = {}; unique = set(); documents = set()
    for index, row in enumerate(found.get('sources', []), 1):
        if not approved_recipe_url(row.get('url')): continue
        parsed = urlsplit(row['url'])
        identity = (parsed.hostname.removeprefix('www.'), parsed.path.rstrip('/'))
        content = fingerprint(re.sub(r'\W+', '', row['snippet']).casefold())
        title = re.sub(r'\W+', '', row['title']).casefold()
        # Conservative deduplication: URL, copied excerpt or repeated title.
        if identity in unique or content in documents or title in documents: continue
        unique.add(identity); documents.update((content, title))
        sources[f'source_{index}'] = row
    accepted = []
    from .culinary_terms import present as food_present,pattern as food_pattern
    # Recipe headings and ingredient/step lists are often separate sentences.
    # Bind a retained ingredient quote to the same document's verified target
    # recipe heading; never turn that co-use into a direct swap claim.
    recipe_sources={c['source_code'] for c in assessment['claims'] if c['kind']=='same_dish'
        and c['source_code'] in sources and c['quote'] in sources[c['source_code']]['snippet']
        and food_present(c['quote'],target) and term_present(c['quote'],DISH_TERMS.get(dish,()))}
    for claim in assessment['claims']:
        row = sources.get(claim['source_code']); quote = claim['quote']
        if not row or quote not in row['snippet']: continue
        both = food_present(quote,source) and food_present(quote,target)
        kind = claim['kind']
        if kind == 'same_dish': valid = food_present(quote,target) and term_present(quote, DISH_TERMS.get(dish, ()))
        elif kind == 'retained_core':
            valid = any(food_present(quote,a) for a in anchors) and (
                food_present(quote,target) or claim['source_code'] in recipe_sources)
        elif kind == 'direct_substitution':
            # Direction matters: "target 대신 source" proves the reverse only.
            sentence = r'[^.!?\n]*'
            a,b=food_pattern(source),food_pattern(target)
            patterns = (a + sentence + r'(?:대신|대체)' + sentence + b,
                        r'replace\s+(?:the\s+)?' + a + sentence + r'with\s+' + b,
                        b + sentence + r'instead of\s+' + a,
                        r'substitute\s+' + b + sentence + r'for\s+' + a)
            valid = both and any(re.search(p, quote, re.I) for p in patterns) and not re.search(r'불가|없다|않|not |cannot|can.t|never', quote, re.I)
        else:
            valid = both and bool(re.search(r'식감|texture|탄력|쫄깃', quote, re.I)) and bool(re.search(r'비슷|유사|similar|comparable', quote, re.I)) and not re.search(r'않|not |different', quote, re.I)
        if valid: accepted.append({**claim, 'url': row['url']})
    kinds = {c['kind'] for c in accepted}
    if 'same_dish' not in kinds or (anchors and 'retained_core' not in kinds):
        raise ValueError('alternative_recipe_evidence_missing')
    # Original recipe evidence and AI-proposed grams/steps have separate provenance.
    from .external_recipe_reviews import recipe_reference
    return {'policy': policy_version(), 'assessment': assessment, 'assessment_origin':'model', 'verified_claims': accepted,
            'application_basis':'verified_alternative_recipe',
            'comparison_evidence':{'direct_substitution_verified':'direct_substitution' in kinds,
                'texture_similarity_verified':'texture' in kinds,
                'model_texture_opinion':assessment['texture_similarity']},
            'sources': found.get('sources', []), 'distinct_recipe_documents': len(unique),
            'independent_authors_verified': False, 'popularity': 'not_measured',
            'portion_method_evidence': {'type': 'recipe_adaptation_draft' if item['variant'].get('_adaptation_draft') else 'human_reviewed_external_recipe' if '_external_review' in item['variant'] else 'published_recipe', 'recipe_ref': recipe_reference(item['variant']),
                                        'ingredients': item['variant']['ingredients'], 'steps': item['variant']['steps']}}


def put(cache, prefix, data):
    token = secrets.token_hex(32)
    key = 'kini:v1:pre-cooking:' + prefix + ':' + token
    cache.set(key, json.dumps(data, ensure_ascii=False).encode(), TTL)
    if cache_json(cache, key) != data: raise SearchUnavailable('preparation_cache_unavailable')
    return token


def get(cache, prefix, token):
    if not isinstance(token, str) or not re.fullmatch('[a-f0-9]{64}', token): raise ValueError('대체안을 다시 조회해 주세요.')
    data = cache_json(cache, 'kini:v1:pre-cooking:' + prefix + ':' + token)
    if not data: raise ValueError('대체안이 만료됐습니다. 다시 조회해 주세요.')
    return data


def selected_item(ctx, data, repo):
    if data['scope'] != ctx['scope']: raise ValueError('가족·메뉴·인분·재료 정보가 바뀌었습니다. 다시 조회해 주세요.')
    if data.get('generated_item'):
        return deepcopy(data['generated_item'])
    return next((i for i in variants(repo, ctx, data['source_id'])
                 if i['target_id'] == data['target_id'] and i['variant']['id'] == data['variant_id']), None)


def present(repo, ctx, source_id, items, cache):
    ready = []
    seen = set()
    ranked=rank_items(ctx, source_id, items)
    # A verified texture comparison is a preference, not an approval gate.
    # Stable ordering retains DB nutrition dominance within each evidence group.
    ranked.sort(key=lambda item:not (cache_json(cache,proof_key(ctx,source_id,item)) or {})
                .get('comparison_evidence',{}).get('texture_similarity_verified',False))
    for item in ranked:
        if item['target_id'] in seen: continue
        proof = cache_json(cache, proof_key(ctx, source_id, item))
        if not proof or proof.get('policy') != policy_version(): continue
        # Re-verify the public proof on cache hits as well as before starting.
        from .recipe_adaptation import verify_proof
        try: verify_proof(ctx, source_id, item, proof)
        except (ValueError, KeyError): continue
        token = put(cache, 'selection', {'scope': ctx['scope'], 'source_id': source_id, 'servings': ctx['servings'],
                    'target_id': item['target_id'], 'variant_id': item['variant']['id'], 'preparation_token': ctx.get('preparation_token'), 'food_choices':ctx.get('food_choices',{}),
                    **({'generated_item':item} if item['variant'].get('_ai_adaptation') else {})})
        ready.append({'name': item['target_name'], 'selection_token': token,
                      **({'kind':'menu_alternative'} if item.get('menu_alternative') else {})})
        seen.add(item['target_id'])
    return ready


def candidates(repo, request_id, recipe_id, source_id, *, stage='cache', work_token=None,
               servings=None, cache=None, dependencies=None, search=None, preparation_token=None, food_choices=None):
    cache = cache if cache is not None else PublicEvidenceCache()
    ctx = context(repo, request_id, recipe_id, servings, allow_pending=True, preparation_token=preparation_token, cache=cache)
    if not isinstance(source_id,str) or source_id not in ctx['ingredients']:
        raise ValueError('대체할 재료의 식자재 연결을 먼저 확인해 주세요.')
    from .reviewed_food_references import validate_choices
    ctx['food_choices']=validate_choices(food_choices)
    items = variants(repo, ctx, source_id)
    try:
        if stage == 'cache': reviewed_proofs(ctx, source_id, items, cache)
        ready = present(repo, ctx, source_id, items, cache)
        if ready and stage == 'cache': return outcome('substitutions_available', 'verified_cache_hit', ready)
        if stage == 'cache':
            token = put(cache, 'work', {'scope': ctx['scope'], 'source_id': source_id, 'queue': []})
            return outcome('research_required', 'evidence_not_cached', work_token=token, next_stage='suggest')
        work = get(cache, 'work', work_token)
        if work['scope'] != ctx['scope'] or work['source_id'] != source_id: raise ValueError('대체 조건이 변경됐습니다.')
        items.extend(work.get('generated_items', []))
        inspector, planner = dependencies()
        payload = public_payload(ctx, source_id, items)
        if stage == 'suggest':
            inspect_payload(payload, inspector)
            raw, _ = planner.pre_cooking_leads(deepcopy(payload))
            leads = CulinaryLeads.model_validate(raw)
            queue = []
            for lead in leads.candidates:
                if not (lead.role_compatible and lead.method_compatible): continue
                source_role=recipe_role(ctx['ingredients'][source_id],ctx['recipe'])
                target_rows=[r for r in ctx['ingredients'].values() if canonical_food(r['name'])==canonical_food(lead.target_term)]
                if _contains_forbidden({'food_term': lead.target_term}):
                    if not target_rows: continue
                    # 오징어 also matches the legacy three-syllable name rule.
                    # Only a catalog-backed food may use the typed public-food
                    # boundary, still requiring original-text local inspection.
                    inspect_payload({**payload,'available_replacements':[lead.target_term]},inspector)
                if target_rows and source_role!='unknown' and all(recipe_role(r,ctx['recipe']) not in {'unknown',source_role} for r in target_rows): continue
                if any(known_food_conflict(repo.db,p,[lead.target_term]) for p in ctx['people']): continue
                matches = variants(repo, ctx, source_id, lead.target_term)
                if matches:
                    best = rank_items(ctx, source_id, matches)[0]
                    if any(q['target_id'] == best['target_id'] for q in queue): continue
                    queue.append({'target_id': best['target_id'], 'variant_id': best['variant']['id'],
                                  'model_lead': lead.model_dump()})
                else:
                    # External-only recipes are review material, never an
                    # approved choice or a source of model-generated grams.
                    queue.append({'target_id':None,'variant_id':None,'model_lead':lead.model_dump()})
            if not queue: return outcome('no_verified_substitution', 'no_grounded_recipe_or_compatible_lead')
            token = put(cache, 'work', {**work, 'queue': queue})
            return outcome('research_required', 'public_leads_ready', work_token=token, next_stage='verify')
        if stage not in {'verify','inspect','assess','adapt'} or not work['queue']: raise ValueError('대체 검색 단계를 다시 확인해 주세요.')
        if stage != work.get('expected_stage','verify'): raise ValueError('대체 검증 순서를 다시 확인해 주세요.')
        lead, *remaining = work['queue']
        item = next((i for i in items if i['target_id'] == lead['target_id'] and i['variant']['id'] == lead['variant_id']), None)
        item = item or work.get('research_item')
        review_materials = list(work.get('review_materials', []))
        if item is None and hasattr(planner, 'adapt_recipe'):
            targets=[r for r in ctx['ingredients'].values() if canonical_food(r['name'])==canonical_food(lead['model_lead']['target_term'])]
            if len(targets)!=1:
                return outcome('no_verified_substitution','food_identity_required',message='대체 식품의 종류·생것/익힌 형태를 확인할 수 있는 DB 연결이 필요해요.')
            target=targets[0]
            variant=deepcopy(ctx['recipe'])
            variant.update(id='research:'+fingerprint([source_id,target['id']]), name=lead['model_lead']['target_term']+' '+ctx['recipe']['name'], _adaptation_draft=True)
            variant['ingredients']=[{**i,'ingredient_id':target['id'],'name':target['name']} if i['ingredient_id']==source_id else i for i in variant['ingredients']]
            item={'target_id':target['id'],'target_name':target['name'],'variant':variant}
            work={**work,'research_item':item}
        if item is None:
            if stage!='verify':raise ValueError('외부 검토 자료의 단계를 다시 확인해 주세요.')
            from .substitution_search import TavilyPublicFoodSearch
            from .public_recipe_evidence import clean_sources
            searcher = search if search is not None else TavilyPublicFoodSearch(cache=cache)
            found = searcher.replacement_evidence(payload['recipe_title'],payload['source_term'],lead['model_lead']['target_term'],inspector)
            safe = []
            for source in clean_sources(found.get('sources', []))[:3]:
                try: inspect_payload({'schema_version':'pre-cooking-public-v1','sources':[
                    {'source_code':'source_1','title':source['title'],'snippet':source['snippet']}]},inspector)
                except ValueError: continue
                safe.append(source)
            review_materials.append({'name':lead['model_lead']['target_term'],'status':'unverified_external_review',
                'sources':safe,'portion_nutrition_status':'not_confirmed','selection_allowed':False})
        if item and stage=='verify':
            from .substitution_search import TavilyPublicFoodSearch
            searcher = search if search is not None else TavilyPublicFoodSearch(cache=cache)
            found = searcher.replacement_evidence(payload['recipe_title'], payload['source_term'], item['target_name'], inspector)
            from .substitution_discovery import excerpt
            from .public_recipe_evidence import clean_sources
            # Bounded public excerpts are the exact inspected/transmitted text.
            found = {'sources': [{**s, 'snippet': excerpt(s['snippet'], 1000, culinary=True)}
                                 for s in clean_sources(found.get('sources', []))[:3]]}
            evidence_payload = PublicCulinaryEvidencePayload.model_validate({**payload, 'target_term': item['target_name'],
                'alternative_recipe': {'recipe_title': item['variant']['name'],
                    'ingredients': [i['name'] for i in item['variant']['ingredients']], 'steps': item['variant']['steps']},
                'sources': [{'source_code': f'source_{j}', 'title': s['title'], 'snippet': s['snippet']}
                            for j, s in enumerate(found.get('sources', []), 1)]}).model_dump()
            inspect_payload({**evidence_payload,'sources':[]}, inspector)
            token=put(cache,'work',{**work,'expected_stage':'inspect','prepared':{
                'item_hash':fingerprint(item),'payload':evidence_payload,'found':found}})
            return outcome('research_required','recipe_inspected_sources_pending',ready,
                work_token=token,next_stage='inspect',review_materials=review_materials)
        if item and stage in {'inspect','assess'}:
            prepared=work.get('prepared',{})
            if prepared.get('item_hash')!=fingerprint(item):raise ValueError('대체 레시피가 변경됐습니다.')
            evidence_payload=PublicCulinaryEvidencePayload.model_validate(prepared['payload']).model_dump()
            found=prepared['found']
        if item and stage=='inspect':
            approved = []
            approved_found = []
            for source, original in zip(evidence_payload['sources'],found['sources']):
                try: inspect_payload({'schema_version':'pre-cooking-public-v1','sources':[source]}, inspector)
                except ValueError:
                    LOG.info('pre_cooking_source_rejected reason=privacy_guard')
                    continue
                approved.append({**source,'source_code':f'source_{len(approved)+1}'})
                approved_found.append(original)
            evidence_payload['sources'] = approved
            found = {'sources':approved_found}
            token=put(cache,'work',{**work,'expected_stage':'assess','prepared':{
                'item_hash':fingerprint(item),'payload':evidence_payload,'found':found}})
            return outcome('research_required','sources_inspected_assessment_pending',ready,
                work_token=token,next_stage='assess',review_materials=review_materials)
        if item and stage=='adapt':
            from .recipe_adaptation import generate
            generated, proof = generate(repo, ctx, source_id, item, work['adaptation_proof'], cache, inspector, planner)
            cache.set(proof_key(ctx, source_id, generated), json.dumps(proof, ensure_ascii=False).encode(),86400)
            items.append(generated)
            work={**work,'generated_items':[*work.get('generated_items',[]),generated]}
        if item and stage=='assess':
            proof = None
            if evidence_payload['sources']:
                raw, _ = planner.pre_cooking_evidence(deepcopy(evidence_payload))
                try: proof = verify_evidence(ctx, source_id, item, found, raw)
                except ValueError: pass
            if proof and hasattr(planner, 'adapt_recipe'):
                token=put(cache,'work',{**work,'expected_stage':'adapt','adaptation_proof':proof})
                return outcome('research_required','recipe_adaptation_pending',ready,work_token=token,next_stage='adapt')
            if proof:
                proof['model_lead'] = lead['model_lead']
                cache.set(proof_key(ctx, source_id, item), json.dumps(proof, ensure_ascii=False).encode(), 86400)
        ready = present(repo, ctx, source_id, items, cache)
        if remaining:
            next_work={k:v for k,v in work.items() if k not in {'prepared','expected_stage','research_item','adaptation_proof'}}
            token = put(cache, 'work', {**next_work, 'queue': remaining, 'review_materials':review_materials})
            return outcome('research_required', 'more_evidence_pending', ready, work_token=token, next_stage='verify',review_materials=review_materials)
        return outcome('substitutions_available' if ready else 'no_verified_substitution',
                       'evidence_verified' if ready else 'insufficient_verified_evidence', ready,review_materials=review_materials)
    except ValueError as exc:
        from .reviewed_food_references import FoodIdentityRequired
        if isinstance(exc,FoodIdentityRequired):
            return outcome('food_identity_required','food_identity_required',clarifications=exc.questions,work_token=work_token,next_stage=stage)
        from .recipe_adaptation import AdaptationUnavailable
        if isinstance(exc, AdaptationUnavailable):
            return outcome('substitution_unavailable' if exc.code.startswith(('ai_','privacy_')) or exc.code=='verification_budget_exhausted' else 'no_verified_substitution',exc.code,message=str(exc))
        kind = getattr(exc, 'frame_kind', None)
        if kind: LOG.info('pre_cooking_inspection_rejected frame=%s', kind)
        return outcome('substitution_unavailable', 'validation_or_privacy_rejected')
    except Exception as exc:
        # Fixed codes only; never return or log provider text/prompts.
        code = getattr(exc, 'code', '')
        if isinstance(exc, SearchUnavailable) and len(exc.args)==1 and exc.args[0] in {
            'privacy_inspection_rejected','privacy_inspection_unavailable','invalid_public_food','search_failed','search_not_configured'}:
            code = exc.args[0]
        known = {'ai_output_incomplete','ai_timeout','ai_connection_error','ai_output_invalid',
                 'inspector_read_timeout','inspector_connect_timeout','inspector_connection_failed','inspector_invalid_response','inspector_unavailable',
                 'privacy_inspection_rejected','privacy_inspection_unavailable','invalid_public_food','search_failed','search_not_configured'}
        reason = code if code in known else 'external_budget_exhausted' if code == 'verification_budget_exhausted' or (isinstance(exc, SearchUnavailable) and exc.args == ('search_budget_exhausted',)) else 'external_or_cache_unavailable'
        return outcome('substitution_unavailable', reason)


def preview(repo, request_id, recipe_id, selection_token, *, servings=None, cache=None, confirmation=False,
            preparation_token=None, alternative_preparation_token=None, dependencies=None, food_choices=None, stage='generate'):
    if stage not in {'inspect','generate'}:raise ValueError('레시피 검증 단계를 다시 확인해 주세요.')
    cache = cache if cache is not None else PublicEvidenceCache()
    data = get(cache, 'confirmation' if confirmation else 'selection', selection_token)
    preparation_token = data.get('preparation_token') if confirmation else preparation_token or data.get('preparation_token')
    alternative_preparation_token = data.get('alternative_preparation_token') if confirmation else alternative_preparation_token
    ctx = context(repo, request_id, recipe_id, servings, allow_pending=True,
                  preparation_token=preparation_token, cache=cache)
    from .reviewed_food_references import validate_choices
    ctx['food_choices']=validate_choices(data.get('food_choices') if confirmation else food_choices or data.get('food_choices'))
    if data.get('generated_item') and food_choices and food_choices!=data.get('food_choices'):
        raise ValueError('식품 종류·제품을 변경하려면 대체 재료를 다시 선택해 주세요.')
    item = selected_item(ctx, data, repo)
    if item is None: raise ValueError('대체안을 현재 조건에서 적용할 수 없습니다.')
    proof = cache_json(cache, proof_key(ctx, data['source_id'], item))
    if not proof: raise ValueError('대체 근거가 만료됐습니다. 다시 조회해 주세요.')
    from .recipe_adaptation import verify_proof
    verify_proof(ctx, data['source_id'], item, proof)
    if not confirmation and not item['variant'].get('_ai_adaptation') and not item.get('menu_alternative') and dependencies:
        inspector, planner = dependencies()
        if hasattr(planner, 'adapt_recipe'):
            from .recipe_adaptation import generate,prepare_inspection
            from .reviewed_food_references import FoodIdentityRequired
            if stage=='inspect':
                try:ready=prepare_inspection(repo,ctx,data['source_id'],item,proof,inspector)
                except FoodIdentityRequired as exc:return {'status':'food_identity_required','clarifications':exc.questions}
                return {'status':'recipe_inspection_ready' if ready else 'recipe_inspection_pending',
                        'next_stage':'generate' if ready else 'inspect'}
            try:item, proof = generate(repo, ctx, data['source_id'], item, proof, cache, inspector, planner)
            except FoodIdentityRequired as exc:return {'status':'food_identity_required','clarifications':exc.questions}
            data={**data,'food_choices':ctx['food_choices']}
            cache.set(proof_key(ctx, data['source_id'], item), json.dumps(proof,ensure_ascii=False).encode(),86400)
            data={**data,'generated_item':item,'variant_id':item['variant']['id']}
    from .pre_cooking_preparation import needed, form, apply_token
    alternative = item['variant']
    if item.get('menu_alternative'):
        from .reviewed_food_references import options, question, selected
        row=ctx['ingredients'][item['target_id']]
        choices=options(row)
        code=ctx['food_choices'].get(item['target_id'])
        if code is None:
            return {'status':'food_identity_required','clarifications':[question(row,choices)]}
        product=selected(row,code)
        alternative=deepcopy(alternative)
        alternative['_nutrition_overrides']={item['target_id']:product}
        for line in alternative['ingredients']:
            if line['ingredient_id']==item['target_id']:
                line['nutrition_reference']=deepcopy(product['_food_reference'])
                break
        data={**data,'food_choices':ctx['food_choices']}
    if alternative_preparation_token:
        alternative = apply_token(repo, ctx, alternative, alternative_preparation_token, cache)
        if alternative['_planned_servings'] != ctx['servings']: raise ValueError('조리 인분을 동일하게 확인해 주세요.')
        if item.get('menu_alternative'):
            alternative['_nutrition_overrides'][item['target_id']]=product
            for line in alternative['ingredients']:
                if line['ingredient_id']==item['target_id']:
                    line['nutrition_reference']=deepcopy(product['_food_reference'])
                    break
    pending = {}
    if not alternative.get('_ai_adaptation') and needed(ctx['recipe'], ctx['ingredients']): pending['source_preparation'] = form(repo, ctx, ctx['recipe'])
    if needed(alternative, ctx['ingredients']): pending['alternative_preparation'] = form(repo, ctx, alternative, selected=True)
    if pending:
        if confirmation: raise ValueError('재료와 실제 사용 분량을 먼저 확인해 주세요.')
        return {'status':'preparation_required', **pending}
    ingredients, nutrition = validate_final(repo, ctx, alternative,
                                             family_source_id=data['source_id'] if item.get('menu_alternative') else None)
    proof = {**proof, 'confirmed_portion_nutrition_distance': nutrition_distance(ctx, data['source_id'], {**item, 'variant':alternative})}
    value = {'recipe_id': recipe_id, 'menu_name': alternative['name'] if item.get('menu_alternative') else ctx['recipe']['name'] + ' (' + item['target_name'] + ' 대체)',
             'planned_servings': ctx['servings'], 'ingredients': ingredients,
             'steps': alternative['steps'], 'nutrition_per_serving': nutrition,
             'cook_time_minutes': alternative['cook_time_minutes']}
    from .recipe_adaptation import nutrition_summary
    value['nutrition_comparison'] = {'before':nutrition_summary(repo,ctx,ctx['recipe']),
        'after':nutrition_summary(repo,ctx,alternative),'estimated':True,
        'limits':'식품 DB와 가식부 g 기준 계산입니다. 누락값은 미확인이며 조리 손실·제품별 차이는 반영하지 않습니다.'}
    value['adaptation'] = alternative.get('_ai_adaptation')
    if item.get('menu_alternative'):
        value['kind']='menu_alternative'
        value['requires_original_member']=bool(original_only_requirements(ctx, data['source_id']))
    if value['adaptation'] and value['adaptation'].get('source_unquantified_foods'):
        from .lg_kini_repository import WEEK_NUTRIENTS
        value['nutrition_comparison']['before']={'per_serving':dict.fromkeys(WEEK_NUTRIENTS),'total':dict.fromkeys(WEEK_NUTRIENTS),'status':'source_unquantified_ingredients'}
    value['food_catalog_snapshots']={i['ingredient_id']:({**ctx['ingredients'],**alternative.get('_nutrition_overrides',{})})[i['ingredient_id']] for i in ingredients if i['ingredient_id'] in alternative.get('_nutrition_overrides',{})}
    value['changes'] = [{'name':i['name'],'reason':i.get('change_reason'), 'quantity_basis':i.get('quantity_basis'),
        'original_name':i.get('original_name'), 'original_quantity_g':i.get('original_quantity_g')} for i in ingredients]
    value['nutrition_catalog'] = {i['ingredient_id']: ({**ctx['ingredients'], **alternative.get('_nutrition_overrides', {})})[i['ingredient_id']]['nutrition'] for i in ingredients}
    if confirmation:
        if data['preview_hash'] != fingerprint(value): raise ValueError('대체안이 바뀌었습니다. 다시 확인해 주세요.')
        return ctx, value, proof
    token = put(cache, 'confirmation', {**data, 'alternative_preparation_token':alternative_preparation_token,
                'preview_hash': fingerprint(value)})
    return {'status': 'substitution_preview', **value, 'confirmation_token': token,
            'requires_confirmation': False}


def stored_plan(draft):
    return next((i[META] for i in draft['ingredients'] if isinstance(i.get(META), dict)), None)


def effective_steps(draft):
    plan = stored_plan(draft)
    if not plan: return None
    facts = [{k: i.get(k) for k in ('ingredient_id', 'name', 'quantity_g')} for i in draft['ingredients']]
    return plan['steps'] if (fingerprint(facts) == plan['ingredients_hash'] and
        number(draft['planned_servings']) == plan['planned_servings']) else []


def effective_catalog(repo, draft, *, ids=None, with_conversions=False):
    catalog = (repo.ingredients(include_images=False) if ids is None else
               repo.cooking_ingredients(ids, with_conversions=with_conversions))
    plan = stored_plan(draft)
    if plan:
        snapshots = plan.get('food_catalog_snapshots', {})
        # Compound product checks can descend past the recipe's own ingredients.
        # Keep the full safety graph available in that case, including frozen overrides.
        if ids is not None and any(obj(row.get('details')).get('component_ingredient_ids')
                                   for row in (*catalog.values(), *snapshots.values())):
            catalog = {**repo.ingredients(include_images=False), **catalog}
        for iid,snapshot in snapshots.items():
            if iid in catalog:catalog[iid]={**catalog[iid],**snapshot}
        for iid, nutrition in plan.get('nutrition_catalog', {}).items():
            if iid in catalog: catalog[iid] = {**catalog[iid], 'nutrition':nutrition}
    for line in draft['ingredients']:
        if line.get('nutrition_reference') and line.get('ingredient_id') in catalog:
            iid = line['ingredient_id']
            catalog[iid] = {**catalog[iid], 'nutrition_food_name':line['nutrition_reference']['name']}
    return catalog


def start(repo, data, *, cache=None):
    from uuid import uuid4
    from .lg_kini_cooking import lock_account, session, digest, prepared_session
    inline = 'preparation' in data
    token_field = 'preparation_token' if 'preparation_token' in data else 'confirmation_token'
    source = inline or token_field == 'preparation_token'
    original_members = data.get('original_member_ids', [])
    if (set(data) != {'recommendation_request_id', 'recipe_id', 'confirmed', 'preparation' if inline else token_field} |
            ({'original_member_ids'} if not inline and 'original_member_ids' in data else set()) or data['confirmed'] is not True
            or not isinstance(original_members, list) or len(original_members) > 8
            or any(not isinstance(member, str) or not member for member in original_members)
            or len(original_members) != len(set(original_members))):
        raise ValueError('대체안을 확인한 뒤 시작해 주세요.')
    preview_stamp = None
    if inline:
        from .pre_cooking_preparation import Confirmation, materialize, preview_confirmation
        supplied = data['preparation']
        if isinstance(supplied, dict) and 'source_preview' in supplied:
            preview_stamp = supplied['source_preview']
            if (set(supplied) != {'source_preview', 'confirmed'} or supplied['confirmed'] is not True
                    or not isinstance(preview_stamp, str) or not re.fullmatch('[a-f0-9]{64}', preview_stamp)):
                raise ValueError('추천 재료를 다시 확인해 주세요.')
            confirmation_hash = digest(['source_preview', preview_stamp])
        else:
            confirmation = Confirmation.model_validate(supplied).model_dump()
            confirmation_hash = digest(['source', confirmation])
    else:
        token = data[token_field]
        if not isinstance(token, str) or not re.fullmatch('[a-f0-9]{64}', token): raise ValueError('대체안을 다시 확인해 주세요.')
        confirmation_hash = digest([token, sorted(original_members)]) if original_members else digest(token)
        cache = cache if cache is not None else PublicEvidenceCache()
    with repo.db:
        lock_account(repo, profiles=True)
        # Authorize replay before checking the snapshot. Only context() needs
        # recipe data, and it loads just the selected candidate for an original.
        recommendation = (repo._stored_recommendation(data['recommendation_request_id']) if source else
                          repo.recommendation_identity(data['recommendation_request_id']))
        rows = repo.db.execute('SELECT id,status FROM kini_private.cooking_sessions WHERE account_id=? AND recommendation_id=?',
                               (repo.account_id, recommendation['id'])).fetchall()
        for row in rows:
            if row['status'] == 'cancelled':
                continue
            old = session(repo, row['id']); metadata = stored_plan(old)
            if metadata and metadata['confirmation_hash'] == confirmation_hash and old['recipe_id'] == data['recipe_id']:
                return old  # Replay after lost response also works after cache expiry.
        if rows: raise ValueError('이 추천에서 이미 시작한 조리를 확인해 주세요.')
        if source:
            ctx = context(repo, recommendation['id'], data['recipe_id'], allow_pending=True,
                          preparation_token=None if inline else token, cache=cache, include_recipe_candidates=False,
                          stored=recommendation)
            if inline:
                if ctx['recommendation']['status'] != 'completed' or ctx['candidate'].get('can_start_cooking') is False:
                    raise ValueError('원본 메뉴로 조리를 시작할 수 없습니다. 추천 조건과 알레르기를 확인해 주세요.')
                if preview_stamp:
                    confirmation = preview_confirmation(ctx, preview_stamp)
                prepared, _ = materialize(repo, ctx, ctx['recipe'], confirmation)
                ctx.update(recipe=prepared, servings=prepared['_planned_servings'], source_confirmed=True)
            from .pre_cooking_preparation import needed
            if needed(ctx['recipe'], ctx['ingredients']): raise ValueError('실제 재료·분량·식품 영양 항목을 확인해 주세요.')
            ingredients, nutrition = validate_final(repo, ctx, ctx['recipe'], original=True)
            plan = {'menu_name':ctx['recipe']['name'], 'planned_servings':ctx['servings'], 'ingredients':ingredients,
                    'nutrition_per_serving':nutrition, 'steps':ctx['recipe']['steps']}
            catalog = {**ctx['ingredients'], **ctx['recipe'].get('_nutrition_overrides', {})}
            plan['nutrition_catalog'] = {i['ingredient_id']:catalog[i['ingredient_id']]['nutrition'] for i in ingredients}
            proof = {'kind':'confirmed_original', 'portion_method_evidence':{'recipe_ref':reference(ctx['recipe'])}}
        else:
            confirmed = get(cache, 'confirmation', token)
            ctx, plan, proof = preview(repo, recommendation['id'], data['recipe_id'], token,
                                       servings=confirmed['servings'], cache=cache, confirmation=True)
        if plan.get('requires_original_member') and not original_members:
            raise ValueError('필수 원본 재료를 먹을 가족을 한 명 이상 선택해 주세요.')
        family_changes = []
        family_plans = []
        if original_members:
            if token_field != 'confirmation_token' or not set(original_members) < {p['id'] for p in ctx['people']}:
                raise ValueError('가족별 원본 재료 대상을 확인해 주세요.')
            source_id = confirmed['source_id']
            target_id = confirmed['target_id']
            source = next((i for i in ctx['recipe']['ingredients'] if i['ingredient_id'] == source_id), None)
            if source is None or not any(i['ingredient_id'] == target_id for i in plan['ingredients']):
                raise ValueError('원본과 대체 재료 연결을 확인해 주세요.')
            selected_people = [p for p in ctx['people'] if p['id'] in original_members]
            original_ctx = {**ctx, 'people': selected_people, 'servings': len(selected_people)}
            validate_final(repo, original_ctx, ctx['recipe'])
            weights = {p['id']: number(p.get('habitual_servings')) for p in ctx['people']}
            if any(value is None or value <= 0 for value in weights.values()):
                raise ValueError('가족별 평소 식사량을 먼저 확인해 주세요.')
            total_weight = sum(weights.values())
            if not ctx['recommendation']['conditions'].get('purchase_allowed'):
                share = sum(float(weights[p['id']]) for p in selected_people) / float(total_weight)
                if plan.get('kind')=='menu_alternative':
                    combined=[{**line,'quantity_g':float(line['quantity_g'])*(1-share)} for line in plan['ingredients']]
                    combined.extend({**line,'quantity_g':float(line['quantity_g']) *
                        float(ctx['servings']) / float(ctx['recipe']['servings']) * share}
                        for line in ctx['recipe']['ingredients'])
                    totals={}
                    for line in combined:
                        iid=line['ingredient_id']
                        totals[iid]={**line,'quantity_g':totals.get(iid,{}).get('quantity_g',0)+line['quantity_g']}
                    combined=list(totals.values())
                else:
                    combined = deepcopy(plan['ingredients'])
                    for line in combined:
                        if line['ingredient_id'] == target_id:
                            line['quantity_g'] *= 1 - share
                    combined.append({**source, 'quantity_g':float(source['quantity_g']) *
                        float(ctx['servings']) / float(ctx['recipe']['servings']) * share})
                if stock_for({'ingredients':combined, 'servings':ctx['servings']}, ctx['stock'],
                             ctx['servings'], storage_catalog=ctx['ingredients'])['status'] != 'complete':
                    raise ValueError('가족별 조리안의 전체 재고 중량을 확인해 주세요.')
            for person in ctx['people']:
                original_for_person = person['id'] in original_members
                recipe = ctx['recipe'] if original_for_person else None
                family_plans.append({'member_id':person['id'], 'name':person['name'],
                    'mode':'original' if original_for_person else 'replacement',
                    'steps':recipe['steps'] if recipe else plan['steps'],
                    'ingredients':[{ 'ingredient_id':line['ingredient_id'], 'name':line['name'],
                        'quantity_g':float(line['quantity_g']) * float(ctx['servings']) /
                            float(recipe['servings'] if recipe else plan['planned_servings']) *
                            float(weights[person['id']]) / float(total_weight)}
                        for line in (recipe['ingredients'] if recipe else plan['ingredients'])]})
            # Persist only the verified original portion for the named eater.
            # The common recipe remains the safe replacement for everyone else.
            for person in selected_people:
                if plan.get('kind')=='menu_alternative':
                    original_ids={line['ingredient_id'] for line in ctx['recipe']['ingredients']}
                    family_changes.extend({'ingredient_id':line['ingredient_id'],'member_id':person['id'],
                        'operation':'exclude'} for line in plan['ingredients'] if line['ingredient_id'] not in original_ids)
                    family_changes.extend({'ingredient_id':line['ingredient_id'],'member_id':person['id'],
                        'operation':'set','quantity':float(line['quantity_g']) * float(ctx['servings']) /
                            float(ctx['recipe']['servings']) * float(weights[person['id']]) / float(total_weight),
                        'unit':'g'} for line in ctx['recipe']['ingredients'])
                else:
                    family_changes.extend((
                        {'ingredient_id': target_id, 'member_id': person['id'], 'operation': 'exclude'},
                        {'ingredient_id': source_id, 'member_id': person['id'], 'operation': 'add',
                         'quantity': float(source['quantity_g']) * float(ctx['servings']) /
                             float(ctx['recipe']['servings']) * float(weights[person['id']]) / float(total_weight), 'unit': 'g'}))
        ingredients = [{**i, 'id': str(uuid4()), 'quantity': i['quantity_g'], 'unit': 'g'} for i in plan['ingredients']]
        facts = [{k: i.get(k) for k in ('ingredient_id', 'name', 'quantity_g')} for i in ingredients]
        ingredients[0][META] = {'steps': plan['steps'], 'ingredients_hash': fingerprint(facts),
                               'planned_servings': plan['planned_servings'], 'nutrition_per_serving': plan['nutrition_per_serving'],
                               'nutrition_catalog':plan['nutrition_catalog'], 'food_catalog_snapshots':plan.get('food_catalog_snapshots',{}),
                               'nutrition_comparison':plan.get('nutrition_comparison'), 'adaptation':plan.get('adaptation'),
                               'confirmation_hash': confirmation_hash, 'variant_ref': proof['portion_method_evidence']['recipe_ref'], 'evidence':proof}
        if family_changes:
            ingredients[0][META]['family_changes'] = family_changes
            ingredients[0][META]['family_original_member_ids'] = original_members
            ingredients[0][META]['family_original_menu_name'] = ctx['recipe']['name']
            ingredients[0][META]['family_plans'] = family_plans
        # A reviewed replacement may originate from a no-safe recommendation.
        # Selection becomes completed only after every final-plan safety check.
        selected = ctx['candidate']
        changed=repo.db.execute("UPDATE kini_private.recommendations SET selected_candidate_id=?,status='completed' WHERE account_id=? AND id=? AND status IN ('completed','no_safe_recommendation')",
                                (selected['id'],repo.account_id,recommendation['id']))
        if changed.rowcount!=1: raise ValueError('추천 상태가 바뀌었어요. 다시 확인해 주세요.')
        identifier = str(uuid4())
        inserted=insert_cooking(repo,identifier,recommendation['id'],reference(ctx['recipe']),
                       plan['menu_name'],plan['planned_servings'],ingredients,return_row=True)
        # Evidence belongs to this cooking version, not immutable request conditions.
        return prepared_session(repo, inserted.fetchone(), recipe=ctx['raw_recipe'], people=ctx['people'],
                                stock=ctx['stock'], catalog=ctx['ingredients'])
