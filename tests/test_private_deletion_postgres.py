"""Deletion checks on a dedicated loopback disposable database, never production."""
import json
import os
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

import pytest
from flask import Flask
from psycopg.types.json import Jsonb

from test_lg_kini_account_rls_postgres import isolated_accounts
from app.services import lg_kini_api
from app.services.lg_kini_repository import Repository,meal_snapshot
from app.services import private_deletion as deletion


@pytest.fixture(scope='module')
def storage(isolated_accounts):
    import psycopg
    ids,connect=isolated_accounts
    root=Path(__file__).resolve().parents[1]
    dsn=os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']
    with psycopg.connect(dsn,autocommit=True) as db:
        for name in ('20261204005957_kini_app_runtime_permissions.sql',
                     '20261204120000_kini_external_meals.sql','20261204173000_kini_external_meal_nutrition.sql'):
            db.execute((root/'deploy/lg-kini-greenfield'/name).read_text(encoding='utf-8'))
        # Synthetic optional tables reproduce the existing production relationships.
        db.execute('''CREATE TABLE kini_private.conversation_sessions(id uuid PRIMARY KEY,account_id uuid REFERENCES kini_private.accounts ON DELETE CASCADE,
            source_recommendation_id uuid REFERENCES kini_private.recommendations ON DELETE CASCADE);
            CREATE TABLE kini_private.ai_preference_analysis(id uuid PRIMARY KEY,account_id uuid REFERENCES kini_private.accounts ON DELETE CASCADE)''')
        tables=db.execute("SELECT tablename FROM pg_tables WHERE schemaname='kini_private'").fetchall()
        for (table,) in tables:
            from psycopg import sql
            relation=sql.Identifier('kini_private',table)
            db.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON {} TO kini_app').format(relation))
            db.execute(sql.SQL('ALTER TABLE {} ENABLE ROW LEVEL SECURITY').format(relation))
            scope="id" if table=='accounts' else "account_id"
            db.execute(sql.SQL("CREATE POLICY isolated_delete_scope ON {} TO kini_app USING ({}=nullif(current_setting('kini.account_id',true),'')::uuid) WITH CHECK ({}=nullif(current_setting('kini.account_id',true),'')::uuid)").format(relation,sql.Identifier(scope),sql.Identifier(scope)))
        db.execute('GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA kini_private TO kini_app')
    return ids,connect,dsn


@pytest.fixture
def setup(storage,monkeypatch):
    import psycopg
    ids,connect,dsn=storage
    monkeypatch.setenv('KINI_SESSION_SECRET','isolated-deletion-secret-at-least-32-characters')
    monkeypatch.setattr(lg_kini_api,'open_db',connect)
    app=Flask('isolated_deletion');app.register_blueprint(lg_kini_api.api);app.testing=True
    client=app.test_client()
    auth=client.post('/api/auth/login',json={'login_name':'rls-family-0','password':'isolated-only-password'})
    assert auth.status_code==200,auth.json
    headers={'Authorization':'Bearer '+auth.json['access_token']}
    people=[str(uuid4()),str(uuid4())]
    with psycopg.connect(dsn) as db:
        for i,p in enumerate(people):
            db.execute('INSERT INTO kini_private.members(id,account_id,name,age) VALUES (%s,%s,%s,30)',(p,ids[0],f'Synthetic {p}'))
    return app,client,headers,str(ids[0]),people


def insert_meal(admin,account,member,*,cooking=None):
    identifier,key=str(uuid4()),str(uuid4())
    item=meal_snapshot(str(uuid4()),'Synthetic dish',1,'servings',{'energy_kcal':100},basis={'source':'synthetic'})
    if cooking:item['cooking_session_id']=cooking
    admin.execute("""INSERT INTO kini_private.meals(id,account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at)
        VALUES (%s,%s,%s,'2026-01-01','lunch','confirmed',%s,%s,%s,CURRENT_TIMESTAMP)""",
        (identifier,account,member,Jsonb([item]),key,'a'*64))
    return identifier,key


def deletion_preview(client,headers,kind,target,member=None):
    return client.post('/api/private-data/deletion-preview',headers=headers,json={
        'kind':kind,'target_id':target,**({'member_id':member} if member else {})})


def confirm(client,headers,preview,**changes):
    return client.post('/api/private-data/delete',headers=headers,json={
        'confirmed':True,'confirmation_token':preview['confirmation_token'],**changes})


def test_personal_meal_confirmation_scope_and_stale_revision(setup,storage):
    import psycopg
    _,client,headers,account,people=setup
    with psycopg.connect(storage[2]) as db:
        record,key=insert_meal(db,account,people[0]);other,_=insert_meal(db,account,people[1])
    assert deletion_preview(client,{},'meal',record).status_code==401
    assert deletion_preview(client,headers,'account',str(storage[0][1])).status_code==403
    preview=deletion_preview(client,headers,'meal',record)
    assert preview.status_code==200,preview.json
    assert preview.headers['Cache-Control']=='no-store'
    assert confirm(client,headers,preview.json,confirmed='true').status_code==400
    with psycopg.connect(storage[2]) as db:
        db.execute('UPDATE kini_private.meals SET revision=revision+1 WHERE id=%s',(record,))
    assert confirm(client,headers,preview.json).status_code==409
    preview=deletion_preview(client,headers,'meal',record).json
    assert confirm(client,headers,preview).status_code==200
    with psycopg.connect(storage[2]) as db:
        assert db.execute('SELECT id FROM kini_private.meals WHERE id=%s',(record,)).fetchone() is None
        assert db.execute('SELECT id FROM kini_private.meals WHERE id=%s',(other,)).fetchone()
    raw=storage[1]();raw.set_lg_scope(account_id=account)
    try:
        with pytest.raises(deletion.DeletionError):deletion.assert_not_deleted(Repository(raw,account),key)
    finally:raw.close()
    replay=confirm(client,headers,preview)
    assert replay.status_code==200 and replay.json['replayed'] is True


def test_missing_delete_privilege_and_rls_never_report_success(setup,storage):
    import psycopg
    _,client,headers,account,people=setup
    with psycopg.connect(storage[2]) as db:
        record,_=insert_meal(db,account,people[0])
        db.execute('REVOKE DELETE ON kini_private.meals FROM kini_app')
    try:
        response=deletion_preview(client,headers,'meal',record)
        assert response.status_code==503 and response.json['code']=='deletion_permission_required'
    finally:
        with psycopg.connect(storage[2]) as db:db.execute('GRANT DELETE ON kini_private.meals TO kini_app')
    preview=deletion_preview(client,headers,'meal',record).json
    with psycopg.connect(storage[2]) as db:
        db.execute("CREATE POLICY isolated_refuse_delete ON kini_private.meals AS RESTRICTIVE FOR DELETE TO kini_app USING(false)")
    try:
        assert confirm(client,headers,preview).status_code==503
        with psycopg.connect(storage[2]) as db:
            assert db.execute('SELECT id FROM kini_private.meals WHERE id=%s',(record,)).fetchone()
    finally:
        with psycopg.connect(storage[2]) as db:db.execute('DROP POLICY isolated_refuse_delete ON kini_private.meals')


def test_shared_external_meal_deletes_only_selected_member(setup,storage):
    import psycopg
    _,client,headers,account,people=setup
    rid=str(uuid4())
    with psycopg.connect(storage[2]) as db:
        db.execute("INSERT INTO kini_private.external_meals(account_id,id,meal_date,menu_name,input_method,payload_hash) VALUES (%s,%s,'2026-01-02','Synthetic outside','text',%s)",(account,rid,'a'*64))
        for p in people:db.execute('INSERT INTO kini_private.external_meal_members(account_id,meal_id,member_id) VALUES (%s,%s,%s)',(account,rid,p))
    first=deletion_preview(client,headers,'meal',rid,people[0]);assert first.status_code==200,first.json
    assert confirm(client,headers,first.json).status_code==200
    with psycopg.connect(storage[2]) as db:
        assert [str(r[0]) for r in db.execute('SELECT member_id FROM kini_private.external_meal_members WHERE meal_id=%s',(rid,))]==[people[1]]
        assert db.execute('SELECT id FROM kini_private.external_meals WHERE id=%s',(rid,)).fetchone()
    second=deletion_preview(client,headers,'meal',rid,people[1])
    assert confirm(client,headers,second.json).status_code==200
    with psycopg.connect(storage[2]) as db:
        assert not db.execute('SELECT id FROM kini_private.external_meals WHERE id=%s',(rid,)).fetchone()


def test_enrichment_cleanup_failure_rolls_back_and_deleted_slot_does_not_realert(setup,storage):
    import psycopg
    from datetime import date,datetime
    from modules.meal_record.meal_reminders import MealKey,KST,decide
    from app.services.lg_kini_reminders import ReminderStore
    _,client,headers,account,people=setup
    with psycopg.connect(storage[2]) as db:
        record,key=insert_meal(db,account,people[0])
        db.execute("INSERT INTO kini_private.operation_logs(account_id,member_id,category,event_name,status,details) VALUES (%s,%s,'nutrition_recalc','nutrition_completed','success',%s)",
            (account,people[0],Jsonb({'record_id':record,'previous_items':[{'name':'Synthetic private snapshot'}]})))
        db.execute("CREATE POLICY isolated_refuse_audit_delete ON kini_private.operation_logs AS RESTRICTIVE FOR DELETE TO kini_app USING(false)")
    try:
        proof=deletion_preview(client,headers,'meal',record).json
        assert confirm(client,headers,proof).status_code==503
        with psycopg.connect(storage[2]) as db:
            assert db.execute('SELECT id FROM kini_private.meals WHERE id=%s',(record,)).fetchone()
    finally:
        with psycopg.connect(storage[2]) as db:db.execute('DROP POLICY isolated_refuse_audit_delete ON kini_private.operation_logs')
    proof=deletion_preview(client,headers,'meal',record).json
    assert confirm(client,headers,proof).status_code==200
    raw=storage[1]();raw.set_lg_scope(account_id=account)
    try:
        repo=Repository(raw,account);meal_key=MealKey(account,people[0],date(2026,1,1),'lunch')
        assert ReminderStore(repo,draft_policy='hold').meal_status(meal_key)=='deleted'
        assert decide(meal_key,now=datetime(2026,1,1,14,tzinfo=KST),meal_time=None,meal_status='deleted',reminder=None)[:2]==('none','record_deleted')
    finally:raw.close()


def test_member_deletion_scrubs_shared_context_without_deleting_other_meals(setup,storage):
    import psycopg
    _,client,headers,account,people=setup
    rec,cook,conv,stock,event=[str(uuid4()) for _ in range(5)]
    ref={'id':'synthetic:recipe','source':'synthetic','version':'v1'}
    candidate={'id':str(uuid4()),'rank':1,'recipe_ref':ref}
    line={'id':str(uuid4()),'name':'Synthetic ingredient','quantity':1,'unit':'g',
          '_confirmed_cooking_review':{'portions':[{'member_id':p,'name':'Synthetic private'} for p in people]}}
    with psycopg.connect(storage[2]) as db:
        db.execute("INSERT INTO kini_private.recommendations(id,account_id,request_key,participant_ids,conditions,candidates,status,completed_at) VALUES (%s,%s,%s,%s,%s,%s,'completed',CURRENT_TIMESTAMP)",
            (rec,account,uuid4(),Jsonb(people),Jsonb({'participant_ids':people,'profile_snapshot':{'name':'private'}}),Jsonb([candidate])))
        db.execute('INSERT INTO kini_private.cooking_sessions(id,account_id,recommendation_id,recipe_ref,menu_name,ingredients) VALUES (%s,%s,%s,%s,%s,%s)',
            (cook,account,rec,Jsonb(ref),'Synthetic dish',Jsonb([line])))
        own,_=insert_meal(db,account,people[0],cooking=cook);other,_=insert_meal(db,account,people[1],cooking=cook)
        before=db.execute('SELECT items FROM kini_private.meals WHERE id=%s',(other,)).fetchone()[0]
        db.execute('INSERT INTO kini_private.conversation_sessions VALUES (%s,%s,%s)',(conv,account,rec))
        db.execute('INSERT INTO kini_private.ai_preference_analysis VALUES (%s,%s)',(uuid4(),account))
    proof=deletion_preview(client,headers,'member',people[0]);assert proof.status_code==200,proof.json
    result=confirm(client,headers,proof.json);assert result.status_code==200,result.json
    with psycopg.connect(storage[2]) as db:
        assert not db.execute('SELECT id FROM kini_private.members WHERE id=%s',(people[0],)).fetchone()
        assert not db.execute('SELECT id FROM kini_private.meals WHERE id=%s',(own,)).fetchone()
        assert db.execute('SELECT items FROM kini_private.meals WHERE id=%s',(other,)).fetchone()[0]==before
        saved=db.execute('SELECT participant_ids,conditions,candidates FROM kini_private.recommendations WHERE id=%s',(rec,)).fetchone()
        assert saved[0]==[people[1]] and people[0] not in str(saved) and saved[2]==[]
        assert db.execute('SELECT recommendation_id,status,ingredients FROM kini_private.cooking_sessions WHERE id=%s',(cook,)).fetchone()[0:2]==(None,'cancelled')
        assert not db.execute('SELECT id FROM kini_private.conversation_sessions WHERE id=%s',(conv,)).fetchone()
        assert not db.execute('SELECT id FROM kini_private.ai_preference_analysis WHERE account_id=%s',(account,)).fetchone()
    offers=client.get('/api/inventory/restoration-offers',headers=headers)
    assert not any(o['cooking_session_id']==cook for o in offers.json['offers'])


def test_last_shared_meal_creates_optional_exact_once_restore_offer(setup,storage):
    import psycopg
    _,client,headers,account,people=setup
    cook,stock,event,lineid=[str(uuid4()) for _ in range(4)]
    with psycopg.connect(storage[2]) as db:
        db.execute("INSERT INTO kini_private.cooking_sessions(id,account_id,recipe_ref,menu_name) VALUES (%s,%s,%s,'Synthetic cook')",(cook,account,Jsonb({'id':'synthetic','source':'synthetic','version':'v1'})))
        db.execute("INSERT INTO kini_private.inventory_items(id,account_id,name,quantity,unit) VALUES (%s,%s,'Synthetic tofu',5,'모')",(stock,account))
        line={'id':lineid,'inventory_item_id':stock,'unit':'모','name':'Synthetic tofu','before':5,'after':4.5,'delta':-.5}
        db.execute("SELECT kini_private.apply_inventory_event(%s,%s,%s,'cooking','manual',%s,%s)",(account,uuid4(),'b'*64,cook,Jsonb([line])))
        event=str(db.execute("SELECT id FROM kini_private.inventory_events WHERE cooking_session_id=%s AND event_type='cooking'",(cook,)).fetchone()[0])
        first,_=insert_meal(db,account,people[0],cooking=cook);last,_=insert_meal(db,account,people[1],cooking=cook)
    assert confirm(client,headers,deletion_preview(client,headers,'meal',first).json).status_code==200
    assert not any(o['cooking_session_id']==cook for o in client.get('/api/inventory/restoration-offers',headers=headers).json['offers'])
    assert confirm(client,headers,deletion_preview(client,headers,'meal',last).json).status_code==200
    offer=next(o for o in client.get('/api/inventory/restoration-offers',headers=headers).json['offers'] if o['cooking_session_id']==cook)
    assert offer['items'][0]['quantity']==.5
    with psycopg.connect(storage[2]) as db:
        assert float(db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock,)).fetchone()[0])==4.5
        # A later stock edit is preserved: add only the actual .5 deduction.
        db.execute("SELECT kini_private.apply_inventory_event(%s,%s,%s,'adjust','manual',NULL,%s)",
            (account,uuid4(),'c'*64,Jsonb([{'id':str(uuid4()),'inventory_item_id':stock,'unit':'모','before':4.5,'after':7,'delta':2.5}])))
    body={'action':'restore','confirmed':True,'items':[{'event_id':event,'item_id':lineid}]}
    path=f'/api/inventory/restoration-offers/{cook}'
    def send(_):
        with client.application.test_client() as parallel:return parallel.post(path,headers=headers,json=body).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:assert sorted(pool.map(send,range(2)))==[200,409]
    with psycopg.connect(storage[2]) as db:
        assert float(db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=%s',(stock,)).fetchone()[0])==7.5


def test_account_delete_password_cascade_and_old_sessions(storage,monkeypatch):
    import psycopg
    from werkzeug.security import generate_password_hash
    account,member=str(uuid4()),str(uuid4())
    with psycopg.connect(storage[2]) as db:
        db.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,%s,%s,'Synthetic delete account')",(account,account,generate_password_hash('synthetic-password')))
        db.execute("INSERT INTO kini_private.members(id,account_id,name,age) VALUES (%s,%s,'Synthetic member',30)",(member,account))
        insert_meal(db,account,member)
    monkeypatch.setattr(lg_kini_api,'open_db',storage[1]);monkeypatch.setenv('KINI_SESSION_SECRET','isolated-deletion-secret-at-least-32-characters')
    app=Flask('account_deletion');app.register_blueprint(lg_kini_api.api);app.testing=True;client=app.test_client()
    login=client.post('/api/auth/login',json={'login_name':account,'password':'synthetic-password'})
    headers={'Authorization':'Bearer '+login.json['access_token']}
    proof=deletion_preview(client,headers,'account',account);assert proof.status_code==200,proof.json
    assert confirm(client,headers,proof.json,password='wrong').status_code==403
    assert confirm(client,headers,proof.json,password='synthetic-password').status_code==200
    assert client.get('/api/members',headers=headers).status_code==401
    assert client.get('/api/auth/session').status_code==401
    with psycopg.connect(storage[2]) as db:
        assert not db.execute('SELECT id FROM kini_private.meals WHERE account_id=%s',(account,)).fetchone()
        assert db.execute('SELECT id FROM kini_private.accounts WHERE id=%s',(storage[0][1],)).fetchone()
