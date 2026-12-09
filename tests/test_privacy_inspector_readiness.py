import pytest
from app.services.ai.runtime_inspector import OllamaPrivacyInspector


@pytest.mark.parametrize('loaded',[False,True])
def test_readiness_does_not_count_as_privacy_approval(monkeypatch,loaded):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    calls=[]
    class Response:
        status_code=200
        def __init__(self,value):self.value=value
        def raise_for_status(self):pass
        def json(self):return self.value
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,url,**kwargs):return Response({'models':[{'name':'synthetic-model'}] if loaded else []})
        def post(self,url,json,**kwargs):
            calls.append(json)
            assert url=='http://127.0.0.1:11434/api/generate'
            return Response({'done':True,'response':'false','prompt_eval_count':100})
    monkeypatch.setattr('app.services.ai.runtime_inspector.requests.Session',Session)
    assert OllamaPrivacyInspector(timeout=10).inspect({'synthetic_payload':'not-for-warmup'}) is False
    if not loaded:
        assert set(calls[0])=={'model','stream','keep_alive','options'}
        assert 'prompt' not in calls[0] and 'system' not in calls[0]
        assert calls[0]['options']['num_thread']==calls[-1]['options']['num_thread']
    assert calls[-1]['format']=={'type':'boolean'}
    assert all(call['keep_alive'] == -1 for call in calls)
    assert 'not-for-warmup' in calls[-1]['prompt']


def test_failed_readiness_never_sends_inspection_input(monkeypatch):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    calls=[]
    class Response:
        status_code=200
        def raise_for_status(self):pass
        def json(self):return {'models':[],'done':False}
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,*args,**kwargs):return Response()
        def post(self,url,json,**kwargs):calls.append(json);return Response()
    monkeypatch.setattr('app.services.ai.runtime_inspector.requests.Session',Session)
    with pytest.raises(ValueError):OllamaPrivacyInspector().inspect({'synthetic_payload':'private'})
    assert len(calls)==1 and 'prompt' not in calls[0]


def test_redirect_is_never_followed_or_accepted_as_inspection(monkeypatch):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    class Response:
        status_code=302
        def raise_for_status(self):pass
        def json(self):return {'models':[{'name':'synthetic-model'}],'done':True,'response':'{"safe":true}'}
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,url,**kwargs):assert kwargs['allow_redirects'] is False;return Response()
        def post(self,*args,**kwargs):pytest.fail('redirected readiness must stop before payload transmission')
    monkeypatch.setattr('app.services.ai.runtime_inspector.requests.Session',Session)
    with pytest.raises(ValueError):OllamaPrivacyInspector().inspect({'synthetic_payload':'private'})


@pytest.mark.parametrize('response,done,count', [
    ('1',True,100), ('"true"',True,100), ('null',True,100),
    ('{"safe":true}',True,100), ('true false',True,100),
    ('true',False,100), ('true',True,1900),
])
def test_only_complete_boolean_decisions_with_full_context_are_accepted(monkeypatch,response,done,count):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    class Response:
        status_code=200
        def raise_for_status(self):pass
        def __init__(self,body):self.body=body
        def json(self):return self.body
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,*args,**kwargs):return Response({'models':[{'name':'synthetic-model'}]})
        def post(self,*args,**kwargs):return Response({'done':done,'response':response,'prompt_eval_count':count})
    monkeypatch.setattr('app.services.ai.runtime_inspector.requests.Session',Session)
    with pytest.raises(ValueError):OllamaPrivacyInspector().inspect({'synthetic':'data'})


def test_policy_priming_contains_no_user_input_and_never_approves_it(monkeypatch):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    calls=[]
    class Response:
        status_code=200
        def __init__(self,value):self.value=value
        def raise_for_status(self):pass
        def json(self):return self.value
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,*a,**kw):return Response({'models':[{'name':'synthetic-model'}]})
        def post(self,url,json,**kw):
            calls.append((json,kw))
            return Response({'done':True,'response':'false','prompt_eval_count':100})
    monkeypatch.setattr('app.services.ai.runtime_inspector.requests.Session',Session)
    inspector=OllamaPrivacyInspector(timeout=15)
    inspector.prime();inspector.prime()
    from app.services.ai.private_ranking import RANKING_INSPECTION_SCHEMA
    import json
    assert len(calls)==1
    assert calls[0][0]['prompt']==json.dumps({'inspection_schema':RANKING_INSPECTION_SCHEMA},ensure_ascii=False,separators=(',',':'))[:-1]
    assert calls[0][1]['timeout']==(1,8)
    assert inspector.inspect({'synthetic_private_fact':'must be inspected'}) is False
    assert len(calls)==2 and 'must be inspected' in calls[1][0]['prompt']
    assert calls[0][0]['system']==calls[1][0]['system']
    assert calls[1][1]['timeout']==(1,15)


@pytest.mark.parametrize('available,expected',[(None,1),(1,1),(2,2),(8,2)])
def test_inspector_thread_count_is_bounded_by_available_cpus(monkeypatch,available,expected):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    monkeypatch.setattr('app.services.ai.runtime_inspector.os.cpu_count',lambda:available)
    assert OllamaPrivacyInspector(timeout=15).threads==expected
