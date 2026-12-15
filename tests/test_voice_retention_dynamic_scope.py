"""Dynamic discovery unit tests and opt-in owned PostgreSQL 17 boundary tests."""
from contextlib import nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from scripts.ops import run_voice_retention as runner
from scripts.ops.check_voice_retention import inspect, inspect_discovery, DISCOVERY_BODY
from scripts.ops.check_voice_retention_run import evaluate
from tests.test_voice_retention_preflight import event, completed, boundary

ROOT = Path(__file__).resolve().parents[1]
db_test = pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS') != '1', reason='owned PG17 opt-in')


def test_empty_dynamic_discovery_proves_success_without_children():
    output = io.StringIO()
    with patch.object(runner, 'check_environment'), patch.object(runner, 'job_lock', return_value=nullcontext()), \
         patch.object(runner, 'discover_accounts', return_value=[]), \
         patch.object(runner.subprocess, 'run') as child, redirect_stdout(output):
        assert runner.main(['--lock-file', 'fixture', '--apply']) == 0
    child.assert_not_called()
    last = json.loads(output.getvalue().splitlines()[-1])
    assert last['accounts_expected'] == 0 and last['discovery_completed'] is True
    assert evaluate([event(last)], not_before=boundary())['status'] == 'succeeded'


def test_static_apply_and_unmarked_review_are_rejected_before_discovery():
    for args in (['--accounts-file', 'fixture'], ['--accounts-file', 'fixture', '--legacy-static-review', '--apply']):
        output = io.StringIO()
        with patch.object(runner, 'check_environment'), patch.object(runner, 'discover_accounts') as discover, redirect_stdout(output):
            assert runner.main([*args, '--lock-file', 'fixture']) == 1
        discover.assert_not_called()
        assert 'static_roster_review_only' in output.getvalue()


def test_discovery_error_has_no_static_fallback_or_sensitive_log():
    output = io.StringIO()
    with patch.object(runner, 'check_environment'), patch.object(runner, 'job_lock', return_value=nullcontext()), \
         patch.object(runner, 'discover_accounts', side_effect=ValueError('PRIVATE_DSN')), \
         patch.object(runner, 'accounts_from') as static, redirect_stdout(output):
        assert runner.main(['--lock-file', 'fixture', '--apply']) == 1
    static.assert_not_called()
    assert 'PRIVATE_DSN' not in output.getvalue() and 'run_completed' not in output.getvalue()


def test_journal_zero_requires_positive_dynamic_discovery_proof():
    zero = completed(accounts_expected=0, accounts_attempted=0, accounts_completed=0)
    assert evaluate([event(zero)], not_before=boundary())['status'] == 'succeeded'
    for change in ({'discovery_source': 'legacy_static_review'}, {'discovery_completed': False}, {'discovery_completed': None}):
        assert evaluate([event({**zero, **change})], not_before=boundary())['status'] == 'failed'


def test_discovery_gate_precedes_role_and_all_accounts_are_returned_without_truncation(monkeypatch):
    monkeypatch.setenv('KINI_DATABASE_URL', 'fixture-placeholder')
    events = []
    db = MagicMock(); db.transaction.side_effect = lambda: nullcontext()
    accounts = ['H' + str(i).zfill(6) for i in range(1, 201)]
    def execute(sql):
        events.append(sql)
        return type('Result', (), {'fetchall': lambda self: [(v,) for v in accounts]})()
    db.execute.side_effect = execute
    with patch('psycopg.connect') as connect, \
         patch('scripts.ops.check_voice_retention.check_connection', side_effect=lambda *a, **k: events.append('gate')):
        connect.return_value.__enter__.return_value = db
        assert runner.discover_accounts() == accounts
    assert events == ['gate', 'SET TRANSACTION READ ONLY', 'SET LOCAL ROLE kini_voice_retention',
                      'SELECT * FROM kini_private.voice_retention_accounts()']


def test_discovery_time_counts_towards_job_deadline():
    output = io.StringIO()
    with patch.object(runner, 'check_environment'), patch.object(runner, 'job_lock', return_value=nullcontext()), \
         patch.object(runner, 'discover_accounts', return_value=[]), \
         patch.object(runner.time, 'monotonic', side_effect=[0, 1201]), redirect_stdout(output):
        assert runner.main(['--lock-file', 'fixture', '--apply']) == 1
    assert 'run_timeout' in output.getvalue() and 'run_completed' not in output.getvalue()


@pytest.fixture(scope='module')
def pg17():
    # Reuse the real voice schema/CHECK/FK/guard fixture; only pin image 17 and label.
    # No supplied/external DSN is accepted. Docker binds only an ephemeral localhost port.
    from tests.test_recommendation_conversations import pg
    original = subprocess.check_output
    owner = str(uuid4())
    def command(args, **kwargs):
        args = list(args)
        if args[:2] == ['docker', 'run']:
            assert args[-1] == 'postgres:16-alpine'
            args[-1:] = ['--label', 'kini.retention-dynamic-test=' + owner, 'postgres:17-alpine']
        return original(args, **kwargs)
    with patch('subprocess.check_output', command):
        yield from pg.__wrapped__()


@pytest.fixture(scope='module')
def worker17(pg17):
    import psycopg
    from psycopg.conninfo import make_conninfo
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        assert admin.info.server_version // 10000 == 17
        admin.execute((ROOT/'deploy/lg-kini-greenfield/manual/provision_voice_retention_worker.sql').read_text(), prepare=False)
        admin.execute((ROOT/'app/db/voice_retention_scope.sql').read_text(), prepare=False)
    def connect():
        return psycopg.connect(make_conninfo(pg17[0], user='kini_voice_retention_worker'))
    return connect


@pytest.fixture(params=['tuple', 'hybrid'])
def checked_row_factory(request):
    # Use the real factories: CLI purge passes PostgresConnection._connection,
    # whose HybridRow iterates mapping keys but supports positional indexing.
    from psycopg.rows import tuple_row
    from app.services.postgres_repository import hybrid_row
    return hybrid_row if request.param == 'hybrid' else tuple_row


@db_test
def test_exact_definition_and_worker_access_boundary(worker17, pg17, checked_row_factory):
    import psycopg
    with worker17() as db:
        db.row_factory = checked_row_factory
        assert inspect(db)['status'] == 'ready'
        for query in ('SELECT * FROM kini_private.voice_retention_accounts()',
                      'SELECT * FROM kini_private.accounts'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with db.transaction(): db.execute(query)
        with db.transaction():
            db.execute('SET LOCAL ROLE kini_voice_retention')
            assert db.execute('SELECT * FROM kini_private.voice_retention_accounts()').fetchall() == []
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        for role in ('kini_app', 'anon', 'authenticated', 'service_role'):
            assert not admin.execute('SELECT has_function_privilege(%s,%s,\'EXECUTE\')',
                                     (role, 'kini_private.voice_retention_accounts()')).fetchone()[0]


@db_test
@pytest.mark.parametrize('eol', ['\n', '\r\n'], ids=['LF', 'Windows-clipboard-CRLF'])
def test_scope_sql_keeps_exact_function_body_across_editor_line_endings(worker17, pg17, eol):
    import psycopg
    source = (ROOT/'app/db/voice_retention_scope.sql').read_text().replace('\n', eol)
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        with admin.transaction(force_rollback=True):
            admin.execute('DROP FUNCTION kini_private.voice_retention_accounts()')
            admin.execute(source, prepare=False)
            assert admin.execute("SELECT prosrc FROM pg_proc WHERE oid='kini_private.voice_retention_accounts()'::regprocedure").fetchone()[0] == DISCOVERY_BODY
            admin.execute('SET LOCAL SESSION AUTHORIZATION kini_voice_retention_worker')
            assert inspect(admin)['status'] == 'ready'


@db_test
@pytest.mark.parametrize('change,expected', [
    ("GRANT EXECUTE ON FUNCTION kini_private.voice_retention_accounts() TO PUBLIC", 'dynamic_discovery_contract'),
    ("ALTER FUNCTION kini_private.voice_retention_accounts() SECURITY INVOKER", 'dynamic_discovery_contract'),
    ("ALTER ROLE postgres NOBYPASSRLS", 'dynamic_discovery_contract'),
    ("DROP FUNCTION kini_private.voice_retention_accounts()", 'dynamic_discovery_contract'),
    ("ALTER FUNCTION kini_private.voice_retention_accounts() SET search_path=public,kini_private", 'dynamic_discovery_contract'),
    ("CREATE OR REPLACE FUNCTION kini_private.voice_retention_accounts() RETURNS SETOF text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,kini_private AS 'SELECT ''fake''::text'", 'dynamic_discovery_contract'),
    ("CREATE FUNCTION kini_private.voice_retention_accounts(integer) RETURNS text LANGUAGE sql AS 'SELECT ''fake''::text'", 'no_business_functions'),
    ("CREATE ROLE extra_worker NOLOGIN; GRANT kini_voice_retention TO extra_worker", 'exclusive_retention_membership'),
    ("CREATE ROLE worker_parent NOLOGIN; GRANT kini_voice_retention_worker TO worker_parent", 'worker_not_granted_to_other_roles'),
    ("GRANT SELECT(id) ON kini_private.accounts TO kini_voice_retention", 'no_business_access'),
])
def test_definition_acl_overload_membership_or_business_drift_blocks(worker17, pg17, change, expected, checked_row_factory):
    import psycopg
    # All drift is rolled back by the admin after probes; no fixture state persists.
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        with admin.transaction(force_rollback=True):
            admin.execute(change, prepare=False)
            # Probe same transaction as worker so uncommitted DDL is visible.
            admin.execute('SET LOCAL SESSION AUTHORIZATION kini_voice_retention_worker')
            admin.row_factory = checked_row_factory
            result = inspect(admin)
            assert result['status'] == 'blocked' and result['checks'][expected] is False, result


@db_test
def test_h3_discovery_snapshot_next_run_delete_and_real_scoped_purge(worker17, pg17):
    import psycopg
    from app.services.postgres_repository import PostgresConnection, hybrid_row
    from scripts.ops.purge_recommendation_conversations import purge
    a1, a3 = str(uuid4()), str(uuid4())
    s1, s3 = str(uuid4()), str(uuid4())
    def insert(admin, account, session):
        admin.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,%s,repeat('x',30),'fixture')", (account, account))
        admin.execute("INSERT INTO kini_private.conversation_sessions(id,account_id,storage_notice_version,status,ended_at) VALUES (%s,%s,'voice-text-30d-v1','ended',clock_timestamp())", (session, account))
    def discover(db):
        with db.transaction():
            db.execute('SET TRANSACTION READ ONLY')
            db.execute('SET LOCAL ROLE kini_voice_retention')
            return [r[0] for r in db.execute('SELECT * FROM kini_private.voice_retention_accounts()')]
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        insert(admin, a1, s1)
        with worker17() as db:
            first = discover(db); assert first == [a1]
            insert(admin, a3, s3)  # New household's first session commits after T0.
            assert first == [a1] and set(discover(db)) == {a1, a3}
            db.row_factory = hybrid_row
            # Missing scope exposes no session rows, even after discovery reveals IDs.
            with db.transaction():
                db.execute('SET LOCAL ROLE kini_voice_retention')
                assert db.execute('SELECT count(*) FROM kini_private.conversation_sessions').fetchone()[0] == 0
            assert purge(PostgresConnection(db), a3, apply=True) == {'expired_turns': 0, 'applied': True}
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_sessions WHERE id=%s', (s3,)).fetchone()[0] == 0
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_sessions WHERE id=%s', (s1,)).fetchone()[0] == 1
        with worker17() as db: assert discover(db) == [a1]
        admin.execute('DELETE FROM kini_private.accounts WHERE id=%s', (a1,))
        with worker17() as db: assert discover(db) == []
        admin.execute('DELETE FROM kini_private.accounts WHERE id=%s', (a3,))


@db_test
def test_discovered_household_expired_turn_message_cascade_and_live_preservation(worker17, pg17, monkeypatch):
    import psycopg
    from app.services.postgres_repository import PostgresConnection, hybrid_row
    from scripts.ops.purge_recommendation_conversations import purge
    from tests.test_recommendation_conversations import setup, start, post, turn
    configured = setup.__wrapped__(pg17, monkeypatch)
    expired, live = start(configured), start(configured)
    for session in (expired, live):
        assert post(configured, session, turn('20분으로 해줘')).status_code == 200
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        for table in ('conversation_turns', 'conversation_messages'):
            admin.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
            try:
                admin.execute(f"UPDATE kini_private.{table} SET created_at=created_at-interval '31 days', expires_at=expires_at-interval '31 days' WHERE session_id=%s", (expired,))
            finally:
                admin.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
        with worker17() as db:
            assert inspect(db)['status'] == 'ready'
            with db.transaction():
                db.execute('SET LOCAL ROLE kini_voice_retention')
                assert configured[2] in [r[0] for r in db.execute('SELECT * FROM kini_private.voice_retention_accounts()')]
            db.row_factory = hybrid_row
            assert purge(PostgresConnection(db), configured[2], apply=True)['expired_turns'] == 1
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_messages WHERE session_id=%s', (expired,)).fetchone()[0] == 0
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_messages WHERE session_id=%s', (live,)).fetchone()[0] == 2

@db_test
@pytest.mark.parametrize('historical_duplicate', [False, True], ids=['native-createrole-admin', 'historical-duplicate-fixture'])
def test_managed_nonsuper_dba_createrole_worker_admin_is_management_only(worker17, pg17, historical_duplicate, checked_row_factory):
    """Native creator grant; optional historical duplicate is explicitly seeded."""
    import psycopg
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        with admin.transaction(force_rollback=True):
            # Separate grantors reproduce the observed duplicate DBA memberships.
            admin.execute('CREATE ROLE fixture_retention_grantor SUPERUSER NOLOGIN')
            # A bootstrap superuser cannot lose SUPERUSER. Recreate the managed
            # postgres identity under a different bootstrap, only in this rollback.
            admin.execute('SET LOCAL SESSION AUTHORIZATION fixture_retention_grantor')
            admin.execute('ALTER ROLE postgres RENAME TO fixture_bootstrap')
            admin.execute('CREATE ROLE postgres LOGIN NOSUPERUSER CREATEROLE BYPASSRLS')
            admin.execute('ALTER FUNCTION kini_private.voice_retention_accounts() OWNER TO postgres')
            if historical_duplicate:
                admin.execute('GRANT kini_voice_retention TO postgres WITH ADMIN FALSE, INHERIT TRUE, SET TRUE')
                # Historical catalog fixture ONLY: native GRANT by a second
                # non-super grantor requires an extra ADMIN membership, which the
                # checker correctly rejects. Seed only its past grantor identity;
                # this does not claim native recreation of managed-server grants.
                admin.execute("UPDATE pg_auth_members SET grantor='fixture_retention_grantor'::regrole WHERE roleid='kini_voice_retention'::regrole AND member='postgres'::regrole")
            admin.execute('GRANT kini_voice_retention TO postgres WITH ADMIN TRUE, INHERIT FALSE, SET FALSE')
            grants = admin.execute("SELECT admin_option,inherit_option,set_option FROM pg_auth_members WHERE roleid='kini_voice_retention'::regrole AND member='postgres'::regrole").fetchall()
            expected = [(False, True, True), (True, False, False)] if historical_duplicate else [(True, False, False)]
            assert sorted(grants) == expected
            admin.execute('DROP OWNED BY kini_voice_retention_worker')
            admin.execute('DROP ROLE kini_voice_retention_worker')
            admin.execute('SET LOCAL ROLE postgres')
            assert admin.execute("SELECT rolsuper,rolcreaterole,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone() == (False, True, True)
            admin.execute('CREATE ROLE kini_voice_retention_worker LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION')
            admin.execute('GRANT kini_voice_retention TO kini_voice_retention_worker WITH ADMIN FALSE, INHERIT FALSE, SET TRUE')
            automatic = admin.execute("SELECT admin_option,inherit_option,set_option FROM pg_auth_members WHERE roleid='kini_voice_retention_worker'::regrole AND member='postgres'::regrole").fetchall()
            assert automatic == [(True, False, False)]
            # The connection was authenticated as the original DBA before the
            # rollback-only NOSUPER simulation; no real login/role is modified.
            admin.execute('SET LOCAL SESSION AUTHORIZATION kini_voice_retention_worker')
            admin.row_factory = checked_row_factory
            result = inspect(admin)
            assert result['status'] == 'ready', result


@db_test
@pytest.mark.parametrize('change,expected', [
    ("CREATE ROLE unexpected_login LOGIN; GRANT kini_voice_retention TO unexpected_login WITH ADMIN FALSE, INHERIT FALSE, SET TRUE", 'exclusive_retention_membership'),
    ("CREATE ROLE unexpected_admin LOGIN; GRANT kini_voice_retention TO unexpected_admin WITH ADMIN TRUE, INHERIT FALSE, SET FALSE", 'exclusive_retention_membership'),
    ("CREATE ROLE unexpected_inheritor NOLOGIN; GRANT kini_voice_retention TO unexpected_inheritor WITH ADMIN FALSE, INHERIT TRUE, SET FALSE", 'exclusive_retention_membership'),
    ("CREATE ROLE unexpected_parent NOLOGIN; GRANT kini_voice_retention_worker TO unexpected_parent WITH ADMIN TRUE, INHERIT FALSE, SET FALSE", 'worker_not_granted_to_other_roles'),
    ("ALTER ROLE postgres NOBYPASSRLS; GRANT kini_voice_retention TO postgres WITH ADMIN TRUE, INHERIT FALSE, SET FALSE", 'dynamic_discovery_contract'),
    ("CREATE ROLE fake_scope_owner BYPASSRLS NOLOGIN; ALTER FUNCTION kini_private.voice_retention_accounts() OWNER TO fake_scope_owner; GRANT kini_voice_retention TO fake_scope_owner WITH ADMIN TRUE, INHERIT FALSE, SET FALSE", 'dynamic_discovery_contract'),
])
def test_management_exception_never_accepts_restricted_members_or_unverified_owner(worker17, pg17, change, expected, checked_row_factory):
    import psycopg
    with psycopg.connect(pg17[0], autocommit=True) as admin:
        with admin.transaction(force_rollback=True):
            admin.execute(change, prepare=False)
            admin.execute('SET LOCAL SESSION AUTHORIZATION kini_voice_retention_worker')
            admin.row_factory = checked_row_factory
            result = inspect(admin)
            assert result['status'] == 'blocked' and result['checks'][expected] is False, result

@db_test
def test_purge_adapter_underlying_hybrid_connection_checks_values_not_mapping_keys(worker17, pg17):
    """Exercise the same raw connection handed to CLI preflight, without fake TLS."""
    from app.services.postgres_repository import PostgresConnection, HybridRow, hybrid_row
    with worker17() as raw:
        raw.row_factory = hybrid_row
        adapter = PostgresConnection(raw)
        row = adapter._connection.execute('SELECT member,set_option,inherit_option,admin_option FROM pg_auth_members WHERE roleid=\'kini_voice_retention\'::regrole AND member=current_user::regrole').fetchone()
        assert isinstance(row, HybridRow)
        assert tuple(row) == ('member', 'set_option', 'inherit_option', 'admin_option')
        assert tuple(row[i] for i in range(1, 4)) == (True, False, False)
        # End the row-shape probe before inspect() starts its read-only transaction.
        raw.rollback()
        result = inspect(adapter._connection)
        assert result['status'] == 'ready' and result['checks']['exclusive_retention_membership'] is True
