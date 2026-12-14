"""Owned PG17 contract fixture only; no production DSN/migrations accepted."""
import json,os,subprocess,sys,time
from pathlib import Path
import pytest
import psycopg
from psycopg import sql

pytestmark=pytest.mark.skipif(os.getenv('KINI_RUN_VISION_NONCE_TESTS')!='1',reason='owned PG17 opt-in')

@pytest.fixture(scope='module')
def owned_pg17():
 cid=subprocess.check_output(['docker','run','--detach','--rm','--memory','512m','--cpus','0.5','--label','kini.owner=deployment_test_readiness','--label','kini.task=vision-capture-compat-1214','--tmpfs','/var/lib/postgresql/data:rw,size=256m','-p','127.0.0.1::5432','-e','POSTGRES_HOST_AUTH_METHOD=trust','postgres:17-alpine'],text=True).strip()
 try:
  port=json.loads(subprocess.check_output(['docker','inspect',cid],text=True))[0]['NetworkSettings']['Ports']['5432/tcp'][0]['HostPort']
  dsn=f'host=127.0.0.1 port={port} dbname=postgres user=postgres connect_timeout=2'
  for _ in range(50):
   try:
    with psycopg.connect(dsn) as db:assert db.execute('SHOW server_version_num').fetchone()[0].startswith('17')
    break
   except psycopg.OperationalError:time.sleep(.2)
  else:raise RuntimeError('owned_pg17_not_ready')
  yield dsn
 finally:subprocess.run(['docker','rm','--force',cid],check=True,capture_output=True)

@pytest.mark.parametrize('kind',['uuid','text','character varying'])
def test_vision_prior_lookup_retry_scope_and_ddl_lock(owned_pg17,kind):
 dsn=owned_pg17
 with psycopg.connect(dsn,autocommit=True) as db:
  db.execute('DROP SCHEMA IF EXISTS kini_private CASCADE; DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public; CREATE SCHEMA kini_private;')
  if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='vision_nonce_writer'").fetchone():db.execute('CREATE ROLE vision_nonce_writer NOLOGIN NOSUPERUSER NOBYPASSRLS')
  db.execute("""CREATE TABLE kini_private.accounts(id text PRIMARY KEY);
   INSERT INTO kini_private.accounts VALUES('H000001'),('H000002');
   CREATE TABLE kini_private.fridges(id text PRIMARY KEY,account_id text NOT NULL REFERENCES kini_private.accounts,name text,latest_photo jsonb);
   INSERT INTO kini_private.fridges VALUES('F000001','H000001','owned'),('F000002','H000002','foreign');
   CREATE SEQUENCE kini_private.lots; CREATE SEQUENCE kini_private.events;
   CREATE TABLE kini_private.inventory_items(id text PRIMARY KEY DEFAULT ('I'||lpad(nextval('kini_private.lots')::text,6,'0')),
    account_id text,fridge_id text,ingredient_id text,name text,quantity numeric,unit text,expires_on date,
    received_at timestamptz,loc_x text,loc_y integer,date_out timestamptz,user_note text);
   CREATE TABLE public.ingredients(id text PRIMARY KEY,name text);
   INSERT INTO public.ingredients VALUES('ingredient:bean','synthetic bean');
   CREATE TABLE kini_private.test_rpc_calls(request_key uuid NOT NULL);""")
  db.execute(sql.SQL("""CREATE TABLE kini_private.inventory_events(id text PRIMARY KEY DEFAULT ('E'||lpad(nextval('kini_private.events')::text,6,'0')),
   account_id text, request_key {} NOT NULL,payload_hash text,event_type text,source text,status text,items jsonb,created_at timestamptz DEFAULT now(),applied_at timestamptz DEFAULT now(),
   UNIQUE(account_id,request_key))""").format(sql.SQL(kind)))
  for table in ('accounts','fridges','inventory_items','inventory_events'):
   col='id' if table=='accounts' else 'account_id'
   db.execute(sql.SQL('ALTER TABLE kini_private.{} ENABLE ROW LEVEL SECURITY; ALTER TABLE kini_private.{} FORCE ROW LEVEL SECURITY').format(sql.Identifier(table),sql.Identifier(table)))
   db.execute(sql.SQL("CREATE POLICY scope ON kini_private.{} TO vision_nonce_writer USING ({}=current_setting('kini.account_id',true)) WITH CHECK ({}=current_setting('kini.account_id',true))").format(sql.Identifier(table),sql.Identifier(col),sql.Identifier(col)))
  db.execute('GRANT USAGE ON SCHEMA kini_private,public TO vision_nonce_writer; GRANT SELECT,UPDATE ON kini_private.accounts TO vision_nonce_writer; GRANT SELECT,UPDATE ON kini_private.fridges TO vision_nonce_writer; GRANT SELECT ON kini_private.inventory_events,public.ingredients TO vision_nonce_writer; GRANT SELECT,INSERT,UPDATE ON kini_private.inventory_items TO vision_nonce_writer; GRANT USAGE ON ALL SEQUENCES IN SCHEMA kini_private TO vision_nonce_writer;')
  stored="'N'||rtrim(translate(encode(uuid_send(p_request_key),'base64'),'+/','-_'),'=')" if kind=='text' else 'p_request_key'
  capture_encoding = """SELECT jsonb_agg(CASE WHEN x->>'capture_id' ~ '^[0-9a-f-]{36}$' THEN
   jsonb_set(x,'{capture_id}',to_jsonb('N'||rtrim(translate(encode(uuid_send((x->>'capture_id')::uuid),'base64'),'+/','-_'),'='))) ELSE x END)
   INTO p_items FROM jsonb_array_elements(p_items) x;""" if kind=='text' else ''
  # Disposable RPC fixture preserves UUID wire input and models exactly-once lot application.
  db.execute("""CREATE FUNCTION kini_private.apply_inventory_event(p_account_id text,p_request_key uuid,p_payload_hash text,
    p_event_type text,p_source text,p_cooking_id uuid,p_items jsonb) RETURNS text LANGUAGE plpgsql SECURITY DEFINER
    SET search_path=pg_catalog,kini_private AS $body1$ DECLARE result text; line jsonb; BEGIN
    IF p_account_id IS DISTINCT FROM current_setting('kini.account_id',true) THEN RAISE EXCEPTION 'scope'; END IF;
    INSERT INTO kini_private.test_rpc_calls VALUES(p_request_key);
    FOR line IN SELECT value FROM jsonb_array_elements(p_items) LOOP
     PERFORM (line->>'id')::uuid;
     UPDATE kini_private.inventory_items SET quantity=(line->>'after')::numeric
       WHERE account_id=p_account_id AND id=line->>'inventory_item_id' AND quantity=(line->>'before')::numeric;
     IF NOT FOUND THEN RAISE EXCEPTION 'lot_scope_or_amount'; END IF;
    END LOOP;
    """+capture_encoding+"""
    INSERT INTO kini_private.inventory_events(account_id,request_key,payload_hash,event_type,source,status,items)
      VALUES(p_account_id,"""+stored+""",p_payload_hash,p_event_type,p_source,'applied',p_items) RETURNING id INTO result;
    RETURN result; END $body1$;
    REVOKE ALL ON FUNCTION kini_private.apply_inventory_event(text,uuid,text,text,text,uuid,jsonb) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION kini_private.apply_inventory_event(text,uuid,text,text,text,uuid,jsonb) TO vision_nonce_writer;""")
 script=r'''
import os,sys,json,uuid
sys.path.insert(0,os.environ['VISION_SOURCE'])
import psycopg
from psycopg.conninfo import conninfo_to_dict
from db.pg_client import Clients
from db.repository import Repository,DbError,SQL_FRIDGE_OWNED,SQL_PRIOR_EVENT,request_key,payload_hash
from db.request_nonce import prior_event_key
assert conninfo_to_dict(os.environ['OWNED_DSN'])['host']=='127.0.0.1'
dsn=os.environ['OWNED_DSN'];kind=os.environ['OWNED_KIND']
def connection(read_only):
 c=psycopg.connect(dsn);c.execute('SET ROLE vision_nonce_writer');c.commit();c.read_only=read_only;return c
clients=Clients(reader=connection(True),writer=connection(False));repo=Repository(clients,log=lambda _:None,account_id='H000001',fridge_id='F000001')
change={'capture_id':'same-capture','action':'stock_in','ingredient_id':'ingredient:bean','quantity':2,'loc_x':'L','loc_y':1,'expires_on':None,'labels':['synthetic']}
if kind not in {'uuid','text'}:
 try:repo.apply_change(change)
 except DbError as e:assert e.kind=='config' and e.blocks_queue
 else:raise AssertionError('unknown_type_not_blocked')
 with psycopg.connect(dsn) as db:assert db.execute('SELECT count(*) FROM kini_private.test_rpc_calls').fetchone()[0]==0 and db.execute('SELECT count(*) FROM kini_private.inventory_items').fetchone()[0]==0
else:
 key=request_key(change);digest=payload_hash(change,repo.wire_fridge_id)
 first=repo.apply_change(change);again=repo.apply_change(change)
 assert first['ok'] and again['already'] and first['event_id']==again['event_id'] and first['request_key']==str(key)
 conflict=repo.apply_change({**change,'quantity':3});assert not conflict['ok'] and conflict['kind']=='conflict'
 out=repo.apply_change({**change,'action':'stock_out','quantity':1});replay=repo.apply_change({**change,'action':'stock_out','quantity':1})
 assert out['ok'] and replay['already'] and out['event_id']==replay['event_id']
 with psycopg.connect(dsn) as db:
  assert db.execute('SELECT count(*) FROM kini_private.test_rpc_calls').fetchone()[0]==2
  assert db.execute('SELECT count(*),sum(quantity) FROM kini_private.inventory_items').fetchone()==(1,1)
  row=db.execute('SELECT request_key,payload_hash,items FROM kini_private.inventory_events WHERE id=%s',(first['event_id'],)).fetchone()
  assert row[0]==prior_event_key(key,kind) and row[1]==digest;uuid.UUID(row[2][0]['id'])
  assert db.execute("SELECT pg_get_function_identity_arguments('kini_private.apply_inventory_event(text,uuid,text,text,text,uuid,jsonb)'::regprocedure)").fetchone()[0].find('p_request_key uuid')>=0
 # Typed capture metadata changes representation, never external UUID/hash/path.
 typed={**change,'capture_id':str(uuid.uuid4())};typed_key=request_key(typed);typed_hash=payload_hash(typed,repo.wire_fridge_id)
 saved=repo.apply_change(typed);assert saved['ok'] and repo.apply_change(typed)['already']
 from db.request_nonce import capture_forms
 wire,compact=capture_forms(typed['capture_id'])
 events=repo.get_events(wire);assert len(events)==1 and events==repo.get_events(compact)
 assert events[0]['event_id']==saved['event_id'] and events[0]['delta_qty']==2
 assert len(repo.get_events('same-capture'))==2
 with psycopg.connect(dsn) as db:
  row=db.execute('SELECT items,payload_hash FROM kini_private.inventory_events WHERE id=%s',(saved['event_id'],)).fetchone()
  assert row[0][0]['capture_id']==(compact if kind=='text' else wire) and row[1]==typed_hash
 photo={'bucket':'fridge-photos','path':'F000001/'+wire+'.jpg','capture_id':wire,'captured_at':'2026-12-14T00:00:00+00:00'}
 assert repo.set_latest_photo(photo)==(True,None)
 changed,previous=repo.set_latest_photo(photo);assert not changed and previous==photo
 assert photo['capture_id']==wire
 with psycopg.connect(dsn) as db:
  rawphoto=db.execute("SELECT latest_photo FROM kini_private.fridges WHERE id='F000001'").fetchone()[0]
  assert rawphoto=={**photo,'capture_id':compact if kind=='text' else wire}
 natural={**photo,'capture_id':'capture-20261214-120000-123:baseline','captured_at':'2026-12-14T00:01:00+00:00'}
 changed,previous=repo.set_latest_photo(natural);assert changed and previous==photo
 with psycopg.connect(dsn) as db:assert db.execute("SELECT latest_photo->>'capture_id' FROM kini_private.fridges WHERE id='F000001'").fetchone()[0]==natural['capture_id']
 for literal in ('0123456789abcdef0123456789abcdef','urn:uuid:01234567-89ab-cdef-0123-456789abcdef','20261214-120000-123','capture-20261214-120000-123:baseline'):
  natural_change={**change,'capture_id':literal};result=repo.apply_change(natural_change)
  assert result['ok'] and repo.apply_change(natural_change)['already']
  found=repo.get_events(literal);assert len(found)==1 and found[0]['event_id']==result['event_id']
  with psycopg.connect(dsn) as db:assert db.execute("SELECT items->0->>'capture_id' FROM kini_private.inventory_events WHERE id=%s",(result['event_id'],)).fetchone()[0]==literal
 foreign=Repository(clients,log=lambda _:None,account_id='H000001',fridge_id='F000002')
 try:foreign.apply_change(change)
 except DbError as e:assert e.kind=='config'
 else:raise AssertionError('foreign_fridge_allowed')
 # No-data metadata subquery still retains the relation AccessShare lock until TX end.
 c=connection(False)
 try:
  c.execute("SELECT set_config('kini.account_id','H000001',true)")
  metadata=c.execute(SQL_FRIDGE_OWNED,('H000001','F000001')).fetchone();assert metadata[1]==kind
  assert c.execute("SELECT count(*) FROM kini_private.fridges WHERE account_id='H000002'").fetchone()[0]==0
  with psycopg.connect(dsn) as other:
   other.execute("SET lock_timeout='100ms'")
   try:other.execute('ALTER TABLE kini_private.inventory_events ADD COLUMN should_block integer')
   except psycopg.errors.LockNotAvailable:pass
   else:raise AssertionError('metadata_did_not_hold_relation_lock')
  c.execute('SET LOCAL enable_seqscan=off')
  plan=c.execute('EXPLAIN '+SQL_PRIOR_EVENT,('H000001',prior_event_key(key,kind))).fetchall();assert any('Index' in r[0] for r in plan)
 finally:c.rollback();c.close()
clients.close()
print(json.dumps({'type':kind,'passed':True,'rpc_uuid_wire':True,'production_actions':0}))
'''
 env={**os.environ,'VISION_SOURCE':str(Path(__file__).resolve().parents[1]/'modules/vision'),'OWNED_DSN':dsn,'OWNED_KIND':kind,'KINI_INVENTORY_IDS':'legacy_uuid'}
 result=subprocess.run([sys.executable,'-B','-c',script],env=env,capture_output=True,text=True,encoding='utf-8',timeout=25)
 assert result.returncode==0,result.stderr
 assert json.loads(result.stdout)['passed']
