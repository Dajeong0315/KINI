"""Confirmed cooking snapshot and later profile-estimated meal, no raw audio/text.

Uses the existing extensible ingredients JSON, leaving recipe_ref byte-for-byte
compatible with the recommendation FK trigger. No schema/permission changes.
"""
from .meal_storage import items_json
from .cooking_storage import compact_storage, decode_row, update_ingredients
from collections import defaultdict
from .private_nonces import runtime_key, server_key
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .cooking_capture import Capture, Change
from .lg_kini_ids import entity_id
from .private_ids import inventory_item_id, inventory_event_id, uuid_id
from .lg_kini_repository import meal_nutrition, meal_snapshot, number, nutrients, obj, uid
from .meal_reporting import kst_today
from .unit_conversion import (SI, catalog_mass_factor, catalog_unit_rules, inventory_mass_basis,
                              inventory_mass_rules, inventory_select)
from .lg_kini_cooking import (
    UNMEASURED_KEY, adjusted_recipe_nutrition, cooking_ingredient_lines, dialogue_context, digest, ingredient_deltas,
    ingredient_weights, lock_account, recipe_candidate, recipe_nutrition_basis, session, cooking_nonce, cooking_draft,
    inventory_journal_json, mass_balance, retain_measured_weight,
)

KEY = '_confirmed_cooking_review'
NUTRITION_POLICY = 'cooking-recipe-estimate-v2'
LEGACY_NUTRITION_POLICY = 'cooking-profile-estimate-v1'


class CookingReviewError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str = Field(min_length=36, max_length=36)
    context_version: str = Field(min_length=64, max_length=64)
    confirmed: bool
    defer_intake: bool = False
    capture: Capture


def stored_review(draft):
    return next((line[KEY] for line in draft['ingredients'] if isinstance(line.get(KEY), dict)), None)


def named_ingredient_weights(lines, scale=1):
    ids = {}
    for line in lines:
        name, identifier = line.get('name'), line.get('ingredient_id')
        if not name or not identifier or ids.setdefault(name, identifier) != identifier:
            return None
    return ingredient_weights(lines, scale, key_field='name')


def _legacy_pending(item):
    estimate = obj(item.get('estimate'))
    servings, ratio = number(item.get('quantity')), number(estimate.get('ratio'))
    return (estimate.get('policy_version') == LEGACY_NUTRITION_POLICY
            and item.get('cooking_session_id') and servings and ratio and ratio <= 1
            and item.get('quantity_type') == 'servings'
            and any(value is None for value in meal_nutrition([item]).values()))


def preload_legacy_estimates(repo, rows):
    """Read historical sessions once per report, scoped to this repository/account."""
    ids = sorted({uid(item['cooking_session_id']) for row in rows
                  for item in obj(row['items'], list) if _legacy_pending(item)})
    repo._legacy_estimate_rows = {}
    # Bound SQL size for long histories, and cache missing sessions as well.
    for offset in range(0, len(ids), 200):
        batch = ids[offset:offset + 200]
        placeholders = ','.join('?' for _ in batch)
        found = repo.db.execute(f'''SELECT c.id,c.recipe_ref,c.ingredients,c.planned_servings{',c.review' if compact_storage() else ''},r.candidates
            FROM kini_private.cooking_sessions c JOIN kini_private.recommendations r
              ON r.id=c.recommendation_id AND r.account_id=c.account_id
            WHERE c.account_id=? AND c.id IN ({placeholders}) AND c.status='completed' ''',
            (repo.account_id, *batch))
        repo._legacy_estimate_rows.update({key: None for key in batch})
        repo._legacy_estimate_rows.update({uid(row['id']): row for row in found})


def legacy_recipe_estimate(repo, item):
    """Fill pending values on eligible historical reads from the original recommendation."""
    estimate = obj(item.get('estimate'))
    servings = number(item.get('quantity'))
    ratio = number(estimate.get('ratio'))
    if (estimate.get('policy_version') != LEGACY_NUTRITION_POLICY or not item.get('cooking_session_id')
            or not servings or not ratio or ratio > 1 or item.get('quantity_type') != 'servings'):
        return item
    pending = {key for key, value in meal_nutrition([item]).items() if value is None}
    if not pending:
        return item
    session_id = uid(item['cooking_session_id'])
    cached = getattr(repo, '_legacy_estimate_rows', {})
    row = cached[session_id] if session_id in cached else repo.db.execute(f'''SELECT c.recipe_ref,c.ingredients,c.planned_servings{',c.review' if compact_storage() else ''},r.candidates
        FROM kini_private.cooking_sessions c JOIN kini_private.recommendations r
          ON r.id=c.recommendation_id AND r.account_id=c.account_id
        WHERE c.account_id=? AND c.id=? AND c.status='completed' ''',
        (repo.account_id, session_id)).fetchone()
    if not row or obj(row['recipe_ref']) != item.get('recipe_ref'):
        return item
    from .pre_cooking_substitutions import stored_plan
    draft = decode_row(row)
    if stored_plan(draft):
        return item
    review = stored_review(draft)
    saved_ingredients = obj(item.get('ingredients'), list)
    if not review or review.get('changes') != [] or not saved_ingredients:
        return item
    candidate = recipe_candidate({'candidates': obj(row['candidates'], list)}, item['recipe_ref'])
    planned = number(row['planned_servings'])
    if not candidate or not planned:
        return item
    original, _ = recipe_nutrition_basis(candidate, planned * ratio)
    if ingredient_deltas(original, ingredient_weights(saved_ingredients)):
        # Catalog migrations can update an ingredient ID without changing the saved recipe.
        source_weights = named_ingredient_weights(candidate['ingredients'], planned * ratio / candidate['servings'])
        saved_weights = named_ingredient_weights(saved_ingredients)
        if not source_weights or not saved_weights or ingredient_deltas(source_weights, saved_weights):
            return item
    _, facts = recipe_nutrition_basis(candidate, servings)
    fills = {key: value for key, value in facts.items() if key in pending and value is not None}
    if not fills:
        return item
    snapshot = meal_snapshot(item['id'], item['name'], servings, 'servings', fills,
                             basis={'source': 'published_recipe', 'recipe_ref': item['recipe_ref']})
    return {**item,
            'nutrition': {**obj(item.get('nutrition')),
                          **{key: snapshot['nutrition'][key] for key in fills if key != 'fiber_g'}},
            'additional_nutrition': {**obj(item.get('additional_nutrition')),
                                     **{key: snapshot['additional_nutrition'][key] for key in fills if key == 'fiber_g'}},
            'estimate': {**estimate, 'nutrition_source': 'published_recipe_fallback'}}


# Health Canada, Nutrient Value of Some Common Foods (2008), table 9.
# A generic sausage uses the frankfurter as a visible proxy. Never use these
# portion examples for stock mass, package counts, or a different product.
PIECE_EXAMPLES = {
    '소시지': (38, '프랑크소시지'),
    '프랑크소시지': (38, '프랑크소시지'),
    '비엔나소시지': (48 / 3, '비엔나소시지'),
}


def change_facts(item, change):
    """Facts for the entered amount, before profile allocation or leftovers."""
    amount, unit = change.quantity, change.unit
    if amount is None or change.operation == 'exclude':
        return {}
    values, basis, basis_unit = nutrients(item['nutrition'])
    result = {}
    if unit in ('g', 'kg'):
        factor = SI[unit][1]
        result['conversion_source'] = 'entered_metric_mass'
    elif unit in SI:
        return {}  # Volume alone does not establish mass.
    else:
        rows = item.get('conversion_rows', [])
        rules = list(catalog_unit_rules(rows, unit))
        if not rules and unit == '알' and item['name'] == '달걀':
            rules = list(catalog_unit_rules(rows, '개'))
        factor = catalog_mass_factor(rules)
        if factor is not None:
            result['conversion_source'] = 'ingredient_reference'
        elif not rules and unit == '개' and item['name'] in PIECE_EXAMPLES and basis and basis_unit == 'g':
            factor, result['reference_name'] = PIECE_EXAMPLES[item['name']]
            result['conversion_source'] = 'health_canada_2008_table9'
        else:
            return {}
        result['grams_per_unit'] = factor
    weight = number(amount * factor)
    if weight is None:
        return {}
    result['input_g'] = weight
    if basis and basis_unit == 'g':
        result['nutrition'] = {k: value * weight / basis for k, value in values.items() if value is not None}
    return result


def materialize(repo, draft, capture, *, defer_intake=False, recommendation=None, people=None):
    """Rebuild all facts server-side; browser nutrition/weights are never accepted."""
    if recommendation is None:
        recommendation = repo.recommendation(draft['request_id'])
    selected = capture.participant_ids
    if not selected or not set(selected) <= set(recommendation['participant_ids']):
        raise ValueError('추천에서 선택한 가족을 확인해 주세요.')
    if defer_intake and set(selected) != set(recommendation['participant_ids']):
        raise CookingReviewError('cooking_participants_changed',
                                 '조리를 시작한 가족은 그대로 유지해 주세요. 먹지 않은 가족은 식사 기록에서 0%로 입력할 수 있어요.')
    people = repo.members(selected) if people is None else [p for p in people if p['id'] in selected]
    if {p['id'] for p in people} != set(selected):
        raise PermissionError('선택한 구성원의 접근 권한이 없습니다.')
    people = sorted(people, key=lambda p: selected.index(p['id']))
    weights = {p['id']: number(p.get('habitual_servings')) for p in people}
    if any(v is None or not 0 < v <= 10 for v in weights.values()):
        raise CookingReviewError('cooking_review_servings_required',
                                 '함께 먹는 가족의 평소 식사량을 먼저 저장해 주세요.')
    if capture.unresolved_ingredient or any(c.target_unknown or c.replacement_source_unknown for c in capture.changes):
        raise ValueError('확인하지 못한 재료·가족 대상을 먼저 수정해 주세요.')
    planned = number(draft['planned_servings'])
    if planned is None or planned <= 0:
        raise ValueError('전체 조리 인분을 확인해 주세요.')
    from .pre_cooking_substitutions import effective_catalog, effective_steps, stored_plan
    family_changes = (stored_plan(draft) or {}).get('family_changes', [])
    if family_changes:
        prepared = [Change.model_validate(change) for change in family_changes]
        occupied = {(change.ingredient_id, change.member_id) for change in capture.changes}
        if any((change.ingredient_id, change.member_id) in occupied for change in prepared):
            raise ValueError('가족별 확정 재료 변경과 조리 중 변경이 겹칩니다. 조리안을 다시 확인해 주세요.')
        capture = capture.model_copy(update={'changes': [*prepared, *capture.changes]})
    lines = cooking_ingredient_lines(draft)
    plan_steps = effective_steps(draft)
    if plan_steps:
        candidate = {'ingredients': lines, 'servings': planned,
                     'nutrition_per_serving': stored_plan(draft)['nutrition_per_serving'],
                     'nutrition_source': 'confirmed_cooking_plan'}
    elif plan_steps is None:
        candidate = recipe_candidate(recommendation, draft.get('recipe_ref'))
    else:
        candidate = None
    original, _ = recipe_nutrition_basis(candidate, planned)
    # Include removed originals for the nutrition delta, even if absent from the new dish.
    ids = set(original) | {line['ingredient_id'] for line in lines} | {c.ingredient_id for c in capture.changes}
    needs_rules = any(c.quantity is not None and c.unit not in SI for c in capture.changes)
    catalog = effective_catalog(repo, draft, ids=tuple(ids), with_conversions=needs_rules)
    facts_by_change = {}
    common = {}
    for line in lines:
        if not line.get('ingredient_id'):
            raise ValueError('레시피 재료 연결을 확인해 주세요.')
        key, g = line['ingredient_id'], number(line.get('quantity_g'))
        prior = common.get(key, {'ingredient_id': key, 'name': line['name'], 'quantity_g': 0.0})
        prior['quantity_g'] = prior['quantity_g'] + g if prior['quantity_g'] is not None and g is not None else None
        common[key] = prior
    # An added quantity can be known even when the recipe's initial weight is unknown.
    common_unknown_deltas = {key: 0.0 for key, line in common.items()
                             if line['quantity_g'] is None and key in original and original[key] is None}
    from .family_meals import known_food_conflict
    from .lg_kini_repository import enabled
    frozen = (stored_plan(draft) or {}).get('food_catalog_snapshots', {})

    def conflicts(person, iid, name):
        item = catalog.get(iid, {})
        names = [name, item.get('nutrition_food_name', '')]
        # Only unmodified catalog names can stand in for the live name lookup.
        if enabled() and iid not in frozen and item.get('name'):
            names.append(item['name'])
            iid = None
        return known_food_conflict(repo.db, person, names, iid)

    def apply(lines, unknown_deltas, change, targets):
        item = catalog.get(change.ingredient_id)
        if not item or (change.member_id is not None and change.member_id not in selected):
            raise ValueError('재료·가족 대상을 확인해 주세요.')
        if change.replacement_source_id is not None:
            if change.replacement_source_id == change.ingredient_id or change.replacement_source_id not in common:
                raise ValueError('교체할 원래 재료를 확인해 주세요.')
            lines.pop(change.replacement_source_id, None)
            unknown_deltas.pop(change.replacement_source_id, None)
        if change.operation == 'exclude':
            lines.pop(change.ingredient_id, None)
            unknown_deltas.pop(change.ingredient_id, None)
            return
        if any(conflicts(p, item['id'], item['name']) for p in targets):
            raise ValueError('등록된 알레르기·제한과 충돌하는 재료입니다.')
        facts = change_facts(item, change)
        facts_by_change[(change.ingredient_id, change.member_id)] = facts
        g = facts.get('input_g')
        previous = lines.get(item['id'], {}).get('quantity_g', 0)
        if change.operation == 'add':
            if item['id'] in unknown_deltas:
                delta = unknown_deltas[item['id']]
                unknown_deltas[item['id']] = delta + g if delta is not None and g is not None else None
            g = previous + g if previous is not None and g is not None else None
        else:
            unknown_deltas.pop(item['id'], None)
        lines[item['id']] = {'ingredient_id': item['id'], 'name': item['name'], 'quantity_g': g,
                            'original_quantity': change.quantity, 'original_unit': change.unit,
                            'inventory_exact': change.unit in {'g','kg'} and g is not None and
                                (change.operation != 'add' or lines.get(item['id'], {}).get('inventory_exact', True)),
                            'conversion_source': facts.get('conversion_source', 'unknown')}

    for change in capture.changes:
        if change.member_id is None:
            apply(common, common_unknown_deltas, change, people)
    portions, usage = [], {}
    total_weight = sum(weights.values())
    remaining = 1 - capture.leftover_ratio
    for person in people:
        ratio = weights[person['id']] / total_weight
        lines = deepcopy(common)
        for line in lines.values():
            if line['quantity_g'] is not None:
                line['quantity_g'] *= ratio
        unknown_deltas = {key: value * ratio if value is not None else None
                          for key, value in common_unknown_deltas.items()}
        for change in capture.changes:
            if change.member_id == person['id']:
                apply(lines, unknown_deltas, change, [person])
        for line in lines.values():
            if conflicts(person, line['ingredient_id'], line['name']):
                raise ValueError('현재 프로필의 알레르기·제한을 다시 확인해 주세요.')
            key, g = line['ingredient_id'], line['quantity_g']
            prior = usage.get(key, {'ingredient_id': key, 'name': line['name'], 'quantity_g': 0.0})
            prior['quantity_g'] = prior['quantity_g'] + g if prior['quantity_g'] is not None and g is not None else None
            prior['inventory_exact'] = prior.get('inventory_exact', True) and line.get('inventory_exact', True)
            usage[key] = prior
        plan = stored_plan(draft)
        if plan:
            from .recipe_adaptation import check_composition
            check_composition(repo,{'ingredients':catalog,'people':[person],'recommendation':recommendation},
                              {'ingredients':list(lines.values())},
                              original=(plan.get('evidence') or {}).get('kind') == 'confirmed_original')
        totals, source = adjusted_recipe_nutrition(
            candidate, planned * ratio, ingredient_weights(lines.values()), catalog,
            remaining=remaining, unknown_deltas=unknown_deltas)
        for constraint in person.get('constraints', []):
            if constraint['kind'] == 'meal_sodium_max_mg':
                limit = number(constraint['value'])
                if limit is None or (totals['sodium_mg'] is not None and totals['sodium_mg'] > limit):
                    raise ValueError('등록한 나트륨 제한을 확인해 주세요.')
        portions.append({'member_id': person['id'], 'name': person['name'], 'weight': weights[person['id']],
                         'servings': planned * remaining * ratio, 'ratio': ratio,
                         'ingredients': list(lines.values()), 'nutrition': totals, 'nutrition_source': source})
    deferred = {'defer_intake': True, 'cooked_on': str(kst_today()),
                'change_facts': [facts_by_change.get((c.ingredient_id, c.member_id), {}) for c in capture.changes],
                'meal_slot': recommendation['conditions']['meal_type']} if defer_intake else {}
    return {**deferred, 'policy_version': NUTRITION_POLICY, 'participant_ids': selected,
            'leftover_ratio': capture.leftover_ratio, 'leftover_declared': capture.leftover_declared,
            'missing_segments': capture.missing_segments, 'changes': [c.model_dump(mode='json') for c in capture.changes],
            'portions': portions, 'usage': list(usage.values()), 'estimation_label': '프로필 기준 추정 섭취량'}


COUNT_UNITS = {'개','모','통','봉','팩','장','알','송이','줄기','쪽'}


def explicit_counts(draft, review):
    """Only a known whole-dish count can replace a mass-based stock operation."""
    original = {line['ingredient_id'] for line in cooking_ingredient_lines(draft)}
    personal = {key for c in review['changes'] if c.get('member_id') is not None
                for key in (c['ingredient_id'], c.get('replacement_source_id'))}
    return {c['ingredient_id']: (c['quantity'], c['unit']) for c in review['changes']
            if c['ingredient_id'] not in personal and c.get('quantity') is not None
            and c.get('unit') in COUNT_UNITS and not c.get('planned')
            and (c['operation'] == 'set' or (c['operation'] == 'add' and c['ingredient_id'] not in original))}


def deduct_known_usage(repo, identifier, review, request_id, *, counts=None):
    """Apply known usage in FIFO order, journaling each lot in its original unit."""
    # This uses the same lock order as A's apply_inventory_event.
    repo.db.execute('SELECT pg_advisory_xact_lock(hashtextextended(?,81202))', (repo.account_id,))
    prior = repo.db.execute("SELECT id FROM kini_private.inventory_events WHERE account_id=? AND cooking_session_id=? AND status='applied'",
                            (repo.account_id, identifier)).fetchall()
    if prior:
        # Pre-existing A events must not be silently deducted a second time.
        return [], [{'reason': 'existing_inventory_event_requires_reconciliation'}]
    # Vision/A can confirm stock-out before it has a cooking-session link.
    # Never interpret that missing link as permission to deduct again.
    unlinked = repo.db.execute("""SELECT e.items FROM kini_private.inventory_events e
        JOIN kini_private.cooking_sessions s ON s.account_id=e.account_id AND s.id=?
        WHERE e.account_id=? AND e.event_type='stock_out' AND e.status='applied'
        AND e.cooking_session_id IS NULL AND e.applied_at>=s.started_at""", (identifier, repo.account_id)).fetchall()
    needed = {line['ingredient_id'] for line in review['usage']}
    if any(not item.get('ingredient_id') or item['ingredient_id'] in needed
           for row in unlinked for item in obj(row['items'], list)):
        return [], [{'reason': 'unlinked_A_stock_out_requires_reconciliation'}]
    sql = inventory_select(repo.db, '''SELECT i.*{mass} FROM kini_private.inventory_items i
        WHERE i.account_id=? AND i.quantity>0 ORDER BY i.received_at,i.id FOR UPDATE''')
    lots = [dict(r) for r in repo.db.execute(sql, (repo.account_id,)).fetchall()]
    changes, pending, measured = [], [], []
    today = kst_today()
    rules = inventory_mass_rules(repo.db, [r for r in lots if r['ingredient_id'] in needed
                                           and r['ingredient_id'] not in (counts or {})])
    for usage in review['usage']:
        count = (counts or {}).get(usage['ingredient_id'])
        amount = count[0] if count else usage['quantity_g']
        available = []
        for lot in lots:
            if (lot['ingredient_id'] != usage['ingredient_id'] or (number(lot['quantity']) or 0) <= 0
                    or (lot.get('expires_on') and str(lot['expires_on'])[:10] < str(today))):
                continue
            if count:
                factor = Decimal(1) if lot['unit'] == count[1] else None
            else:
                factor, _ = inventory_mass_basis(lot, rules.get(lot['ingredient_id'], ()))
            if factor:
                available.append((lot, factor))
        balance_total = sum(Decimal(str(r['quantity'])) * factor for r, factor in available)
        remaining = Decimal(str(amount)) if amount is not None else None
        tolerance = Decimal(0) if count else Decimal('0.000001')
        if (remaining is None or (not count and not usage.get('inventory_exact', True))
                or (remaining > 0 and not available) or balance_total + tolerance < remaining):
            pending.append({'ingredient_id': usage['ingredient_id'], 'reason': 'usage_or_stock_quantity_unconfirmed'})
            continue
        for lot, factor in available:
            balance = Decimal(str(lot['quantity']))
            used = min(remaining, balance * factor)
            if used > 0:
                after = (mass_balance(balance, used, factor) if not count and lot['unit'] not in SI
                         else balance - used / factor)
                if lot['unit'] not in ('g', 'kg') and after > 0:
                    measured.append((dict(lot), after))
                changes.append({'id': str(uuid4()), 'inventory_item_id': inventory_item_id(lot['id']), 'ingredient_id': usage['ingredient_id'],
                                'unit': lot['unit'], 'before': balance, 'after': after,
                                'delta': after - balance})
                lot['quantity'] = after
                remaining -= used
    if not changes:
        return [], pending
    from .private_ids import canonical_private_storage
    cooking_cast = 'text' if canonical_private_storage() else 'uuid'
    payload = inventory_journal_json(changes)
    event = repo.db.execute(f"""SELECT kini_private.apply_inventory_event(
        ?,?::uuid,?,'cooking','manual',?::{cooking_cast},?::jsonb) AS event_id""",
        (repo.account_id, request_id, digest(payload), identifier, payload)).fetchone()
    for lot, after in measured:
        retain_measured_weight(repo, lot, after)
    return [inventory_event_id(event['event_id'])], pending


def cancel_cooking(repo, identifier, data):
    if not isinstance(data, dict) or set(data) != {'confirmed'} or data['confirmed'] is not True:
        raise CookingReviewError('confirmation_required', '조리 취소를 확인해 주세요.')
    result = {'id': identifier, 'status': 'cancelled'}
    with repo.db:
        # Serialize with review saves, meal recording and stock deductions.
        lock_account(repo)
        keys = (repo.account_id, identifier)
        row = repo.db.execute('SELECT * FROM kini_private.cooking_sessions WHERE account_id=? AND id=? FOR UPDATE',
                              keys).fetchone()
        if not row:
            raise PermissionError()
        if row['status'] == 'cancelled':
            return result
        draft = decode_row(row)
        if (draft['status'] not in ('active', 'paused') or stored_review(draft) is not None
                or repo.db.execute("""SELECT id FROM kini_private.inventory_events
                    WHERE account_id=? AND cooking_session_id=? AND status IN ('pending','applied') LIMIT 1""",
                                   keys).fetchone()
                or repo.db.execute('SELECT id FROM kini_private.meals WHERE account_id=? AND save_request_key=? LIMIT 1',
                                   (repo.account_id, server_key(cooking_nonce(draft)))).fetchone()):
            raise CookingReviewError('cooking_cancel_conflict',
                                     '조리 기록이나 재고 처리가 진행된 조리는 취소할 수 없어요.', 409)
        repo.db.execute("""UPDATE kini_private.cooking_sessions
            SET status='cancelled', revision=revision+1, completed_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
            WHERE account_id=? AND id=? AND status IN ('active','paused')""", keys)
    return result


def save_review(repo, identifier, data):
    value = ReviewInput.model_validate(data)
    key = uuid_id(value.request_id)
    if value.confirmed is not True or value.capture.phase not in {'review', 'confirmed'}:
        raise ValueError('종료 요약을 먼저 확인해 주세요.')
    fingerprint = digest(value.model_dump(mode='json', exclude=set() if value.defer_intake else {'defer_intake'}))
    with repo.db:
        lock_account(repo)
        draft, recipe = cooking_draft(repo, identifier)
        previous = stored_review(draft)
        if previous:
            if previous['request_key'] != key or previous['payload_hash'] != fingerprint:
                raise ValueError('이미 확인한 조리 기록입니다. 저장 결과를 조회해 주세요.')
            return {'status': 'cooking_saved', 'review': previous, 'replayed': True}
        from .pre_cooking_substitutions import stored_plan
        recommendation = (repo.cooking_scope(draft['request_id']) if stored_plan(draft)
                          else repo.recommendation(draft['request_id']))
        people = repo.members(recommendation['participant_ids'])
        if draft['status'] != 'active' or dialogue_context(
                repo, draft, recipe=recipe, people=people)['version'] != value.context_version:
            raise CookingReviewError('cooking_review_context_changed',
                                     '조리 내용이나 가족 정보가 바뀌었어요. 최신 조리안으로 요약을 다시 확인해 주세요.', 409)
        for change in value.capture.changes:
            change.planned = False
        if value.defer_intake:
            # Preserve the full batch. Consumption is only determined on /eat.
            value.capture.leftover_ratio = 0
            value.capture.leftover_declared = False
        review = materialize(repo, draft, value.capture, defer_intake=value.defer_intake,
                             recommendation=recommendation, people=people)
        if value.defer_intake:
            event_ids, pending = deduct_known_usage(repo, draft['id'], review, key,
                                                   counts=explicit_counts(draft, review))
        else:
            event_ids, pending = deduct_known_usage(repo, draft['id'], review, key)
        review.update(request_key=key, payload_hash=fingerprint, inventory_event_ids=event_ids, inventory_pending=pending)
        lines = deepcopy(draft['ingredients'])
        if not lines:
            raise ValueError('조리 재료가 없습니다.')
        lines[0][KEY] = review
        update_ingredients(repo,draft['id'],lines)
    return {'status': 'cooking_saved', 'review': review, 'replayed': False}


def pending_changes(ingredients, review):
    """Compare with the planned lines, never with the final stock or the current recipe."""
    planned = [*ingredients, *ingredients[0].get(UNMEASURED_KEY, [])]
    original = {line['ingredient_id'] for line in planned}
    names = {line['ingredient_id']: line['name'] for line in [*planned, *review['usage']]
             if line.get('ingredient_id') and line.get('name')}
    unweighed = {(p['member_id'], line['ingredient_id']) for p in review['portions']
                 for line in p['ingredients'] if line.get('quantity_g') is None}
    shared = {c['ingredient_id'] for c in review['changes']
              if c.get('member_id') is None and c['operation'] != 'exclude'}
    changes = []
    facts = review.get('change_facts', [])
    for index, c in enumerate(review['changes']):
        key, member = c['ingredient_id'], c.get('member_id')
        item = {'name': names.get(key, '재료'), 'replaces': names.get(c.get('replacement_source_id')),
                **{k: c.get(k) for k in ('member_id', 'operation', 'quantity', 'unit')}}
        # "set" can specify the whole amount of a newly introduced ingredient.
        if (c['operation'] != 'exclude' and not c.get('replacement_source_id') and key not in original
                and not (member and key in shared) and c.get('quantity') != 0):
            item['is_new'] = True
        if index < len(facts) and facts[index]:
            item['input_facts'] = facts[index]
        elif c['operation'] != 'exclude' and any(k == key and member in (None, mid) for mid, k in unweighed):
            item['weight_unknown'] = True
        changes.append(item)
    return changes


def resolve_pending_counts(repo, batches):
    """Fill an old, not-yet-eaten batch only from its pinned base and new count additions.

    Never replay cooking or stock events. GET operates on decoded copies only.
    Batches saved with change_facts require no catalog access here.
    """
    from .pre_cooking_substitutions import effective_steps, stored_plan
    eligible = []
    ids = set()
    for draft, review in batches:
        if ('change_facts' in review or not review.get('defer_intake') or review.get('meal_request_key')
                or not review.get('changes') or review.get('leftover_ratio') or not stored_plan(draft)):
            continue
        planned = number(draft['planned_servings'])
        if not planned or not effective_steps({**draft, 'planned_servings': planned}):
            continue
        original = {line['ingredient_id'] for line in draft['ingredients']}
        try:
            changes = [Change.model_validate(c) for c in review['changes']]
        except ValidationError:
            continue
        if not all(c.unit in COUNT_UNITS and c.quantity and not c.planned and not c.target_unknown and
                   c.operation in ('set', 'add') and c.member_id is None and not c.replacement_source_unknown and
                   c.replacement_source_id is None and c.ingredient_id not in original for c in changes):
            continue
        keys = {c.ingredient_id for c in changes}
        if len(keys) != len(changes) or any(
                {line['ingredient_id'] for line in p['ingredients'] if line.get('quantity_g') is None} != keys
                for p in review['portions']):
            continue
        eligible.append((review, stored_plan(draft)['nutrition_per_serving'], changes))
        ids.update(keys)
    if not ids:
        return
    catalog = repo.cooking_ingredients(tuple(ids), with_conversions=True)
    for review, base, changes in eligible:
        names = {line['ingredient_id']: line['name'] for line in review['usage']}
        if any(c.ingredient_id not in catalog or catalog[c.ingredient_id]['name'] != names.get(c.ingredient_id)
               for c in changes):
            continue
        facts = {c.ingredient_id: change_facts(catalog[c.ingredient_id], c) for c in changes}
        if not all(f.get('nutrition') for f in facts.values()):
            continue
        review['change_facts'] = list(facts.values())
        for line in review['usage']:
            if f := facts.get(line['ingredient_id']):
                line.update(quantity_g=f['input_g'], inventory_exact=False)
        for p in review['portions']:
            for line in p['ingredients']:
                if f := facts.get(line['ingredient_id']):
                    line.update(quantity_g=f['input_g'] * p['ratio'], inventory_exact=False,
                                conversion_source=f['conversion_source'])
            for key, previous in p['nutrition'].items():
                if previous is None and number(base.get(key)) is not None and all(
                        key in f['nutrition'] for f in facts.values()):
                    extra = sum(f['nutrition'][key] for f in facts.values())
                    p['nutrition'][key] = base[key] * p['servings'] + extra * p['ratio']


def pending_intakes(repo, member_id=None):
    """Saved batches survive a reload. Never return dialogue, request keys or private profiles."""
    compact = compact_storage()
    column = 'ingredients,review' if compact else 'ingredients'
    predicate = ''
    if getattr(repo.db, 'is_postgres', False):
        source = "review->'confirmation'" if compact else "ingredients->0->'_confirmed_cooking_review'"
        predicate = f" AND {source}->>'defer_intake'='true'"
    rows = repo.db.execute(f"""SELECT id,menu_name,planned_servings,{column}
        FROM kini_private.cooking_sessions WHERE account_id=? AND status='active'{predicate}
        ORDER BY updated_at DESC,id DESC""", (repo.account_id,)).fetchall()
    batches = []
    for row in rows:
        draft = decode_row(row)
        review = stored_review(draft)
        if not review or not review.get('defer_intake') or review.get('meal_request_key'):
            continue
        if member_id and member_id not in review['participant_ids']:
            continue
        batches.append((draft, review))
    resolve_pending_counts(repo, batches)
    pending = []
    for draft, review in batches:
        personal = any(c.get('member_id') is not None for c in review['changes'])
        changes = pending_changes(draft['ingredients'], review)
        energy_unavailable = all(p['nutrition'].get('energy_kcal') is None for p in review['portions'])
        pending.append({'session_id': str(draft['id']), 'menu_name': draft['menu_name'],
                        'planned_servings': number(draft['planned_servings']), 'meal_slot': review['meal_slot'],
                        'cooked_on': review['cooked_on'], 'personalized': personal, 'changes': changes,
                        'energy_unavailable': energy_unavailable,
                        'members': [{'member_id': p['member_id'], 'name': p['name'], 'ratio': p['ratio']}
                                    for p in review['portions']]})
    return pending


def intake_shares(review, rows):
    people = {p['member_id']: p for p in review['portions']}
    if not isinstance(rows, list) or len(rows) != len(people):
        raise ValueError('함께 먹은 가족의 비율을 확인해 주세요.')
    shares = {}
    personal = any(c.get('member_id') is not None for c in review['changes'])
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'member_id', 'percent'}:
            raise ValueError('섭취 비율을 확인해 주세요.')
        mid, pct = entity_id(row['member_id']), row['percent']
        if mid not in people or mid in shares or type(pct) is not int or not 0 <= pct <= 100:
            raise ValueError('가족별로 0부터 100까지의 정수를 입력해 주세요.')
        if personal and pct > people[mid]['ratio'] * 100 + 1e-9:
            raise CookingReviewError('personal_portion_exceeded', '개인별 재료가 다른 요리는 각자 배분된 양까지 입력해 주세요.')
        shares[mid] = pct
    if not 0 < sum(shares.values()) <= 100:
        raise CookingReviewError('invalid_intake_total', '섭취 비율의 합은 1~100%여야 해요.', 400)
    return shares


def _replay_intake(repo, draft, review, key, signature):
    # Appending a later dish changes the meal's save key. The cooking session
    # still identifies its own request, provided its food hasn't been removed.
    conflict = '이전 식사 완료 요청의 결과를 먼저 확인해 주세요.'
    if review.get('meal_request_key') != key:
        raise ValueError(conflict)
    if 'meal_payload_hash' not in review:
        rows = repo.db.execute('SELECT id,payload_hash FROM kini_private.meals WHERE account_id=? AND save_request_key=? ORDER BY id',
                               (repo.account_id, server_key(key))).fetchall()
        if not rows or any(r['payload_hash'] != signature for r in rows):
            raise ValueError(conflict)
        ids = [entity_id(r['id']) for r in rows]
    else:
        ids = review['meal_record_ids']
        if not ids or review['meal_payload_hash'] != signature:
            raise ValueError(conflict)
        marks = ','.join('?' for _ in ids)
        rows = repo.db.execute(f"""SELECT id,items FROM kini_private.meals
            WHERE account_id=? AND status='confirmed' AND id IN ({marks})""",
            (repo.account_id, *ids)).fetchall()
        linked = {entity_id(row['id']) for row in rows
                  if any(item.get('cooking_session_id') == draft['id'] for item in obj(row['items'], list))}
        if linked != set(ids):
            raise ValueError(conflict)
    return {'status': 'saved', 'record_ids': ids, 'replayed': True}


def _save_dish(repo, existing, mid, day, slot, item, key, signature):
    if existing is None:
        row = repo.db.execute('''INSERT INTO kini_private.meals
            (account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
            VALUES (?,?,?,?,'confirmed',?::jsonb,?,?,CURRENT_TIMESTAMP) RETURNING id''',
            (repo.account_id, mid, day, slot, items_json([item]), server_key(key), signature)).fetchone()
        return entity_id(row['id'])

    previous = obj(existing['items'], list)
    if existing['status'] == 'draft':
        raise CookingReviewError('meal_draft_conflict', '작성 중인 식사 기록을 먼저 확인해 주세요.', 409)
    if any(i.get('cooking_session_id') == item['cooking_session_id'] for i in previous):
        raise CookingReviewError('dish_already_recorded', '이미 이 요리를 기록했어요. 식사 기록을 다시 확인해 주세요.', 409)
    # A manual save key must stay retired even after this meal is later deleted.
    # Cooking requests have their own durable confirmation in the session.
    if existing['save_request_key'] and not any(i.get('cooking_session_id') for i in previous):
        from .private_deletion import remember_replaced_request
        remember_replaced_request(repo, existing['save_request_key'])
    # Only encode the new dish. Preserve the snapshots and feedback already
    # attached to this member's meal, including any incomplete nutrients.
    items = items_json([item], existing=previous)
    row = repo.db.execute("""UPDATE kini_private.meals
        SET status='confirmed',items=?::jsonb,save_request_key=?,payload_hash=?,revision=revision+1,
            confirmed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
        WHERE account_id=? AND member_id=? AND id=? AND revision=? RETURNING id""",
        (items, server_key(key), signature, repo.account_id, mid, existing['id'], existing['revision'])).fetchone()
    if not row:
        raise CookingReviewError('meal_changed', '식사 기록이 변경됐어요. 다시 확인해 주세요.', 409)
    return entity_id(row['id'])


def eat_review(repo, identifier, data):
    if set(data)-{'request_id','confirmed','eaten_at','portions','percentages','meal_slot'} or not {'request_id','confirmed'} <= set(data) or data['confirmed'] is not True:
        raise ValueError('식사 완료를 확인해 주세요.')
    key = uuid_id(data['request_id'])
    day = None
    if 'eaten_at' in data:
        if not isinstance(data['eaten_at'], str):
            raise ValueError('식사 날짜를 확인해 주세요.')
        at = datetime.fromisoformat(data['eaten_at'].replace('Z', '+00:00'))
        if at.tzinfo is None:
            raise ValueError('식사 시간대가 필요합니다.')
        day = str(at.astimezone(ZoneInfo('Asia/Seoul')).date())
    signature = digest(data)
    with repo.db:
        lock_account(repo)
        from .private_deletion import assert_not_deleted
        assert_not_deleted(repo,key,identifier)
        draft = session(repo, identifier)
        assert_not_deleted(repo,key,cooking_nonce(draft))
        review = stored_review(draft)
        if review is None:
            raise ValueError('조리 종료 요약을 먼저 저장해 주세요.')
        if draft['status'] == 'completed':
            return _replay_intake(repo, draft, review, key, signature)
        if draft['status'] != 'active':
            raise ValueError('진행 상태를 확인해 주세요.')
        amounts = shares = None
        if review.get('defer_intake'):
            # Older clients supplied both fields. Never let them override the saved batch.
            slot = review['meal_slot']
            if (day is not None and day != review['cooked_on']) or data.get('meal_slot', slot) != slot:
                raise CookingReviewError('intake_schedule_locked', '조리 날짜와 끼니는 변경할 수 없어요.', 400)
            day = review['cooked_on']
            if 'portions' in data or day > str(kst_today()):
                raise ValueError('저장된 조리 날짜와 섭취 비율을 확인해 주세요.')
            shares = intake_shares(review, data.get('percentages'))
            resolve_pending_counts(repo, [(draft, review)])
            amounts = {mid: draft['planned_servings'] * pct / 100 for mid, pct in shares.items()}
        elif day is None or 'percentages' in data or 'meal_slot' in data:
            raise ValueError('기존 조리 기록의 섭취량을 확인해 주세요.')
        elif 'portions' in data:
            rows=data['portions']
            if not isinstance(rows,list) or not rows or len(rows)>8:
                raise ValueError('가족별 실제 섭취량을 확인해 주세요.')
            amounts={}
            for row in rows:
                if not isinstance(row,dict) or set(row)!={'member_id','servings'}:
                    raise ValueError('가족별 실제 섭취량을 확인해 주세요.')
                mid=entity_id(row['member_id']); amount=number(row['servings'])
                if mid in amounts or amount is None or not 0<=amount<=10:
                    raise ValueError('가족별 실제 섭취량을 확인해 주세요.')
                amounts[mid]=amount
            if set(amounts)!={p['member_id'] for p in review['portions']}:
                raise ValueError('함께 먹은 가족의 섭취량을 각각 확인해 주세요.')
            for p in review['portions']:
                allocated=p['servings']/(1-review['leftover_ratio']) if review['leftover_ratio']<1 else draft['planned_servings']*p['ratio']
                if amounts[p['member_id']]>allocated or (amounts[p['member_id']]>0 and p['servings']<=0):
                    raise ValueError('조리한 배분량 안에서 실제 섭취량을 확인해 주세요.')
        recommendation = repo.recommendation(draft['request_id'])
        if not review.get('defer_intake'):
            slot = recommendation['conditions']['meal_type']
        if not isinstance(slot, str) or slot not in {'breakfast', 'lunch', 'dinner'}:
            raise ValueError('식사 구분을 확인해 주세요.')
        leftover = (100 - sum(shares.values())) / 100 if shares else review['leftover_ratio']
        shared = shares and all(c.get('member_id') is None for c in review['changes'])
        rows = repo.db.execute("""SELECT id,member_id,status,items,revision,save_request_key
            FROM kini_private.meals WHERE account_id=? AND
            ((meal_date=? AND meal_slot=?) OR save_request_key=?) FOR UPDATE""",
            (repo.account_id, day, slot, server_key(key))).fetchall()
        if any(runtime_key(row['save_request_key']) == key for row in rows):
            raise CookingReviewError('meal_request_conflict', '이미 사용한 식사 저장 요청이에요.', 409)
        existing = {entity_id(row['member_id']): row for row in rows}
        result = []
        for portion in review['portions']:
            mid = portion['member_id']
            repo.members([mid])
            actual=amounts[mid] if amounts is not None else portion['servings']
            if actual <= 0:
                continue
            if mid in existing and not shares:
                raise CookingReviewError('meal_already_recorded',
                                         '이미 기록한 끼니입니다. 기존 기록을 수정해 주세요.', 409)
            source = portion.get('nutrition_source')
            scale=actual/portion['servings']
            nutrition={k:v*scale if v is not None else None for k,v in portion['nutrition'].items()}
            # Shared dishes can be split differently from the original profile weights.
            # Personal substitutions stay attached to their original portions.
            allocation = scale / (1 - leftover) if shared else 1
            from .lg_kini_cooking import meal_menu_name
            item = meal_snapshot(str(uuid5(UUID(key), mid)), meal_menu_name(draft,recommendation,mid), actual, 'servings',
                                 nutrition, recipe_ref=draft['recipe_ref'],
                                 basis={'source': source or review['policy_version'], 'cooking_session_id': draft['id']})
            item.update(cooking_session_id=draft['id'], ingredients=[{
                            **line,'unit':'g','allocated_quantity':number(line.get('quantity_g'))*allocation
                              if number(line.get('quantity_g')) is not None else None,
                            'consumed_quantity':number(line.get('quantity_g'))*(1-review['leftover_ratio'])*scale
                              if number(line.get('quantity_g')) is not None else None}
                            for line in portion['ingredients']],
                        estimate={'policy_version': review['policy_version'], 'weight': portion['weight'],
                                  'ratio': portion['ratio'] * allocation, 'leftover_ratio': leftover,
                                  'label': '전체 조리량 기준 섭취 비율' if shares else review['estimation_label'],
                                  'missing_segments': review['missing_segments'],
                                  **({'nutrition_source': source} if source else {})})
            result.append(_save_dish(repo, existing.get(mid), mid, day, slot, item, key, signature))
        if not result:
            raise ValueError('기록할 식사량이 없습니다.')
        review['meal_request_key'], review['meal_record_ids'] = key, result
        if shares:
            review.update(meal_payload_hash=signature, intake_percentages=shares, leftover_ratio=leftover, leftover_declared=True,
                          meal_slot=slot, meal_date=day)
        lines = deepcopy(draft['ingredients'])
        lines[0][KEY] = review
        update_ingredients(repo,draft['id'],lines,completed=True)
    return {'status': 'saved', 'record_ids': result, 'replayed': False}
