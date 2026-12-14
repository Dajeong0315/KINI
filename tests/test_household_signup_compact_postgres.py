"""Signup against the production text-ID shape in a disposable loopback DB."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os

import pytest


@pytest.fixture(scope='module')
def compact_signup_db():
    psycopg = pytest.importorskip('psycopg')
    dsn = os.getenv('KINI_ACCOUNT_RLS_TEST_ADMIN_URL')
    if not dsn:
        pytest.skip('Disposable account RLS database not configured')
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    assert info.get('host') in {'127.0.0.1', 'localhost'}
    assert info.get('dbname') == 'kini_account_rls_test'
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute('CREATE DATABASE kini_signup_compact_test')
    info['dbname'] = 'kini_signup_compact_test'
    with psycopg.connect(**info) as db:
        db.execute("""
            CREATE SCHEMA kini_private;
            GRANT USAGE ON SCHEMA kini_private TO kini_app;
            CREATE TABLE kini_private.accounts (
                id text PRIMARY KEY, login_name text NOT NULL UNIQUE,
                password_hash text NOT NULL, household_name text NOT NULL,
                settings jsonb NOT NULL DEFAULT '{}', active boolean NOT NULL DEFAULT true,
                auth_version integer NOT NULL DEFAULT 1,
                created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
            ALTER TABLE kini_private.accounts ENABLE ROW LEVEL SECURITY;
            CREATE POLICY own_account ON kini_private.accounts FOR SELECT TO kini_app
              USING (id=current_setting('kini.account_id',true));
            GRANT SELECT ON kini_private.accounts TO kini_app;
            INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name)
              VALUES ('H000001','existing-one','scrypt:synthetic-existing','Existing one'),
                     ('H000002','existing-two','scrypt:synthetic-existing','Existing two');
        """)
        db.execute((Path(__file__).parents[1]/'app/db/lg_kini_household_signup.sql').read_text(encoding='utf-8'))
    return info


def test_compact_signup_concurrency_and_no_existing_row_changes(compact_signup_db):
    import psycopg
    from psycopg.errors import InsufficientPrivilege, UniqueViolation
    info = compact_signup_db
    with psycopg.connect(**info) as db:
        before = db.execute("SELECT to_jsonb(a) FROM kini_private.accounts a ORDER BY id").fetchall()

    def register(index):
        with psycopg.connect(**info) as db:
            db.execute('SET ROLE kini_app')
            assert db.execute('SELECT count(*) FROM kini_private.accounts').fetchone()[0] == 0
            return db.execute("SELECT * FROM kini_private.register_household(%s,'scrypt:synthetic-password-hash',%s,'{}','{}')",
                              (f'parallel-{index}',f'Synthetic {index}')).fetchone()[0]
    with ThreadPoolExecutor(max_workers=4) as workers:
        ids = list(workers.map(register, range(4)))
    assert set(ids) == {'H000003','H000004','H000005','H000006'}
    with psycopg.connect(**info) as db:
        assert db.execute("SELECT to_jsonb(a) FROM kini_private.accounts a WHERE id IN ('H000001','H000002') ORDER BY id").fetchall() == before
        db.execute('SET ROLE kini_app')
        with pytest.raises(UniqueViolation), db.transaction():
            db.execute("SELECT * FROM kini_private.register_household('parallel-0','scrypt:synthetic-password-hash','Duplicate','{}','{}')")
        with pytest.raises(InsufficientPrivilege), db.transaction():
            db.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES ('H000099','direct','scrypt:synthetic-password-hash','Direct')")
        assert not db.execute("SELECT has_function_privilege('anon','kini_private.register_household(text,text,text,jsonb,jsonb)','EXECUTE')").fetchone()[0]
