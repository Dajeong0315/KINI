"""Explicit cooking/inventory transactions using existing v2 JSON columns.

Imported by the opt-in adapter only. No live migration/seed/deployment commands.
Every write is scoped to one account, serialized and replay checked.
"""
from .meal_storage import items_json
from .cooking_storage import compact_storage, decode_row, insert_cooking, update_ingredients
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from math import isclose
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from .lg_kini_repository import uid,obj,number,nutrients,WEEK_NUTRIENTS,meal_snapshot
from .lg_kini_ids import entity_id
from .private_ids import inventory_item_id, inventory_event_id, cooking_id, canonical_private_storage
from .private_nonces import nonce_uuid, nonce_storage, server_key, inventory_nonce
from .unit_conversion import SI, inventory_mass_basis, inventory_mass_rules

UNMEASURED_KEY = '_unmeasured_recipe_ingredients'


def digest(value):
    return sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def lock_account(repo, *, profiles=False):
    statements=[('SELECT id FROM kini_private.accounts WHERE id=? FOR UPDATE',(repo.account_id,)),
                ('SELECT pg_advisory_xact_lock(hashtextextended(?,81202))',(repo.account_id,))]
    if profiles:
        # Profile edits also take row locks. Keep the same lock order in one flight.
        statements.append(('SELECT id FROM kini_private.members WHERE account_id=? ORDER BY id FOR UPDATE',
                           (repo.account_id,)))
    if callable(getattr(repo.db,'read_batch',None)):
        # Pipeline preserves server execution order: row lock, then journal lock.
        repo.db.read_batch(statements)
    else:
        for query,args in statements: repo.db.execute(query,args).fetchall()


def cooking_nonce(draft):
    return nonce_uuid(draft.get('request_key') or draft['id'])


def canonical_cooking_reference(repo, identifier):
    value=cooking_id(identifier)
    if value.startswith('CS') and not canonical_private_storage():
        raise ValueError('현재 조리 식별자 형식을 확인해 주세요.')
    if canonical_private_storage() and not value.startswith('CS'):
        row=repo.db.execute('SELECT id FROM kini_private.cooking_sessions WHERE account_id=? AND request_key=?',
            (repo.account_id,nonce_storage(value))).fetchone()
        if not row: raise PermissionError()
        return str(row['id'])
    return value


def _owned_recipe(repo, draft):
    resolver = getattr(repo, 'owned_cooking_recipe', None)
    value = resolver(draft['id']) if callable(resolver) else None
    # Recheck the identity if the saved session changed between the two reads.
    return value if value and value['id'] == draft['recipe_ref'].get('id') else None


def cooking_draft(repo, identifier):
    """Authorize the session once. Dialogue and review need no meal or display totals."""
    identifier=cooking_id(identifier)
    if identifier.startswith('CS') and not canonical_private_storage():
        raise ValueError('현재 조리 식별자 형식을 확인해 주세요.')
    if canonical_private_storage() and not identifier.startswith('CS'):
        row=repo.db.execute('SELECT * FROM kini_private.cooking_sessions WHERE account_id=? AND request_key=?',
            (repo.account_id,nonce_storage(identifier))).fetchone()
    else:
        row=repo.db.execute('SELECT * FROM kini_private.cooking_sessions WHERE account_id=? AND id=?',
            (repo.account_id,identifier)).fetchone()
    if not row: raise PermissionError()
    return _decode_draft(repo, row)


def _decode_draft(repo, row, recipe=None):
    result=decode_row(row)
    result['id']=uid(result['id']); result['ingredients']=obj(result['ingredients'],list); result['recipe_ref']=obj(result['recipe_ref'])
    if recipe is not None and recipe['id'] != result['recipe_ref']['id']:
        raise ValueError('조리 레시피를 다시 확인해 주세요.')
    if set(result['recipe_ref'])=={'id'}:
        rows=[recipe] if recipe is not None else repo.recipes(ids=[result['recipe_ref']['id']])
        recipe = rows[0] if rows else _owned_recipe(repo, result)
        if recipe:
            from .lg_kini_recommendations import reference
            result['recipe_ref']=reference(recipe)
            if not rows:
                # Existing clients use session steps before the general active
                # catalog endpoint; an inactive owned recipe must stay bounded.
                result['steps']=recipe['steps']
                result['instructions_status']='linked' if recipe['steps'] else 'unavailable'
    for index,line in enumerate(result['ingredients']):
        if 'id' not in line:line['id']=str(uuid5(UUID(cooking_nonce(result)),'ingredient/'+str(index)))
    ingredients = result['ingredients']
    result['unmeasured_ingredients'] = obj(ingredients[0].get(UNMEASURED_KEY), list) if ingredients else []
    result['recipe_id']=result['recipe_ref']['id']; result['household_id']=repo.account_id
    result['planned_servings']=number(result['planned_servings'])
    result['request_id']=uid(result['recommendation_id']) if result['recommendation_id'] else None
    from .lg_kini_cooking_review import stored_review
    result['cooking_review'] = stored_review(result)
    return result, recipe


def session(repo, identifier):
    result, _ = cooking_draft(repo, identifier)
    meals=repo.db.execute('SELECT id FROM kini_private.meals WHERE account_id=? AND save_request_key=? ORDER BY id',
        (repo.account_id,server_key(cooking_nonce(result)))).fetchall()
    result['meal_record_id']=entity_id(meals[0]['id']) if meals else None
    return _session_view(repo, result)


def _session_view(repo, result, *, recommendation=None):
    from .pre_cooking_substitutions import effective_steps, stored_plan
    changed_steps = effective_steps(result)
    if changed_steps is not None:
        result['steps'] = changed_steps
        result['instructions_status'] = 'linked' if changed_steps else 'changed_plan_review_required'
    if result['cooking_review']:
        review = result['cooking_review']
        result['effective_ingredients'] = review['usage']
        total_servings = sum(p['servings'] for p in review['portions'])
        result['nutrition_per_serving'] = {n: (sum(p['nutrition'][n] for p in review['portions']) / total_servings
            if total_servings > 0 and all(p['nutrition'][n] is not None for p in review['portions']) else None)
            for n in WEEK_NUTRIENTS}
    elif changed_steps:
        result['nutrition_per_serving'] = stored_plan(result)['nutrition_per_serving']
        result['nutrition_source'] = 'confirmed_cooking_plan'
    else:
        result['nutrition_per_serving'], result['nutrition_source'] = cooking_nutrition(
            repo, result, use_published_default=changed_steps is None, recommendation=recommendation)
    result['family_plans'] = (stored_plan(result) or {}).get('family_plans', [])
    return result


def cooking_ingredient_lines(draft):
    return [*draft['ingredients'], *draft.get('unmeasured_ingredients', [])]


def recipe_candidate(recommendation, ref):
    return next((candidate for candidate in recommendation['candidates']
                 if ref and candidate.get('recipe_ref') == ref and number(candidate.get('servings'))
                 and candidate.get('nutrition_per_serving')), None)


def meal_menu_name(draft, recommendation, member_id):
    from .pre_cooking_substitutions import stored_plan
    plan = stored_plan(draft) or {}
    if member_id not in plan.get('family_original_member_ids', []):
        return draft['menu_name']
    original = next((candidate.get('name') for candidate in recommendation['candidates']
                     if (candidate.get('recipe_ref') == draft['recipe_ref'] or
                         candidate.get('recipe_id') == draft['recipe_ref'].get('id')) and candidate.get('name')), None)
    return plan.get('family_original_menu_name') or original or draft['menu_name']


def ingredient_weights(lines, scale=1, *, key_field='ingredient_id'):
    weights = {}
    for line in lines:
        key = line[key_field]
        previous = weights.get(key, 0.0)
        weight = number(line.get('quantity_g'))
        weights[key] = previous + weight * scale if previous is not None and weight is not None else None
    return weights


def recipe_nutrition_basis(candidate, servings):
    if candidate is None:
        return {}, dict.fromkeys(WEEK_NUTRIENTS, 0.0)
    weights = ingredient_weights(candidate['ingredients'], servings / candidate['servings'])
    totals = {key: amount * servings if (amount := number(candidate['nutrition_per_serving'].get(key))) is not None else None
              for key in WEEK_NUTRIENTS}
    return weights, totals


def ingredient_deltas(original, actual, unknown_deltas=None):
    changes = {}
    for key in dict.fromkeys((*original, *actual)):
        before, after = original.get(key, 0), actual.get(key, 0)
        if before is None and after is None:
            delta = unknown_deltas.get(key) if unknown_deltas is not None else 0
        else:
            delta = after - before if before is not None and after is not None else None
        if delta is None or not isclose(delta, 0, abs_tol=1e-6):
            changes[key] = delta
    return changes


def _apply_grams(totals, changes, catalog, cache):
    """Use one nutrient basis for recipe weights and subsequent signed changes."""
    for key, delta in changes.items():
        if delta == 0:
            continue
        if key not in cache:
            row = catalog.get(key)
            cache[key] = nutrients(row['nutrition']) if row else ({}, None, None)
        facts, basis, unit = cache[key]
        for nutrient, current in totals.items():
            if current is None:
                continue
            value = facts.get(nutrient) if basis and unit == 'g' else None
            if value == 0:
                continue
            totals[nutrient] = current + value * delta / basis if value is not None and delta is not None else None


def _per_serving(weights, servings, catalog, cache):
    if not servings or not weights:
        return dict.fromkeys(WEEK_NUTRIENTS)
    totals = dict.fromkeys(WEEK_NUTRIENTS, 0.0)
    _apply_grams(totals, weights, catalog, cache)
    return {key: round(value / servings, 4) if value is not None else None for key, value in totals.items()}


def ingredient_based_recipes(recipes, catalog):
    """Replace estimates with the same gram calculation used at cooking start.

    Keep published nutrition intact. Cache only decoded ingredient facts from
    this read, so revalidation never inherits the previous catalog.
    """
    result, cache = [], {}
    for recipe in recipes:
        if recipe.get('nutrition_status') == 'estimated':
            lines = recipe['ingredients']
            weights = ingredient_weights(lines)
            if (any(not key or not grams for key, grams in weights.items())
                    or any(line.get('mapping_status') in {'연결 확인 필요', '기존 연결 확인 필요', 'unreviewed', 'pending'}
                           for line in lines)):
                weights = {}
            facts = _per_serving(weights, number(recipe.get('servings')), catalog, cache)
            recipe = {**recipe, 'nutrition': facts, 'nutrition_basis': {'amount': 1, 'unit': 'serving'}}
        result.append(recipe)
    return result


def adjusted_recipe_nutrition(candidate, servings, actual, catalog, *, remaining=1, unknown_deltas=None):
    """Apply only ingredient differences to the pinned recipe nutrition."""
    original, totals = recipe_nutrition_basis(candidate, servings)
    if original and all(actual.get(key, 0) == 0 for key in original):
        candidate = None
        original, totals = recipe_nutrition_basis(candidate, servings)
    changes = ingredient_deltas(original, actual, unknown_deltas)
    _apply_grams(totals, changes, catalog, {})
    source = 'cooking_ingredients'
    if candidate:
        source = candidate.get('nutrition_source', 'published_recipe')
        if changes:
            source += '_adjusted'
    return ({key: max(0, value) * remaining if value is not None and value >= -1e-6 else None
             for key, value in totals.items()}, source)


def cooking_nutrition(repo, draft, *, use_published_default=True, ingredient_catalog=None, recommendation=None):
    servings = draft.get('planned_servings')
    lines = cooking_ingredient_lines(draft)
    if not servings or not lines:
        return dict.fromkeys(WEEK_NUTRIENTS), 'cooking_ingredients'
    candidate = (recipe_candidate(recommendation or repo.recommendation(draft['request_id']), draft['recipe_ref'])
                 if use_published_default and draft.get('request_id') else None)
    if candidate and candidate.get('nutrition_status') == 'estimated':
        candidate = None
    actual = ingredient_weights(lines)
    original, totals = recipe_nutrition_basis(candidate, servings)
    if candidate and not ingredient_deltas(original, actual):
        return {key: round(v / servings, 4) if v is not None else None for key, v in totals.items()}, 'published_recipe'
    from .pre_cooking_substitutions import effective_catalog
    catalog = effective_catalog(repo, draft) if ingredient_catalog is None else ingredient_catalog
    return _per_serving(actual, servings, catalog, {}), 'cooking_ingredients'


def missing_cooking_weights(ingredients):
    return [{'line_index': index, 'name': line['name'],
             'optional': bool(line.get('ingredient_id') and
                              str(line.get('original_text') or '').rstrip(' .)').endswith(('적당량', '약간')))}
            for index, line in enumerate(ingredients)
            if line.get('quantity_g') is None]


class CookingWeightError(ValueError):
    pass


def create(repo,data):
    if 'confirmation_token' in data or 'preparation_token' in data or 'preparation' in data:
        from .pre_cooking_substitutions import start
        from flask import current_app, has_app_context
        cache = current_app.config.get('B_PRE_COOKING_CACHE') if has_app_context() else None
        return start(repo, data, cache=cache)
    if set(data)-{'recommendation_request_id','recipe_id','confirmed','missing_weights_g'} or data.get('confirmed') is not True:
        raise ValueError()
    recommendation=repo.recommendation(data['recommendation_request_id'])
    if recommendation['status']!='completed': raise ValueError('추천을 다시 요청해 주세요.')
    candidate=next((c for c in recommendation['candidates'] if c.get('recipe_id')==data['recipe_id']),None)
    if candidate is None: raise ValueError()
    if obj(candidate.get('recipe_ref')).get('source') == '10000recipe':
        raise CookingWeightError('실제 사용할 식품·중량과 인분을 먼저 확인해 주세요.')
    if candidate.get('can_start_cooking') is False:
        raise ValueError('알레르기 충돌 재료가 있어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요.')
    from .lg_kini_recommendations import recommend
    ref=candidate['recipe_ref']
    servings=len(set(recommendation['participant_ids']))
    if not servings: raise ValueError()
    lines = candidate['ingredients']
    recipe_servings = number(candidate.get('servings'))
    if not recipe_servings or not lines:
        raise CookingWeightError('레시피의 인분과 재료를 먼저 확인해 주세요.')
    scale = servings / recipe_servings
    missing = missing_cooking_weights(lines)
    if any(not lines[line['line_index']].get('ingredient_id') for line in missing):
        raise CookingWeightError('중량이 없는 재료의 식자재 연결을 먼저 확인해 주세요.')
    entered = data.get('missing_weights_g', {})
    required_keys = {str(line['line_index']) for line in missing if not line['optional']}
    allowed_keys = {str(line['line_index']) for line in missing}
    if not isinstance(entered, dict) or not required_keys <= entered.keys() <= allowed_keys:
        raise CookingWeightError('레시피에 중량이 없는 재료의 이번 조리 사용량을 입력해 주세요.')
    if any(type(value) not in (int, float) or not 0 <= value <= 10000 for value in entered.values()):
        raise CookingWeightError('사용량은 0~10,000g 사이로 입력해 주세요.')
    ingredients, unmeasured = [], []
    for index, line in enumerate(lines):
        grams = entered.get(str(index)) if line.get('quantity_g') is None else line['quantity_g'] * scale
        if grams is None:
            unmeasured.append({'ingredient_id': line['ingredient_id'], 'name': line['name'], 'quantity_g': None})
            continue
        ingredients.append({'id': str(uuid4()), 'ingredient_id': line['ingredient_id'], 'name': line['name'],
                            'quantity': grams, 'unit': 'g', 'quantity_g': grams})
    if not ingredients:
        raise CookingWeightError('조리를 시작하려면 재료 한 가지 이상의 사용량을 입력해 주세요.')
    if unmeasured:
        # The DB validates every ingredient row as a numeric amount, so retain
        # unmeasured lines separately inside the existing snapshot JSON.
        ingredients[0][UNMEASURED_KEY] = unmeasured
    with repo.db:
        lock_account(repo, profiles=True)
        # One current safety/stock check under the locks. No meal history ranking.
        latest=recommend(repo,recommendation['conditions'],only_recipe_id=candidate['catalog_recipe_id'],
                         ranker=lambda req,result:result, revalidate_only=True)
        if not latest['recommendations'] or latest['recommendations'][0].get('can_start_cooking') is False:
            raise ValueError('가족 또는 조리 조건이 변경됐습니다. 재료와 메뉴를 다시 확인해 주세요.')
        checked = latest['recommendations'][0]
        if checked.get('servings_status') in {'estimated','needs_review'}:
            raise ValueError('추정 인분과 실제 재료 중량을 먼저 확인해 주세요.')
        if any(candidate.get(k)!=checked.get(k) for k in ('recipe_ref','ingredients','nutrition_per_serving','cook_time_minutes','stock_status')):
            raise ValueError('레시피 또는 재고가 변경됐습니다. 다시 확인해 주세요.')
        people = latest['profile_snapshot']
        if {p['id'] for p in people} != set(recommendation['participant_ids']):
            raise PermissionError()
        from .pre_cooking_preparation import needed
        from .lg_kini_recommendations import references_current
        original=next(iter(repo.recipes(ids=[candidate['catalog_recipe_id']])),None)
        if original is None or (original.get('_reviewed_public_reference') and needed(original,repo.ingredients())):
            raise ValueError('실제 재료·분량·식품 영양 항목을 먼저 확인해 주세요.')
        if not references_current(repo,[candidate]):raise ValueError('레시피가 변경됐습니다.')
        rows=repo.db.execute("SELECT id,recipe_ref FROM kini_private.cooking_sessions WHERE account_id=? AND recommendation_id=? AND status='active'",
            (repo.account_id,recommendation['id'])).fetchall()
        if rows:
            existing_ref=obj(rows[0]['recipe_ref'])
            if (existing_ref.get('id') != ref.get('id') if compact_storage() else existing_ref != ref):
                raise ValueError('진행 중인 조리를 확인해 주세요.')
            identifier=rows[0]['id']
        else:
            identifier=str(uuid4())
            inserted=insert_cooking(repo,identifier,recommendation['id'],ref,candidate['name'],servings,
                                    ingredients, return_row=True).fetchone()
            repo.db.execute('UPDATE kini_private.recommendations SET selected_candidate_id=? WHERE account_id=? AND id=?',
                (candidate['id'],repo.account_id,recommendation['id']))
            return prepared_session(repo, inserted, recipe=original, people=people, recommendation=recommendation)
    return session(repo,identifier)


def change(repo,identifier,data):
    if set(data)!={'ingredient','quantity_g'} or number(data['quantity_g']) is None or data['quantity_g']>10000: raise ValueError()
    with repo.db:
        lock_account(repo); draft=session(repo,identifier)
        from .lg_kini_cooking_review import stored_review
        if draft['status']!='active' or stored_review(draft): raise ValueError()
        matches=[i for i in draft['ingredients'] if i['name']==data['ingredient'] or i['ingredient_id']==data['ingredient']]
        if len(matches)!=1: raise ValueError('조리안에 연결된 재료 하나를 선택해 주세요.')
        matches[0]['quantity_g']=float(data['quantity_g'])
        matches[0]['quantity']=float(data['quantity_g'])
        matches[0]['unit']='g'
        update_ingredients(repo,draft['id'],draft['ingredients'])
    return session(repo,identifier)


def inventory_journal_json(changes):
    # The trigger checks before + delta = after as exact PostgreSQL numerics.
    # Serializing recurring fractions via a float can violate that equality.
    def encode(value):
        return format(value, 'f') if isinstance(value, Decimal) else json.dumps(value, allow_nan=False)
    rows = [','.join(json.dumps(key) + ':' + encode(value) for key, value in row.items()) for row in changes]
    return '[' + ','.join('{' + row + '}' for row in rows) + ']'


def mass_balance(balance, used_g, factor):
    """Use twelve decimal places in stock, never the rounded UI count."""
    remaining = balance * factor - used_g
    return Decimal(0) if remaining <= Decimal('0.000001') else (remaining / factor).quantize(Decimal('1e-12'))


def retain_measured_weight(repo, lot, after):
    # The DB journal clears total grams on every non-g event. Older lots
    # may only have one measured total and no saved per-package capacity.
    if lot['unit'] in ('g', 'kg') or after <= 0:
        return
    factor, source = inventory_mass_basis(lot)
    if source != 'measured':
        return
    info = {**obj(lot['weight_info']), 'grams': float(after * factor)}
    repo.db.execute('UPDATE kini_private.inventory_items SET weight_info=?::jsonb WHERE account_id=? AND id=?',
                    (json.dumps(info), repo.account_id, lot['id']))


def stock_out_amount(db, lot, data):
    """Explicit original-unit quantities never require a guessed mass conversion."""
    if 'quantity' in data or 'unit' in data:
        if 'quantity_g' in data or data.get('unit') != lot['unit']:
            raise ValueError('재고와 같은 단위로 출고 수량을 입력해 주세요.')
        amount = number(data.get('quantity'))
        balance = number(lot['quantity'])
        if amount is None or balance is None or not 0 < amount <= min(balance, 1000000):
            raise ValueError('보유 수량 이하의 출고량을 입력해 주세요.')
        return Decimal(str(amount))
    lot = dict(lot)
    rules = inventory_mass_rules(db, [lot])
    factor, _ = inventory_mass_basis(lot, rules.get(lot['ingredient_id'], ()))
    grams = number(data.get('quantity_g'))
    balance = Decimal(str(lot['quantity']))
    if grams is None or not factor or not 0 < grams <= 1000000 or balance <= 0:
        raise ValueError('실제 보유 중량을 확인해 주세요.')
    used = Decimal(str(grams))
    if used > balance * factor + Decimal('0.000001'):
        raise ValueError('실제 보유 중량을 확인해 주세요.')
    if lot['unit'] in SI:
        return min(balance, used / factor)
    return balance - mass_balance(balance, used, factor)


def event_create(repo,data):
    allowed={'source','action','client_event_id','detected_label','ingredient_id',
             'inventory_item_id','quantity_g','quantity','unit','cooking_session_id'}
    if set(data)-allowed or data.get('source')!='manual' or data.get('action')!='stock_out':
        raise ValueError('입고는 입고 API를, 출고는 재고와 중량을 선택해 주세요.')
    name=data.get('detected_label')
    if not isinstance(name,str) or not 0<len(name)<=160:
        raise ValueError('출고할 재고와 실제 중량을 다시 확인해 주세요.')
    key=uid(data['client_event_id']); fingerprint=digest(data)
    with repo.db:
        lock_account(repo)
        prior=repo.db.execute('SELECT id,payload_hash,status FROM kini_private.inventory_events WHERE account_id=? AND request_key=?',
            (repo.account_id,inventory_nonce(key))).fetchone()
        if prior:
            if prior['payload_hash']!=fingerprint: raise ValueError('같은 이벤트 키의 내용이 다릅니다.')
            return {'event_id':inventory_event_id(prior['id']),'status':prior['status']}
        cooking_id=uid(data['cooking_session_id']) if data.get('cooking_session_id') else None
        if cooking_id:
            cooking=session(repo,cooking_id)
            if cooking['status']!='active': raise ValueError('진행 중인 조리를 확인해 주세요.')
            cooking_id=cooking['id']
        lot=repo.db.execute('SELECT * FROM kini_private.inventory_items WHERE account_id=? AND id=? AND ingredient_id=? FOR UPDATE',
            (repo.account_id,inventory_item_id(data['inventory_item_id']),data['ingredient_id'])).fetchone()
        if not lot: raise PermissionError()
        delta=-stock_out_amount(repo.db, lot, data)
        amount = ({'quantity':data['quantity']} if 'quantity' in data else {'quantity_g':data['quantity_g']})
        details=[{'id':str(uuid4()),'inventory_item_id':inventory_item_id(lot['id']),
                  'ingredient_id':data['ingredient_id'],**amount,'unit':lot['unit'],
                  'delta':float(delta),'name':name}]
        row=repo.db.execute("""INSERT INTO kini_private.inventory_events
            (account_id,request_key,payload_hash,event_type,source,status,items,cooking_session_id)
            VALUES (?,?,?,?,?,'pending',?::jsonb,?) RETURNING id""",
            (repo.account_id,inventory_nonce(key),fingerprint,'stock_out','manual',json.dumps(details),cooking_id)).fetchone()
        identifier=inventory_event_id(row['id'])
    return {'event_id':identifier,'status':'pending','requires_confirmation':True}


def save_lot_capacity(repo, item_id, capacity):
    # Keep the per-unit basis independent of the journal's remaining balance.
    row = repo.db.execute('SELECT weight_info FROM kini_private.inventory_items WHERE account_id=? AND id=? FOR UPDATE',
                          (repo.account_id, item_id)).fetchone()
    if not row:
        raise PermissionError()
    details = {**obj(row['weight_info']), 'package_capacity': capacity}
    repo.db.execute('UPDATE kini_private.inventory_items SET weight_info=?::jsonb,updated_at=CURRENT_TIMESTAMP WHERE account_id=? AND id=?',
                    (json.dumps(details), repo.account_id, item_id))


def receive_inventory(repo, request_id, ingredient_id, quantity, expiry_date, *, unit='g', source_fridge_id=None,
                      photo_path=None, custom_name=None, package_capacity=None):
    if ingredient_id is None and (source_fridge_id is None or not custom_name):
        raise ValueError()
    if ingredient_id is not None and custom_name is not None:
        raise ValueError()
    amount = str(quantity.normalize())
    # Preserve fingerprints for clients retrying the original quantity_g request.
    quantity_key = {'quantity_g': amount} if unit == 'g' else {'quantity': amount, 'unit': unit}
    fingerprint = digest({
        'action': 'stock_in', 'ingredient_id': ingredient_id,
        **({'custom_name': custom_name} if custom_name is not None else {}),
        **({'package_capacity': package_capacity} if package_capacity else {}),
        **quantity_key,
        'expiry_date': expiry_date.isoformat() if expiry_date else None,
    })
    with repo.db:
        lock_account(repo)
        if source_fridge_id is not None:
            # A second device may have registered the crop while this request waited.
            from .fridge_photos import unknown_objects, change_queue, remove_copy
            current = unknown_objects(repo).get(request_id)
            if not current or current['fridge_id'] != source_fridge_id:
                return None
        prior = repo.db.execute(
            '''SELECT id,payload_hash,event_type,status,items FROM kini_private.inventory_events
               WHERE account_id=? AND request_key=?''', (repo.account_id, inventory_nonce(request_id)),
        ).fetchone()
        if prior:
            if (prior['payload_hash'], prior['event_type'], prior['status']) != (fingerprint, 'stock_in', 'applied'):
                return None
            item_id = inventory_item_id(obj(prior['items'], list)[0]['inventory_item_id'])
            return {'status': 'applied', 'inventory_item_id': item_id, 'event_id': inventory_event_id(prior['id'])}

        lot_name = custom_name
        if ingredient_id is not None:
            ingredient = repo.db.execute('SELECT name FROM public.ingredients WHERE id=?', (ingredient_id,)).fetchone()
            if not ingredient:
                raise ValueError()
            lot_name = ingredient['name']
        fridge_id = source_fridge_id
        if fridge_id is None:
            fridges = repo.db.execute(
                'SELECT id FROM kini_private.fridges WHERE account_id=? LIMIT 2', (repo.account_id,),
            ).fetchall()
            fridge_id = fridges[0]['id'] if len(fridges) == 1 else None
        lot = repo.db.execute(
            """INSERT INTO kini_private.inventory_items
                   (account_id,ingredient_id,name,quantity,unit,expires_on,received_at,fridge_id)
               VALUES (?,?,?,0,?,?,CURRENT_TIMESTAMP,?) RETURNING id""",
            (repo.account_id, ingredient_id, lot_name, unit, expiry_date, fridge_id),
        ).fetchone()
        item_id = inventory_item_id(lot['id'])
        event = repo.db.execute(
            """SELECT kini_private.apply_inventory_event(
                ?,?::uuid,?,'stock_in','manual',NULL,
                jsonb_build_array(jsonb_build_object(
                    'id',?::text,'inventory_item_id',?::text,'ingredient_id',?::text,'unit',?::text,
                    'before',0,'after',?::numeric,'delta',?::numeric
                ))
            ) AS event_id""",
            (repo.account_id, request_id, fingerprint, str(uuid4()), item_id, ingredient_id, unit, quantity, quantity),
        ).fetchone()
        if package_capacity:
            save_lot_capacity(repo, item_id, package_capacity)
        result = {'status': 'applied', 'inventory_item_id': item_id, 'event_id': inventory_event_id(event['event_id'])}
        expired = []
        if source_fridge_id is not None:
            path = current['path'] if current.get('deferred') else photo_path
            if path:
                expired = change_queue(repo, request_id, current, 'registered', path, lot_id=item_id)
                result['used_upload'] = path == photo_path
    for copy in expired:
        remove_copy(*copy)
    return result


def inventory_label_id(repo, name):
    # Never infer nutrition from a partial name such as "우유 (화장품)".
    matches = repo.db.execute('SELECT id FROM public.ingredients WHERE name=? LIMIT 2', (name,)).fetchall()
    if not matches and name == '계란':
        matches = repo.db.execute('SELECT id FROM public.ingredients WHERE name=? LIMIT 2', ('달걀',)).fetchall()
    return matches[0]['id'] if len(matches) == 1 else None


def lock_inventory_item(repo, item_id):
    lock_account(repo)
    # Match the inventory journal's lock order before reading the balance.
    item = repo.db.execute(
        '''SELECT * FROM kini_private.inventory_items
           WHERE account_id=? AND id=? FOR UPDATE''', (repo.account_id, item_id),
    ).fetchone()
    if not item:
        raise PermissionError()
    return dict(item)


def adjust_inventory_quantity(repo, item_id, item, after, reason, *, request_id=None, fingerprint=None):
    before = item['quantity']
    if before == after and request_id is None:
        return
    repo.db.execute(
        """SELECT kini_private.apply_inventory_event(
            ?,?::uuid,?,'adjust','manual',NULL,
            jsonb_build_array(jsonb_build_object(
                'id',?::text,'inventory_item_id',?::text,'unit',?::text,
                'before',?::numeric,'after',?::numeric,'delta',?::numeric,'reason',?::text
            ))
        )""",
        (repo.account_id, request_id or str(uuid4()), fingerprint or digest({'item': item_id, 'after': str(after), 'reason': reason}),
         str(uuid4()), item_id, item['unit'], before, after, after - before, reason),
    )
    retain_measured_weight(repo, item, after)


def remove_inventory_item(repo, identifier):
    item_id = inventory_item_id(identifier)
    with repo.db:
        item = lock_inventory_item(repo, item_id)
        adjust_inventory_quantity(repo, item_id, item, 0, 'inventory_removal')


def replace_inventory_lot(repo, item_id, item, quantity, unit, request_id, fingerprint, name):
    # Applied journal entries must keep their original ingredient and unit.
    rename = name is not None and name != item['name']
    ingredient_id = inventory_label_id(repo, name) if rename else item['ingredient_id']
    reason = 'inventory_name_correction' if rename else 'inventory_unit_correction'
    weight_info = {'status': 'unknown', 'grams': None}
    previous = obj(item['weight_info'])
    # A new ingredient or unit must not inherit the previous product's weight.
    if item.get('loc_x') is not None and item.get('loc_y') is not None:
        weight_info['photo_source_id'] = previous.get('photo_source_id') or item_id
    # Older installations do not have the Vision slot columns.
    fields = ','.join(key for key in ('received_at','expires_on','storage_location','opened_at',
                                     'fridge_id','loc_x','loc_y','user_note') if key in item)
    new_lot = repo.db.execute(f'''INSERT INTO kini_private.inventory_items
            (account_id,ingredient_id,name,quantity,unit,weight_info,{fields})
        SELECT account_id,?,?,0,?,?::jsonb,{fields}
        FROM kini_private.inventory_items WHERE account_id=? AND id=? RETURNING id''',
        (ingredient_id, name or item['name'], unit, json.dumps(weight_info), repo.account_id, item_id)).fetchone()
    replacement = inventory_item_id(new_lot['id'])
    repo.db.execute(
        """SELECT kini_private.apply_inventory_event(
            ?,?::uuid,?,'adjust','manual',NULL,
            jsonb_build_array(
                jsonb_build_object('id',?::text,'inventory_item_id',?::text,'unit',?::text,
                    'before',?::numeric,'after',0,'delta',?::numeric,'reason',?::text),
                jsonb_build_object('id',?::text,'inventory_item_id',?::text,'unit',?::text,
                    'before',0,'after',?::numeric,'delta',?::numeric,'reason',?::text)
            ))""",
        (repo.account_id, request_id, fingerprint,
         str(uuid4()), item_id, item['unit'], item['quantity'], -item['quantity'], reason,
         str(uuid4()), replacement, unit, quantity, quantity, reason),
    )
    if item.get('fridge_id'):
        from .fridge_photos import transfer_registered_crop
        transfer_registered_crop(repo, item['fridge_id'], item_id, replacement)
    settings = obj(repo.db.execute('SELECT settings FROM kini_private.accounts WHERE id=?',
                                   (repo.account_id,)).fetchone()['settings'])
    overrides = obj(settings.get('inventory_storage_classes'))
    if item_id in overrides:
        overrides[replacement] = overrides[item_id]
        repo.db.execute('UPDATE kini_private.accounts SET settings=?::jsonb,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                        (json.dumps(settings), repo.account_id))
    return replacement


def update_inventory_quantity(repo, identifier, quantity, *, unit=None, request_id=None, name=None, package_capacity=None):
    item_id = inventory_item_id(identifier)
    with repo.db:
        item = lock_inventory_item(repo, item_id)
        target_unit = unit or item['unit']
        if package_capacity and package_capacity['per_unit'] != target_unit:
            raise ValueError('재고 단위와 중량 기준이 다릅니다.')
        fingerprint = digest({'item': item_id, 'quantity': str(quantity.normalize()), 'unit': target_unit,
                              **({'package_capacity': package_capacity} if package_capacity else {}),
                              **({'name': name} if name is not None else {})})
        if request_id:
            prior = repo.db.execute('''SELECT payload_hash,event_type,status,items FROM kini_private.inventory_events
                WHERE account_id=? AND request_key=?''', (repo.account_id, inventory_nonce(request_id))).fetchone()
            if prior:
                if (prior['payload_hash'], prior['event_type'], prior['status']) != (fingerprint, 'adjust', 'applied'):
                    return None
                lines = obj(prior['items'], list)
                return inventory_item_id(lines[-1]['inventory_item_id'])
        if item['quantity'] <= 0:
            return None
        if target_unit != item['unit'] or (name is not None and name != item['name']):
            item_id = replace_inventory_lot(repo, item_id, item, quantity, target_unit,
                                            request_id or str(uuid4()), fingerprint, name)
        else:
            adjust_inventory_quantity(repo, item_id, item, quantity, 'inventory_quantity_correction',
                                      request_id=request_id, fingerprint=fingerprint)
        if package_capacity:
            save_lot_capacity(repo, item_id, package_capacity)
        return item_id


def confirm_event(repo,identifier,data):
    if set(data)-{'ingredient_id','inventory_item_id','quantity_g','quantity','unit','cooking_session_id'}: raise ValueError()
    fingerprint=digest(data)
    with repo.db:
        lock_account(repo)
        row=repo.db.execute('SELECT * FROM kini_private.inventory_events WHERE account_id=? AND id=? FOR UPDATE',
            (repo.account_id,inventory_event_id(identifier))).fetchone()
        if not row: raise PermissionError()
        details=obj(row['items'],list)
        if row['status']=='applied':
            if not details or details[0].get('confirmation_hash')!=fingerprint: raise ValueError('이미 다른 내용으로 확정했습니다.')
            return {'event_id':inventory_event_id(row['id']),'status':'applied','requires_confirmation':False}
        if row['status']!='pending' or row['event_type']!='stock_out' or len(details)!=1: raise ValueError()
        draft=details[0]
        if (draft['inventory_item_id']!=inventory_item_id(data['inventory_item_id']) or
                draft['ingredient_id']!=data['ingredient_id'] or
                any(draft.get(k)!=data.get(k) for k in ('quantity_g','quantity')) or
                ('quantity' in draft and draft['unit']!=data.get('unit')) or
                (canonical_cooking_reference(repo,data['cooking_session_id']) if data.get('cooking_session_id') else None)!=
                (uid(row['cooking_session_id']) if row['cooking_session_id'] else None)):
            raise ValueError('생성한 출고와 확정 내용이 다릅니다.')
        lot=repo.db.execute('SELECT * FROM kini_private.inventory_items WHERE account_id=? AND id=? AND ingredient_id=? FOR UPDATE',
            (repo.account_id,inventory_item_id(data['inventory_item_id']),data['ingredient_id'])).fetchone()
        if not lot: raise PermissionError()
        lot = dict(lot)
        used = stock_out_amount(repo.db, lot, data)
        quantity = Decimal(str(lot['quantity']))
        after = quantity - used
        details=[{**draft,'before':quantity,'after':after,'delta':-used,
                  'confirmation_hash':fingerprint}]
        # The database journal trigger applies the balance exactly once.
        repo.db.execute("UPDATE kini_private.inventory_events SET items=?::jsonb,status='applied',applied_at=CURRENT_TIMESTAMP WHERE account_id=? AND id=?",
            (inventory_journal_json(details),repo.account_id,inventory_event_id(identifier)))
        retain_measured_weight(repo, lot, after)
    return {'event_id':inventory_event_id(identifier),'status':'applied','requires_confirmation':False}


def complete(repo,identifier,data):
    if set(data)!={'confirmed','eaten_at','items','inventory_event_ids'} or data['confirmed'] is not True: raise ValueError()
    at=datetime.fromisoformat(data['eaten_at'].replace('Z','+00:00'))
    if at.tzinfo is None: raise ValueError('식사 시간대가 필요합니다.')
    day=str(at.astimezone(ZoneInfo('Asia/Seoul')).date())
    items=data['items']; events=data['inventory_event_ids']
    if not isinstance(items,list) or not 1<=len(items)<=8 or not isinstance(events,list) or not 1<=len(events)<=100: raise ValueError()
    event_ids=[inventory_event_id(e) for e in events]
    if len(set(event_ids))!=len(event_ids): raise ValueError()
    signature=digest(data)
    with repo.db:
        lock_account(repo)
        from .private_deletion import assert_not_deleted
        assert_not_deleted(repo,cooking_id=identifier)
        draft=session(repo,identifier)
        assert_not_deleted(repo,cooking_id=cooking_nonce(draft))
        prior=repo.db.execute('SELECT id,payload_hash FROM kini_private.meals WHERE account_id=? AND save_request_key=? ORDER BY id',
            (repo.account_id,server_key(cooking_nonce(draft)))).fetchall()
        if draft['status']=='completed':
            if not prior or any(p['payload_hash']!=signature for p in prior): raise ValueError('다른 내용으로 이미 저장한 조리입니다.')
            return {'record_id':entity_id(prior[0]['id']),'status':'saved','nutrition_per_serving':draft['nutrition_per_serving'],'ingredients':draft['ingredients']}
        from .lg_kini_cooking_review import stored_review
        if draft['status']!='active' or stored_review(draft): raise ValueError()
        recommendation=repo.recommendation(draft['request_id']); participants=set(recommendation['participant_ids'])
        mids=[entity_id(i['member_id']) for i in items]
        if len(set(mids))!=len(mids) or not set(mids)<=participants: raise PermissionError()
        if any(number(i.get('servings')) is None or not 0<i['servings']<=10 for i in items): raise ValueError()
        if sum(i['servings'] for i in items)>draft['planned_servings']+1e-6:
            raise ValueError('섭취 합계가 조리한 인분보다 많습니다. 조리량을 확인해 주세요.')
        expected=defaultdict(float)
        for line in cooking_ingredient_lines(draft):
            grams=number(line.get('quantity_g'))
            if not line.get('ingredient_id') or grams is None: raise ValueError('조리 재료의 실제 사용 중량을 먼저 확인해 주세요.')
            expected[line['ingredient_id']]+=grams
        used=defaultdict(float)
        for eid in event_ids:
            event=repo.db.execute('SELECT * FROM kini_private.inventory_events WHERE account_id=? AND id=? FOR UPDATE',
                (repo.account_id,eid)).fetchone()
            if not event or event['status']!='applied' or event['event_type']!='stock_out': raise ValueError('확정된 출고가 필요합니다.')
            if not event['cooking_session_id'] or uid(event['cooking_session_id'])!=draft['id']: raise ValueError('다른 조리에서 사용한 출고입니다.')
            for line in obj(event['items'],list):
                grams = number(line.get('quantity_g'))
                if grams is None and line.get('unit') in {'g', 'kg'}:
                    amount = number(line.get('quantity'))
                    grams = amount * (1000 if line['unit'] == 'kg' else 1) if amount is not None else None
                if grams is None or grams <= 0:
                    raise ValueError('조리 기록에 연결할 실제 사용 중량을 먼저 확인해 주세요.')
                used[line['ingredient_id']] += grams
        if set(expected)!=set(used) or any(abs(v-used[k])>1e-6 for k,v in expected.items()): raise ValueError('조리안과 확정 출고 중량이 다릅니다.')
        slot=recommendation['conditions']['meal_type']
        if slot not in {'breakfast','lunch','dinner'}: raise ValueError('기록할 식사 구분을 확인해 주세요.')
        record_ids=[]
        for intake,mid in zip(items,mids,strict=True):
            snapshot=meal_snapshot(
                str(uuid5(UUID(cooking_nonce(draft)),mid)),meal_menu_name(draft,recommendation,mid),intake['servings'],'servings',
                {n:v*intake['servings'] if v is not None else None for n,v in draft['nutrition_per_serving'].items()},
                recipe_ref=draft['recipe_ref'],basis={'source':draft['nutrition_source'],'servings':intake['servings']})
            snapshot.update(cooking_session_id=draft['id'],
                            ingredients=[{'ingredient_id':i.get('ingredient_id'),'name':i.get('name'),'unit':'g',
                                          'allocated_quantity':number(i.get('quantity_g'))*intake['servings']/draft['planned_servings']
                                              if number(i.get('quantity_g')) is not None else None,
                                          'consumed_quantity':number(i.get('quantity_g'))*intake['servings']/draft['planned_servings']
                                              if number(i.get('quantity_g')) is not None else None}
                                         for i in draft['ingredients'] if not i.get('_state')])
            # The v2 DB has one slot per profile/day. Never overwrite a previous
            # meal silently; edit that record explicitly instead.
            if repo.db.execute('SELECT id FROM kini_private.meals WHERE account_id=? AND member_id=? AND meal_date=? AND meal_slot=?',
                (repo.account_id,mid,day,slot)).fetchone(): raise ValueError('이미 기록한 끼니입니다. 해당 식사를 편집해 주세요.')
            row = repo.db.execute('''INSERT INTO kini_private.meals
                (account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
                VALUES (?,?,?,?,'confirmed',?::jsonb,?,?,CURRENT_TIMESTAMP) RETURNING id''',
                (repo.account_id,mid,day,slot,items_json([snapshot]),server_key(cooking_nonce(draft)),signature)).fetchone()
            record_ids.append(entity_id(row['id']))
        repo.db.execute("UPDATE kini_private.cooking_sessions SET status='completed',revision=revision+1,completed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE account_id=? AND id=?",
            (repo.account_id,draft['id']))
    return {'record_id':sorted(record_ids)[0],'record_ids':sorted(record_ids),'status':'saved','nutrition_per_serving':draft['nutrition_per_serving'],'ingredients':draft['ingredients']}


def prepared_session(repo, row, *, recipe, people, stock=None, catalog=None, recommendation=None):
    """Only a fresh INSERT can use this transaction's checked recipe, profiles and stock."""
    from .cooking_capture import Capture
    draft, recipe = _decode_draft(repo, row, recipe)
    draft['meal_record_id'] = None
    context = dialogue_context(repo, draft, recipe=recipe, people=people, stock=stock, catalog=catalog)
    draft['initial_dialogue'] = {
        'cooking_session_id': draft['id'], 'context_version': context['version'], 'mode': 'listening',
        'capture': Capture(participant_ids=[p['id'] for p in people]).model_dump(mode='json'),
    }
    return _session_view(repo, draft, recommendation=recommendation)


def dialogue_context(repo, draft, *, recipe=None, people=None, stock=None, catalog=None):
    from .family_meals import known_food_conflict
    from .lg_kini_repository import PUBLIC_RECIPE_SOURCES, enabled
    r = recipe
    if r is None:
        source=obj(draft.get('recipe_ref')).get('source')
        release=repo.release(source) if source in PUBLIC_RECIPE_SOURCES else repo.release()
        r=next(iter(repo.recipes(ids=[draft['recipe_id']],release=release)),None) if release else None
    if not r:
        r=_owned_recipe(repo,draft)
    if not r: raise ValueError('현재 레시피를 다시 확인해 주세요.')
    if people is None:
        people = repo.members(repo.recommendation(draft['request_id'])['participant_ids'])
    lines = cooking_ingredient_lines(draft)
    ingredients=[{'ingredient_id':i['ingredient_id'],'name':i['name'],'aliases':[i['name']]} for i in lines if i.get('ingredient_id') and i.get('name')]
    units={i['ingredient_id']:[] for i in ingredients}
    if units:
        marks = ','.join('?' for _ in units)
        if stock is None:
            stock = repo.db.execute(f'''SELECT ingredient_id,unit FROM kini_private.inventory_items
                WHERE account_id=? AND quantity>0 AND ingredient_id IN ({marks}) ORDER BY id''',
                (repo.account_id, *units))
        for item in stock:
            if item['ingredient_id'] in units and item['unit'] in {'개','모','통','봉','팩','장','알','송이','줄기','쪽'}:
                units[item['ingredient_id']].append(item['unit'])
        if catalog is None and enabled():
            catalog = {row['id']: row for row in repo.db.execute(
                f'SELECT id,name FROM public.ingredients WHERE id IN ({marks})', tuple(units))}

    def blocked_for_family(line):
        iid, names = line['ingredient_id'], [line['name']]
        # The v2 check also needs the live canonical name. Fetch it once per dish.
        if enabled() and catalog is not None:
            if iid in catalog:
                names.append(catalog[iid]['name'])
            iid = None
        return any(known_food_conflict(repo.db, p, names, iid) or p['constraints'] for p in people)

    blocked=[i['ingredient_id'] for i in ingredients if blocked_for_family(i)]
    scale=draft['planned_servings']/r['servings'] if r['servings'] else None
    expected={i['ingredient_id']:(i['quantity_g']*scale if i['quantity_g'] is not None else None)
              for i in r['ingredients'] if scale and i['ingredient_id']}
    actual={i['ingredient_id']:i['quantity_g'] for i in lines}
    changed=expected.keys()!=actual.keys() or any(
        actual[k]!=v and (actual[k] is None or v is None or abs(actual[k]-v)>1e-6) for k,v in expected.items())
    from .pre_cooking_substitutions import effective_steps, stored_plan
    changed_steps = effective_steps(draft)
    context={'session_id':draft['id'],'ingredients':ingredients,'blocked_ids':blocked,'allowed_units':units,
        'steps':r['steps'] if changed_steps is None else changed_steps,'source':draft['recipe_ref'],
        'instructions_status':'linked' if changed_steps is None or changed_steps else 'changed_plan_review_required',
        'recipe_changed':changed if changed_steps is None else not bool(changed_steps)}
    context['version']=digest([context,draft['revision'],draft['ingredients'],people,r['version']])
    # Quantities come from the same confirmed batch shown on the cooking screen.
    # The underlying draft already participates in the version above.
    context['base_ingredients'] = [
        {'ingredient_id': i['ingredient_id'], 'name': i['name'], 'quantity_g': i['quantity_g']}
        for i in lines if i.get('ingredient_id') and i.get('name')]
    context['planned_servings'] = draft['planned_servings']
    family_plans = (stored_plan(draft) or {}).get('family_plans', [])
    context['family_steps_differ'] = bool(family_plans and any(
        plan['steps'] != context['steps'] for plan in family_plans))
    return context


def substitution_candidates(repo,identifier,source_id,goal):
    from copy import deepcopy
    from .substitutions import reviewed_pairs
    from .lg_kini_api import ReviewedPair
    from .family_meals import known_food_conflict
    from .lg_kini_catalog import family_context
    from .recipe_combinations import CombinationIndex
    from .recommendation_context import missing_required
    from .recipe_combinations import canonical
    if goal not in {'compare','higher_protein','lower_carbohydrate','lower_sodium'}: raise ValueError()
    draft=session(repo,identifier)
    if draft['status']!='active': raise ValueError()
    source=next((i for i in draft['ingredients'] if i.get('ingredient_id')==source_id),None)
    if not source: raise ValueError()
    before,_=cooking_nutrition(repo,draft,use_published_default=False)
    ingredients=repo.ingredients()
    recommendation=repo.recommendation(draft['request_id']); people=repo.members(recommendation['participant_ids'])
    results=[]; source_row=ingredients.get(source_id)
    core=WEEK_NUTRIENTS[:5]
    for pair in reviewed_pairs(model=ReviewedPair):
        if pair.recipe_id!=draft['recipe_id'] or pair.source_ingredient_id!=source_id: continue
        row=ingredients.get(pair.target_ingredient_id); grams=number(source.get('quantity_g'))
        if not row or grams is None or any(before[n] is None for n in core): continue
        if any(known_food_conflict(repo.db,p,[row['name']],row['id']) for p in people): continue
        quantity=grams*pair.grams_ratio
        if not 0<quantity<=10000: continue
        changed=deepcopy(draft)
        changed['ingredients']=[i for i in changed['ingredients'] if i['ingredient_id']!=source_id]
        existing=next((i for i in changed['ingredients'] if i['ingredient_id']==row['id']),None)
        if existing:
            if number(existing.get('quantity_g')) is None: continue
            existing['quantity_g']+=quantity
        else: changed['ingredients'].append({'ingredient_id':row['id'],'name':row['name'],'quantity_g':quantity})
        # Keep the confirmed-plan marker when its first ingredient is removed.
        # The changed hash then suppresses obsolete instructions safely.
        from .pre_cooking_substitutions import stored_plan,META
        old_plan=stored_plan(draft)
        if old_plan and changed['ingredients']:
            changed['ingredients'][0][META]=deepcopy(old_plan)
        conditions=recommendation['conditions']
        if missing_required(conditions.get('required_ingredients',[]),[i['name'] for i in changed['ingredients']]): continue
        names=canonical(' '.join(i['name'] for i in changed['ingredients']))
        if any(canonical(name) in names for name in conditions.get('excluded_ingredients',[])): continue
        after,_=cooking_nutrition(repo,changed,use_published_default=False)
        if any(after[n] is None for n in core): continue
        blocked=False
        for person in people:
            for constraint in person['constraints']:
                if constraint['kind']=='meal_sodium_max_mg':
                    try: ceiling=float(constraint['value'])
                    except (ValueError,TypeError): ceiling=0
                    if ceiling<=0 or after['sodium_mg']>ceiling: blocked=True
                elif constraint['kind']!='excluded_ingredient': blocked=True
            if any(known_food_conflict(repo.db,person,[i['name']],i['ingredient_id']) for i in changed['ingredients']): blocked=True
        if blocked: continue
        context=family_context(repo.db,draft['recipe_id'],draft=changed)
        support=CombinationIndex(repo.db).check(context)
        if not support['supported']: continue
        directions={'higher_protein':('protein_g',1),'lower_carbohydrate':('carbohydrate_g',-1),'lower_sodium':('sodium_mg',-1)}
        if goal in directions:
            n,direction=directions[goal]
            if (after[n]-before[n])*direction<=0: continue
        original,basis,unit=nutrients(source_row['nutrition']) if source_row else ({},None,None)
        facts,target_basis,target_unit=nutrients(row['nutrition'])
        if not basis or unit!='g' or not target_basis or target_unit!='g': continue
        results.append({'ingredient_id':row['id'],'name':row['name'],'quantity_g':quantity,
            'nutrition_per_100g':{n:100*v/target_basis if v is not None else None for n,v in facts.items()},
            'original_nutrition_per_100g':{n:100*v/basis if v is not None else None for n,v in original.items()},
            'nutrition_per_serving':after,'nutrition_change_per_serving':{n:after[n]-before[n] if after[n] is not None and before[n] is not None else None for n in after},
            'evidence_url':pair.evidence_url,'reviewed_at':pair.reviewed_at,'culinary_role':pair.culinary_role,
            'combination_support':support,'requires_confirmation':True,'_ingredients':changed['ingredients']})
    token=digest([draft['id'],draft['revision'],draft['ingredients'],source_id,goal,results])
    return {'status':'substitutions_available' if results else 'no_verified_substitution','source_ingredient_id':source_id,
        'goal':goal,'snapshot':token,'candidates':results,'message':'검토된 조리 비율과 현재 DB 영양으로 비교했습니다.' if results else
        '현재 레시피에 검토된 대체 비율·재료 조합이 없습니다. 검색형 대체 제안에서 근거를 확인해 주세요.'}
