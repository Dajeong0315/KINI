"""Explicit portion/food identity confirmation, never a public-master mutation."""
from copy import deepcopy
from math import isclose
import re
import unicodedata

from pydantic import Field
from .ai.private_ranking import StrictModel
from .lg_kini_repository import nutrients, obj, number, WEEK_NUTRIENTS


def label_key(text):
    text = unicodedata.normalize('NFKC', text or '')
    text = re.sub(r'\[[^]]*\]', '', text)
    text = re.sub(r'^\s*(?:재료|주재료|부재료|양념|육수|볶음밥)\s+','',text)
    # Only unit annotations are removed; food qualifiers remain significant.
    text = re.sub(r'\([^)]*\d[^)]*(?:g|kg|Ts|ts|개|마리|공기|큰술|작은술)[^)]*\)', '', text)
    text=text.replace('(',' ').replace(')',' ')
    return re.sub(r'\s+', '', text).casefold().strip()


def name_index(catalog):
    result = {}
    for row in catalog.values(): result.setdefault(label_key(row['name']), []).append(row)
    return result


def mapping_options(line, catalog, index=None):
    key = label_key(line.get('name'))
    rows = list((index if index is not None else name_index(catalog)).get(key, []))
    current = catalog.get(line.get('ingredient_id'))
    if current and current not in rows:
        # Existing reviewed linkage is a proposal, not a new inferred alias.
        rows.insert(0, current)
    return rows


def propose(recipe, catalog, index=None):
    result = deepcopy(recipe)
    index = name_index(catalog) if index is None else index
    pending = bool(recipe.get('_preparation_pending')) or recipe.get('servings_status') in {'estimated', 'needs_review'} or not recipe.get('servings')
    for line_index, line in enumerate(result['ingredients']):
        if line.get('ingredient_id') not in catalog:
            options = mapping_options(line, catalog, index)
            if len(options) == 1:
                line['ingredient_id'] = options[0]['id']
                line['mapping_status'] = 'exact_name_proposal'
                pending = True
        if line.get('ingredient_id') not in catalog or not line.get('quantity_g'):
            pending = True
        line['line_index'] = line_index
    result['_preparation_pending'] = pending
    return result


def complete_nutrition(row):
    values, basis, unit = nutrients(row['nutrition'])
    return bool(basis and unit == 'g' and all(values[n] is not None for n in WEEK_NUTRIENTS[:5]))


def plain_water_with_unknown_sodium(row):
    facts = obj(row['nutrition'])
    if row['name'] != '물' or facts.get('기준형태') != '무첨가 물':
        return False
    values, basis, unit = nutrients(facts)
    return bool(basis and unit == 'g' and values['sodium_mg'] is None
                and all(values[key] == 0 for key in WEEK_NUTRIENTS[:4]))


def published_recipe_nutrition(ctx, recipe):
    candidate = ctx.get('candidate', {})
    facts = candidate.get('nutrition_per_serving') or {}
    if (recipe['id'] == candidate.get('recipe_id') and candidate.get('nutrition_status') == 'published'
            and not recipe.get('_reviewed_public_reference') and recipe.get('servings')
            and recipe['ingredients'] and all(line.get('ingredient_id') in ctx['ingredients']
                and (line.get('quantity_g') or 0) > 0 for line in recipe['ingredients'])
            and all(facts.get(key) is not None for key in WEEK_NUTRIENTS[:5])):
        return facts
    return None


def needed(recipe, catalog):
    catalog = {**catalog, **recipe.get('_nutrition_overrides', {})}
    published = recipe.get('_published_nutrition_per_serving')
    return bool(recipe.get('_preparation_pending') or recipe.get('servings_status') in {'estimated','needs_review'}
        or not recipe.get('servings') or any(i.get('ingredient_id') not in catalog or not i.get('quantity_g')
        or (not published and not complete_nutrition(catalog[i['ingredient_id']])) for i in recipe['ingredients']))


def food_options(repo, row):
    reviewed = reviewed_food_options(repo, row)
    if complete_nutrition(row): return reviewed
    # Reuse the active-release/rights checks and per-food nutrient reader.
    from .lg_kini_external_nutrition import food_options as lookup
    try: rows = lookup(repo.db, row['name'],ingredient=True,ingredient_category=row.get('category'))
    except Exception:
        # A missing catalog is not zero nutrition or a guessed food mapping.
        # Production schema errors are handled by the scoped endpoint boundary.
        raise ValueError('식품 영양 DB를 조회할 수 없습니다. 다시 확인해 주세요.') from None
    rows=[r for r in rows if r['basis_unit'] == 'g' and
            all(r['nutrition'].get(n) is not None for n in WEEK_NUTRIENTS[:5])]
    return reviewed+rows+raw_food_options(repo,row)


def reviewed_food_options(repo, row):
    """Offer a curated product/form reference; never select it automatically."""
    from .lg_kini_external_nutrition import FOOD_SOURCES
    result=[]
    for ref in obj(row.get('details')).get('nutrition_references', []):
        if not isinstance(ref,dict) or ref.get('scope')!='selected_product_or_form': continue
        food=repo.db.execute('''SELECT f.name,f.category,f.basis_amount,f.basis_unit,f.energy_kcal,
            f.carbohydrate_g,f.protein_g,f.fat_g,f.sodium_mg,f.sugar_g,f.nutrition FROM public.foods f
            JOIN sources.active_data_releases a ON a.release_id=f.release_id
            JOIN sources.releases r ON r.id=a.release_id AND r.source_code=a.source_code
            JOIN sources.registry s ON s.code=a.source_code
            WHERE f.release_id=? AND f.external_id=? AND a.source_code=ANY(?)
              AND (f.nutrition->>'basis_estimate') IS NULL
              AND r.status='published' AND s.rights_status='approved' ''',
            (ref.get('release_id'),ref.get('external_id'),list(FOOD_SOURCES))).fetchone()
        if not food: continue
        food=dict(food);facts={key:number(food.get(key)) for key in WEEK_NUTRIENTS}
        facts['fiber_g']=number(obj(food.get('nutrition')).get('dietary_fiber_g'))
        if food['basis_unit']!='g' or not number(food['basis_amount']) or any(v is None for v in facts.values()):continue
        result.append({'food_id':ref['external_id'],'release_id':ref['release_id'],'name':food['name'],
            'source':'reviewed_product_reference','category':food['category'],
            'basis_amount':number(food['basis_amount']),'basis_unit':'g','nutrition':facts,
            'identity_confirmation_required':True,'ingredient_reference_id':row['id'],
            'identity_relation':'selected_product_or_form','source_url':ref.get('source_url')})
    return result


def raw_food_options(repo,row):
    """Published ingredient facts, not a dish-name/biological equivalence guess.

    A broad catalog group exposes choices, never selects a species or form.
    The user must explicitly identify the actual edible food and weigh it on
    the same raw/cooked basis as the selected official reference.
    """
    release=repo.release('mfds_raw_nutrition')
    if not release:return []
    # These are culinary catalog search groups only; no nutrient/allergy aliases.
    key=label_key(row['name'])
    groups={'새우':{'새우류'},'칵테일새우':{'새우류'},'흰다리새우':{'흰다리새우'},
            # Catalog browsing groups, never an automatic nutrient equivalence.
            '식용유':{'옥수수기름','유채씨기름','쌀겨기름미강유','잇꽃씨기름'}}
    terms=groups.get(key,{key})
    category='조미료류' if key=='소금' else row['category']
    found=repo.db.execute('''SELECT id,name,category,nutrition,details FROM public.ingredients
        WHERE details->>'source'=? AND details->>'release_id'=? AND category=? ORDER BY name,id''',
        ('mfds_raw_nutrition',release['release_id'],category)).fetchall()
    result=[]
    for raw in found:
        raw=dict(raw);parts={label_key(v) for v in raw['name'].split(',')}
        if not parts & terms or not complete_nutrition(raw):continue
        # Compound/prepared foods can contain undeclared coating, sauces or
        # seasonings. They cannot stand in for a single recipe ingredient.
        if key in {'소금','식용유','참깨'}:
            # Pure salt/oil/seeds do not carry a raw/boiled label. Sesame may
            # explicitly be roasted; show its exact form for user confirmation.
            if re.search('양념|혼합|소스|첨가',raw['name']):continue
        elif not parts & {'생것','삶은것','찐것'} or re.search('튀긴|튀김|젓갈|양념|조린|통조림|볶은|염장|훈제',raw['name']):continue
        if terms & {'새우류','흰다리새우'} and '육' not in parts:continue
        details=obj(raw['details']);values,basis,unit=nutrients(raw['nutrition'])
        code=details.get('external_id')
        if not code or unit!='g':continue
        result.append({'food_id':code,'release_id':release['release_id'],'name':raw['name'],
            'source':'mfds_raw_nutrition','category':raw['category'],
            'basis_amount':basis,'basis_unit':unit,'nutrition':values,
            'identity_confirmation_required':True,'ingredient_reference_id':raw['id'],
            'identity_relation':'catalog_group_choice_not_equivalence'})
    return result


class ConfirmedLine(StrictModel):
    line_index: int = Field(ge=0, le=99)
    ingredient_id: str = Field(min_length=1, max_length=160)
    quantity_g: float = Field(gt=0, le=1000000)
    food_id: str | None = Field(default=None, max_length=160)
    food_release_id: str | None = Field(default=None, max_length=160)
    food_identity_confirmed: bool = False


class Confirmation(StrictModel):
    snapshot: str = Field(pattern=r'^[a-f0-9]{64}$')
    recipe_servings: float = Field(gt=0, le=80)
    planned_servings: float = Field(gt=0, le=80)
    confirmed: bool
    lines: list[ConfirmedLine] = Field(min_length=1, max_length=100)


def snapshot(ctx, recipe):
    from .pre_cooking_substitutions import fingerprint
    return fingerprint([ctx['base_scope'], recipe])


def preview_scope(people, stock):
    """Common fields of the ranking and cooking reads. Never send the raw scope."""
    from .pre_cooking_substitutions import fingerprint
    fields = ('id', 'ingredient_id', 'quantity', 'unit', 'quantity_g', 'received_at',
              'expires_on', 'storage_class', 'storage_class_override')
    return fingerprint([people, [[item.get(k) for k in fields] for item in stock]])


def source_preview(recipe, catalog, scope, candidate):
    """Only offer a one-step start for an unambiguous, already portioned original."""
    from .pre_cooking_substitutions import fingerprint
    from .lg_kini_recommendations import reference
    from .recipe_adaptation import compound_ingredient
    lines = recipe['ingredients']
    servings = number(recipe.get('servings'))
    if (not servings or servings <= 0 or not recipe.get('steps') or not 1 <= len(lines) <= 100
            or recipe.get('servings_status') == 'needs_review' or recipe.get('_reviewed_public_reference')):
        return None
    published = published_recipe_nutrition({'candidate':candidate, 'ingredients':catalog}, recipe)
    rows = []
    for line in lines:
        row = catalog.get(line.get('ingredient_id'))
        if (not row or not row.get('name') or (number(line.get('quantity_g')) or 0) <= 0
                or line.get('mapping_status') in {'연결 확인 필요', '기존 연결 확인 필요', 'unreviewed', 'pending'}
                or not (complete_nutrition(row) or (published and plain_water_with_unknown_sodium(row)))):
            return None
        rows.append(row)
    facts = [[r['id'], r['name'], r.get('storage_type'), r['nutrition']] for r in rows]
    stamp = fingerprint([scope, reference(recipe), recipe['name'], recipe['steps'], servings,
                         recipe.get('servings_status'), lines, facts])
    return {'snapshot':stamp, 'names':[r['name'] for r in rows],
            'label_checks':list(dict.fromkeys(r['name'] for r in rows if r.get('label_check') or compound_ingredient(r)))}


def preview_confirmation(ctx, stamp):
    """Rebuild from locked server inputs. A preview cannot supply new IDs or quantities."""
    from .pre_cooking_substitutions import fingerprint
    from .recipe_adaptation import AdaptationUnavailable
    recipe = ctx['raw_recipe']
    preview = source_preview(recipe, ctx['ingredients'], preview_scope(ctx['people'], ctx['stock']), ctx['candidate'])
    if not preview or fingerprint([ctx['recommendation']['id'], preview['snapshot']]) != stamp:
        raise AdaptationUnavailable('preparation_refresh_required', '재료나 식사 정보가 바뀌었어요. 최신 분량을 확인해 주세요.')
    count = ctx['servings']
    return {'confirmed':True, 'snapshot':snapshot(ctx, ctx['recipe']),
            'recipe_servings':count, 'planned_servings':count,
            'lines':[{'line_index':index, 'ingredient_id':line['ingredient_id'],
                      'quantity_g':line['quantity_g'] * count / recipe['servings']}
                     for index, line in enumerate(recipe['ingredients'])]}


def form(repo, ctx, recipe, *, selected=False):
    from .recipe_adaptation import compound_ingredient
    catalog = ctx['ingredients']
    published = published_recipe_nutrition(ctx, recipe)
    rows = []
    label_checks = []
    for index, line in enumerate(recipe['ingredients']):
        options = mapping_options(line, catalog, ctx.get('mapping_index'))
        label_checks.extend(row['name'] for row in options if compound_ingredient(row))
        rows.append({'line_index': index, 'name': line['name'], 'original_text': line.get('original_text'),
              'quantity_status':line.get('quantity_status'), 'quantity_basis':line.get('quantity_basis'),
            'quantity_g': line.get('quantity_g'), 'original_quantity': line.get('quantity'), 'original_unit': line.get('unit'),
            'ingredient_id': line.get('ingredient_id') if line.get('ingredient_id') in catalog else
                options[0]['id'] if len(options) == 1 else None,
            'ingredient_options': [{'ingredient_id': r['id'], 'name': r['name'],
                'nutrition_selection_required': not complete_nutrition(r),
                'use_recipe_water_nutrition': bool(published and plain_water_with_unknown_sodium(r))} for r in options]})
    return {'recipe_id': recipe['id'], 'name': recipe['name'], 'snapshot': snapshot(ctx, recipe),
            'recipe_servings': recipe.get('servings'), 'servings_status': recipe.get('servings_status'),
            'planned_servings': ctx['servings'], 'lines': rows, 'steps': recipe['steps'],
            'published_nutrition_available': bool(published), 'label_checks':list(dict.fromkeys(label_checks)),
            'target': 'alternative' if selected else 'source'}


def materialize(repo, ctx, recipe, data):
    value = Confirmation.model_validate(data)
    if value.confirmed is not True or value.snapshot != snapshot(ctx, recipe):
        raise ValueError('가족·레시피 정보가 바뀌었습니다. 실제 사용량을 다시 확인해 주세요.')
    indices = [l.line_index for l in value.lines]
    if sorted(indices) != list(range(len(recipe['ingredients']))):
        raise ValueError('빠짐없이 모든 재료의 실제 식품과 사용량을 확인해 주세요.')
    published = published_recipe_nutrition(ctx, recipe)
    if published and any(chosen.ingredient_id != recipe['ingredients'][chosen.line_index]['ingredient_id']
                         or chosen.food_id is not None for chosen in value.lines):
        published = None
    scale = value.recipe_servings / recipe['servings'] if published else None
    unchanged = published is not None and all(isclose(
        chosen.quantity_g, recipe['ingredients'][chosen.line_index]['quantity_g'] * scale,
        rel_tol=0, abs_tol=1e-6) for chosen in value.lines)
    result = deepcopy(recipe); overrides = {}
    for chosen in value.lines:
        original = recipe['ingredients'][chosen.line_index]
        options = mapping_options(original, ctx['ingredients'], ctx.get('mapping_index'))
        row = next((r for r in options if r['id'] == chosen.ingredient_id), None)
        if row is None:
            raise ValueError('기존 재료와 연결 근거가 있는 식자재를 선택해 주세요.')
        line = result['ingredients'][chosen.line_index]
        line.update(ingredient_id=row['id'], quantity_g=chosen.quantity_g, name=row['name'], declared_name=original['name'],
                    mapping_status='user_confirmed', quantity=chosen.quantity_g, unit='g')
        recipe_water = published is not None and plain_water_with_unknown_sodium(row)
        if chosen.food_id is not None or (not unchanged and not recipe_water and not complete_nutrition(row)):
            option = next((r for r in food_options(repo, row) if r['food_id'] == chosen.food_id
                           and r['release_id'] == chosen.food_release_id), None)
            if option is None: raise ValueError('실제로 사용할 식품의 영양 DB 항목을 확인해 주세요.')
            if option.get('identity_confirmation_required') and chosen.food_identity_confirmed is not True:
                raise ValueError('실제 식품의 종류·가식부·생것/익힌 형태와 계량 기준을 확인해 주세요.')
            nutrition = {**option['nutrition'], 'basis_amount': option['basis_amount'], 'basis_unit': option['basis_unit']}
            previous = overrides.get(row['id'])
            if previous and previous['nutrition'] != nutrition:
                raise ValueError('같은 식자재의 식품 선택이 서로 다릅니다.')
            overrides[row['id']] = {**row, 'nutrition': nutrition}
            line['nutrition_reference'] = {k: option[k] for k in ('food_id', 'release_id', 'name', 'source')}
    water_sodium_unknown = False
    if published and not unchanged:
        from .lg_kini_cooking import adjusted_recipe_nutrition, ingredient_deltas, ingredient_weights
        catalog = ctx['ingredients']
        original = ingredient_weights(recipe['ingredients'], scale)
        actual = ingredient_weights(result['ingredients'])
        changed = ingredient_deltas(original, actual)
        water_sodium_unknown = any(plain_water_with_unknown_sodium(catalog[key]) for key in changed)
        source = {'ingredients': recipe['ingredients'], 'servings': recipe['servings'],
                  'nutrition_per_serving': published}
        totals, _ = adjusted_recipe_nutrition(source, value.recipe_servings, actual, catalog)
        published = {key: round(amount / value.recipe_servings, 4) if amount is not None else None
                     for key, amount in totals.items()}
    result.update(servings=value.recipe_servings, servings_status='user_confirmed', _preparation_pending=False,
                  _nutrition_overrides=overrides, _planned_servings=value.planned_servings,
                  _published_nutrition_per_serving=published, _water_sodium_unknown=water_sodium_unknown)
    return result, value.model_dump()


def apply_token(repo, ctx, recipe, token, cache):
    from .pre_cooking_substitutions import get
    stored = get(cache, 'preparation', token)
    if stored['base_scope'] != ctx['base_scope'] or stored['recipe_id'] != recipe['id']:
        raise ValueError('가족 또는 레시피가 변경됐습니다. 재료를 다시 확인해 주세요.')
    return materialize(repo, ctx, recipe, stored['confirmation'])[0]


def prepared_nutrition_per_serving(repo, recipe, catalog):
    published = recipe.get('_published_nutrition_per_serving')
    if published is not None:
        return published
    from .lg_kini_cooking import cooking_nutrition
    nutrition, _ = cooking_nutrition(
        repo, {'ingredients': recipe['ingredients'], 'planned_servings': recipe['servings']},
        ingredient_catalog={**catalog, **recipe.get('_nutrition_overrides', {})})
    return nutrition


def endpoint(repo, request_id, recipe_id, *, action='inspect', target='source', selection_token=None,
             preparation_token=None, confirmation=None, line_index=None, ingredient_id=None, cache=None):
    from .pre_cooking_substitutions import context, get, put, selected_item
    source_token = preparation_token if target == 'alternative' else None
    ctx = context(repo, request_id, recipe_id, allow_pending=True, preparation_token=source_token, cache=cache,
                  include_recipe_candidates=target == 'alternative')
    recipe = ctx['recipe']
    if target == 'alternative':
        data = get(cache, 'selection', selection_token)
        item = selected_item(ctx, data, repo)
        if item is None: raise ValueError('대체 후보를 다시 선택해 주세요.')
        recipe = item['variant']
    elif target != 'source': raise ValueError('확인할 조리안을 선택해 주세요.')
    if action == 'inspect': return {'status': 'preparation_required', 'preparation': form(repo, ctx, recipe, selected=target=='alternative')}
    if action == 'foods':
        if type(line_index) is not int or not 0 <= line_index < len(recipe['ingredients']): raise ValueError()
        row = next((r for r in mapping_options(recipe['ingredients'][line_index], ctx['ingredients'], ctx.get('mapping_index')) if r['id'] == ingredient_id), None)
        if row is None: raise ValueError('현재 재료에 연결 가능한 식품을 선택해 주세요.')
        return {'status': 'nutrition_options', 'options': food_options(repo, row)}
    if action != 'confirm': raise ValueError('확인 단계를 선택해 주세요.')
    prepared, confirmed = materialize(repo, ctx, recipe, confirmation)
    # Preparation identifies a food/amount; it is never allergy clearance.
    token = put(cache, 'preparation', {'base_scope': ctx['base_scope'], 'recipe_id': recipe['id'], 'confirmation': confirmed})
    return {'status': 'preparation_confirmed', 'preparation_token': token,
            'recipe': {k: prepared[k] for k in ('id','name','ingredients','servings','steps')},
            'nutrition_per_serving': prepared_nutrition_per_serving(repo, prepared, ctx['ingredients']),
            'planned_servings': prepared['_planned_servings']}
