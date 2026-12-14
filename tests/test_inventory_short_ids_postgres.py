"""II/IE/FR migration and UUID wire semantics in an owned disposable PG only."""
import json
import os
from pathlib import Path
from uuid import uuid4
from decimal import Decimal
import pytest
from psycopg.types.json import Jsonb
from tests.test_recommendation_conversations import pg as original_pg
from app.services.postgres_repository import PostgresConnection,hybrid_row

pytestmark=pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS')!='1',reason='owned disposable PostgreSQL opt-in')


@pytest.fixture(scope='module')
def inventory_pg():
    import psycopg
    owned=original_pg.__wrapped__();dsn,connect=next(owned)
    root=Path(__file__).resolve().parents[1]
    account,other,fridge,foreign,lot,foreign_lot=[str(uuid4()) for _ in range(6)]
    try:
        with psycopg.connect(dsn,autocommit=True,row_factory=hybrid_row) as db:
            db.execute("ALTER TABLE kini_private.inventory_items ADD COLUMN date_out timestamptz, ADD COLUMN user_note text, ADD COLUMN loc_x text, ADD COLUMN loc_y integer")
            db.execute("ALTER TABLE kini_private.fridges ADD COLUMN latest_photo jsonb")
            db.execute('''CREATE VIEW kini_private.current_stock WITH(security_invoker=true) AS
                SELECT i.account_id,i.fridge_id,f.name AS fridge_name,i.ingredient_id,i.name AS ingredient_name,
                'unknown'::text AS ingredient_category,i.unit,i.loc_x,i.loc_y,
                concat_ws(',',i.loc_x,i.loc_y) AS slot,sum(i.quantity) AS qty,sum(i.quantity) AS total_quantity,count(*) AS lot_count,
                min(i.expires_on) AS nearest_expire,min(i.received_at) AS first_in,string_agg(i.user_note,' · ') AS user_notes
                FROM kini_private.inventory_items i JOIN kini_private.fridges f ON f.account_id=i.account_id AND f.id=i.fridge_id
                WHERE i.quantity>0 AND i.date_out IS NULL GROUP BY i.account_id,i.fridge_id,f.name,i.ingredient_id,i.name,i.unit,i.loc_x,i.loc_y''')
            db.execute('GRANT SELECT ON kini_private.current_stock TO kini_app')
            for aid in (account,other):
                db.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,%s,repeat('x',30),'isolated')",(aid,aid))
            for fid,aid in ((fridge,account),(foreign,other)):
                db.execute("INSERT INTO kini_private.fridges(id,account_id,name) VALUES (%s,%s,'isolated')",(fid,aid))
            db.execute("UPDATE kini_private.fridges SET latest_photo=%s WHERE id=%s",(Jsonb({'bucket':'fridge-photos','path':fridge+'/existing.jpg','capture_id':'existing','captured_at':'2026-12-14T00:00:00+00:00'}),fridge))
            for lid,aid,fid in ((lot,account,fridge),(foreign_lot,other,foreign)):
                db.execute("INSERT INTO kini_private.inventory_items(id,account_id,fridge_id,name,quantity,unit) VALUES (%s,%s,%s,'isolated',0,'개')",(lid,aid,fid))
                line={'id':str(uuid4()),'inventory_item_id':lid,'before':0,'after':5,'delta':5,'unit':'개'}
                db.execute("SELECT kini_private.apply_inventory_event(%s,%s,%s,'stock_in','vision',NULL,%s)",(aid,str(uuid4()),'a'*64,Jsonb([line])))
            before={t:[dict(x) for x in db.execute('SELECT * FROM kini_private.'+t+' ORDER BY id')] for t in ('inventory_items','inventory_events','fridges')}
            before['_functions']={x['signature']:x['definition'] for x in db.execute("SELECT p.oid::regprocedure::text AS signature,pg_get_functiondef(p.oid) AS definition FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='kini_private' AND p.proname IN ('apply_inventory_event','validate_private_row','protect_embedded_references')")}
            with db.transaction():
                db.execute("select set_config('kini.inventory_reviewed_source',%s,true)",(json.dumps(source_guard(db)),))
                db.execute((root/'app/db/inventory_short_ids.sql').read_text(encoding='utf-8'),prepare=False)
        yield dsn,account,other,fridge,lot,root,before
    finally:
        try:next(owned)
        except StopIteration:pass


def source_guard(db):
    return {t:dict(db.execute("SELECT count(*) AS rows,md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY md5(to_jsonb(x)::text)),'')) AS hash FROM kini_private."+t+' x').fetchone()) for t in ('fridges','inventory_items','inventory_events')}


def test_migration_and_wire_replay_preserve_balance_and_scope(inventory_pg,monkeypatch):
    import psycopg
    dsn,account,other,fridge,lot,root,before=inventory_pg
    with psycopg.connect(dsn,row_factory=hybrid_row) as admin:
        for table,prefix in [('inventory_items','II'),('inventory_events','IE'),('fridges','FR')]:
            rows=admin.execute('SELECT id,wire_id FROM kini_private.'+table).fetchall()
            assert all(x['id'].startswith(prefix) for x in rows)
            assert {str(x['wire_id']) for x in rows}=={str(x['id']) for x in before[table]}
        for row in admin.execute('SELECT * FROM kini_private.fridges'):
            old=next(x for x in before['fridges'] if x['id']==row['wire_id'])
            assert all(row[k]==value for k,value in old.items() if k!='id')
        fridges={str(x['wire_id']):x['id'] for x in admin.execute('SELECT id,wire_id FROM kini_private.fridges')}
        for row in admin.execute('SELECT * FROM kini_private.inventory_items'):
            old=next(x for x in before['inventory_items'] if x['id']==row['wire_id'])
            assert all(row[k]==value for k,value in old.items() if k not in ('id','fridge_id'))
            assert row['fridge_id']==(fridges[str(old['fridge_id'])] if old['fridge_id'] else None)
        current=admin.execute('SELECT * FROM kini_private.inventory_events ORDER BY wire_id').fetchall()
        original={str(x['id']):x for x in before['inventory_events']}
        for row in current:
            old=original[str(row['wire_id'])]
            for key in ('request_key','payload_hash','items','status','applied_at','created_at'):
                assert row[key]==old[key]
        for signature,definition in before['_functions'].items():
            expected=definition.replace("id=(v->>'inventory_item_id')::uuid","wire_id=(v->>'inventory_item_id')::uuid").replace(
                "id=(v->>'original_event_id')::uuid","wire_id=(v->>'original_event_id')::uuid").replace(
                "x->>'inventory_item_id'=OLD.id::text","x->>'inventory_item_id'=OLD.wire_id::text").replace(
                'RETURN prior.id;','RETURN prior.wire_id;').replace('RETURNING id INTO result;','RETURNING wire_id INTO result;')
            assert admin.execute('SELECT pg_get_functiondef(%s::regprocedure)',(signature,)).fetchone()[0]==expected
        assert not admin.execute("SELECT has_function_privilege('kini_voice_retention','kini_private.next_inventory_id(text)','EXECUTE')").fetchone()[0]
        for view in ('inventory_items_wire','inventory_events_wire'):
            assert not admin.execute("SELECT has_table_privilege('kini_voice_retention',%s,'SELECT,INSERT,UPDATE,DELETE')",('kini_private.'+view,)).fetchone()[0]
            options=admin.execute('SELECT reloptions FROM pg_class WHERE oid=%s::regclass',('kini_private.'+view,)).fetchone()[0]
            assert 'security_invoker=true' in options and 'check_option=cascaded' in options
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1')
    with psycopg.connect(dsn,row_factory=hybrid_row) as raw:
        raw.execute('SET ROLE kini_app');raw.commit();db=PostgresConnection(raw)
        db.set_lg_scope(account_id=account)
        wire=db.execute('SELECT id,quantity,fridge_id FROM kini_private.inventory_items WHERE id=?',(lot,)).fetchone()
        assert str(wire['id'])==lot and wire['quantity']==5 and wire['fridge_id'].startswith('FR')
        assert db.execute('SELECT count(*) AS n FROM kini_private.inventory_items WHERE account_id=?',(other,)).fetchone()['n']==0
        nonce=str(uuid4());line={'id':str(uuid4()),'inventory_item_id':lot,'before':5,'after':3,'delta':-2,'unit':'개'}
        row=db.execute("SELECT kini_private.apply_inventory_event(?,?::uuid,?,'stock_out','vision',NULL,?::jsonb) AS event_id",(account,nonce,'b'*64,json.dumps([line]))).fetchone()
        event=str(row['event_id']);assert len(event)==36
        replay=db.execute("SELECT kini_private.apply_inventory_event(?,?::uuid,?,'stock_out','vision',NULL,?::jsonb) AS event_id",(account,nonce,'b'*64,json.dumps([line]))).fetchone()
        assert str(replay['event_id'])==event
        assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=?',(lot,)).fetchone()['quantity']==Decimal(3)
        with raw.transaction(force_rollback=True):
            with pytest.raises((psycopg.errors.CheckViolation,psycopg.errors.InsufficientPrivilege)):
                db.execute('UPDATE kini_private.inventory_items SET id=? WHERE id=?',(str(uuid4()),lot))
        with raw.transaction(force_rollback=True):
            with pytest.raises((psycopg.errors.InsufficientPrivilege,psycopg.errors.WithCheckOptionViolation)):
                db.execute("INSERT INTO kini_private.inventory_items(id,account_id,name,quantity,unit) VALUES (?,?,'foreign',0,'개')",(str(uuid4()),other))
        raw.rollback()
    with psycopg.connect(dsn) as admin:
        for table in ('inventory_items','inventory_events','fridges'):
            with admin.transaction(force_rollback=True):
                with pytest.raises(psycopg.errors.CheckViolation,match='inventory_identity_is_immutable'):
                    admin.execute('UPDATE kini_private.'+table+' SET wire_id=gen_random_uuid()')


def test_inventory_migration_fails_closed_without_fresh_receipt(inventory_pg):
    import psycopg
    dsn,*_,root,before=inventory_pg
    with psycopg.connect(dsn) as admin:
        for receipt,reason in [('', 'fresh_inventory_source_guard_required'),
                               ('{}','inventory_source_changed_fridges')]:
            with admin.transaction(force_rollback=True):
                admin.execute("SELECT set_config('kini.inventory_reviewed_source',%s,true)",(receipt,))
                with pytest.raises(psycopg.errors.RaiseException,match=reason):
                    admin.execute((root/'app/db/inventory_short_ids.sql').read_text(encoding='utf-8'),prepare=False)


def test_actual_vision_repository_uses_short_fridge_without_changing_wire_hash(inventory_pg):
    import subprocess,sys
    dsn,account,other,fridge,lot,root,before=inventory_pg
    script=r'''
import sys,json,os
from pathlib import Path
sys.path.insert(0,os.environ['VISION_SOURCE'])
import psycopg,config
from psycopg.conninfo import conninfo_to_dict
from db.pg_client import Clients
from db.repository import Repository,SQL_RESOLVE_FRIDGE,payload_hash,request_key
from psycopg.rows import dict_row
dsn=os.environ['OWNED_DSN'];assert conninfo_to_dict(dsn)['host']=='127.0.0.1'
account=os.environ['OWNED_ACCOUNT'];wire=os.environ['OWNED_FRIDGE']
with psycopg.connect(dsn) as admin:
 fridge=admin.execute('select id from kini_private.fridges where wire_id=%s',(wire,)).fetchone()[0]
def connection(read_only):
 c=psycopg.connect(dsn);c.execute('SET ROLE '+('kini_app' if read_only else 'postgres'));c.commit();c.read_only=read_only;return c
clients=Clients(reader=connection(True),writer=connection(False))
repo=Repository(clients,log=lambda _:None,account_id=account,fridge_id=fridge,fridge_wire_id=wire)
change={'capture_id':'owned-short-capture','action':'stock_in','ingredient_id':None,'name':'isolated',
 'quantity':1,'loc_x':None,'loc_y':None,'expires_on':None,'labels':['isolated']}
assert repo.wire_fridge_id==wire
expected_hash=payload_hash(change,wire);expected_key=str(request_key(change))
first=repo.apply_change(change);again=repo.apply_change(change)
assert first['ok'] and again['already'] and first['event_id']==again['event_id']
assert len(first['event_id'])==36 and first['request_key']==expected_key
assert repo.set_user_note(first['lots'][0][0],'owned note')
assert sum(x['total_quantity'] for x in repo.get_current_stock())==6
with psycopg.connect(dsn) as admin:
 stored=admin.execute('select id,wire_id,payload_hash,request_key from kini_private.inventory_events where request_key=%s',(expected_key,)).fetchone()
 assert stored[0].startswith('IE') and str(stored[1])==first['event_id'] and stored[2]==expected_hash
clients.close()
print(json.dumps({'actual_vision_repository':True,'wire_hash_unchanged':True,'replay_once':True,'canonical_fridge':True,'note_and_stock':True}))
'''
    env={**os.environ,'KINI_INVENTORY_IDS':'short_v1','OWNED_DSN':dsn,'OWNED_ACCOUNT':account,'OWNED_FRIDGE':fridge,'VISION_SOURCE':str(root/'modules/vision')}
    result=subprocess.run([sys.executable,'-c',script],env=env,capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['wire_hash_unchanged']
