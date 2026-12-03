"""LG_KINI 고내 재고 DB 연동(db/) 단위 시험 — 가짜 연결·커서로 (실제 DB 에 접속하지 않음).

  python -m pytest tests/test_db_repository.py -q

가짜 DB(tests/fake_pg.py)는 kini_private 규칙을 흉내 냄 (외래키, L/R×1/2, confirm/reject 함수의 오류 메시지,
읽기 전용 연결의 쓰기 거부, 트랜잭션 롤백).
"""
import ast
import re
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import errors as pe

import config
from db import ingredient_map as im
from db import pg_client
from db import repository as R
from fake_pg import ACC, FRIDGE, OTHER_FRIDGE, FakeConn, FakeDB, entry, factory_for, make_repo

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "Pw!@#$%^&*()_+ 한글:/?=TEST_ONLY"
USER = "postgres.testprojectref"


def fixed_resolver(table: dict):
    """item_id → ingredient_id 표 (없으면 매핑 실패)."""
    def resolve(k, name=None):
        ing = table.get(k)
        return im.Mapping(k, ing, "code" if ing else im.NOT_FOUND, name)
    return resolve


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
# 2. 결과 → 이벤트 행
# ---------------------------------------------------------------------------
def test_events_rows_grouped_by_slot_and_ingredient():
    warns = []
    rows, skipped, unmapped = R.events_from_changes(
        "c1",
        [entry("orange", 3, ["R,1", "R,1", "L,2"]), entry("unknown_package", 1, ["L,1"]),
         entry("packaged_food", 2), entry("pkg_x", 1, name="비비고 왕교자")],
        [entry("butter", 2, ["C,2"]), entry("unknown", 1)],
        account_id=ACC, fridge_id=FRIDGE, warn=warns.append,
        resolve=fixed_resolver({"orange": "ingredient:orange", "butter": "ingredient:butter"}))
    got = sorted((r["ingredient_id"], r["delta_qty"], r["loc_x"] or "-", r["loc_y"] or 0) for r in rows)
    # 버터 2개: C,2 는 위치 없음 + 위치 모름 1개 → 같은 '위치 없음' 칸으로 묶여 -2
    assert got == [("ingredient:butter", -2, "-", 0), ("ingredient:orange", 1, "L", 2), ("ingredient:orange", 2, "R", 1)]
    assert all(r["account_id"] == ACC and r["fridge_id"] == FRIDGE and r["capture_id"] == "c1"
               and r["source"] == "vision" and r["expire_date"] is None for r in rows)
    assert set(rows[0]) == {"account_id", "fridge_id", "capture_id", "ingredient_id", "delta_qty",
                            "loc_x", "loc_y", "expire_date", "source"}
    assert sorted(skipped) == ["packaged_food", "unknown", "unknown_package"]
    assert unmapped == [{"item_id": "pkg_x", "name": "비비고 왕교자", "quantity": 1, "reason": im.NOT_FOUND}]
    assert any("가운데(C)" in w for w in warns)


def test_two_labels_for_same_ingredient_and_slot_merge():
    rows, _, _ = R.events_from_changes(
        "c1", [entry("milk", 1, ["L,1"]), entry("pkg_milk", 2, ["L,1", "L,1"], name="우유")], [],
        account_id=ACC, fridge_id=FRIDGE, resolve=fixed_resolver({"milk": "ingredient:milk", "pkg_milk": "ingredient:milk"}))
    assert [(r["ingredient_id"], r["delta_qty"], r["loc_x"], r["loc_y"]) for r in rows] == [("ingredient:milk", 3, "L", 1)]


def test_expire_date_only_on_added_rows():
    warns = []
    rows, _, _ = R.events_from_changes(
        None, [entry("milk", 1, ["L,1"], expire_date="2026-12-31"), entry("egg", 1, expire_date="모름")],
        [entry("tofu", 1, expire_date="2026-12-31")], account_id=ACC, fridge_id=FRIDGE, source="manual",
        warn=warns.append,
        resolve=fixed_resolver({"milk": "ingredient:milk", "egg": "ingredient:egg", "tofu": "ingredient:tofu"}))
    by = {r["ingredient_id"]: r for r in rows}
    assert by["ingredient:milk"]["expire_date"] == "2026-12-31"
    assert by["ingredient:egg"]["expire_date"] is None and any("소비기한" in w for w in warns)
    assert by["ingredient:tofu"]["expire_date"] is None and by["ingredient:tofu"]["delta_qty"] == -1
    assert all(r["source"] == "manual" and r["capture_id"] is None for r in rows)


# ---------------------------------------------------------------------------
# 3. 재료 ID 매핑
# ---------------------------------------------------------------------------
def test_mapping_code_then_name_then_display_name_and_cache(monkeypatch):
    repo, db, logs = make_repo()
    monkeypatch.setitem(config.ITEMS, "pkg_test", {"name": "포도"})
    assert repo.resolve("apple").ingredient_id == "ingredient:apple" and repo.resolve("apple").how == "code"
    assert repo.resolve("milk").ingredient_id == "ingredient:milk" and repo.resolve("milk").how == "name"     # ITEMS 이름 '우유'
    assert repo.resolve("pkg_test").ingredient_id == "ingredient:grape"                                       # ITEMS 이름 '포도'
    assert repo.resolve("user_9", "주스").ingredient_id == "ingredient:juice"                                  # 결과의 표시 이름
    n = len(db.calls)
    repo.resolve("apple"), repo.resolve("milk")
    assert len(db.calls) == n                                                                                 # 캐시
    assert not any("매핑" in m for m in logs)                                                                # 성공은 로그 없음
    assert all(c[0] == "reader" for c in db.calls)                                                            # 읽기 전용 연결로만


def test_mapping_failure_is_logged_once_and_ambiguous_fails():
    repo, db, logs = make_repo()
    m = repo.resolve("banana", "바나나")
    assert not m.ok and m.how == im.NOT_FOUND
    repo.resolve("banana", "바나나")
    assert sum("매핑 실패" in x and "banana" in x for x in logs) == 1
    amb = repo.resolve("user_1", "중복이름")
    assert not amb.ok and amb.how == im.AMBIGUOUS


def test_unmapped_items_are_never_written_or_registered(monkeypatch):
    repo, db, logs = make_repo()
    monkeypatch.setitem(config.ITEMS, "user_99", {"name": "인절미", "user": True})
    events, unmapped = repo.create_events("c1", [entry("user_99", 1, ["L,2"]), entry("apple", 1)],
                                          [entry("unknown", 1)])
    assert [e["ingredient_id"] for e in events] == ["ingredient:apple"]
    assert [(u["item_id"], u["reason"]) for u in unmapped] == [("user_99", "재료 목록에 없음")]
    assert all(i["id"] != "user_99" for i in db.ingredients) and len(db.ingredients) == 13
    assert any("재료 목록에 없음" in m and "인절미" in m for m in logs)
    assert any("이름이 정해지지 않은" in m for m in logs)
    # ingredients 에 쓰는 SQL 은 아예 없음
    assert not any("ingredients" in s and not s.startswith("select") for s in db.sqls())


# ---------------------------------------------------------------------------
# 4. 저장·중복 방지·확인·거절
# ---------------------------------------------------------------------------
def test_create_events_inserts_with_ids_and_dedupes_in_same_transaction():
    repo, db, _ = make_repo()
    r_added, r_removed = [entry("milk", 1, ["L,1"])], [entry("broccoli", 1)]
    first, _ = repo.create_events("c1", r_added, r_removed)
    again, _ = repo.create_events("c1", r_added, r_removed)                     # 재시도 → 새로 만들지 않음
    assert [e["event_id"] for e in again] == [e["event_id"] for e in first] and len(first) == 2
    assert len(db.stock_event) == 2 and all(e["status"] == "pending" for e in db.stock_event)
    assert all(e["account_id"] == ACC and e["fridge_id"] == FRIDGE for e in db.stock_event)
    assert db.qty() == {}                                                       # pending → 재고 그대로
    # 조회와 INSERT 가 같은 트랜잭션(쓰기 연결)
    writes = [c for c in db.calls if c[2] in (R.SQL_EVENTS_FOR_CAPTURE, R.SQL_INSERT_EVENTS) and c[0] == "writer"]
    assert writes[0][2] == R.SQL_EVENTS_FOR_CAPTURE and writes[1][2] == R.SQL_INSERT_EVENTS
    assert writes[0][1] == writes[1][1]
    # 다른 냉장고의 같은 capture_id 는 별개
    other, _, _ = make_repo(db=db, fridge_id=OTHER_FRIDGE)
    ev, _ = other.create_events("c1", r_added, [])
    assert ev[0]["event_id"] == 3


def test_confirm_reject_and_already_processed():
    repo, db, _ = make_repo()
    repo.create_events("c1", [entry("milk", 2, ["L,1", "R,2"])], [])
    res = repo.decide_capture("c1", "confirm")
    assert all(x["ok"] for x in res) and db.qty() == {"ingredient:milk": 2}
    assert {(s["loc_x"], s["loc_y"]) for s in db.fridge_stock} == {("L", 1), ("R", 2)}
    assert repo.decide_capture("c1", "confirm") == []                           # 이미 처리됨
    assert repo.confirm_event(1) == {"ok": True, "event_id": 1, "already": True, "reason": "event 1 is already confirmed"}
    repo.create_events("c2", [entry("tofu", 2)], [])
    repo.decide_capture("c2", "reject")
    assert "ingredient:tofu" not in db.qty()
    assert {e["status"] for e in db.stock_event if e["capture_id"] == "c2"} == {"rejected"}
    eid = db.stock_event[-1]["event_id"]
    assert repo.reject_event(eid)["already"] is True                            # 'is not pending'


def test_stock_mismatch_rolls_back_and_connection_stays_usable():
    repo, db, logs = make_repo(db=FakeDB(stock=[("ingredient:chicken", 1, None)]))
    ev, _ = repo.create_events("c1", [], [entry("chicken", 3)])
    res = repo.confirm_event(ev[0]["event_id"])
    assert res["ok"] is False and res["needs_confirmation"] is True and "stock mismatch" in res["reason"]
    assert db.qty() == {"ingredient:chicken": 1} and db.stock_event[0]["status"] == "pending"   # 롤백
    conns = db.connects
    assert repo.get_pending_events()[0]["ingredient_id"] == "ingredient:chicken"
    ev2, _ = repo.create_events("c2", [entry("apple", 1)], [])                  # 같은 쓰기 연결로 계속
    assert repo.confirm_event(ev2[0]["event_id"])["ok"] and db.connects == conns


def test_confirm_event_of_other_fridge_is_not_called():
    repo, db, _ = make_repo()
    other, _, _ = make_repo(db=db, fridge_id=OTHER_FRIDGE)
    ev, _ = other.create_events("c1", [entry("apple", 1)], [])
    res = repo.confirm_event(ev[0]["event_id"])
    assert res["ok"] is False and res["not_found"] is True
    assert R.SQL_CONFIRM not in db.sqls() and db.stock_event[0]["status"] == "pending"


def test_reads_use_read_only_connection_and_filter_by_fridge():
    db = FakeDB(stock=[("ingredient:apple", 2, ("L", 1)), ("ingredient:egg", 1, None)])
    db._add_stock(ACC, OTHER_FRIDGE, "ingredient:milk", None, None, None)
    repo, db, _ = make_repo(db=db)
    stock = repo.get_current_stock()
    assert [(r["ingredient_id"], r["ingredient_name"], r["slot"], r["qty"], r["unit"]) for r in stock] == \
        [("ingredient:apple", "사과", "L1", 2, "개"), ("ingredient:egg", "달걀", "미지정", 1, "개")]
    assert {"nearest_expire", "user_notes", "loc_x", "loc_y"} <= set(stock[0])
    assert len(repo.get_stock_items()) == 3
    assert all(c[0] == "reader" for c in db.calls)
    with pytest.raises(pe.ReadOnlySqlTransaction):                             # 읽기 연결은 쓰기 거부
        conn = FakeConn(db, read_only=True)
        with conn.transaction():
            conn.cursor().execute(R.SQL_SET_NOTE, ("x", 1, FRIDGE))


# ---------------------------------------------------------------------------
# 5. 특이사항(user_note)
# ---------------------------------------------------------------------------
def test_set_user_note_validation_and_scope():
    db = FakeDB(stock=[("ingredient:apple", 1, ("L", 1))])
    db._add_stock(ACC, OTHER_FRIDGE, "ingredient:apple", None, None, None)          # stock_id 2: 다른 냉장고
    repo, db, _ = make_repo(db=db)
    assert repo.set_user_note(1, "  반쯤 먹음  ") is True and db.fridge_stock[0]["user_note"] == "반쯤 먹음"
    assert repo.get_current_stock()[0]["user_notes"] == "반쯤 먹음"
    assert repo.set_user_note(1, "") is True and db.fridge_stock[0]["user_note"] is None
    assert repo.set_user_note(1, "   ") is True and db.fridge_stock[0]["user_note"] is None
    assert repo.set_user_note(1, "가" * 500) is True
    n = len(db.calls)
    with pytest.raises(R.DbError) as e:
        repo.set_user_note(1, "가" * 501)
    assert e.value.kind == "invalid" and len(db.calls) == n                         # DB 에 보내지 않음
    with pytest.raises(R.DbError):
        repo.set_user_note("abc", "x")
    assert repo.set_user_note(2, "남의 것") is False and db.fridge_stock[1]["user_note"] is None
    db.fridge_stock[0]["date_out"] = db.now()
    assert repo.set_user_note(1, "꺼낸 뒤") is False
    assert [c[2] for c in db.calls if c[0] == "writer"] == [R.SQL_SET_NOTE] * 6


# ---------------------------------------------------------------------------
# 6. 가구·냉장고 ID
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("acc,fr,expect", [
    ("", FRIDGE, "SUPABASE_ACCOUNT_ID(비어 있음)"),
    (ACC, "", "SUPABASE_FRIDGE_ID(비어 있음)"),
    ("not-a-uuid", FRIDGE, "SUPABASE_ACCOUNT_ID(uuid 형식 아님)"),
    (ACC, "f5dc893a12ca4e46ab318104f66066d5", "SUPABASE_FRIDGE_ID(uuid 형식 아님)"),
])
def test_missing_or_bad_ids_block_all_db_work(acc, fr, expect):
    repo, db, _ = make_repo(account_id=acc, fridge_id=fr)
    for call in (lambda: repo.create_events("c1", [entry("apple", 1)], []), lambda: repo.confirm_event(1),
                 lambda: repo.set_user_note(1, "x"), repo.get_current_stock, repo.get_pending_events):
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
# 7. SQL 안전장치: 고정 SQL·허용 목록·스키마 이름
# ---------------------------------------------------------------------------
def test_guarded_cursor_rejects_unlisted_sql_before_db():
    db = FakeDB()
    conn = FakeConn(db, read_only=False)
    cur = R._GuardedCursor(conn.cursor(), R.WRITER_SQL)
    for sql in ("delete from kini_private.fridge_stock", "insert into public.ingredients (id) values (%s)",
                R.SQL_CURRENT_STOCK, R.SQL_INSERT_EVENTS + " "):
        with pytest.raises(R.DbError):
            cur.execute(sql, ())
    assert db.calls == []
    reader = R._GuardedCursor(conn.cursor(), R.READER_SQL)
    for sql in (R.SQL_INSERT_EVENTS, R.SQL_SET_NOTE, R.SQL_CONFIRM, R.SQL_REJECT):
        with pytest.raises(R.DbError):
            reader.execute(sql, ())


def test_only_four_kinds_of_writes_exist():
    writes = {s for s in R.WRITER_SQL | R.READER_SQL
              if re.match(r"\s*(insert|update|delete|truncate|merge|create|alter|drop|grant)", s, re.I)
              or re.search(r"kini_private\.\w+\(", s)}
    assert writes == {R.SQL_INSERT_EVENTS, R.SQL_SET_NOTE, R.SQL_CONFIRM, R.SQL_REJECT}
    assert R.SQL_INSERT_EVENTS.startswith("insert into kini_private.stock_event ")
    assert R.SQL_SET_NOTE == ("update kini_private.fridge_stock set user_note = %s "
                              "where stock_id = %s and fridge_id = %s and date_out is null")
    assert R.SQL_CONFIRM == "select kini_private.confirm_stock_event(%s)"
    assert R.SQL_REJECT == "select kini_private.reject_stock_event(%s)"
    assert not (R.READER_SQL & {R.SQL_INSERT_EVENTS, R.SQL_SET_NOTE, R.SQL_CONFIRM, R.SQL_REJECT})


SOURCES = ["db/repository.py", "db/ingredient_map.py", "db/pg_client.py", "supabase_sync.py",
           "tools/check_supabase.py", "tools/flush_outbox.py", "main.py"]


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
                assert "confirm_stock_event(" not in low and "reject_stock_event(" not in low.replace("'", ""), (path, s)
            for kw, name in re.findall(r"\b(from|into|update|join)\s+([a-z_][\w.]*)", low):
                assert "." in name or name in ("unnest",), (path, kw, name, s)
    assert not any(x in (ROOT / p).read_text(encoding="utf-8")
                   for p in SOURCES for x in ("public.food_item", "public.capture", "reset_demo(", ".rpc("))


# ---------------------------------------------------------------------------
# 8. 예외 분류
# ---------------------------------------------------------------------------
def test_error_classification():
    c = R.classify
    assert c(psycopg.OperationalError("server closed the connection unexpectedly")).kind == "network"
    assert c(psycopg.OperationalError("connection timeout expired")).retryable
    assert c(pe.QueryCanceled("canceling statement due to statement timeout")).kind == "network"
    assert c(TimeoutError()).kind == "network" and c(ConnectionResetError()).retryable
    e = c(pe.UndefinedTable('relation "kini_private.stock_event" does not exist'))
    assert e.kind == "missing_schema" and "lg_kini_fridge_vision.sql" in e.message and not e.retryable and e.blocks_queue
    assert c(pe.UndefinedFunction("function kini_private.confirm_stock_event(bigint) does not exist")).kind == "missing_schema"
    e = c(pe.ForeignKeyViolation('violates foreign key constraint "stock_event_ingredient_id_fkey"'))
    assert e.kind == "missing_item" and "재료 ID 또는 냉장고 ID" in e.message and not e.retryable
    assert c(pe.CheckViolation('violates check constraint "stock_event_loc_x_check"')).kind == "invalid"
    assert c(pe.RaiseException("stock mismatch: ingredient:egg has 0 in fridge, tried to remove 1")).kind == "mismatch"
    assert c(pe.RaiseException("event 3 is already confirmed")).kind == "not_pending"
    assert c(pe.RaiseException("event 3 is not pending")).kind == "not_pending"
    assert c(pe.RaiseException("event 3 not found")).kind == "not_found"
    assert c(pe.InsufficientPrivilege("permission denied for table stock_event")).kind == "permission"
    assert c(pe.ReadOnlySqlTransaction("cannot execute INSERT in a read-only transaction")).kind == "permission"
    auth = c(psycopg.OperationalError('connection failed: FATAL:  password authentication failed for user "x"'))
    assert auth.kind == "permission" and not auth.retryable and auth.blocks_queue
    assert c(psycopg.OperationalError("FATAL:  Tenant or user not found")).kind == "permission"
    assert c(pg_client.DbConfigError("DB 접속 정보가 비어 있거나 잘못됨 (.env): DB_PASSWORD")).kind == "config"
    assert not c(pe.RaiseException("stock mismatch")).retryable


# ---------------------------------------------------------------------------
# 9. 패스워드·연결 문자열이 메시지·repr·로그에 남지 않음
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
