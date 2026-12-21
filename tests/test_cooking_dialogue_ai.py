import json
from types import SimpleNamespace

import pytest
import requests

from app.services import cooking_dialogue_ai as ai


def test_disabled_selector_makes_no_request(monkeypatch):
    monkeypatch.delenv('KINI_COOKING_LOCAL_AI', raising=False)
    monkeypatch.setattr(ai.requests, 'post', lambda *a, **kw: pytest.fail('Unexpected model call'))
    assert ai.select_step('어떻게 해?', ['synthetic step']) is None


def test_explanation_warmup_loads_only_local_runner_without_user_data(monkeypatch):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434')
    def post(url, **kwargs):
        assert url == 'http://127.0.0.1:11434/api/chat'
        assert kwargs['json']['messages'] == [] and kwargs['json']['keep_alive'] == '15m'
        assert kwargs['json']['options']['num_ctx'] == 2048 and kwargs['allow_redirects'] is False
        return SimpleNamespace(status_code=200, json=lambda: {'done': True})
    monkeypatch.setattr(ai.requests, 'post', post)
    assert ai.warm_explanation_model() is True
    def timeout(*_args, **_kwargs):
        raise requests.Timeout()
    monkeypatch.setattr(ai.requests, 'post', timeout)
    assert ai.warm_explanation_model() is False
    monkeypatch.setenv('OLLAMA_BASE_URL', 'https://example.com')
    assert ai.warm_explanation_model() is False
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '0')
    assert ai.warm_explanation_model() is False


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


@pytest.mark.parametrize('value,expected', [
    ({'answer': '팬 바닥에 물기가 얕게 모이고 재료가 잠기지 않는 정도를 봐 줘.'}, True),
    ({'evidence': '노릇하게', 'answer': '팬 바닥에 물기가 얕게 모이는 정도를 봐 줘.'}, False),
    ({'answer': '물을 100ml 더 넣어 줘.'}, False),
    ({'answer': '물을 한 컵 붓고 약한 불에서 확인해 줘.'}, False),
    ({'answer': '센 불에 볶아 수분이 나오는지 확인해 줘.'}, False),
    ({'answer': '안전하게 먹어도 되는 상태야.'}, False),
    ({'answer': '채소 속까지 다 익은 상태를 확인해 줘.'}, False),
    ({'answer': '팬 바닥에 얕egin 수분이 고이는 정도를 봐 줘.'}, False),
    ({'answer': '팬에 있는 물기가 살짝 마르는 상태를 확인하는 거야.'}, False),
    ({'answer': ''}, False),
])
def test_observation_explanation_requires_bounded_safe_advice(monkeypatch, value, expected):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434')
    def post(url, **kwargs):
        assert kwargs['timeout'] == (1, 15) and kwargs['allow_redirects'] is False
        assert kwargs['proxies'] == {'http': '', 'https': '', 'all': ''}
        return SimpleNamespace(status_code=200, json=lambda: {'message': {'content': json.dumps(value)}})
    monkeypatch.setattr(ai.requests, 'post', post)
    step = '채소에서 물이 자작하게 나올 때까지 볶아 줘.'
    assert (ai.explain_step('자작하게 나오는 기준이 뭐야?', step) is not None) is expected


def test_observation_explanation_disabled_or_nonlocal_does_not_call_model(monkeypatch):
    monkeypatch.setattr(ai.requests, 'post', lambda *a, **kw: pytest.fail('Unexpected model call'))
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '0')
    assert ai.explain_step('자작하게 나오는 기준이 뭐야?', '채소에서 물이 자작하게 나올 때까지 볶아 줘.') is None


def test_followup_explanation_rejects_repetition_and_missing_example(monkeypatch):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434')
    previous = {'question': '자작하게가 뭐야?', 'answer': '팬 바닥에 물기가 얕게 모이는 정도야.'}
    step = '채소에서 물이 자작하게 나올 때까지 볶아 줘.'
    for answer, expected in [
        (previous['answer'], False),
        ('팬 바닥에 물기가 고이는 모습을 확인해 줘.', False),
        ('국처럼 재료가 잠기지 않고 바닥에 물만 살짝 보이는 정도야.', True),
    ]:
        def post(url, **kwargs):
            content = json.loads(kwargs['json']['messages'][1]['content'])
            assert '비교 예시' in content['requested_style']
            assert content['previous_recipe_dialogue'] == previous
            assert list(content)[0] == 'recipe_step' and list(content)[-1] == 'question'
            return SimpleNamespace(status_code=200, json=lambda: {'message': {'content': json.dumps({'answer': answer})}})
        monkeypatch.setattr(ai.requests, 'post', post)
        assert (ai.explain_step('예를 들어 줘', step, style='example', previous=previous) is not None) is expected


def test_reason_explanation_requires_an_actual_purpose(monkeypatch):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://127.0.0.1:11434')
    for answer, expected in [
        ('채소를 볶아 물이 자작하게 나올 때까지', False),
        ('채소에서 나온 수분으로 다음 조리 상태를 확인하려는 거야.', True),
    ]:
        monkeypatch.setattr(ai.requests, 'post', lambda *a, **kw: SimpleNamespace(
            status_code=200, json=lambda: {'message': {'content': json.dumps({'answer': answer})}}))
        assert (ai.explain_step('왜 그래야 해?', '채소에서 물이 자작하게 나올 때까지 볶아 줘.', style='reason') is not None) is expected
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '1')
    monkeypatch.setenv('OLLAMA_BASE_URL', 'https://example.com')
    assert ai.explain_step('자작하게 나오는 기준이 뭐야?', '채소에서 물이 자작하게 나올 때까지 볶아 줘.') is None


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
