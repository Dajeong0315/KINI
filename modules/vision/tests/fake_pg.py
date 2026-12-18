"""가짜 Postgres 연결·커서 (실제 LG_KINI 에 접속하지 않음).

kini_private 재고 원장 규칙을 흉내 냄 (2026-12-08 실제 DB 를 읽기 전용으로 확인한 내용 기준):
  - inventory_items: (account_id, fridge_id) → fridges 외래키, ingredient_id → public.ingredients 외래키,
    ingredient_id NULL 허용 (재료 목록에 없는 사용자 입력 이름 lot, name 1~160자), loc_x ∈ {L,R}, loc_y ∈ {1,2}, 둘 다 NULL 이거나 둘 다 값, quantity ≥ 0, user_note NULL 또는 1~500자
  - apply_inventory_event: 같은 (account_id, request_key) 가 있으면 내용(payload_hash)이 다르면
    'request_key_payload_mismatch', applied 가 아니면 'request_already_pending_or_rejected', 같으면 그 id.
    없으면 applied 로 INSERT → 검증 트리거(validate_private_row)
  - 검증 트리거: 항목마다 id(uuid)·inventory_item_id·delta(숫자)·unit, 같은 가구의 lot, lot 단위와 같음,
    stock_in 은 +, stock_out 은 −, applied 는 before = lot 잔량 · after = before + delta ≥ 0 → lot 잔량 = after
    ('event_balance_mismatch' 등은 CheckViolation, 실제 DB 와 같은 SQLSTATE 23514)
  - source ∈ {manual, vision, cooking, migration}, payload_hash 는 소문자 16진 64자리
  - 읽기 전용 연결에서 쓰기 → ReadOnlySqlTransaction
  - 트랜잭션 블록 안에서 예외 → 그 트랜잭션의 변경을 모두 되돌림 (연결은 계속 씀)
SQL 은 db/repository.py 등의 고정 문자열과 '같은 문자열인지'로 구분 (모르는 SQL 이면 시험 실패).
"""
from __future__ import annotations

import copy
import itertools
import json
import re
import sys
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import psycopg  # noqa: E402
from psycopg import errors as pe  # noqa: E402

import check_supabase as cs  # noqa: E402
from db import ingredient_map as im  # noqa: E402
from db import repository as R  # noqa: E402

ACC = "H900001"                                   # 시험용 가짜 가구 ID (2026-12-14 LG_KINI 형식 H+6자리, 실제 값 아님)
FRIDGE = "f5dc893a-0000-4000-8000-000000000002"
OTHER_FRIDGE = "f5dc893a-0000-4000-8000-000000000099"   # 같은 가구의 다른 냉장고
OTHER_ACC = "H900003"                                    # 다른 가구
FOREIGN_FRIDGE = "ed825bff-0000-4000-8000-000000000004"  # 다른 가구의 냉장고

_ID_SEQ = itertools.count(900001)


def _short_id(prefix: str) -> str:
    """LG_KINI(2026-12-14 compact_v2)의 짧은 ID: 재고 lot 'I000123', 원장 이벤트 'E000123'."""
    return f"{prefix}{next(_ID_SEQ):06d}"


DEFAULT_INGREDIENTS = [
    # (id, name, 대표코드)
    ("ingredient:apple", "사과", "apple"),
    ("ingredient:broccoli", "브로콜리", "broccoli"),
    ("ingredient:egg", "달걀", "egg"),
    ("ingredient:orange", "오렌지", "orange"),
    ("ingredient:watermelon", "수박", "watermelon"),
    ("ingredient:milk", "우유", None),          # 대표코드 없음 → 이름으로 매핑
    ("ingredient:tofu", "두부", None),
    ("ingredient:chicken", "닭고기", None),
    ("ingredient:butter", "버터", None),
    ("ingredient:grape", "포도", "grape"),
    ("ingredient:juice", "주스", None),
    ("ingredient:dup_a", "중복이름", None),      # 같은 이름 2개 → 매핑 실패 (모호)
    ("ingredient:dup_b", "중복이름", None),
]

WRITE_SQL = set(R.WRITE_SQL)
SOURCES = ("manual", "vision", "cooking", "migration")


def _check(ok, message):
    if not ok:
        raise pe.CheckViolation(message)


class FakeDB:
    def __init__(self, ingredients=DEFAULT_INGREDIENTS, lots=()):
        """lots: [(ingredient_id, 수량, 단위, (loc_x, loc_y) 또는 None)] — 이 가구·이 냉장고."""
        self.ingredients = [{"id": i, "name": n, "details": ({"대표코드": c} if c else {}), "category": "기타"}
                            for i, n, c in ingredients]
        self.accounts = {ACC, OTHER_ACC}
        self.fridges = {(ACC, FRIDGE): "시험 냉장고", (ACC, OTHER_FRIDGE): "다른 냉장고",
                        (OTHER_ACC, FOREIGN_FRIDGE): "남의 냉장고"}
        self.items: list[dict] = []          # kini_private.inventory_items
        self.events: list[dict] = []         # kini_private.inventory_events
        self.photos: dict = {}               # kini_private.fridges.latest_photo ((account_id, fridge_id) → dict)
        self.photo_column = True             # False = 마이그레이션 전 (컬럼 없음)
        self.objects: dict = {}              # kini_private.fridges.latest_objects ((account_id, fridge_id) → dict)
        self.objects_column = True           # False = 20261215180000 마이그레이션 전
        self.clock = itertools.count()
        self.down = False
        self.calls: list[tuple] = []          # (role, txn, sql, params)
        self.txn = 0
        self.connects = 0
        for ing, q, unit, loc in lots:
            self.add_lot(ing, q, unit, loc)

    # -- 상태 ----------------------------------------------------------------
    def snapshot(self):
        return copy.deepcopy((self.items, self.events, self.photos))

    def restore(self, snap):
        self.items, self.events, self.photos = copy.deepcopy(snap)

    def now(self):
        return datetime(2026, 12, 8, 12, 0) + timedelta(seconds=next(self.clock))

    def add_lot(self, ing, q, unit="개", loc=None, acc=ACC, fridge=FRIDGE, exp=None, received=None):
        lot = {"id": _short_id("I"), "account_id": acc, "fridge_id": fridge, "ingredient_id": ing,
               "name": (self.ingredient(ing) or {}).get("name", ing), "quantity": Decimal(str(q)), "unit": unit,
               "weight_info": {"status": "unknown", "grams": None}, "expires_on": exp,
               "received_at": received or self.now(), "loc_x": (loc or (None, None))[0],
               "loc_y": (loc or (None, None))[1], "date_out": None, "out_reason": None, "user_note": None}
        self.items.append(lot)
        return lot["id"]

    def lot(self, lot_id):
        return next(x for x in self.items if x["id"] == lot_id)

    def qty(self, fridge=FRIDGE, unit="개", acc=ACC) -> dict:
        """재료별 잔량 합계 (정수면 int)."""
        out: dict = {}
        for s in self.items:
            if s["account_id"] == acc and s["fridge_id"] == fridge and s["unit"] == unit and s["date_out"] is None \
                    and s["quantity"] > 0:
                k = s["ingredient_id"] or f"name:{s['name']}"          # 재료 ID 없는 lot 은 이름으로
                out[k] = out.get(k, Decimal(0)) + s["quantity"]
        return {k: (int(v) if v == v.to_integral_value() else v) for k, v in out.items()}

    def sqls(self, role=None):
        return [c[2] for c in self.calls if role is None or c[0] == role]

    def ingredient(self, i):
        return next((x for x in self.ingredients if x["id"] == i), None)

    # -- SQL ---------------------------------------------------------------
    def execute(self, role, sql, params):
        p = tuple(str(v) if isinstance(v, uuid.UUID) else v for v in (params or ()))
        if sql == im.SQL_BY_CODE:
            key, code = p
            return [{"id": x["id"]} for x in sorted(self.ingredients, key=lambda x: x["id"])
                    if x["details"].get(key) == code][:2], 0
        if sql == im.SQL_BY_NAME:
            return [{"id": x["id"]} for x in sorted(self.ingredients, key=lambda x: x["id"]) if x["name"] == p[0]][:2], 0
        if sql == R.SQL_FRIDGE_OWNED or sql == cs.SQL_FRIDGE:
            name = self.fridges.get((p[0], p[1]))
            return ([{"name": name}] if name else []), 0
        if sql == R.SQL_LOCK_ACCOUNT:
            return ([{"id": p[0]}] if p[0] in self.accounts else []), 0
        if sql == R.SQL_LOCK_LEDGER:
            return [{"pg_advisory_xact_lock": None}], 0
        if sql == R.SQL_PRIOR_EVENT:
            acc, key = p
            return [{k: e[k] for k in ("id", "payload_hash", "event_type", "source", "status")}
                    for e in self.events if e["account_id"] == acc and e["request_key"] == key], 0
        if sql == R.SQL_INGREDIENT_NAME:
            i = self.ingredient(p[0])
            return ([{"name": i["name"]}] if i else []), 0
        if sql == R.SQL_INSERT_LOT:
            return [{"id": self._insert_lot(*p)}], 1
        if sql == R.SQL_LOTS_FOR_UPDATE:
            acc, fr, ing, unit, x, y = p
            rows = [s for s in self.items if s["account_id"] == acc and s["fridge_id"] == fr
                    and s["ingredient_id"] == ing and s["unit"] == unit and s["date_out"] is None and s["quantity"] > 0]
            rows.sort(key=lambda s: (not (s["loc_x"] == x and s["loc_y"] == y), s["expires_on"] is None,
                                     s["expires_on"] or date.max, s["received_at"] is None,
                                     s["received_at"] or datetime.max, s["id"]))
            return [{k: s[k] for k in ("id", "quantity", "unit", "loc_x", "loc_y", "expires_on")} for s in rows], 0
        if sql == R.SQL_NAMED_LOTS_FOR_UPDATE:
            acc, fr, name, unit, x, y = p
            rows = [s for s in self.items if s["account_id"] == acc and s["fridge_id"] == fr
                    and s["ingredient_id"] is None and s["name"] == name and s["unit"] == unit
                    and s["date_out"] is None and s["quantity"] > 0]
            rows.sort(key=lambda s: (not (s["loc_x"] == x and s["loc_y"] == y), s["expires_on"] is None,
                                     s["expires_on"] or date.max, s["received_at"] is None,
                                     s["received_at"] or datetime.max, s["id"]))
            return [{k: s[k] for k in ("id", "quantity", "unit", "loc_x", "loc_y", "expires_on")} for s in rows], 0
        if sql in (R.SQL_LOT_UNITS, R.SQL_NAMED_LOT_UNITS):
            acc, fr, key = p
            named = sql == R.SQL_NAMED_LOT_UNITS
            sums: dict = {}
            for s in self.items:
                hit = (s["ingredient_id"] is None and s["name"] == key) if named else s["ingredient_id"] == key
                if s["account_id"] == acc and s["fridge_id"] == fr and hit \
                        and s["date_out"] is None and s["quantity"] > 0:
                    sums[s["unit"]] = sums.get(s["unit"], Decimal(0)) + s["quantity"]
            return [{"unit": u, "quantity": q} for u, q in sorted(sums.items())], 0
        if sql == R.SQL_APPLY:
            return [{"event_id": self._apply(*p)}], 1
        if sql == R.SQL_SET_NOTE:
            note, lid, acc, fr = p
            n = 0
            for s in self.items:
                if s["id"] == lid and s["account_id"] == acc and s["fridge_id"] == fr and s["date_out"] is None:
                    _check(note is None or 1 <= len(note.strip()) <= 500, "inventory_merge_note")
                    s["user_note"] = note
                    n += 1
            return [], n
        if sql in (R.SQL_PHOTO_FOR_UPDATE, R.SQL_SET_PHOTO) and not self.photo_column:
            raise pe.UndefinedColumn('column "latest_photo" does not exist')
        if sql == R.SQL_PHOTO_FOR_UPDATE:
            key = (p[0], p[1])
            return ([{"latest_photo": copy.deepcopy(self.photos.get(key))}] if key in self.fridges else []), 0
        if sql == R.SQL_SET_PHOTO:
            data, acc, fr = p
            if (acc, fr) not in self.fridges:
                return [], 0
            photo = json.loads(data)
            _check(isinstance(photo, dict) and all(k in photo for k in R.PHOTO_KEYS), "fridges_latest_photo_shape")
            self.photos[(acc, fr)] = photo
            return [{"id": fr}], 1
        if sql in (R.SQL_OBJECTS_FOR_UPDATE, R.SQL_SET_OBJECTS) and not self.objects_column:
            raise pe.UndefinedColumn('column "latest_objects" does not exist')
        if sql == R.SQL_OBJECTS_FOR_UPDATE:
            key = (p[0], p[1])
            return ([{"latest_objects": copy.deepcopy(self.objects.get(key))}] if key in self.fridges else []), 0
        if sql == R.SQL_SET_OBJECTS:
            data, acc, fr = p
            if (acc, fr) not in self.fridges:
                return [], 0
            objs = json.loads(data)
            _check(isinstance(objs, dict) and all(k in objs for k in R.OBJECTS_KEYS)
                   and isinstance(objs["objects"], list), "fridges_latest_objects_shape")
            self.objects[(acc, fr)] = objs
            return [{"id": fr}], 1
        if sql == R.SQL_EVENTS_FOR_CAPTURE:
            acc, want = p
            cid = json.loads(want)[0]["capture_id"]
            return [copy.deepcopy({k: e[k] for k in ("id", "event_type", "source", "status", "items",
                                                       "created_at", "applied_at")})
                    for e in self.events if e["account_id"] == acc and e["source"] == "vision"
                    and any(i.get("capture_id") == cid for i in e["items"])], 0
        if sql == R.SQL_CURRENT_STOCK:
            return self._current(*p), 0
        if sql == R.SQL_STOCK_ITEMS:
            acc, fr = p
            return [{k: s[k] for k in ("id", "ingredient_id", "name", "quantity", "unit", "loc_x", "loc_y",
                                       "received_at", "expires_on", "user_note")}
                    for s in self.items if s["account_id"] == acc and s["fridge_id"] == fr
                    and s["date_out"] is None and s["quantity"] > 0], 0
        # 점검 도구 (tools/check_supabase.py)
        if sql == cs.SQL_READ_ONLY:
            return [{"transaction_read_only": "on" if role == "reader" else "off"}], 0
        if sql == cs.SQL_PROBE["kini_private.inventory_items"]:
            return [{"n": sum(s["fridge_id"] == p[0] and s["date_out"] is None and s["quantity"] > 0
                              for s in self.items)}], 0
        if sql == cs.SQL_PROBE["kini_private.inventory_events"]:
            accs = {a for a, f in self.fridges if f == p[0]}
            return [{"n": sum(e["account_id"] in accs and e["source"] == "vision" for e in self.events)}], 0
        if sql == cs.SQL_PROBE["kini_private.current_stock"]:
            accs = [a for a, f in self.fridges if f == p[0]]
            return [{"n": sum(len(self._current(a, p[0])) for a in accs)}], 0
        if sql == cs.SQL_FUNCTIONS:
            have = {"apply_inventory_event": ("p_account text, p_request uuid, p_hash text, p_type text, "
                                              "p_source text, p_cooking uuid, p_items jsonb", "text")}
            return [{"name": k, "args": a, "result": r} for k, (a, r) in have.items() if k in p[0]], 0
        if sql == cs.SQL_SOURCE_CHECK:
            return [{"def": "CHECK ((source = ANY (ARRAY['manual'::text, 'vision'::text, 'cooking'::text, "
                            "'migration'::text])))"}], 0
        if sql == cs.SQL_FRIDGE_ANY:
            return [{"n": sum(f == p[0] for _, f in self.fridges)}], 0
        raise AssertionError(f"알 수 없는 SQL: {sql[:80]}")

    # -- 쓰기 규칙 -----------------------------------------------------------
    def _insert_lot(self, acc, fr, ing, name, unit, exp, x, y):
        if (acc, fr) not in self.fridges:
            raise pe.ForeignKeyViolation('insert or update on table "inventory_items" violates foreign key '
                                         'constraint "inventory_items_account_id_fridge_id_fkey"')
        if ing is not None and self.ingredient(ing) is None:            # NULL 은 외래키 검사 안 함 (Postgres 와 같음)
            raise pe.ForeignKeyViolation('violates foreign key constraint "inventory_items_ingredient_id_fkey"')
        _check(isinstance(name, str) and 1 <= len(name.strip()) <= 160, "inventory_items_name_check")
        _check((x is None) == (y is None), "inventory_merge_loc_pair")
        _check(x is None or x in ("L", "R"), "inventory_merge_loc_x")
        _check(y is None or y in (1, 2), "inventory_merge_loc_y")
        lot = {"id": _short_id("I"), "account_id": acc, "fridge_id": fr, "ingredient_id": ing, "name": name,
               "quantity": Decimal(0), "unit": unit, "weight_info": {"status": "unknown", "grams": None},
               "expires_on": date.fromisoformat(exp) if exp else None, "received_at": self.now(),
               "loc_x": x, "loc_y": y, "date_out": None, "out_reason": None, "user_note": None}
        self.items.append(lot)
        return lot["id"]

    def _apply(self, acc, key, digest, etype, items):
        items = json.loads(json.dumps(getattr(items, "obj", items)))      # Jsonb → JSON (Decimal 이면 여기서 실패)
        key = R.stored_request_key(key)     # 실제 DB 트리거(inventory_nonce_key)처럼 'N'+base64url 로 바꿔 저장
        prior = next((e for e in self.events if e["account_id"] == acc and e["request_key"] == key), None)
        if prior is not None:
            if prior["payload_hash"] != digest:
                raise pe.InvalidParameterValue("request_key_payload_mismatch")
            if prior["status"] != "applied":
                raise pe.InvalidParameterValue("request_already_pending_or_rejected")
            return prior["id"]
        _check(re.fullmatch(r"[0-9a-f]{64}", digest or ""), "inventory_events_payload_hash_check")
        _check(etype in ("stock_in", "stock_out", "adjust", "cooking", "restore"), "inventory_events_event_type_check")
        _check(isinstance(items, list) and items, "inventory_events_items_check")
        ids, line_ids = [], []
        for v in items:
            _check(isinstance(v, dict) and isinstance(v.get("id"), str) and isinstance(v.get("inventory_item_id"), str)
                   and isinstance(v.get("delta"), (int, float)) and isinstance(v.get("unit"), str),
                   "invalid_inventory_event_item")
            uuid.UUID(v["id"])
            _check(v["id"] not in line_ids, "duplicate_inventory_event_line")
            line_ids.append(v["id"])
            _check(v["inventory_item_id"] not in ids, "duplicate_stock_in_event")
            ids.append(v["inventory_item_id"])
            stock = next((s for s in self.items if s["account_id"] == acc and s["id"] == v["inventory_item_id"]), None)
            _check(stock is not None, "event_stock_account_mismatch")
            _check(v["unit"] == stock["unit"], "event_stock_unit_mismatch")
            d = Decimal(str(v["delta"]))
            _check(etype not in ("stock_in", "restore") or d > 0, "incoming_delta_must_be_positive")
            _check(etype not in ("stock_out", "cooking") or d < 0, "outgoing_delta_must_be_negative")
            _check(isinstance(v.get("before"), (int, float)) and isinstance(v.get("after"), (int, float)),
                   "event_balance_mismatch")
            b, a = Decimal(str(v["before"])), Decimal(str(v["after"]))
            _check(b >= 0 and a >= 0 and a == b + d and stock["quantity"] == b, "event_balance_mismatch")
            stock["quantity"] = a
        ev = {"id": _short_id("E"), "account_id": acc, "request_key": key, "payload_hash": digest,
              "event_type": etype, "source": "vision", "status": "applied", "cooking_session_id": None,
              "items": items, "created_at": self.now(), "applied_at": self.now()}
        _check(ev["source"] in SOURCES, "inventory_events_source_check")
        self.events.append(ev)
        return ev["id"]

    def _current(self, acc, fr):
        groups: dict = {}
        for s in self.items:
            if s["account_id"] == acc and s["fridge_id"] == fr and s["date_out"] is None and s["quantity"] > 0:
                nm = None if s["ingredient_id"] else s["name"]          # 재료 ID 없는 lot 은 이름별로
                groups.setdefault((s["ingredient_id"], nm, s["unit"], s["loc_x"], s["loc_y"]), []).append(s)
        out = []
        for (ing, _, unit, x, y), ss in sorted(groups.items(), key=lambda kv: (kv[0][0] or "", kv[0][1] or "",
                                                                                 kv[0][2], str(kv[0][3]),
                                                                                 str(kv[0][4]))):
            i = self.ingredient(ing) or {"name": ss[0]["name"], "category": None}
            total = sum((s["quantity"] for s in ss), Decimal(0))
            notes = sorted({s["user_note"] for s in ss if s["user_note"]})
            out.append({"fridge_name": self.fridges[(acc, fr)], "ingredient_id": ing, "ingredient_name": i["name"],
                        "ingredient_category": i["category"], "unit": unit, "loc_x": x, "loc_y": y,
                        "slot": f"{x}{y}" if x else "미지정",
                        "qty": int(total) if unit == "개" and total == total.to_integral_value() else None,
                        "total_quantity": total, "lot_count": len(ss),
                        "nearest_expire": min((s["expires_on"] for s in ss if s["expires_on"]), default=None),
                        "first_in": min(s["received_at"] for s in ss), "user_notes": " / ".join(notes) or None})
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
        if self.conn.read_only and (sql in WRITE_SQL or sql == R.SQL_LOCK_ACCOUNT):
            raise pe.ReadOnlySqlTransaction("cannot execute statement in a read-only transaction")
        self._rows, self.rowcount = db.execute(self.conn.role, sql, params)
        if sql != R.SQL_SET_NOTE:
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
