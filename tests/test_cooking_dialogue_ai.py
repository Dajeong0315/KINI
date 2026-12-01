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
