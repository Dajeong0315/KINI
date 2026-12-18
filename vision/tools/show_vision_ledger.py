"""이 냉장고의 최근 Vision 원장 기록과 현재 재고를 보여 줌 — 읽기 전용 연결로만 (DB 를 바꾸지 않음).

  python tools/show_vision_ledger.py            # 최근 10건
  python tools/show_vision_ledger.py 30         # 최근 30건

시연·시험 때 "문 닫힘 → 반영"이 LG_KINI kini_private.inventory_events / inventory_items 에 찍혔는지 확인하는 용도.
패스워드는 출력하지 않음 (host:port 만).
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from db import pg_client  # noqa: E402
from db.repository import classify, Repository  # noqa: E402
from db.storage_sql import short_inventory  # noqa: E402

# 고정 SQL (읽기만)
SQL_RECENT = (
    "select e.id, e.event_type, e.status, e.items, e.applied_at from kini_private.inventory_events e "
    "where e.account_id = %s and e.source = 'vision' order by e.created_at desc, e.id limit %s")
SQL_STOCK = (
    "select ingredient_id, ingredient_name, unit, slot, total_quantity from kini_private.current_stock "
    "where account_id = %s and fridge_id = %s order by unit, ingredient_id, slot")


def main() -> int:
    limit = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 10
    problems = pg_client.connection_problems() + pg_client.identity_problems()
    if problems:
        print("[확인 불가] .env 설정이 비었거나 잘못됨: " + ", ".join(problems))
        return 1
    acc, fr = str(config.SUPABASE_ACCOUNT_ID), config.SUPABASE_FRIDGE_ID
    try:
        conn = pg_client.connect(read_only=True)
    except Exception as e:  # noqa: BLE001
        print(f"[접속 실패] {pg_client.describe_target()} — {classify(e)}")
        return 1
    try:
        from psycopg.rows import dict_row
        if short_inventory():
            acc, fr = Repository(pg_client.Clients(reader=conn), log=lambda _: None)._ids()
        else:
            fr = str(fr)
        with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            if short_inventory() or re.fullmatch(r'F[0-9]{6}',str(fr)):
                cur.execute("select set_config('kini.account_id',%s,true)",(acc,))
            cur.execute(SQL_RECENT, (acc, limit))
            events = cur.fetchall()
            cur.execute(SQL_STOCK, (acc, fr))
            stock = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        print(f"[조회 실패] {classify(e)}")
        return 1
    finally:
        conn.rollback()
        conn.close()
    print(f"LG_KINI {pg_client.describe_target()} — 최근 Vision 원장 {len(events)}건 (읽기 전용)\n")
    for ev in events:
        items = ev["items"] if isinstance(ev["items"], list) else json.loads(ev["items"])
        when = ev["applied_at"].astimezone().strftime("%m-%d %H:%M:%S") if ev["applied_at"] else "-"
        for it in items:
            print(f"  {when}  {ev['event_type']:<9} {ev['status']:<8} {it.get('ingredient_id')}  "
                  f"{it.get('before')} → {it.get('after')} {it.get('unit')}  (촬영 {it.get('capture_id')})")
    if not events:
        print("  (아직 없음)")
    print("\n현재 재고 (이 냉장고):")
    for r in stock:
        print(f"  {r['ingredient_name']:<8} {r['total_quantity']} {r['unit']}  칸 {r['slot']}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
