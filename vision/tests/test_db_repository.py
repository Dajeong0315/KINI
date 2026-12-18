"""LG_KINI 재고 원장 연동(db/) 단위 시험 — 가짜 연결·커서로 (실제 DB 에 접속하지 않음).

  python -m pytest tests/test_db_repository.py -q

가짜 DB(tests/fake_pg.py)는 kini_private 원장 규칙을 흉내 냄 (apply_inventory_event 의 요청 키 처리,
검증 트리거의 lot·단위·부호·잔량 검사, 외래키, 읽기 전용 연결의 쓰기 거부, 트랜잭션 롤백).
"""
import ast
import re
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg import errors as pe

import config
from db import ingredient_map as im
from db import pg_client
from db import repository as R
from fake_pg import (ACC, FOREIGN_FRIDGE, FRIDGE, OTHER_ACC, OTHER_FRIDGE, FakeConn, FakeDB, entry,
                     make_repo)

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "Pw!@#$%^&*()_+ 한글:/?=TEST_ONLY"
USER = "postgres.testprojectref"


def fixed_resolver(table: dict):
    """item_id → ingredient_id 표 (없으면 매핑 실패)."""
    def resolve(k, name=None):
        ing = table.get(k)
        return im.Mapping(k, ing, "code" if ing else im.NOT_FOUND, name)
    return resolve


def change(cid="c1", action="stock_in", ing="ingredient:milk", n=1, loc=(None, None), exp=None):
    return {"capture_id": cid, "action": action, "ingredient_id": ing, "quantity": n,
            "loc_x": loc[0], "loc_y": loc[1], "expires_on": exp, "labels": ["milk"]}


# ---------------------------------------------------------------------------
# 1. 위치 2×2
# ---------------------------------------------------------------------------
def test_fridge_grid_is_2x2():
    assert config.FRIDGE_X_LABELS == ["L", "R"]
    assert R.LOC_X == ("L", "R") and R.LOC_Y == (1, 2)


def test_split_loc_accepts_only_L_R_and_1_2():
    assert R.split_loc("L,1") == ("L", 1) and R.split_loc("R,2") == ("R", 2) and R.split_loc(" R , 1 ") == ("R", 1)
    for bad in (None, "", "R", "X,9", "L,3", "R,0", "L,a", "l,1"):
        assert R.split_loc(bad) == (None, None), bad


def test_split_loc_center_column_is_none_with_warning():
    warns = []
    assert R.split_loc("C,1", warns.append) == (None, None)
    assert R.split_loc("C,2", warns.append) == (None, None)
    assert len(warns) == 2 and all("가운데(C)" in w for w in warns)


# ---------------------------------------------------------------------------
# 2. 결과 → 변경 후보
# ---------------------------------------------------------------------------
def test_changes_grouped_by_slot_and_ingredient_in_before_out():
    warns = []
    rows, skipped, unmapped = R.changes_from_result(
        "c1",
        [entry("orange", 3, ["R,1", "R,1", "L,2"]), entry("unknown_package", 1, ["L,1"]),
         entry("packaged_food", 2), entry("pkg_x", 1, name="비비고 왕교자")],
        [entry("butter", 2, ["C,2"]), entry("unknown", 1)],
        warn=warns.append, resolve=fixed_resolver({"orange": "ingredient:orange", "butter": "ingredient:butter"}))
    got = [(r["action"], r["ingredient_id"], r["quantity"], r["loc_x"], r["loc_y"]) for r in rows]
    # 입고 먼저, 버터 2개: C,2 는 위치 없음 + 위치 모름 1개 → 같은 '위치 없음' 후보로 묶임
    assert got == [("stock_in", "ingredient:orange", 1, "L", 2), ("stock_in", "ingredient:orange", 2, "R", 1),
                   ("stock_out", "ingredient:butter", 2, None, None)]
    assert all(r["capture_id"] == "c1" and r["expires_on"] is None for r in rows)
    assert rows[0]["labels"] == ["orange"]
    assert sorted(skipped) == ["packaged_food", "unknown", "unknown_package"]
    assert unmapped == [{"item_id": "pkg_x", "name": "비비고 왕교자", "quantity": 1, "reason": im.NOT_FOUND}]
    assert any("가운데(C)" in w for w in warns)


def test_two_labels_for_same_ingredient_and_slot_merge():
    rows, _, _ = R.changes_from_result(
        "c1", [entry("milk", 1, ["L,1"]), entry("pkg_milk", 2, ["L,1", "L,1"], name="우유")], [],
        resolve=fixed_resolver({"milk": "ingredient:milk", "pkg_milk": "ingredient:milk"}))
    assert [(r["ingredient_id"], r["quantity"], r["loc_x"], r["loc_y"], r["labels"]) for r in rows] == \
        [("ingredient:milk", 3, "L", 1, ["milk", "pkg_milk"])]


def test_expire_date_only_on_stock_in():
    warns = []
    rows, _, _ = R.changes_from_result(
        "c1", [entry("milk", 1, ["L,1"], expire_date="2026-12-31"), entry("egg", 1, expire_date="모름")],
        [entry("tofu", 1, expire_date="2026-12-31")], warn=warns.append,
        resolve=fixed_resolver({"milk": "ingredient:milk", "egg": "ingredient:egg", "tofu": "ingredient:tofu"}))
    by = {r["ingredient_id"]: r for r in rows}
    assert by["ingredient:milk"]["expires_on"] == "2026-12-31"
    assert by["ingredient:egg"]["expires_on"] is None and any("소비기한" in w for w in warns)
    assert by["ingredient:tofu"]["expires_on"] is None and by["ingredient:tofu"]["action"] == "stock_out"


def test_request_key_and_hash_are_stable_and_content_bound():
    a = change(loc=("L", 1))
    assert R.request_key(a) == R.request_key(dict(a)) and R.request_key(a).version == 5
    assert R.request_key(a) != R.request_key(change(cid="c2", loc=("L", 1)))
    assert R.request_key(a) != R.request_key(change(action="stock_out", loc=("L", 1)))
    assert R.request_key(a) == R.request_key({**a, "quantity": 5})          # 같은 사건 → 같은 키
    h = R.payload_hash(a, FRIDGE)
    assert re.fullmatch(r"[0-9a-f]{64}", h) and h == R.payload_hash(dict(a), FRIDGE)
    assert h != R.payload_hash({**a, "quantity": 5}, FRIDGE)                  # 내용이 다르면 해시도 다름
    assert h != R.payload_hash(a, OTHER_FRIDGE)


# ---------------------------------------------------------------------------
# 3. 재료 ID 매핑
# ---------------------------------------------------------------------------
def test_mapping_code_then_name_then_display_name_and_cache(monkeypatch):
    repo, db, logs = make_repo()
    monkeypatch.setitem(config.ITEMS, "pkg_test", {"name": "포도"})
    assert repo.resolve("apple").ingredient_id == "ingredient:apple" and repo.resolve("apple").how == "code"
    assert repo.resolve("milk").ingredient_id == "ingredient:milk" and repo.resolve("milk").how == "name"
    assert repo.resolve("pkg_test").ingredient_id == "ingredient:grape"
    assert repo.resolve("user_9", "주스").ingredient_id == "ingredient:juice"
    n = len(db.calls)
    repo.resolve("apple"), repo.resolve("milk")
    assert len(db.calls) == n                                                 # 캐시
    assert not any("매핑" in m for m in logs)
    assert all(c[0] == "reader" for c in db.calls)                            # 읽기 전용 연결로만


def test_mapping_failure_is_logged_once_and_ambiguous_fails():
    repo, db, logs = make_repo()
    m = repo.resolve("banana", "바나나")
    assert not m.ok and m.how == im.NOT_FOUND
    repo.resolve("banana", "바나나")
    assert sum("매핑 실패" in x and "banana" in x for x in logs) == 1
    amb = repo.resolve("user_1", "중복이름")
    assert not amb.ok and amb.how == im.AMBIGUOUS


def test_plan_reads_only_and_never_registers_unmapped(monkeypatch):
    repo, db, logs = make_repo()
    monkeypatch.setitem(config.ITEMS, "user_99", {"name": "인절미", "user": True})
    # 사용자 입력 이름을 이름으로 저장하는 기능을 끈 경우 (켠 경우: tests/test_user_named_items.py)
    monkeypatch.setattr(config, "SUPABASE_SAVE_USER_NAMED_ITEMS", False)
    changes, unmapped = repo.plan("c1", [entry("user_99", 1, ["L,2"]), entry("apple", 1)], [entry("unknown", 1)])
    assert [c["ingredient_id"] for c in changes] == ["ingredient:apple"]
    assert [(u["item_id"], u["reason"]) for u in unmapped] == [("user_99", "재료 목록에 없음")]
    assert len(db.ingredients) == 13 and db.items == [] and db.events == []
    assert all(c[0] == "reader" for c in db.calls)                             # 후보 단계는 쓰기 연결을 쓰지 않음
    assert any("재료 목록에 없음" in m and "인절미" in m for m in logs)
    assert any("이름이 정해지지 않은" in m for m in logs)


# ---------------------------------------------------------------------------
# 4. 입고: 새 lot(0) + stock_in 이벤트, 한 트랜잭션, 한 번만
# ---------------------------------------------------------------------------
def test_stock_in_creates_zero_lot_then_applies_event_once():
    repo, db, _ = make_repo()
    res, _ = repo.apply_capture("c1", [entry("milk", 2, ["L,1", "L,1"], expire_date="2026-12-20")], [])
    assert len(res) == 1 and res[0]["ok"] and not res[0].get("already")
    assert db.qty() == {"ingredient:milk": 2} and len(db.items) == 1
    lot = db.items[0]
    assert (lot["account_id"], lot["fridge_id"], lot["unit"], lot["loc_x"], lot["loc_y"], str(lot["expires_on"])) == \
        (ACC, FRIDGE, "개", "L", 1, "2026-12-20")
    assert lot["weight_info"] == {"status": "unknown", "grams": None}              # 중량은 추정하지 않음
    assert lot["date_out"] is None and lot["out_reason"] is None
    ev = db.events[0]
    assert (ev["event_type"], ev["source"], ev["status"]) == ("stock_in", "vision", "applied")
    assert ev["request_key"] == res[0]["request_key"]
    (item,) = ev["items"]
    assert (item["inventory_item_id"], item["before"], item["delta"], item["after"], item["unit"]) == \
        (lot["id"], 0, 2, 2, "개")
    assert item["ingredient_id"] == "ingredient:milk" and item["capture_id"] == "c1" and item["detected_label"] == "milk"
    # lot INSERT 와 원장 반영이 같은 쓰기 트랜잭션
    tx = {c[1] for c in db.calls if c[2] in (R.SQL_INSERT_LOT, R.SQL_APPLY)}
    assert len(tx) == 1 and all(c[0] == "writer" for c in db.calls if c[2] in R.WRITE_SQL)
    order = [c[2] for c in db.calls if c[0] == "writer"]
    assert order.index(R.SQL_LOCK_ACCOUNT) < order.index(R.SQL_LOCK_LEDGER) < order.index(R.SQL_PRIOR_EVENT) \
        < order.index(R.SQL_INSERT_LOT) < order.index(R.SQL_APPLY)
    # 재전송 → 같은 키·같은 내용 → 새 lot·이벤트 없음
    again, _ = repo.apply_capture("c1", [entry("milk", 2, ["L,1", "L,1"], expire_date="2026-12-20")], [])
    assert again[0]["ok"] and again[0]["already"] and again[0]["event_id"] == res[0]["event_id"]
    assert len(db.items) == 1 and len(db.events) == 1 and db.qty() == {"ingredient:milk": 2}


def test_stock_in_to_fridge_of_other_household_is_refused():
    repo, db, _ = make_repo(fridge_id=FOREIGN_FRIDGE)                              # 내 가구 + 남의 냉장고
    with pytest.raises(R.DbError) as e:
        repo.apply_change(change())
    assert e.value.kind == "config" and e.value.blocks_queue
    assert db.items == [] and db.events == [] and R.SQL_INSERT_LOT not in db.sqls()


# ---------------------------------------------------------------------------
# 5. 출고: 같은 냉장고 '개' lot, 같은 칸 → 소비기한 빠른 것, 잔량 확인
# ---------------------------------------------------------------------------
def test_stock_out_prefers_same_slot_then_earliest_expiry():
    from datetime import date
    db = FakeDB()
    far = db.add_lot("ingredient:egg", 2, loc=("L", 1), exp=date(2026, 12, 30))
    near = db.add_lot("ingredient:egg", 1, loc=("L", 1), exp=date(2026, 12, 10))
    other_slot = db.add_lot("ingredient:egg", 5, loc=("R", 2), exp=date(2026, 12, 1))
    other_fridge = db.add_lot("ingredient:egg", 9, fridge=OTHER_FRIDGE)
    foreign = db.add_lot("ingredient:egg", 9, acc=OTHER_ACC, fridge=FOREIGN_FRIDGE)
    repo, db, _ = make_repo(db=db)
    res, _ = repo.apply_capture("c1", [], [entry("egg", 4, ["L,1", "L,1", "L,1", "L,1"])])
    assert res[0]["ok"]
    assert [db.lot(x)["quantity"] for x in (near, far, other_slot, other_fridge, foreign)] == [0, 0, 4, 9, 9]
    ev = db.events[0]
    assert (ev["event_type"], ev["source"]) == ("stock_out", "vision")
    assert [(i["inventory_item_id"], i["before"], i["delta"], i["after"]) for i in ev["items"]] == \
        [(near, 1, -1, 0), (far, 2, -2, 0), (other_slot, 5, -1, 4)]
    assert db.lot(near)["date_out"] is None and db.lot(near)["out_reason"] is None   # 소비/폐기를 정하지 않음
    again, _ = repo.apply_capture("c1", [], [entry("egg", 4, ["L,1", "L,1", "L,1", "L,1"])])
    assert again[0]["already"] and db.lot(other_slot)["quantity"] == 4 and len(db.events) == 1


def test_fractional_count_lot_keeps_exact_balance():
    db = FakeDB(lots=[("ingredient:apple", "1.645455", "개", None), ("ingredient:apple", 1, "개", None)])
    repo, db, _ = make_repo(db=db)
    res, _ = repo.apply_capture("c1", [], [entry("apple", 2)])
    assert res[0]["ok"] and db.qty()["ingredient:apple"] == Decimal("0.645455")


def test_short_stock_or_gram_only_lots_write_nothing():
    db = FakeDB(lots=[("ingredient:chicken", 1, "개", None), ("ingredient:milk", 500, "g", None)])
    repo, db, logs = make_repo(db=db)
    res, _ = repo.apply_capture("c1", [entry("apple", 1)], [entry("chicken", 3), entry("milk", 1)])
    by = {r["ingredient_id"]: r for r in res}
    assert by["ingredient:apple"]["ok"]                                                 # 다른 후보는 그대로 반영
    for ing, n in (("ingredient:chicken", -3), ("ingredient:milk", -1)):
        r = by[ing]
        assert r["ok"] is False and r["needs_confirmation"] and r["kind"] == "mismatch" and r["delta_qty"] == n
    assert "다른 단위 재고: g 500" in by["ingredient:milk"]["reason"]                 # g 로 바꾸지 않음
    assert db.qty() == {"ingredient:chicken": 1, "ingredient:apple": 1} and db.qty(unit="g") == {"ingredient:milk": 500}
    assert [e["event_type"] for e in db.events] == ["stock_in"]
    assert sum("확인 필요" in m for m in logs) == 2
    conns = db.connects
    assert repo.apply_capture("c2", [entry("egg", 1)], [])[0][0]["ok"] and db.connects == conns   # 같은 연결로 계속


def test_balance_changed_by_other_writer_is_mismatch(monkeypatch):
    """lot 을 읽은 뒤 잔량이 달라졌다면 DB 트리거가 거부 → 확인 필요 (아무것도 쓰지 않음)."""
    db = FakeDB(lots=[("ingredient:egg", 2, "개", None)])
    repo, db, _ = make_repo(db=db)
    real = db.execute

    def racy(role, sql, params):
        rows, n = real(role, sql, params)
        if sql == R.SQL_LOTS_FOR_UPDATE:
            rows = [{**r, "quantity": r["quantity"] + 1} for r in rows]
        return rows, n
    monkeypatch.setattr(db, "execute", racy)
    res = repo.apply_change(change(action="stock_out", ing="ingredient:egg", n=1))
    assert res["ok"] is False and res["kind"] == "mismatch" and "event_balance_mismatch" in res["reason"]
    assert db.qty() == {"ingredient:egg": 2} and db.events == []


def test_same_key_with_different_content_is_conflict_and_not_applied():
    repo, db, _ = make_repo()
    assert repo.apply_change(change(n=1))["ok"]
    res = repo.apply_change(change(n=3))                                     # 같은 촬영·재료·칸, 다른 개수
    assert res["ok"] is False and res["kind"] == "conflict"
    assert db.qty() == {"ingredient:milk": 1} and len(db.events) == 1 and len(db.items) == 1
    # 같은 키의 미확정(pending) 이벤트가 이미 있어도 덮지 않음
    db.events[0]["status"] = "pending"
    res = repo.apply_change(change(n=1))
    assert res["ok"] is False and res["kind"] == "conflict" and len(db.items) == 1


def test_apply_without_capture_id_is_refused():
    repo, db, _ = make_repo()
    with pytest.raises(R.DbError) as e:
        repo.apply_change(change(cid=None))
    assert e.value.kind == "invalid" and db.calls == []


# ---------------------------------------------------------------------------
# 6. 조회
# ---------------------------------------------------------------------------
def test_reads_use_read_only_connection_and_filter_by_fridge():
    db = FakeDB(lots=[("ingredient:apple", 2, "개", ("L", 1)), ("ingredient:egg", 1, "개", None),
                      ("ingredient:milk", 500, "g", None)])
    db.add_lot("ingredient:milk", 1, fridge=OTHER_FRIDGE)
    db.add_lot("ingredient:milk", 1, acc=OTHER_ACC, fridge=FOREIGN_FRIDGE)
    repo, db, _ = make_repo(db=db)
    stock = repo.get_current_stock()
    assert [(r["ingredient_id"], r["ingredient_name"], r["unit"], r["slot"], r["qty"], r["total_quantity"])
            for r in stock] == [("ingredient:apple", "사과", "개", "L1", 2, 2), ("ingredient:egg", "달걀", "개", "미지정", 1, 1),
                                ("ingredient:milk", "우유", "g", "미지정", None, 500)]
    assert {"nearest_expire", "user_notes", "loc_x", "loc_y", "lot_count"} <= set(stock[0])
    assert repo.count_stock() == {"ingredient:apple": 2, "ingredient:egg": 1}       # g 는 개수에 넣지 않음
    assert len(repo.get_stock_items()) == 3
    assert all(c[0] == "reader" for c in db.calls)
    with pytest.raises(pe.ReadOnlySqlTransaction):                              # 읽기 연결은 쓰기 거부
        conn = FakeConn(db, read_only=True)
        with conn.transaction():
            conn.cursor().execute(R.SQL_SET_NOTE, ("x", db.items[0]["id"], ACC, FRIDGE))


def test_get_events_lists_ledger_items_of_that_capture():
    db = FakeDB(lots=[("ingredient:egg", 3, "개", ("R", 2))])
    repo, db, _ = make_repo(db=db)
    repo.apply_capture("c1", [entry("milk", 1, ["L,1"])], [entry("egg", 1, ["R,2"])])
    repo.apply_capture("c2", [entry("apple", 1)], [])
    got = repo.get_events("c1")
    assert [(e["event_type"], e["ingredient_id"], e["delta_qty"], e["loc_x"], e["loc_y"], e["status"]) for e in got] == \
        [("stock_in", "ingredient:milk", 1, "L", 1, "applied"), ("stock_out", "ingredient:egg", -1, "R", 2, "applied")]
    assert repo.get_events("nothing") == []


# ---------------------------------------------------------------------------
# 7. 특이사항(user_note)
# ---------------------------------------------------------------------------
def test_set_user_note_validation_and_scope():
    db = FakeDB()
    mine = db.add_lot("ingredient:apple", 1, loc=("L", 1))
    other_fridge = db.add_lot("ingredient:apple", 1, fridge=OTHER_FRIDGE)
    foreign = db.add_lot("ingredient:apple", 1, acc=OTHER_ACC, fridge=FOREIGN_FRIDGE)
    repo, db, _ = make_repo(db=db)
    assert repo.set_user_note(mine, "  반쯤 먹음  ") is True and db.lot(mine)["user_note"] == "반쯤 먹음"
    assert repo.get_current_stock()[0]["user_notes"] == "반쯤 먹음"
    assert repo.set_user_note(mine, "") is True and db.lot(mine)["user_note"] is None
    assert repo.set_user_note(mine, "   ") is True and db.lot(mine)["user_note"] is None
    assert repo.set_user_note(mine, "가" * 500) is True
    n = len(db.calls)
    with pytest.raises(R.DbError) as e:
        repo.set_user_note(mine, "가" * 501)
    assert e.value.kind == "invalid" and len(db.calls) == n                    # DB 에 보내지 않음
    with pytest.raises(R.DbError):
        repo.set_user_note(123, "x")
    assert repo.set_user_note(other_fridge, "다른 냉장고") is False and db.lot(other_fridge)["user_note"] is None
    assert repo.set_user_note(foreign, "남의 것") is False and db.lot(foreign)["user_note"] is None
    db.lot(mine)["date_out"] = db.now()
    assert repo.set_user_note(mine, "꺼낸 뒤") is False
    assert [c[2] for c in db.calls if c[0] == "writer"] == [R.SQL_SET_NOTE] * 7


# ---------------------------------------------------------------------------
# 8. 가구·냉장고 ID
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("acc,fr,expect", [
    ("", FRIDGE, "SUPABASE_ACCOUNT_ID(비어 있음)"),
    (ACC, "", "SUPABASE_FRIDGE_ID(비어 있음)"),
    ("invalid/account", FRIDGE, "SUPABASE_ACCOUNT_ID(ID 형식 아님)"),
    (ACC, "f5dc893a12ca4e46ab318104f66066d5", "SUPABASE_FRIDGE_ID(uuid 형식 아님)"),
])
def test_missing_or_bad_ids_block_all_db_work(acc, fr, expect):
    repo, db, _ = make_repo(account_id=acc, fridge_id=fr)
    for call in (lambda: repo.apply_capture("c1", [entry("apple", 1)], []),
                 lambda: repo.plan("c1", [entry("apple", 1)], []), lambda: repo.apply_change(change()),
                 lambda: repo.set_user_note(str(uuid.uuid4()), "x"), repo.get_current_stock,
                 lambda: repo.get_events("c1")):
        with pytest.raises(R.DbError) as e:
            call()
        assert e.value.kind == "config" and expect in e.value.message and e.value.blocks_queue
    assert db.calls == [] and db.connects == 0


def test_identity_problems_reads_config(monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_ACCOUNT_ID", ACC)
    monkeypatch.setattr(config, "SUPABASE_FRIDGE_ID", FRIDGE)
    assert pg_client.identity_problems() == []
    monkeypatch.setattr(config, "SUPABASE_FRIDGE_ID", "")
    assert pg_client.identity_problems() == ["SUPABASE_FRIDGE_ID(비어 있음)"]


# ---------------------------------------------------------------------------
# 9. SQL 안전장치: 고정 SQL·허용 목록·스키마 이름·쓰기 종류
# ---------------------------------------------------------------------------
def test_guarded_cursor_rejects_unlisted_sql_before_db():
    db = FakeDB()
    conn = FakeConn(db, read_only=False)
    cur = R._GuardedCursor(conn.cursor(), R.WRITER_SQL)
    for sql in ("delete from kini_private.inventory_items", "insert into public.ingredients (id) values (%s)",
                "update kini_private.inventory_items set quantity = %s", R.SQL_CURRENT_STOCK, R.SQL_APPLY + " "):
        with pytest.raises(R.DbError):
            cur.execute(sql, ())
    assert db.calls == []
    reader = R._GuardedCursor(conn.cursor(), R.READER_SQL)
    for sql in R.WRITE_SQL | {R.SQL_LOCK_ACCOUNT, R.SQL_LOTS_FOR_UPDATE}:
        with pytest.raises(R.DbError):
            reader.execute(sql, ())


def test_only_four_kinds_of_writes_exist():
    writes = {s for s in R.WRITER_SQL | R.READER_SQL
              if re.match(r"\s*(insert|update|delete|truncate|merge|create|alter|drop|grant)", s, re.I)
              or re.search(r"kini_private\.\w+\(", s)}
    assert writes == set(R.WRITE_SQL) == {R.SQL_INSERT_LOT, R.SQL_APPLY, R.SQL_SET_NOTE, R.SQL_SET_PHOTO, R.SQL_SET_OBJECTS}
    # 2026-12-15: 냉장고 디스플레이용 객체 crop 목록 — fridges 의 latest_objects 한 컬럼만, 이 가구·이 냉장고 행만
    assert R.SQL_SET_OBJECTS == ("update kini_private.fridges set latest_objects = %s::jsonb "
                                 "where account_id = %s and id = %s returning id")
    # 2026-12-10: 원격 보기 사진 위치 — fridges 의 latest_photo 한 컬럼만, 이 가구·이 냉장고 행만
    assert R.SQL_SET_PHOTO == ("update kini_private.fridges set latest_photo = %s::jsonb "
                               "where account_id = %s and id = %s returning id")
    assert R.SQL_INSERT_LOT.startswith("insert into kini_private.inventory_items ")
    assert "values (%s, %s, %s, %s, 0, " in R.SQL_INSERT_LOT                    # 새 lot 은 항상 수량 0
    assert R.SQL_APPLY.startswith("select kini_private.apply_inventory_event(") and "'vision'::text" in R.SQL_APPLY
    assert R.SQL_SET_NOTE == ("update kini_private.inventory_items set user_note = %s "
                              "where id = %s and account_id = %s and fridge_id = %s and date_out is null")
    assert not (R.READER_SQL & R.WRITE_SQL)
    # 잔량(quantity)·원장(inventory_events)을 직접 고치는 SQL 은 없음
    every = R.WRITER_SQL | R.READER_SQL
    assert not any(re.search(r"update\s+kini_private\.inventory_events|delete\s+from|set\s+quantity", s, re.I)
                   for s in every)


SOURCES = ["db/repository.py", "db/ingredient_map.py", "db/pg_client.py", "supabase_sync.py",
           "tools/check_supabase.py", "tools/flush_outbox.py", "tools/show_vision_ledger.py", "main.py"]


def _sql_strings(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and \
                re.match(r"\s*(select|insert|update|delete|with|show|truncate|create|alter|drop|grant)\b", node.value, re.I):
            out.append(node.value)
        if isinstance(node, ast.JoinedStr):                              # f-string 으로 SQL 을 만들지 않음
            text = "".join(v.value for v in node.values if isinstance(v, ast.Constant))
            assert not re.match(r"\s*(select|insert|update|delete)\s", text, re.I), (path, text)
    return out


def test_sql_is_fixed_schema_qualified_and_write_free_elsewhere():
    for path in SOURCES:
        for s in _sql_strings(path):
            low = s.lower()
            if path not in ("db/repository.py",):
                assert not re.match(r"\s*(insert|update|delete)", low), (path, s)
                assert "apply_inventory_event(" not in low, (path, s)
            for kw, name in re.findall(r"\b(from|into|update|join)\s+([a-z_][\w.]*)", low):
                assert "." in name or name in ("unnest",), (path, kw, name, s)
    # 삭제된 예전 구조를 쓰는 코드가 남지 않음
    for p in SOURCES:
        text = (ROOT / p).read_text(encoding="utf-8")
        for old in ("kini_private.stock_event", "kini_private.fridge_stock", "confirm_stock_event(",
                    "reject_stock_event(", "public.food_item", "public.capture", "reset_demo(", ".rpc("):
            assert old not in text, (p, old)


# ---------------------------------------------------------------------------
# 10. 예외 분류
# ---------------------------------------------------------------------------
def test_error_classification():
    c = R.classify
    assert c(psycopg.OperationalError("server closed the connection unexpectedly")).kind == "network"
    assert c(psycopg.OperationalError("connection timeout expired")).retryable
    assert c(pe.QueryCanceled("canceling statement due to statement timeout")).kind == "network"
    assert c(TimeoutError()).kind == "network" and c(ConnectionResetError()).retryable
    e = c(pe.UndefinedTable('relation "kini_private.inventory_items" does not exist'))
    assert e.kind == "missing_schema" and "inventory_items" in e.message and not e.retryable and e.blocks_queue
    assert c(pe.UndefinedFunction("function kini_private.apply_inventory_event does not exist")).kind == "missing_schema"
    retired = c(pe.ObjectNotInPrerequisiteState("confirm_stock_event retired; confirm via the inventory journal API"))
    assert retired.kind == "missing_schema" and retired.blocks_queue
    e = c(pe.ForeignKeyViolation('violates foreign key constraint "inventory_items_ingredient_id_fkey"'))
    assert e.kind == "missing_item" and "재료 ID 또는 냉장고 ID" in e.message and not e.retryable
    assert c(pe.CheckViolation("event_balance_mismatch")).kind == "mismatch"
    assert c(pe.CheckViolation("event_stock_unit_mismatch")).kind == "invalid"
    assert c(pe.CheckViolation('violates check constraint "inventory_merge_loc_x"')).kind == "invalid"
    assert c(pe.InvalidParameterValue("request_key_payload_mismatch")).kind == "conflict"
    assert c(pe.InvalidParameterValue("request_already_pending_or_rejected")).kind == "conflict"
    assert c(pe.UniqueViolation('duplicate key "inventory_events_account_id_request_key_key"')).kind == "conflict"
    assert c(pe.InsufficientPrivilege("permission denied for table inventory_items")).kind == "permission"
    assert c(pe.ReadOnlySqlTransaction("cannot execute INSERT in a read-only transaction")).kind == "permission"
    auth = c(psycopg.OperationalError('connection failed: FATAL:  password authentication failed for user "x"'))
    assert auth.kind == "permission" and not auth.retryable and auth.blocks_queue
    assert c(psycopg.OperationalError("FATAL:  Tenant or user not found")).kind == "permission"
    assert c(pg_client.DbConfigError("DB 접속 정보가 비어 있거나 잘못됨 (.env): DB_PASSWORD")).kind == "config"
    for k in ("mismatch", "conflict", "invalid", "missing_item"):
        assert not R.DbError(k, "x").retryable and not R.DbError(k, "x").blocks_queue


# ---------------------------------------------------------------------------
# 11. 패스워드·연결 문자열이 메시지·repr·로그에 남지 않음
# ---------------------------------------------------------------------------
def test_password_not_exposed_in_errors(monkeypatch):
    monkeypatch.setattr(config, "DB_PASSWORD", PASSWORD)
    monkeypatch.setattr(config, "DB_USER", USER)
    for exc in (psycopg.OperationalError(f'connection to server failed: FATAL: password authentication failed '
                                         f'for user "{USER}" password={PASSWORD}'),
                psycopg.OperationalError(f"invalid dsn postgresql://{USER}:{PASSWORD}@host:5432/postgres"),
                psycopg.OperationalError(f"timeout {PASSWORD}"),
                RuntimeError(f"weird {PASSWORD} {USER}")):
        msg = str(R.classify(exc))
        assert PASSWORD not in msg and USER not in msg and "postgresql://" not in msg, msg
        assert "Pw!@#" not in msg


def test_connect_uses_keyword_args_and_hides_password(monkeypatch):
    got = []

    class Conn:
        read_only = False

    def fake_connect(*args, **kw):
        got.append((args, kw))
        return Conn()
    monkeypatch.setattr(psycopg, "connect", fake_connect)
    for k, v in (("DB_HOST", "pooler.example.test"), ("DB_PORT", 5432), ("DB_NAME", "postgres"),
                 ("DB_USER", USER), ("DB_PASSWORD", PASSWORD)):
        monkeypatch.setattr(config, k, v)
    r = pg_client.connect(read_only=True)
    w = pg_client.connect(read_only=False)
    (a1, k1), (a2, k2) = got
    assert a1 == () and a2 == ()                                        # URI 문자열 없음
    assert k1["password"] == PASSWORD and k1["host"] == "pooler.example.test" and k1["dbname"] == "postgres"
    assert k1["sslmode"] == "require" and k1["connect_timeout"] == 5
    assert "statement_timeout=5000" in k1["options"] and "default_transaction_read_only=on" in k1["options"]
    assert "default_transaction_read_only" not in k2["options"]
    assert r.read_only is True and w.read_only is False
    assert pg_client.describe_target() == "pooler.example.test:5432"
    clients = pg_client.Clients(reader=r, writer=w)
    assert PASSWORD not in repr(clients) and USER not in repr(clients)


def test_missing_settings_raise_without_values(monkeypatch):
    monkeypatch.setattr(config, "DB_HOST", "h")
    monkeypatch.setattr(config, "DB_USER", USER)
    monkeypatch.setattr(config, "DB_PASSWORD", "")
    with pytest.raises(pg_client.DbConfigError) as e:
        pg_client.connect(read_only=True)
    assert "DB_PASSWORD" in str(e.value) and USER not in str(e.value)
    monkeypatch.setattr(config, "DB_PASSWORD", PASSWORD)
    monkeypatch.setattr(config, "DB_PORT", 0)
    assert pg_client.connection_problems() == ["DB_PORT(숫자 아님)"]


def test_network_error_discards_connection_and_reconnects_next_time():
    repo, db, _ = make_repo()
    repo.get_current_stock()
    assert db.connects == 1
    db.down = True
    with pytest.raises(R.DbError) as e:
        repo.get_current_stock()
    assert e.value.retryable and repo.clients._reader is None
    db.down = False
    assert repo.get_current_stock() == [] and db.connects == 2


def test_is_uuid():
    assert pg_client.is_uuid(str(uuid.uuid4())) and not pg_client.is_uuid("x") and not pg_client.is_uuid(None)
    assert not pg_client.is_uuid(uuid.uuid4().hex)


def test_set_user_note_accepts_canonical_inventory_id_without_relaxing_owner_scope():
    db = FakeDB()
    mine=db.add_lot('ingredient:apple',1)
    db.lot(mine)['id']='I000001'
    foreign=db.add_lot('ingredient:apple',1,acc=OTHER_ACC,fridge=FOREIGN_FRIDGE)
    db.lot(foreign)['id']='I000002'
    repo,db,_=make_repo(db=db)
    assert repo.set_user_note('I000001','opened') is True
    assert db.lot('I000001')['user_note']=='opened'
    assert repo.set_user_note('I000002','foreign') is False
    for invalid in ['E000001','I1','I000001/extra']:
        with pytest.raises(R.DbError):repo.set_user_note(invalid,'bad')


@pytest.mark.parametrize('column_type', [None, '', 'varchar', 'integer', 'uuid[]'])
def test_unknown_event_request_type_blocks_before_ledger_writes(column_type):
    repo, db, _ = make_repo()
    original = db.execute
    def execute(role, sql, params):
        rows, count = original(role, sql, params)
        if sql == R.SQL_FRIDGE_OWNED:
            rows = [{**row, 'event_request_key_type':column_type} for row in rows]
        return rows, count
    db.execute = execute
    with pytest.raises(R.DbError) as error:
        repo.apply_change(change())
    assert error.value.kind == 'config' and error.value.blocks_queue
    assert not db.items and not db.events
    assert R.SQL_LOCK_ACCOUNT not in db.sqls()


def test_event_type_metadata_reuses_ownership_query_and_leaves_index_and_rpc_bare():
    assert 'pg_typeof((select request_key from kini_private.inventory_events where false))::text' in R.SQL_FRIDGE_OWNED
    assert 'request_key = %s' in R.SQL_PRIOR_EVENT and 'request_key::' not in R.SQL_PRIOR_EVENT
    assert '%s::uuid' in R.SQL_APPLY
    from db.request_nonce import prior_event_key
    import base64
    for number in (0, 1, 2**128-1):
        key=uuid.UUID(int=number)
        assert prior_event_key(key, 'uuid')==key
        assert prior_event_key(key, 'text')=='N'+base64.urlsafe_b64encode(key.bytes).decode().rstrip('=')


@pytest.mark.parametrize('number', [0, 1, 2**64, 2**128-1])
def test_text_event_nonce_keeps_all_128_bits(number):
    import base64
    from db.request_nonce import prior_event_key
    key=uuid.UUID(int=number)
    encoded=prior_event_key(key,'text')
    assert re.fullmatch(r'N[A-Za-z0-9_-]{22}', encoded)
    assert uuid.UUID(bytes=base64.urlsafe_b64decode(encoded[1:]+'=='))==key
    assert prior_event_key(key,'uuid')==key


def test_optional_wire_view_routes_event_metadata_too_without_new_flag(monkeypatch):
    from db.storage_sql import storage_sql
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1')
    routed=storage_sql(R.SQL_FRIDGE_OWNED)
    assert 'from kini_private.inventory_events_wire where false' in routed
    assert 'from kini_private.fridges where account_id = %s and id = %s' in routed


@pytest.mark.parametrize('stored_compact', [False, True])
def test_capture_lookup_matches_both_encodings_once_without_touching_raw(stored_compact):
    import copy
    from db.request_nonce import capture_forms
    cid=str(uuid.uuid4());wire,compact=capture_forms(cid)
    repo,db,_=make_repo()
    event=repo.apply_change(change(cid=cid))
    item=db.events[0]['items'][0]
    item['capture_id']=compact if stored_compact else wire
    item['raw']={'capture_id':cid,'request_key':str(uuid.uuid4())}
    item['provenance']={'capture_id':compact}
    before=copy.deepcopy(db.events)
    rows=repo.get_events(wire)
    assert rows==repo.get_events(compact) and len(rows)==1 and rows[0]['event_id']==event['event_id']
    assert db.events==before
    query=[c for c in db.calls if c[2]==R.SQL_EVENTS_FOR_CAPTURE][-1]
    assert 'items @> %s::jsonb or items @> %s::jsonb' in query[2]
    assert 'items::text' not in query[2]
    # A natural capture key (including baseline suffix) is never guessed/converted.
    natural='capture-20261214-120000-123:baseline'
    repo.apply_change(change(cid=natural))
    assert len(repo.get_events(natural))==1


@pytest.mark.parametrize('column_type', ['uuid','text'])
def test_photo_capture_wire_and_storage_preserve_object_path_and_input(column_type):
    import copy
    from db.request_nonce import capture_forms
    repo,db,_=make_repo();db.event_request_key_type=column_type
    cid=str(uuid.uuid4());wire,compact=capture_forms(cid)
    photo={'bucket':'fridge-photos','path':FRIDGE+'/'+cid+'.jpg','capture_id':cid,'captured_at':'2026-12-14T00:00:00+00:00'}
    original=copy.deepcopy(photo)
    assert repo.set_latest_photo(photo)==(True,None)
    assert photo==original
    stored=db.photos[(ACC,FRIDGE)]
    assert stored=={**photo,'capture_id':compact if column_type=='text' else wire}
    assert repo.set_latest_photo(photo)==(False,original)
    newer={**photo,'capture_id':'capture-20261214-120000-123:baseline','captured_at':'2026-12-14T00:01:00+00:00'}
    assert repo.set_latest_photo(newer)==(True,original)
    assert db.photos[(ACC,FRIDGE)]==newer


def test_noncanonical_nonce_shape_does_not_alias_another_capture():
    from db.request_nonce import capture_forms,capture_wire
    malformed='N'+'A'*21+'B'
    assert capture_forms(malformed)==(malformed,malformed) and capture_wire(malformed)==malformed



def test_photo_lock_cursor_uses_psycopg_dict_row_contract(monkeypatch):
    from psycopg.rows import dict_row
    observed=[];original=FakeConn.cursor
    def cursor(self,row_factory=None):
        observed.append(row_factory)
        return original(self,row_factory=row_factory)
    monkeypatch.setattr(FakeConn,'cursor',cursor)
    repo,db,_=make_repo()
    photo={'bucket':'fridge-photos','path':FRIDGE+'/capture.jpg','capture_id':'capture-natural','captured_at':'2026-12-14T00:00:00+00:00'}
    assert repo.set_latest_photo(photo)==(True,None)
    assert observed==[dict_row]


@pytest.mark.parametrize('value', [
    '0123456789abcdef0123456789abcdef',
    'urn:uuid:01234567-89ab-cdef-0123-456789abcdef',
    '{01234567-89ab-cdef-0123-456789abcdef}',
    '20261214-120000-123', 'capture-20261214-120000-123',
    'capture-20261214-120000-123:baseline',
])
def test_capture_natural_shapes_never_follow_uuid_constructor_coercion(value):
    from db.request_nonce import capture_wire,capture_forms,stored_capture
    assert capture_wire(value)==value and capture_forms(value)==(value,value)
    assert stored_capture(value,'uuid')==stored_capture(value,'text')==value
    repo,db,_=make_repo();saved=repo.apply_change(change(cid=value))
    assert len(repo.get_events(value))==1 and repo.get_events(value)[0]['event_id']==saved['event_id']


@pytest.mark.parametrize('as_object', [False,True])
def test_capture_explicit_uuid36_and_n23_share_exact_128bit_identity(as_object):
    from db.request_nonce import capture_wire,capture_forms,stored_capture,prior_event_key
    identifier=uuid.UUID('01234567-89ab-cdef-0123-456789abcdef')
    value=identifier if as_object else str(identifier).upper()
    compact=prior_event_key(identifier,'text')
    assert capture_wire(value)==capture_wire(compact)==str(identifier)
    assert capture_forms(value)==capture_forms(compact)==(str(identifier),compact)
    assert stored_capture(value,'uuid')==str(identifier) and stored_capture(value,'text')==compact
