import pytest


def test_prepared_worker_reuses_process_but_rechecks_auth_and_consent(tmp_path,monkeypatch):
    pytest.importorskip('langchain_openai')
    from scripts.scenarios.b_synthetic_store import prepare
    from app.b_runtime import internal_app
    from app.services.recommendation_dialogue_worker import DialogueWorker
    path=tmp_path/'prepared.sqlite3'
    prepare(path,'synthetic-b','synthetic-password-only')
    for key,value in dict(KINI_DB_BACKEND='sqlite',KINI_DB_PATH=str(path),
            KINI_B_STORAGE='synthetic-sqlite',KINI_B_AI_MODE='synthetic-fake',
            KINI_SEED_DEMO='0',KINI_RECOMMENDATION_PIPELINE='legacy').items():
        monkeypatch.setenv(key,value)
    monkeypatch.delenv('KINI_DB_CONTRACT',raising=False)
    monkeypatch.delenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER',raising=False)
    client=internal_app('synthetic-fake').test_client()
    auth=client.post('/api/auth/login',json=dict(login_name='synthetic-b',password='synthetic-password-only',household_id=1))
    headers={'Authorization':'Bearer '+auth.json['access_token']}
    rec=client.post('/api/recommendations',headers=headers,json=dict(household_id=1,participant_ids=[1,3],meal_type='dinner'))
    assert rec.status_code==201
    import json
    body=json.dumps(dict(request_id=rec.json['request_id'],text='시간 바꿔줘')).encode()
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    worker=DialogueWorker()
    def request(authorization):
        return worker.call(('POST','/api/recommendations/refine','',body,authorization,'',True,'application/json'))
    try:
        assert worker.call(timeout=25) is True
        pid=worker.process.pid
        assert request('')[1]==401
        assert request(headers['Authorization'])[1]==403
        assert request(headers['Authorization'])[1]==403
        assert worker.process.pid==pid
        client.post('/api/auth/logout',headers=headers,json={})
        assert request(headers['Authorization'])[1]==401
    finally:worker.close()


def test_deadline_retires_process_and_busy_does_not_queue(monkeypatch):
    from types import SimpleNamespace
    from app.services import recommendation_dialogue_worker as m
    class Pipe:
        closed=False
        def close(self):self.closed=True
        def send(self,_):pass
        def poll(self,_):return False
    class Process:
        terminated=closed=False
        def start(self):pass
        def is_alive(self):return not self.terminated
        def terminate(self):self.terminated=True
        def join(self,**kw):pass
        def close(self):self.closed=True
    parent,child=Pipe(),Pipe();process=Process()
    monkeypatch.setattr(m.mp,'get_context',lambda _:SimpleNamespace(Pipe=lambda:(parent,child),Process=lambda **kw:process))
    worker=m.DialogueWorker()
    with pytest.raises(TimeoutError):worker.call(timeout=0)
    assert process.terminated and process.closed and parent.closed and child.closed
    assert worker.process is worker.pipe is None
    worker.lock.acquire()
    try:
        with pytest.raises(RuntimeError,match='dialogue_busy'):worker.call()
    finally:worker.lock.release()


def test_prepared_worker_cannot_dispatch_other_routes():
    from app.services.recommendation_dialogue_worker import DialogueWorker
    worker=DialogueWorker()
    with pytest.raises(ValueError):worker.call(('POST','/api/recommendations','',b'{}','','',True,'application/json'))
    assert worker.process is None


def test_startup_prepares_only_cloud_dialogue_without_a_request(monkeypatch):
    from app import b_runtime as runtime
    from app.services.recommendation_dialogue_worker import worker
    calls=[]
    monkeypatch.setattr(worker,'call',lambda *args,**kw:calls.append((args,kw)))
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')
    runtime.warm_recommendation_dialogue_at_startup();assert calls==[]
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    runtime.warm_recommendation_dialogue_at_startup()
    assert calls==[((),{'timeout':25})]
