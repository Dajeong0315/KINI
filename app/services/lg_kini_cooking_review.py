"""Confirmed cooking snapshot and later profile-estimated meal, no raw audio/text.

Uses the existing extensible ingredients JSON, leaving recipe_ref byte-for-byte
compatible with the recommendation FK trigger. No schema/permission changes.
"""
from .meal_storage import items_json
from .cooking_storage import compact_storage, decode_row, update_ingredients
from collections import defaultdict
from .private_nonces import server_key
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from .cooking_capture import Capture
from .lg_kini_ids import entity_id
from .private_ids import inventory_item_id, inventory_event_id, uuid_id
from .lg_kini_repository import meal_nutrition, meal_snapshot, number, obj, uid
from .meal_reporting import kst_today
from .lg_kini_cooking import (
    adjusted_recipe_nutrition, cooking_ingredient_lines, dialogue_context, digest, ingredient_deltas,
    ingredient_weights, lock_account, recipe_candidate, recipe_nutrition_basis, session, cooking_nonce,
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


def grams(repo, ingredient_id, amount, unit):
    if amount is None:
        return None
    if unit == 'g':
        return amount
    from .unit_conversion import convert_quantity
    result = convert_quantity(repo.db, amount, unit, ingredient_id)
    return result['quantity_g']


def materialize(repo, draft, capture):
    """Rebuild all facts server-side; browser nutrition/weights are never accepted."""
    recommendation = repo.recommendation(draft['request_id'])
    selected = capture.participant_ids
    if not selected or not set(selected) <= set(recommendation['participant_ids']):
        raise ValueError('추천에서 선택한 가족을 확인해 주세요.')
    people = sorted(repo.members(selected), key=lambda p: selected.index(p['id']))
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
        from .cooking_capture import Change
        prepared = [Change.model_validate(change) for change in family_changes]
        occupied = {(change.ingredient_id, change.member_id) for change in capture.changes}
        if any((change.ingredient_id, change.member_id) in occupied for change in prepared):
            raise ValueError('가족별 확정 재료 변경과 조리 중 변경이 겹칩니다. 조리안을 다시 확인해 주세요.')
        capture = capture.model_copy(update={'changes': [*prepared, *capture.changes]})
    catalog = effective_catalog(repo, draft)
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
        if any(known_food_conflict(repo.db, p, [item['name'],item.get('nutrition_food_name','')], item['id']) for p in targets):
            raise ValueError('등록된 알레르기·제한과 충돌하는 재료입니다.')
        g = grams(repo, item['id'], change.quantity, change.unit)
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
                            'conversion_source': 'entered_metric_mass' if change.unit in {'g','kg'} else 'ingredient_reference_or_unknown'}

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
            if known_food_conflict(repo.db, person, [line['name'],catalog.get(line['ingredient_id'],{}).get('nutrition_food_name','')], line['ingredient_id']):
                raise ValueError('현재 프로필의 알레르기·제한을 다시 확인해 주세요.')
            key, g = line['ingredient_id'], line['quantity_g']
            prior = usage.get(key, {'ingredient_id': key, 'name': line['name'], 'quantity_g': 0.0})
            prior['quantity_g'] = prior['quantity_g'] + g if prior['quantity_g'] is not None and g is not None else None
            prior['inventory_exact'] = prior.get('inventory_exact', True) and line.get('inventory_exact', True)
            usage[key] = prior
        if stored_plan(draft):
            from .recipe_adaptation import check_composition
            check_composition(repo,{'ingredients':catalog,'people':[person],'recommendation':recommendation},
                              {'ingredients':list(lines.values())})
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
    return {'policy_version': NUTRITION_POLICY, 'participant_ids': selected,
            'leftover_ratio': capture.leftover_ratio, 'leftover_declared': capture.leftover_declared,
            'missing_segments': capture.missing_segments, 'changes': [c.model_dump(mode='json') for c in capture.changes],
            'portions': portions, 'usage': list(usage.values()), 'estimation_label': '프로필 기준 추정 섭취량'}


def deduct_known_usage(repo, identifier, review, request_id):
    """Reuse A's atomic journal; never infer weight for count/unknown stock."""
    grams_per_unit = {'g': 1, 'kg': 1000}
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
    lots = [dict(r) for r in repo.db.execute('SELECT * FROM kini_private.inventory_items WHERE account_id=? ORDER BY received_at,id FOR UPDATE',
                                            (repo.account_id,)).fetchall()]
    changes, pending = [], []
    today = kst_today()
    for usage in review['usage']:
        amount = usage['quantity_g']
        available = [r for r in lots if r['ingredient_id'] == usage['ingredient_id'] and
                     r['unit'] in grams_per_unit and obj(r.get('weight_info')).get('status') != 'estimated' and
                     number(r['quantity']) is not None and number(r['quantity']) > 0 and
                     (not r.get('expires_on') or str(r['expires_on'])[:10] >= str(today))]
        available_grams = sum(Decimal(str(r['quantity'])) * grams_per_unit[r['unit']] for r in available)
        remaining = Decimal(str(amount)) if amount is not None else None
        if remaining is None or not usage.get('inventory_exact', True) or available_grams + Decimal('0.000001') < remaining:
            pending.append({'ingredient_id': usage['ingredient_id'], 'reason': 'usage_or_stock_quantity_unconfirmed'})
            continue
        for lot in available:
            balance = Decimal(str(lot['quantity']))
            factor = grams_per_unit[lot['unit']]
            used = min(remaining, balance * factor)
            if used > 0:
                before = float(balance)
                after = float(balance - used / factor)
                changes.append({'id': str(uuid4()), 'inventory_item_id': inventory_item_id(lot['id']), 'ingredient_id': usage['ingredient_id'],
                                'unit': lot['unit'], 'before': before, 'after': after,
                                'delta': float(Decimal(str(after)) - Decimal(str(before)))})
                lot['quantity'] = after
                remaining -= used
    if not changes:
        return [], pending
    from .private_ids import canonical_private_storage
    cooking_cast = 'text' if canonical_private_storage() else 'uuid'
    event = repo.db.execute(f"""SELECT kini_private.apply_inventory_event(
        ?,?::uuid,?,'cooking','manual',?::{cooking_cast},?::jsonb) AS event_id""",
        (repo.account_id, request_id, digest(changes), identifier, json.dumps(changes))).fetchone()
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
    fingerprint = digest(value.model_dump(mode='json'))
    with repo.db:
        lock_account(repo)
        draft = session(repo, identifier)
        previous = stored_review(draft)
        if previous:
            if previous['request_key'] != key or previous['payload_hash'] != fingerprint:
                raise ValueError('이미 확인한 조리 기록입니다. 저장 결과를 조회해 주세요.')
            return {'status': 'cooking_saved', 'review': previous, 'replayed': True}
        if draft['status'] != 'active' or dialogue_context(repo, draft)['version'] != value.context_version:
            raise CookingReviewError('cooking_review_context_changed',
                                     '조리 내용이나 가족 정보가 바뀌었어요. 최신 조리안으로 요약을 다시 확인해 주세요.', 409)
        for change in value.capture.changes:
            change.planned = False
        review = materialize(repo, draft, value.capture)
        event_ids, pending = deduct_known_usage(repo, draft['id'], review, key)
        review.update(request_key=key, payload_hash=fingerprint, inventory_event_ids=event_ids, inventory_pending=pending)
        lines = deepcopy(draft['ingredients'])
        if not lines:
            raise ValueError('조리 재료가 없습니다.')
        lines[0][KEY] = review
        update_ingredients(repo,draft['id'],lines)
    return {'status': 'cooking_saved', 'review': review, 'replayed': False}


def eat_review(repo, identifier, data):
    if set(data)-{'request_id','confirmed','eaten_at','portions'} or not {'request_id','confirmed','eaten_at'} <= set(data) or data['confirmed'] is not True:
        raise ValueError('식사 완료를 확인해 주세요.')
    key = uuid_id(data['request_id'])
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
            if review.get('meal_request_key') != key:
                raise ValueError('이전 식사 완료 요청의 결과를 먼저 확인해 주세요.')
            rows = repo.db.execute('SELECT id,payload_hash FROM kini_private.meals WHERE account_id=? AND save_request_key=? ORDER BY id',
                                   (repo.account_id, server_key(key))).fetchall()
            if not rows or any(r['payload_hash'] != signature for r in rows):
                raise ValueError('이전 식사 완료 요청의 결과를 먼저 확인해 주세요.')
            return {'status': 'saved', 'record_ids': [entity_id(r['id']) for r in rows], 'replayed': True}
        if draft['status'] != 'active':
            raise ValueError('진행 상태를 확인해 주세요.')
        amounts=None
        if 'portions' in data:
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
        slot = recommendation['conditions']['meal_type']
        if slot not in {'breakfast', 'lunch', 'dinner'}:
            raise ValueError('식사 구분을 확인해 주세요.')
        result = []
        for portion in review['portions']:
            mid = portion['member_id']
            repo.members([mid])
            actual=amounts[mid] if amounts is not None else portion['servings']
            if actual <= 0:
                continue
            if repo.db.execute('SELECT id FROM kini_private.meals WHERE account_id=? AND member_id=? AND meal_date=? AND meal_slot=?',
                               (repo.account_id, mid, day, slot)).fetchone():
                raise CookingReviewError('meal_already_recorded',
                                         '이미 기록한 끼니입니다. 기존 기록을 수정해 주세요.', 409)
            source = portion.get('nutrition_source')
            scale=actual/portion['servings']
            nutrition={k:v*scale if v is not None else None for k,v in portion['nutrition'].items()}
            from .lg_kini_cooking import meal_menu_name
            item = meal_snapshot(str(uuid5(UUID(key), mid)), meal_menu_name(draft,recommendation,mid), actual, 'servings',
                                 nutrition, recipe_ref=draft['recipe_ref'],
                                 basis={'source': source or review['policy_version'], 'cooking_session_id': draft['id']})
            item.update(cooking_session_id=draft['id'], ingredients=[{
                            **line,'unit':'g','allocated_quantity':number(line.get('quantity_g')),
                            'consumed_quantity':number(line.get('quantity_g'))*(1-review['leftover_ratio'])*scale
                              if number(line.get('quantity_g')) is not None else None}
                            for line in portion['ingredients']],
                        estimate={'policy_version': review['policy_version'], 'weight': portion['weight'],
                                  'ratio': portion['ratio'], 'leftover_ratio': review['leftover_ratio'],
                                  'label': review['estimation_label'], 'missing_segments': review['missing_segments'],
                                  **({'nutrition_source': source} if source else {})})
            row = repo.db.execute('''INSERT INTO kini_private.meals
                (account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
                VALUES (?,?,?,?,'confirmed',?::jsonb,?,?,CURRENT_TIMESTAMP) RETURNING id''',
                (repo.account_id, mid, day, slot, items_json([item]), server_key(key), signature)).fetchone()
            result.append(entity_id(row['id']))
        if not result:
            raise ValueError('기록할 식사량이 없습니다.')
        review['meal_request_key'], review['meal_record_ids'] = key, result
        lines = deepcopy(draft['ingredients'])
        lines[0][KEY] = review
        update_ingredients(repo,draft['id'],lines,completed=True)
    return {'status': 'saved', 'record_ids': result, 'replayed': False}
