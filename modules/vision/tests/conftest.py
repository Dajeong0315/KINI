"""시험 공통: 실제 DB(LG_KINI)에는 절대 접속하지 않음.

psycopg.connect 와 db.pg_client.connect 를 막아, 가짜 연결(tests/fake_pg.py)을 쓰지 않은 코드가
실수로 접속하려 하면 시험이 실패하게 함. .env 의 접속 정보·가구/냉장고 ID 도 시험 중에는 비움.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class RealDbBlocked(AssertionError):
    pass


@pytest.fixture(autouse=True)
def _no_real_db(monkeypatch):
    def blocked(*a, **k):
        raise RealDbBlocked("시험에서 실제 DB 접속 시도 — 가짜 연결을 쓰세요")
    try:
        import psycopg
        monkeypatch.setattr(psycopg, "connect", blocked)
    except ImportError:
        pass
    import config
    for k in ("DB_HOST", "DB_USER", "DB_PASSWORD", "SUPABASE_ACCOUNT_ID", "SUPABASE_FRIDGE_ID"):
        monkeypatch.setattr(config, k, "", raising=False)
    monkeypatch.setattr(config, "VISION_ALLOW_LEGACY_SUPABASE_WRITE", False, raising=False)
    # 시연용 '칸당 1개'는 끈 상태가 기본 (한 칸에 여러 물체를 두는 예전 시험). 켠 경우는 tests/test_ocr_cell.py
    monkeypatch.setattr(config, "ONE_ITEM_PER_CELL", False, raising=False)
    for k in ("KINI_API_URL", "KINI_A_API_URL"):
        monkeypatch.delenv(k, raising=False)
    yield
