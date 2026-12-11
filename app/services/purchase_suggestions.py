"""Confirmed outflow frequency and depleted stock; no ordering integration."""
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from math import isfinite
from .inventory_recipes import COLD_STORAGE_TYPES
from .meal_reporting import KST, kst_today


def suggestions(db, household_id):
    today = kst_today()
    start = datetime.combine(today - timedelta(days=29), time.min, KST)
    until = datetime.combine(today + timedelta(days=1), time.min, KST)
    period = 'e.applied_at >= ? AND e.applied_at < ?' if getattr(db, 'is_postgres', False) else 'datetime(e.applied_at) >= datetime(?) AND datetime(e.applied_at) < datetime(?)'
    rows = db.execute(f'''SELECT c.ingredient_id,i.name,COUNT(DISTINCT e.id) AS use_count,
            MAX(e.applied_at) AS last_used_at
        FROM inventory_events e JOIN inventory_event_changes c ON c.event_id=e.id
        JOIN ingredients i ON i.id=c.ingredient_id
        JOIN inventory_items lot ON lot.id=c.inventory_item_id
            AND lot.household_id=e.household_id AND lot.ingredient_id=c.ingredient_id
        LEFT JOIN (SELECT ingredient_id,SUM(quantity_g) AS total,
            SUM(CASE WHEN quantity_g IS NULL THEN 1 ELSE 0 END) AS unknown_count
            FROM inventory_items WHERE household_id=? GROUP BY ingredient_id) stock
            ON stock.ingredient_id=c.ingredient_id
        WHERE e.household_id=? AND e.action='stock_out' AND e.status='applied'
            AND lot.storage_location IN ('refrigerator','freezer')
            AND c.quantity_g>0 AND i.active=TRUE AND COALESCE(stock.total,0)=0
            AND COALESCE(stock.unknown_count,0)=0 AND {period}
        GROUP BY c.ingredient_id,i.name
        ORDER BY use_count DESC,last_used_at DESC,c.ingredient_id LIMIT 20''',
        (household_id, household_id, start.isoformat(), until.isoformat())).fetchall()
    items = []
    for row in rows:
        at = row['last_used_at']
        if isinstance(at, str):
            at = datetime.fromisoformat(at.replace('Z', '+00:00'))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        items.append({'ingredient_id': row['ingredient_id'], 'name': row['name'],
                      'use_count': row['use_count'], 'last_used_at': at.astimezone(KST).isoformat(),
                      'current_quantity_g': 0, 'suggested_purchase_quantity_g': None,
                      'reason': '최근 30일 사용한 재료이며, 현재 등록된 모든 재고가 소진됐어요.'})
    return response(items, start, today)


def response(items, start, today):
    return {'policy_version': 'purchase-cold-stock-30d-v2', 'window_days': 30,
            'start_date': start.date().isoformat(), 'end_date': today.isoformat(),
            'items': items, 'automatic_ordering': False,
            'notice': '사용 기록에는 조리뿐 아니라 냉장고에서 꺼낸 기록도 포함해요. 실제 먹은 횟수와 다를 수 있어요. '
                      '실제 보유 여부와 구매할 양을 확인해 주세요. 외부 구매 연결·주문·결제는 제공하지 않습니다.'}


def lg_suggestions(repo):
    """Count each applied journal event once per ingredient, across all lots.

    Original-unit balances establish depletion without guessing gram weights.
    Journal lines may omit ingredient_id: resolve them through the owned lot,
    never through a display name or a lot belonging to another account.
    """
    from .ingredient_images import ingredient_thumbnail_url
    from .lg_kini_repository import obj, number

    today = kst_today()
    start = datetime.combine(today - timedelta(days=29), time.min, KST)
    until = datetime.combine(today + timedelta(days=1), time.min, KST)
    period = ('applied_at >= ? AND applied_at < ?' if getattr(repo.db, 'is_postgres', False)
              else 'datetime(applied_at) >= datetime(?) AND datetime(applied_at) < datetime(?)')
    rows = repo.db.execute(f'''SELECT id,items,applied_at FROM kini_private.inventory_events
        WHERE account_id=? AND status='applied' AND event_type IN ('stock_out','cooking')
        AND {period}''', (repo.account_id, start.isoformat(), until.isoformat())).fetchall()
    lots = {str(row['id']): dict(row) for row in repo.db.execute('''
        SELECT id,ingredient_id,quantity FROM kini_private.inventory_items WHERE account_id=?''',
        (repo.account_id,)).fetchall()}
    available = {row['ingredient_id'] for row in lots.values()
                 if number(row['quantity']) != 0}
    counts, last = Counter(), {}
    for row in rows:
        at = row['applied_at']
        if isinstance(at, str):
            at = datetime.fromisoformat(at.replace('Z', '+00:00'))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        seen = set()
        for line in obj(row['items'], list):
            if not isinstance(line, dict):
                continue
            lot = lots.get(str(line.get('inventory_item_id')))
            if not lot or not lot['ingredient_id']:
                continue
            ingredient_id = lot['ingredient_id']
            if line.get('ingredient_id', ingredient_id) != ingredient_id:
                continue
            delta = line.get('delta')
            if isinstance(delta, bool) or not isinstance(delta, (int, float)) or not isfinite(delta) or delta >= 0:
                continue
            if ingredient_id not in available:
                seen.add(ingredient_id)
        for ingredient_id in seen:
            counts[ingredient_id] += 1
            last[ingredient_id] = max(last.get(ingredient_id, at), at)
    catalog = repo.ingredients(ids=sorted(counts))
    ordered = sorted((key for key in counts if catalog.get(key, {}).get('storage_type') in COLD_STORAGE_TYPES),
                     key=lambda key: (-counts[key], -last[key].timestamp(), key))[:20]
    items = [{'ingredient_id': key, 'name': catalog[key]['name'], 'use_count': counts[key],
              'thumbnail_url': ingredient_thumbnail_url(catalog[key].get('image_url')),
              'last_used_at': last[key].astimezone(KST).isoformat(), 'current_quantity_g': 0,
              'suggested_purchase_quantity_g': None,
              'reason': f'최근 30일 {counts[key]}회 사용한 재료이며, 현재 등록된 모든 재고가 소진됐어요.'}
             for key in ordered]
    return response(items, start, today)
