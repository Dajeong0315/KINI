"""Persistent, conservative reservation before every paid HTTP attempt.

Counts unsuccessful attempts too. No credentials or request/response text stored.
"""
from contextlib import closing
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import sqlite3


def reserve(input_bytes, output_tokens, model):
    from .openai_client import OpenAIClientError, OpenAIBudgetExceeded
    try:
        path = Path(os.environ['KINI_OPENAI_BUDGET_FILE'])
        maximum = int(os.environ['KINI_OPENAI_TEST_MAX_CALLS'])
        usd = Decimal(os.environ['KINI_OPENAI_TEST_MAX_USD'])
        # Reviewed default-tier text prices, 2026-11-30. Fail closed on a model
        # change rather than applying the wrong price to a different model.
        if model != 'gpt-6-luna' or not path.is_absolute() or not 1 <= maximum <= 100 or not usd.is_finite() or usd <= 0:
            raise ValueError
        reserved = (Decimal(input_bytes) * Decimal('0.10') + Decimal(output_tokens) * Decimal('0.50')) / Decimal(1_000_000)
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1),calls INTEGER NOT NULL,reserved_usd TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO budget VALUES (1,0,'0')")
            calls, used = db.execute('SELECT calls,reserved_usd FROM budget WHERE id=1').fetchone()
            if calls >= maximum or Decimal(used) + reserved > usd:
                raise OpenAIBudgetExceeded('OpenAI verification budget exhausted')
            db.execute('UPDATE budget SET calls=?,reserved_usd=? WHERE id=1', (calls + 1, str(Decimal(used) + reserved)))
    except OpenAIClientError:
        raise
    except (KeyError, ValueError, InvalidOperation, OSError, sqlite3.Error):
        raise OpenAIClientError('OpenAI verification budget unavailable') from None
