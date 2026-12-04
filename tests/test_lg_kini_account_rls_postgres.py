"""Real RLS regression checks; only a disposable loopback database is accepted."""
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
        for filename in ('20261203060210_kini_greenfield.sql', '20261203120000_kini_app_access.sql'):
            db.execute((root / 'deploy/lg-kini-greenfield' / filename).read_text(encoding='utf-8'))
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
