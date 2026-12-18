"""LG_KINI 고내 재고 DB(kini_private) 점검 — 읽기 전용 연결로만. 결과는 표로 출력.

  python tools/check_supabase.py

어떤 경우에도 DB 를 바꾸지 않음: 연결은 read_only(+ 서버 설정 default_transaction_read_only=on)이고,
INSERT·UPDATE·함수 호출을 하지 않음 (함수는 pg_proc 에서 있는지만 확인). 패스워드는 출력하지 않음 (host:port 만).

점검 항목
  1) DB 접속 가능 여부, 읽기 전용인지
  2) kini_private.inventory_items / inventory_events / current_stock 조회 가능 여부 (이 냉장고 lot 수, Vision 이벤트 수)
  3) kini_private.apply_inventory_event(...) 서명, inventory_events.source 에 'vision' 이 허용되는지
  4) SUPABASE_ACCOUNT_ID / SUPABASE_FRIDGE_ID 가 kini_private.fridges 에 있는지
  5) config.ITEMS (+ 사용자 이름표 user_*) 전체의 재료 ID(public.ingredients) 매핑 성공·실패 목록
"""
import json
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from db import pg_client  # noqa: E402
from db.ingredient_map import IngredientMapper  # noqa: E402
from db.repository import DbError, classify, Repository  # noqa: E402
from db.storage_sql import short_inventory  # noqa: E402

# 고정 SQL (읽기만)
SQL_READ_ONLY = "show transaction_read_only"
SQL_PROBE = {
    "kini_private.inventory_items": ("select count(*) as n from kini_private.inventory_items "
                                     "where fridge_id = %s and date_out is null and quantity > 0"),
    "kini_private.inventory_events": ("select count(*) as n from kini_private.inventory_events e "
                                      "join kini_private.fridges f on f.account_id = e.account_id "
                                      "where f.id = %s and e.source = 'vision'"),
    "kini_private.current_stock": "select count(*) as n from kini_private.current_stock where fridge_id = %s",
}
SQL_SOURCE_CHECK = ("select pg_catalog.pg_get_constraintdef(c.oid) as def from pg_catalog.pg_constraint c "
                    "join pg_catalog.pg_class t on t.oid = c.conrelid "
                    "join pg_catalog.pg_namespace n on n.oid = t.relnamespace "
                    "where n.nspname = 'kini_private' and t.relname = 'inventory_events' "
                    "and c.conname = 'inventory_events_source_check'")
SQL_FUNCTIONS = ("select p.proname as name, pg_get_function_identity_arguments(p.oid) as args, "
                 "pg_get_function_result(p.oid) as result "
                 "from pg_catalog.pg_proc p join pg_catalog.pg_namespace n on n.oid = p.pronamespace "
                 "where n.nspname = 'kini_private' and p.proname = any(%s) order by 1")
SQL_FRIDGE = "select name from kini_private.fridges where account_id = %s and id = %s"
SQL_FRIDGE_ANY = "select count(*) as n from kini_private.fridges where id = %s"
# 반환형: 예전 uuid, 2026-12-14 LG_KINI(compact_v2)부터 이벤트 짧은 ID(text). Vision 은 가구 text 판을 명시해 호출
FUNCTIONS = {"apply_inventory_event": {
    (f"p_account {account_type}, p_request uuid, p_hash text, p_type text, p_source text, p_cooking uuid, p_items jsonb", result)
    for account_type in ("text", "uuid") for result in ("text", "uuid")
}}
NIL = uuid.UUID(int=0)              # 냉장고 ID 가 잘못됐을 때 조회 가능 여부만 확인하는 값

ROWS = []


def row(item, ok, detail=""):
    ROWS.append((item, "정상" if ok is True else "실패" if ok is False else str(ok), detail))


def print_table(title):
    print(f"\n## {title}\n")
    w = max(len(r[0]) for r in ROWS) if ROWS else 10
    print(f"| {'항목':<{w}} | 결과 | 내용 |")
    print(f"|{'-' * (w + 2)}|------|------|")
    for item, res, detail in ROWS:
        print(f"| {item:<{w}} | {res} | {detail} |")
    ROWS.clear()


def _query(conn, sql, params=None):
    """읽기 1건 = 트랜잭션 1개 (실패하면 롤백, 연결은 계속 씀)."""
    from psycopg.rows import dict_row
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            if short_inventory() or re.fullmatch(r'F[0-9]{6}',str(config.SUPABASE_FRIDGE_ID)):
                cur.execute("select set_config('kini.account_id',%s,true)",(str(config.SUPABASE_ACCOUNT_ID),))
            cur.execute(sql, params)
            return cur.fetchall()


def item_labels() -> dict:
    """config.ITEMS + 사용자 이름표(user_*) — vision 을 불러오지 않고 파일에서."""
    labels = {k: v.get("name") for k, v in config.ITEMS.items() if k not in config.SUPABASE_EXCLUDE_LABELS}
    try:
        for k, name in json.loads(config.USER_LABELS_FILE.read_text(encoding="utf-8")).get("items", {}).items():
            labels.setdefault(k, name)
    except (OSError, ValueError, AttributeError):
        pass
    return labels


def mapping_report(conn) -> tuple[list, list]:
    """(성공 [(item_id, 이름, ingredient_id, 방법)], 실패 [(item_id, 이름, 이유)])."""
    from psycopg.rows import dict_row

    def run_read(fn):
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                return fn(cur)
    mapper = IngredientMapper(run_read, log=lambda m: None)
    ok, bad = [], []
    for k, name in item_labels().items():
        m = mapper.resolve(k, name)
        (ok.append((k, m.name or name, m.ingredient_id, m.how)) if m.ok else bad.append((k, m.name or name, m.how)))
    return ok, bad


def read_checks(conn) -> bool:
    ok_all = True
    # 1) 읽기 전용
    try:
        ro = _query(conn, SQL_READ_ONLY)[0]["transaction_read_only"]
        row("읽기 전용 연결", ro == "on", f"transaction_read_only = {ro}")
        ok_all &= ro == "on"
    except Exception as e:  # noqa: BLE001
        row("읽기 전용 연결", False, str(classify(e)))
        return False
    # 4) 가구·냉장고 ID
    problems = pg_client.identity_problems()
    fridge = NIL
    if problems:
        ok_all = False
        row("가구·냉장고 ID (.env)", False, ", ".join(problems))
    else:
        try:
            if short_inventory():
                acc, fridge = Repository(pg_client.Clients(reader=conn),log=lambda _:None)._ids()
            else:
                acc, fridge = config.SUPABASE_ACCOUNT_ID, str(config.SUPABASE_FRIDGE_ID)
            found = _query(conn, SQL_FRIDGE, (acc, fridge))
            if found:
                row("가구·냉장고 ID → kini_private.fridges", True, f"냉장고 이름: {found[0]['name']}")
            else:
                other = _query(conn, SQL_FRIDGE_ANY, (fridge,))[0]["n"]
                ok_all = False
                row("가구·냉장고 ID → kini_private.fridges", False,
                    "냉장고 ID 는 있지만 다른 가구의 것" if other else "그 가구·냉장고 조합이 없음")
        except Exception as e:  # noqa: BLE001
            ok_all = False
            row("가구·냉장고 ID → kini_private.fridges", False, str(classify(e)))
    # 2) 테이블·뷰 조회
    for name, sql in SQL_PROBE.items():
        try:
            n = _query(conn, sql, (fridge,))[0]["n"]
            what = {"kini_private.inventory_items": "잔량 있는 lot", "kini_private.inventory_events": "Vision 이벤트",
                    "kini_private.current_stock": "재료·단위·칸"}[name]
            row(f"{name} 조회", True, f"이 냉장고 {what} {n}행" if fridge != NIL else "조회 가능 (냉장고 ID 없음)")
        except Exception as e:  # noqa: BLE001
            ok_all = False
            row(f"{name} 조회", False, str(classify(e)))
    # 3) 함수 존재 (호출하지 않음)
    try:
        have = _query(conn, SQL_FUNCTIONS, (list(FUNCTIONS),))
        for fn, signatures in FUNCTIONS.items():
            present = {(r["args"], r["result"]) for r in have if r["name"] == fn}
            signature = next(iter(sorted(present & signatures)), None)
            ok_all &= signature is not None
            row(f"함수 kini_private.{fn}", signature is not None,
                f"({signature[0]}) → {signature[1]}" if signature else "없음 — LG_KINI 재고 원장 구조 확인")
    except Exception as e:  # noqa: BLE001
        ok_all = False
        row("함수 확인 (pg_proc)", False, str(classify(e)))
    try:
        found = _query(conn, SQL_SOURCE_CHECK)
        good = bool(found) and "'vision'" in found[0]["def"]
        ok_all &= good
        row("inventory_events.source 에 'vision' 허용", good, found[0]["def"] if found else "제약 없음")
    except Exception as e:  # noqa: BLE001
        ok_all = False
        row("inventory_events.source 확인", False, str(classify(e)))
    # 5) 재료 매핑
    try:
        ok, bad = mapping_report(conn)
        row("재료 ID 매핑 성공", True, f"{len(ok)}개 — " + ", ".join(f"{k}→{ing}" for k, _, ing, _ in ok))
        row("재료 ID 매핑 실패 (DB 에 쓰지 않음)", "참고" if bad else True,
            f"{len(bad)}개 — " + (", ".join(f"{name}({k}): {why}" for k, name, why in bad) if bad else "없음"))
    except DbError as e:
        ok_all = False
        row("재료 ID 매핑", False, str(e))
    except Exception as e:  # noqa: BLE001
        ok_all = False
        row("재료 ID 매핑", False, str(classify(e)))
    return ok_all


def main() -> int:
    print(f"LG_KINI DB 점검 (읽기 전용) — {pg_client.describe_target()} / DB_NAME {config.DB_NAME or '(없음)'} / "
          f"패스워드 {'설정됨' if config.DB_PASSWORD else '없음'} (값은 출력하지 않음)")
    problems = pg_client.connection_problems()
    if problems:
        print(f"[점검 불가] .env 의 접속 정보가 비었거나 잘못됨: {', '.join(problems)}")
        return 1
    try:
        conn = pg_client.connect(read_only=True)
    except Exception as e:  # noqa: BLE001
        print(f"[접속 실패] {pg_client.describe_target()} — {classify(e)}")
        return 1
    try:
        row("DB 접속", True, pg_client.describe_target())
        ok = read_checks(conn)
    finally:
        conn.rollback()
        conn.close()
    print_table("읽기 점검 (DB 를 바꾸지 않음)")
    print("\n결과:", "모두 정상" if ok else "실패·참고 항목 있음")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
