"""Production-shaped column grants/RLS/JSON triggers, in a disposable database only."""
from concurrent.futures import ThreadPoolExecutor
import os
from uuid import uuid4

import pytest
from flask import Flask

from test_lg_kini_account_rls_postgres import isolated_accounts
from app.services import lg_kini_api


@pytest.fixture(scope='module')
def external_database(isolated_accounts):
    import psycopg
    ids, connect = isolated_accounts
    # isolated_accounts already rejects non-loopback or non-dedicated databases.
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        db.execute('GRANT INSERT (id,account_id,member_id,meal_date,meal_slot,status,items,save_request_key,payload_hash,confirmed_at) ON kini_private.meals TO kini_app')
        db.execute('GRANT UPDATE (auth_version) ON kini_private.accounts TO kini_app')
        db.execute("CREATE POLICY lg_kini_account_update ON kini_private.accounts FOR UPDATE TO kini_app USING (id=nullif(current_setting('kini.account_id',true),'')::uuid) WITH CHECK (id=nullif(current_setting('kini.account_id',true),'')::uuid)")
        db.execute("CREATE POLICY lg_kini_household_insert ON kini_private.meals FOR INSERT TO kini_app WITH CHECK(account_id=nullif(current_setting('kini.account_id',true),'')::uuid)")
        second = uuid4()
        db.execute('INSERT INTO kini_private.members(id,account_id,name,age) VALUES (%s,%s,%s,30)',(second,ids[0],'Synthetic second member'))
        member_ids = [str(r[0]) for r in db.execute('SELECT id FROM kini_private.members WHERE account_id=%s ORDER BY id',(ids[0],))]
    return ids, connect, member_ids


def client_for(connect,monkeypatch):
    monkeypatch.setenv('KINI_SESSION_SECRET','isolated-external-meal-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api,'open_db',connect)
    app = Flask('external_postgres'); app.register_blueprint(lg_kini_api.api); app.testing = True
    client = app.test_client()
    response = client.post('/api/auth/login',json={'login_name':'rls-family-0','password':'isolated-only-password'})
    assert response.status_code == 200
    return app, client, {'Authorization':'Bearer '+response.json['access_token']}


def test_real_rls_atomic_multi_member_idempotency(external_database,monkeypatch):
    ids, connect, members = external_database
    app,client,headers = client_for(connect,monkeypatch)
    key = str(uuid4())
    data = {'request_id':key,'household_id':str(ids[0]),'meal_date':'2026-12-01','meal_slot':'lunch',
        'participant_ids':members,'menu_name':'Synthetic outside meal','input_method':'text',
        'confirmed':True,'portions':[{'member_id':m,'quantity':1} for m in members]}
    def send(_):
        with app.test_client() as parallel:
            response = parallel.post('/api/external-meals',json=data,headers=headers)
            return response.status_code,response.json
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(send,range(2)))
    assert [r[0] for r in responses] == [200,200]
    assert set(responses[0][1]['record_ids']) == set(responses[1][1]['record_ids'])
    assert len(responses[0][1]['record_ids']) == 2
    assert client.get('/api/external-meals/'+key,headers=headers).json['status'] == 'saved'
    assert client.post('/api/external-meals',json={**data,'menu_name':'changed'},headers=headers).status_code == 409
    other_login = client.post('/api/auth/login',json={'login_name':'rls-family-1','password':'isolated-only-password'})
    other = {'Authorization':'Bearer '+other_login.json['access_token']}
    assert client.get('/api/external-meals/'+key,headers=other).status_code == 404
    assert client.post('/api/external-meals',json=data,headers=other).status_code == 403


def test_real_rls_conflict_rolls_back_all_members(external_database,monkeypatch):
    import psycopg
    ids, connect, members = external_database
    _,client,headers = client_for(connect,monkeypatch)
    # A record for the later member must roll back the earlier member's attempted insert.
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as db:
        db.execute("INSERT INTO kini_private.meals(account_id,member_id,meal_date,meal_slot,status) VALUES (%s,%s,'2026-11-30','dinner','draft')",(ids[0],members[-1]))
    key = str(uuid4())
    response = client.post('/api/external-meals',json={
        'request_id':key,'meal_date':'2026-11-30','meal_slot':'dinner','participant_ids':members,
        'menu_name':'Synthetic meal','confirmed':True,'portions':[{'member_id':m,'quantity':1} for m in members]},headers=headers)
    assert response.status_code == 409
    assert client.get('/api/external-meals/'+key,headers=headers).status_code == 404


def test_real_json_trigger_preserves_estimates_as_pending(external_database,monkeypatch):
    from modules.meal_record.meal_analysis import FakeMealAnalyzer
    ids, connect, members = external_database
    app,client,headers = client_for(connect,monkeypatch)
    app.config['EXTERNAL_MEAL_TEST_ANALYZER'] = FakeMealAnalyzer()
    context = {'meal_date':'2026-12-02','meal_slot':'breakfast','participant_ids':[members[0]]}
    review = client.post('/api/external-meals/analyze',json={**context,'text':'샐러드','analysis_consent':True},headers=headers)
    assert review.status_code == 200
    key = str(uuid4())
    saved = client.post('/api/external-meals',json={**context,'request_id':key,'confirmed':True,
        'menu_name':review.json['menu_name'],'analysis_token':review.json['analysis_token'],
        'portions':[{'member_id':members[0],'quantity':0.5}]},headers=headers)
    assert saved.status_code == 200
    db = connect()
    try:
        db.set_lg_scope(account_id=str(ids[0]))
        items = db.execute('SELECT items FROM kini_private.meals WHERE account_id=? AND save_request_key=?',(str(ids[0]),key)).fetchone()['items']
        assert len(items[0]['nutrition']) == 6
        assert items[0]['nutrition']['energy_kcal']['amount'] is None
        assert items[0]['nutrition']['energy_kcal']['estimate']['amount'] == 75
        assert items[0]['extra_nutrition']['fiber_g']['estimate']['amount'] == 2
    finally:
        db.close()
