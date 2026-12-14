"""LG_KINI Postgres 직접 연결 (psycopg 3, Supabase Session pooler).

  reader: 조회 전용 연결 — conn.read_only = True + 서버 설정 default_transaction_read_only=on
          (현재 재고·이 촬영의 원장 항목·재료 매핑·점검 도구)
  writer: 쓰기 연결 — kini_private.inventory_items INSERT(입고 lot)·user_note UPDATE,
          kini_private.apply_inventory_event 호출만 (db/repository.py 의 고정 SQL 만 실행됨)

접속은 URI 가 아니라 키워드 인자로 함 (패스워드 특수문자 인코딩 문제 방지).
패스워드·연결 문자열은 이 모듈의 오류 메시지·repr·로그에 넣지 않습니다 (로그에는 host:port 만).
"""
from __future__ import annotations

import re
import uuid
from db.storage_sql import short_inventory

import config


class DbConfigError(RuntimeError):
    """접속 정보·가구/냉장고 ID 가 비었거나 잘못됨 (값은 메시지에 넣지 않음)."""


# ---------------------------------------------------------------------------
# 설정 확인
# ---------------------------------------------------------------------------
def is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return False
    return bool(re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", str(value)))


def connection_problems() -> list[str]:
    """접속 정보 중 빠지거나 잘못된 것 (키 이름만, 값은 넣지 않음)."""
    out = [k for k in ("DB_HOST", "DB_NAME", "DB_USER") if not getattr(config, k, "")]
    if not getattr(config, "DB_PASSWORD", ""):
        out.append("DB_PASSWORD")
    port = getattr(config, "DB_PORT", 0)
    if not isinstance(port, int) or not 0 < port < 65536:
        out.append("DB_PORT(숫자 아님)")
    return out


def identity_problems(account_id=None, fridge_id=None, fridge_wire_id=None) -> list[str]:
    """가구 ID와 현재 F ID 또는 기존 UUID 냉장고 설정을 검증한다."""
    account_id = config.SUPABASE_ACCOUNT_ID if account_id is None else account_id
    fridge_id = config.SUPABASE_FRIDGE_ID if fridge_id is None else fridge_id
    fridge_wire_id = getattr(config, 'SUPABASE_FRIDGE_WIRE_ID', '') if fridge_wire_id is None else fridge_wire_id
    out = []
    if not account_id:
        out.append("SUPABASE_ACCOUNT_ID(비어 있음)")
    elif not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", str(account_id)):
        out.append("SUPABASE_ACCOUNT_ID(ID 형식 아님)")
    if not fridge_id:
        out.append("SUPABASE_FRIDGE_ID(비어 있음)")
    elif short_inventory() and re.fullmatch(r'FR[0-9]{6}', str(fridge_id)):
        if not is_uuid(fridge_wire_id):
            out.append('SUPABASE_FRIDGE_WIRE_ID(uuid 별칭 필요)')
    elif not short_inventory() and re.fullmatch(r'F[0-9]{6}', str(fridge_id)):
        if fridge_wire_id and not is_uuid(fridge_wire_id):
            out.append('SUPABASE_FRIDGE_WIRE_ID(uuid 별칭 형식 아님)')
    elif not is_uuid(fridge_id):
        out.append("SUPABASE_FRIDGE_ID(uuid 형식 아님)")
    return out


def write_gate_problems() -> list[str]:
    """팀 안전장치: 이 DB 쓰기 경로는 명시적으로 켰을 때만. KINI 후보 확인 API 를 쓰는 중이면 함께 켜지 않음."""
    import os
    out = []
    if not getattr(config, "VISION_ALLOW_LEGACY_SUPABASE_WRITE", False):
        out.append("VISION_ALLOW_LEGACY_SUPABASE_WRITE=1 아님(명시적으로 켜야 함)")
    for k in ("KINI_API_URL", "KINI_A_API_URL"):
        if os.getenv(k):
            out.append(f"{k} 설정됨(KINI 후보 확인 API 사용 중)")
    return out


def describe_target() -> str:
    """로그용: host:port 만."""
    return f"{config.DB_HOST or '(DB_HOST 없음)'}:{config.DB_PORT}"


# ---------------------------------------------------------------------------
# 연결
# ---------------------------------------------------------------------------
def connect(read_only: bool):
    """새 연결 1개. 실패하면 psycopg 예외 (db.repository.classify 로 분류, 메시지에서 비밀값 제거)."""
    problems = connection_problems()
    if problems:
        raise DbConfigError("DB 접속 정보가 비어 있거나 잘못됨 (.env): " + ", ".join(problems))
    import psycopg
    options = f"-c statement_timeout={int(config.DB_STATEMENT_TIMEOUT_MS)}"
    if read_only:
        options += " -c default_transaction_read_only=on"      # 서버 쪽에서도 쓰기 거부
    conn = psycopg.connect(host=config.DB_HOST, port=config.DB_PORT, dbname=config.DB_NAME,
                           user=config.DB_USER, password=config.DB_PASSWORD,
                           sslmode="require", connect_timeout=int(config.DB_CONNECT_TIMEOUT),
                           options=options, autocommit=False)
    if read_only:
        conn.read_only = True
    return conn


def _usable(conn) -> bool:
    return conn is not None and not getattr(conn, "closed", False) and not getattr(conn, "broken", False)


class Clients:
    """필요할 때 만드는 reader/writer 연결 묶음. 끊기면 다음 작업 때 다시 연결.
    테스트에서는 reader/writer 에 가짜 연결을, factory 에 가짜 연결을 만드는 함수를 넣음."""

    def __init__(self, reader=None, writer=None, factory=None) -> None:
        self._reader, self._writer = reader, writer
        self._factory = factory or connect

    @property
    def reader(self):
        if not _usable(self._reader):
            self._reader = self._factory(read_only=True)
        return self._reader

    @property
    def writer(self):
        if not _usable(self._writer):
            self._writer = self._factory(read_only=False)
        return self._writer

    def get(self, role: str):
        return self.reader if role == "reader" else self.writer

    def discard(self, role: str) -> None:
        """연결 오류 뒤: 닫고 버림 → 다음 작업 때 새로 연결."""
        attr = "_reader" if role == "reader" else "_writer"
        conn = getattr(self, attr)
        setattr(self, attr, None)
        try:
            if conn is not None:
                conn.close()
        except Exception:  # noqa: BLE001 — 이미 끊긴 연결
            pass

    def close(self) -> None:
        self.discard("reader")
        self.discard("writer")

    def __repr__(self) -> str:                      # 접속 정보가 출력되지 않게
        return (f"Clients(reader={'connected' if _usable(self._reader) else 'lazy'}, "
                f"writer={'connected' if _usable(self._writer) else 'lazy'})")
