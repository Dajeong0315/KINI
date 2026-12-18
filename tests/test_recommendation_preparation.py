"""Synthetic coverage for menu prefetch, scoped batches and fresh revalidation."""
import json
from datetime import timedelta
from time import monotonic
from types import SimpleNamespace

import pytest

from app import b_runtime
from app.services import recipe_search_snapshot as snapshot
from app.services.lg_kini_repository import Repository
from app.services.recommendation_preparation import PreparedHistory, prepared_history, kst_today
from test_lg_kini_contract import ACCOUNT, OTHER, PERSON, db, http, purchase_lot, request_conditions


def test_selected_profile_batch_matches_sequential_and_rechecks_allergies(db, http):
    client, headers = http
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age) VALUES (?,?,?,?)',
               (OTHER, ACCOUNT, 'Not selected', 30))
    calls = []
    stamps = []

    def publish():
        response = client.post('/api/recommendations', json=request_conditions(), headers=headers)
        assert response.status_code == 201
        result = response.json
        result.pop('request_id')
        for item in result['recommendations']:
            item.pop('id', None)
            # The stamp, like the request ID, must differ between requests.
            stamps.append(item['source_preview'].pop('snapshot'))
        return result

    def batch(queries):
        calls.append(queries)
        assert 'id IN (?)' in queries[0][0] and queries[0][1] == (ACCOUNT, PERSON)
        if len(calls) == 4:
            db.execute("UPDATE kini_private.members SET allergies=?,allergy_status='declared' WHERE id=?",
                       ('["콩"]', PERSON))
        return [db.execute(*q) for q in queries]

    baseline = publish()
    assert baseline['recommendations']
    db.read_batch = batch
    assert publish() == baseline
    assert len(stamps) == len(set(stamps)) == 2
    assert [len(q) for q in calls] == [5, 6]
    assert 'kini_private.meals' in calls[0][-1][0]
    assert all('kini_private.meals' not in sql for sql, _ in calls[1])
    for queries in calls:
        assert 'catalog_storage_class' in queries[1][0] and 'catalog_details' not in queries[1][0]
        assert 'inventory_storage_classes' in queries[2][0]
    assert calls[1][-2][1] == ('recipe:beans', 'mfds_recipe')
    assert calls[1][-1][1] == ('ingredient:bean',)
    stale = publish()
    assert stale['status'] == 'stale_unvalidated' and not stale['recommendations']


@pytest.mark.parametrize('change', [
    "UPDATE kini_private.inventory_items SET quantity=0",
    "UPDATE sources.active_data_releases SET cache_version=cache_version+1",
    "UPDATE sources.registry SET rights_status='unknown'",
    "UPDATE public.recipes SET nutrition='{}'",
    "UPDATE public.ingredients SET storage_type='unknown'",
])
def test_changed_facts_prevent_publication(db, http, change):
    client, headers = http
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated'")
    purchase_lot(db, quantity=250)
    calls = []

    def batch(queries):
        calls.append(queries)
        if len(calls) == 2:
            db.execute(change)
        return [db.execute(*q) for q in queries]

    db.read_batch = batch
    response = client.post('/api/recommendations', json=request_conditions(purchase_allowed=False), headers=headers)
    assert response.status_code == 201 and len(calls) == 2
    assert response.json['status'] == 'stale_unvalidated' and not response.json['recommendations']


def test_recheck_respects_demo_allowlist_and_unavailable_catalog(db, monkeypatch):
    from app.services.lg_kini_recommendations import recommend, RecipeCatalogUnavailable
    monkeypatch.setenv('KINI_RECIPE_SOURCE', '10000recipe')
    db.execute("UPDATE sources.active_data_releases SET source_code='10000recipe'")
    db.execute("UPDATE sources.registry SET code='10000recipe'")
    db.execute("UPDATE sources.releases SET source_code='10000recipe'")
    db.execute("UPDATE public.recipes SET id='10000recipe:999999'")
    db.read_batch = lambda queries: [db.execute(*q) for q in queries]

    def recheck():
        return recommend(Repository(db, ACCOUNT), request_conditions(), only_recipe_id=['10000recipe:999999'],
                         revalidate_only=True, ranker=lambda _, result: result,
                         recheck_ingredient_ids={'ingredient:bean'})

    monkeypatch.setenv('KINI_DEMO_RECIPE_IDS', '10000recipe:123456')
    assert not recheck()['recommendations']
    monkeypatch.delenv('KINI_DEMO_RECIPE_IDS')
    assert recheck()['recommendations']
    db.execute("UPDATE sources.registry SET rights_status='unknown'")
    with pytest.raises(RecipeCatalogUnavailable):
        recheck()


def test_publication_still_checks_release_after_batch(db, http):
    client, headers = http

    def batch(queries):
        rows = [db.execute(*q) for q in queries]
        if any('FROM public.recipes' in sql for sql, _ in queries):
            db.execute('UPDATE sources.active_data_releases SET cache_version=cache_version+1')
        return rows

    db.read_batch = batch
    response = client.post('/api/recommendations', json=request_conditions(), headers=headers)
    assert response.status_code == 201
    assert response.json['status'] == 'stale_unvalidated' and not response.json['recommendations']


def test_recheck_reads_current_storage_overrides_and_new_ingredient_ids(db, monkeypatch):
    repo = Repository(db, ACCOUNT)
    lot = purchase_lot(db, quantity=250)
    purchase_lot(db, quantity=500, account=OTHER)
    db.execute('UPDATE public.ingredients SET details=?', (json.dumps({'storage_class': 'regular'}),))
    db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?',
               (json.dumps({'inventory_storage_classes': {lot: 'long_term'}}), ACCOUNT))
    db.execute('''INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type)
                  VALUES ('new','두부','protein','{}','{}','refrigerated')''')
    db.execute('UPDATE public.recipes SET ingredients=?',
               (json.dumps([{'식자재ID':'new','이름':'두부','중량_g':100,'연결상태':'이름 일치'}]),))
    db.read_batch = lambda queries: [db.execute(*q) for q in queries]
    lookups = []
    original = repo.ingredients

    def capture(**options):
        lookups.append(options['ids'])
        return original(**options)

    monkeypatch.setattr(repo, 'ingredients', capture)
    for hints in ({'ingredient:bean'}, {'new'}, set()):
        _, stock, recipes, catalog = repo.revalidation_inputs([PERSON], ['recipe:beans'], hints)
        assert len(stock) == 1 and stock[0]['quantity_g'] == 250
        assert stock[0]['storage_class'] == 'regular' and stock[0]['storage_class_override'] == 'long_term'
        assert recipes[0]['ingredients'][0]['ingredient_id'] == 'new'
        assert set(catalog) == {'new'} and catalog['new']['name'] == '두부'
    assert lookups == [['new'], ['new']]


def test_only_exact_scope_and_unchanged_history_can_reuse_aggregate(db):
    repo = Repository(db, ACCOUNT)
    today = kst_today()
    saved = PreparedHistory(ACCOUNT, (PERSON,), today, repo.release(), [], {'sentinel': True},
                            monotonic() + 45, 'same')
    repo.prepared_history = saved
    assert prepared_history(repo, [PERSON], today) is saved
    assert prepared_history(repo, [OTHER], today) is None
    assert prepared_history(repo, [PERSON], today + timedelta(days=1)) is None
    foreign = Repository(db, OTHER)
    foreign.prepared_history = saved
    assert prepared_history(foreign, [PERSON], today) is None

    def batch(queries):
        sql, params = queries[-1]
        for table in ('members', 'meals', 'ai_preference_analysis'):
            assert 'kini_private.' + table in sql
        assert params.count(ACCOUNT) == params.count(PERSON) == 3
        return [db.execute(*q) for q in queries[:-1]] + [db.execute('SELECT ? AS digest', (digest,))]

    db.read_batch = batch
    digest = 'same'
    assert repo.recommendation_inputs([PERSON], revalidate_only=False, today=today)[3] is saved.memory
    digest = 'changed'
    assert 'sentinel' not in repo.recommendation_inputs([PERSON], revalidate_only=False, today=today)[3]
    saved.expires = monotonic() - 1
    assert prepared_history(repo, [PERSON], today) is None
    with pytest.raises(ValueError):
        repo.recommendation_inputs([], revalidate_only=False, today=today)


def test_prepare_endpoint_is_scoped_and_never_publishes(http, db, monkeypatch):
    client, headers = http
    url = '/api/recommendations/prepare'
    data = {'household_id': ACCOUNT, 'participant_ids': [PERSON]}
    assert client.post(url, json=data).status_code == 401
    assert client.post(url, json=data, headers=headers).json == {'prepared': False}
    client.application.config['B_PREPARING_RECOMMENDATION'] = True
    assert client.post(url, json=dict(data, household_id=OTHER), headers=headers).status_code == 403
    for ids in ([], [PERSON, PERSON]):
        assert client.post(url, json=dict(data, participant_ids=ids), headers=headers).status_code == 400
    assert client.post(url, json=dict(data, participant_ids=[OTHER]), headers=headers).status_code == 403
    monkeypatch.setattr('app.services.recommendation_preparation.prepare_history', lambda repo, ids: 'private')
    changes = db.connection.total_changes
    assert client.post(url, json=data, headers=headers).json == {'prepared': True}
    assert db.connection.total_changes == changes
    assert client.post('/api/recommendations', json=request_conditions()).status_code == 401


def test_nutrition_snapshot_uses_live_visibility_and_version(monkeypatch, tmp_path):
    monkeypatch.setattr(snapshot.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setenv(snapshot._INGREDIENTS, '')
    snapshot._publish(None, 'fields', {'a': ['v1', {'name': 'egg'}]}, key=snapshot._INGREDIENTS)
    rows = [{'id': 'a', 'version': 'v1'}]
    fake = SimpleNamespace(execute=lambda query, args: rows)
    assert snapshot.ranking_ingredients(fake, 'fields', ['a']) == {'a': {'name': 'egg'}}
    rows[0]['version'] = 'v2'
    assert snapshot.ranking_ingredients(fake, 'fields', ['a']) is None
    rows.clear()
    assert snapshot.ranking_ingredients(fake, 'fields', ['a']) == {}
    next(tmp_path.glob('kini-public-*.json')).write_bytes(b'{}')
    assert snapshot.ranking_ingredients(fake, 'fields', ['a']) is None


def test_cooking_batch_reads_fresh_scope_and_checks_public_catalog_version(db, monkeypatch, tmp_path):
    from app.services.lg_kini_repository import INGREDIENT_FIELDS
    monkeypatch.setattr(snapshot.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setenv(snapshot._COOKING, '')
    calls = []
    version = 'first'

    def batch(statements):
        calls.append(statements)
        cursors = []
        for sql, params in statements:
            if sql == snapshot.COOKING_CATALOG_VERSION:
                cursors.append(db.execute('SELECT ? AS digest', (version,)))
            elif 'information_schema.columns' in sql:
                cursors.append(db.execute('SELECT 1 AS available'))
            else:
                cursors.append(db.execute(sql, params))
        return cursors

    db.read_batch = batch
    repo = Repository(db, ACCOUNT)
    direct = repo.ingredients(include_images=False)
    dish = repo.recipes(ids=['recipe:beans'])[0]
    assert repo._cooking_inputs([PERSON], dish['id']) == (
        dish, direct, repo.inventory(ingredient_catalog=direct), repo.members([PERSON]), version)
    snapshot._publish(version, INGREDIENT_FIELDS, direct, key=snapshot._COOKING)
    original = repo.ingredients
    with monkeypatch.context() as mp:
        mp.setattr(repo, 'ingredients', lambda **kw: pytest.fail('unnecessary catalog download'))
        assert repo._cooking_inputs([PERSON], dish['id'], source_only=True)[1] == direct
    db.execute("UPDATE public.ingredients SET name='updated' WHERE id='ingredient:bean'")
    db.execute("UPDATE kini_private.members SET name='updated' WHERE id=?", (PERSON,))
    version = 'second'
    _, fresh, _, people, digest = repo._cooking_inputs([PERSON], dish['id'], source_only=True)
    assert digest == 'second'
    assert fresh == original(include_images=False) != direct and people[0]['name'] == 'updated'
    assert len(calls) == 3
    with pytest.raises(PermissionError):
        repo._cooking_inputs([OTHER], dish['id'])


def test_source_inspection_reads_only_relevant_details_and_keeps_ambiguous_matches(db, monkeypatch):
    monkeypatch.delenv(snapshot._COOKING, raising=False)
    db.execute("INSERT INTO public.ingredients VALUES ('other','양파','other','{}','{}','ambient')")
    db.execute("INSERT INTO public.ingredients VALUES ('ambiguous','콩 (10g)','other','{}','{}','ambient')")
    calls = []
    def batch(statements):
        calls.append(statements)
        return [db.execute("SELECT 'live' AS digest") if sql == snapshot.COOKING_CATALOG_VERSION
                else db.execute(sql, params) for sql, params in statements]
    db.read_batch = batch
    repo = Repository(db, ACCOUNT)
    dish, selected, stock, people, digest = repo._cooking_inputs([PERSON], 'recipe:beans', source_only=True)
    assert len(calls) == 1
    assert not any('nutrition,details' in sql for sql, _ in calls[0])
    assert set(selected) == {'ingredient:bean', 'ambiguous'}
    assert stock == repo.inventory() and people == repo.members([PERSON])
    assert digest == 'live'
    assert 'other' in repo._cooking_inputs([PERSON], dish['id'])[1]
    db.execute("UPDATE sources.registry SET rights_status='unknown'")
    with pytest.raises(ValueError, match='레시피가 변경'):
        repo._cooking_inputs([PERSON], dish['id'], source_only=True)


@pytest.mark.parametrize('path, body', [
    ('/api/recommendations', b'{}'),
    ('/api/recommendation-conversations/CV000001/turns', b'{"action":"confirm"}'),
])
def test_one_shot_worker_never_waits_or_shares_another_session(monkeypatch, path, body):
    messages = iter([({'prepared': True}, 200, []), ('recommendation_stage', 'candidate_loading'),
                     ('recommendation_stage', 'candidate_filtering'), ({'status': 'ok'}, 201, [])])
    sent = []
    pipe = SimpleNamespace(send=sent.append, recv=lambda: next(messages), poll=lambda timeout: True,
                           close=lambda: None)
    process = SimpleNamespace(pid=None, start=lambda: None, is_alive=lambda: True)
    context = SimpleNamespace(Pipe=lambda duplex: (pipe, pipe), Process=lambda **kw: process)
    monkeypatch.setattr(b_runtime.mp, 'get_context', lambda name: context)
    slot = b_runtime._NextRecommendation()
    args = ('POST', '/api/recommendations/prepare', '', b'{}', 'Bearer synthetic', '', True)
    assert slot.prepare(args, 30)[0]['prepared']
    assert slot.take('Bearer other') is None
    with slot.lock:
        assert slot.take(args[4]) is None
    real = ('POST', path, '', body, *args[4:])
    result = b_runtime.bounded('http', real, 30, slot=slot)
    assert sent == [real] and result[1] == 201
    assert 'candidate_loading;dur=' in result[3] and 'synthetic' not in result[3]
    assert slot.take(args[4]) is None


def test_prepared_worker_rejects_other_turns_and_writes():
    turns = '/api/recommendation-conversations/CV000001/turns'
    for method, path, body in [
        ('POST', turns, b'{"action":"refine"}'), ('POST', turns, b'{"action":"end"}'),
        ('POST', turns, b'{'), ('POST', turns, b'[]'), ('GET', turns, b'{"action":"confirm"}'),
        ('POST', '/api/cooking-sessions/1/turns', b'{"action":"confirm"}'),
    ]:
        assert not b_runtime._recommendation_request((method, path, '', body))


def test_only_explicit_confirmation_and_ranking_share_the_scoped_slot(monkeypatch):
    from app.services.recommendation_dialogue_worker import worker
    monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER', 'local')
    for name in ('KINI_PREPARE_RECOMMENDATIONS', 'KINI_WARM_PUBLIC_RECIPES', 'KINI_PERSISTENT_READS'):
        monkeypatch.setenv(name, '1')
    monkeypatch.setattr(b_runtime, 'settings', lambda: ('rules-only', 'postgres', 60))
    monkeypatch.setattr('scripts.ops.check_server_db.check', lambda: None)
    monkeypatch.setattr(snapshot, 'start', lambda: None)
    calls = []
    def dispatch(operation, args, budget, *, slot=None):
        calls.append((budget, slot))
        return {'status':'synthetic'}, 200
    monkeypatch.setattr(b_runtime, 'bounded', dispatch)
    refinements = []
    def local(args, timeout):
        refinements.append((args[1], timeout))
        return {'status':'conditions_proposed'}, 200, []
    monkeypatch.setattr(worker, 'call', local)
    client = b_runtime.create_app().test_client()
    path = '/api/recommendation-conversations/10000000-0000-4000-8000-000000000099/turns'
    for action in ('refine', 'cancel', 'confirm'):
        assert client.post(path, json={'action':action}).status_code == 200
    assert client.post('/api/recommendations', json={}).status_code == 200
    assert client.post('/api/recommendations/refine', json={}).status_code == 200
    assert refinements == [('/api/recommendations/refine', 35)]
    assert calls[:2] == [(35, None), (35, None)]
    assert calls[2] == calls[3] and calls[2][0] == 60
    assert isinstance(calls[2][1], b_runtime._NextRecommendation)


@pytest.mark.parametrize('valid_session', [True, False])
def test_disposable_worker_reauthenticates_and_consumes_preparation_once(http, db, monkeypatch, valid_session):
    client, headers = http
    original = db.execute
    seen = []

    def execute(sql, params=()):
        seen.append(sql)
        if sql.startswith('SELECT to_regclass'):
            return original("SELECT 'analysis' AS name")
        if sql.startswith('SELECT encode(sha256'):
            return original("SELECT 'same' AS digest")
        return original(sql, params)

    monkeypatch.setattr(db, 'execute', execute)
    db.read_batch = lambda statements: [execute(*q) for q in statements]
    monkeypatch.setattr(b_runtime, 'internal_app', lambda *a, **kw: client.application)
    monkeypatch.setattr(b_runtime, 'settings', lambda: ('rules-only', 'postgres', 15))
    monkeypatch.setattr(b_runtime.logging, 'disable', lambda level: None)
    monkeypatch.setattr(snapshot, 'prepare_public', lambda: None)
    token = headers['Authorization']
    args = ('POST', '/api/recommendations/prepare', '',
            json.dumps({'household_id': ACCOUNT, 'participant_ids': [PERSON]}), token, '', True)
    real = ('POST', '/api/recommendations', '', json.dumps(request_conditions()),
            token if valid_session else '', '', True)
    messages = []
    pipe = SimpleNamespace(send=messages.append, recv=lambda: real, poll=lambda timeout: True,
                           close=lambda: None)
    b_runtime.child(pipe, 'prepare', args)
    assert messages[0][:2] == ({'prepared': True}, 200)
    assert messages[-1][1] == (201 if valid_session else 401)
    assert sum(q.startswith('SELECT * FROM kini_private.meals') for q in seen) == 1
    if valid_session:
        assert messages[-1][0]['recommendations']
        assert 'B_PREPARED_HISTORY' not in client.application.config
        assert sum(q.startswith('SELECT encode(sha256') for q in seen) == 2
