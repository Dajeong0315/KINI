"""고내 재고 DB 저장·조회 — LG_KINI kini_private 재고 원장 (inventory_items + inventory_events).

  plan(capture_id, added, removed)        인식 결과 → 재료·칸별 변경 후보 (읽기만. DB 에 쓰지 않음)
  apply_capture(capture_id, added, removed)  확인(반영)된 결과만 원장에 넣음. 후보 1건 = 트랜잭션 1개:
      입고  : 같은 요청 키가 있는지 확인 → 새 lot('개', 수량 0) INSERT → apply_inventory_event(stock_in, vision)
      출고  : 같은 냉장고의 '개' lot 을 잠그고(같은 칸 → 소비기한 빠른 것 → 먼저 들어온 것) 잔량 확인
              → apply_inventory_event(stock_out, vision, lot 별 before/delta/after)
      잔량은 DB 트리거(validate_private_row)가 바꿈. 이 코드는 inventory_items.quantity 를 직접 고치지 않음
      재고 부족·g 단위만 있음·요청 키 충돌 → 아무것도 쓰지 않고(롤백) '확인 필요' 결과
  set_user_note(lot_id, note)             kini_private.inventory_items.user_note 만 수정
  set_latest_photo(photo)                 kini_private.fridges.latest_photo 만 수정 (원격 보기용 최근 내부 사진 위치)
  get_current_stock() / get_stock_items() / get_events(capture_id)   조회 (읽기 전용 연결)

이 코드가 DB 에 쓰는 것은 다음 4가지뿐 (아래 고정 SQL, 파라미터 바인딩만. 다른 SQL 은 _GuardedCursor 가 막음):
  ① kini_private.inventory_items INSERT — 입고 lot(수량 0). 같은 트랜잭션에서 ②가 수량을 넣음
  ② select kini_private.apply_inventory_event(...) — source='vision', 확정(applied) 이벤트만
  ③ kini_private.inventory_items.user_note UPDATE
  ④ kini_private.fridges.latest_photo UPDATE — 이 가구·이 냉장고 행만, 더 최근 촬영일 때만
재료 목록(public.ingredients)에 없는 품목은 저장하지 않음. 예외: 사용자가 Unknown 에 직접 입력한 이름(user_* 품목,
config.SUPABASE_SAVE_USER_NAMED_ITEMS) 은 ingredient_id 없이(NULL) name = 입력한 이름인 lot 으로 저장하고,
출고도 같은 이름·ingredient_id 없는 lot 에서 뺌. public.ingredients 에는 쓰지 않음.
pending 이벤트·UPDATE·DELETE 로 원장을 고치지 않음. 거절된 후보는 DB 에 남기지 않음.
기준: docs/02_기술문서/90_Vision_모듈_참조.md 6장 (Vision 재고 연동 계약 TBL-VISION-HANDOFF-001)
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from datetime import date
from decimal import Decimal
from typing import Callable

import config
from db.ingredient_map import READER_SQL as MAP_READER_SQL
from db.ingredient_map import NOT_FOUND, IngredientMapper, Mapping
from db.pg_client import DbConfigError, identity_problems
from db.storage_sql import storage_sql, short_inventory
from db.request_nonce import prior_event_key, capture_wire, capture_forms, stored_capture

LOC_X = ("L", "R")                 # 2×2 격자: L=왼쪽, R=오른쪽 (가운데 칸 없음)
LOC_Y = (1, 2)                     # 층 번호: 1=1층(아래), 2=2층(위)
NOTE_MAX = 500
NAME_MAX = 160                     # inventory_items.name CHECK (1~160자)
SOURCE = "vision"                  # DB 의 source 값 (HTTP 의 'yolo' 가 아님)
STOCK_IN, STOCK_OUT = "stock_in", "stock_out"
# 요청 키(UUIDv5) — kini_result_bridge 와 같은 고정 namespace. 입력은 이 경로 전용 버전 접두어로 구분
EVENT_NAMESPACE = uuid.UUID("6f1c7f0e-3a51-4d4e-9b1e-0b6a4b1f7c21")
KEY_VERSION = "vision-ledger-v1"

# ---------------------------------------------------------------------------
# 고정 SQL — 문자열 이어붙이기·f-string 으로 SQL 을 만들지 않음. 스키마까지 적음
# ---------------------------------------------------------------------------
SQL_FRIDGE_OWNED = (
    "select name, pg_typeof((select request_key from kini_private.inventory_events where false))::text "
    "as event_request_key_type from kini_private.fridges where account_id = %s and id = %s")
SQL_RESOLVE_FRIDGE = ("select id, wire_id from kini_private.fridges where account_id = %s "
                      "and (id = %s or wire_id::text = %s)")
# 앱(app/services/lg_kini_cooking.lock_account)과 같은 잠금 순서: 가구 행 → 가구 advisory lock
SQL_LOCK_ACCOUNT = "select id from kini_private.accounts where id = %s for update"
SQL_LOCK_LEDGER = "select pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s::text, 81202))"
SQL_PRIOR_EVENT = (
    "select id, payload_hash, event_type, source, status from kini_private.inventory_events "
    "where account_id = %s and request_key = %s")
SQL_INGREDIENT_NAME = "select name from public.ingredients where id = %s"
SQL_INSERT_LOT = (
    "insert into kini_private.inventory_items "
    "(account_id, fridge_id, ingredient_id, name, quantity, unit, expires_on, received_at, loc_x, loc_y) "
    "values (%s, %s, %s, %s, 0, %s, %s::date, now(), %s, %s) returning id")
SQL_LOTS_FOR_UPDATE = (
    "select id, quantity, unit, loc_x, loc_y, expires_on from kini_private.inventory_items "
    "where account_id = %s and fridge_id = %s and ingredient_id = %s and unit = %s "
    "and date_out is null and quantity > 0 "
    "order by (loc_x is not distinct from %s and loc_y is not distinct from %s) desc, "
    "expires_on asc nulls last, received_at asc nulls last, id "
    "for update")
# 재료 목록에 없는 사용자 입력 이름의 lot (ingredient_id 없음, 이름으로 찾음)
SQL_NAMED_LOTS_FOR_UPDATE = (
    "select id, quantity, unit, loc_x, loc_y, expires_on from kini_private.inventory_items "
    "where account_id = %s and fridge_id = %s and ingredient_id is null and name = %s and unit = %s "
    "and date_out is null and quantity > 0 "
    "order by (loc_x is not distinct from %s and loc_y is not distinct from %s) desc, "
    "expires_on asc nulls last, received_at asc nulls last, id "
    "for update")
SQL_NAMED_LOT_UNITS = (
    "select unit, sum(quantity) as quantity from kini_private.inventory_items "
    "where account_id = %s and fridge_id = %s and ingredient_id is null and name = %s "
    "and date_out is null and quantity > 0 "
    "group by unit order by unit")
SQL_LOT_UNITS = (
    "select unit, sum(quantity) as quantity from kini_private.inventory_items "
    "where account_id = %s and fridge_id = %s and ingredient_id = %s and date_out is null and quantity > 0 "
    "group by unit order by unit")
# 2026-12-14 LG_KINI(compact_v2): 같은 이름 함수가 (text 가구, …)·(uuid 가구, …) 두 개 → 가구 문자열 ID 판을 명시.
#   반환값은 원장 이벤트 짧은 ID(text, 'E000123')
SQL_APPLY = (
    "select kini_private.apply_inventory_event("
    "%s::text, %s::uuid, %s::text, %s::text, 'vision'::text, null::uuid, %s::jsonb) as event_id")
SQL_SET_NOTE = ("update kini_private.inventory_items set user_note = %s "
                "where id = %s and account_id = %s and fridge_id = %s and date_out is null")
# 원격 보기용 '최근 문 닫힘 이후 내부 사진' (kini_private.fridges.latest_photo, 2026-12-10 마이그레이션)
SQL_PHOTO_FOR_UPDATE = ("select latest_photo, pg_typeof((select request_key from kini_private.inventory_events where false))::text "
                        "as event_request_key_type from kini_private.fridges "
                        "where account_id = %s and id = %s for update")
SQL_SET_PHOTO = ("update kini_private.fridges set latest_photo = %s::jsonb "
                 "where account_id = %s and id = %s returning id")
# 냉장고 디스플레이용 '최근 문 닫힘 촬영의 객체 crop 목록' (kini_private.fridges.latest_objects, 2026-12-15 마이그레이션)
SQL_OBJECTS_FOR_UPDATE = ("select latest_objects from kini_private.fridges "
                          "where account_id = %s and id = %s for update")
SQL_SET_OBJECTS = ("update kini_private.fridges set latest_objects = %s::jsonb "
                   "where account_id = %s and id = %s returning id")
SQL_EVENTS_FOR_CAPTURE = (
    "select id, event_type, source, status, items, created_at, applied_at from kini_private.inventory_events "
    "where account_id = %s and source = 'vision' and (items @> %s::jsonb or items @> %s::jsonb) "
    "order by created_at, id")
# 2026-12-14 LG_KINI: 뷰의 qty 는 모든 단위의 합계(numeric)로 바뀌고 '개' 정수는 count_qty 로 옮겨짐 → 예전 의미대로 qty 로 읽음
SQL_CURRENT_STOCK = (
    "select fridge_name, ingredient_id, ingredient_name, ingredient_category, unit, loc_x, loc_y, slot, "
    "count_qty as qty, total_quantity, lot_count, nearest_expire, first_in, user_notes "
    "from kini_private.current_stock "
    "where account_id = %s and fridge_id = %s "
    "order by ingredient_id, unit, slot")
SQL_STOCK_ITEMS = (
    "select id, ingredient_id, name, quantity, unit, loc_x, loc_y, received_at, expires_on, user_note "
    "from kini_private.inventory_items "
    "where account_id = %s and fridge_id = %s and date_out is null and quantity > 0 "
    "order by received_at nulls last, id")

# 연결별로 실행할 수 있는 SQL (이 밖의 SQL 은 실행 전에 거부)
WRITER_SQL = frozenset({SQL_FRIDGE_OWNED, SQL_LOCK_ACCOUNT, SQL_LOCK_LEDGER, SQL_PRIOR_EVENT, SQL_INGREDIENT_NAME,
                        SQL_INSERT_LOT, SQL_LOTS_FOR_UPDATE, SQL_LOT_UNITS, SQL_NAMED_LOTS_FOR_UPDATE,
                        SQL_NAMED_LOT_UNITS, SQL_APPLY, SQL_SET_NOTE, SQL_PHOTO_FOR_UPDATE, SQL_SET_PHOTO,
                        SQL_OBJECTS_FOR_UPDATE, SQL_SET_OBJECTS})
READER_SQL = frozenset({SQL_EVENTS_FOR_CAPTURE, SQL_CURRENT_STOCK, SQL_STOCK_ITEMS, SQL_RESOLVE_FRIDGE}) | MAP_READER_SQL
WRITE_SQL = frozenset({SQL_INSERT_LOT, SQL_APPLY, SQL_SET_NOTE, SQL_SET_PHOTO, SQL_SET_OBJECTS})  # 실제로 DB 를 바꾸는 SQL
PHOTO_KEYS = ("bucket", "path", "capture_id", "captured_at")       # latest_photo jsonb 의 키 (마이그레이션 CHECK 와 같음)
OBJECTS_KEYS = ("bucket", "capture_id", "captured_at", "objects")  # latest_objects jsonb 의 필수 키 (마이그레이션 CHECK 와 같음)


# ---------------------------------------------------------------------------
# 오류 분류
# ---------------------------------------------------------------------------
class DbError(RuntimeError):
    """DB 요청 실패.
    kind: network / mismatch / conflict / missing_schema / missing_item / invalid / permission / config / other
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


_SCHEMA_HINT = ("LG_KINI 의 kini_private.inventory_items·inventory_events·apply_inventory_event 구조 확인 "
                "(docs/02_기술문서/90_Vision_모듈_참조.md 6장)")
# DB 검증 트리거(assert_json)·원장 함수 메시지 → 종류
_BALANCE = ("event_balance_mismatch",)
_CONFLICT = ("request_key_payload_mismatch", "request_already_pending_or_rejected")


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
        if any(k in low for k in _CONFLICT) or isinstance(exc, pe.UniqueViolation):
            return DbError("conflict", f"같은 요청 키로 다른 내용·상태의 이벤트가 이미 있음 ({msg})")
        if isinstance(exc, pe.ObjectNotInPrerequisiteState):        # 예전 stock_event 함수·테이블 (retired)
            return DbError("missing_schema", f"{msg} — {_SCHEMA_HINT}")
        if isinstance(exc, (pe.UndefinedTable, pe.UndefinedFunction, pe.UndefinedColumn, pe.InvalidSchemaName)):
            return DbError("missing_schema", f"{msg} — {_SCHEMA_HINT}")
        if isinstance(exc, pe.ForeignKeyViolation):
            return DbError("missing_item", f"재료 ID 또는 냉장고 ID 가 DB 에 없음 ({msg})")
        if isinstance(exc, pe.CheckViolation) and any(k in low for k in _BALANCE):
            return DbError("mismatch", f"lot 잔량이 바뀌어 반영하지 않음 ({msg})")
        if isinstance(exc, (pe.CheckViolation, pe.NotNullViolation)):
            return DbError("invalid", f"DB 규칙 위반 (예: 칸·단위·부호·특이사항) — {msg}")
        if isinstance(exc, (pe.InsufficientPrivilege, pe.InvalidAuthorizationSpecification, pe.InvalidPassword,
                            pe.ReadOnlySqlTransaction)):
            return DbError("permission", msg)
        if isinstance(exc, pe.RaiseException):
            return DbError("other", msg)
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
        return self._cur.execute(storage_sql(sql), params)

    def fetchall(self):
        return self._cur.fetchall()

    def fetchone(self):
        return self._cur.fetchone()

    @property
    def rowcount(self):
        return self._cur.rowcount


# ---------------------------------------------------------------------------
# 결과 → 변경 후보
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


def user_named(item_id: str, display_name: str | None = None) -> str | None:
    """사용자가 Unknown 물체에 직접 입력한 이름 (재료 목록에 없을 때 이 이름으로 저장). 대상이 아니면 None.
    대상: config.ITEMS 의 user 품목(user_*) — OCR 포장 이름(package)·기본 품목은 아님."""
    if not config.SUPABASE_SAVE_USER_NAMED_ITEMS:
        return None
    v = config.ITEMS.get(item_id)
    if v is None:
        if not str(item_id).startswith("user_"):
            return None
        v = {}
    elif not v.get("user") or v.get("package"):
        return None
    name = " ".join(str(v.get("name") or display_name or "").split())[:NAME_MAX].strip()
    return name or None


def what(change: dict) -> str:
    """로그·알림용 이름: 재료 ID, 없으면 사용자 입력 이름."""
    return change.get("ingredient_id") or f"이름:{change.get('name')}"


def changes_from_result(capture_id, added, removed, *, resolve: Callable[[str, str | None], Mapping],
                        exclude=None, warn: Callable[[str], None] | None = None):
    """추가·제거 → 변경 후보. 같은 재료·같은 칸(·같은 소비기한)은 1건으로 묶음. 입고 먼저, 그다음 출고.
    resolve(item_id, 표시 이름) → Mapping (db.ingredient_map).
    재료 목록에 없는 사용자 입력 이름(user_named)은 ingredient_id None + name 으로 후보가 됨.
    돌려주는 값: (후보 [{capture_id, action, ingredient_id, (name), quantity, loc_x, loc_y, expires_on, labels}],
                 뺀 라벨, 매핑 실패 [{item_id, name, quantity, reason}])."""
    exclude = config.SUPABASE_EXCLUDE_LABELS if exclude is None else exclude
    groups: Counter = Counter()
    labels: dict[tuple, set] = {}
    skipped, unmapped = [], {}
    for entries, action in ((added or [], STOCK_IN), (removed or [], STOCK_OUT)):
        for e in entries:
            k, n = e["item_id"], int(e["quantity"])
            if n <= 0:
                continue
            if k in exclude:
                skipped.append(k)
                continue
            m = resolve(k, e.get("name"))
            custom = None
            if not m.ok:
                custom = user_named(k, m.name or e.get("name")) if m.how == NOT_FOUND else None
                if custom is None:
                    u = unmapped.setdefault(k, {"item_id": k, "name": m.name or e.get("name") or k,
                                                "quantity": 0, "reason": m.how})
                    u["quantity"] += n
                    continue
            exp = _expire(e.get("expire_date"), warn) if action == STOCK_IN else None
            locs = list(e.get("locations") or [])[:n]
            keys = [(action, m.ingredient_id, custom, *split_loc(loc, warn), exp) for loc in locs]
            keys += [(action, m.ingredient_id, custom, None, None, exp)] * (n - len(locs))
            for key in keys:
                groups[key] += 1
                labels.setdefault(key, set()).add(k)
    order = sorted(groups, key=lambda g: (g[0] != STOCK_IN, g[1] or "", g[2] or "", g[3] or "", g[4] or 0,
                                          g[5] or ""))
    changes = [{"capture_id": capture_id, "action": a, "ingredient_id": ing, **({"name": nm} if nm else {}),
                "quantity": groups[g], "loc_x": x, "loc_y": y, "expires_on": exp, "labels": sorted(labels[g])}
               for g in order for (a, ing, nm, x, y, exp) in (g,)]
    return changes, skipped, list(unmapped.values())


def request_key(change: dict) -> uuid.UUID:
    """같은 촬영의 같은 변경 → 언제 다시 보내도 같은 키 (재시도·재전송에 새 UUID 를 만들지 않음)."""
    slot = f"{change['loc_x']}{change['loc_y']}" if change.get("loc_x") else "-"
    return uuid.uuid5(EVENT_NAMESPACE, "|".join((KEY_VERSION, str(change["capture_id"]), change["action"],
                                                 _ident(change), slot, change.get("expires_on") or "-")))


def _ident(change: dict) -> str:
    """요청 키용 품목 구분: 재료 ID (재료 목록에 없는 사용자 입력 이름이면 'name:이름')."""
    if change.get("ingredient_id"):
        return change["ingredient_id"]
    if not change.get("name"):
        raise DbError("invalid", "재료 ID 도 이름도 없는 변경은 원장에 넣지 않음")
    return "name:" + change["name"]


def payload_hash(change: dict, fridge_id) -> str:
    """요청 내용의 SHA-256 (소문자 16진 64자리). 같은 키·다른 내용이면 거부(충돌)함.
    lot ID·before/after 처럼 재시도마다 달라질 수 있는 값은 넣지 않음."""
    body = {"v": KEY_VERSION, "capture_id": str(change["capture_id"]), "action": change["action"],
            "ingredient_id": change["ingredient_id"], "quantity": int(change["quantity"]),
            "unit": config.VISION_COUNT_UNIT, "loc_x": change.get("loc_x"), "loc_y": change.get("loc_y"),
            "expires_on": change.get("expires_on"), "fridge_id": str(fridge_id)}
    if not change.get("ingredient_id"):                 # 재료 목록에 없는 사용자 입력 이름 (재료 ID 있는 변경의 해시는 그대로)
        body["name"] = change.get("name")
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                          .encode("utf-8")).hexdigest()


def _num(v):
    """Decimal → JSON 숫자 (정수면 int). DB 의 numeric 과 정확히 같은 값."""
    d = Decimal(str(v))
    return int(d) if d == d.to_integral_value() else float(d)


def allocate(lots, need) -> list[tuple[dict, Decimal]]:
    """정렬된 lot 들에서 need 개를 앞에서부터 뺌. 돌려주는 값: [(lot, 뺄 양)] (부족하면 가능한 만큼만)."""
    left, out = Decimal(int(need)), []
    for lot in lots:
        if left <= 0:
            break
        take = min(Decimal(str(lot["quantity"])), left)
        if take > 0:
            out.append((lot, take))
            left -= take
    return out


def _delta(change: dict) -> int:
    return change["quantity"] if change["action"] == STOCK_IN else -change["quantity"]


def _label(change: dict) -> str:
    slot = f" @{change['loc_x']}{change['loc_y']}" if change.get("loc_x") else ""
    return f"{what(change)} {_delta(change):+d}{config.VISION_COUNT_UNIT}{slot}"


# ---------------------------------------------------------------------------
# 저장소
# ---------------------------------------------------------------------------
class Repository:
    def __init__(self, clients, log: Callable[[str], None] = print,
                 account_id: str | None = None, fridge_id: str | None = None,
                 fridge_wire_id: str | None = None) -> None:
        """clients: db.pg_client.Clients (reader·writer). 테스트에서는 가짜 연결."""
        self.clients = clients
        self.log = log
        self.account_id = config.SUPABASE_ACCOUNT_ID if account_id is None else account_id
        self.fridge_id = config.SUPABASE_FRIDGE_ID if fridge_id is None else fridge_id
        self._fridge_wire_id = getattr(config, 'SUPABASE_FRIDGE_WIRE_ID', '') if fridge_wire_id is None else fridge_wire_id
        self.mapper = IngredientMapper(self._read, log)

    # -- 내부 ----------------------------------------------------------------
    @property
    def photo_fridge_id(self) -> str:
        """New F photo locations are separate from immutable retry namespaces."""
        if not short_inventory() and re.fullmatch(r'F[0-9]{6}', str(self.fridge_id)):
            return str(self.fridge_id)
        return self.wire_fridge_id

    @property
    def wire_fridge_id(self) -> str:
        if not short_inventory() and re.fullmatch(r'F[0-9]{6}', str(self.fridge_id)):
            # An explicitly reviewed legacy namespace preserves existing queued
            # hashes. New F captures use F when no legacy namespace is configured.
            if self._fridge_wire_id:
                try:
                    return str(uuid.UUID(str(self._fridge_wire_id)))
                except (ValueError, TypeError, AttributeError):
                    raise DbError('config', '기존 냉장고 별칭의 형식을 확인해 주세요.') from None
            return str(self.fridge_id)
        value = self._fridge_wire_id if short_inventory() and re.fullmatch(r'FR[0-9]{6}', str(self.fridge_id)) else self.fridge_id
        try:
            return str(uuid.UUID(str(value)))
        except (ValueError, TypeError, AttributeError):
            raise DbError('config', '냉장고의 기존 UUID 별칭을 설정해 주세요.') from None

    def _ids(self) -> tuple[str, str | uuid.UUID]:
        problems = identity_problems(self.account_id, self.fridge_id, self._fridge_wire_id)
        if problems:
            raise DbError("config", "가구·냉장고 ID 설정 오류 (.env): " + ", ".join(problems))
        if not short_inventory():
            # Strings let PostgreSQL infer either the old uuid or current text
            # column type; a Python UUID forces an incompatible uuid parameter.
            return str(self.account_id), str(self.fridge_id)
        def resolve(cur):
            cur.execute(SQL_RESOLVE_FRIDGE, (str(self.account_id), str(self.fridge_id), str(self.fridge_id)))
            return cur.fetchone()
        row = self._read(resolve)
        if (not row or not re.fullmatch(r'FR[0-9]{6}', str(row['id']))
                or str(row['wire_id']) != self.wire_fridge_id):
            raise DbError('config', '냉장고 ID·기존 UUID 별칭·가구의 연결을 확인해 주세요.')
        return str(self.account_id), str(row['id'])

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
                    if short_inventory() or re.fullmatch(r'F[0-9]{6}', str(self.fridge_id)):
                        # Both current F tables and optional compatibility views
                        # keep the tenant scope local to this transaction.
                        cur.execute("select set_config('kini.account_id', %s, true)", (str(self.account_id),))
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

    # -- 후보 (읽기만) -------------------------------------------------------
    def plan(self, capture_id: str | None, added, removed, names: dict | None = None):
        """인식 결과 → 변경 후보 (DB 에 쓰지 않음). unknown 등(SUPABASE_EXCLUDE_LABELS)·재료 목록에 없는 품목은 뺌.
        돌려주는 값: (후보 목록, 매핑 실패 목록)."""
        self._ids()
        names = {**(names or {}), **{e["item_id"]: e["name"] for e in list(added or []) + list(removed or [])
                                     if e.get("name")}}
        added = [{**e, "name": names.get(e["item_id"])} for e in added or []]
        removed = [{**e, "name": names.get(e["item_id"])} for e in removed or []]
        changes, skipped, unmapped = changes_from_result(capture_id, added, removed, resolve=self.resolve,
                                                         warn=self.log)
        if skipped:
            self.log(f"DB: 이름이 정해지지 않은 물체는 저장하지 않음 {sorted(set(skipped))}")
        named = sorted({c["name"] for c in changes if not c.get("ingredient_id")})
        if named:
            self.log("DB: 재료 목록에 없는 사용자 입력 이름 → 재료 ID 없이 이름으로 저장 — " + ", ".join(named))
        if unmapped:
            self.log("DB: 재료 목록에 없음 → 저장하지 않음 — "
                     + ", ".join(f"{u['name']}({u['item_id']}) {u['quantity']}개" for u in unmapped))
        return changes, unmapped

    # -- 쓰기 (확인된 변경만) -------------------------------------------------
    def apply_change(self, change: dict) -> dict:
        """후보 1건을 원장에 확정 이벤트로 넣음 (트랜잭션 1개). 다시 보내도 한 번만 반영.
        돌려주는 값: {"ok": True, "event_id", "already"?, "lots"} 또는
                    {"ok": False, "needs_confirmation": True, "kind": mismatch|conflict, "reason"} (아무것도 쓰지 않음)."""
        if not change.get("capture_id"):
            raise DbError("invalid", "capture_id 없는 변경은 원장에 넣지 않음 (재시도 키를 만들 수 없음)")
        acc, fr = self._ids()
        key, digest = request_key(change), payload_hash(change, self.wire_fridge_id)
        unit = config.VISION_COUNT_UNIT
        custom = None if change.get("ingredient_id") else change.get("name")
        base = {"capture_id": change["capture_id"], "action": change["action"], "ingredient_id": change["ingredient_id"],
                **({"name": custom} if custom else {}), "delta_qty": _delta(change), "loc_x": change.get("loc_x"), "loc_y": change.get("loc_y"),
                "request_key": str(key)}

        def tx(cur):
            from psycopg.types.json import Jsonb
            cur.execute(SQL_FRIDGE_OWNED, (acc, fr))
            owned = cur.fetchone()
            if owned is None:
                raise DbError("config", "SUPABASE_FRIDGE_ID 가 SUPABASE_ACCOUNT_ID 가구의 냉장고가 아님 (.env)")
            try:
                lookup_key = prior_event_key(key, owned.get('event_request_key_type'))
            except ValueError:
                raise DbError("config", "재고 원장 요청 키의 DB 형식을 확인해 주세요.") from None
            cur.execute(SQL_LOCK_ACCOUNT, (acc,))
            if cur.fetchone() is None:
                raise DbError("config", "SUPABASE_ACCOUNT_ID 가구가 DB 에 없음 (.env)")
            cur.execute(SQL_LOCK_LEDGER, (str(acc),))
            cur.fetchall()
            cur.execute(SQL_PRIOR_EVENT, (acc, lookup_key))
            prior = cur.fetchone()
            if prior is not None:
                if (prior["payload_hash"], prior["event_type"], prior["source"], prior["status"]) == \
                        (digest, change["action"], SOURCE, "applied"):
                    return {"ok": True, "already": True, "event_id": str(prior["id"]), "lots": []}
                raise DbError("conflict", "같은 촬영·재료·칸의 요청 키로 다른 내용(또는 미확정) 이벤트가 이미 있음")
            common = {"ingredient_id": change["ingredient_id"], "unit": unit, "capture_id": str(change["capture_id"]),
                      "detected_label": ",".join(change.get("labels") or [])[:160], "reason": "vision_capture"}
            if custom:
                common["name"] = custom
            if change["action"] == STOCK_IN:
                if custom:                                  # 재료 목록에 없는 사용자 입력 이름: 재료 ID 없는 lot
                    name = custom
                else:
                    cur.execute(SQL_INGREDIENT_NAME, (change["ingredient_id"],))
                    ing = cur.fetchone()
                    if ing is None:
                        raise DbError("missing_item", f"재료 ID 가 public.ingredients 에 없음 ({change['ingredient_id']})")
                    name = ing["name"]
                cur.execute(SQL_INSERT_LOT, (acc, fr, change["ingredient_id"], name, unit,
                                             change.get("expires_on"), change.get("loc_x"), change.get("loc_y")))
                lot = str(cur.fetchone()["id"])
                n = int(change["quantity"])
                items = [{"id": str(uuid.uuid4()), "inventory_item_id": lot, **common,
                          "before": 0, "delta": n, "after": n}]
            else:
                if custom:
                    cur.execute(SQL_NAMED_LOTS_FOR_UPDATE, (acc, fr, custom, unit,
                                                            change.get("loc_x"), change.get("loc_y")))
                else:
                    cur.execute(SQL_LOTS_FOR_UPDATE, (acc, fr, change["ingredient_id"], unit,
                                                      change.get("loc_x"), change.get("loc_y")))
                picks = allocate(cur.fetchall(), change["quantity"])
                have = sum((t for _, t in picks), Decimal(0))
                if have < change["quantity"]:
                    if custom:
                        cur.execute(SQL_NAMED_LOT_UNITS, (acc, fr, custom))
                    else:
                        cur.execute(SQL_LOT_UNITS, (acc, fr, change["ingredient_id"]))
                    other = [f"{r['unit']} {_num(r['quantity'])}" for r in cur.fetchall() if r["unit"] != unit]
                    raise DbError("mismatch", f"냉장고 재고 {_num(have)}{unit} — {change['quantity']}{unit}를 뺄 수 없음"
                                  + (f" (다른 단위 재고: {', '.join(other)} — 개수를 g 등으로 바꾸지 않음)" if other else ""))
                items = []
                for lot, take in picks:
                    before = Decimal(str(lot["quantity"]))
                    items.append({"id": str(uuid.uuid4()), "inventory_item_id": str(lot["id"]), **common,
                                  "before": _num(before), "delta": _num(-take), "after": _num(before - take)})
            cur.execute(SQL_APPLY, (acc, key, digest, change["action"], Jsonb(items)))
            return {"ok": True, "event_id": str(cur.fetchone()["event_id"]),
                    "lots": [(i["inventory_item_id"], i["before"], i["after"]) for i in items]}

        try:
            res = self._write(tx)
        except DbError as e:
            if e.kind in ("mismatch", "conflict"):
                return {**base, "ok": False, "needs_confirmation": True, "kind": e.kind, "reason": e.message}
            raise
        return {**base, **res}

    def apply_capture(self, capture_id: str, added, removed, names: dict | None = None):
        """확인(반영)된 촬영 결과 → 후보마다 apply_change. 돌려주는 값: (결과 목록, 매핑 실패 목록)."""
        changes, unmapped = self.plan(capture_id, added, removed, names)
        out = []
        for ch in changes:
            res = self.apply_change(ch)
            if not res["ok"]:
                self.log(f"DB: {_label(ch)} 반영 안 함 → 확인 필요: {res['reason']}")
            elif not res.get("already"):
                self.log(f"DB: {_label(ch)} → 재고 원장 반영 (event {res['event_id'][:8]}…, lot {len(res['lots'])}개)")
            out.append(res)
        return out, unmapped

    def set_user_note(self, lot_id, note: str | None) -> bool:
        """냉장고 안 재고 lot 1개(inventory_items.id)의 특이사항. 빈 문자열·공백만이면 None(지움), 500자 넘으면 거부.
        돌려주는 값: 바뀌었으면 True (이 가구·냉장고의 lot 이 아니거나 이미 꺼낸 lot 이면 False)."""
        try:
            lid = str(lot_id) if re.fullmatch(r'I[0-9]{6}', str(lot_id)) else uuid.UUID(str(lot_id))
        except (TypeError, ValueError, AttributeError):
            raise DbError("invalid", "lot_id 형식을 확인해 주세요.") from None
        note = None if note is None else str(note).strip()
        if not note:
            note = None
        elif len(note) > NOTE_MAX:
            raise DbError("invalid", f"특이사항은 {NOTE_MAX}자 이하 (지금 {len(note)}자)")
        acc, fr = self._ids()

        def tx(cur):
            cur.execute(SQL_SET_NOTE, (note, lid, acc, fr))
            return cur.rowcount
        changed = self._write(tx) == 1
        self.log(f"DB: 특이사항 {'저장' if changed else '대상 없음(이 냉장고에 없거나 이미 꺼냄)'} — lot {str(lid)[:8]}…")
        return changed

    def set_latest_photo(self, photo: dict) -> tuple[bool, dict | None]:
        """이 냉장고의 '최근 문 닫힘 이후 내부 사진' 위치(kini_private.fridges.latest_photo)를 바꿈.
        photo: {bucket, path, capture_id, captured_at(UTC ISO 문자열)}.
        이미 저장된 사진이 같거나 더 최근 촬영이면 바꾸지 않음 (대기열에서 늦게 다시 보낸 예전 촬영).
        돌려주는 값: (바꿨는지, 이전 값). 이 가구의 냉장고가 아니면 DbError('missing_item')."""
        if not isinstance(photo, dict) or any(not isinstance(photo.get(k), str) or not photo[k] for k in PHOTO_KEYS):
            raise DbError("invalid", "사진 정보에 bucket·path·capture_id·captured_at 이 모두 있어야 함")
        photo = {k: photo[k] for k in PHOTO_KEYS}
        acc, fr = self._ids()

        def tx(cur):
            cur.execute(SQL_PHOTO_FOR_UPDATE, (acc, fr))
            row = cur.fetchone()
            if row is None:
                raise DbError("missing_item", "이 가구의 냉장고가 DB 에 없음 (.env 의 SUPABASE_ACCOUNT_ID·SUPABASE_FRIDGE_ID)")
            try:
                stored = {**photo, 'capture_id':stored_capture(photo['capture_id'], row.get('event_request_key_type'))}
            except ValueError:
                raise DbError('config', '사진 촬영 식별자의 DB 형식을 확인해 주세요.') from None
            prev = row["latest_photo"]
            if isinstance(prev, str):
                prev = json.loads(prev)
            if prev and str(prev.get("captured_at") or "") >= photo["captured_at"]:
                return False, prev
            cur.execute(SQL_SET_PHOTO, (json.dumps(stored, ensure_ascii=False), acc, fr))
            return cur.fetchone() is not None, prev
        changed, previous = self._write(tx)
        if previous:
            previous = {**previous, 'capture_id':capture_wire(previous['capture_id'])}
        return changed, previous

    def set_latest_objects(self, objects: dict) -> tuple[bool, dict | None]:
        """이 냉장고의 '최근 문 닫힘 촬영의 객체 crop 목록'(kini_private.fridges.latest_objects)을 바꿈.
        objects: {bucket, capture_id, captured_at(UTC ISO), count, unknown_count, objects: [{..., bucket, path}]}
        (형식: 마이그레이션 20261215180000 CHECK). 사진은 latest_photo 와 같이 Storage 경로.
        이미 저장된 목록이 더 최근 촬영이면 바꾸지 않음. 돌려주는 값: (바꿨는지, 이전 값)."""
        if (not isinstance(objects, dict) or any(not isinstance(objects.get(k), str) or not objects[k]
                                                 for k in ("bucket", "capture_id", "captured_at"))
                or not isinstance(objects.get("objects"), list)):
            raise DbError("invalid", "객체 목록에 bucket·capture_id·captured_at·objects(목록) 가 모두 있어야 함")
        acc, fr = self._ids()

        def tx(cur):
            cur.execute(SQL_OBJECTS_FOR_UPDATE, (acc, fr))
            row = cur.fetchone()
            if row is None:
                raise DbError("missing_item", "이 가구의 냉장고가 DB 에 없음 (.env 의 SUPABASE_ACCOUNT_ID·SUPABASE_FRIDGE_ID)")
            prev = row["latest_objects"] if isinstance(row, dict) else row[0]
            if isinstance(prev, str):
                prev = json.loads(prev)
            if prev and str(prev.get("captured_at") or "") > objects["captured_at"]:
                return False, prev
            cur.execute(SQL_SET_OBJECTS, (json.dumps(objects, ensure_ascii=False), acc, fr))
            return cur.fetchone() is not None, prev
        return self._write(tx)

    # -- 읽기 (읽기 전용 연결) ------------------------------------------------
    def _select(self, sql: str, params) -> list[dict]:
        def tx(cur):
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]
        return self._read(tx)

    def get_events(self, capture_id: str) -> list[dict]:
        """그 촬영으로 원장에 들어간 항목 (lot 1개 = 1행): event_id, event_type, ingredient_id, delta_qty, unit,
        loc_x, loc_y(그 lot 의 현재 칸, 잔량이 0 이면 None), status."""
        acc, _ = self._ids()
        wire, compact = capture_forms(capture_id)
        rows = self._select(SQL_EVENTS_FOR_CAPTURE, (acc, json.dumps([{"capture_id": wire}]),
                                                   json.dumps([{"capture_id": compact}])))
        lots = {str(r["id"]): r for r in self.get_stock_items()} if rows else {}
        out = []
        for ev in rows:
            items = ev["items"] if isinstance(ev["items"], list) else json.loads(ev["items"])
            for it in items:
                if not isinstance(it.get("capture_id"), str) or capture_wire(it["capture_id"]) != wire:
                    continue
                lot = lots.get(str(it.get("inventory_item_id")), {})
                out.append({"event_id": str(ev["id"]), "event_type": ev["event_type"], "status": ev["status"],
                            "ingredient_id": it.get("ingredient_id"), "delta_qty": it.get("delta"),
                            "unit": it.get("unit"), "inventory_item_id": it.get("inventory_item_id"),
                            "loc_x": lot.get("loc_x"), "loc_y": lot.get("loc_y")})
        return out

    def get_current_stock(self) -> list[dict]:
        """냉장고·재료·단위·칸별 1행 (잔량 0 인 lot 은 없음): ingredient_id, ingredient_name, unit, slot,
        qty('개' 일 때만 정수, 그 밖은 None), total_quantity, lot_count, nearest_expire, user_notes …"""
        return self._select(SQL_CURRENT_STOCK, self._ids())

    def get_stock_items(self) -> list[dict]:
        """냉장고 안 재고 lot 1개 = 1행 (id 로 특이사항 수정)."""
        return self._select(SQL_STOCK_ITEMS, self._ids())

    def count_stock(self) -> dict[str, Decimal]:
        """재료별 '개' 단위 잔량 합계 (이 냉장고)."""
        out: dict[str, Decimal] = {}
        for r in self.get_current_stock():
            if r["unit"] == config.VISION_COUNT_UNIT and r["ingredient_id"]:
                out[r["ingredient_id"]] = out.get(r["ingredient_id"], Decimal(0)) + Decimal(str(r["total_quantity"]))
        return out
