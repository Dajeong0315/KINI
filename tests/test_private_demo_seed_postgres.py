"""The example uses all eight existing tables, but only its own fake household."""
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb
from werkzeug.security import check_password_hash

from tests.test_private_eight_cutover_postgres import database_url, ACCOUNT as ORIGINAL_ACCOUNT
from scripts.database.build_private_demo_seed import build, ACCOUNT, MEMBER, STOCK, LABEL

pytestmark=pytest.mark.skipif(not __import__('os').getenv('KINI_EIGHT_TEST_ADMIN_URL'),reason='disposable PostgreSQL required')
TABLES=['accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs']


def test_isolated_visible_seed_and_conserved_original_records(database_url):
    with psycopg.connect(database_url) as db:
        db.execute("SET LOCAL timezone='Asia/Seoul'")
        before={t:db.execute(f'SELECT md5(coalesce(string_agg(to_jsonb(x)::text,\'\' ORDER BY id),\'\')) FROM kini_private.{t} x').fetchone()[0] for t in TABLES}
        script=build()
        db.execute(script.replace('COMMIT;',''))
        for table in TABLES:
            assert db.execute(f'SELECT count(*) FROM kini_private.{table} WHERE data_label=%s',(LABEL,)).fetchone()[0]>=1
            assert db.execute(f"SELECT md5(coalesce(string_agg((to_jsonb(x)-'data_label')::text,'' ORDER BY id),'')) FROM kini_private.{table} x WHERE data_label<>%s",(LABEL,)).fetchone()[0]==before[table]
        assert db.execute('SELECT count(*) FROM pg_tables WHERE schemaname=\'kini_private\'').fetchone()[0]==8
        row=db.execute('SELECT login_name,password_hash,active FROM kini_private.accounts WHERE id=%s',(ACCOUNT,)).fetchone()
        assert row[0]=='demo' and check_password_hash(row[1],'demo1234') and row[2] is False
        assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(STOCK,)).fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM kini_private.inventory_events WHERE account_id=%s',(ACCOUNT,)).fetchone()[0]==2
        assert db.execute('SELECT count(*) FROM kini_private.meals WHERE member_id=%s',(MEMBER,)).fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' AND c.relkind='r' AND c.relrowsecurity AND c.relforcerowsecurity").fetchone()[0]==8
        overview=(Path(__file__).resolve().parents[1]/'app/db/private_v2/demo_overview.sql').read_text(encoding='utf-8')
        rows=db.execute(overview.replace('BEGIN READ ONLY;','').replace('COMMIT;','')).fetchall()
        assert len(rows)==8 and all(r[0]==LABEL and r[3]>=1 for r in rows)
        with pytest.raises(psycopg.Error):
            with db.transaction():
                db.execute("INSERT INTO kini_private.members(account_id,name,age,data_label) VALUES(%s,'fake',20,%s)",(ORIGINAL_ACCOUNT,LABEL))
        with pytest.raises(psycopg.Error):
            with db.transaction():
                db.execute("INSERT INTO kini_private.members(account_id,name,age) VALUES(%s,'unmarked fake',20)",(ACCOUNT,))
        with pytest.raises(psycopg.Error):
            with db.transaction():
                db.execute(build(add_labels=False).replace('BEGIN;','').replace('COMMIT;',''))
        db.rollback()


def test_rollback_refuses_seeded_data_without_changing_schemas(database_url):
    root = Path(__file__).resolve().parents[1]
    with psycopg.connect(database_url) as db:
        db.execute(build().replace('COMMIT;', ''))
        rollback = (root / 'app/db/private_v2/rollback.sql').read_text(encoding='utf-8')
        rollback = rollback.replace('BEGIN;', '').replace('COMMIT;', '')
        with pytest.raises(psycopg.Error, match='new_data_exists_manual_reconciliation_required'):
            with db.transaction():
                db.execute(rollback)
        assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s', (STOCK,)).fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM kini_private_archive_20261202.local_accounts').fetchone()[0] == 1
        assert db.execute("SELECT to_regnamespace('kini_private_v2_retired_20261202')").fetchone()[0] is None
        db.rollback()
