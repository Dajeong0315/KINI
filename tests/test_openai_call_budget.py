import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.ai.call_budget import reserve
from app.services.ai.openai_client import HttpOpenAIRecommendationClient, OpenAIClientError
from app.services.ai.privacy_gateway import PrivacyGateway
from test_ai_privacy_chain import _request, _rules


@pytest.fixture
def budget(tmp_path, monkeypatch):
    path = tmp_path / 'budget.sqlite3'
    monkeypatch.setenv('KINI_OPENAI_BUDGET_FILE', str(path))
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS', '3')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_USD', '0.10')
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-key-only')
    monkeypatch.setenv('OPENAI_RECOMMENDATION_MODEL', 'gpt-6-luna')
    return path


def test_persistent_reservations_bound_concurrent_attempts(budget):
    def attempt(_):
        try:
            reserve(1000, 768, 'gpt-6-luna')
            return 1
        except OpenAIClientError:
            return 0
    # Prepare the one persistent ledger, then race the remaining reservations.
    reserve(1000, 768, 'gpt-6-luna')
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sum(pool.map(attempt, range(10))) == 2
    with sqlite3.connect(budget) as db:
        assert db.execute('SELECT calls FROM budget').fetchone()[0] == 3


def test_approved_150_call_limit_preserves_ledger_and_stops_at_limit(budget,monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS','150')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_USD','0.25')
    with sqlite3.connect(budget) as db:
        db.execute('CREATE TABLE budget(id INTEGER PRIMARY KEY,calls INTEGER,reserved_usd TEXT)')
        db.execute("INSERT INTO budget VALUES(1,149,'0.13')")
    reserve(1000,768,'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        saved=db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert saved[0]==150 and float(saved[1])>0.13
    with pytest.raises(OpenAIClientError):reserve(1000,768,'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        assert db.execute('SELECT calls,reserved_usd FROM budget').fetchone()==saved


def test_approved_150_call_limit_still_obeys_total_cost(budget,monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS','150')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_USD','0.25')
    with sqlite3.connect(budget) as db:
        db.execute('CREATE TABLE budget(id INTEGER PRIMARY KEY,calls INTEGER,reserved_usd TEXT)')
        db.execute("INSERT INTO budget VALUES(1,112,'0.24999')")
    with pytest.raises(OpenAIClientError):reserve(1000,768,'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        assert db.execute('SELECT calls,reserved_usd FROM budget').fetchone()==(112,'0.24999')


def test_unapproved_call_limit_is_rejected_before_ledger_creation(budget,monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS','301')
    with pytest.raises(OpenAIClientError):reserve(1000,768,'gpt-6-luna')
    assert not budget.exists()


def test_unlimited_preserves_existing_usage_and_can_restore_limit(budget, monkeypatch):
    reserve(1000, 768, 'gpt-6-luna')
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'unlimited')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS', '1')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_USD', '0.000001')
    for _ in range(4):
        reserve(1000, 768, 'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        calls, used = db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert calls == 5 and float(used) > 0
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'limited')
    with pytest.raises(OpenAIClientError):
        reserve(1000, 768, 'gpt-6-luna')


def test_invalid_budget_mode_does_not_disable_limits(budget, monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'typo')
    with pytest.raises(OpenAIClientError):
        reserve(1000, 768, 'gpt-6-luna')


def test_responses_reasoning_items_and_token_limits(budget, monkeypatch):
    from app.services.ai import openai_client
    payload = PrivacyGateway().prepare(_request(), _rules()).payload
    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def read(self):
            result = dict(summary='ignored', candidate_explanations=[dict(candidate_code=row['candidate_code'], reason='ignored') for row in payload['validated_candidates']])
            return json.dumps({'status': 'completed', 'output': [dict(type='reasoning'), dict(type='message', content=[dict(type='output_text', text=json.dumps(result))])], 'usage': {'input_tokens': 10, 'output_tokens': 20}}).encode()
    calls = []
    def send(request, **kwargs):
        body = json.loads(request.data)
        assert body['store'] is False and body['max_output_tokens'] == 768
        assert body['reasoning']['effort'] == 'none'
        calls.append(1)
        return Response()
    monkeypatch.setattr(openai_client.request, 'urlopen', send)
    result = HttpOpenAIRecommendationClient().explain(payload)
    assert result.usage['input_tokens'] == 10 and calls == [1]


def test_failed_attempt_is_not_refunded_and_no_retry_after_limit(budget, monkeypatch):
    from app.services.ai import openai_client
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS', '1')
    calls = []
    def send(*args, **kwargs):
        calls.append(1)
        raise TimeoutError
    monkeypatch.setattr(openai_client.request, 'urlopen', send)
    payload = PrivacyGateway().prepare(_request(), _rules()).payload
    for _ in range(2):
        with pytest.raises(OpenAIClientError):
            HttpOpenAIRecommendationClient().explain(payload)
    assert calls == [1]


def test_http_error_exposes_only_sanitized_code(budget, monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    from app.services.ai import openai_client
    def send(*args, **kwargs):
        raise HTTPError('https://api.openai.com/v1/responses', 429, 'private-message', {},
                        BytesIO(b'{"error":{"code":"insufficient_quota","message":"never expose this"}}'))
    monkeypatch.setattr(openai_client.request, 'urlopen', send)
    with pytest.raises(openai_client.OpenAIHTTPError) as caught:
        HttpOpenAIRecommendationClient().explain(PrivacyGateway().prepare(_request(), _rules()).payload)
    assert caught.value.code == 'openai_http_429_insufficient_quota'
    assert 'never expose' not in str(caught.value)


def test_unlimited_preserves_existing_usage_and_can_restore_limit(budget, monkeypatch):
    reserve(1000, 768, 'gpt-6-luna')
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'unlimited')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS', '1')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_USD', '0.000001')
    for _ in range(4):
        reserve(1000, 768, 'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        calls, used = db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert calls == 5 and float(used) > 0
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'limited')
    with pytest.raises(OpenAIClientError):
        reserve(1000, 768, 'gpt-6-luna')


def test_invalid_budget_mode_does_not_disable_limits(budget, monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'typo')
    with pytest.raises(OpenAIClientError):
        reserve(1000, 768, 'gpt-6-luna')


def test_300_call_limit_preserves_exhausted_150_call_ledger(budget, monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS', '300')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_USD', '0.25')
    with sqlite3.connect(budget) as db:
        db.execute('CREATE TABLE budget(id INTEGER PRIMARY KEY,calls INTEGER,reserved_usd TEXT)')
        db.execute("INSERT INTO budget VALUES(1,150,'0.1908944')")
    reserve(1000, 768, 'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        calls, used = db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert calls == 151 and float(used) > 0.1908944


def test_300_call_limit_stops_at_boundary_without_refund(budget, monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS', '300')
    with sqlite3.connect(budget) as db:
        db.execute('CREATE TABLE budget(id INTEGER PRIMARY KEY,calls INTEGER,reserved_usd TEXT)')
        db.execute("INSERT INTO budget VALUES(1,299,'0.01')")
    reserve(1000, 768, 'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        saved = db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert saved[0] == 300
    with pytest.raises(OpenAIClientError):
        reserve(1000, 768, 'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        assert db.execute('SELECT calls,reserved_usd FROM budget').fetchone() == saved


def test_300_call_limit_preserves_cost_ceiling(budget, monkeypatch):
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_CALLS', '300')
    monkeypatch.setenv('KINI_OPENAI_TEST_MAX_USD', '0.25')
    with sqlite3.connect(budget) as db:
        db.execute('CREATE TABLE budget(id INTEGER PRIMARY KEY,calls INTEGER,reserved_usd TEXT)')
        db.execute("INSERT INTO budget VALUES(1,150,'0.24999')")
    with pytest.raises(OpenAIClientError):
        reserve(1000, 768, 'gpt-6-luna')
    with sqlite3.connect(budget) as db:
        assert db.execute('SELECT calls,reserved_usd FROM budget').fetchone() == (150, '0.24999')


def test_reviewed_dialogue_model_preserves_ledger_and_uses_its_own_price(budget):
    from decimal import Decimal
    reserve(1000,100,'gpt-6-luna')
    with sqlite3.connect(budget) as db: before=db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    reserve(1000,100,'gpt-6.2-sol')
    with sqlite3.connect(budget) as db: after=db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert after[0]==before[0]+1 and Decimal(after[1])-Decimal(before[1])==Decimal('0.003')


@pytest.mark.parametrize('after,factor',[(False,3),(True,6)])
def test_ultrafast_reserves_reviewed_price_at_pacific_transition(budget,monkeypatch,after,factor):
    import datetime
    from decimal import Decimal
    real=datetime.datetime
    class Clock(real):
        @classmethod
        def now(cls,tz=None):return real(2027,3,1,8 if after else 7,59,tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(datetime,'datetime',Clock)
    reserve(1000,100,'gpt-6.2-sol','ultrafast')
    with sqlite3.connect(budget) as db:calls,used=db.execute('SELECT calls,reserved_usd FROM budget').fetchone()
    assert calls==1 and Decimal(used)==Decimal('0.003')*factor


@pytest.mark.parametrize('model,tier',[('gpt-6-luna','ultrafast'),('gpt-6.2-sol','typo')])
def test_unreviewed_processing_tier_never_reserves(budget,model,tier):
    with pytest.raises(OpenAIClientError):reserve(1000,100,model,tier)
