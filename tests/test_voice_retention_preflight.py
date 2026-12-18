"""Owned Docker DB only; no credentials, production writes or external services."""
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.ops.check_voice_retention import inspect, check_connection, normalized
from scripts.ops.check_voice_retention_run import evaluate, main as journal_main


def test_predicate_normalization_preserves_security_meaning():
    reference = "account_id = nullif(current_setting('kini.account_id',true),'')::uuid"
    optimized = '''(account_id = ( SELECT (NULLIF(current_setting('kini.account_id'::text, true), ''::text))::uuid AS "nullif"))'''
    assert normalized(reference) == normalized(optimized)
    assert normalized(reference + ' OR true') != normalized(reference)


def test_live_connection_gate_requires_verify_full_before_any_query():
    db = Mock()
    db.info.get_parameters.return_value = {'sslmode': 'require'}
    with pytest.raises(ValueError, match='retention_tls_required'):
        check_connection(db)
    db.execute.assert_not_called()


def event(message, *, hour=4, unit='kini-voice-retention.service'):
    from datetime import datetime, timezone
    timestamp = datetime(2026, 12, 9, hour, tzinfo=timezone.utc).timestamp()
    return json.dumps({'__REALTIME_TIMESTAMP': str(int(timestamp * 1_000_000)),
                       '_SYSTEMD_UNIT': unit, 'MESSAGE': json.dumps({'run_id': 'synthetic', **message})})


def completed(**changes):
    return {'event': 'run_completed', 'status': 'succeeded', 'mode': 'apply',
            'accounts_expected': 2, 'accounts_attempted': 2, 'accounts_completed': 2,
            'failures': 0, 'discovery_source': 'database_function', 'discovery_completed': True, **changes}


def boundary():
    from datetime import datetime, timezone
    return datetime(2026, 12, 9, 3, tzinfo=timezone.utc)


def test_journal_requires_complete_actual_apply_and_exact_count_types():
    assert evaluate([event(completed())], not_before=boundary())['status'] == 'succeeded'
    for change in ({'mode': 'dry_run'}, {'failures': 1}, {'failures': False},
                   {'accounts_expected': 0}, {'accounts_completed': 1},
                   {'accounts_attempted': True}, {'status': 'failed'}):
        assert evaluate([event(completed(**change))], not_before=boundary())['status'] == 'failed'


def test_journal_does_not_treat_old_foreign_or_truncated_run_as_success():
    for lines in ([], ['invalid'], [event(completed(), hour=2)],
                  [event(completed(), unit='another.service')]):
        assert evaluate(lines, not_before=boundary())['status'] == 'missing'
    for latest in ({'event': 'run_failed'}, {'event': 'run_started'}):
        assert evaluate([event(completed()), event(latest, hour=5)], not_before=boundary())['status'] == 'failed'


def test_journal_failure_does_not_print_raw_diagnostics(capsys):
    with patch('scripts.ops.check_voice_retention_run.subprocess.run', side_effect=OSError('SYNTHETIC_SECRET')):
        assert journal_main(['--not-before', '2020-01-01T03:00:00+09:00']) == 1
    assert 'SYNTHETIC_SECRET' not in capsys.readouterr().out


@pytest.fixture(scope='module')
def rehearsal():
    # Reuse the existing module fixture; it never accepts a supplied DB URL.
    from tests.test_recommendation_conversations import pg
    yield from pg.__wrapped__()


@pytest.fixture(scope='module')
def worker(rehearsal):
    import psycopg
    from psycopg.conninfo import make_conninfo
    from app.services.postgres_repository import hybrid_row
    root = Path(__file__).resolve().parents[1]
    with psycopg.connect(rehearsal[0], autocommit=True) as admin:
        admin.execute((root/'deploy/lg-kini-greenfield/manual/provision_voice_retention_worker.sql').read_text(), prepare=False)
        admin.execute((root/'app/db/voice_retention_scope.sql').read_text(), prepare=False)
    def connect():
        return psycopg.connect(make_conninfo(rehearsal[0], user='kini_voice_retention_worker'), row_factory=hybrid_row)
    return connect


# Keep the owned DB tests opt-in while allowing pure journal/TLS tests everywhere.
db_test = pytest.mark.skipif(__import__('os').getenv('KINI_RUN_VOICE_DB_TESTS') != '1',
                            reason='owned disposable PostgreSQL opt-in')


@db_test
def test_provisioned_worker_passes_readonly_gate_and_has_no_implicit_table_access(worker):
    with worker() as db:
        result = inspect(db)
        assert result['status'] == 'ready', result
        assert db.execute("SELECT has_table_privilege(current_user,c.oid,'SELECT') FROM pg_class c "
                          "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' "
                          "AND c.relname='conversation_turns'").fetchone()[0] is False


@db_test
def test_admin_cannot_pass_as_retention_identity(rehearsal):
    import psycopg
    with psycopg.connect(rehearsal[0]) as db:
        result = inspect(db)
        assert result['status'] == 'blocked' and result['checks']['restricted_login'] is False


@db_test
def test_gate_preserves_repository_connection_for_real_scoped_purge(worker):
    from uuid import uuid4
    from app.services.postgres_repository import hybrid_row, PostgresConnection
    from scripts.ops.purge_recommendation_conversations import purge
    with worker() as raw:
        raw.row_factory = hybrid_row
        assert inspect(raw)['status'] == 'ready'
        # Preflight must neither close the connection nor leave it read-only.
        # A nonexistent synthetic UUID has no rows; this still exercises real
        # SET LOCAL ROLE/scope and both DELETE statements under the worker.
        result = purge(PostgresConnection(raw), str(uuid4()), apply=True)
        assert result == {'expired_turns': 0, 'applied': True}


@db_test
def test_runtime_hardening_removes_admin_flags_and_preserves_app_access(rehearsal):
    import psycopg
    from psycopg.conninfo import make_conninfo
    root = Path(__file__).resolve().parents[1]
    with psycopg.connect(rehearsal[0], autocommit=True) as admin:
        admin.execute('CREATE ROLE synthetic_app_worker LOGIN INHERIT CREATEROLE CREATEDB REPLICATION')
        admin.execute('GRANT kini_app TO synthetic_app_worker')
        before = admin.execute("SELECT has_table_privilege('synthetic_app_worker','kini_private.members','SELECT,INSERT,UPDATE')").fetchone()
        admin.execute("SELECT set_config('kini.reviewed_runtime_login','synthetic_app_worker',false)")
        admin.execute((root/'deploy/lg-kini-greenfield/manual/harden_voice_runtime_login.sql').read_text(), prepare=False)
        assert admin.execute("SELECT has_table_privilege('synthetic_app_worker','kini_private.members','SELECT,INSERT,UPDATE')").fetchone() == before
    with psycopg.connect(make_conninfo(rehearsal[0], user='synthetic_app_worker')) as db:
        result = inspect(db, mode='app')
        assert result['status'] == 'ready', result


@pytest.fixture
def conversation_setup(rehearsal, monkeypatch):
    from tests.test_recommendation_conversations import setup
    return setup.__wrapped__(rehearsal, monkeypatch)


@db_test
def test_dedicated_worker_deletes_expired_graph_and_preserves_live_records(worker, rehearsal, conversation_setup):
    import psycopg
    from app.services.postgres_repository import PostgresConnection
    from scripts.ops.purge_recommendation_conversations import purge
    from tests.test_recommendation_conversations import start, post, turn, voice_snapshot
    expired = start(conversation_setup)
    live = start(conversation_setup)
    for session in (expired, live):
        assert post(conversation_setup, session, turn('20분으로 해줘')).status_code == 200
    with psycopg.connect(rehearsal[0], autocommit=True) as admin:
        for table in ('conversation_turns', 'conversation_messages'):
            admin.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
            try:
                admin.execute(f"UPDATE kini_private.{table} SET created_at=created_at-interval '31 days', "
                              "expires_at=expires_at-interval '31 days' WHERE session_id=%s", (expired,))
            finally:
                admin.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
        before = voice_snapshot(admin)
        with worker() as raw:
            assert inspect(raw)['status'] == 'ready'
            assert purge(PostgresConnection(raw), conversation_setup[2]) == {'expired_turns': 1, 'applied': False}
        assert voice_snapshot(admin) == before
        with worker() as raw:
            assert purge(PostgresConnection(raw), conversation_setup[2], apply=True)['expired_turns'] == 1
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_messages WHERE session_id=%s', (expired,)).fetchone()[0] == 0
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_messages WHERE session_id=%s', (live,)).fetchone()[0] == 2


@db_test
def test_account_delete_cascades_conversation_graph_only_for_that_account(rehearsal, conversation_setup):
    import psycopg
    from uuid import uuid4
    from tests.test_recommendation_conversations import start, post, turn
    sid = start(conversation_setup)
    assert post(conversation_setup, sid, turn('20분으로 해줘')).status_code == 200
    other_session = str(uuid4())
    with psycopg.connect(rehearsal[0], autocommit=True) as admin:
        admin.execute('INSERT INTO kini_private.conversation_sessions(id,account_id,storage_notice_version) '
                      "VALUES (%s,%s,'voice-text-30d-v1')", (other_session, conversation_setup[3]))
        admin.execute('DELETE FROM kini_private.accounts WHERE id=%s', (conversation_setup[2],))
        for table in ('conversation_sessions', 'conversation_turns', 'conversation_messages'):
            assert admin.execute(f'SELECT count(*) FROM kini_private.{table} WHERE account_id=%s',
                                 (conversation_setup[2],)).fetchone()[0] == 0
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_sessions WHERE id=%s', (other_session,)).fetchone()[0] == 1


@db_test
@pytest.mark.parametrize('change,undo,check', [
    ('GRANT SELECT(id) ON kini_private.accounts TO kini_voice_retention_worker',
     'REVOKE SELECT(id) ON kini_private.accounts FROM kini_voice_retention_worker', 'no_business_access'),
    ('GRANT DELETE ON kini_private.meals TO kini_voice_retention',
     'REVOKE DELETE ON kini_private.meals FROM kini_voice_retention', 'no_business_access'),
    ('GRANT kini_app TO kini_voice_retention_worker',
     'REVOKE kini_app FROM kini_voice_retention_worker', 'no_extra_memberships'),
    ('ALTER ROLE kini_voice_retention_worker BYPASSRLS',
     'ALTER ROLE kini_voice_retention_worker NOBYPASSRLS', 'restricted_login'),
    ('ALTER TABLE kini_private.conversation_turns NO FORCE ROW LEVEL SECURITY',
     'ALTER TABLE kini_private.conversation_turns FORCE ROW LEVEL SECURITY', 'conversation_turns_rls'),
    ('ALTER TABLE kini_private.conversation_messages DISABLE TRIGGER voice_record_guard',
     'ALTER TABLE kini_private.conversation_messages ENABLE TRIGGER voice_record_guard', 'conversation_messages_guard'),
    ('CREATE POLICY extra_voice_read ON kini_private.conversation_turns FOR SELECT TO kini_voice_retention USING (true)',
     'DROP POLICY extra_voice_read ON kini_private.conversation_turns', 'conversation_turns_policies'),
    ('GRANT UPDATE(status) ON kini_private.conversation_sessions TO kini_voice_retention',
     'REVOKE UPDATE(status) ON kini_private.conversation_sessions FROM kini_voice_retention', 'conversation_sessions_retention_acl'),
])
def test_privilege_or_rls_drift_blocks_gate(worker, rehearsal, change, undo, check):
    import psycopg
    with psycopg.connect(rehearsal[0], autocommit=True) as admin:
        admin.execute(change)
        try:
            with worker() as db:
                result = inspect(db)
            assert result['status'] == 'blocked' and result['checks'][check] is False, result
        finally:
            admin.execute(undo)
