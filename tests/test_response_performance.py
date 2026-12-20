"""Offline regression checks; timings are synthetic, not production SLAs."""
from copy import deepcopy
from types import SimpleNamespace
import threading
import time
from uuid import uuid4
import json

import pytest

from app.services.read_request_worker import ReadPool, ReadWorker, accepts
from app.services.lg_kini_cooking_review import (
    LEGACY_NUTRITION_POLICY, legacy_recipe_estimate, preload_legacy_estimates,
)


def read_args(path='/api/data/inventory', authorization=''):
    return ('GET', path, '', b'', authorization, '', False, 'application/json')


def test_read_pool_reuses_process_but_rechecks_authentication(tmp_path, monkeypatch):
    from scripts.scenarios.b_synthetic_store import prepare
    from app.b_runtime import internal_app, bounded
    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    monkeypatch.delenv('KINI_DB_CONTRACT', raising=False)
    path = tmp_path / 'synthetic.sqlite3'
    prepare(path, 'synthetic-b', 'synthetic-password-only')
    for key, value in {
        'KINI_DB_PATH': str(path), 'KINI_B_STORAGE': 'synthetic-sqlite',
        'KINI_B_AI_MODE': 'synthetic-fake', 'KINI_SEED_DEMO': '0',
        'KINI_SESSION_SECRET': 'synthetic-performance-test-secret-32-chars',
    }.items():
        monkeypatch.setenv(key, value)
    client = internal_app('synthetic-fake').test_client()
    login = client.post('/api/auth/login', json={'login_name': 'synthetic-b',
        'password': 'synthetic-password-only', 'household_id': 1})
    args = read_args(authorization='Bearer ' + login.json['access_token'])
    pool = ReadPool(size=1)
    try:
        first = pool.call(args, timeout=15)
        pid = pool.workers[0].process.pid
        started = time.perf_counter()
        second = pool.call(args, timeout=15)
        warm_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        original = bounded('http', args, 15)
        spawn_ms = (time.perf_counter() - started) * 1000
        assert first[1] == second[1] == original[1] == 200
        assert first[0] == second[0] == original[0]
        assert pool.workers[0].process.pid == pid
        assert pool.call(read_args(), timeout=15)[1] == 401
        assert pool.call(read_args(authorization='Bearer invalid'), timeout=15)[1] == 401
        assert pool.call(args, timeout=15)[1] == 200
        login_args = ('POST', '/api/auth/login', '', json.dumps({
            'login_name':'synthetic-b', 'password':'synthetic-password-only', 'household_id':1}).encode(),
            '', '', False, 'application/json')
        assert not accepts(login_args) and accepts(login_args, allow_login=True)
        assert pool.call(login_args, timeout=15)[1] == 200
        invalid = list(login_args)
        invalid[3] = json.dumps({'login_name':'synthetic-b','password':'wrong','household_id':1}).encode()
        assert pool.call(tuple(invalid), timeout=15)[1] == 401
        assert pool.call(login_args, timeout=15)[1] == 200
        assert pool.workers[0].process.pid == pid
        print(f'synthetic inventory: spawn={spawn_ms:.1f}ms warm={warm_ms:.1f}ms')
    finally:
        pool.close()


@pytest.mark.parametrize('data', [
    ('POST', '/api/recommendations', '', b'', '', '', False, 'application/json'),
    read_args('/api/unknown'),
    ('GET', '/api/data/inventory', '', b'body', '', '', False, 'application/json'),
])
def test_read_pool_cannot_dispatch_writes_or_unknown_routes(data):
    assert not accepts(data)
    with pytest.raises(ValueError):
        ReadPool(size=1).call(data, timeout=1)


@pytest.mark.parametrize('path', [
    '/api/meal-reminders', '/api/members', '/api/households', '/api/fridges/latest-photos',
    '/api/fridges/inventory-photos',
    '/api/households/A-01357/members', '/api/meal-records/ME-05555/feedback',
    '/api/meal-records/00000000-0000-0000-0000-000000000001',
    '/api/cooking-sessions/00000000-0000-0000-0000-000000000001',
    '/api/recipes/10000recipe:1003235/instructions',
])
def test_additional_reads_reuse_process_without_accepting_writes(path):
    args = read_args(path)
    assert accepts(args)
    assert not accepts(('POST', *args[1:]))
    assert not accepts(read_args(path + '/invalid!'))


@pytest.mark.parametrize('request_id', [str(uuid4()), 'RC000052'])
def test_inspect_reuses_read_worker_without_accepting_preparation_writes(request_id):
    path = f'/api/recommendations/{request_id}/preparation'
    payload = {'action': 'inspect', 'target': 'source', 'recipe_id': '10000recipe:1003235'}

    def request(body):
        return ('POST', path, '', json.dumps(body).encode(), 'Bearer synthetic', '', False, 'application/json')

    assert accepts(request(payload))
    assert not accepts(request({**payload, 'action': 'confirm'}))
    assert not accepts(request({**payload, 'action': 'foods'}))
    assert not accepts(request({**payload, 'target': 'alternative'}))
    assert not accepts(request({**payload, 'preparation_token': 'token'}))
    assert not accepts(request({**payload, 'recipe_id': None}))
    assert not accepts(('POST', path, '', b'invalid json', '', '', False, 'application/json'))


def test_pool_queue_time_counts_toward_deadline():
    pool = ReadPool(size=1)
    taken = pool.available.get_nowait()
    try:
        with pytest.raises(TimeoutError):
            pool.call(read_args(), timeout=.01)
    finally:
        pool.available.put_nowait(taken)
        pool.close()


def test_preparation_only_can_use_extended_gpu_read_deadline(monkeypatch):
    pool = ReadPool(size=1)
    windows = []
    monkeypatch.setattr(pool.workers[0], 'call', lambda data, timeout: windows.append(timeout))
    prepare = ('POST', '/api/recommendations/RC000052/preparation', '',
               b'{"action":"inspect","recipe_id":"10000recipe:1003235"}', '', '', False, 'application/json')
    pool.call(prepare, timeout=90)
    pool.call(prepare, timeout=60)
    pool.call(read_args(), timeout=90)
    assert 59 < windows[0] <= 60
    assert all(29 < window <= 30 for window in windows[1:])


def test_timed_out_read_process_is_discarded(monkeypatch):
    worker = ReadWorker()
    class Process:
        def __init__(self): self.alive = True
        def is_alive(self): return self.alive
        def terminate(self): self.alive = False
        def join(self, **kwargs): pass
        def close(self): pass
    worker.process = Process()
    worker.pipe = SimpleNamespace(send=lambda data: None, poll=lambda timeout: False, close=lambda: None)
    with pytest.raises(TimeoutError):
        worker.call(read_args(), .01)
    assert worker.process is worker.pipe is None


def test_historical_report_batches_duplicate_and_missing_sessions():
    account, session = str(uuid4()), str(uuid4())
    item = {'cooking_session_id': session, 'quantity_type': 'servings', 'quantity': 1,
            'estimate': {'policy_version': LEGACY_NUTRITION_POLICY, 'ratio': .25}}
    rows = [{'items': [deepcopy(item)]} for _ in range(120)]
    calls = []
    def execute(sql, params):
        calls.append((sql, params))
        return []  # Missing is cached too, never borrowed from another account.
    repo = SimpleNamespace(account_id=account, db=SimpleNamespace(execute=execute))
    preload_legacy_estimates(repo, rows)
    for row in rows:
        assert legacy_recipe_estimate(repo, row['items'][0]) == item
    assert len(calls) == 1
    assert calls[0][1] == (account, session)
    assert 'c.account_id=?' in calls[0][0]
    other = SimpleNamespace(account_id=str(uuid4()), db=repo.db)
    assert not hasattr(other, '_legacy_estimate_rows')


def test_report_without_legacy_items_adds_no_database_queries():
    repo = SimpleNamespace(db=SimpleNamespace(execute=lambda *_: pytest.fail('unneeded SQL')))
    preload_legacy_estimates(repo, [{'items': [{'name': 'current snapshot'}]}])


def test_batched_history_preserves_published_nutrition_and_existing_values():
    from app.services.lg_kini_cooking_review import KEY
    account, session = str(uuid4()), str(uuid4())
    ref = {'id': 'public:recipe', 'version': '1'}
    lines = [{'ingredient_id': 'ingredient:bean', 'quantity_g': 100}]
    item = {'id': str(uuid4()), 'name': 'synthetic meal', 'cooking_session_id': session,
            'recipe_ref': ref, 'quantity_type': 'servings', 'quantity': 1, 'ingredients': lines,
            'estimate': {'policy_version': LEGACY_NUTRITION_POLICY, 'ratio': .25},
            'nutrition': {'protein_g': {'status': 'calculated', 'amount': 7}}}
    row = {'id': session, 'recipe_ref': ref, 'planned_servings': 4,
           'ingredients': [{KEY: {'changes': []}}], 'candidates': [{
               'recipe_ref': ref, 'servings': 1, 'ingredients': lines,
               'nutrition_per_serving': {'energy_kcal': 120, 'protein_g': 10}}]}
    class Result(list):
        def fetchone(self): return self[0]
    calls = []
    def execute(sql, params):
        calls.append(sql)
        return Result([row])
    repo = SimpleNamespace(account_id=account, db=SimpleNamespace(execute=execute))
    original = legacy_recipe_estimate(repo, item)
    preload_legacy_estimates(repo, [{'items': [item]}])
    batched = legacy_recipe_estimate(repo, item)
    assert batched == original
    assert batched['nutrition']['energy_kcal']['amount'] == 120
    assert batched['nutrition']['protein_g']['amount'] == 7
    assert batched['estimate']['nutrition_source'] == 'published_recipe_fallback'
    assert len(calls) == 2  # Original + batch; hydration adds no query.


def test_ranking_transport_reuses_connections_without_cookies_or_thread_sharing():
    from app.services.ai.http_transport import ranking_transport, close_transports
    with ranking_transport(10) as first:
        first.cookies.set('synthetic', 'must-not-survive')
    with ranking_transport(5) as second:
        assert second is first
        assert not second.cookies
    clients = []
    def other_thread():
        with ranking_transport(10) as client:
            clients.append(client)
    thread = threading.Thread(target=other_thread)
    thread.start(); thread.join()
    assert clients[0] is not first
    close_transports()
    assert first.is_closed and clients[0].is_closed


def test_persistent_read_dispatch_is_explicit_and_retains_no_store(monkeypatch):
    import app.b_runtime as runtime
    from app.services import read_request_worker
    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    monkeypatch.setenv('KINI_PERSISTENT_READS', '1')
    monkeypatch.setattr(runtime, 'settings', lambda: ('synthetic-fake', 'synthetic-sqlite', 20))
    calls = []
    monkeypatch.setattr(read_request_worker.pool, 'call',
        lambda args, **kwargs: (calls.append(args) or ({'status': 'synthetic'}, 200, [])))
    monkeypatch.setattr(runtime, 'bounded', lambda *args: pytest.fail('unexpected spawn'))
    client = runtime.create_app().test_client()
    response = client.get('/api/reports/nutrition',
        headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls[0][4] == 'Bearer synthetic'
    response = client.post(f'/api/recommendations/{uuid4()}/preparation',
        json={'action': 'inspect', 'recipe_id': 'recipe:synthetic'}, headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls[1][0] == 'POST'


@pytest.mark.parametrize('inventory_scope', [False, True])
def test_persistent_speech_reuses_authorization_without_forwarding_audio(monkeypatch, inventory_scope):
    from app import b_runtime as runtime
    from app.services import local_speech_worker, read_request_worker

    for key in ('KINI_PERSISTENT_SPEECH', 'KINI_PERSISTENT_READS'):
        monkeypatch.setenv(key, '1')
    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    monkeypatch.setattr(runtime, 'settings', lambda: ('rules-only', 'synthetic-sqlite', 20))
    monkeypatch.setattr(runtime, 'bounded', lambda *args: pytest.fail('unexpected spawn'))
    request_id = str(uuid4())
    query = 'scope=inventory' if inventory_scope else f'request_id={request_id}'
    source = {'scope': 'inventory'} if inventory_scope else {'source_request_id': request_id}
    speech = []

    def authorize(args, *, timeout):
        assert read_request_worker.accepts(args)
        assert args[:4] == ('speech_authorize', '/api/recommendations/transcribe', query, b'authorize')
        if args[4] != 'Bearer synthetic':
            return {'error': '다시 로그인해 주세요.'}, 401, []
        return {**source, 'transcript': '__authorized__'}, 200, []

    def transcribe(operation, audio, *, timeout):
        speech.append((operation, audio))
        return '합성 테스트 전사'

    monkeypatch.setattr(read_request_worker.pool, 'call', authorize)
    monkeypatch.setattr(local_speech_worker.worker, 'call', transcribe)
    client = runtime.create_app().test_client()
    path = f'/api/recommendations/transcribe?{query}'
    denied = client.post(path, data=b'test-audio', content_type='audio/wav')
    assert denied.status_code == 401 and not speech
    response = client.post(path, data=b'test-audio', content_type='audio/wav', headers={'Authorization': 'Bearer synthetic'})
    assert response.status_code == 200
    assert response.json == {**source, 'transcript': '합성 테스트 전사'}
    assert speech == [('transcribe', b'test-audio')]
