"""Small PostgreSQL connection adapter used by the service repositories.

Runtime code only opens a connection. Schema changes are applied by the
explicit migration command in scripts/database/run_migrations.py.
"""
from __future__ import annotations

import os
import re
import threading
from contextlib import contextmanager
from vision.db.storage_sql import storage_sql, StorageCursor

_idle_connection = threading.local()


def _qmark_to_postgres(query: str) -> str:
    """Keep the existing repository contract while using psycopg placeholders."""
    return query.replace("?", "%s")


class HybridRow(dict):
    """Mapping row compatible with legacy tuple-style fetchone()[0] callers."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def hybrid_row(cursor):
    if cursor.description is None:
        return None
    columns = [column.name for column in cursor.description]
    return lambda values: HybridRow(zip(columns, values))


class PostgresConnection:
    is_postgres = True

    def __init__(self, connection, *, release=None):
        self._connection = connection
        self._release = release
        self._lg_scope = None
        self._lg_scope_pending = False

    def set_lg_scope(self, *, account_id=None, login_name=None):
        """Use transaction-local RLS context; never leave scope on a pooled session."""
        if (account_id is None) == (login_name is None):
            raise ValueError('Exactly one LG account or login scope is required')
        self._lg_scope = (account_id or '', login_name or '')
        self._lg_scope_pending = True
        self._ensure_lg_scope()

    def _ensure_lg_scope(self):
        if self._lg_scope_pending:
            self._connection.execute(
                "SELECT set_config('kini.account_id', %s, true), "
                "set_config('kini.login_name', lower(%s), true)", self._lg_scope)
            self._lg_scope_pending = False

    def scoped_query(self, query, params=(), *, account_id=None, login_name=None):
        """Send BEGIN, transaction-local RLS and the first read in one flight.

        The result is consumed only after pipeline sync, so a scope failure
        aborts the query rather than returning an unscoped authentication row.
        """
        with self._connection.pipeline():
            self.set_lg_scope(account_id=account_id, login_name=login_name)
            cursor = self._connection.execute(_qmark_to_postgres(storage_sql(query)), params)
        return PostgresCursor(cursor)

    def execute(self, query, params=()):
        self._ensure_lg_scope()
        query = _qmark_to_postgres(storage_sql(query))
        match = re.match(r"\s*INSERT\s+INTO\s+([a-z_]+)\s*\([^)]*\)", query, re.I)
        if match and "RETURNING" not in query.upper() and match.group(1) in {"households", "members", "ingredients", "inventory_items", "inventory_events", "meal_sessions", "recipes", "recommendation_requests", "recommendation_feedback", "preference_evidence", "inferred_preferences", "meal_records", "meal_record_items", "cooking_sessions"}:
            query += " RETURNING id"
        return PostgresCursor(self._connection.execute(query, params))

    def read_batch(self, statements):
        """Run independent SELECTs in one flight; consume only after sync."""
        if not statements or any(not re.match(r'\s*SELECT\b', sql, re.I) for sql, _ in statements):
            raise ValueError('read_batch requires SELECT statements')
        with self._connection.pipeline():
            self._ensure_lg_scope()
            cursors = [self._connection.execute(_qmark_to_postgres(storage_sql(sql)), params)
                       for sql, params in statements]
        return [PostgresCursor(cursor) for cursor in cursors]

    def executemany(self, query, params_seq):
        self._ensure_lg_scope()
        with self._connection.cursor() as cursor:
            cursor.executemany(_qmark_to_postgres(storage_sql(query)), params_seq)
            return cursor

    def cursor(self, *args, **kwargs):
        self._ensure_lg_scope()
        return StorageCursor(self._connection.cursor(*args, **kwargs))

    def commit(self):
        try:
            return self._connection.commit()
        finally:
            self._lg_scope_pending = self._lg_scope is not None

    def rollback(self):
        try:
            return self._connection.rollback()
        finally:
            self._lg_scope_pending = self._lg_scope is not None

    def close(self):
        if self._release is not None:
            connection, self._connection = self._connection, None
            if connection is None:
                return
            try:
                # Drop all transaction-local account/login scope, locks and
                # uncommitted work BEFORE another request can lease this socket.
                connection.rollback()
            except Exception:
                connection.close()
                return
            self._lg_scope = None
            self._lg_scope_pending = False
            self._release(connection)
            return
        return self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


class PostgresCursor:
    def __init__(self, cursor):
        self._cursor = cursor
        self.lastrowid = None
        self._buffered = None
        if cursor.description and len(cursor.description) == 1 and cursor.description[0].name == "id":
            self._buffered = cursor.fetchone()
            self.lastrowid = self._buffered["id"] if self._buffered else None

    def fetchone(self):
        if self._buffered is not None:
            row, self._buffered = self._buffered, None
            return row
        return self._cursor.fetchone()

    def fetchall(self):
        rows = []
        if self._buffered is not None:
            rows.append(self._buffered)
            self._buffered = None
        return rows + list(self._cursor.fetchall())

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def rowcount(self):
        return self._cursor.rowcount


def database_schema():
    """One explicit schema; never fall through to a different public catalog."""
    schema = os.getenv("KINI_DB_SCHEMA", "public")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
        raise RuntimeError("KINI_DB_SCHEMA must be a lowercase PostgreSQL identifier")
    if schema.startswith("pg_") or schema in {"auth", "storage", "vault", "information_schema", "supabase_migrations"}:
        raise RuntimeError("KINI_DB_SCHEMA cannot be a system or Supabase managed schema")
    return schema


def connect_postgres():
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - dependency is deployment-only
        raise RuntimeError("PostgreSQL backend requires psycopg[binary]") from exc
    url = os.getenv("KINI_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("KINI_DATABASE_URL is required for PostgreSQL backend")
    schema = database_schema()
    timeout = int(os.getenv("KINI_DB_CONNECT_TIMEOUT", "5"))
    if not 1 <= timeout <= 60:
        raise RuntimeError("KINI_DB_CONNECT_TIMEOUT must be between 1 and 60 seconds")
    # A single idle connection per thread, only on explicitly opted-in runtimes.
    # Persistent read children are single-threaded; sockets are never shared
    # concurrently, and a NEW adapter carries each request's RLS identity.
    reuse = os.getenv('KINI_DB_REUSE') == '1'
    key = (os.getpid(), url, schema, timeout)
    cached = getattr(_idle_connection, 'slot', None) if reuse else None
    if reuse:
        _idle_connection.slot = None
    connection = None
    if cached is not None:
        previous_key, previous = cached
        if previous_key == key and not previous.closed and not previous.broken:
            connection = previous
        else:
            previous.close()
    if connection is None:
        connection = psycopg.connect(
        url, row_factory=hybrid_row, connect_timeout=timeout,
        options=f"-c search_path={schema},pg_catalog -c statement_timeout=15000",
        )
    if not reuse:
        return PostgresConnection(connection)
    def release(raw):
        if raw.closed or raw.broken:
            raw.close()
            return
        old = getattr(_idle_connection, 'slot', None)
        if old is not None:
            old[1].close()
        _idle_connection.slot = (key, raw)
    return PostgresConnection(connection, release=release)


@contextmanager
def postgres_transaction(db):
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
