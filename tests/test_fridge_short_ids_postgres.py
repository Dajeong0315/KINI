"""FR-only DBA DRAFT proof on a newly owned I/E PostgreSQL contract fixture.

Not a production schema clone; never accepts an external database URL.
"""
import os,json
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
import pytest
import psycopg
from psycopg.types.json import Jsonb
from tests.test_inventory_ie_compatibility_postgres import ie_pg
from app.services.postgres_repository import hybrid_row

pytestmark=pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS')!='1',reason='owned disposable PostgreSQL opt-in')
ROOT=Path(__file__).resolve().parents[1]
SQL=lambda name:(ROOT/'app/db'/name).read_text(encoding='utf-8-sig')

@pytest.fixture(scope='module')
def fr_pg(ie_pg):
    dsn,connect=ie_pg
    account,other,wire,foreign=[str(uuid4()) for _ in range(4)]
    with psycopg.connect(dsn,autocommit=True,row_factory=hybrid_row) as db:
        db.execute("COMMENT ON DATABASE postgres IS 'codex-owned:fridge-id-draft'")
        db.execute('ALTER TABLE kini_private.fridges ADD COLUMN latest_photo jsonb')
        db.execute('ALTER TABLE kini_private.inventory_items ADD COLUMN date_out timestamptz,ADD COLUMN user_note text,ADD COLUMN loc_x text,ADD COLUMN loc_y integer')
        db.execute("CREATE VIEW kini_private.current_stock WITH(security_invoker=true) AS SELECT i.account_id,i.fridge_id,f.name AS fridge_name,i.ingredient_id,i.name AS ingredient_name,'unknown'::text AS ingredient_category,i.unit,i.loc_x,i.loc_y,concat_ws(',',i.loc_x,i.loc_y) AS slot,sum(i.quantity) AS qty,sum(i.quantity) AS total_quantity,count(*) AS lot_count,min(i.expires_on) AS nearest_expire,min(i.received_at) AS first_in,string_agg(i.user_note,' · ') AS user_notes FROM kini_private.inventory_items i JOIN kini_private.fridges f ON f.account_id=i.account_id AND f.id=i.fridge_id WHERE i.quantity>0 AND i.date_out IS NULL GROUP BY i.account_id,i.fridge_id,f.name,i.ingredient_id,i.name,i.unit,i.loc_x,i.loc_y")
        db.execute('GRANT SELECT ON kini_private.current_stock TO kini_app')
        db.execute('CREATE ROLE fridge_readonly NOLOGIN NOBYPASSRLS; GRANT USAGE ON SCHEMA kini_private TO fridge_readonly; GRANT SELECT ON kini_private.current_stock,kini_private.fridges,kini_private.inventory_items TO fridge_readonly')
        for aid in (account,other):db.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES(%s,%s,repeat('x',30),'Test')",(aid,aid))
        for fid,aid in ((wire,account),(foreign,other)):
            db.execute("INSERT INTO kini_private.fridges(id,account_id,name,latest_photo) VALUES(%s,%s,'Test',%s)",(fid,aid,Jsonb({'bucket':'fridge-photos','path':fid+'/existing.jpg','capture_id':'existing','captured_at':'2026-12-14T00:00:00+00:00'})))
            lot=db.execute("INSERT INTO kini_private.inventory_items(account_id,fridge_id,name,quantity,unit) VALUES(%s,%s,'Test',0,'개') RETURNING id",(aid,fid)).fetchone()['id']
            db.execute("SELECT kini_private.apply_inventory_event(%s,%s,%s,'stock_in','vision',NULL,%s)",(aid,str(uuid4()),'a'*64,Jsonb([{'id':str(uuid4()),'inventory_item_id':lot,'before':0,'after':5,'delta':5,'unit':'개'}])))
    return dsn,connect,account,other,wire,foreign


def source_receipt(db):
    db.execute('SET LOCAL search_path=pg_catalog,kini_private,public,sources')
    query=SQL('fridge_short_ids_preflight.sql')
    return db.execute(query[query.index('WITH row_sources'):]).fetchone()['reviewed_source']


def apply(db):
    receipt=source_receipt(db)
    db.execute("SELECT set_config('kini.fridge_reviewed_source',%s,true)",(json.dumps(receipt),))
    db.execute(SQL('fridge_short_ids_draft.sql'),prepare=False)
    return receipt


def test_fr_only_inverse_proof_preserves_exact_ie_rows_functions_and_defaults(fr_pg,monkeypatch):
    dsn,connect,account,other,wire,foreign=fr_pg
    with psycopg.connect(dsn,row_factory=hybrid_row) as db:
        with db.transaction(force_rollback=True):
            before={t:[dict(r) for r in db.execute('SELECT * FROM kini_private.'+t+' ORDER BY id')] for t in ('inventory_items','inventory_events')}
            receipt=apply(db)
            assert [str(r['id']) for r in db.execute('SELECT id FROM kini_private.inventory_items ORDER BY id')]==[r['id'] for r in before['inventory_items']]
            assert [dict(r) for r in db.execute('SELECT * FROM kini_private.inventory_events ORDER BY id')]==before['inventory_events']
            mapping={str(r['wire_id']):r['id'] for r in db.execute('SELECT id,wire_id FROM kini_private.fridges')}
            assert set(mapping.values())=={'FR000001','FR000002'}
            for row in db.execute('SELECT * FROM kini_private.inventory_items ORDER BY id'):
                old=next(r for r in before['inventory_items'] if r['id']==row['id'])
                assert all(row[k]==v for k,v in old.items() if k!='fridge_id')
                assert row['fridge_id']==mapping[str(old['fridge_id'])]
            monkeypatch.setenv('KINI_INVENTORY_IDS','legacy_uuid');monkeypatch.setenv('KINI_FRIDGE_IDS','short_v1')
            from app.services.fridge_photos import latest_photos
            from app.services import fridge_photos
            from app.services.postgres_repository import PostgresConnection
            db.execute('SET LOCAL ROLE kini_app')
            api=PostgresConnection(db);api.set_lg_scope(account_id=account)
            signed=[];monkeypatch.setattr(fridge_photos,'sign_photo',lambda path:signed.append(path) or 'signed')
            result=latest_photos(SimpleNamespace(db=api,account_id=account))
            assert len(result['photos'])==1 and result['photos'][0]['fridge_id']==wire and signed==[wire+'/existing.jpg']
            stock=api.execute('SELECT fridge_id,qty,total_quantity FROM kini_private.current_stock').fetchall()
            assert len(stock)==1 and stock[0]['fridge_id']==mapping[wire] and stock[0]['qty']==stock[0]['total_quantity']==5
            db.execute('RESET ROLE')
            assert not db.execute("SELECT has_function_privilege('fridge_readonly','kini_private.next_fridge_id()','EXECUTE') AS allowed").fetchone()['allowed']
            for column,value in [('id','FR999999'),('wire_id',str(uuid4())),('account_id',other)]:
                with pytest.raises(psycopg.errors.CheckViolation),db.transaction():
                    db.execute('UPDATE kini_private.fridges SET '+column+'=%s WHERE wire_id=%s',(value,wire))
            db.execute(SQL('fridge_short_ids_rollback_draft.sql'),prepare=False)
            assert source_receipt(db)==receipt


def test_fr_draft_stale_receipt_and_post_write_inverse_fail_closed(fr_pg):
    dsn,*_=fr_pg
    with psycopg.connect(dsn,row_factory=hybrid_row) as db:
        with pytest.raises(psycopg.errors.RaiseException,match='fresh_fridge_review_receipt_required'),db.transaction(force_rollback=True):
            db.execute("SELECT set_config('kini.fridge_reviewed_source','{}',true)")
            db.execute(SQL('fridge_short_ids_draft.sql'),prepare=False)
        db.rollback()
        with db.transaction(force_rollback=True):
            stale=source_receipt(db)
            db.execute("UPDATE kini_private.fridges SET name='Changed before apply'")
            db.execute("SELECT set_config('kini.fridge_reviewed_source',%s,true)",(json.dumps(stale),))
            with pytest.raises(psycopg.errors.RaiseException,match='fresh_fridge_review_receipt_required'),db.transaction():
                db.execute(SQL('fridge_short_ids_draft.sql'),prepare=False)
        db.rollback()
        with db.transaction(force_rollback=True):
            apply(db)
            db.execute("UPDATE kini_private.fridges SET name='Changed' WHERE id='FR000001'")
            with pytest.raises(psycopg.errors.RaiseException,match='fridge_changed_since_cutover'),db.transaction():
                db.execute(SQL('fridge_short_ids_rollback_draft.sql'),prepare=False)


def test_actual_vision_fr_only_keeps_ie_pk_hash_photo_and_queue_alias(fr_pg):
    import subprocess,sys
    dsn,connect,account,other,wire,foreign=fr_pg
    with psycopg.connect(dsn,row_factory=hybrid_row) as db:
        apply(db)
        canonical=db.execute('SELECT id FROM kini_private.fridges WHERE wire_id=%s',(wire,)).fetchone()['id']
    script=r'''
import os,sys,json
sys.path.insert(0,os.environ['VISION_SOURCE'])
import psycopg
from db.pg_client import Clients
from db.repository import Repository,payload_hash,request_key,DbError
from db.storage_sql import storage_sql
account,fridge,wire,dsn=(os.environ[x] for x in ('OWNED_ACCOUNT','OWNED_FRIDGE','OWNED_WIRE','OWNED_DSN'))
def connection(read_only):
 c=psycopg.connect(dsn);c.execute('SET ROLE '+('kini_app' if read_only else 'postgres'));c.commit();c.read_only=read_only;return c
clients=Clients(reader=connection(True),writer=connection(False))
repo=Repository(clients,log=lambda _:None,account_id=account,fridge_id=fridge,fridge_wire_id=wire)
assert repo._ids()==(account,fridge) and repo.wire_fridge_id==wire
assert storage_sql('SELECT id FROM kini_private.inventory_items')=='SELECT id FROM kini_private.inventory_items'
change={'capture_id':'fr-only-capture','action':'stock_in','ingredient_id':None,'name':'isolated','quantity':1,'loc_x':None,'loc_y':None,'expires_on':None,'labels':['isolated']}
expected=payload_hash(change,wire);key=str(request_key(change))
first=repo.apply_change(change);again=repo.apply_change(change)
assert first['ok'] and again['already'] and first['event_id']==again['event_id'] and first['event_id'].startswith('E')
assert first['lots'][0][0].startswith('I') and sum(x['total_quantity'] for x in repo.get_current_stock())==6
photo={'bucket':'fridge-photos','path':wire+'/new.jpg','capture_id':'new','captured_at':'2026-12-15T00:00:00+00:00'}
assert repo.set_latest_photo(photo)[0]
with psycopg.connect(dsn) as db:
 row=db.execute('SELECT id,payload_hash,request_key FROM kini_private.inventory_events WHERE request_key=%s',(key,)).fetchone()
 assert row[0]==first['event_id'] and row[1]==expected and str(row[2])==key
 assert db.execute('SELECT latest_photo FROM kini_private.fridges WHERE id=%s',(fridge,)).fetchone()[0]==photo
wrong=Repository(clients,log=lambda _:None,account_id=account,fridge_id=fridge,fridge_wire_id=os.environ['OTHER_WIRE'])
try:wrong._ids();raise AssertionError('Alias mismatch must fail')
except DbError as e:assert e.kind=='config'
clients.close()
print(json.dumps({'actual_vision':True,'ie_preserved':True,'hash_and_nonce_preserved':True,'photo_uuid_prefix':True}))
'''
    env={**os.environ,'KINI_INVENTORY_IDS':'legacy_uuid','KINI_FRIDGE_IDS':'short_v1','OWNED_DSN':dsn,'OWNED_ACCOUNT':account,'OWNED_FRIDGE':canonical,'OWNED_WIRE':wire,'OTHER_WIRE':foreign,'VISION_SOURCE':str(ROOT/'modules/vision')}
    result=subprocess.run([sys.executable,'-c',script],env=env,capture_output=True,encoding='utf-8',timeout=30)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['ie_preserved']
