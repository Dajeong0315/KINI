"""Reviewed compact recommendation storage; runtime/API objects remain compatible.

No schema changes, remote calls, or implicit writes occur on reads.
"""
from copy import deepcopy
import json
import os
from uuid import uuid4

CONDITION_KEYS = ('meal_type', 'cook_time_limit_minutes', 'menu', 'purchase_allowed',
                  'nutrition_focus', 'ingredient_rules', 'excluded_catalog_recipe_ids', 'target_recipe_id')
CANDIDATE_KEYS = {'id', 'recipe_id', 'name', 'reason', 'adjustments', 'review', 'overrides'}
OUTCOME_KEYS = ('status', 'rules_version', 'ranking_source', 'warnings', 'ai_status', 'message',
                'requires_confirmation', 'ai_error_code', 'processing_stage')
FIELD_NAMES = {'desired_menu':'menu', 'cuisine':'menu', 'required_ingredients':'ingredient_rules',
               'featured_ingredients':'ingredient_rules', 'excluded_ingredients':'ingredient_rules',
               'ingredient_preferences':'ingredient_rules', 'storage_priority':'ingredient_rules',
               'inventory_recipe_external_id':'target_recipe_id'}


def enabled():
    return os.getenv('KINI_PRIVATE_STORAGE_VERSION') == 'compact_v2'


def conditions_for_runtime(value, account_id, participant_ids):
    from .recommendation_conditions import compact_conditions
    from .lg_kini_repository import obj
    raw = obj(value)
    data = compact_conditions({k:v for k,v in raw.items() if k != '_outcome'})
    # Stored scope columns are authoritative; JSON can never override them.
    data['household_id'] = str(account_id)
    data['participant_ids'] = list(participant_ids)
    return data


def conditions_for_storage(value, ingredients=None):
    from .recipe_combinations import canonical
    if 'menu' in value:
        return {key:deepcopy(value[key]) for key in CONDITION_KEYS}
    lookup = {}
    for identifier, row in (ingredients or {}).items():
        lookup.setdefault(canonical(row['name']), []).append(identifier)
    preferences = {canonical(rule['name']):rule for rule in value.get('ingredient_preferences', [])}
    required = {canonical(name) for name in value.get('required_ingredients', [])}
    main = {canonical(name) for name in value.get('featured_ingredients', [])}
    excluded = {canonical(name) for name in value.get('excluded_ingredients', [])}
    labels = [*value.get('excluded_ingredients', []), *value.get('featured_ingredients', []),
              *value.get('required_ingredients', []), *(r['name'] for r in preferences.values())]
    rules = []; seen = set()
    for name in labels:
        key = canonical(name)
        if key in seen:
            continue
        seen.add(key)
        pref = preferences.get(key, {})
        possible = lookup.get(key, [])
        identifier = pref.get('ingredient_id') or (possible[0] if len(possible) == 1 else None)
        rules.append({'ingredient_id':identifier, 'name':name,
                      'role':'exclude' if key in excluded else 'main' if key in main else 'required' if key in required else 'optional',
                      'priority':deepcopy(pref.get('priority')) if key not in excluded else None})
    return {'meal_type':value['meal_type'], 'cook_time_limit_minutes':value.get('cook_time_limit_minutes'),
            'menu':{'name':value.get('desired_menu'), 'cuisine':value.get('cuisine')},
            'purchase_allowed':value.get('purchase_allowed', False), 'nutrition_focus':list(value.get('nutrition_focus', [])),
            'ingredient_rules':rules, 'excluded_catalog_recipe_ids':list(value.get('excluded_catalog_recipe_ids', [])),
            'target_recipe_id':value.get('inventory_recipe_external_id')}


def changed_for_storage(keys):
    return list(dict.fromkeys(FIELD_NAMES.get(key, key) for key in keys if FIELD_NAMES.get(key, key) in CONDITION_KEYS))


def changed_for_runtime(before, after):
    fields = ('cook_time_limit_minutes', 'purchase_allowed', 'required_ingredients', 'featured_ingredients',
              'excluded_ingredients', 'nutrition_focus', 'cuisine', 'desired_menu', 'ingredient_preferences',
              'excluded_catalog_recipe_ids', 'inventory_recipe_external_id')
    return [key for key in fields if before.get(key) != after.get(key)]


def candidates_for_storage(candidates, warnings):
    parent = list(dict.fromkeys(warnings or [])); result = []
    for item in candidates:
        refs = []
        for warning in item.get('warnings', []):
            if not isinstance(warning, str):
                raise ValueError('추천 경고 형식을 확인해 주세요.')
            if warning not in parent:
                parent.append(warning)
            refs.append(parent.index(warning) + 1)
        changes = deepcopy(item.get('adjustments', []))
        overrides = None
        # Applied recipes retain their actual quantities, nutrition and instructions.
        if changes:
            overrides = {key:deepcopy(item[key]) for key in ('ingredients', 'nutrition_per_serving', 'servings', 'steps')}
        can_start = item.get('can_start_cooking')
        result.append({'id':item.get('id') or str(uuid4()),
                       'recipe_id':item.get('catalog_recipe_id') or item['recipe_id'], 'name':item['name'],
                       'reason':item.get('recommendation_reason'), 'adjustments':changes,
                       'review':{'required':bool(item.get('requires_confirmation')),
                                 'can_start':can_start if type(can_start) is bool else False,
                                 'warning_refs':refs, 'conflicts':deepcopy(item.get('allergen_conflicts', []))},
                       'overrides':overrides})
    return result, parent


def hydrate_candidates(repo, stored, warnings, conditions, *, inputs=None):
    from .lg_kini_repository import obj, number, recipe_ingredient_ids
    from .lg_kini_cooking import ingredient_based_recipes
    from .lg_kini_recommendations import reference, stock_for, fiber_from_ingredients
    modern = [item for item in stored if isinstance(item, dict) and set(item) == CANDIDATE_KEYS]
    if not modern:
        if stored:
            raise ValueError('추천 후보 저장 형식을 확인해 주세요.')
        return []
    if len(modern) != len(stored):
        raise ValueError('추천 후보 저장 형식이 섞여 있어요.')
    if inputs is None:
        rows = repo.recipes(ids=list(dict.fromkeys(item['recipe_id'] for item in stored)))
        extra_ids = {line.get('ingredient_id') for item in stored for line in (item.get('overrides') or {}).get('ingredients',[]) if line.get('ingredient_id')}
        ingredient_ids = recipe_ingredient_ids(rows) | extra_ids
        ingredient_catalog = repo.ingredients(include_images=False, ids=sorted(ingredient_ids)) if ingredient_ids else {}
        stock = repo.inventory() if rows else []
    else:
        rows, ingredient_catalog, stock = inputs
    catalog = {row['id']:row for row in ingredient_based_recipes(rows, ingredient_catalog)}
    result = []
    for rank, item in enumerate(stored, 1):
        review = obj(item['review'])
        if set(review) != {'required','can_start','warning_refs','conflicts'} or type(review['required']) is not bool:
            raise ValueError('추천 안전 확인 형식을 확인해 주세요.')
        refs = review.get('warning_refs', [])
        if (not isinstance(refs, list) or any(type(index) is not int or not 1 <= index <= len(warnings) for index in refs)):
            raise ValueError('추천 경고 연결을 확인해 주세요.')
        selected_warnings = [warnings[index-1] for index in refs]
        recipe = catalog.get(item['recipe_id']); changes = deepcopy(item['adjustments'])
        conflicts = deepcopy(review.get('conflicts', []))
        can_start = review.get('can_start') is True and not conflicts and recipe is not None
        if review.get('can_start') is not True and not conflicts:
            selected_warnings.append('저장된 후보의 조리 가능 여부를 다시 확인해 주세요.')
        if recipe:
            ref = reference(recipe)
            basis = recipe['nutrition_basis']
            scale = number(basis.get('amount')) if basis.get('unit') == 'serving' else None
            nutrition = {key:(value / scale if value is not None and scale else None)
                         for key,value in recipe['nutrition'].items()}
            if nutrition.get('fiber_g') is None and recipe.get('nutrition_status') != 'estimated':
                nutrition['fiber_g'] = fiber_from_ingredients(recipe,ingredient_catalog)
            inventory = stock_for(recipe, stock, len(conditions['participant_ids']), storage_catalog=ingredient_catalog)
            value = {**recipe, 'nutrition_per_serving':nutrition, 'stock_status':inventory['status'],
                     'recipe_ref':ref, 'source':ref, 'catalog_release_id':recipe['release_id']}
        else:
            value = {'ingredients':[], 'steps':[], 'nutrition_per_serving':{}, 'servings':None,
                     'stock_status':'unverified', 'recipe_ref':{'id':item['recipe_id']},
                     'source':{'id':item['recipe_id']}, 'catalog_release_id':None}
            selected_warnings.append('현재 활성 레시피에서 참조를 확인할 수 없어요.')
        overrides = item.get('overrides')
        if overrides is not None:
            if not isinstance(overrides, dict) or set(overrides) != {'ingredients','nutrition_per_serving','servings','steps'}:
                raise ValueError('적용된 조리 변경값을 확인해 주세요.')
            value.update(deepcopy(overrides))
            if recipe:
                actual = {**recipe, 'ingredients':value['ingredients'], 'servings':value['servings']}
                value['stock_status'] = stock_for(actual,stock,len(conditions['participant_ids']),storage_catalog=ingredient_catalog)['status']
        if not conditions.get('purchase_allowed') and value['stock_status'] != 'complete':
            can_start = False
        required = review.get('required') is not False or not can_start
        result.append({**value, 'id':item['id'], 'rank':rank, 'name':item['name'],
                       'recipe_id':item['recipe_id'], 'catalog_recipe_id':item['recipe_id'],
                       'candidate_key':'catalog:'+item['recipe_id'], 'recommendation_reason':item.get('reason'),
                       'catalog_reference_status':'current' if recipe else 'archived_unavailable',
                       'adjustments':changes, 'can_start_cooking':can_start, 'allergen_conflicts':conflicts,
                       'requires_confirmation':required, 'warnings':list(dict.fromkeys(selected_warnings)),
                       'data_quality':'confirmation_required' if required else 'verified',
                       'inventory_usage':[], 'purchase_missing_g':None, 'required_ingredients_verified':True,
                       'featured_ingredient_evidence':[]})
    return result


def outcome_for_row(row):
    status = row.get('status')
    active = any(item.get('can_start_cooking') is True for item in row.get('candidates', []))
    if status == 'completed':
        status = 'recommendations_available' if active else 'no_safe_recommendation'
    elif status in {'failed', 'provider_timeout', 'processing'}:
        status = 'api_error'
    elif status not in {'no_safe_recommendation', 'api_error'}:
        status = 'api_error'
    return {'status':status, 'warnings':list(row.get('warnings') or []),
            'requires_confirmation':any(item.get('requires_confirmation') for item in row.get('candidates', [])),
            'ranking_source':'stored_local_result',
            **({'ai_error_code':'provider_timeout'} if row.get('status') == 'provider_timeout' else {})}


def read_outcome(repo, row):
    from .lg_kini_repository import obj
    fallback = outcome_for_row(row)
    # Account-scoped execution metadata is distinct from immutable request conditions.
    log = repo.db.execute("""SELECT details FROM kini_private.operation_logs WHERE account_id=?
        AND event_name IN ('recommendation_execution','recommendation_execution_migrated')
        AND details->>'recommendation_id'=? ORDER BY created_at DESC,id DESC LIMIT 1""",
        (repo.account_id,row['id'])).fetchone()
    if log:
        details = obj(log['details'])
        fallback.update({key:details[key] for key in OUTCOME_KEYS if key in details and key not in {'warnings','status'}})
        if row.get('status') == 'failed' and details.get('status') in {'privacy_blocked','stale_unvalidated','api_error'}:
            fallback['status'] = details['status']
    fallback['warnings'] = list(row.get('warnings') or [])
    fallback['requires_confirmation'] = bool(fallback.get('requires_confirmation')) or any(
        item.get('requires_confirmation') for item in row.get('candidates', []))
    # A historical successful execution cannot authorize a candidate lacking safety review.
    if fallback.get('status') == 'recommendations_available' and not any(
            item.get('can_start_cooking') is True for item in row.get('candidates', [])):
        fallback['status'] = 'no_safe_recommendation'
    return fallback
