"""Real PostgreSQL cutover/constraint tests in a newly created disposable DB."""
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from scripts.database.build_private_eight_cutover import build

ROOT = Path(__file__).resolve().parents[1]
ADMIN_URL = os.getenv('KINI_EIGHT_TEST_ADMIN_URL')
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason='explicit disposable PostgreSQL URL required')
ACCOUNT = UUID('00000000-0000-4000-8000-000000000501')
MEMBER = UUID(hashlib.md5(b'kini:v2:member:501').hexdigest())
STOCK = UUID(hashlib.md5(b'kini:v2:stock:501').hexdigest())
REF = {'source': 'synthetic', 'id': 'recipe-1', 'version': 'test-v1'}


@pytest.fixture(scope='module')
def database_url():
    name = 'kini_eight_test_' + uuid4().hex[:12]
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        for role in ('kini_migrator', 'kini_app', 'anon', 'authenticated', 'service_role'):
            if not admin.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (role,)).fetchone():
                admin.execute(sql.SQL('CREATE ROLE {}').format(sql.Identifier(role)))
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    url = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name)
    with psycopg.connect(url, autocommit=True) as db:
        db.execute('CREATE SCHEMA kini_private AUTHORIZATION kini_migrator')
        db.execute('SET search_path=kini_private,pg_catalog')
        for path in sorted((ROOT / 'app/db/migrations').glob('*.sql')):
            if not path.name.startswith('018_'):
                db.execute(path.read_text(encoding='utf-8'))
        db.execute("INSERT INTO households(id,name) VALUES(501,'synthetic household')")
        db.execute('INSERT INTO local_accounts(id,login_name,password_hash) VALUES(%s,%s,%s)',
                   (ACCOUNT, 'synthetic_account', 'scrypt:synthetic_disposable_hash'))
        db.execute("INSERT INTO account_households VALUES(%s,501,'owner')", (ACCOUNT,))
        db.execute("INSERT INTO members(id,household_id,name,age) VALUES(501,501,'synthetic member',30)")
        db.execute("INSERT INTO member_allergies VALUES(501,'egg')")
        db.execute("INSERT INTO member_preferences VALUES(501,'dislike','onion')")
        db.execute("INSERT INTO member_nutrition_targets VALUES(501,'protein_g',60,'configured')")
        db.execute("INSERT INTO ingredients(id,name) VALUES(501,'synthetic stock')")
        db.execute("""INSERT INTO inventory_items(id,household_id,ingredient_id,original_name,quantity,unit,quantity_g,weight_status)
                    VALUES(501,501,501,'synthetic stock',5,'pack',NULL,'unknown')""")
        db.execute('CREATE SCHEMA external_dependency')
        db.execute('CREATE VIEW external_dependency.old_member_names AS SELECT id,name FROM kini_private.members')
        db.execute(build())
    yield url
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


@pytest.fixture
def db(database_url):
    with psycopg.connect(database_url) as connection:
        connection.execute('SET search_path=kini_private,pg_catalog')
        yield connection
        connection.rollback()


def rejected(db, query, args=()):
    with pytest.raises(psycopg.Error):
        with db.transaction():
            db.execute(query, args)


def cooking(db, account=ACCOUNT):
    return db.execute("""INSERT INTO cooking_sessions(account_id,recipe_ref,menu_name)
                        VALUES(%s,%s,'synthetic cooking') RETURNING id""", (account, Jsonb(REF))).fetchone()[0]


def event_items(delta=-1, before=5, after=4):
    return [{'id': str(uuid4()), 'inventory_item_id': str(STOCK), 'delta': delta,
             'unit': 'pack', 'before': before, 'after': after}]


def apply(db, items, request=None, cook=None, kind='stock_out', digest='a'*64):
    return db.execute('SELECT apply_inventory_event(%s,%s,%s,%s,%s,%s,%s)',
                      (ACCOUNT, request or uuid4(), digest, kind, 'manual', cook, Jsonb(items))).fetchone()[0]


def test_exactly_eight_and_original_data_preserved(db):
    assert db.execute("SELECT count(*) FROM pg_tables WHERE schemaname='kini_private'").fetchone()[0] == 8
    assert db.execute('SELECT id FROM external_dependency.old_member_names').fetchall() == [(501,)]
    assert db.execute('SELECT count(*) FROM kini_private_archive_20261202.members').fetchone()[0] == 1
    assert db.execute('SELECT id,login_name FROM accounts').fetchone() == (ACCOUNT, 'synthetic_account')
    row = db.execute('SELECT id,allergy_status,allergies,nutrition_targets FROM members').fetchone()
    assert row[:3] == (MEMBER, 'declared', ['egg'])
    assert row[3]['protein_g'] == {'amount': 60, 'unit': 'g', 'source': 'configured'}
    assert db.execute('SELECT id,quantity,unit,ingredient_id FROM inventory_items').fetchone() == (STOCK, 5, 'pack', None)


def test_archive_read_only_and_rerun_refused(db):
    for statement in ('UPDATE kini_private_archive_20261202.members SET age=31',
                      'TRUNCATE kini_private_archive_20261202.metadata'):
        rejected(db, statement)
    # Run preflight only; do not nest BEGIN/COMMIT inside this test transaction.
    from scripts.database.build_private_eight_cutover import PRELUDE
    rejected(db, PRELUDE[PRELUDE.index('DO $guard$'):PRELUDE.index('CREATE TEMP TABLE')])


def test_rls_and_no_implicit_runtime_or_api_access(db):
    assert db.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' AND c.relkind='r' AND c.relrowsecurity AND c.relforcerowsecurity").fetchone()[0] == 8
    for role in ('anon', 'authenticated', 'service_role', 'kini_app'):
        assert not db.execute("SELECT has_schema_privilege(%s,'kini_private','USAGE')", (role,)).fetchone()[0]
        assert not db.execute("SELECT has_schema_privilege(%s,'kini_private_archive_20261202','USAGE')", (role,)).fetchone()[0]
    rejected(db, 'SET LOCAL ROLE kini_app; SELECT count(*) FROM kini_private.accounts')


@pytest.mark.parametrize('value', [-1, 'NaN', 'Infinity', '-Infinity'])
def test_invalid_stock_quantity(db, value):
    rejected(db, 'UPDATE inventory_items SET quantity=%s WHERE id=%s', (value, STOCK))


def test_stock_unknown_weight_and_invalid_json(db):
    rejected(db, "UPDATE inventory_items SET weight_info='{}' WHERE id=%s", (STOCK,))
    rejected(db, "UPDATE inventory_items SET weight_info='[]' WHERE id=%s", (STOCK,))
    rejected(db, "UPDATE inventory_items SET weight_info='null' WHERE id=%s", (STOCK,))
    rejected(db, "UPDATE inventory_items SET weight_info='{" + '"status":"unknown","grams":0' + "}' WHERE id=%s", (STOCK,))


def test_case_insensitive_account_uniqueness(db):
    rejected(db, "INSERT INTO accounts(login_name,password_hash,household_name) VALUES('SYNTHETIC_ACCOUNT','synthetic_password_hash_long','test')")


def test_other_account_profile_and_embedded_participant_rejected(db):
    other = db.execute("INSERT INTO accounts(login_name,password_hash,household_name) VALUES('other','synthetic_password_hash_long','test') RETURNING id").fetchone()[0]
    rejected(db, 'INSERT INTO recommendations(account_id,request_key,participant_ids) VALUES(%s,%s,%s)',
             (other, uuid4(), Jsonb([str(MEMBER)])))
    rejected(db, "INSERT INTO meals(account_id,member_id,meal_date,meal_slot) VALUES(%s,%s,'2026-12-02','lunch')", (other, MEMBER))
    rejected(db, 'UPDATE members SET account_id=%s WHERE id=%s', (other, MEMBER))


def test_candidate_selection_and_parent_delete_guard(db):
    rec = db.execute('INSERT INTO recommendations(account_id,request_key,participant_ids) VALUES(%s,%s,%s) RETURNING id',
                     (ACCOUNT, uuid4(), Jsonb([str(MEMBER)]))).fetchone()[0]
    rejected(db, "UPDATE recommendations SET selected_candidate_id=%s,status='completed',completed_at=now() WHERE id=%s", (uuid4(), rec))
    rejected(db, 'DELETE FROM members WHERE id=%s', (MEMBER,))


def test_inventory_atomic_apply_retry_and_wrong_payload(db):
    key = uuid4(); items = event_items()
    first = apply(db, items, key)
    assert db.execute('SELECT quantity FROM inventory_items WHERE id=%s', (STOCK,)).fetchone()[0] == 4
    assert apply(db, items, key) == first
    assert db.execute('SELECT quantity FROM inventory_items WHERE id=%s', (STOCK,)).fetchone()[0] == 4
    with pytest.raises(psycopg.Error):
        with db.transaction(): apply(db, items, key, digest='b'*64)
    rejected(db, 'DELETE FROM inventory_events WHERE id=%s', (first,))
    rejected(db, 'UPDATE inventory_events SET status=\'pending\' WHERE id=%s', (first,))
    rejected(db, 'DELETE FROM inventory_items WHERE id=%s', (STOCK,))


def test_event_failure_rolls_back_balance(db):
    with pytest.raises(psycopg.Error):
        with db.transaction(): apply(db, event_items(delta=-6, before=5, after=-1))
    assert db.execute('SELECT quantity FROM inventory_items WHERE id=%s', (STOCK,)).fetchone()[0] == 5
    with pytest.raises(psycopg.Error):
        with db.transaction(): apply(db, event_items(before=7, after=6))
    assert db.execute('SELECT quantity FROM inventory_items WHERE id=%s', (STOCK,)).fetchone()[0] == 5


def test_cooking_deduction_and_exactly_once_restore(db):
    cook = cooking(db); items = event_items()
    original = apply(db, items, cook=cook, kind='cooking')
    restore = event_items(delta=1, before=4, after=5)
    restore[0].update(original_event_id=str(original), original_item_id=items[0]['id'])
    apply(db, restore, cook=cook, kind='restore')
    with pytest.raises(psycopg.Error):
        with db.transaction():
            apply(db, [{**restore[0], 'before': 5, 'after': 6}], cook=cook, kind='restore')
    assert db.execute('SELECT quantity FROM inventory_items WHERE id=%s', (STOCK,)).fetchone()[0] == 5
    with pytest.raises(psycopg.Error):
        with db.transaction(): apply(db, event_items(), cook=cook, kind='cooking')


def nutrition():
    return {k: {'status': 'pending', 'amount': None, 'unit': 'kcal' if k=='energy_kcal' else 'mg' if k=='sodium_mg' else 'g',
                 'reason': 'source_missing'} for k in ('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g')}


def test_meal_nutrition_unknown_zero_revision_and_deduplication(db):
    nutrients = nutrition()
    item = {'id': str(uuid4()), 'name': 'synthetic dish', 'quantity': .5, 'quantity_type': 'servings', 'nutrition': nutrients}
    mid = db.execute("INSERT INTO meals(account_id,member_id,meal_date,meal_slot,items) VALUES(%s,%s,'2026-12-02','lunch',%s) RETURNING id",
                      (ACCOUNT, MEMBER, Jsonb([item]))).fetchone()[0]
    rejected(db, "UPDATE meals SET status='confirmed',confirmed_at=now() WHERE id=%s", (mid,))
    nutrients['protein_g'] = {'status': 'calculated', 'amount': 0, 'unit': 'g', 'basis': {'source': 'synthetic_v1'}}
    db.execute('UPDATE meals SET items=%s,revision=2 WHERE id=%s', (Jsonb([item]), mid))
    assert db.execute("SELECT items->0->'nutrition'->'protein_g'->'amount' FROM meals WHERE id=%s", (mid,)).fetchone()[0] == 0
    nutrients['energy_kcal']['amount'] = 0
    rejected(db, 'UPDATE meals SET items=%s,revision=3 WHERE id=%s', (Jsonb([item]), mid))
    rejected(db, "INSERT INTO meals(account_id,member_id,meal_date,meal_slot) VALUES(%s,%s,'2026-12-02','lunch')", (ACCOUNT, MEMBER))


def test_meal_embedded_cooking_reference_is_account_scoped(db):
    other = db.execute("INSERT INTO accounts(login_name,password_hash,household_name) VALUES('other','synthetic_password_hash_long','test') RETURNING id").fetchone()[0]
    cook = cooking(db, other)
    item = {'id': str(uuid4()), 'name': 'test', 'quantity': 1, 'quantity_type': 'servings',
            'nutrition': nutrition(), 'cooking_session_id': str(cook)}
    rejected(db, "INSERT INTO meals(account_id,member_id,meal_date,meal_slot,items) VALUES(%s,%s,'2026-12-02','lunch',%s)",
             (ACCOUNT, MEMBER, Jsonb([item])))


def test_account_deletion_cascades_without_cross_account_effects(db):
    apply(db, event_items())
    db.execute('DELETE FROM accounts WHERE id=%s', (ACCOUNT,))
    assert db.execute('SELECT count(*) FROM members').fetchone()[0] == 0
    assert db.execute('SELECT count(*) FROM inventory_items').fetchone()[0] == 0
    assert db.execute('SELECT count(*) FROM inventory_events').fetchone()[0] == 0
    assert db.execute('SELECT count(*) FROM kini_private_archive_20261202.local_accounts').fetchone()[0] == 1


def test_nested_log_credentials_and_malformed_preferences_are_rejected(db):
    rejected(db, "INSERT INTO operation_logs(category,event_name,status,details) VALUES('ai','call_failed','failed',%s)",
             (Jsonb({'extra': [{'api_key': 'synthetic_only'}]}),))
    rejected(db, 'UPDATE members SET preferences=%s WHERE id=%s', (Jsonb({'food': [None]}), MEMBER))


def test_simultaneous_retry_changes_balance_only_once(database_url):
    from concurrent.futures import ThreadPoolExecutor
    account, stock, request, line = uuid4(), uuid4(), uuid4(), uuid4()
    with psycopg.connect(database_url) as setup:
        setup.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES(%s,%s,'synthetic_password_hash_long','test')", (account, str(account)))
        setup.execute("INSERT INTO kini_private.inventory_items(id,account_id,name,quantity,unit) VALUES(%s,%s,'test',5,'pack')", (stock, account))
    def run():
        with psycopg.connect(database_url) as con:
            return con.execute('SELECT kini_private.apply_inventory_event(%s,%s,%s,%s,%s,NULL,%s)',
                (account, request, 'c'*64, 'stock_out', 'manual', Jsonb([{'id': str(line),
                 'inventory_item_id': str(stock), 'delta': -1, 'unit': 'pack', 'before': 5, 'after': 4}]))).fetchone()[0]
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _: run(), range(2)))
        assert results[0]==results[1]
        with psycopg.connect(database_url) as con:
            assert con.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s', (stock,)).fetchone()[0]==4
    finally:
        with psycopg.connect(database_url) as con:
            con.execute('DELETE FROM kini_private.accounts WHERE id=%s', (account,))


def test_non_destructive_rollback_before_app_writes(database_url):
    with psycopg.connect(database_url) as connection:
        # End with rollback, so the cutover stays available to other tests.
        script=(ROOT/'app/db/private_v2/rollback.sql').read_text(encoding='utf-8')
        connection.execute(script.replace('COMMIT;', ''))
        assert connection.execute('SELECT count(*) FROM kini_private.local_accounts').fetchone()[0] == 1
        assert connection.execute('SELECT count(*) FROM kini_private_v2_retired_20261202.accounts').fetchone()[0] == 1
        connection.rollback()
