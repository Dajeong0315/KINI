import json
from types import SimpleNamespace

import pytest
import requests

from app.services import cooking_dialogue_ai as ai


def test_disabled_selector_makes_no_request(monkeypatch):
    monkeypatch.delenv('KINI_COOKING_LOCAL_AI', raising=False)
    monkeypatch.setattr(ai.requests, 'post', lambda *a, **kw: pytest.fail('Unexpected model call'))
    assert ai.select_step('어떻게 해?', ['synthetic step']) is None


@pytest.mark.parametrize('url', ['https://example.com', 'http://example.com',
    'http://127.0.0.1:11434/path', 'http://user:password@127.0.0.1:11434',
    'http://localhost:11434?redirect=elsewhere'])
def test_selector_does_not_send_transcripts_off_server(monkeypatch, url):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', url)
    monkeypatch.setattr(ai.requests, 'post', lambda *a, **kw: pytest.fail('Off-server request'))
    assert ai.select_step('synthetic private question', ['synthetic step']) is None


@pytest.mark.parametrize('value', [{'step_index': 0}, {'step_index': True}, {'step_index': -1},
    {'step_index': 100}, {'step_index': 0, 'answer': 'invented'}, 'malformed', []])
def test_local_model_may_only_return_valid_source_index(monkeypatch, value):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434')
    def post(url, **kwargs):
        assert kwargs['timeout'] == (1, 3) and kwargs['allow_redirects'] is False
        assert kwargs['proxies'] == {'http': '', 'https': '', 'all': ''}
        assert kwargs['json']['stream'] is False
        return SimpleNamespace(status_code=200, json=lambda: {'message': {'content': json.dumps(value)}})
    monkeypatch.setattr(ai.requests, 'post', post)
    result = ai.select_step('synthetic question', ['synthetic step'])
    assert result == (0 if value == {'step_index': 0} else None)


def test_model_timeout_has_no_automatic_retry(monkeypatch):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434')
    calls = []
    def post(*args, **kwargs):
        calls.append(1)
        raise requests.Timeout()
    monkeypatch.setattr(ai.requests, 'post', post)
    assert ai.select_step('synthetic question', ['synthetic step']) is None
    assert calls == [1]


@pytest.mark.parametrize('decision,expected', [
    ({'intent':'next','ingredient_id':0,'quantity_text':'','step_index':-1}, True),
    ({'intent':'change_quantity','ingredient_id':999,'quantity_text':'','step_index':-1}, False),
    ({'intent':'change_quantity','ingredient_id':1,'quantity_text':'두 모','step_index':-1}, False),
    ({'intent':'question','ingredient_id':0,'quantity_text':'','step_index':12}, False),
    ({'intent':'execute_sql','ingredient_id':0,'quantity_text':'','step_index':-1}, False),
])
def test_natural_interpretation_schema_and_grounding(monkeypatch, decision, expected):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','1')
    monkeypatch.setenv('OLLAMA_BASE_URL','http://127.0.0.1:11434')
    def post(url, **kwargs):
        assert url.endswith('/api/generate') and kwargs['timeout'] == (1,8)
        assert kwargs['proxies']['http'] == '' and kwargs['allow_redirects'] is False
        return SimpleNamespace(status_code=200, json=lambda: {'done':True,'response':json.dumps(decision)})
    monkeypatch.setattr(ai.requests,'post',post)
    context={'ingredients':[{'ingredient_id':1,'name':'두부','aliases':['두부']}],'steps':['두부를 썬다.']}
    state=SimpleNamespace(mode='listening',pending_ingredient_id=None,step_index=0)
    assert (ai.understand('두부 반 모만 쓸게',context,state) is not None) is expected
