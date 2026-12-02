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
            return Response({'done':True,'response':'{"safe":false}','prompt_eval_count':100})
    monkeypatch.setattr('app.services.ai.runtime_inspector.requests.Session',Session)
    assert OllamaPrivacyInspector(timeout=10).inspect({'synthetic_payload':'not-for-warmup'}) is False
    if not loaded:assert set(calls[0])=={'model','stream','keep_alive'}
    assert calls[-1]['format']['properties']=={'safe':{'type':'boolean'}}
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
