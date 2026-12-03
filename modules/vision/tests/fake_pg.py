"""가짜 Postgres 연결·커서 (실제 LG_KINI 에 접속하지 않음).

kini_private 스키마 규칙을 흉내 냄:
  - stock_event: (account_id, fridge_id) → fridges 외래키, ingredient_id → public.ingredients 외래키,
    loc_x ∈ {L,R}, loc_y ∈ {1,2}, 둘 다 NULL 이거나 둘 다 값, delta_qty ≠ 0, expire_date 는 추가(+)만
  - confirm_stock_event: 추가 = 재고 행 생성, 제거 = 같은 칸 우선 → 오래된 것부터, 부족하면 'stock mismatch' (전체 취소)
    처리된 이벤트 → 'event % is already %', 없으면 'event % not found'
  - reject_stock_event: pending 아니면 'event % is not pending'
  - fridge_stock.user_note: NULL 또는 1~500자(공백만 불가)
  - 읽기 전용 연결에서 쓰기 → ReadOnlySqlTransaction
  - 트랜잭션 블록 안에서 예외 → 그 트랜잭션의 변경을 모두 되돌림 (연결은 계속 씀)
SQL 은 db/repository.py 등의 고정 문자열과 '같은 문자열인지'로 구분 (모르는 SQL 이면 시험 실패).
"""
from __future__ import annotations

import copy
import itertools
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import psycopg  # noqa: E402
from psycopg import errors as pe  # noqa: E402

import check_supabase as cs  # noqa: E402
from db import ingredient_map as im  # noqa: E402
from db import repository as R  # noqa: E402

ACC = "33440d7e-0000-4000-8000-000000000001"       # 시험용 가짜 uuid (실제 LG_KINI 값 아님)
FRIDGE = "f5dc893a-0000-4000-8000-000000000002"
OTHER_FRIDGE = "f5dc893a-0000-4000-8000-000000000099"

DEFAULT_INGREDIENTS = [
    # (id, name, 대표코드, 기본단위)
    ("ingredient:apple", "사과", "apple", "개"),
    ("ingredient:broccoli", "브로콜리", "broccoli", "개"),
    ("ingredient:egg", "달걀", "egg", "개"),
    ("ingredient:orange", "오렌지", "orange", "개"),
    ("ingredient:watermelon", "수박", "watermelon", "개"),
    ("ingredient:milk", "우유", None, "개"),          # 대표코드 없음 → 이름으로 매핑
    ("ingredient:tofu", "두부", None, "모"),
    ("ingredient:chicken", "닭고기", None, "g"),
    ("ingredient:butter", "버터", None, "개"),
    ("ingredient:grape", "포도", "grape", "송이"),
    ("ingredient:juice", "주스", None, "병"),
    ("ingredient:dup_a", "중복이름", None, "개"),      # 같은 이름 2개 → 매핑 실패 (모호)
    ("ingredient:dup_b", "중복이름", None, "개"),
]

WRITE_SQL = {R.SQL_INSERT_EVENTS, R.SQL_SET_NOTE, R.SQL_CONFIRM, R.SQL_REJECT}


class FakeDB:
    def __init__(self, ingredients=DEFAULT_INGREDIENTS, stock=None):
        self.ingredients = [{"id": i, "name": n, "details": ({"대표코드": c} if c else {}) | {"기본단위": u},
                             "category": "기타"} for i, n, c, u in ingredients]
        self.fridges = {(ACC, FRIDGE): "시험 냉장고", (ACC, OTHER_FRIDGE): "다른 냉장고"}
        self.stock_event: list[dict] = []
        self.fridge_stock: list[dict] = []
        self.ids = {"event": 1, "stock": 1}
        self.clock = itertools.count()
        self.down = False
        self.calls: list[tuple] = []          # (role, txn, sql, params)
        self.txn = 0
        self.connects = 0
        for ing, n, loc in (stock or []):
            for _ in range(n):
                self._add_stock(ACC, FRIDGE, ing, *(loc or (None, None)), None)

    # -- 상태 ----------------------------------------------------------------
    def snapshot(self):
        return copy.deepcopy((self.stock_event, self.fridge_stock, self.ids))

    def restore(self, snap):
        self.stock_event, self.fridge_stock, self.ids = copy.deepcopy(snap)

    def now(self):
        return datetime(2026, 12, 3, 12, 0) + timedelta(seconds=next(self.clock))

    def _add_stock(self, acc, fr, ing, x, y, exp):
        self.fridge_stock.append({"stock_id": self.ids["stock"], "account_id": acc, "fridge_id": fr,
                                  "ingredient_id": ing, "loc_x": x, "loc_y": y, "date_in": self.now(),
                                  "date_out": None, "expire_date": exp, "out_reason": None, "user_note": None})
        self.ids["stock"] += 1

    def qty(self, fridge=FRIDGE) -> dict:
        out = {}
        for s in self.fridge_stock:
            if s["date_out"] is None and s["fridge_id"] == fridge:
                out[s["ingredient_id"]] = out.get(s["ingredient_id"], 0) + 1
        return out

    def sqls(self, role=None):
        return [c[2] for c in self.calls if role is None or c[0] == role]

    def ingredient(self, i):
        return next((x for x in self.ingredients if x["id"] == i), None)

    # -- SQL ---------------------------------------------------------------
    def execute(self, role, sql, params):
        p = tuple(str(v) if isinstance(v, uuid.UUID) else v for v in (params or ()))
        if sql in (im.SQL_BY_CODE,):
            key, code = p
            return [{"id": x["id"]} for x in sorted(self.ingredients, key=lambda x: x["id"])
                    if x["details"].get(key) == code][:2], 0
        if sql == im.SQL_BY_NAME:
            return [{"id": x["id"]} for x in sorted(self.ingredients, key=lambda x: x["id"]) if x["name"] == p[0]][:2], 0
        if sql == R.SQL_EVENTS_FOR_CAPTURE:
            acc, fr, cid = p
            return [self._ev_out(e) for e in self.stock_event
                    if e["account_id"] == acc and e["fridge_id"] == fr and e["capture_id"] == cid], 0
        if sql == R.SQL_INSERT_EVENTS:
            return self._insert(*p), 0
        if sql == R.SQL_EVENT_OWNED:
            eid, acc, fr = p
            return [{"status": e["status"]} for e in self.stock_event
                    if e["event_id"] == eid and e["account_id"] == acc and e["fridge_id"] == fr], 0
        if sql == R.SQL_CONFIRM:
            return [{"confirm_stock_event": self._confirm(p[0])}], 1
        if sql == R.SQL_REJECT:
            self._reject(p[0])
            return [{"reject_stock_event": None}], 1
        if sql == R.SQL_SET_NOTE:
            note, sid, fr = p
            if note is not None and not 1 <= len(note.strip()) <= 500:
                raise pe.CheckViolation('new row for relation "fridge_stock" violates check constraint '
                                        '"fridge_stock_user_note_check"')
            n = 0
            for s in self.fridge_stock:
                if s["stock_id"] == sid and s["fridge_id"] == fr and s["date_out"] is None:
                    s["user_note"] = note
                    n += 1
            return [], n
        if sql in (R.SQL_CURRENT_STOCK, cs.SQL_PROBE["kini_private.current_stock"]):
            rows = self._current(p[-1] if sql != R.SQL_CURRENT_STOCK else p[1])
            return (rows if sql == R.SQL_CURRENT_STOCK else [{"n": len(rows)}]), 0
        if sql == R.SQL_PENDING_EVENTS:
            acc, fr = p
            return [self._ev_out(e) | {"capture_id": e["capture_id"], "created_at": e["created_at"]}
                    for e in self.stock_event if e["fridge_id"] == fr and e["account_id"] == acc
                    and e["status"] == "pending"], 0
        if sql == R.SQL_STOCK_ITEMS:
            acc, fr = p
            return [{k: s[k] for k in ("stock_id", "ingredient_id", "loc_x", "loc_y", "date_in", "expire_date", "user_note")}
                    for s in self.fridge_stock if s["fridge_id"] == fr and s["date_out"] is None], 0
        # 점검 도구 (tools/check_supabase.py)
        if sql == cs.SQL_READ_ONLY:
            return [{"transaction_read_only": "on" if role == "reader" else "off"}], 0
        if sql == cs.SQL_PROBE["kini_private.stock_event"]:
            return [{"n": sum(e["fridge_id"] == p[0] for e in self.stock_event)}], 0
        if sql == cs.SQL_PROBE["kini_private.fridge_stock"]:
            return [{"n": sum(s["fridge_id"] == p[0] and s["date_out"] is None for s in self.fridge_stock)}], 0
        if sql == cs.SQL_FUNCTIONS:
            have = {"confirm_stock_event": ("p_event_id bigint", "integer"), "reject_stock_event": ("p_event_id bigint", "void")}
            return [{"name": k, "args": a, "result": r} for k, (a, r) in have.items() if k in p[0]], 0
        if sql == cs.SQL_FRIDGE:
            name = self.fridges.get((p[0], p[1]))
            return ([{"name": name}] if name else []), 0
        if sql == cs.SQL_FRIDGE_ANY:
            return [{"n": sum(f == p[0] for _, f in self.fridges)}], 0
        raise AssertionError(f"알 수 없는 SQL: {sql[:80]}")

    @staticmethod
    def _ev_out(e):
        return {k: e[k] for k in ("event_id", "ingredient_id", "delta_qty", "loc_x", "loc_y", "expire_date", "source", "status")}

    def _insert(self, acc, fr, cid, source, ings, deltas, xs, ys, exps):
        if (acc, fr) not in self.fridges:
            raise pe.ForeignKeyViolation('insert or update on table "stock_event" violates foreign key constraint '
                                         '"stock_event_fridge_fkey"')
        out = []
        for ing, d, x, y, exp in zip(ings, deltas, xs, ys, exps):
            if self.ingredient(ing) is None:
                raise pe.ForeignKeyViolation('violates foreign key constraint "stock_event_ingredient_id_fkey"')
            if d == 0 or (x is None) != (y is None) or (x is not None and x not in ("L", "R")) \
                    or (y is not None and y not in (1, 2)) or (exp is not None and d < 0) \
                    or source not in ("vision", "manual"):
                raise pe.CheckViolation('new row for relation "stock_event" violates check constraint')
            e = {"event_id": self.ids["event"], "account_id": acc, "fridge_id": fr, "capture_id": cid,
                 "ingredient_id": ing, "delta_qty": d, "loc_x": x, "loc_y": y, "expire_date": exp,
                 "source": source, "status": "pending", "created_at": self.now(), "decided_at": None}
            self.ids["event"] += 1
            self.stock_event.append(e)
            out.append(self._ev_out(e))
        return out

    def _confirm(self, eid):
        e = next((x for x in self.stock_event if x["event_id"] == eid), None)
        if e is None:
            raise pe.RaiseException(f"event {eid} not found")
        if e["status"] != "pending":
            raise pe.RaiseException(f"event {eid} is already {e['status']}")
        if e["delta_qty"] > 0:
            for _ in range(e["delta_qty"]):
                self._add_stock(e["account_id"], e["fridge_id"], e["ingredient_id"], e["loc_x"], e["loc_y"], e["expire_date"])
            moved = e["delta_qty"]
        else:
            n = -e["delta_qty"]
            have = sorted((s for s in self.fridge_stock if s["fridge_id"] == e["fridge_id"]
                           and s["ingredient_id"] == e["ingredient_id"] and s["date_out"] is None),
                          key=lambda s: (not (s["loc_x"] == e["loc_x"] and s["loc_y"] == e["loc_y"]), s["date_in"], s["stock_id"]))
            for s in have[:n]:
                s["date_out"], s["out_reason"] = self.now(), "consumed"
            moved = min(n, len(have))
            if moved < n:
                raise pe.RaiseException(f"stock mismatch: {e['ingredient_id']} has {moved} in fridge, tried to remove {n}")
        e["status"], e["decided_at"] = "confirmed", self.now()
        return moved

    def _reject(self, eid):
        e = next((x for x in self.stock_event if x["event_id"] == eid and x["status"] == "pending"), None)
        if e is None:
            raise pe.RaiseException(f"event {eid} is not pending")
        e["status"], e["decided_at"] = "rejected", self.now()

    def _current(self, fr):
        groups = {}
        for s in self.fridge_stock:
            if s["date_out"] is None and s["fridge_id"] == fr:
                groups.setdefault((s["ingredient_id"], s["loc_x"], s["loc_y"]), []).append(s)
        out = []
        for (ing, x, y), ss in sorted(groups.items(), key=lambda kv: (kv[0][0], str(kv[0][1]), str(kv[0][2]))):
            i = self.ingredient(ing)
            notes = sorted({s["user_note"] for s in ss if s["user_note"]})
            out.append({"fridge_name": self.fridges[(ACC, fr)], "ingredient_id": ing, "ingredient_name": i["name"],
                        "ingredient_category": i["category"], "unit": i["details"].get("기본단위"),
                        "loc_x": x, "loc_y": y, "slot": f"{x}{y}" if x else "미지정", "qty": len(ss),
                        "nearest_expire": min((s["expire_date"] for s in ss if s["expire_date"]), default=None),
                        "first_in": min(s["date_in"] for s in ss), "user_notes": " / ".join(notes) or None})
        return out


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows, self.rowcount = [], -1

    def execute(self, sql, params=None):
        db = self.conn.db
        db.calls.append((self.conn.role, self.conn.txn, sql, params))
        if db.down:
            self.conn.broken = True
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        if self.conn.read_only and sql in WRITE_SQL:
            raise pe.ReadOnlySqlTransaction("cannot execute statement in a read-only transaction")
        self._rows, self.rowcount = db.execute(self.conn.role, sql, params)
        if sql not in WRITE_SQL or sql in (R.SQL_CONFIRM, R.SQL_REJECT):
            self.rowcount = len(self._rows)
        if sql == R.SQL_INSERT_EVENTS:
            self.rowcount = len(self._rows)

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeConn:
    def __init__(self, db: FakeDB, read_only: bool):
        self.db, self.read_only = db, read_only
        self.role = "reader" if read_only else "writer"
        self.closed = self.broken = False
        self.txn = None

    @contextmanager
    def transaction(self):
        if self.closed or self.broken:
            raise psycopg.OperationalError("the connection is closed")
        if self.db.down:
            self.broken = True
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        snap = self.db.snapshot()
        self.db.txn += 1
        self.txn = self.db.txn
        try:
            yield self
        except BaseException:
            self.db.restore(snap)            # 롤백
            raise
        finally:
            self.txn = None

    def cursor(self, row_factory=None):
        return FakeCursor(self)

    def rollback(self):
        pass

    def close(self):
        self.closed = True


def factory_for(db: FakeDB):
    """pg_client.Clients(factory=...) 용: 연결이 끊긴 상태면 접속 실패."""
    def connect(read_only: bool):
        db.connects += 1
        if db.down:
            raise psycopg.OperationalError("connection to server failed: timeout expired")
        return FakeConn(db, read_only)
    return connect


def make_repo(db=None, logs=None, account_id=ACC, fridge_id=FRIDGE):
    from db.pg_client import Clients
    db = db or FakeDB()
    logs = [] if logs is None else logs
    repo = R.Repository(Clients(factory=factory_for(db)), log=logs.append, account_id=account_id, fridge_id=fridge_id)
    return repo, db, logs


def entry(k, n, locs=(), name=None, **kw):
    import config
    return {"item_id": k, "name": name or config.ITEMS.get(k, {}).get("name", k), "quantity": n,
            "locations": list(locs), **kw}


def result(cid, added=(), removed=(), needs=False, **kw):
    return {"capture_id": cid, "source": "yolo:test", "latency_sec": 1.0, "needs_confirmation": needs,
            "added": [entry(*a) for a in added], "removed": [entry(*r) for r in removed], **kw}
