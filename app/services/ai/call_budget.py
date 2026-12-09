"""Persistent, conservative reservation before every paid HTTP attempt.

Counts unsuccessful attempts too. No credentials or request/response text stored.
"""
from contextlib import closing
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import sqlite3


def reserve(input_bytes, output_tokens, model, service_tier='default'):
    from .openai_client import OpenAIClientError, OpenAIBudgetExceeded
    try:
        path = Path(os.environ['KINI_OPENAI_BUDGET_FILE'])
        mode = os.environ.get('KINI_OPENAI_BUDGET_MODE', 'limited')
        if mode not in ('limited', 'unlimited'):
            raise ValueError
        maximum = int(os.environ['KINI_OPENAI_TEST_MAX_CALLS']) if mode == 'limited' else None
        usd = Decimal(os.environ['KINI_OPENAI_TEST_MAX_USD']) if mode == 'limited' else None
        # Reviewed Standard short-context prices: Luna 2026-11-30, Sol 2026-12-09.
        # https://developers.openai.com/api/docs/models/gpt-6.2-sol
        rates={'gpt-6-luna':(Decimal('0.10'),Decimal('0.50')),
               'gpt-6.2-sol':(Decimal('2.00'),Decimal('10.00'))}
        if service_tier=='ultrafast' and model=='gpt-6.2-sol':
            # Reviewed pricing 2026-12-09: 3x through Feb 28, 6x from Mar 1 (Pacific).
            from datetime import datetime, timezone
            factor=3 if datetime.now(timezone.utc)<datetime(2027,3,1,8,tzinfo=timezone.utc) else 6
            rates[model]=tuple(rate*factor for rate in rates[model])
        elif service_tier!='default':
            raise ValueError
        if model not in rates or not path.is_absolute():
            raise ValueError
        if mode == 'limited' and (not 1 <= maximum <= 300 or not usd.is_finite() or usd <= 0):
            raise ValueError
        reserved = (Decimal(input_bytes) * rates[model][0] + Decimal(output_tokens) * rates[model][1]) / Decimal(1_000_000)
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1),calls INTEGER NOT NULL,reserved_usd TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO budget VALUES (1,0,'0')")
            calls, used = db.execute('SELECT calls,reserved_usd FROM budget WHERE id=1').fetchone()
            if mode == 'limited' and (calls >= maximum or Decimal(used) + reserved > usd):
                raise OpenAIBudgetExceeded('OpenAI verification budget exhausted')
            db.execute('UPDATE budget SET calls=?,reserved_usd=? WHERE id=1', (calls + 1, str(Decimal(used) + reserved)))
    except OpenAIClientError:
        raise
    except (KeyError, ValueError, InvalidOperation, OSError, sqlite3.Error):
        raise OpenAIClientError('OpenAI verification budget unavailable') from None
