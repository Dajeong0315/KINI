"""Confirmed cooking snapshot and later profile-estimated meal, no raw audio/text.

Uses the existing extensible ingredients JSON, leaving recipe_ref byte-for-byte
compatible with the recommendation FK trigger. No schema/permission changes.
"""
from collections import defaultdict
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from .cooking_capture import Capture
from .lg_kini_repository import number, nutrients, obj, uid, WEEK_NUTRIENTS, meal_snapshot
from .lg_kini_cooking import digest, session, lock_account, dialogue_context, cooking_ingredient_lines

KEY = '_confirmed_cooking_review'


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
    from .pre_cooking_substitutions import effective_catalog
    catalog = effective_catalog(repo, draft)
    common = {}
    for line in cooking_ingredient_lines(draft):
        if not line.get('ingredient_id'):
            raise ValueError('레시피 재료 연결을 확인해 주세요.')
        key, g = line['ingredient_id'], number(line.get('quantity_g'))
        prior = common.get(key, {'ingredient_id': key, 'name': line['name'], 'quantity_g': 0.0})
        prior['quantity_g'] = prior['quantity_g'] + g if prior['quantity_g'] is not None and g is not None else None
        common[key] = prior
    from .family_meals import known_food_conflict

    def apply(lines, change, targets):
        item = catalog.get(change.ingredient_id)
        if not item or (change.member_id is not None and change.member_id not in selected):
            raise ValueError('재료·가족 대상을 확인해 주세요.')
        if change.replacement_source_id is not None:
            if change.replacement_source_id == change.ingredient_id or change.replacement_source_id not in common:
                raise ValueError('교체할 원래 재료를 확인해 주세요.')
            lines.pop(change.replacement_source_id, None)
        if change.operation == 'exclude':
            lines.pop(change.ingredient_id, None)
            return
        if any(known_food_conflict(repo.db, p, [item['name'],item.get('nutrition_food_name','')], item['id']) for p in targets):
            raise ValueError('등록된 알레르기·제한과 충돌하는 재료입니다.')
        g = grams(repo, item['id'], change.quantity, change.unit)
        previous = lines.get(item['id'], {}).get('quantity_g', 0)
        if change.operation == 'add':
            g = previous + g if previous is not None and g is not None else None
        lines[item['id']] = {'ingredient_id': item['id'], 'name': item['name'], 'quantity_g': g,
                            'original_quantity': change.quantity, 'original_unit': change.unit,
                            'inventory_exact': change.unit in {'g','kg'} and g is not None and
                                (change.operation != 'add' or lines.get(item['id'], {}).get('inventory_exact', True)),
                            'conversion_source': 'entered_metric_mass' if change.unit in {'g','kg'} else 'ingredient_reference_or_unknown'}

    for change in capture.changes:
        if change.member_id is None:
            apply(common, change, people)
    portions, usage = [], {}
    total_weight = sum(weights.values())
    planned = number(draft['planned_servings'])
    if planned is None or planned <= 0:
        raise ValueError('전체 조리 인분을 확인해 주세요.')
    remaining = 1 - capture.leftover_ratio
    for person in people:
        ratio = weights[person['id']] / total_weight
        lines = deepcopy(common)
        for line in lines.values():
            if line['quantity_g'] is not None:
                line['quantity_g'] *= ratio
        for change in capture.changes:
            if change.member_id == person['id']:
                apply(lines, change, [person])
        totals = dict.fromkeys(WEEK_NUTRIENTS, 0.0)
        for line in lines.values():
            if known_food_conflict(repo.db, person, [line['name'],catalog.get(line['ingredient_id'],{}).get('nutrition_food_name','')], line['ingredient_id']):
                raise ValueError('현재 프로필의 알레르기·제한을 다시 확인해 주세요.')
            key, g = line['ingredient_id'], line['quantity_g']
            prior = usage.get(key, {'ingredient_id': key, 'name': line['name'], 'quantity_g': 0.0})
            prior['quantity_g'] = prior['quantity_g'] + g if prior['quantity_g'] is not None and g is not None else None
            prior['inventory_exact'] = prior.get('inventory_exact', True) and line.get('inventory_exact', True)
            usage[key] = prior
            item = catalog.get(key)
            facts, basis, unit = nutrients(item['nutrition']) if item else ({}, None, None)
            for n in totals:
                if totals[n] is not None:
                    if g is None or not basis or unit != 'g' or facts.get(n) is None:
                        totals[n] = None
                    else:
                        totals[n] += facts[n] * g / basis * remaining
        for constraint in person.get('constraints', []):
            if constraint['kind'] == 'meal_sodium_max_mg':
                limit = number(constraint['value'])
                if limit is None or (totals['sodium_mg'] is not None and totals['sodium_mg'] > limit):
                    raise ValueError('등록한 나트륨 제한을 확인해 주세요.')
        portions.append({'member_id': person['id'], 'name': person['name'], 'weight': weights[person['id']],
                         'servings': planned * remaining * ratio, 'ratio': ratio,
                         'ingredients': list(lines.values()), 'nutrition': totals})
    return {'policy_version': 'cooking-profile-estimate-v1', 'participant_ids': selected,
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
    for usage in review['usage']:
        amount = usage['quantity_g']
        available = [r for r in lots if r['ingredient_id'] == usage['ingredient_id'] and
                     r['unit'] in grams_per_unit and obj(r.get('weight_info')).get('status') != 'estimated' and
                     number(r['quantity']) is not None]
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
                changes.append({'id': str(uuid4()), 'inventory_item_id': uid(lot['id']), 'ingredient_id': usage['ingredient_id'],
                                'unit': lot['unit'], 'before': before, 'after': after,
                                'delta': float(Decimal(str(after)) - Decimal(str(before)))})
                lot['quantity'] = after
                remaining -= used
    if not changes:
        return [], pending
    event = repo.db.execute("""SELECT kini_private.apply_inventory_event(
        ?::uuid,?::uuid,?,'cooking','manual',?::uuid,?::jsonb) AS event_id""",
        (repo.account_id, request_id, digest(changes), identifier, json.dumps(changes))).fetchone()
    return [uid(event['event_id'])], pending


def save_review(repo, identifier, data):
    value = ReviewInput.model_validate(data)
    key = uid(value.request_id)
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
        repo.db.execute('''UPDATE kini_private.cooking_sessions SET ingredients=?::jsonb,revision=revision+1,
            updated_at=CURRENT_TIMESTAMP WHERE account_id=? AND id=?''', (json.dumps(lines), repo.account_id, draft['id']))
    return {'status': 'cooking_saved', 'review': review, 'replayed': False}


def eat_review(repo, identifier, data):
    if set(data) != {'request_id', 'confirmed', 'eaten_at'} or data['confirmed'] is not True:
        raise ValueError('식사 완료를 확인해 주세요.')
    key = uid(data['request_id'])
    at = datetime.fromisoformat(data['eaten_at'].replace('Z', '+00:00'))
    if at.tzinfo is None:
        raise ValueError('식사 시간대가 필요합니다.')
    day = str(at.astimezone(ZoneInfo('Asia/Seoul')).date())
    signature = digest(data)
    with repo.db:
        lock_account(repo)
        draft = session(repo, identifier)
        review = stored_review(draft)
        if review is None:
            raise ValueError('조리 종료 요약을 먼저 저장해 주세요.')
        if draft['status'] == 'completed':
            if review.get('meal_request_key') != key:
                raise ValueError('이전 식사 완료 요청의 결과를 먼저 확인해 주세요.')
            rows = repo.db.execute('SELECT id,payload_hash FROM kini_private.meals WHERE account_id=? AND save_request_key=? ORDER BY id',
                                   (repo.account_id, key)).fetchall()
            if not rows or any(r['payload_hash'] != signature for r in rows):
                raise ValueError('이전 식사 완료 요청의 결과를 먼저 확인해 주세요.')
            return {'status': 'saved', 'record_ids': [uid(r['id']) for r in rows], 'replayed': True}
        if draft['status'] != 'active':
            raise ValueError('진행 상태를 확인해 주세요.')
        recommendation = repo.recommendation(draft['request_id'])
        slot = recommendation['conditions']['meal_type']
        if slot not in {'breakfast', 'lunch', 'dinner'}:
            raise ValueError('식사 구분을 확인해 주세요.')
        result = []
        for portion in review['portions']:
            mid = portion['member_id']
            repo.members([mid])
            if portion['servings'] <= 0:
                continue
            if repo.db.execute('SELECT id FROM kini_private.meals WHERE account_id=? AND member_id=? AND meal_date=? AND meal_slot=?',
                               (repo.account_id, mid, day, slot)).fetchone():
                raise ValueError('이미 기록한 끼니입니다. 기존 기록을 수정해 주세요.')
            item = meal_snapshot(str(uuid5(UUID(key), mid)), draft['menu_name'], portion['servings'], 'servings',
                                 portion['nutrition'], recipe_ref=draft['recipe_ref'],
                                 basis={'source': review['policy_version'], 'cooking_session_id': draft['id']})
            item.update(cooking_session_id=draft['id'], ingredients=portion['ingredients'],
                        estimate={'policy_version': review['policy_version'], 'weight': portion['weight'],
                                  'ratio': portion['ratio'], 'leftover_ratio': review['leftover_ratio'],
                                  'label': review['estimation_label'], 'missing_segments': review['missing_segments']})
            record = str(uuid4()); result.append(record)
            repo.db.execute('''INSERT INTO kini_private.meals
                (id,account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
                VALUES (?,?,?,?,?,'confirmed',?::jsonb,?,?,CURRENT_TIMESTAMP)''',
                (record, repo.account_id, mid, day, slot, json.dumps([item]), key, signature))
        if not result:
            raise ValueError('기록할 식사량이 없습니다.')
        review['meal_request_key'], review['meal_record_ids'] = key, result
        lines = deepcopy(draft['ingredients'])
        lines[0][KEY] = review
        repo.db.execute("UPDATE kini_private.cooking_sessions SET ingredients=?::jsonb,status='completed',revision=revision+1,completed_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE account_id=? AND id=?",
                        (json.dumps(lines), repo.account_id, draft['id']))
    return {'status': 'saved', 'record_ids': result, 'replayed': False}
