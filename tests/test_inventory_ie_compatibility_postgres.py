"""Actual PostgreSQL text I/E compatibility; owned disposable container only.

Models the deployed I/E text PKs while preserving UUID request/line/fridge IDs.
No migration from this fixture is used outside its newly owned test database.
"""
import os,json
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4,UUID
from pathlib import Path
import pytest
import psycopg
from tests.test_recommendation_conversations import pg as original_pg
from app.services.postgres_repository import hybrid_row

pytestmark=pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS')!='1',reason='owned disposable PG opt-in')

@pytest.fixture(scope='module')
def ie_pg():
    owned=original_pg.__wrapped__();dsn,connect=next(owned)
    try:
        with psycopg.connect(dsn,autocommit=True) as db:
            # Match the deployed DEFAULT next_short_id('I'/'E') contract.
            # This fixture deliberately creates no Phase2 wire IDs/views.
            db.execute("""CREATE FUNCTION kini_private.next_short_id(prefix text) RETURNS text
                LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$ BEGIN
                IF prefix NOT IN ('I','E') THEN RAISE EXCEPTION 'test_prefix_not_allowed'; END IF;
                RETURN prefix||lpad(nextval(('kini_private.test_'||prefix||'_id')::regclass)::text,6,'0');
                END $$;
                REVOKE ALL ON FUNCTION kini_private.next_short_id(text) FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION kini_private.next_short_id(text) TO kini_app;""")
            for table,prefix in [('inventory_items','I'),('inventory_events','E')]:
                db.execute(f'ALTER TABLE kini_private.{table} ALTER COLUMN id DROP DEFAULT, ALTER COLUMN id TYPE text USING id::text')
                db.execute(f'CREATE SEQUENCE kini_private.test_{prefix}_id')
                db.execute(f"ALTER TABLE kini_private.{table} ALTER COLUMN id SET DEFAULT kini_private.next_short_id('{prefix}')")
                db.execute(f'GRANT USAGE ON SEQUENCE kini_private.test_{prefix}_id TO kini_app')
            definition=db.execute("SELECT pg_get_functiondef('kini_private.validate_private_row()'::regprocedure)").fetchone()[0]
            for key in ('inventory_item_id','original_event_id'):
                definition=definition.replace(f"(v->>'{key}')::uuid",f"(v->>'{key}')")
            db.execute(definition)
            apply=db.execute("SELECT pg_get_functiondef('kini_private.apply_inventory_event(uuid,uuid,text,text,text,uuid,jsonb)'::regprocedure)").fetchone()[0]
            db.execute('DROP FUNCTION kini_private.apply_inventory_event(uuid,uuid,text,text,text,uuid,jsonb)')
            db.execute(apply.replace('RETURNS uuid','RETURNS text').replace('result uuid','result text'))
            db.execute('REVOKE ALL ON FUNCTION kini_private.apply_inventory_event(uuid,uuid,text,text,text,uuid,jsonb) FROM PUBLIC; GRANT EXECUTE ON FUNCTION kini_private.apply_inventory_event(uuid,uuid,text,text,text,uuid,jsonb) TO kini_app')
        yield dsn,connect
    finally:
        try:next(owned)
        except StopIteration:pass

@pytest.fixture
def actor(ie_pg,monkeypatch):
    from werkzeug.security import generate_password_hash
    dsn,connect=ie_pg
    monkeypatch.setenv('KINI_INVENTORY_IDS','legacy_uuid')
    # This isolated schema retains UUID account/cooking contracts.
    monkeypatch.delenv('KINI_PRIVATE_STORAGE_VERSION',raising=False)
    aid,other,fridge,foreign_fridge=[str(uuid4()) for _ in range(4)]
    ingredient='test:'+str(uuid4())
    with psycopg.connect(dsn) as db:
        for a in (aid,other):
            db.execute('INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES(%s,%s,%s,%s)',(a,a,generate_password_hash('isolated-password'),'Test'))
        for f,a in ((fridge,aid),(foreign_fridge,other)):
            db.execute("INSERT INTO kini_private.fridges(id,account_id,name) VALUES(%s,%s,'Test')",(f,a))
        db.execute("INSERT INTO public.ingredients(id,name,category) VALUES(%s,%s,'test')",(ingredient,ingredient))
    db=connect();db.set_lg_scope(account_id=aid)
    repo=SimpleNamespace(db=db,account_id=aid)
    yield repo,other,ingredient,fridge
    db.close()


def test_text_lot_event_stockin_replay_outflow_and_scope(ie_pg,actor):
    from app.services.lg_kini_cooking import receive_inventory,event_create,confirm_event,update_inventory_quantity
    dsn,_=ie_pg;repo,other,ingredient,fridge=actor
    nonce=str(uuid4())
    received=receive_inventory(repo,nonce,ingredient,Decimal('200'),None)
    assert received['inventory_item_id'].startswith('I') and received['event_id'].startswith('E')
    assert receive_inventory(repo,nonce,ingredient,Decimal('200'),None)==received
    assert receive_inventory(repo,nonce,ingredient,Decimal('201'),None) is None
    lot=received['inventory_item_id']
    from app.services.lg_kini_repository import Repository
    current=Repository(repo.db,repo.account_id).inventory(ingredient_catalog={ingredient:{'id':ingredient,'name':'Test'}})
    assert [r['id'] for r in current]==[lot]
    data={'source':'manual','action':'stock_out','client_event_id':str(uuid4()),'detected_label':'Test','ingredient_id':ingredient,'inventory_item_id':lot,'quantity':Decimal('25.5'),'unit':'g'}
    data['quantity']=25.5
    pending=event_create(repo,data);assert pending['event_id'].startswith('E')
    assert event_create(repo,data)['event_id']==pending['event_id']
    confirmation={k:data[k] for k in ('ingredient_id','inventory_item_id','quantity','unit')}
    first=confirm_event(repo,pending['event_id'],confirmation)
    assert confirm_event(repo,pending['event_id'],confirmation)==first
    with psycopg.connect(dsn) as db:
        row=db.execute('SELECT quantity,fridge_id FROM kini_private.inventory_items WHERE id=%s',(lot,)).fetchone()
        assert row==(Decimal('174.5'),UUID(fridge))
        events=db.execute('SELECT id,items,request_key FROM kini_private.inventory_events WHERE account_id=%s',(repo.account_id,)).fetchall()
        assert len(events)==2
        for eid,lines,key in events:
            assert eid.startswith('E');UUID(str(key));UUID(lines[0]['id']);assert lines[0]['inventory_item_id']==lot
        foreign=db.execute("INSERT INTO kini_private.inventory_items(account_id,ingredient_id,name,quantity,unit) VALUES(%s,%s,'Foreign',10,'g') RETURNING id",(other,ingredient)).fetchone()[0]
    with pytest.raises(PermissionError):event_create(repo,{**data,'client_event_id':str(uuid4()),'inventory_item_id':foreign})
    with pytest.raises(PermissionError):confirm_event(SimpleNamespace(db=repo.db,account_id=other),pending['event_id'],confirmation)
    correction=str(uuid4());assert update_inventory_quantity(repo,lot,Decimal('100'),request_id=correction)==lot
    assert update_inventory_quantity(repo,lot,Decimal('100'),request_id=correction)==lot
    replacement=update_inventory_quantity(repo,lot,Decimal('3'),unit='개',request_id=str(uuid4()))
    assert replacement.startswith('I') and replacement!=lot
    with psycopg.connect(dsn) as db:
        assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(lot,)).fetchone()[0]==0
        assert db.execute('SELECT quantity,unit FROM kini_private.inventory_items WHERE id=%s',(replacement,)).fetchone()==(Decimal(3),'개')

def test_pack_mass_survives_multiple_cooking_journals(ie_pg, actor):
    from app.services.lg_kini_cooking import receive_inventory, update_inventory_quantity
    from app.services.lg_kini_cooking_review import deduct_known_usage
    from app.services.lg_kini_repository import Repository
    dsn, _ = ie_pg
    repo, _, ingredient, _ = actor
    capacity = dict(amount=250, unit='g', per_unit='팩', source='package_label', confirmed=True)
    nonce = str(uuid4())
    stock = receive_inventory(repo, nonce, ingredient, Decimal(1), None, unit='팩', package_capacity=capacity)
    assert receive_inventory(repo, nonce, ingredient, Decimal(1), None, unit='팩',
                             package_capacity={**capacity, 'amount':300}) is None
    lot = stock['inventory_item_id']
    update_inventory_quantity(repo, lot, Decimal(2), request_id=str(uuid4()), package_capacity={**capacity, 'amount':300})
    items = Repository(repo.db, repo.account_id)
    for amount, remaining in [(100,500), (100,400), (220,180), (180,0)]:
        cooking = str(uuid4())
        with psycopg.connect(dsn) as db:
            db.execute("""INSERT INTO kini_private.cooking_sessions(id,account_id,recipe_ref,menu_name,planned_servings)
                       VALUES(%s,%s,%s,'Test',1)""",
                       (cooking, repo.account_id, json.dumps({'id':'test:recipe','source':'fixture','version':'1'})))
        with repo.db:
            ids, pending = deduct_known_usage(repo, cooking, {'usage':[{'ingredient_id':ingredient,
                                              'quantity_g':amount}]}, str(uuid4()))
            assert ids and not pending
            # The historical UUID catalog in this fixture predates image_url.
            rows = items.inventory(ingredient_catalog={ingredient:{'id':ingredient,'name':'Test'}})
            if remaining:
                assert len(rows) == 1 and rows[0]['unit'] == '팩'
                assert rows[0]['quantity'] == pytest.approx(remaining / 300)
                assert rows[0]['quantity_g'] == pytest.approx(remaining)
            else:
                assert not rows


def test_review_deduction_keeps_text_event_refs_and_cannot_deduct_twice(ie_pg,actor):
    from app.services.lg_kini_cooking import receive_inventory
    from app.services.lg_kini_cooking_review import deduct_known_usage
    dsn,_=ie_pg;repo,other,ingredient,fridge=actor
    stock=receive_inventory(repo,str(uuid4()),ingredient,Decimal(100),None)
    cooking=str(uuid4());request=str(uuid4())
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO kini_private.cooking_sessions(id,account_id,recipe_ref,menu_name,planned_servings) VALUES(%s,%s,%s,'Test',1)",(cooking,repo.account_id,json.dumps({'id':'test:recipe','source':'fixture','version':'1'})))
    review={'usage':[{'ingredient_id':ingredient,'quantity_g':25,'inventory_exact':True}]}
    with repo.db:
        ids,pending=deduct_known_usage(repo,cooking,review,request)
    assert len(ids)==1 and ids[0].startswith('E') and not pending
    with repo.db:
        again,pending=deduct_known_usage(repo,cooking,review,request)
    assert again==[] and pending==[{'reason':'existing_inventory_event_requires_reconciliation'}]
    with psycopg.connect(dsn) as db:
        assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock['inventory_item_id'],)).fetchone()[0]==75
        rows=db.execute("SELECT id,items,request_key FROM kini_private.inventory_events WHERE cooking_session_id=%s",(cooking,)).fetchall()
        assert len(rows)==1 and rows[0][0]==ids[0] and str(rows[0][2])==request
        UUID(rows[0][1][0]['id']);assert rows[0][1][0]['inventory_item_id']==stock['inventory_item_id']
