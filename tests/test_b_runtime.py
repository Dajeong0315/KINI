import os
import time
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.b_runtime import bounded, create_app, internal_app, settings
from app.services.ai.privacy_gateway import PrivacyGateway
from app.services.ai.recommendation_chain import enrich_with_ai
from app.services.ai.openai_client import OpenAIClientError
from scripts.scenarios.b_synthetic_store import prepare


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    path = tmp_path / 'synthetic.sqlite3'
    prepare(path, 'synthetic-b', 'synthetic-password-only')
    monkeypatch.setenv('KINI_DB_PATH', str(path))
    monkeypatch.setenv('KINI_B_STORAGE', 'synthetic-sqlite')
    monkeypatch.setenv('KINI_B_AI_MODE', 'synthetic-fake')
    monkeypatch.setenv('KINI_SEED_DEMO', '0')
    monkeypatch.delenv('KINI_B_MEAL_FEEDBACK_ENABLED', raising=False)
    monkeypatch.delenv('KINI_MEAL_FEEDBACK_OPTIONS_FILE', raising=False)
    for key in ('LANGCHAIN_TRACING', 'LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING'):
        monkeypatch.delenv(key, raising=False)
    return path


def login(client, name='synthetic-b', household=1):
    response = client.post('/api/auth/login', json={'login_name': name,
        'password': 'synthetic-password-only', 'household_id': household})
    assert response.status_code == 200, response.json
    return {'Authorization': 'Bearer ' + response.json['access_token']}


def payload(**changes):
    return {'household_id': 1, 'participant_ids': [1, 3], 'meal_type': 'dinner', **changes}


def test_demo_account_login_resolves_only_a_single_authorized_household(store, monkeypatch):
    from app.services import local_identity
    from app.services.recommendation_repository import open_db

    credentials = {'login_name': 'synthetic-b', 'password': 'synthetic-password-only'}
    client = create_app().test_client()
    assert client.post('/api/auth/login', json=credentials).status_code == 400

    monkeypatch.setenv('KINI_B_DEMO_ACCOUNT_LOGIN', '1')
    client = create_app().test_client()
    assert b'window.KINI_DEMO_ACCOUNT_LOGIN=true' in client.get('/mobile').data
    assert client.post('/api/auth/login', json={**credentials, 'household_id': None}).status_code == 400
    assert client.post('/api/auth/login', json={**credentials, 'password': 'wrong'}).status_code == 401
    response = client.post('/api/auth/login', json=credentials)
    assert response.status_code == 200
    assert response.json['household_id'] == 1
    headers = {'Authorization': 'Bearer ' + response.json['access_token']}
    assert client.get('/api/households/2/members', headers=headers).status_code == 403
    other = client.post('/api/auth/login', json={**credentials, 'login_name': 'synthetic-b-other'})
    assert other.status_code == 200
    assert other.json['household_id'] == 2

    with closing(open_db()) as db:
        with db:
            account = local_identity.authenticate_account(db, credentials['login_name'], credentials['password'])
            db.execute('INSERT INTO account_households VALUES (?,?,?)', (account['id'], 2, 'owner'))
        local_identity.create_account(db, 'no-household', credentials['password'])

    assert client.post('/api/auth/login', json=credentials).status_code == 401
    assert client.post('/api/auth/login', json={**credentials, 'login_name': 'no-household'}).status_code == 401
    assert login(client)


def test_demo_composition_flag_reaches_screen_only_when_enabled(store, monkeypatch):
    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    app = create_app()
    client = app.test_client()
    monkeypatch.setenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION', '1')
    assert b'window.KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION=true' in client.get('/').data
    monkeypatch.delenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION')
    assert b'window.KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION=true' not in client.get('/').data


def test_ingredient_images_serve_catalog_bytes_at_existing_inventory_urls(store, monkeypatch):
    from app.services import ingredient_images

    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    app = create_app()
    static = Path(app.static_folder) / 'images' / 'ingredients'
    packaged = (static / 'onion.webp').read_bytes()
    catalog = (static / 'carrot.webp').read_bytes()
    catalog_only = (static / 'broccoli.webp').read_bytes()
    onion = '/static/images/ingredients/onion.webp'
    new_ingredient = '/static/images/ingredients/test-catalog-only.webp'
    assert not (static / Path(new_ingredient).name).exists()
    rows = {}
    closed = []
    transferred = []

    def execute(query, params):
        assert 'CASE WHEN pg_catalog.sha256(image_bytes)=?::bytea' in query
        packaged_hash, path = params
        data = rows.get(path)
        if data is None:
            return SimpleNamespace(fetchone=lambda: None)
        result = None if sha256(data).digest() == packaged_hash else data
        transferred.append(0 if result is None else len(result))
        return SimpleNamespace(fetchone=lambda: {'image_bytes': result})

    monkeypatch.setattr(ingredient_images, 'connect_postgres',
                        lambda: SimpleNamespace(execute=execute, close=lambda: closed.append(True)))
    with app.test_client() as client:
        original = client.get(onion)
        assert original.data == packaged
        rows[onion] = memoryview(packaged)
        matched = client.get(onion)
        assert matched.status_code == 200
        assert matched.data == packaged
        assert client.get(onion, headers={'If-None-Match': matched.headers['ETag']}).status_code == 304
        assert transferred == [0, 0]
        rows.update({onion: memoryview(catalog), new_ingredient: memoryview(catalog_only)})
        for path, expected in ((onion, catalog), (new_ingredient, catalog_only)):
            image = client.get(path, headers={'If-None-Match': matched.headers['ETag']})
            assert image.status_code == 200
            assert image.mimetype == 'image/webp'
            assert image.data == expected
            assert client.get(path, headers={'If-None-Match': image.headers['ETag']}).status_code == 304
        assert client.get('/static/images/ingredients/unknown.webp').status_code == 404
        assert len(closed) == 8
        assert client.get('/static/images/ingredients/credits.html').status_code == 200
        assert len(closed) == 8
        thumbnail_path = '/static/images/ingredient-thumbnails/onion.webp'
        thumbnail = client.get(thumbnail_path)
        assert thumbnail.status_code == 200 and thumbnail.data == packaged
        assert thumbnail.cache_control.public and thumbnail.cache_control.max_age == 86400
        assert client.get(thumbnail_path, headers={'If-None-Match': thumbnail.headers['ETag']}).status_code == 304
        assert len(closed) == 8


def test_lg_conversation_delete_dispatch_and_opt_in_screen(monkeypatch):
    import app.b_runtime as runtime
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    monkeypatch.setenv('KINI_VOICE_TEXT_STORAGE','1')
    monkeypatch.setenv('KINI_VOICE_RETENTION_READY','1')
    monkeypatch.setattr(runtime,'settings',lambda:('synthetic-fake','synthetic-sqlite',20))
    calls=[]
    monkeypatch.setattr(runtime,'bounded',lambda operation,args,budget:(calls.append((operation,args)) or ({'deleted':True},200)))
    client=runtime.create_app().test_client()
    assert 'window.KINI_VOICE_TEXT_STORAGE=true' in client.get('/mobile').text
    sid='10000000-0000-4000-8000-000000000099'
    assert client.delete('/api/recommendation-conversations/'+sid).json['deleted']
    assert calls[-1][1][0]=='DELETE'
    monkeypatch.delenv('KINI_VOICE_RETENTION_READY')
    assert 'window.KINI_VOICE_TEXT_STORAGE=true' not in client.get('/mobile').text


def test_lg_conversation_status_and_end_remain_available_during_inference(monkeypatch):
    import app.b_runtime as runtime
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    monkeypatch.setattr(runtime,'settings',lambda:('synthetic-fake','synthetic-sqlite',20))
    sid='10000000-0000-4000-8000-000000000099'
    path='/api/recommendation-conversations/'+sid+'/turns'
    client=runtime.create_app().test_client()
    def dispatch(operation,args,budget):
        if args[0]=='POST' and b'refine' in args[3]:
            assert client.post(path,json={'action':'refine'}).status_code==503
            assert client.post(path,json={'action':'end'}).status_code==200
            assert client.get('/api/recommendation-conversations/'+sid).status_code==200
        return {'status':'synthetic'},200
    monkeypatch.setattr(runtime,'bounded',dispatch)
    assert client.post(path,json={'action':'refine'}).status_code==200


def test_lg_conversation_confirmation_uses_recommendation_deadline(monkeypatch):
    import app.b_runtime as runtime
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    monkeypatch.setattr(runtime,'settings',lambda:('synthetic-fake','synthetic-sqlite',60))
    deadlines=[]
    monkeypatch.setattr(runtime,'bounded',lambda operation,args,budget:(deadlines.append(budget) or ({'status':'synthetic'},200)))
    client=runtime.create_app().test_client()
    path='/api/recommendation-conversations/10000000-0000-4000-8000-000000000099/turns'
    assert client.post(path,json={'action':'refine'}).status_code==200
    assert client.post(path,json={'action':'confirm'}).status_code==200
    assert client.post('/api/recommendations',json={}).status_code==200
    assert deadlines==[35,60,60]


def test_voice_body_has_a_separate_limit_and_authenticated_scope(store):
    app=internal_app('synthetic-fake')
    calls=[]
    app.config['B_STT_TRANSCRIBER']=lambda data:(calls.append(len(data)) or '20분으로')
    client=app.test_client();headers=login(client)
    rec=client.post('/api/recommendations',json=payload(),headers=headers).json
    path=f"/api/recommendations/transcribe?request_id={rec['request_id']}"
    result=client.post(path,headers=headers,data=b'x'*20000,content_type='audio/webm')
    assert result.status_code==200 and calls==[20000]
    assert client.post(path,headers=headers,data=b'x'*(2*1024*1024+1),content_type='audio/webm').status_code==413
    assert client.post('/api/recommendations/refine',headers=headers,json={'text':'x'*20000}).status_code==413


def test_voice_dispatch_forwards_binary_type_and_uses_a_fifteen_second_deadline(store,monkeypatch):
    import app.b_runtime as runtime
    monkeypatch.setenv('KINI_B_DEADLINE_SECONDS','35')
    captured=[]
    def fake(operation,args,budget):
        captured.append((operation,args,budget))
        return {'source_request_id':1,'transcript':'20분으로'},200
    monkeypatch.setattr(runtime,'bounded',fake)
    client=create_app().test_client()
    result=client.post('/api/recommendations/transcribe?request_id=1',data=b'a'*20000,
        content_type='audio/webm;codecs=opus',headers={'Authorization':'Bearer synthetic'})
    assert result.status_code==200
    operation,args,budget=captured[0]
    assert operation=='http' and budget==15
    assert args[2]=='request_id=1' and args[3]==b'a'*20000 and args[7]=='audio/webm;codecs=opus'
    assert client.post('/api/recommendations',data=b'x'*20000,content_type='application/json').status_code==413
    assert len(captured)==1


def test_quantity_preview_and_capacity_use_b_household_boundary(store):
    client=create_app().test_client();headers=login(client)
    before=client.get('/api/data/inventory',headers=headers).json
    item=before['items'][0]
    preview=client.post('/api/inventory/usage-preview',headers=headers,json={
        'inventory_item_id':item['id'],'quantity':.5,'unit':'팩'})
    assert preview.status_code==200 and preview.json['nutrition_status']=='pending'
    saved=client.put(f"/api/data/inventory/items/{item['id']}/capacity",headers=headers,json={
        'package_capacity':{'amount':1000.,'unit':'ml','per_unit':'팩','source':'package_label','confirmed':True}})
    assert saved.status_code==200 and saved.json['stock_quantity_unchanged']
    after=client.get('/api/data/inventory',headers=headers).json
    assert [i['quantity_g'] for i in before['items']]==[i['quantity_g'] for i in after['items']]
    assert client.put(f"/api/data/inventory/items/{item['id']}/capacity",json={}).status_code==401


def test_substitution_resource_routes_keep_household_scope(store, monkeypatch):
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE', 'legacy')
    client = internal_app('synthetic-fake').test_client()
    headers = login(client)
    body = payload(participant_ids=[3])
    rec = client.post('/api/recommendations', json=body, headers=headers).json
    meal = client.post('/api/meal-sessions', json=body, headers=headers).json
    created = client.post('/api/cooking-sessions', headers=headers, json={
        'meal_session_id': meal['session_id'], 'recommendation_request_id': rec['request_id'], 'recipe_id': 2})
    assert created.status_code == 201
    base = f"/api/cooking-sessions/{created.json['id']}/substitutions"
    foreign = login(client, 'synthetic-b-other', 2)
    for suffix in ('', '/apply', '/evidence'):
        assert client.post(base + suffix, json={'source_ingredient_id': 4}, headers=foreign).status_code == 403
        assert client.post(base + suffix, json={'source_ingredient_id': 4}).status_code == 401
    own = client.post(base, json={'source_ingredient_id': 4}, headers=headers)
    assert own.status_code == 200 and own.json['status'] == 'no_verified_substitution'


def test_family_planning_routes_require_matching_household_before_ai(store):
    client=internal_app('synthetic-fake').test_client()
    foreign=login(client,'synthetic-b-other',2)
    body={'household_id':1,'participant_ids':[1],'recipe_id':1}
    for path in ('/api/meal-plans/adjustments','/api/meal-plans/substitutions'):
        assert client.post(path,json=body).status_code==401
        assert client.post(path,json=body,headers=foreign).status_code==403


def test_bounded_authenticated_smoke_and_readiness(store):
    client = create_app().test_client()
    assert client.get('/health/live').json['status'] == 'alive'
    ready = client.get('/health/ready')
    assert ready.status_code == 200, ready.json
    assert ready.json['external_ai'] == 'fake'
    assert client.post('/api/recommendations', json=payload()).status_code == 401
    assert client.post('/api/auth/login', json={'login_name': 'synthetic-b',
        'password': 'wrong', 'household_id': 1}).status_code == 401
    headers = login(client)
    result = client.post('/api/recommendations', json=payload(), headers=headers)
    assert result.status_code == 201 and result.json['status'] == 'recommendations_available', result.json
    assert result.json['recommendations']
    saved = client.get('/api/recommendations/' + str(result.json['request_id']), headers=headers)
    assert saved.json['recommendations'] == result.json['recommendations']
    assert result.headers['Cache-Control'] == 'no-store'
    assert client.post('/api/voice/recommendations', headers=headers).status_code == 404


def test_profile_edit_through_b_runtime_survives_new_login(store):
    app = create_app()
    client = app.test_client()
    headers = login(client)
    profile = client.post('/api/households/1/members', headers=headers,
                          json={'name': '합성 프로필', 'age': 31})
    assert profile.status_code == 201, profile.json
    member_id = profile.json['id']
    route = f'/api/households/1/members/{member_id}'
    changes = {'age': 32, 'allergies': ['닭고기'], 'dislikes': ['당근']}
    assert client.patch(route, json=changes).status_code == 401
    foreign = login(client, 'synthetic-b-other', 2)
    assert client.patch(route, headers=foreign, json=changes).status_code == 403
    updated = client.patch(route, headers=headers, json=changes)
    assert updated.status_code == 200, updated.json
    fresh_client = app.test_client()
    household = fresh_client.get('/api/households/1', headers=login(fresh_client))
    saved = next(member for member in household.json['members'] if member['id'] == member_id)
    assert saved == updated.json
    assert saved['age'] == 32
    assert saved['allergies'] == ['닭고기']
    assert saved['preferences'] == [{'kind': 'dislike', 'value': '당근'}]


def test_bounded_vision_pending_reject_and_foreign_household(store):
    from uuid import uuid4
    client = create_app().test_client()
    headers = login(client)
    event = client.post('/api/data/inventory/events', headers=headers, json={
        'source': 'yolo', 'client_event_id': str(uuid4()), 'action': 'stock_in',
        'detected_label': 'Unknown'})
    assert event.status_code == 200 and event.json['requires_confirmation']
    event_id = event.json['event_id']
    snapshot = client.get('/api/data/inventory', headers=headers).json
    assert snapshot['pending_events'] == [event.json]
    assert client.post(f'/api/data/inventory/events/{event_id}/reject').status_code == 401
    other = login(client, 'synthetic-b-other', 2)
    assert client.get('/api/data/inventory', headers=other).json['pending_events'] == []
    assert client.post(f'/api/data/inventory/events/{event_id}/reject', headers=other).status_code == 404
    rejected = client.post(f'/api/data/inventory/events/{event_id}/reject', headers=headers)
    assert rejected.status_code == 200 and rejected.json['status'] == 'rejected'
    assert client.post(f'/api/data/inventory/events/{event_id}/reject', headers=headers).status_code == 200
    assert client.get('/api/data/inventory', headers=headers).json['pending_events'] == []


def test_household_and_object_boundaries(store):
    client = internal_app('synthetic-fake').test_client()
    headers = login(client)
    foreign = login(client, 'synthetic-b-other', 2)
    created = client.post('/api/recommendations', json=payload(), headers=headers).json
    assert client.get('/api/recommendations/' + str(created['request_id']), headers=foreign).status_code == 403
    assert client.post('/api/recommendations', json=payload(household_id=2), headers=headers).status_code == 403
    assert client.get('/api/members?household_id=1', headers=foreign).status_code == 403
    assert client.get('/api/members', headers=foreign).status_code == 400
    assert client.post('/api/recommendations', json=payload(participant_ids=[99]), headers=headers).status_code == 400


@pytest.mark.parametrize('source', [{'name': 'synthetic-private'}, {'text': 'raw-input'},
    {'desired_menu': '010-1234-5678'}, {'excluded_ingredients': ['김민지']}])
def test_source_block_never_calls_external(store, monkeypatch, source):
    from app.services.ai.runtime_inspector import SyntheticPrivacyInspector
    from app.services.ai.openai_client import FakeOpenAIRecommendationClient
    def forbidden(*args):
        pytest.fail('AI was called for blocked source')
    monkeypatch.setattr(SyntheticPrivacyInspector, 'inspect', forbidden)
    monkeypatch.setattr(FakeOpenAIRecommendationClient, 'explain', forbidden)
    client = internal_app('synthetic-fake').test_client()
    response = client.post('/api/recommendations', json=payload(**source), headers=login(client))
    assert response.json['status'] == 'privacy_blocked' and response.json['recommendations'] == []


@pytest.mark.parametrize('behavior,expected', [('raise', 'api_error'), ('missing', 'api_error'),
    ('invalid', 'api_error'), ('reject', 'privacy_blocked')])
def test_required_inspection_fail_closed(store, behavior, expected):
    from app.services.recommendation_repository import open_db
    from app.services.recommendation_engine import recommend
    class Inspector:
        def inspect(self, value):
            if behavior == 'raise':
                raise TimeoutError('sensitive exception must never escape')
            return None if behavior == 'invalid' else False
    class External:
        def explain(self, value):
            pytest.fail('External called after failed inspection')
    with closing(open_db()) as db:
        rules = recommend(db, payload(), persist=False)
    gateway = PrivacyGateway(None if behavior == 'missing' else Inspector(), required=True)
    result = enrich_with_ai(payload(), rules, gateway=gateway, client=External())
    assert result['status'] == expected and result['recommendations'] == []


def test_external_failure_no_candidates_and_sanitized_logs(store, monkeypatch, caplog):
    from app.services.ai.openai_client import FakeOpenAIRecommendationClient
    def fail(*args):
        raise OpenAIClientError('sk-SENSITIVE-EXCEPTION')
    monkeypatch.setattr(FakeOpenAIRecommendationClient, 'explain', fail)
    client = internal_app('synthetic-fake').test_client()
    response = client.post('/api/recommendations', json=payload(), headers=login(client))
    assert response.json['status'] == 'api_error' and response.json['recommendations'] == []
    assert 'SENSITIVE' not in str(response.json) + caplog.text


def test_inspector_cannot_modify_wire_payload(store):
    from app.services.recommendation_repository import open_db
    from app.services.recommendation_engine import recommend
    class Inspector:
        def inspect(self, value):
            value['token'] = 'must-not-leave'
            return True
    with closing(open_db()) as db:
        rules = recommend(db, payload(), persist=False)
    decision = PrivacyGateway(Inspector(), required=True).prepare(payload(), rules)
    assert decision.status == 'allowed' and 'token' not in decision.payload


def test_configuration_rejects_implicit_mode_and_tracing(store, monkeypatch):
    monkeypatch.delenv('KINI_B_AI_MODE')
    with pytest.raises(RuntimeError):
        settings()
    monkeypatch.setenv('KINI_B_AI_MODE', 'synthetic-fake')
    monkeypatch.setenv('LANGSMITH_TRACING', 'true')
    with pytest.raises(RuntimeError):
        settings()


def test_wall_deadline_kills_worker(store):
    # Spawn/import and request work cannot finish in zero time. Verify the hard
    # boundary returns no candidates and leaves no child alive (including on Linux).
    import multiprocessing
    started = time.monotonic()
    result, status = bounded('ready', None, 0)
    assert status == 504 and result['recommendations'] == []
    assert time.monotonic() - started < 2
    assert not multiprocessing.active_children()


def test_deadline_has_bounded_headroom_below_client_wait(store, monkeypatch):
    from app.b_runtime import failure
    monkeypatch.setenv('KINI_B_DEADLINE_SECONDS', '60')
    assert settings()[2] == 60
    monkeypatch.setenv('KINI_B_DEADLINE_SECONDS', '90')
    assert settings()[2] == 90
    for invalid in ('91', 'nan', '0'):
        monkeypatch.setenv('KINI_B_DEADLINE_SECONDS', invalid)
        with pytest.raises(RuntimeError): settings()
    result = failure('deadline_exceeded')
    assert result['ai_error_code'] == 'deadline_exceeded'
    assert '시간' in result['message']
    assert result['recommendations'] == []


def test_model_mode_does_not_silently_use_fake(store, monkeypatch):
    monkeypatch.setenv('KINI_B_AI_MODE', 'synthetic-ollama')
    monkeypatch.setenv('OLLAMA_MODEL', 'missing-synthetic-model-for-test')
    response = create_app().test_client().get('/health/ready')
    assert response.status_code in (503, 504)
    assert response.json['recommendations'] == []


def test_explicit_rules_mode_uses_no_models_and_is_labelled(store, monkeypatch):
    monkeypatch.setenv('KINI_B_AI_MODE', 'rules-only')
    monkeypatch.delenv('OLLAMA_MODEL', raising=False)
    from app.services.ai.openai_client import FakeOpenAIRecommendationClient, HttpOpenAIRecommendationClient
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    def forbidden(*args, **kwargs):
        raise AssertionError('Rules-only must not invoke fake or real AI')
    monkeypatch.setattr(FakeOpenAIRecommendationClient, 'explain', forbidden)
    monkeypatch.setattr(HttpOpenAIRecommendationClient, 'explain', forbidden)
    monkeypatch.setattr(OllamaPrivacyInspector, 'inspect', forbidden)
    assert settings()[0] == 'rules-only'
    client = internal_app('rules-only').test_client()
    response = client.post('/api/recommendations', json=payload(), headers=login(client))
    assert response.status_code == 201 and response.json['status'] == 'recommendations_available'
    assert response.json['ai_status'] == 'disabled' and response.json['ai_mode'] == 'rules-only'
    assert 'ai_explanation' not in response.json


def test_postgres_rules_mode_does_not_require_paid_ai(store, monkeypatch):
    monkeypatch.setenv('KINI_B_STORAGE', 'postgres')
    monkeypatch.setenv('KINI_DB_BACKEND', 'postgres')
    monkeypatch.setenv('KINI_B_AI_MODE', 'rules-only')
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('KINI_B_EXTERNAL_APPROVED', raising=False)
    monkeypatch.delenv('OLLAMA_MODEL', raising=False)
    assert settings()[0:2] == ('rules-only', 'postgres')
    monkeypatch.setenv('KINI_B_AI_MODE', 'synthetic-ollama')
    with pytest.raises(RuntimeError):
        settings()


def test_screen_reads_do_not_compete_for_the_model_gate(store, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import app.b_runtime as runtime
    entered,release=threading.Event(),threading.Event()
    def work(operation,args,budget):
        if operation=='http' and args[0:2]==('POST','/api/recommendations'):
            entered.set()
            assert release.wait(5)
        return {'status':'synthetic_test'},200
    monkeypatch.setattr(runtime,'bounded',work)
    app=create_app()
    with ThreadPoolExecutor() as pool:
        pending=pool.submit(lambda:app.test_client().post('/api/recommendations',json={}))
        try:
            assert entered.wait(5)
            assert app.test_client().get('/api/data/inventory').status_code==200
            assert app.test_client().post('/api/recommendations',json={}).status_code==503
        finally:
            release.set()
        assert pending.result().status_code==200


@pytest.mark.parametrize('fault', ['error', 'timeout'])
def test_deployed_synthetic_fault_switch(store, monkeypatch, fault):
    monkeypatch.setenv('KINI_B_SYNTHETIC_EXTERNAL_FAULT', fault)
    client = create_app().test_client()
    headers = login(client)
    response = client.post('/api/recommendations', json=payload(), headers=headers)
    assert response.json['status'] == 'api_error' and response.json['recommendations'] == []
    with closing(__import__('sqlite3').connect(store)) as db:
        assert db.execute('SELECT COUNT(*) FROM recommendation_candidates').fetchone()[0] == 0


def test_slow_request_is_cancelled_without_late_saved_candidates(store, monkeypatch):
    import multiprocessing
    monkeypatch.setenv('KINI_B_SYNTHETIC_EXTERNAL_FAULT', 'timeout')
    client = create_app().test_client()
    headers = login(client)
    monkeypatch.setenv('KINI_B_DEADLINE_SECONDS', '1')
    started = time.monotonic()
    response = create_app().test_client().post('/api/recommendations', json=payload(), headers=headers)
    assert response.status_code == 504 and response.json['recommendations'] == []
    assert time.monotonic() - started < 2
    assert not multiprocessing.active_children()
    with closing(__import__('sqlite3').connect(store)) as db:
        assert db.execute('SELECT COUNT(*) FROM recommendation_requests').fetchone()[0] == 0


def test_b_cooking_preserves_a_confirmed_outflow_contract(store):
    from uuid import uuid4
    from app.services.recommendation_repository import open_db
    from app.services import inventory_events
    client = internal_app('synthetic-fake').test_client()
    headers = login(client)
    token = headers['Authorization'][7:]
    req = payload(participant_ids=[3])
    rec = client.post('/api/recommendations', json=req, headers=headers).json
    meal = client.post('/api/meal-sessions', json=req, headers=headers).json
    session = client.post('/api/cooking-sessions', json={'meal_session_id': meal['session_id'],
        'recommendation_request_id': rec['request_id'], 'recipe_id': 2}, headers=headers)
    assert session.status_code == 201, session.json
    sid = session.json['id']
    body = {'confirmed': True, 'eaten_at': '2026-11-27T10:00:00+09:00',
            'items': [{'member_id': 3, 'servings': 1}], 'inventory_event_ids': []}
    assert client.post(f'/api/cooking-sessions/{sid}/complete', json=body, headers=headers).status_code == 409
    events = []
    with closing(open_db()) as db:
        for item in session.json['ingredients']:
            name = db.execute('SELECT name FROM ingredients WHERE id=?', (item['ingredient_id'],)).fetchone()[0]
            event = inventory_events.ingest(db, token, {'client_event_id': str(uuid4()),
                'source': 'manual', 'action': 'stock_out', 'detected_label': name, 'confidence': 1.0})
            stock = db.execute('SELECT id FROM inventory_items WHERE household_id=1 AND ingredient_id=? AND quantity_g>=? ORDER BY id', (item['ingredient_id'], item['quantity_g'])).fetchone()
            assert stock is not None
            inventory_events.confirm(db, token, event['event_id'], {
                'inventory_item_id': stock['id'], 'ingredient_id': item['ingredient_id'], 'quantity_g': item['quantity_g']})
            events.append(event['event_id'])
        before = [tuple(row) for row in db.execute('SELECT id,quantity_g FROM inventory_items ORDER BY id')]
    result = client.post(f'/api/cooking-sessions/{sid}/complete', json=body | {'inventory_event_ids': events}, headers=headers)
    assert result.status_code == 201, result.json
    with closing(open_db()) as db:
        assert [tuple(row) for row in db.execute('SELECT id,quantity_g FROM inventory_items ORDER BY id')] == before
    # The screen now reuses A's authenticated event contract. Invalid empty
    # payload is rejected rather than reaching an unimplemented endpoint.
    assert create_app().test_client().post('/api/data/inventory/events', headers=headers).status_code == 400


def test_feedback_disabled_preserves_existing_readiness(store, monkeypatch):
    monkeypatch.setenv('KINI_MEAL_FEEDBACK_OPTIONS_FILE', '/missing/not-loaded-while-disabled.json')
    client = create_app().test_client()
    assert client.get('/health/ready').status_code == 200
    assert client.get('/api/meal-records/201/participants/3/feedback').status_code == 404
    assert client.put('/api/meal-records/201/participants/3/feedback', json={}).status_code == 404


@pytest.mark.parametrize('has_recipe', [True, False])
def test_manre_readiness_checks_public_release_without_a_household(monkeypatch, has_recipe):
    from app import b_runtime
    from app.services import recommendation_repository

    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    monkeypatch.setenv('KINI_RECIPE_SOURCE', '10000recipe')
    monkeypatch.setattr(b_runtime, 'settings', lambda: ('rules-only', 'postgres', 12))
    monkeypatch.setattr(b_runtime.logging, 'disable', lambda level: None)

    def execute(query, params=()):
        if 'FROM sources.active_data_releases' in query:
            assert params == ('10000recipe',)
            return SimpleNamespace(fetchone=lambda: {
                'release_id': 'synthetic-release', 'cache_version': 1,
                'rights_status': 'approved', 'status': 'published',
            })
        if 'FROM public.recipes WHERE release_id=' in query:
            assert params == ('synthetic-release',)
            return SimpleNamespace(fetchone=lambda: (1,) if has_recipe else None)
        return SimpleNamespace(fetchone=lambda: None)

    connection = SimpleNamespace(execute=execute, close=lambda: None)
    monkeypatch.setattr(recommendation_repository, 'connect', lambda: connection)
    replies = []
    b_runtime.child(SimpleNamespace(send=replies.append, close=lambda: None), 'ready', ())
    body, status = replies[0]
    if has_recipe:
        assert status == 200 and body['status'] == 'ready'
    else:
        assert status == 503 and body['ai_error_code'] == 'recipe_catalog_unavailable'


def test_feedback_enabled_missing_schema_is_unready_without_ddl(store, monkeypatch):
    import sqlite3
    monkeypatch.setenv('KINI_B_MEAL_FEEDBACK_ENABLED', '1')
    assert create_app().test_client().get('/health/ready').status_code == 503
    with closing(sqlite3.connect(store)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name='meal_feedback'").fetchone() is None


def test_feedback_bounded_put_approved_codes_and_missing_options(store, monkeypatch):
    from pathlib import Path
    from app.services.recommendation_repository import open_db
    from scripts.database.setup_meal_feedback import install
    monkeypatch.setenv('KINI_B_MEAL_FEEDBACK_ENABLED', '1')
    with closing(open_db()) as db:
        install(db)
        db.execute("INSERT INTO meal_sessions(id,household_id,meal_type) VALUES (201,1,'dinner')")
        db.execute('INSERT INTO meal_session_participants VALUES (201,3)')
        db.execute("INSERT INTO meal_records(id,session_id,recipe_id,eaten_at) VALUES (201,201,2,'2026-11-27T09:00:00Z')")
        db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (201,3,1)')
        db.commit()
    client = create_app().test_client()
    path = '/api/meal-records/201/participants/3/feedback'
    headers = login(client)
    body = {'status': 'submitted', 'expected_revision': 0, 'ratings': {'taste': 'taste_satisfied'}}
    assert client.put(path, json=body).status_code == 401
    missing = client.put(path, json=body, headers=headers)
    assert missing.status_code == 503 and missing.json['code'] == 'feedback_options_unconfigured'
    options = Path(__file__).resolve().parents[1] / 'deploy/api/meal-feedback-options.v1.json'
    monkeypatch.setenv('KINI_MEAL_FEEDBACK_OPTIONS_FILE', str(options))
    assert client.get('/health/ready').status_code == 200
    saved = client.put(path, json=body, headers=headers)
    assert saved.status_code == 200 and saved.json['personalization_status'] == 'ready_for_next_recommendation'
    assert client.put(path, json=body, headers=headers).json == saved.json
    assert client.get(path, headers=headers).json == saved.json
    bad = body | {'expected_revision': 1, 'ratings': {'taste': 'mock_taste_a'}}
    assert client.put(path, json=bad, headers=headers).status_code == 400
    skipped = client.put(path, json={'status': 'skipped', 'expected_revision': 1}, headers=headers)
    assert skipped.status_code == 200 and skipped.json['status'] == 'skipped'
    assert client.put('/api/recommendations', json={}, headers=headers).status_code == 404


def test_feedback_runtime_rejects_reserved_options_file(store, monkeypatch, tmp_path):
    import json
    path = tmp_path / 'invalid-options.json'
    path.write_text(json.dumps({'taste': ['test_taste'], 'seasoning': ['seasoning_balanced'],
                                'difficulty': ['difficulty_easy']}), encoding='utf-8')
    monkeypatch.setenv('KINI_B_MEAL_FEEDBACK_ENABLED', '1')
    monkeypatch.setenv('KINI_MEAL_FEEDBACK_OPTIONS_FILE', str(path))
    with pytest.raises(RuntimeError, match='Invalid approved'):
        internal_app('synthetic-fake')


def test_deployed_ingredient_nutrition_and_categories(store):
    client = create_app().test_client()
    assert client.get('/api/nutrition?ingredient_id=3').status_code == 401
    headers = login(client)
    inventory = client.get('/api/data/inventory', headers=headers).json
    assert all('category' in item for item in inventory['items'])
    result = client.get('/api/nutrition?ingredient_id=3', headers=headers)
    assert result.status_code == 200, result.json
    assert result.json['source'] == '데모 추정치'
    assert result.json['serving_size'] == '100 g'
    assert result.json['energy_kcal'] > 0
    assert client.get('/api/nutrition?ingredient_id=999999', headers=headers).status_code == 404
    for query in ('ingredient_id=-1', 'ingredient_id=3&ingredient_id=4', 'food_name=', 'ingredient_id=3&food_name=당근'):
        assert client.get('/api/nutrition?' + query, headers=headers).status_code == 400


def test_deployed_cookie_restore_logout_and_catalog_routes(store):
    client = create_app().test_client()
    headers = login(client)
    restored = client.get('/api/auth/session')
    assert restored.status_code == 200, restored.json
    assert restored.json['access_token'] == headers['Authorization'][7:]
    assert client.get('/api/data/catalog/recipes', headers=headers).status_code == 200
    assert client.get('/api/data/catalog/recipes/missing', headers=headers).status_code == 404
    logged_out = client.post('/api/auth/logout', json={})
    assert logged_out.status_code == 200
    assert client.get('/api/auth/session').status_code == 401
    assert client.get('/api/data/inventory', headers=headers).status_code == 401


def test_deployed_login_cookie_secure_behind_https_proxy(store):
    client = create_app().test_client()
    response = client.post('/api/auth/login', json={'login_name': 'synthetic-b',
        'password': 'synthetic-password-only', 'household_id': 1},
        headers={'X-Forwarded-Proto': 'https'})
    cookie = response.headers['Set-Cookie']
    assert 'Secure;' in cookie and 'HttpOnly;' in cookie and 'SameSite=Strict' in cookie


def test_deployed_account_onboarding_keeps_token_scopes_separate(store):
    client = create_app().test_client()
    credentials = {'login_name': 'new-synthetic-owner', 'password': 'synthetic-password-only'}
    assert client.post('/api/auth/register', json=credentials).status_code == 201
    account = client.post('/api/auth/account-login', json=credentials)
    assert account.status_code == 200
    headers = {'Authorization': 'Bearer ' + account.json['access_token']}
    assert client.get('/api/data/inventory', headers=headers).status_code == 401
    household = client.post('/api/households', headers=headers, json={'name': 'Synthetic new family'})
    assert household.status_code == 201, household.json
    hid = household.json['id']
    assert any(h['id'] == hid for h in client.get('/api/households', headers=headers).json['households'])
    household_login = client.post('/api/auth/login', json={**credentials, 'household_id': hid})
    household_headers = {'Authorization': 'Bearer ' + household_login.json['access_token']}
    assert client.get(f'/api/households/{hid}/members', headers=household_headers).status_code == 200
    assert client.get('/api/households/1', headers=household_headers).status_code == 403


def test_pre_cooking_research_and_ai_preview_share_gate_but_cache_remains_available(monkeypatch):
    import app.b_runtime as runtime
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    monkeypatch.setattr(runtime,'settings',lambda:('synthetic-fake','synthetic-sqlite',20))
    path='/api/recommendations/10000000-0000-4000-8000-000000000099/pre-cooking-substitutions'
    client=runtime.create_app().test_client()
    def dispatch(operation,args,budget):
        if args[0]=='POST' and b'suggest' in args[3]:
            assert client.post(path,json={'stage':'verify'}).status_code==503
            assert client.post(path,json={'stage':'cache'}).status_code==200
            assert client.post(path+'/preview',json={}).status_code==503
            assert client.post(path,json={'stage':'adapt'}).status_code==503
        return {'status':'synthetic'},200
    monkeypatch.setattr(runtime,'bounded',dispatch)
    assert client.post(path,json={'stage':'suggest'}).status_code==200


@pytest.mark.parametrize('final',[False,True])
def test_worker_progress_keeps_original_deadline_and_only_reports_fixed_stage(monkeypatch,final):
    import app.b_runtime as runtime
    messages=[('recommendation_stage','candidate_loading'),
              ('recommendation_stage','privacy_inspection'),
              ('recommendation_stage','not-an-approved-stage')]
    expected=({'status':'recommendations_available'},201,[])
    if final: messages.append(expected)
    waits=[]
    class Pipe:
        def poll(self,seconds):waits.append(seconds);return bool(messages)
        def recv(self):return messages.pop(0)
        def close(self):pass
    class Process:
        pid=None
        def start(self):pass
    class Context:
        def Pipe(self,**kwargs):return Pipe(),Pipe()
        def Process(self,**kwargs):return Process()
    ticks=iter(i/10 for i in range(30))
    monkeypatch.setattr(runtime.time,'monotonic',lambda:next(ticks))
    monkeypatch.setattr(runtime.mp,'get_context',lambda kind:Context())
    result=runtime.bounded('http',None,2)
    assert all(a>=b for a,b in zip(waits,waits[1:])) and max(waits)<2
    if final:assert result==expected
    else:
        value,status=result
        assert status==504 and value['ai_error_code']=='deadline_exceeded'
        assert value['processing_stage']=='privacy_inspection'
        assert 'not-an-approved-stage' not in str(value)
        assert value['recommendations']==[]


def test_speech_startup_loads_only_when_enabled_and_failure_leaves_api_available(monkeypatch):
    from app import b_runtime as runtime
    from app.services.local_speech_worker import worker
    calls=[]
    monkeypatch.setattr(worker,'call',lambda *args,**kwargs:(calls.append((args,kwargs)) or True))
    monkeypatch.delenv('KINI_PERSISTENT_SPEECH',raising=False)
    assert runtime.warm_speech_at_startup() is False and calls==[]
    monkeypatch.setenv('KINI_PERSISTENT_SPEECH','1')
    assert runtime.warm_speech_at_startup() is True
    assert calls==[(('warm',None),{'timeout':15})]
    monkeypatch.setattr(worker,'call',lambda *args,**kwargs:(_ for _ in ()).throw(TimeoutError()))
    assert runtime.warm_speech_at_startup() is False


def test_cooking_explanation_startup_is_opt_in(monkeypatch):
    from app import b_runtime as runtime
    from app.services import cooking_dialogue_ai

    calls = []
    monkeypatch.setattr(cooking_dialogue_ai, 'warm_explanation_model', lambda: calls.append(True) or True)
    monkeypatch.delenv('KINI_COOKING_EXPLANATION_WARMUP', raising=False)
    assert runtime.warm_cooking_explanation_at_startup() is False
    assert calls == []
    monkeypatch.setenv('KINI_COOKING_EXPLANATION_WARMUP', '1')
    assert runtime.warm_cooking_explanation_at_startup() is True
    assert calls == [True]
