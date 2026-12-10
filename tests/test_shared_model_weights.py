from copy import deepcopy
from types import SimpleNamespace

import pytest
import requests

from app.services.ollama_options import model_memory_options


class Captured(RuntimeError):
    pass


@pytest.mark.parametrize('enabled', ['0','1'])
@pytest.mark.parametrize('path,context,timeout',[
    ('chat',4096,90),('intent',2048,(1,8)),('step',8192,(1,3)),
    ('capture',4096,(1,6)),('refine',2048,(1,15)),
])
def test_actual_local_callers_keep_memory_option_and_existing_limits(monkeypatch,enabled,path,context,timeout):
    from app.services import ollama,cooking_dialogue_ai,cooking_context_ai,recommendation_refinement
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS',enabled)
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','1')
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')
    monkeypatch.setenv('OLLAMA_BASE_URL','http://127.0.0.1:11434')
    calls=[]
    def capture(url,**kwargs):
        calls.append(kwargs)
        assert url.startswith('http://127.0.0.1:11434/')
        assert kwargs['timeout']==timeout
        assert kwargs['json']['options']['num_ctx']==context
        if enabled=='1':assert kwargs['json']['options']['use_mmap'] is True
        else:assert 'use_mmap' not in kwargs['json']['options']
        raise Captured()
    monkeypatch.setattr(requests,'post',capture)
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kwargs):return capture(url,**kwargs)
    monkeypatch.setattr(requests,'Session',Session)
    state=SimpleNamespace(conversation_context=SimpleNamespace(pending_question=None,last_target=None,recent_turns=[]),capture=SimpleNamespace(changes=[]))
    ctx={'ingredients':[{'ingredient_id':1,'name':'synthetic','aliases':['synthetic']}], 'steps':['synthetic step']}
    with pytest.raises(Captured):
        if path=='chat':ollama.ask_ollama('synthetic','synthetic')
        elif path=='intent':cooking_dialogue_ai.understand('synthetic',ctx,state)
        elif path=='step':cooking_dialogue_ai.select_step('synthetic',ctx['steps'])
        elif path=='capture':cooking_context_ai.understand_capture('synthetic',ctx,state)
        else:recommendation_refinement.local_intent('synthetic',{},[])
    assert len(calls)==1


@pytest.mark.parametrize('enabled',['0','1'])
def test_langchain_structured_call_reaches_real_options_without_losing_limits(monkeypatch,enabled):
    from langchain_ollama import ChatOllama
    from app.services.recommendation_llm import parse_recommendation_request
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS',enabled)
    monkeypatch.setenv('OLLAMA_BASE_URL','http://127.0.0.1:11434')
    def capture(self,messages,stop=None,run_manager=None,**kwargs):
        params=self._chat_params(messages,stop,**kwargs)
        options=params['options']
        assert options['num_ctx']==4096 and options['num_predict']==160
        assert options['temperature']==0 and options['seed']==7
        assert params['think'] is False
        assert options.get('use_mmap') is (True if enabled=='1' else None)
        raise Captured()
    monkeypatch.setattr(ChatOllama,'_generate',capture)
    with pytest.raises(Captured):parse_recommendation_request('synthetic')


def test_opt_in_does_not_mutate_options_or_accept_invalid_configuration(monkeypatch):
    original={'num_ctx':2048,'temperature':0,'num_predict':8}
    before=deepcopy(original)
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS','1')
    assert model_memory_options(original)['use_mmap'] is True
    assert original==before
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS','invalid')
    from app.b_runtime import settings
    with pytest.raises(RuntimeError,match='KINI_OLLAMA_SHARED_WEIGHTS'):settings()


def test_privacy_load_prime_and_changed_frames_keep_mmap_and_full_inspection(monkeypatch):
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector,INSPECTION_POLICY
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    monkeypatch.setenv('KINI_PRIVACY_INSPECTOR_MODE','isolated')
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS','1')
    calls=[]
    class Response:
        status_code=200
        def raise_for_status(self):pass
        def json(self):return {'models':[],'done':True,'response':'true','prompt_eval_count':550}
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,url,**kw):return Response()
        def post(self,url,**kw):
            assert self.trust_env is False
            assert url=='http://127.0.0.1:11435/api/generate'
            assert kw['allow_redirects'] is False
            assert kw['json']['options']['use_mmap'] is True
            calls.append(kw);return Response()
    monkeypatch.setattr(requests,'Session',Session)
    client=OllamaPrivacyInspector(timeout=15);client.prime()
    for amount in [100,125]:assert client.inspect({'public_energy_kcal':amount}) is True
    assert len(calls)==4
    assert 'prompt' not in calls[0]['json']
    fresh=[c for c in calls if c['json']['options'].get('num_predict')==8]
    assert len(fresh)==2 and fresh[0]['json']['prompt']!=fresh[1]['json']['prompt']
    assert all(c['json']['system']==INSPECTION_POLICY and c['timeout']==(1,15) for c in fresh)
