"""Real RLS regression checks; only a disposable loopback database is accepted."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from uuid import uuid4

import pytest
from flask import Flask
from werkzeug.security import generate_password_hash

from app.services.postgres_repository import PostgresConnection, hybrid_row


@pytest.fixture(scope='module')
def isolated_accounts():
    psycopg = pytest.importorskip('psycopg')
    dsn = os.getenv('KINI_ACCOUNT_RLS_TEST_ADMIN_URL')
    if not dsn:
        pytest.skip('Disposable account RLS database not configured')
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    if info.get('host') not in {'127.0.0.1', 'localhost'} or info.get('dbname') != 'kini_account_rls_test':
        pytest.fail('Only the dedicated loopback account RLS database is permitted')
    root = Path(__file__).resolve().parents[1]
    ids = [uuid4() for _ in range(3)]
    with psycopg.connect(dsn, autocommit=True) as db:
        # Never reuse a schema containing another test's or a developer's data.
        assert db.execute("SELECT to_regnamespace('kini_private')").fetchone()[0] is None
        for role in ('anon', 'authenticated', 'service_role', 'kini_app'):
            db.execute(psycopg.sql.SQL('CREATE ROLE {} NOLOGIN').format(psycopg.sql.Identifier(role)))
        for filename in ('20261203060210_kini_greenfield.sql', '20261203120000_kini_app_access.sql',
                         '20261204080908_kini_ingredient_images.sql'):
            db.execute((root / 'deploy/lg-kini-greenfield' / filename).read_text(encoding='utf-8'))
        db.execute('GRANT SELECT (settings) ON kini_private.accounts TO kini_app')
        db.execute((root / 'app/db/lg_kini_household_signup.sql').read_text(encoding='utf-8'))
        for index, account_id in enumerate(ids):
            db.execute('INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name,active) '
                       'VALUES (%s,%s,%s,%s,%s)',
                       (account_id, f'rls-family-{index}', generate_password_hash('isolated-only-password'),
                        'Synthetic family', index != 2))
            db.execute('INSERT INTO kini_private.members(account_id,name,age) VALUES (%s,%s,30)',
                       (account_id, f'Synthetic member {index}'))

    def connect():
        raw = psycopg.connect(dsn, row_factory=hybrid_row)
        raw.execute('SET ROLE kini_app')
        raw.commit()
        return PostgresConnection(raw)

    return ids, connect


def test_no_scope_hides_accounts_and_explicit_scope_survives_boundaries(isolated_accounts):
    from psycopg.errors import InsufficientPrivilege
    ids, connect = isolated_accounts
    db = connect()
    try:
        assert db.execute('SELECT login_name FROM kini_private.accounts').fetchall() == []
        # SELECT * is invalid even with the right RLS scope: column grants are intentional.
        with pytest.raises(InsufficientPrivilege) as error:
            db.execute('SELECT * FROM kini_private.accounts')
        assert error.value.sqlstate == '42501'
        db.rollback()
        db.set_lg_scope(login_name='rls-family-0')
        assert [r['login_name'] for r in db.execute('SELECT login_name FROM kini_private.accounts')] == ['rls-family-0']
        db.set_lg_scope(account_id=str(ids[0]))
        for boundary in (db.commit, db.rollback):
            boundary()
            # Raw connection proves GUCs really were cleared, before the adapter reapplies them.
            row = db._connection.execute("SELECT nullif(current_setting('kini.account_id',true),'') AS scope").fetchone()
            assert row['scope'] is None
            assert [r['account_id'] for r in db.execute('SELECT account_id FROM kini_private.members')] == [ids[0]]
        db.set_lg_scope(account_id=str(ids[1]))
        assert [r['account_id'] for r in db.execute('SELECT account_id FROM kini_private.members')] == [ids[1]]
    finally:
        db.close()
    fresh = connect()
    try:
        assert fresh.execute('SELECT login_name FROM kini_private.accounts').fetchall() == []
    finally:
        fresh.close()


def test_http_login_session_and_household_isolation_under_real_rls(isolated_accounts, monkeypatch):
    from app.services import lg_kini_api
    ids, connect = isolated_accounts
    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-account-rls-test-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('account_rls'); app.register_blueprint(lg_kini_api.api)
    app.testing = True
    client = app.test_client()
    for name, password in [('missing', 'isolated-only-password'),
                           ('rls-family-0', 'wrong-password'),
                           ('rls-family-2', 'isolated-only-password')]:
        assert client.post('/api/auth/login', json={'login_name':name,'password':password}).status_code == 401
    login = client.post('/api/auth/login', json={
        'login_name':' RLS-FAMILY-0 ', 'password':'isolated-only-password'})
    assert login.status_code == 200
    assert login.json['household_id'] == str(ids[0])
    headers = {'Authorization':'Bearer ' + login.json['access_token']}
    members = client.get('/api/members', headers=headers)
    assert members.status_code == 200
    assert [r['household_id'] for r in members.json['members']] == [str(ids[0])]
    assert client.get('/api/households/' + str(ids[1]), headers=headers).status_code == 403
    assert client.get('/api/auth/session').status_code == 200
    assert client.get('/api/members', headers={'Authorization':'Bearer forged'}).status_code == 401


@pytest.mark.parametrize('storage', ['legacy', 'compact_v2'])
def test_household_signup_saves_meal_times_without_member_consents(isolated_accounts, monkeypatch, storage):
    from contextlib import closing
    from psycopg.errors import InsufficientPrivilege
    from werkzeug.security import check_password_hash
    from app.services import lg_kini_api

    ids, connect = isolated_accounts
    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-household-signup-secret-at-least-32')
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', storage)
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('household_signup'); app.register_blueprint(lg_kini_api.api)
    client = app.test_client()
    login = f'new-family-{storage}'
    registration = {'login_name': f' {login.upper()} ', 'household_name': '시연 가구',
                    'password': '1234'}
    meal_times = {'breakfast': {'enabled': True, 'time': '08:20'},
                  'lunch': {'enabled': False, 'time': None},
                  'dinner': {'enabled': True, 'time': '19:30'}}
    path = '/api/auth/register'
    assert lg_kini_api.permitted_route('POST', path)
    check = '/api/auth/login-name-availability'
    assert lg_kini_api.permitted_route('POST', check)
    assert client.post(check, json={'login_name': registration['login_name']}).json == {'available': True}
    for taken in (' RLS-FAMILY-0 ', 'rls-family-2'):
        unavailable = client.post(check, json={'login_name': taken})
        assert unavailable.json == {'available': False}
        assert unavailable.headers['Cache-Control'] == 'no-store'
        assert 'Set-Cookie' not in unavailable.headers
    for invalid in ({'login_name': ' '}, {'login_name': 'x' * 101}, {'login_name': 'x\x00'},
                    {'login_name': login, 'password': '1234'}):
        assert client.post(check, json=invalid).status_code == 400
    assert client.post(path, json={**registration, 'feature_consents': {'report_ai': True}}).status_code == 400
    assert client.post(path, json={**registration, 'feature_consents': {'unknown': True}}).status_code == 400
    assert client.post(path, json={**registration, 'password': '123'}).status_code == 400
    assert client.post(path, json={**registration, 'meal_times': {'breakfast': meal_times['breakfast']}}).status_code == 400
    without_time = {**meal_times, 'dinner': {'enabled': True, 'time': None}}
    assert client.post(path, json={**registration, 'meal_times': without_time}).status_code == 400
    with closing(connect()) as db:
        db.set_lg_scope(login_name=login)
        assert db.execute('SELECT id FROM kini_private.accounts').fetchone() is None
        with pytest.raises(InsufficientPrivilege):
            db.execute("INSERT INTO kini_private.accounts(login_name,password_hash,household_name) VALUES ('direct','synthetic-password-hash','direct')")

    unscheduled = client.post(path, json={**registration, 'login_name': f'{login}-no-schedule'})
    assert unscheduled.status_code == 201, unscheduled.json
    assert unscheduled.json['household']['meal_times'] == {}
    created = client.post(path, json={**registration, 'meal_times': meal_times})
    assert created.status_code == 201, created.json
    assert created.headers['Cache-Control'] == 'no-store'
    assert created.json['household']['name'] == '시연 가구'
    assert created.json['household']['members'] == []
    assert 'feature_consents' not in created.json['household']
    assert created.json['household']['meal_times'] == meal_times
    assert client.post(check, json={'login_name': login}).json == {'available': False}
    duplicate = client.post(path, json={**registration, 'login_name': login})
    assert duplicate.status_code == 409 and duplicate.json['code'] == 'login_name_taken'
    headers = {'Authorization': 'Bearer ' + created.json['access_token']}
    assert client.get('/api/households/' + str(ids[0]), headers=headers).status_code == 403
    restored = client.get('/api/auth/session?include_household=1').json['household']
    assert restored['name'] == '시연 가구' and restored['meal_times'] == meal_times
    assert client.post('/api/auth/login', json={key: registration[key] for key in ('login_name', 'password')}).status_code == 200
    with closing(connect()) as db:
        db.set_lg_scope(account_id=created.json['household_id'])
        stored = db.execute('SELECT settings,password_hash FROM kini_private.accounts').fetchone()
        assert check_password_hash(stored['password_hash'], registration['password'])
        if storage == 'compact_v2':
            assert stored['settings']['household_meals'] == [
                {'meal_type': key, 'enabled': value['enabled'], 'meal_time': value['time']}
                for key, value in meal_times.items()
            ]
        else:
            assert stored['settings']['household_setup'] == {'name': '시연 가구', 'meal_times': meal_times}
        assert not stored['settings'].get('feature_consents')


@pytest.fixture(scope='module')
def inventory_accounts(isolated_accounts):
    import psycopg

    root = Path(__file__).resolve().parents[1]
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL'], autocommit=True) as db:
        db.execute((root / 'deploy/lg-kini-greenfield/20261204005957_kini_app_runtime_permissions.sql')
                   .read_text(encoding='utf-8'))
    return isolated_accounts


@pytest.mark.parametrize('storage', ['legacy', 'compact_v2'])
def test_health_round_trip_and_household_scope(isolated_accounts, monkeypatch, storage):
    import psycopg
    from app.services import lg_kini_api

    ids, connect = isolated_accounts
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as admin:
        admin.execute((Path(__file__).resolve().parents[1] / 'app/db/lg_kini_member_health.sql').read_text(encoding='utf-8'))
        admin.execute('ALTER TABLE kini_private.members ADD COLUMN IF NOT EXISTS diet_goal text')
    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-health-test-secret-at-least-32')
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', storage)
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('health'); app.register_blueprint(lg_kini_api.api)
    client = app.test_client()
    token = client.post('/api/auth/login', json={'login_name': 'rls-family-0', 'password': 'isolated-only-password'}).json['access_token']
    headers = {'Authorization': 'Bearer ' + token}
    path = f'/api/households/{ids[0]}/members'
    health = {'health_status': 'declared', 'health_conditions': [
        {'condition_code': 'diabetes'}, {'condition_code': 'other', 'other_text': '  예시 메모  '}]}
    tastes = {'saltiness':'normal', 'spiciness':'mild', 'sweetness':'normal',
              'meal_styles':['vegetable_based','light_meal','rice_based']}
    foods = {'likes':['닭가슴살','달걀'], 'dislikes':['애호박']}
    created = client.post(path, headers=headers, json={'name':'테스트', 'age':30, **health, **tastes, **foods})
    assert created.status_code == 201, created.json
    member_id = created.json['id']
    resource = f'{path}/{member_id}'
    saved = [{'condition_code': 'diabetes', 'condition_name': '당뇨병', 'other_text': None},
             {'condition_code': 'other', 'condition_name': '기타', 'other_text': '예시 메모'}]
    assert created.json['health_conditions'] == saved
    assert {key: created.json[key] for key in tastes} == tastes
    updated = client.patch(resource, headers=headers, json={'age':31})
    assert updated.json['health_conditions'] == saved
    restored = next(row for row in client.get(path, headers=headers).json['members'] if row['id'] == member_id)
    assert restored['health_conditions'] == saved
    assert {key: restored[key] for key in tastes} == tastes
    for invalid in ({'spiciness':'unknown'}, {'sweetness':[]}, {'saltiness':1},
                    {'meal_styles':'rice_based'}, {'meal_styles':['other']}, {'meal_styles':['rice_based']*2}):
        assert client.patch(resource, headers=headers, json=invalid).status_code == 400
    changes = {'spiciness':None, 'meal_styles':[]}
    assert client.patch(resource, headers=headers, json=changes).status_code == 200
    for invalid in ({'health_status':'unknown', 'health_conditions':saved},
                    {'health_status':'declared', 'health_conditions':[]}, {'health_conditions': []},
                    {'health_status':'declared', 'health_conditions':[{'condition_code':'other'}]},
                    {'health_status':'declared', 'health_conditions':[saved[0], saved[0]]}):
        assert client.patch(resource, headers=headers, json=invalid).status_code == 400
    clear = {'health_status':'none', 'health_conditions':[]}
    assert client.patch(f'/api/households/{ids[1]}/members/{member_id}', headers=headers, json=clear).status_code == 403
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as admin:
        assert admin.execute('SELECT health_status,health_conditions FROM kini_private.members WHERE id=%s',
                             (member_id,)).fetchone() == ('declared', saved)
        raw = admin.execute('SELECT preferences FROM kini_private.members WHERE id=%s', (member_id,)).fetchone()[0]
        assert {key: raw[key] for key in tastes} == {**tastes, **changes}
        if storage == 'compact_v2':
            assert raw['food_preferences'] == foods
        else:
            assert {pref['value'] for pref in raw['food']} == set(foods['likes'] + foods['dislikes'])
    for status in ('none', 'unknown'):
        response = client.patch(resource, headers=headers, json={**clear, 'health_status':status})
        assert response.status_code == 200 and response.json['health_status'] == status
        assert response.json['health_conditions'] == []


def test_concurrent_member_consent_changes_preserve_both_scopes(inventory_accounts, monkeypatch):
    from threading import Barrier
    from flask import request
    from app.services import lg_kini_api

    _, connect = inventory_accounts
    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-consent-test-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('account_consent'); app.register_blueprint(lg_kini_api.api)
    client = app.test_client()
    created = client.post('/api/auth/register', json={'login_name': 'parallel-consents',
                          'household_name': '합성 가구', 'password': 'isolated-consent-password'})
    assert created.status_code == 201
    headers = {'Authorization': 'Bearer ' + created.json['access_token']}
    household_id = created.json['household_id']
    path = f'/api/households/{household_id}/members'
    person = client.post(path, headers=headers, json={'name': '합성 사용자', 'age': 38})
    assert person.status_code == 201, person.json
    path += '/' + person.json['id']
    barrier = Barrier(2, timeout=5)
    identity = lg_kini_api.identity

    def read_identity(db, token=None):
        account = identity(db, token)
        if request.method == 'PATCH':
            barrier.wait()
        return account

    monkeypatch.setattr(lg_kini_api, 'identity', read_identity)
    with ThreadPoolExecutor(max_workers=2) as threads:
        voice = threads.submit(app.test_client().patch, path,
                               headers=headers, json={'feature_consents': {'voice_reminders': True}})
        report = threads.submit(app.test_client().patch, path,
                                headers=headers, json={'feature_consents': {'report_ai': True}})
        assert voice.result().status_code == report.result().status_code == 200

    household = client.get(f"/api/households/{created.json['household_id']}", headers=headers).json
    assert all(choice['granted'] for choice in household['members'][0]['feature_consents'].values())


def test_native_unit_outflow_and_quantity_retries_preserve_actual_balance(inventory_accounts, monkeypatch):
    import psycopg
    from decimal import Decimal
    from app.services import lg_kini_api
    ids, connect = inventory_accounts
    dsn = os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']
    ingredient = 'test:original-unit-stock'
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO public.ingredients(id,name,category) VALUES (%s,'Synthetic native stock','test')", (ingredient,))
    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-account-rls-test-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('inventory_detail_checks'); app.register_blueprint(lg_kini_api.api); app.testing = True
    client = app.test_client()
    login = client.post('/api/auth/login', json={'login_name':'rls-family-0','password':'isolated-only-password'})
    headers = {'Authorization':'Bearer ' + login.json['access_token']}
    for unit, balance, amount in [('개', 3, .5), ('ml', 250, 12.5), ('kg', .003, .0001), ('g', .3, .1)]:
        stock, foreign = str(uuid4()), str(uuid4())
        with psycopg.connect(dsn) as db:
            for item, owner in [(stock, ids[0]), (foreign, ids[1])]:
                db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit) '
                           "VALUES (%s,%s,%s,'Synthetic native stock',%s,%s)", (item, owner, ingredient, balance, unit))
        creation = {'source':'manual','action':'stock_out','client_event_id':str(uuid4()),
                    'detected_label':'Synthetic native stock','ingredient_id':ingredient,
                    'inventory_item_id':stock,'quantity':amount,'unit':unit}
        endpoint = '/api/data/inventory/events'
        assert client.post(endpoint,headers=headers,json={**creation,'inventory_item_id':foreign}).status_code == 403
        assert client.post(endpoint,headers=headers,json={**creation,'quantity':balance+1}).status_code == 400
        assert client.post(endpoint,headers=headers,json={**creation,'unit':'wrong'}).status_code == 400
        assert client.post(endpoint,headers=headers,json={**creation,'quantity_g':1}).status_code == 400
        pending = client.post(endpoint,headers=headers,json=creation)
        assert pending.status_code == 201, pending.json
        eid = pending.json['event_id']
        body = {key:creation[key] for key in ('ingredient_id','inventory_item_id','quantity','unit')}
        with psycopg.connect(dsn) as db:
            assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock,)).fetchone()[0] == Decimal(str(balance))
        path = endpoint + '/' + eid + '/confirm'
        assert client.post(path,headers=headers,json={**body,'quantity':amount/2}).status_code == 400
        with ThreadPoolExecutor(max_workers=2) as workers:
            replies=list(workers.map(lambda _: app.test_client().post(path,headers=headers,json=body),range(2)))
        assert all(r.status_code == 200 for r in replies)
        with psycopg.connect(dsn) as db:
            assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock,)).fetchone()[0] == Decimal(str(balance))-Decimal(str(amount))
            assert db.execute('SELECT count(*) FROM kini_private.inventory_events WHERE id=%s AND status=\'applied\'',(eid,)).fetchone()[0] == 1
        # A late absolute-correction retry must not overwrite a newer balance.
        edit = '/api/data/inventory/items/' + stock
        correction = {'quantity':balance,'client_event_id':str(uuid4())}
        assert client.patch(edit,headers=headers,json=correction).status_code == 200
        assert client.patch(edit,headers=headers,json={'quantity':balance+1}).status_code == 200
        assert client.patch(edit,headers=headers,json=correction).status_code == 200
        assert client.patch(edit,headers=headers,json={**correction,'quantity':balance+2}).status_code == 409
        with psycopg.connect(dsn) as db:
            assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock,)).fetchone()[0] == Decimal(str(balance))+1
        # No-op corrections also reserve the key before later edits occur.
        noop={'quantity':balance+1,'client_event_id':str(uuid4())}
        assert client.patch(edit,headers=headers,json=noop).status_code == 200
        assert client.patch(edit,headers=headers,json={'quantity':balance+2}).status_code == 200
        assert client.patch(edit,headers=headers,json=noop).status_code == 200
        with psycopg.connect(dsn) as db:
            assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock,)).fetchone()[0] == Decimal(str(balance))+2


def test_inventory_removal_updates_only_selected_lot_and_journals_once(inventory_accounts, monkeypatch):
    import psycopg
    from app.services import lg_kini_api

    ids, connect = inventory_accounts
    target, same_name, other_household = (uuid4() for _ in range(3))
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        for item_id, account_id in ((target, ids[0]), (same_name, ids[0]), (other_household, ids[1])):
            db.execute('''INSERT INTO kini_private.inventory_items(id,account_id,name,quantity,unit)
                          VALUES (%s,%s,'Synthetic stock',2.125,'개')''', (item_id, account_id))

    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-account-rls-test-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('inventory_removal')
    app.register_blueprint(lg_kini_api.api)
    app.testing = True
    client = app.test_client()
    login = client.post('/api/auth/login', json={
        'login_name': 'rls-family-0', 'password': 'isolated-only-password',
    })
    assert login.status_code == 200
    headers = {'Authorization': 'Bearer ' + login.json['access_token']}
    path = f'/api/data/inventory/items/{target}'
    assert app.test_client().delete(path).status_code == 401
    assert client.delete(f'/api/data/inventory/items/{other_household}', headers=headers).status_code == 403

    def remove(_):
        return app.test_client().delete(path, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as workers:
        for reply in workers.map(remove, range(2)):
            assert reply.status_code == 200
            assert reply.json == {'status': 'removed', 'inventory_item_id': str(target)}

    items = client.get('/api/data/inventory', headers=headers).json['items']
    balances = {item['id']: item['quantity'] for item in items}
    assert str(target) not in balances and balances[str(same_name)] == 2.125
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',
                          (other_household,)).fetchone()[0] == 2.125
        rows = db.execute('''SELECT event_type,source,status,items FROM kini_private.inventory_events
                             WHERE account_id=%s AND items->0->>'inventory_item_id'=%s''',
                          (ids[0], str(target))).fetchall()
        assert len(rows) == 1
        event_type, source, status, lines = rows[0]
        assert (event_type, source, status) == ('adjust', 'manual', 'applied')
        assert lines[0]['inventory_item_id'] == str(target)
        assert (lines[0]['before'], lines[0]['after'], lines[0]['delta']) == (2.125, 0, -2.125)


def test_inventory_quantity_changes_only_one_received_lot(inventory_accounts, monkeypatch):
    import psycopg
    from app.services import lg_kini_api

    ids, connect = inventory_accounts
    older, newer, other = (uuid4() for _ in range(3))
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        for item_id, owner, days in ((older, ids[0], 4), (newer, ids[0], 2), (other, ids[1], 2)):
            db.execute("""INSERT INTO kini_private.inventory_items(id,account_id,name,quantity,unit,received_at)
                          VALUES (%s,%s,'Synthetic eggs',240,'g',now()-make_interval(days => %s))""",
                       (item_id, owner, days))

    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-account-rls-test-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('inventory_quantity')
    app.register_blueprint(lg_kini_api.api)
    app.testing = True
    client = app.test_client()
    login = client.post('/api/auth/login', json={
        'login_name': 'rls-family-0', 'password': 'isolated-only-password',
    })
    assert login.status_code == 200
    headers = {'Authorization': 'Bearer ' + login.json['access_token']}
    path = f'/api/data/inventory/items/{older}'
    assert client.patch(path, headers=headers, json={'quantity': 0}).status_code == 400
    assert client.patch(path, headers=headers, json={'quantity': 5, 'name': 'changed'}).status_code == 400
    assert client.patch(f'/api/data/inventory/items/{other}', headers=headers, json={'quantity': 5}).status_code == 403
    for _ in range(2):
        reply = client.patch(path, headers=headers, json={'quantity': 200.5})
        assert reply.status_code == 200
        assert reply.json == {'status': 'saved', 'inventory_item_id': str(older)}

    listed = {item['id']: item for item in client.get('/api/data/inventory', headers=headers).json['items']}
    assert listed[str(older)]['quantity_g'] == 200.5 and listed[str(newer)]['quantity_g'] == 240
    assert listed[str(older)]['received_at'] < listed[str(newer)]['received_at']
    assert listed[str(older)]['name'] == listed[str(newer)]['name'] == 'Synthetic eggs'
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        rows = db.execute('''SELECT items->0 FROM kini_private.inventory_events
                             WHERE account_id=%s AND items->0->>'inventory_item_id'=%s''',
                          (ids[0], str(older))).fetchall()
    assert len(rows) == 1
    line = rows[0][0]
    assert (line['before'], line['after'], line['delta']) == (240, 200.5, -39.5)


def test_manual_stock_in_creates_lot_and_journal_atomically(inventory_accounts, monkeypatch):
    import psycopg
    from app.services import lg_kini_api

    ids, connect = inventory_accounts
    dsn = os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO public.ingredients (id,name,category) VALUES ('test:eggs','달걀','난류')")
        fridge_id = db.execute(
            "INSERT INTO kini_private.fridges (account_id,name) VALUES (%s,'Test fridge') RETURNING id",
            (ids[0],),
        ).fetchone()[0]
        db.execute("""ALTER TABLE kini_private.inventory_events ADD CONSTRAINT test_reject_stock_in
                      CHECK (event_type <> 'stock_in' OR items->0->>'delta' <> '321')""")

    monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-account-rls-test-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('inventory_stock_in')
    app.register_blueprint(lg_kini_api.api)
    app.testing = True
    client = app.test_client()
    login = client.post('/api/auth/login', json={
        'login_name': 'rls-family-0', 'password': 'isolated-only-password',
    })
    headers = {'Authorization': 'Bearer ' + login.json['access_token']}
    normalized = client.post('/api/inventory/normalize', headers=headers,
                             json={'name': '계란', 'quantity': 0.24, 'unit': 'kg'})
    assert normalized.json['ingredient']['ingredient_id'] == 'test:eggs'
    assert normalized.json['conversion']['quantity_g'] == 240
    path = '/api/data/inventory/stock-in'
    data = {'client_event_id': str(uuid4()), 'ingredient_id': 'test:eggs', 'quantity_g': 240}

    def stock_in(_):
        return app.test_client().post(path, headers=headers, json=data)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, replay = workers.map(stock_in, range(2))
    assert first.status_code == replay.status_code == 200
    assert first.json == replay.json
    older = first.json['inventory_item_id']
    assert client.post(path, headers=headers, json={**data, 'quantity_g': 200}).status_code == 409
    with psycopg.connect(dsn) as db:
        db.execute("UPDATE kini_private.inventory_items SET received_at=received_at - interval '2 days' WHERE id=%s",
                   (older,))
    second = client.post(path, headers=headers, json={**data, 'client_event_id': str(uuid4()), 'quantity_g': 125})
    assert second.status_code == 200
    newer = second.json['inventory_item_id']
    assert newer != older

    with pytest.raises(psycopg.errors.CheckViolation):
        client.post(path, headers=headers, json={**data, 'client_event_id': str(uuid4()), 'quantity_g': 321})
    items = {item['id']: item for item in client.get('/api/data/inventory', headers=headers).json['items']
             if item['ingredient_id'] == 'test:eggs'}
    assert set(items) == {older, newer}
    assert items[older]['received_at'] < items[newer]['received_at']
    assert (items[older]['quantity_g'], items[newer]['quantity_g']) == (240, 125)
    assert items[older]['fridge_id'] == items[newer]['fridge_id'] == str(fridge_id)
    with psycopg.connect(dsn) as db:
        rows = db.execute("""SELECT status, items->0 FROM kini_private.inventory_events
                             WHERE account_id=%s AND event_type='stock_in'""", (ids[0],)).fetchall()
        assert db.execute("SELECT count(*) FROM kini_private.inventory_items WHERE ingredient_id='test:eggs'").fetchone()[0] == 2
    assert sorted((status, line['after']) for status, line in rows) == [('applied', 125), ('applied', 240)]

    for amount, unit in [(4, '개'), (500, 'ml'), (.25, 'kg')]:
        native = {'client_event_id': str(uuid4()), 'ingredient_id': 'test:eggs', 'quantity': amount, 'unit': unit}
        added = client.post(path, headers=headers, json=native)
        assert added.status_code == 200
        assert client.post(path, headers=headers, json=native).json == added.json
        lot = next(item for item in client.get('/api/data/inventory', headers=headers).json['items']
                   if item['id'] == added.json['inventory_item_id'])
        assert (lot['quantity'], lot['unit']) == (amount, unit)
        assert lot['quantity_g'] == (250 if unit == 'kg' else None)

    changed = {'quantity': 4, 'unit': '개', 'client_event_id': str(uuid4())}
    edit = f'/api/data/inventory/items/{older}'
    original = items[older]
    assert client.put(edit + '/storage-class', headers=headers, json={'storage_class': 'long_term'}).status_code == 200
    corrected = client.patch(edit, headers=headers, json=changed)
    assert corrected.status_code == 200
    assert client.patch(edit, headers=headers, json=changed).json == corrected.json
    assert client.patch(edit, headers=headers, json={**changed, 'quantity': 5}).status_code == 409
    replacement = corrected.json['inventory_item_id']
    listed_after = {item['id']: item for item in client.get('/api/data/inventory', headers=headers).json['items']}
    assert older not in listed_after and replacement != older
    new_lot = listed_after[replacement]
    assert (new_lot['quantity'], new_lot['unit'], new_lot['quantity_g']) == (4, '개', None)
    assert (new_lot['fridge_id'], new_lot['received_at']) == (original['fridge_id'], original['received_at'])
    assert new_lot['storage_class_override'] == 'long_term'
    with psycopg.connect(dsn) as db:
        rows = db.execute('''SELECT items FROM kini_private.inventory_events WHERE account_id=%s AND request_key=%s''',
                          (ids[0], changed['client_event_id'])).fetchall()
        assert len(rows) == 1
        assert [(line['inventory_item_id'], line['unit'], line['before'], line['after']) for line in rows[0][0]] == [
            (older, 'g', 240, 0), (replacement, '개', 0, 4),
        ]

def test_production_cooking_journal_and_meal_json_under_real_triggers(inventory_accounts, monkeypatch):
    """Catch the production failures hidden by the SQLite syntax shim."""
    import json
    import psycopg
    from datetime import date
    from app.services import lg_kini_api
    ids, connect = inventory_accounts
    account, member, release = (uuid4() for _ in range(3))
    ingredient='test:flow-beans'
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        db.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,'flow-regression',%s,'Synthetic flow')",
                   (account,generate_password_hash('isolated-only-password')))
        db.execute("INSERT INTO kini_private.members(id,account_id,name,age,allergy_status) VALUES (%s,%s,'Synthetic member',30,'none')",(member,account))
        db.execute("INSERT INTO sources.registry(code,name,documentation_url,rights_status) VALUES ('mfds_recipe','Synthetic','https://example.test','approved')")
        db.execute("INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference) VALUES (%s,'mfds_recipe','test','published',now(),'isolated')",(release,))
        db.execute("INSERT INTO sources.source_records(release_id,external_id,kind,payload_json) VALUES (%s,'flow','recipe','{}')",(release,))
        db.execute("INSERT INTO sources.active_data_releases(source_code,release_id) VALUES ('mfds_recipe',%s)",(release,))
        facts=json.dumps({'기준량':100,'기준단위':'g','열량_kcal':100,'단백질_g':10,'탄수화물_g':10,'지방_g':2,'나트륨_mg':20,'당류_g':1,'식이섬유_g':5})
        db.execute("INSERT INTO public.ingredients(id,name,category,nutrition,storage_type) "
                   "VALUES (%s,'Flow beans','protein',%s,'refrigerated')", (ingredient, facts))
        nutrition=json.dumps({'기준량':1,'기준단위':'serving','열량_kcal':100,'단백질_g':10,'탄수화물_g':10,'지방_g':2,'나트륨_mg':20,'당류_g':1,'식이섬유_g':5})
        db.execute("""INSERT INTO public.recipes(id,name,category,release_id,external_id,servings,estimated_cook_time_minutes,nutrition,ingredients,cooking_steps)
            VALUES ('test:flow-recipe','Synthetic flow recipe','main',%s,'flow',1,20,%s,%s,'["Cook beans"]')""",
            (release,nutrition,json.dumps([{'식자재ID':ingredient,'이름':'Flow beans','중량_g':100,'연결상태':'이름 일치'}])))
    monkeypatch.setenv('KINI_SESSION_SECRET','isolated-flow-regression-secret-at-least-32')
    monkeypatch.setenv('KINI_B_AI_MODE','rules-only')
    monkeypatch.setattr(lg_kini_api,'open_db',connect)
    app=Flask('flow_regression');app.config['B_RULES_ONLY']=True;app.register_blueprint(lg_kini_api.api);app.testing=True
    client=app.test_client()
    login=client.post('/api/auth/login',json={'login_name':'flow-regression','password':'isolated-only-password'})
    assert login.status_code==200
    headers={'Authorization':'Bearer '+login.json['access_token']}
    assert client.get('/api/auth/session').json['household_id']==str(account)
    stocked=client.post('/api/data/inventory/stock-in',headers=headers,json={'client_event_id':str(uuid4()),'ingredient_id':ingredient,'quantity_g':200})
    assert stocked.status_code==200
    stock=stocked.json['inventory_item_id']
    rec=client.post('/api/recommendations',headers=headers,json={'household_id':str(account),'participant_ids':[str(member)],'meal_type':'dinner','purchase_allowed':False})
    assert rec.status_code==201 and rec.json['recommendations'], rec.json
    candidate=rec.json['recommendations'][0]
    cooking=client.post('/api/cooking-sessions',headers=headers,json={'confirmed':True,'recommendation_request_id':rec.json['request_id'],'recipe_id':candidate['recipe_id']})
    assert cooking.status_code==201
    sid=cooking.json['id']
    body={'source':'manual','action':'stock_out','client_event_id':str(uuid4()),'detected_label':'Flow beans','ingredient_id':ingredient,'inventory_item_id':stock,'quantity':100,'unit':'g','cooking_session_id':sid}
    event=client.post('/api/data/inventory/events',headers=headers,json=body)
    assert event.status_code==201
    eid=event.json['event_id'];path=f'/api/data/inventory/events/{eid}/confirm'
    assert client.post('/api/data/inventory/events',headers=headers,json=body).json['event_id']==eid
    confirm={k:body[k] for k in ('ingredient_id','inventory_item_id','quantity','unit','cooking_session_id')}
    assert client.post(path,headers=headers,json={**confirm,'quantity':99}).status_code==400
    for _ in range(2):assert client.post(path,headers=headers,json=confirm).status_code==200
    assert client.get('/api/data/inventory',headers=headers).json['items'][0]['quantity_g']==100
    done={'confirmed':True,'eaten_at':date.today().isoformat()+'T12:00:00+09:00','items':[{'member_id':str(member),'servings':.5}],'inventory_event_ids':[eid]}
    saved=client.post(f'/api/cooking-sessions/{sid}/complete',headers=headers,json=done)
    assert saved.status_code==201
    assert client.post(f'/api/cooking-sessions/{sid}/complete',headers=headers,json=done).json['record_id']==saved.json['record_id']
    detail=client.get('/api/meal-records/'+saved.json['record_id'],headers=headers)
    assert detail.json['nutrition_totals']['energy_kcal']==50 and detail.json['nutrition_totals']['fiber_g']==2.5
    direct={'member_id':str(member),'meal_date':date.today().isoformat(),'meal_slot':'lunch','status':'confirmed','request_key':str(uuid4()),'items':[{'name':'Synthetic flow recipe','quantity':.5,'quantity_type':'servings','recipe_ref':candidate['recipe_ref']}]}
    first=client.post('/api/meal-records',headers=headers,json=direct)
    assert first.status_code==201
    assert client.post('/api/meal-records',headers=headers,json=direct).json['record_id']==first.json['record_id']
    direct['items'][0]['quantity']=.75
    assert client.post('/api/meal-records',headers=headers,json=direct).status_code==409
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock,)).fetchone()[0]==100
        assert db.execute('SELECT count(*) FROM kini_private.meals WHERE account_id=%s',(account,)).fetchone()[0]==2
        event=db.execute('SELECT cooking_session_id,items FROM kini_private.inventory_events WHERE id=%s',(eid,)).fetchone()
        assert str(event[0])==sid and event[1][0]['delta']==-100

    from test_pre_cooking_substitutions import Cache
    from app.services.pre_cooking_substitutions import META

    app.config['B_PRE_COOKING_CACHE'] = Cache()
    rec = client.post('/api/recommendations', headers=headers, json={'household_id': str(account),
        'participant_ids': [str(member)], 'meal_type': 'dinner', 'purchase_allowed': True})
    assert rec.status_code == 201, rec.json
    request_id = rec.json['request_id']
    chosen = {'recipe_id': 'test:flow-recipe'}
    path = f'/api/recommendations/{request_id}/preparation'
    opened = client.post(path, headers=headers, json={**chosen, 'action': 'inspect'})
    assert opened.status_code == 200, opened.json
    prepared = client.post(path, headers=headers, json={**chosen, 'action': 'confirm', 'confirmation': {
        'snapshot': opened.json['preparation']['snapshot'], 'confirmed': True,
        'recipe_servings': 1.0, 'planned_servings': 1.0,
        'lines': [{'line_index': 0, 'ingredient_id': ingredient, 'quantity_g': 120.0}],
    }})
    assert prepared.status_code == 200, prepared.json
    assert prepared.json['nutrition_per_serving']['energy_kcal'] == 120
    started = client.post('/api/cooking-sessions', headers=headers, json={**chosen, 'confirmed': True,
        'recommendation_request_id': request_id, 'preparation_token': prepared.json['preparation_token']})
    assert started.status_code == 201, started.json
    assert started.json['nutrition_per_serving'] == prepared.json['nutrition_per_serving']
    assert 'evidence' not in started.json['ingredients'][0][META]
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        conditions, selected = db.execute('SELECT conditions,selected_candidate_id FROM kini_private.recommendations WHERE id=%s',
                                          (request_id,)).fetchone()
        assert '_pre_cooking_evidence' not in conditions and selected is not None
        plan = db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=%s',
                          (started.json['id'],)).fetchone()[0][0][META]
        assert plan['evidence']['kind'] == 'confirmed_original'


def test_recommendation_stock_prefilter_preserves_live_candidates(inventory_accounts, monkeypatch):
    from contextlib import closing
    import psycopg
    from psycopg.types.json import Jsonb
    from app.services.lg_kini_repository import Repository, recipe_fields
    from app.services.lg_kini_recommendations import recommend
    from app.services import recipe_search_snapshot as snapshot

    accounts, connect = inventory_accounts
    monkeypatch.setenv('KINI_RECIPE_SOURCE', '10000recipe')
    monkeypatch.delenv('KINI_DEMO_RECIPE_IDS', raising=False)
    monkeypatch.setenv(snapshot._SNAPSHOT, '')
    release_id = uuid4()
    rice, egg, fish, carrot, unknown = (
        'prefilter:rice', 'prefilter:egg', 'prefilter:fish', 'prefilter:carrot', 'prefilter:unknown')

    def line(ingredient, grams):
        return {'식자재ID':ingredient, '이름':ingredient, '중량_g':grams, '연결상태':'이름 일치'}

    recipes = {
        'ambient': [line(rice, 100)],
        'stocked': [line(rice, 100), line(egg, 100)],
        'missing': [line(carrot, 100)],
        'frozen': [line(fish, 100)],
        'insufficient': [line(egg, 300)],
        'zero': [line(rice, 100), line(fish, 0)],
        'unknown_amount': [line(egg, None)],
        'unknown_storage': [line(unknown, 10)],
        'section': [{'항목유형':'재료 구분 제목', **line(fish, 100)}, line(rice, 100)],
    }
    nutrition = {'기준량':1,'기준단위':'serving','열량_kcal':200,'단백질_g':10,
                 '탄수화물_g':30,'지방_g':5,'나트륨_mg':100,'식이섬유_g':2}
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as admin:
        admin.execute("""INSERT INTO sources.registry(code,name,documentation_url,rights_status)
                         VALUES ('10000recipe','Synthetic','https://example.test','approved')""")
        admin.execute("""INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference)
                         VALUES (%s,'10000recipe','stock-test','published',now(),'synthetic')""", (release_id,))
        admin.execute("INSERT INTO sources.active_data_releases(source_code,release_id) VALUES ('10000recipe',%s)",
                      (release_id,))
        for ingredient, storage in ((rice,'ambient'),(egg,'refrigerated'),(fish,'frozen'),
                                    (carrot,'refrigerated'),(unknown,'unknown')):
            admin.execute("INSERT INTO public.ingredients(id,name,category,storage_type) VALUES (%s,%s,'test',%s)",
                          (ingredient, ingredient, storage))
        for key, lines in recipes.items():
            admin.execute("""INSERT INTO sources.source_records(release_id,external_id,kind,payload_json,payload_sha256)
                             VALUES (%s,%s,'recipe','{}',repeat('a',64))""", (release_id,key))
            admin.execute("""INSERT INTO public.recipes(id,name,category,release_id,external_id,servings,
                             estimated_cook_time_minutes,nutrition,ingredients,cooking_steps)
                             VALUES (%s,%s,'밥',%s,%s,1,15,%s,%s,%s)""",
                          ('prefilter:'+key,key,release_id,key,Jsonb(nutrition),Jsonb(lines),Jsonb(['cook'])))
        # The normalized relation can be stale; the structured recipe lines
        # used by stock_for are authoritative for the prefilter too.
        admin.execute("""INSERT INTO public.recipe_ingredients(recipe_id,line_no,ingredient_id,quantity_g)
                         VALUES ('prefilter:ambient',1,%s,100)""", (fish,))
    with closing(connect()) as db:
        db.set_lg_scope(account_id=str(accounts[0]))
        repo = Repository(db,str(accounts[0]))
        people = repo.members()[:1]
        people[0].update(allergy_status='none',allergies=[],constraints=[],preferences=[])
        stock = [{'ingredient_id':egg,'quantity':150,'unit':'g','weight_info':{}},
                 {'ingredient_id':carrot,'quantity':150,'unit':'g','weight_info':{},'expires_on':'2000-01-01'},
                 {'ingredient_id':fish,'quantity':150,'unit':'g','weight_info':{'status':'estimated'}}]
        release = repo.release()
        memory = {'directions':[],'recent_recipe_counts':{},'ingredient_counts':{},'learned':[],
                  'participants':[],'preference_scores':{}}
        monkeypatch.setattr(repo,'recommendation_inputs',lambda *_args,**_kwargs: (people,stock,release,memory))
        request = {'household_id':str(accounts[0]),'participant_ids':[people[0]['id']],
                   'meal_type':'dinner','cook_time_limit_minutes':30,'purchase_allowed':False,
                   'required_ingredients':[],'featured_ingredients':[],'excluded_ingredients':[]}

        def keys(rows):
            return {row['id'].removeprefix('prefilter:') for row in rows}

        expected = {'ambient','stocked','insufficient','zero','unknown_amount','unknown_storage','section'}
        assert keys(repo.recipes(release=release,search=True,max_minutes=30,available_stock_ids=[egg])) == expected
        assert keys(repo.recipes(release=release,search=True,max_minutes=30,available_stock_ids=[])) == (
            expected-{'stocked','insufficient'})
        assert keys(repo.recipes(release=release,search=True,max_minutes=30)) == set(recipes)

        fields = recipe_fields(False,True,search=True,cuisine=repo._has_recipe_cuisine())
        rows = {}
        for record in db.execute(f'SELECT {snapshot._VERSION} AS _version, {fields} FROM public.recipes WHERE release_id=? ORDER BY id',
                                 (release['release_id'],)):
            row = dict(record)
            row['servings'] = float(row['servings'])
            rows[row['id']] = (row.pop('_version'),row)
        snapshot._publish(release,fields,rows)
        assert keys(repo.recipes(release=release,search=True,max_minutes=30,available_stock_ids=[egg])) == expected
        assert keys(repo.recipes(release=release,search=True,max_minutes=30,available_stock_ids=[])) == (
            expected-{'stocked','insufficient'})

        identity = lambda _request,result: result
        before = recommend(repo,request,ranker=identity,include_allergy_review=True,result_limit=30)
        after = recommend(repo,request,ranker=identity,result_limit=30)
        def selected(result):
            return [row['recipe_id'] for row in result['recommendations']]
        assert selected(before) == selected(after)
        assert set(selected(after)) == {'prefilter:ambient','prefilter:stocked','prefilter:zero','prefilter:section'}
        assert before['allergy_review_candidates'] == after['allergy_review_candidates']
        assert 'prefilter:insufficient' in {row['catalog_recipe_id'] for row in after['excluded']}
        assert 'prefilter:missing' not in {row['catalog_recipe_id'] for row in after['excluded']}
        purchase = recommend(repo,{**request,'purchase_allowed':True},ranker=identity,result_limit=30)
        assert set(selected(purchase)) >= {'prefilter:missing','prefilter:frozen','prefilter:insufficient'}
        explicit = recommend(repo,request,ranker=identity,only_recipe_id='prefilter:missing')
        assert not explicit['recommendations'] and explicit['excluded'][0]['catalog_recipe_id']=='prefilter:missing'
        people[0].update(allergy_status='declared',allergies=[egg])
        before = recommend(repo,request,ranker=identity,include_allergy_review=True,result_limit=30)
        after = recommend(repo,request,ranker=identity,result_limit=30)
        assert selected(before) == selected(after)
        assert before['allergy_review_candidates'] == after['allergy_review_candidates']
        assert [row['recipe_id'] for row in after['allergy_review_candidates']] == ['prefilter:stocked']

        # A storage-type correction changes the live SQL manifest even while
        # the public recipe projection is still in memory.
        with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as admin:
            admin.execute("UPDATE public.ingredients SET storage_type='ambient' WHERE id=%s", (carrot,))
        assert keys(repo.recipes(release=release,search=True,max_minutes=30,available_stock_ids=[egg])) == expected|{'missing'}
