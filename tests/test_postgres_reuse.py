from types import SimpleNamespace
import sys
from contextlib import contextmanager

import pytest

from app.services import postgres_repository as repository


def test_scoped_query_syncs_scope_and_read_before_consuming_result():
    events = []
    class Raw:
        @contextmanager
        def pipeline(self):
            events.append('start')
            yield
            events.append('sync')
        def execute(self, query, params):
            events.append('scope' if 'set_config' in query else 'query')
            def fetchone():
                assert events[-1] == 'sync'
                return {'active': True}
            return SimpleNamespace(description=None, fetchone=fetchone)
    db = repository.PostgresConnection(Raw())
    row = db.scoped_query('SELECT active FROM accounts WHERE id=?', ('account',), account_id='account').fetchone()
    assert row == {'active': True}
    assert events == ['start', 'scope', 'query', 'sync']


def test_scoped_query_never_returns_data_when_pipeline_sync_fails():
    class Raw:
        @contextmanager
        def pipeline(self):
            yield
            raise RuntimeError('scope setup failed')
        def execute(self, *args):
            return SimpleNamespace(description=None, fetchone=lambda: pytest.fail('unscoped result'))
    db = repository.PostgresConnection(Raw())
    with pytest.raises(RuntimeError, match='scope setup failed'):
        db.scoped_query('SELECT active FROM accounts', account_id='account')


def test_read_batch_waits_for_sync_and_keeps_result_order():
    events = []
    class Raw:
        @contextmanager
        def pipeline(self):
            events.append('start')
            yield
            events.append('sync')
        def execute(self, query, params):
            events.append(query)
            def fetchone():
                assert events[-1] == 'sync'
                return params
            return SimpleNamespace(description=None, fetchone=fetchone)
    db = repository.PostgresConnection(Raw())
    first, second = db.read_batch([('SELECT ?', (1,)), ('SELECT ?', (2,))])
    assert (first.fetchone(), second.fetchone()) == ((1,), (2,))
    assert events == ['start', 'SELECT %s', 'SELECT %s', 'sync']
    with pytest.raises(ValueError):
        db.read_batch([('DELETE FROM accounts', ())])


@pytest.fixture
def connections(monkeypatch):
    made = []
    class Raw:
        closed = broken = False
        scope = None
        def execute(self, query, params=()):
            if 'set_config' in query: self.scope = params
            return SimpleNamespace(description=None)
        def rollback(self): self.scope = None
        def commit(self): self.scope = None
        def close(self): self.closed = True
    def connect(*args, **kwargs):
        raw = Raw(); made.append(raw); return raw
    monkeypatch.setitem(sys.modules, 'psycopg', SimpleNamespace(connect=connect))
    monkeypatch.setenv('KINI_DB_REUSE', '1')
    monkeypatch.setenv('KINI_DATABASE_URL', 'postgresql://synthetic@localhost/synthetic')
    monkeypatch.setattr(repository._idle_connection, 'slot', None, raising=False)
    yield made
    slot = getattr(repository._idle_connection, 'slot', None)
    if slot: slot[1].close()
    repository._idle_connection.slot = None


def test_reuse_rolls_back_scope_and_returns_fresh_identity_adapter(connections):
    first = repository.connect_postgres()
    raw = first._connection
    first.set_lg_scope(account_id='first-account')
    assert raw.scope == ('first-account', '')
    first.close(); first.close()
    assert raw.scope is None and first._connection is None
    second = repository.connect_postgres()
    assert second is not first and second._connection is raw
    assert second._lg_scope is None
    second.set_lg_scope(account_id='second-account')
    assert raw.scope == ('second-account', '')
    second.close()
    assert len(connections) == 1


def test_nested_requests_do_not_share_live_connection(connections):
    first, second = repository.connect_postgres(), repository.connect_postgres()
    assert first._connection is not second._connection
    raw = first._connection
    first.close(); second.close()
    assert raw.closed and len(connections) == 2


def test_broken_connection_is_discarded(connections):
    db = repository.connect_postgres(); raw = db._connection
    db.close(); raw.broken = True
    next_db = repository.connect_postgres()
    assert next_db._connection is not raw and raw.closed
    next_db.close()


def test_rollback_failure_never_leaves_a_reusable_scope(connections):
    db = repository.connect_postgres(); raw = db._connection
    raw.rollback = lambda: (_ for _ in ()).throw(OSError('synthetic disconnect'))
    db.close()
    assert raw.closed and repository._idle_connection.slot is None


def test_changed_connection_configuration_discards_old_socket(connections, monkeypatch):
    first = repository.connect_postgres(); raw = first._connection; first.close()
    monkeypatch.setenv('KINI_DATABASE_URL', 'postgresql://synthetic@localhost/other')
    second = repository.connect_postgres()
    assert second._connection is not raw and raw.closed
    second.close()


def test_default_keeps_disposable_connection_policy(connections, monkeypatch):
    monkeypatch.delenv('KINI_DB_REUSE')
    db = repository.connect_postgres(); raw = db._connection; db.close()
    assert raw.closed and repository._idle_connection.slot is None
