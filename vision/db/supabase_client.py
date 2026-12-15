"""Supabase Storage 사진 업로드 전용 클라이언트 (supabase-py). UPLOAD_PHOTOS=true 일 때만 씀 (기본 false).

DB 연동(재고 이벤트·조회)은 이 모듈을 쓰지 않고 db/pg_client.py (Postgres 직접 연결)를 씀.
업로드한 사진 경로는 DB 에 쓰지 않음. 키 값은 .env 에만 두고, 이 모듈의 오류 메시지에는 넣지 않습니다.
"""
from __future__ import annotations

import config


class SupabaseConfigError(RuntimeError):
    """URL·키가 없거나 잘못 넣음 (키 값은 메시지에 넣지 않음)."""


def make_writer(url: str | None = None, key: str | None = None, timeout: float | None = None):
    """Storage 업로드용 클라이언트 (Secret 키). 라이브러리 자체 재시도는 끔."""
    url = config.SUPABASE_URL if url is None else url
    key = config.SUPABASE_SECRET_KEY if key is None else key
    if not url or not url.startswith("https://"):
        raise SupabaseConfigError("SUPABASE_URL 이 비었거나 https:// 로 시작하지 않음 (.env, 사진 업로드용)")
    if not key:
        raise SupabaseConfigError("SUPABASE_SECRET_KEY 가 비어 있음 (.env, 사진 업로드용)")
    if key.startswith("sb_publishable_"):
        raise SupabaseConfigError("SUPABASE_SECRET_KEY 자리에 Publishable 키가 들어 있음 (.env 확인)")
    import httpx
    from supabase import ClientOptions, create_client
    timeout = config.SUPABASE_TIMEOUT if timeout is None else timeout
    return create_client(url, key, options=ClientOptions(httpx_client=httpx.Client(timeout=timeout),
                                                         postgrest_client_retry=False,
                                                         auto_refresh_token=False, persist_session=False))
