"""고내 재고 DB 저장·조회 (LG_KINI kini_private 스키마, 기준: supabase/lg_kini_fridge_vision.sql).

  create_events(capture_id, added, removed)  재료·칸별 kini_private.stock_event(pending). 같은 촬영의 이벤트가 이미 있으면
                                             다시 만들지 않음 (조회와 INSERT 를 같은 트랜잭션에서)
  confirm_event(event_id)                    kini_private.confirm_stock_event — stock mismatch 는 예외 대신 '확인 필요' 결과
  reject_event(event_id)                     kini_private.reject_stock_event
  set_user_note(stock_id, note)              kini_private.fridge_stock.user_note 만 수정
  get_current_stock() / get_pending_events() / get_stock_items()   조회 (읽기 전용 연결)

이 코드가 DB 에 쓰는 것은 다음 4가지뿐 (아래 고정 SQL, 파라미터 바인딩만. 다른 SQL 은 _GuardedCursor 가 막음):
  ① kini_private.stock_event INSERT  ② kini_private.fridge_stock.user_note UPDATE
  ③ select kini_private.confirm_stock_event(%s)  ④ select kini_private.reject_stock_event(%s)
재고(fridge_stock)는 직접 INSERT·DELETE 하지 않음. DB 초기화 함수는 없음.
"""
from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import date
from typing import Callable

import config
from db.ingredient_map import READER_SQL as MAP_READER_SQL
from db.ingredient_map import IngredientMapper, Mapping
from db.pg_client import DbConfigError, identity_problems

LOC_X = ("L", "R")                 # 2×2 격자: L=왼쪽, R=오른쪽 (가운데 칸 없음)
LOC_Y = (1, 2)                     # 1=위 칸, 2=아래 칸
NOTE_MAX = 500

# ---------------------------------------------------------------------------
# 고정 SQL — 문자열 이어붙이기·f-string 으로 SQL 을 만들지 않음. 스키마까지 적음
# ---------------------------------------------------------------------------
SQL_EVENTS_FOR_CAPTURE = (
    "select event_id, ingredient_id, delta_qty, loc_x, loc_y, expire_date, source, status "
    "from kini_private.stock_event "
    "where account_id = %s and fridge_id = %s and capture_id = %s "
    "order by event_id")
SQL_INSERT_EVENTS = (
    "insert into kini_private.stock_event "
    "(account_id, fridge_id, capture_id, ingredient_id, delta_qty, loc_x, loc_y, expire_date, source) "
    "select %s::uuid, %s::uuid, %s::text, t.ingredient_id, t.delta_qty, t.loc_x, t.loc_y, t.expire_date, %s::text "
    "from unnest(%s::text[], %s::smallint[], %s::text[], %s::smallint[], %s::date[]) "
    "with ordinality as t(ingredient_id, delta_qty, loc_x, loc_y, expire_date, ord) "
    "order by t.ord "
    "returning event_id, ingredient_id, delta_qty, loc_x, loc_y, expire_date, source, status")
SQL_EVENT_OWNED = (
    "select status from kini_private.stock_event "
    "where event_id = %s and account_id = %s and fridge_id = %s")
SQL_CONFIRM = "select kini_private.confirm_stock_event(%s)"
SQL_REJECT = "select kini_private.reject_stock_event(%s)"
SQL_SET_NOTE = ("update kini_private.fridge_stock set user_note = %s "
                "where stock_id = %s and fridge_id = %s and date_out is null")
SQL_CURRENT_STOCK = (
    "select fridge_name, ingredient_id, ingredient_name, ingredient_category, unit, loc_x, loc_y, slot, "
    "qty, nearest_expire, first_in, user_notes "
    "from kini_private.current_stock "
    "where account_id = %s and fridge_id = %s "
    "order by ingredient_id, slot")
SQL_PENDING_EVENTS = (
    "select event_id, capture_id, ingredient_id, delta_qty, loc_x, loc_y, expire_date, source, status, created_at "
    "from kini_private.stock_event "
    "where account_id = %s and fridge_id = %s and status = 'pending' "
    "order by event_id")
SQL_STOCK_ITEMS = (
    "select stock_id, ingredient_id, loc_x, loc_y, date_in, expire_date, user_note "
    "from kini_private.fridge_stock "
    "where account_id = %s and fridge_id = %s and date_out is null "
    "order by date_in, stock_id")

# 연결별로 실행할 수 있는 SQL (이 밖의 SQL 은 실행 전에 거부)
WRITER_SQL = frozenset({SQL_EVENTS_FOR_CAPTURE, SQL_INSERT_EVENTS, SQL_EVENT_OWNED,
                        SQL_CONFIRM, SQL_REJECT, SQL_SET_NOTE})
READER_SQL = frozenset({SQL_EVENTS_FOR_CAPTURE, SQL_CURRENT_STOCK, SQL_PENDING_EVENTS, SQL_STOCK_ITEMS}) | MAP_READER_SQL


# ---------------------------------------------------------------------------
# 오류 분류
# ---------------------------------------------------------------------------
class DbError(RuntimeError):
    """DB 요청 실패.
    kind: network / mismatch / not_pending / not_found / missing_schema / missing_item / invalid /
          permission / config / other
    retryable=True  → 네트워크 문제. 대기열에 두고 다시 보냄
    blocks_queue    → 설정·권한·스키마 문제. 고칠 때까지 대기열에 두고 다시 보냄 (작업을 버리지 않음)
    그 밖           → 다시 보내도 같음. 작업을 건너뜀"""

    def __init__(self, kind: str, message: str):
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.message = message

    @property
    def retryable(self) -> bool:
        return self.kind == "network"

    @property
    def blocks_queue(self) -> bool:
        return self.kind in ("permission", "missing_schema", "config")


_SCHEMA_HINT = "supabase/lg_kini_fridge_vision.sql 이 LG_KINI 에 적용돼 있는지 확인"


def scrub(text: str) -> str:
    """예외 메시지에서 비밀값 제거: 패스워드·연결 문자열·사용자 이름. 첫 줄만, 300자까지."""
    s = str(text or "").strip().splitlines()[0] if str(text or "").strip() else ""
    pw = getattr(config, "DB_PASSWORD", "")
    if pw:
        s = s.replace(pw, "***")
    user = getattr(config, "DB_USER", "")
    if user:
        s = s.replace(user, "<user>")
    s = re.sub(r"postgres(?:ql)?://\S+", "<연결 문자열>", s)
    s = re.sub(r"password\s*=\s*\S+", "password=***", s, flags=re.I)
    return s[:300]


def classify(exc: Exception) -> DbError:
    """psycopg 예외 → DbError. 메시지에 패스워드·연결 문자열이 들어가지 않음."""
    if isinstance(exc, DbError):
        return exc
    if isinstance(exc, DbConfigError):
        return DbError("config", scrub(str(exc)))
    try:
        import psycopg
        from psycopg import errors as pe
    except ImportError:                                   # psycopg 가 없는 환경
        psycopg = pe = None
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag is not None else None
    msg = scrub(primary or str(exc) or type(exc).__name__)
    low = msg.lower()
    name = type(exc).__name__
    if pe is not None:
        if isinstance(exc, pe.RaiseException):            # 함수가 raise exception
            if "stock mismatch" in low:
                return DbError("mismatch", msg)
            if "is already" in low or "is not pending" in low:
                return DbError("not_pending", msg)
            if "not found" in low:
                return DbError("not_found", msg)
            return DbError("other", msg)
        if isinstance(exc, (pe.UndefinedTable, pe.UndefinedFunction, pe.UndefinedColumn, pe.InvalidSchemaName)):
            return DbError("missing_schema", f"{msg} — {_SCHEMA_HINT}")
        if isinstance(exc, pe.ForeignKeyViolation):
            return DbError("missing_item", f"재료 ID 또는 냉장고 ID 가 DB 에 없음 ({msg})")
        if isinstance(exc, (pe.CheckViolation, pe.NotNullViolation)):
            return DbError("invalid", f"DB 규칙 위반 (예: C 칸, 빈 특이사항) — {msg}")
        if isinstance(exc, (pe.InsufficientPrivilege, pe.InvalidAuthorizationSpecification, pe.InvalidPassword,
                            pe.ReadOnlySqlTransaction)):
            return DbError("permission", msg)
        if isinstance(exc, psycopg.DataError):           # uuid·날짜 형식 등
            return DbError("invalid", msg)
    if any(t in low for t in ("password authentication failed", "authentication failed",
                              "tenant or user not found", "no pg_hba.conf entry", "permission denied")):
        return DbError("permission", f"인증·권한 실패 — .env 의 DB_USER·DB_PASSWORD 확인 ({msg})")
    if (pe is not None and isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError))) \
            or isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return DbError("network", f"{name}: {msg}")
    return DbError("other", f"{name}: {msg}")


class _GuardedCursor:
    """허용된 고정 SQL 만 실행하는 커서 (그 밖의 SQL 은 DB 에 보내기 전에 거부)."""

    def __init__(self, cur, allowed: frozenset) -> None:
        self._cur, self._allowed = cur, allowed

    def execute(self, sql, params=None):
        if sql not in self._allowed:
            raise DbError("invalid", "허용되지 않은 SQL — 코드 오류 (실행하지 않음)")
        return self._cur.execute(sql, params)

    def fetchall(self):
        return self._cur.fetchall()

    def fetchone(self):
        return self._cur.fetchone()

    @property
    def rowcount(self):
        return self._cur.rowcount


# ---------------------------------------------------------------------------
# 결과 → 이벤트
# ---------------------------------------------------------------------------
def split_loc(loc, warn: Callable[[str], None] | None = None):
    """'R,1' → ('R', 1). L/R × 1/2 만 인정, 그 외는 (None, None) (위치 없이 저장).
    'C'(가운데)는 새 구조에 없으므로 None + 경고."""
    if not loc or "," not in str(loc):
        return None, None
    x, y = (p.strip() for p in str(loc).split(",", 1))
    try:
        y = int(y)
    except ValueError:
        return None, None
    if x == "C":
        if warn:
            warn(f"DB: 위치 '{loc}' — 가운데(C) 칸은 없음 (2×2: L/R × 1/2) → 위치 없이 저장")
        return None, None
    return (x, y) if x in LOC_X and y in LOC_Y else (None, None)


def _expire(value, warn=None):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        if warn:
            warn(f"DB: 소비기한 형식이 아님 '{value}' → 소비기한 없이 저장")
        return None


def events_from_changes(capture_id, added, removed, *, account_id, fridge_id,
                        resolve: Callable[[str, str | None], Mapping], source: str = "vision",
                        exclude=None, warn: Callable[[str], None] | None = None):
    """추가·제거 → kini_private.stock_event 행. 같은 재료·같은 칸(·같은 소비기한)은 1행으로 묶음.
    resolve(item_id, 표시 이름) → Mapping (db.ingredient_map).
    돌려주는 값: (행, 뺀 라벨, 매핑 실패 [{item_id, name, quantity, reason}])."""
    exclude = config.SUPABASE_EXCLUDE_LABELS if exclude is None else exclude
    groups: Counter = Counter()
    skipped, unmapped = [], {}
    for entries, sign in ((added or [], 1), (removed or [], -1)):
        for e in entries:
            k, n = e["item_id"], int(e["quantity"])
            if n <= 0:
                continue
            if k in exclude:
                skipped.append(k)
                continue
            m = resolve(k, e.get("name"))
            if not m.ok:
                u = unmapped.setdefault(k, {"item_id": k, "name": m.name or e.get("name") or k,
                                            "quantity": 0, "reason": m.how})
                u["quantity"] += n
                continue
            exp = _expire(e.get("expire_date"), warn) if sign > 0 else None
            locs = list(e.get("locations") or [])[:n]
            for loc in locs:
                groups[(m.ingredient_id, sign, *split_loc(loc, warn), exp)] += 1
            if len(locs) < n:
                groups[(m.ingredient_id, sign, None, None, exp)] += n - len(locs)
    rows = [{"account_id": account_id, "fridge_id": fridge_id, "capture_id": capture_id, "ingredient_id": ing,
             "delta_qty": sign * cnt, "loc_x": x, "loc_y": y, "expire_date": exp, "source": source}
            for (ing, sign, x, y, exp), cnt in groups.items()]
    return rows, skipped, list(unmapped.values())


def _fmt(rows) -> str:
    return ", ".join(f"{r['ingredient_id']} {r['delta_qty']:+d}"
                     + (f" @{r['loc_x']}{r['loc_y']}" if r.get("loc_x") else "") for r in rows)


# ---------------------------------------------------------------------------
# 저장소
# ---------------------------------------------------------------------------
class Repository:
    def __init__(self, clients, log: Callable[[str], None] = print,
                 account_id: str | None = None, fridge_id: str | None = None) -> None:
        """clients: db.pg_client.Clients (reader·writer). 테스트에서는 가짜 연결."""
        self.clients = clients
        self.log = log
        self.account_id = config.SUPABASE_ACCOUNT_ID if account_id is None else account_id
        self.fridge_id = config.SUPABASE_FRIDGE_ID if fridge_id is None else fridge_id
        self.mapper = IngredientMapper(self._read, log)

    # -- 내부 ----------------------------------------------------------------
    def _ids(self) -> tuple[uuid.UUID, uuid.UUID]:
        problems = identity_problems(self.account_id, self.fridge_id)
        if problems:
            raise DbError("config", "가구·냉장고 ID 설정 오류 (.env): " + ", ".join(problems))
        return uuid.UUID(str(self.account_id)), uuid.UUID(str(self.fridge_id))

    def _run(self, role: str, fn):
        """fn(cursor) 를 트랜잭션 1개에서 실행. 실패하면 롤백(연결은 계속 씀), 연결 오류면 연결을 버리고 다음에 다시 연결."""
        allowed = WRITER_SQL if role == "writer" else READER_SQL
        try:
            from psycopg.rows import dict_row
        except ImportError:
            dict_row = None
        try:
            conn = self.clients.get(role)
            with conn.transaction():
                cur = conn.cursor(row_factory=dict_row) if dict_row else conn.cursor()
                try:
                    return fn(_GuardedCursor(cur, allowed))
                finally:
                    cur.close()
        except DbError:
            raise
        except Exception as e:                       # noqa: BLE001 — 모든 예외를 분류해서 다시 던짐
            err = classify(e)
            if err.kind == "network":
                self.clients.discard(role)
            raise err from None

    def _read(self, fn):
        return self._run("reader", fn)

    def _write(self, fn):
        return self._run("writer", fn)

    def resolve(self, item_id: str, name: str | None = None) -> Mapping:
        return self.mapper.resolve(item_id, name)

    # -- 쓰기 ----------------------------------------------------------------
    def create_events(self, capture_id: str | None, added, removed, source: str = "vision",
                      names: dict | None = None) -> tuple[list[dict], list[dict]]:
        """재료·칸별 stock_event(pending). 같은 capture_id(+ 같은 냉장고)의 이벤트가 이미 있으면 새로 만들지 않고 그것을 돌려줌.
        unknown 등(SUPABASE_EXCLUDE_LABELS)·재료 목록에 없는 품목은 넣지 않음.
        돌려주는 값: (이벤트 목록, 매핑 실패 목록)."""
        acc, fr = self._ids()
        names = {**(names or {}), **{e["item_id"]: e["name"] for e in list(added or []) + list(removed or [])
                                     if e.get("name")}}
        added = [{**e, "name": names.get(e["item_id"])} for e in added or []]
        removed = [{**e, "name": names.get(e["item_id"])} for e in removed or []]
        rows, skipped, unmapped = events_from_changes(capture_id, added, removed, account_id=acc, fridge_id=fr,
                                                      resolve=self.resolve, source=source, warn=self.log)
        if skipped:
            self.log(f"DB: 이름이 정해지지 않은 물체는 저장하지 않음 {sorted(set(skipped))}")
        if unmapped:
            self.log("DB: 재료 목록에 없음 → 저장하지 않음 — "
                     + ", ".join(f"{u['name']}({u['item_id']}) {u['quantity']}개" for u in unmapped))

        def tx(cur):
            if capture_id is not None:
                cur.execute(SQL_EVENTS_FOR_CAPTURE, (acc, fr, capture_id))
                existing = cur.fetchall()
                if existing:
                    return existing, True
            if not rows:
                return [], False
            cur.execute(SQL_INSERT_EVENTS, (
                acc, fr, capture_id, source,
                [r["ingredient_id"] for r in rows], [r["delta_qty"] for r in rows],
                [r["loc_x"] for r in rows], [r["loc_y"] for r in rows], [r["expire_date"] for r in rows]))
            return sorted(cur.fetchall(), key=lambda r: r["event_id"]), False

        if capture_id is None and not rows:
            return [], unmapped
        events, existed = self._write(tx)
        if events and not existed:
            self.log(f"DB: 변경 후보 저장 (pending) — {_fmt(events)}")
        return [dict(e) for e in events], unmapped

    def _decide(self, sql: str, event_id: int):
        acc, fr = self._ids()

        def tx(cur):
            cur.execute(SQL_EVENT_OWNED, (int(event_id), acc, fr))
            if cur.fetchone() is None:
                return False, None
            cur.execute(sql, (int(event_id),))
            row = cur.fetchone()
            return True, (next(iter(row.values())) if isinstance(row, dict) else row[0]) if row else None
        return self._write(tx)

    def confirm_event(self, event_id: int) -> dict:
        """재고 반영. 돌려주는 값: {"ok", "event_id", "moved"} 또는 확인 필요 {"ok": False, "needs_confirmation": True, "reason"}.
        이미 처리된 이벤트는 {"ok": True, "already": True} (재전송해도 두 번 반영되지 않음)."""
        try:
            found, moved = self._decide(SQL_CONFIRM, event_id)
        except DbError as e:
            if e.kind == "mismatch":
                return {"ok": False, "event_id": event_id, "needs_confirmation": True, "reason": e.message}
            if e.kind == "not_pending":
                return {"ok": True, "event_id": event_id, "already": True, "reason": e.message}
            raise
        if not found:
            return {"ok": False, "event_id": event_id, "not_found": True, "reason": "이 냉장고의 이벤트가 아니거나 없음"}
        return {"ok": True, "event_id": event_id, "moved": moved}

    def reject_event(self, event_id: int) -> dict:
        try:
            found, _ = self._decide(SQL_REJECT, event_id)
        except DbError as e:
            if e.kind == "not_pending":
                return {"ok": True, "event_id": event_id, "already": True, "reason": e.message}
            raise
        if not found:
            return {"ok": False, "event_id": event_id, "not_found": True, "reason": "이 냉장고의 이벤트가 아니거나 없음"}
        return {"ok": True, "event_id": event_id}

    def set_user_note(self, stock_id: int, note: str | None) -> bool:
        """냉장고 안 재료 1개(stock_id)의 특이사항. 빈 문자열·공백만이면 None(지움), 500자 넘으면 거부.
        돌려주는 값: 바뀌었으면 True (이 냉장고에 없거나 이미 꺼낸 재료면 False)."""
        try:
            sid = int(stock_id)
        except (TypeError, ValueError):
            raise DbError("invalid", "stock_id 는 숫자여야 함") from None
        note = None if note is None else str(note).strip()
        if not note:
            note = None
        elif len(note) > NOTE_MAX:
            raise DbError("invalid", f"특이사항은 {NOTE_MAX}자 이하 (지금 {len(note)}자)")
        _, fr = self._ids()

        def tx(cur):
            cur.execute(SQL_SET_NOTE, (note, sid, fr))
            return cur.rowcount
        changed = self._write(tx) == 1
        self.log(f"DB: 특이사항 {'저장' if changed else '대상 없음(이 냉장고에 없거나 이미 꺼냄)'} — stock_id {sid}")
        return changed

    # -- 읽기 (읽기 전용 연결) ------------------------------------------------
    def _select(self, sql: str, params) -> list[dict]:
        def tx(cur):
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]
        return self._read(tx)

    def get_events(self, capture_id: str) -> list[dict]:
        acc, fr = self._ids()
        return self._select(SQL_EVENTS_FOR_CAPTURE, (acc, fr, capture_id))

    def get_current_stock(self) -> list[dict]:
        """냉장고·재료·칸별 1행 (재고 0 인 재료는 없음): ingredient_id, ingredient_name, unit, slot, qty, nearest_expire, user_notes …"""
        return self._select(SQL_CURRENT_STOCK, self._ids())

    def get_pending_events(self) -> list[dict]:
        return self._select(SQL_PENDING_EVENTS, self._ids())

    def get_stock_items(self) -> list[dict]:
        """냉장고 안 재료 1개 = 1행 (stock_id 로 특이사항 수정)."""
        return self._select(SQL_STOCK_ITEMS, self._ids())

    # -- 묶음 --------------------------------------------------------------
    def decide_capture(self, capture_id: str, decision: str) -> list[dict]:
        """그 촬영의 pending 이벤트를 모두 확인(confirm)·거절(reject). 이벤트별 결과 목록."""
        out = []
        for ev in self.get_events(capture_id):
            if ev["status"] != "pending":
                continue
            res = self.confirm_event(ev["event_id"]) if decision == "confirm" else self.reject_event(ev["event_id"])
            res.update(ingredient_id=ev["ingredient_id"], delta_qty=ev["delta_qty"])
            label = f"{ev['ingredient_id']} {ev['delta_qty']:+d}"
            if decision == "confirm" and not res["ok"]:
                self.log(f"DB: {label} 반영 안 됨 → 확인 필요 (pending 유지): {res['reason']}")
            elif not res.get("already"):
                self.log(f"DB: {label} → " + (f"재고 반영 ({res.get('moved')}개)" if decision == "confirm" else "거절"))
            out.append(res)
        return out
