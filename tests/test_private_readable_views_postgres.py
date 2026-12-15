"""Typed columns and invoker views preserve source data and access boundaries."""
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.test_private_eight_cutover_postgres import database_url, ACCOUNT as ORIGINAL_ACCOUNT, MEMBER as ORIGINAL_MEMBER
from scripts.database.build_private_demo_seed import build, ACCOUNT, MEMBER, STOCK

ROOT=Path(__file__).resolve().parents[1]
pytestmark=pytest.mark.skipif(not os.getenv('KINI_EIGHT_TEST_ADMIN_URL'),reason='disposable PostgreSQL required')
VIEW_NAMES=['member_profiles_view','recommendation_candidates_view','cooking_ingredients_view','meal_nutrition_view']


@pytest.fixture
def db(database_url):
    with psycopg.connect(database_url) as con:
        con.execute("SET LOCAL timezone='Asia/Seoul'")
        con.execute('SET LOCAL search_path=kini_private,pg_catalog')
        con.execute(build().replace('COMMIT;',''))
        con.execute('UPDATE members SET profile=%s WHERE id=%s',
                    (Jsonb({'height_cm':170,'weight_kg':65,'activity_level':'moderate','reference_sex':'male'}),ORIGINAL_MEMBER))
        # A separately owned table and a prior view must survive untouched.
        con.execute("CREATE TABLE kini_private.fridges(fridge_id uuid PRIMARY KEY,account_id uuid REFERENCES kini_private.accounts(id),fridge_name text)")
        con.execute("INSERT INTO kini_private.fridges VALUES(%s,%s,'synthetic fridge')",(uuid4(),ORIGINAL_ACCOUNT))
        con.execute('CREATE VIEW kini_private.fridge_current_stock AS SELECT id,name,quantity FROM kini_private.inventory_items')
        script=(ROOT/'app/db/private_v2/readable_columns_and_views.sql').read_text(encoding='utf-8')
        con.execute(script.replace('COMMIT;',''))
        yield con
        con.rollback()


def test_typed_columns_auto_update_without_replacing_source(db):
    assert db.execute('SELECT height_cm,weight_kg,target_protein_g,target_protein_g_source FROM members WHERE id=%s',
                      (ORIGINAL_MEMBER,)).fetchone()==(170,65,60,'configured')
    assert db.execute('SELECT weight_g,weight_status FROM inventory_items WHERE id=%s',(STOCK,)).fetchone()==(None,'unknown')
    assert db.execute('SELECT recipe_source,recipe_id,recipe_version FROM cooking_sessions WHERE account_id=%s',
                      (ACCOUNT,)).fetchone()==('FAKE_DEMO_ONLY','fake-tofu-soup','fake-example-v1')
    number=db.execute('SELECT display_no FROM members WHERE id=%s',(ORIGINAL_MEMBER,)).fetchone()[0]
    db.execute('UPDATE members SET profile=%s WHERE id=%s',(Jsonb({'height_cm':171,'weight_kg':66}),ORIGINAL_MEMBER))
    assert db.execute('SELECT height_cm,weight_kg,display_no FROM members WHERE id=%s',(ORIGINAL_MEMBER,)).fetchone()==(171,66,number)
    with pytest.raises(psycopg.errors.GeneratedAlways):
        with db.transaction(): db.execute('UPDATE members SET height_cm=180 WHERE id=%s',(ORIGINAL_MEMBER,))


def test_views_have_no_json_or_uuid_and_show_current_examples(db):
    for view in VIEW_NAMES:
        assert db.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='kini_private' AND table_name=%s AND udt_name IN ('json','jsonb','uuid')",(view,)).fetchone()[0]==0
        assert db.execute(f'SELECT count(*) FROM kini_private.{view} WHERE "자료구분"=\'가짜·시연용\'').fetchone()[0]>=1
        options=db.execute('SELECT reloptions FROM pg_class WHERE oid=%s::regclass',('kini_private.'+view,)).fetchone()[0]
        assert 'security_invoker=true' in options
    assert db.execute('SELECT "재료","사용량","단위","조리상태" FROM cooking_ingredients_view').fetchone()==('[가짜·시연용] 두부',1,'팩','완료')
    assert db.execute('SELECT "선택여부" FROM recommendation_candidates_view').fetchone()[0]
    assert db.execute('SELECT "열량_kcal","단백질_g","영양상태" FROM meal_nutrition_view').fetchone()==(None,None,'반영대기')


def test_existing_tables_and_views_and_access_stay_intact(db):
    assert db.execute("SELECT count(*) FROM pg_tables WHERE schemaname='kini_private'").fetchone()[0]==9
    assert db.execute('SELECT count(*) FROM fridge_current_stock').fetchone()[0]==2
    assert db.execute("SELECT count(*) FROM fridges").fetchone()[0]==1
    for role in ['anon','authenticated','service_role','kini_app']:
        for view in VIEW_NAMES:
            assert not db.execute("SELECT has_table_privilege(%s,%s,'SELECT')",(role,'kini_private.'+view)).fetchone()[0]


def test_zero_nutrition_is_preserved_and_bad_numbers_rejected(db):
    mid,items,revision=db.execute('SELECT id,items,revision FROM meals WHERE account_id=%s',(ACCOUNT,)).fetchone()
    items[0]['nutrition']['protein_g']={'status':'calculated','amount':0,'unit':'g','basis':{'source':'FAKE_DEMO_ONLY'}}
    db.execute('UPDATE meals SET items=%s,revision=%s,save_request_key=%s,payload_hash=%s WHERE id=%s',
                (Jsonb(items),revision+1,uuid4(),'a'*64,mid))
    assert db.execute('SELECT "단백질_g","영양상태" FROM meal_nutrition_view').fetchone()==(0,'일부반영대기')
    with pytest.raises(psycopg.Error):
        with db.transaction():
            db.execute('UPDATE members SET profile=%s WHERE id=%s',(Jsonb({'height_cm':-1}),ORIGINAL_MEMBER))


def test_invoker_view_respects_rls_when_only_view_read_is_granted(db):
    db.execute('CREATE ROLE readable_view_probe')
    try:
        db.execute('GRANT USAGE ON SCHEMA kini_private TO readable_view_probe')
        db.execute('GRANT SELECT ON member_profiles_view,members,accounts TO readable_view_probe')
        db.execute('SET LOCAL ROLE readable_view_probe')
        assert db.execute('SELECT count(*) FROM kini_private.member_profiles_view').fetchone()[0]==0
        db.execute('RESET ROLE')
    finally:
        db.execute('RESET ROLE')
        # Whole enclosing transaction rolls back the temporary role and grants.
