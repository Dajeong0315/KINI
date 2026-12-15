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


@pytest.mark.parametrize('models',[[],[{'name':'synthetic-model','context_length':4096}]])
def test_failed_readiness_never_sends_inspection_input(monkeypatch,models):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    calls=[]
    class Response:
        status_code=200
        def raise_for_status(self):pass
        def json(self):return {'models':models,'done':False}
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


@pytest.mark.parametrize('mode,pipeline,expected',[
    ('real','langchain',True),('real','legacy',False),
    ('rules-only','legacy',False),('synthetic-fake','legacy',False),
])
def test_startup_hook_only_primes_real_ranking(monkeypatch,mode,pipeline,expected):
    import app.b_runtime as runtime
    import runpy
    calls=[]
    monkeypatch.setattr(runtime,'settings',lambda:(mode,'synthetic-sqlite',35))
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE',pipeline)
    class Inspector:
        def __init__(self,timeout):calls.append(('init',timeout))
        def inspect(self, probe):
            assert probe['participant_rows'] == []
            calls.append(('inspect', probe['candidate_count']))
            return True
    monkeypatch.setattr('app.services.ai.runtime_inspector.OllamaPrivacyInspector',Inspector)
    config=runpy.run_path('deploy/api/gunicorn.conf.py')
    assert calls==[]
    config['post_worker_init'](object())
    assert calls==([('init',25),('inspect',1)] if expected else [])


def test_startup_preparation_failure_aborts_boot_without_provider_details(monkeypatch):
    import app.b_runtime as runtime
    monkeypatch.setattr(runtime,'settings',lambda:('real','postgres',35))
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE','langchain')
    class Inspector:
        def __init__(self,timeout):pass
        def inspect(self, probe):raise RuntimeError('synthetic-secret-provider-detail')
    monkeypatch.setattr('app.services.ai.runtime_inspector.OllamaPrivacyInspector',Inspector)
    with pytest.raises(RuntimeError,match='^recommendation_inspector_startup_failed$'):
        runtime.prime_inspector_at_startup()


@pytest.mark.parametrize('pipeline', ['legacy', 'langchain'])
@pytest.mark.parametrize('accepted', [True, False, None, 'true'])
def test_readiness_inspects_one_fresh_wire_request(monkeypatch, pipeline, accepted):
    import app.b_runtime as runtime
    from app.services.ai.private_ranking import valid_inspection_frame
    from app.services.ai.wire_schema import OutboundRecommendation
    events = []
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE', pipeline)

    class Inspector:
        def __init__(self, timeout):
            assert timeout == (25 if pipeline == 'langchain' else 10)

        def inspect(self, probe):
            if pipeline == 'langchain':
                assert valid_inspection_frame(probe)
                assert probe['participant_rows'] == []
                assert probe['candidate_count'] == 1
            else:
                OutboundRecommendation.model_validate(probe)
            events.append('inspect')
            return accepted

        def prime(self):
            pytest.fail('the ranking frame already contains the policy prefix')

    monkeypatch.setattr('app.services.ai.runtime_inspector.OllamaPrivacyInspector', Inspector)
    for _ in range(2):
        if accepted is True:
            runtime.inspect_readiness()
        else:
            with pytest.raises((RuntimeError, ValueError)):
                runtime.inspect_readiness()
    assert events == ['inspect', 'inspect']


def test_readiness_timeout_cannot_approve_ranking(monkeypatch):
    import app.b_runtime as runtime
    from app.services.ai.private_ranking import InspectionUnavailable
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE', 'langchain')

    class Inspector:
        def __init__(self, timeout): pass
        def inspect(self, probe): raise TimeoutError('unavailable')

    monkeypatch.setattr('app.services.ai.runtime_inspector.OllamaPrivacyInspector', Inspector)
    with pytest.raises(InspectionUnavailable):
        runtime.inspect_readiness()


@pytest.mark.parametrize('db_ok,inspector_ok', [(True, True), (True, False), (False, True)])
def test_ready_overlaps_independent_probes_and_requires_both(monkeypatch, db_ok, inspector_ok):
    from threading import Event
    from app import b_runtime as runtime
    started, db_checked = Event(), Event()

    def inspect():
        started.set()
        assert db_checked.wait(3)
        if not inspector_ok:
            raise RuntimeError('inspector unavailable')

    def database(storage):
        assert storage == 'postgres' and started.wait(3)
        db_checked.set()
        return db_ok

    monkeypatch.setattr(runtime, 'database_ready', database)
    monkeypatch.setattr(runtime, 'inspect_readiness', inspect)
    if inspector_ok:
        assert runtime.dependencies_ready('real', 'postgres') is db_ok
    else:
        with pytest.raises(RuntimeError, match='inspector unavailable'):
            runtime.dependencies_ready('real', 'postgres')


def test_ready_has_its_own_bounded_deadline(monkeypatch):
    import app.b_runtime as runtime
    calls = []
    monkeypatch.setattr(runtime, 'settings', lambda: ('synthetic-ollama', 'synthetic-sqlite', 12))

    def timeout(operation, args, budget):
        calls.append((operation, budget))
        return runtime.failure('deadline_exceeded'), 504

    monkeypatch.setattr(runtime, 'bounded', timeout)
    client = runtime.create_app().test_client()
    assert client.get('/health/ready').status_code == 504
    assert calls == [('ready', 30)]


@pytest.mark.parametrize('context,restore',[(2048,False),(None,False),(4096,True)])
def test_loaded_model_runtime_context_is_restored_before_policy_prefill(monkeypatch,context,restore):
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
        def get(self,*args,**kwargs):return Response({'models':[{'name':'synthetic-model','context_length':context}]})
        def post(self,url,json,**kwargs):
            calls.append((json,kwargs['timeout']))
            return Response({'done':True,'response':'false','prompt_eval_count':100})
    monkeypatch.setattr('app.services.ai.runtime_inspector.requests.Session',Session)
    inspector=OllamaPrivacyInspector(timeout=15);inspector.prime()
    assert len(calls)==(2 if restore else 1)
    if restore:
        assert 'prompt' not in calls[0][0] and 'system' not in calls[0][0]
        assert calls[0][1]==(1,15)
        assert calls[0][0]['options']['num_ctx']==2048
        assert calls[0][0]['options']['num_thread']==inspector.threads
    assert calls[-1][1]==(1,8)
    assert inspector.inspect({'synthetic_private_fact':'must still be inspected'}) is False
