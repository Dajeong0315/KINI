"""Approved v1: confirmed outflows in 30 KST days and zero known stock."""
from datetime import datetime, time, timedelta, timezone
from .meal_reporting import KST, kst_today


def suggestions(db, household_id):
    today = kst_today()
    start = datetime.combine(today - timedelta(days=29), time.min, KST)
    until = datetime.combine(today + timedelta(days=1), time.min, KST)
    period = 'e.applied_at >= ? AND e.applied_at < ?' if getattr(db, 'is_postgres', False) else 'datetime(e.applied_at) >= datetime(?) AND datetime(e.applied_at) < datetime(?)'
    rows = db.execute(f'''SELECT c.ingredient_id,i.name,COUNT(*) AS use_count,
            MAX(e.applied_at) AS last_used_at
        FROM inventory_events e JOIN inventory_event_changes c ON c.event_id=e.id
        JOIN ingredients i ON i.id=c.ingredient_id
        LEFT JOIN (SELECT ingredient_id,SUM(quantity_g) AS total,
            SUM(CASE WHEN quantity_g IS NULL THEN 1 ELSE 0 END) AS unknown_count
            FROM inventory_items WHERE household_id=? GROUP BY ingredient_id) stock
            ON stock.ingredient_id=c.ingredient_id
        WHERE e.household_id=? AND e.action='stock_out' AND e.status='applied'
            AND i.active=TRUE AND COALESCE(stock.total,0)=0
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
                      'reason': '최근 30일 확정 출고 이력이 있고 현재 등록된 잔량이 0g입니다.'})
    return {'policy_version': 'purchase-zero-stock-30d-v1', 'window_days': 30,
            'start_date': start.date().isoformat(), 'end_date': today.isoformat(),
            'items': items, 'automatic_ordering': False,
            'notice': '등록된 재고와 확정 출고 이력 기준입니다. 실제 보유 여부와 구매할 양을 확인해 주세요.'}
