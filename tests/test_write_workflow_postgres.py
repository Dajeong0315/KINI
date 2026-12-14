"""Write workflows against a schema-only production clone with synthetic rows.

Opt-in is restricted to a named disposable loopback PostgreSQL cluster. No
production records, DDL, privileges, paid inference or network providers.
"""
from contextlib import closing
from datetime import date, timedelta
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

PASSWORD = 'synthetic-write-workflow-only'
INGREDIENT = 'qa:write-bean'
RECIPE = 'qa:write-recipe'
METRICS = {'energy_kcal': 100, 'protein_g': 10, 'carbohydrate_g': 10,
           'fat_g': 2, 'sodium_mg': 0, 'sugar_g': 1, 'fiber_g': 5}


@pytest.fixture(scope='module')
def workflow():
    psycopg = pytest.importorskip('psycopg')
    from psycopg import sql
    from psycopg.types.json import Jsonb
    from flask import Flask
    from werkzeug.security import generate_password_hash
    from app.services.postgres_repository import PostgresConnection, hybrid_row

    dsn = os.getenv('KINI_WRITE_QA_ADMIN_URL')
    if not dsn:
        pytest.skip('explicit disposable write-workflow PostgreSQL required')
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    assert info.get('host') == '127.0.0.1' and info.get('dbname') == 'kini_write_workflow_test'
    assert int(info.get('port', 5432)) != 5432
    with psycopg.connect(dsn) as admin:
        directory = admin.execute('SHOW data_directory').fetchone()[0]
        assert directory.startswith('/var/tmp/kini-write-qa-1211-') and directory.endswith('/data17')
        assert all(r[0].startswith('qa_write_') for r in admin.execute('SELECT login_name FROM kini_private.accounts'))

    patch = pytest.MonkeyPatch()
    for key in ('OPENAI_API_KEY', 'TAVILY_API_KEY', 'SUPABASE_SECRET_KEY'):
        patch.delenv(key, raising=False)
    for key, value in {'KINI_DB_CONTRACT': 'lg_kini_v2', 'KINI_PRIVATE_STORAGE_VERSION': 'compact_v1',
                       'KINI_RECIPE_SOURCE': 'mfds_recipe', 'KINI_USE_OPENAI': '0',
                       'KINI_B_EXTERNAL_APPROVED': '0', 'KINI_B_AI_MODE': 'rules-only',
                       'KINI_SESSION_SECRET': 'synthetic-write-session-secret-at-least-32-characters',
                       'KINI_DATABASE_URL': dsn, 'DATABASE_URL': dsn, 'KINI_PRIVATE_DATABASE_URL': dsn,
                       'KINI_DB_BACKEND': 'postgres', 'KINI_SEED_DEMO': '0'}.items():
        patch.setenv(key, value)
    from app.services import lg_kini_api
    def connect():
        raw = psycopg.connect(dsn, row_factory=hybrid_row,
                              options='-c search_path=kini_private,public,pg_catalog -c statement_timeout=15000')
        raw.execute('SET ROLE kini_app'); raw.commit()
        return PostgresConnection(raw)
    patch.setattr(lg_kini_api, 'open_db', connect)
    app = Flask('synthetic_write_workflow'); app.register_blueprint(lg_kini_api.api)
    app.config.update(TESTING=True, B_RULES_ONLY=True, B_AI_MODE='rules-only')
    samples = []

    def call(client, method, path, body=None, headers=None):
        started = time.perf_counter()
        response = client.open(path, method=method, json=body, headers=headers or {})
        samples.append({'operation': method + ' ' + path.split('?')[0],
                        'http': response.status_code, 'duration_ms': round((time.perf_counter()-started)*1000, 2)})
        return response

    def new_account(label):
        name = 'qa_write_' + label + '_' + uuid4().hex[:12]
        with psycopg.connect(dsn) as admin:
            settings = {'household_meals': [{'meal_type': slot, 'enabled': True, 'meal_time': hour}
                        for slot, hour in [('breakfast','08:00'),('lunch','12:00'),('dinner','18:00')]]}
            account = admin.execute("""INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name,settings)
                VALUES (kini_private.next_short_id('H'),%s,%s,%s,%s) RETURNING id""", (name, generate_password_hash(PASSWORD), 'Synthetic household', Jsonb(settings))).fetchone()[0]
            member = admin.execute("""INSERT INTO kini_private.members(id,account_id,name,age,allergy_status,allergies,profile,preferences)
                VALUES (kini_private.next_short_id('M'),%s,'Synthetic member',30,'none','[]',%s,%s) RETURNING id""",
                (account, Jsonb({'habitual_servings':1}), Jsonb({'food_preferences':{'likes':[],'dislikes':[]}}))).fetchone()[0]
        client = app.test_client()
        response = call(client,'POST','/api/auth/login',{'login_name':name,'password':PASSWORD})
        assert response.status_code == 200, response.json
        headers = {'Authorization':'Bearer '+response.json['access_token']}
        return SimpleNamespace(id=str(account), member=str(member), name=name, client=client, headers=headers)

    with psycopg.connect(dsn) as admin:
        release = admin.execute("SELECT id FROM sources.releases WHERE source_revision='qa_write_only'").fetchone()
        if release:
            release = release[0]
        else:
            release = uuid4()
            admin.execute("INSERT INTO sources.registry(code,name,documentation_url,rights_status,rights_reference) VALUES ('mfds_recipe','Synthetic source','https://example.invalid','approved','synthetic-only')")
            admin.execute("INSERT INTO sources.releases(id,source_code,source_revision,status,published_at,import_reference) VALUES (%s,'mfds_recipe','qa_write_only','published',now(),'synthetic-only')",(release,))
            admin.execute("INSERT INTO sources.active_data_releases(source_code,release_id,cache_version) VALUES ('mfds_recipe',%s,5)",(release,))
            nutrition = {'기준량':100,'기준단위':'g','열량_kcal':100,'단백질_g':10,'탄수화물_g':10,
                         '지방_g':2,'나트륨_mg':0,'당류_g':1,'식이섬유_g':5}
            admin.execute("INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (%s,'Synthetic bean','protein',%s,'{}','refrigerated')",(INGREDIENT,Jsonb(nutrition)))
            recipe_nutrition = {**nutrition,'기준량':1,'기준단위':'serving'}
            admin.execute("INSERT INTO sources.source_records(release_id,external_id,kind,payload_json) VALUES (%s,'qa-write','recipe','{}')",(release,))
            admin.execute("""INSERT INTO public.recipes(id,release_id,external_id,name,category,nutrition,ingredients,cooking,servings,ingredients_text)
                VALUES (%s,%s,'qa-write','Synthetic bean dish','side',%s,%s,%s,2,'Synthetic bean 200g')""",
                (RECIPE,release,Jsonb(recipe_nutrition),Jsonb([{'식자재ID':INGREDIENT,'이름':'Synthetic bean','중량_g':200,'연결상태':'이름 일치'}]),Jsonb({'조리단계':[{'설명':'Cook synthetic beans.'}],'조리시간_분':20})))
    owner, foreign = new_account('owner'), new_account('foreign')
    context = SimpleNamespace(dsn=dsn, app=app, connect=connect, owner=owner, foreign=foreign,
                              call=call, new_account=new_account, release=str(release), samples=samples)
    try:
        yield context
    finally:
        output = os.getenv('KINI_WRITE_QA_RESULTS')
        if output:
            import re
            safe = [{**r,'operation':re.sub(r'/(?:H|ME|M)[0-9]{6}(?=/|$)', '/:id',
                    re.sub(r'/[0-9a-fA-F-]{36}(?=/|$)', '/:id', r['operation']))} for r in samples]
            Path(output).write_text(json.dumps({'scope':'disposable PostgreSQL, synthetic data only','samples':safe},indent=2))
        patch.undo()


def request(h, method, path, body=None, family=None):
    family = family or h.owner
    return h.call(family.client,method,path,body,family.headers)


def add_stock(h, amount=200):
    body={'client_event_id':str(uuid4()),'ingredient_id':INGREDIENT,'quantity':amount,'unit':'g'}
    r=request(h,'POST','/api/data/inventory/stock-in',body)
    assert r.status_code==200,r.json
    return r.json['inventory_item_id'], body


def meal_input(h, *, slot='lunch', day='2026-01-02', name='Synthetic meal'):
    return {'member_id':h.owner.member,'meal_date':day,'meal_slot':slot,'status':'confirmed',
            'request_key':str(uuid4()),'items':[{'name':name,'quantity':1,'quantity_type':'servings'}]}


def test_profile_create_update_and_compact_roundtrip(workflow):
    h=workflow
    body={'name':'Synthetic added member','age':30,'reference_sex':'male','height_cm':170.0,'weight_kg':70.0,
          'activity_level':'active','allergies':[],'dislikes':['Synthetic dislike'],'likes':['Synthetic like'],
          'nutrition_goals':['영양 균형'],'habitual_servings':1.2}
    r=request(h,'POST',f'/api/households/{h.owner.id}/members',body)
    assert r.status_code==201,r.json
    mid=r.json['id'];assert mid.startswith('M') and r.json['habitual_servings']==1.2
    r=request(h,'PATCH',f'/api/households/{h.owner.id}/members/{mid}',{'name':'Synthetic renamed','habitual_servings':0.8,'likes':[]})
    assert r.status_code==200,r.json
    assert r.json['name']=='Synthetic renamed' and r.json['habitual_servings']==0.8
    with closing(h.connect()) as db:
        db.set_lg_scope(account_id=h.owner.id)
        row=db.execute('SELECT profile,preferences,diet_goal FROM kini_private.members WHERE account_id=? AND id=?',(h.owner.id,mid)).fetchone()
        assert row['profile']['sex']=='male' and row['diet_goal']=='balanced_nutrition'
        assert row['preferences']['food_preferences']['likes']==[]
    denied=request(h,'PATCH',f'/api/households/{h.owner.id}/members/{mid}',{'name':'Must not persist'},h.foreign)
    assert denied.status_code==403
    assert request(h,'PATCH',f'/api/households/{h.owner.id}/members/{mid}',{'habitual_servings':-1}).status_code==400


def test_household_settings_save_and_reload(workflow):
    h=workflow
    body={'name':'Synthetic renamed household','meal_times':{s:{'enabled':True,'time':t}
          for s,t in [('breakfast','08:30'),('lunch','12:30'),('dinner','18:30')]}}
    r=request(h,'PUT',f'/api/households/{h.owner.id}/settings',body)
    assert r.status_code==200,r.json
    r=request(h,'GET',f'/api/households/{h.owner.id}')
    assert r.status_code==200,r.json
    assert r.json['name']==body['name'] and r.json['meal_times']['lunch']['time']=='12:30'


def test_inventory_create_update_delete_and_replay(workflow):
    h=workflow;lot,body=add_stock(h)
    replay=request(h,'POST','/api/data/inventory/stock-in',body)
    assert replay.status_code==200 and replay.json['inventory_item_id']==lot,replay.json
    change={'quantity':80,'unit':'g','client_event_id':str(uuid4())}
    r=request(h,'PATCH','/api/data/inventory/items/'+lot,change);assert r.status_code==200,r.json
    r=request(h,'PATCH','/api/data/inventory/items/'+lot,change);assert r.status_code==200,r.json
    assert request(h,'PATCH','/api/data/inventory/items/'+lot,{'quantity':-1}).status_code==400
    assert request(h,'PATCH','/api/data/inventory/items/'+lot,{'quantity':1},h.foreign).status_code==403
    r=request(h,'GET','/api/data/inventory');assert next(i for i in r.json['items'] if i['id']==lot)['quantity']==80
    r=request(h,'DELETE','/api/data/inventory/items/'+lot);assert r.status_code==200,r.json
    assert not any(i['id']==lot for i in request(h,'GET','/api/data/inventory').json['items'])


def test_meal_create_update_idempotency_and_stale_revision(workflow):
    h=workflow;body=meal_input(h)
    r=request(h,'POST','/api/meal-records',body);assert r.status_code==201,r.json
    mid=r.json['record_id'];assert mid.startswith('ME')
    same=request(h,'POST','/api/meal-records',body);assert same.status_code==200 and same.json['record_id']==mid,same.json
    conflict={**body,'items':[{**body['items'][0],'name':'Changed payload'}]}
    assert request(h,'POST','/api/meal-records',conflict).status_code==409
    detail=request(h,'GET','/api/meal-records/'+mid);assert detail.status_code==200,detail.json
    changed={**conflict,'request_key':str(uuid4()),'revision':detail.json['revision']}
    r=request(h,'POST','/api/meal-records',changed);assert r.status_code==201,r.json
    assert request(h,'POST','/api/meal-records',{**changed,'request_key':str(uuid4())}).status_code==409
    assert request(h,'GET','/api/meal-records/'+mid,family=h.foreign).status_code in (403,404)
    proof=delete_proof(h,'meal',mid)
    assert request(h,'POST','/api/private-data/delete',proof).status_code==200
    for previous in (body,changed):
        assert request(h,'POST','/api/meal-records',previous).status_code==409
    assert request(h,'GET','/api/meal-records/'+mid).status_code in (403,404)


def test_canonical_nutrition_uses_catalog_not_browser(workflow):
    h=workflow;body=meal_input(h,day='2026-01-03')
    body['items'][0].update(quantity=0.5,quantity_type='ratio',nutrition={'energy_kcal':999999},
                           recipe_ref={'source':'mfds_recipe','id':RECIPE,'release_id':h.release,'version':'5'})
    r=request(h,'POST','/api/meal-records',body);assert r.status_code==201,r.json
    mid=r.json['record_id'];r=request(h,'GET','/api/meal-records/'+mid);assert r.status_code==200,r.json
    assert r.json['nutrition_totals']['energy_kcal']==100
    with closing(h.connect()) as db:
        db.set_lg_scope(account_id=h.owner.id)
        item=db.execute('SELECT items FROM kini_private.meals WHERE account_id=? AND id=?',(h.owner.id,mid)).fetchone()['items'][0]
        assert len(item)==7 and len(item['nutrition'])==7
        assert item['quantity']==1 and item['nutrition']['energy_kcal']['amount']==100
        assert item['ingredients'][0]['allocated_quantity']==100


def test_meal_delete_requires_confirmation_and_blocks_resurrection(workflow):
    h=workflow;body=meal_input(h,day='2026-01-04')
    r=request(h,'POST','/api/meal-records',body);assert r.status_code==201,r.json
    mid=r.json['record_id'];preview=request(h,'POST','/api/private-data/deletion-preview',{'kind':'meal','target_id':mid})
    assert preview.status_code==200,preview.json
    proof={'confirmation_token':preview.json['confirmation_token'],'confirmed':True}
    assert request(h,'POST','/api/private-data/delete',{**proof,'confirmed':False}).status_code==400
    assert request(h,'POST','/api/private-data/delete',proof,h.foreign).status_code==403
    deleted=request(h,'POST','/api/private-data/delete',proof);assert deleted.status_code==200,deleted.json
    assert request(h,'GET','/api/meal-records/'+mid).status_code in (403,404)
    assert request(h,'POST','/api/meal-records',body).status_code in (409,410)



def delete_proof(h, kind, target, *, family=None, member=None):
    r=request(h,'POST','/api/private-data/deletion-preview',
              {'kind':kind,'target_id':target,**({'member_id':member} if member else {})},family)
    assert r.status_code==200,r.json
    return {'confirmation_token':r.json['confirmation_token'],'confirmed':True}


def test_feedback_save_modify_and_repeat_is_one_current_value(workflow):
    h=workflow;body=meal_input(h,day='2026-01-07')
    r=request(h,'POST','/api/meal-records',body);assert r.status_code==201,r.json
    mid=r.json['record_id'];path='/api/meal-records/'+mid+'/feedback'
    rating={'taste':'good','salt':'balanced','difficulty':'easy'}
    r=request(h,'POST',path,rating);assert r.status_code==200,r.json
    detail=request(h,'GET','/api/meal-records/'+mid).json
    r=request(h,'POST',path,rating);assert r.status_code==200,r.json
    assert request(h,'GET','/api/meal-records/'+mid).json['revision']==detail['revision']
    r=request(h,'POST',path,{'taste':'bad'});assert r.status_code==200 and r.json['feedback']['taste']=='bad',r.json
    assert request(h,'GET',path).json['feedback']['salt']=='balanced'
    assert request(h,'POST',path,{'taste':'good'},h.foreign).status_code in (403,404)


def test_external_manual_save_recovery_retry_and_delete(workflow):
    h=workflow
    body={'request_id':str(uuid4()),'meal_date':'2026-01-08','meal_slot':'dinner',
          'participant_ids':[h.owner.member],'menu_name':'Synthetic outside meal','input_method':'text',
          'confirmed':True,'portions':[{'member_id':h.owner.member,'quantity':0.8,'quantity_type':'servings'}]}
    r=request(h,'POST','/api/external-meals',body);assert r.status_code==200,r.json
    mid=r.json['record_ids'][0]
    r=request(h,'POST','/api/external-meals',body);assert r.status_code==200 and r.json['record_ids']==[mid],r.json
    assert request(h,'GET','/api/external-meals/'+body['request_id']).json['record_ids']==[mid]
    altered={**body,'menu_name':'Different outside meal'}
    assert request(h,'POST','/api/external-meals',altered).status_code in (409,503)
    proof=delete_proof(h,'meal',mid)
    assert request(h,'POST','/api/private-data/delete',proof).status_code==200
    assert request(h,'POST','/api/external-meals',body).status_code in (409,410)


def test_member_delete_stale_proof_and_shared_inventory_preservation(workflow):
    h=workflow
    added=request(h,'POST',f'/api/households/{h.owner.id}/members',{'name':'Synthetic removable','age':40,'allergies':[]})
    assert added.status_code==201,added.json
    person=added.json['id'];body=meal_input(h,day='2026-01-09');body['member_id']=person
    r=request(h,'POST','/api/meal-records',body);assert r.status_code==201,r.json
    meal=r.json['record_id'];lot,_=add_stock(h,40)
    old=delete_proof(h,'member',person)
    assert request(h,'PATCH',f'/api/households/{h.owner.id}/members/{person}',{'name':'Synthetic changed'}).status_code==200
    assert request(h,'POST','/api/private-data/delete',old).status_code==409
    proof=delete_proof(h,'member',person)
    deleted=request(h,'POST','/api/private-data/delete',proof);assert deleted.status_code==200,deleted.json
    assert request(h,'GET','/api/meal-records/'+meal).status_code in (403,404)
    assert any(i['id']==lot and i['quantity']==40 for i in request(h,'GET','/api/data/inventory').json['items'])
    assert any(m['id']==h.owner.member for m in request(h,'GET','/api/members').json['members'])


def test_account_delete_requires_password_and_preserves_other_family(workflow):
    h=workflow;family=h.new_account('delete')
    meal=meal_input(h,day='2026-01-12');meal['member_id']=family.member
    assert request(h,'POST','/api/meal-records',meal,family).status_code==201
    assert request(h,'POST','/api/data/inventory/stock-in',
                   {'client_event_id':str(uuid4()),'ingredient_id':INGREDIENT,'quantity':80,'unit':'g'},family).status_code==200
    proof=delete_proof(h,'account',family.id,family=family)
    denied=request(h,'POST','/api/private-data/delete',{**proof,'password':'wrong'},family)
    assert denied.status_code in (400,403),denied.json
    deleted=request(h,'POST','/api/private-data/delete',{**proof,'password':PASSWORD},family)
    assert deleted.status_code==200,deleted.json
    assert request(h,'GET','/api/members',family=family).status_code==401
    assert request(h,'GET','/api/members',family=h.foreign).status_code==200
    import psycopg
    with psycopg.connect(h.dsn) as admin:
        assert admin.execute('SELECT count(*) FROM kini_private.accounts WHERE id=%s',(family.id,)).fetchone()[0]==0
        for table in ('members','meals','inventory_items','inventory_events'):
            assert admin.execute('SELECT count(*) FROM kini_private.'+table+' WHERE account_id=%s',(family.id,)).fetchone()[0]==0


def test_real_rls_refuses_unscoped_and_foreign_deletion(workflow):
    from psycopg import sql
    import psycopg
    h=workflow
    body={'member_id':h.foreign.member,'meal_date':'2026-01-10','meal_slot':'lunch','status':'confirmed',
          'request_key':str(uuid4()),'items':[{'name':'Synthetic foreign meal','quantity':1,'quantity_type':'servings'}]}
    r=request(h,'POST','/api/meal-records',body,h.foreign);assert r.status_code==201,r.json
    mid=r.json['record_id']
    # Even an accidentally broad additional permissive policy must not override the guard.
    with psycopg.connect(h.dsn) as admin:
        admin.execute('CREATE POLICY qa_write_broad_delete ON kini_private.meals FOR DELETE TO kini_app USING(true)')
    try:
        with closing(h.connect()) as db:
            assert db.execute('DELETE FROM kini_private.meals WHERE id=?',(mid,)).rowcount==0
            db.commit();db.set_lg_scope(account_id=h.owner.id)
            assert db.execute('DELETE FROM kini_private.meals WHERE id=?',(mid,)).rowcount==0
            db.commit()
        assert request(h,'GET','/api/meal-records/'+mid,family=h.foreign).status_code==200
    finally:
        with psycopg.connect(h.dsn) as admin:admin.execute('DROP POLICY qa_write_broad_delete ON kini_private.meals')


def test_cooking_save_outflow_retries_and_feedback(workflow):
    h=workflow;lot,_=add_stock(h,200)
    conditions={'household_id':h.owner.id,'participant_ids':[h.owner.member],
                'meal_type':'dinner','cook_time_limit_minutes':30,'purchase_allowed':True}
    rec=request(h,'POST','/api/recommendations',conditions)
    assert rec.status_code==201 and rec.json.get('recommendations'),rec.json
    cooking=request(h,'POST','/api/cooking-sessions',{'recommendation_request_id':rec.json['request_id'],
                                                    'recipe_id':RECIPE,'confirmed':True})
    assert cooking.status_code==201,cooking.json
    sid=cooking.json['id']
    event={'source':'manual','action':'stock_out','client_event_id':str(uuid4()),'detected_label':'Synthetic bean',
           'ingredient_id':INGREDIENT,'inventory_item_id':lot,'quantity_g':100,'cooking_session_id':sid}
    first=request(h,'POST','/api/data/inventory/events',event);assert first.status_code==201,first.json
    retry=request(h,'POST','/api/data/inventory/events',event);assert retry.status_code==201 and retry.json['event_id']==first.json['event_id'],retry.json
    path='/api/data/inventory/events/'+first.json['event_id']+'/confirm'
    confirm={'ingredient_id':INGREDIENT,'inventory_item_id':lot,'quantity_g':100,'cooking_session_id':sid}
    assert request(h,'POST',path,confirm).status_code==200
    assert request(h,'POST',path,confirm).status_code==200
    body={'confirmed':True,'eaten_at':'2026-01-11T09:00:00+09:00',
          'items':[{'member_id':h.owner.member,'servings':1}], 'inventory_event_ids':[first.json['event_id']]}
    saved=request(h,'POST','/api/cooking-sessions/'+sid+'/complete',body);assert saved.status_code==201,saved.json
    again=request(h,'POST','/api/cooking-sessions/'+sid+'/complete',body)
    assert again.status_code==201 and again.json['record_id']==saved.json['record_id'],again.json
    assert next(i for i in request(h,'GET','/api/data/inventory').json['items'] if i['id']==lot)['quantity']==100
    assert request(h,'POST','/api/meal-records/'+saved.json['record_id']+'/feedback',{'taste':'good'}).status_code==200
    proof=delete_proof(h,'meal',saved.json['record_id'])
    deleted=request(h,'POST','/api/private-data/delete',proof)
    assert deleted.status_code==200,deleted.json
    # Deleting a meal never silently adds stock; restoration needs explicit consent.
    assert next(i for i in request(h,'GET','/api/data/inventory').json['items'] if i['id']==lot)['quantity']==100
    offers=request(h,'GET','/api/inventory/restoration-offers')
    assert offers.status_code==200,offers.json
    offer=next(o for o in offers.json['offers'] if o['cooking_session_id']==sid)
    choices=[{'event_id':line['event_id'],'item_id':line['item_id']} for line in offer['items']]
    restore='/api/inventory/restoration-offers/'+sid
    payload={'action':'restore','confirmed':True,'items':choices}
    assert request(h,'POST',restore,{**payload,'confirmed':False}).status_code==400
    restored=request(h,'POST',restore,payload);assert restored.status_code==200,restored.json
    assert request(h,'POST',restore,payload).status_code==409
    assert next(i for i in request(h,'GET','/api/data/inventory').json['items'] if i['id']==lot)['quantity']==200

def test_catalog_outside_meal_save_retry_delete_and_foreign_member(workflow):
    h=workflow
    body={'request_id':str(uuid4()),'meal_date':'2026-01-13','meal_slot':'dinner',
          'participant_ids':[h.owner.member],'menu_name':'Synthetic catalog meal','input_method':'text'}
    path='/api/external-meals/catalog/records'
    first=request(h,'POST',path,body);assert first.status_code==201,first.json
    assert request(h,'POST',path,body).status_code==200
    assert request(h,'POST',path,{**body,'menu_name':'Conflicting meal'}).status_code==409
    assert request(h,'POST',path,{**body,'request_id':str(uuid4()),'participant_ids':[h.foreign.member]}).status_code==403
    proof=delete_proof(h,'meal',first.json['record_id'],member=h.owner.member)
    deleted=request(h,'POST','/api/private-data/delete',proof);assert deleted.status_code==200,deleted.json
    assert request(h,'POST',path,body).status_code in (409,410)


def test_consent_withdrawal_and_inventory_storage_choices_persist(workflow):
    h=workflow;lot,_=add_stock(h,30)
    for scope in ('voice_reminders','report_ai'):
        path=f'/api/households/{h.owner.id}/members/{h.owner.member}'
        for granted in (True,False):
            response=request(h,'PATCH',path,{'feature_consents':{scope:granted}})
            assert response.status_code==200 and response.json['feature_consents'][scope]['granted']==granted,response.json
    for granted in (True,False):
        response=request(h,'PUT','/api/account/dialogue-consent',{'granted':granted})
        assert response.status_code==200,response.json
    for choice in ('long_term','regular',None):
        response=request(h,'PUT','/api/data/inventory/items/'+lot+'/storage-class',{'storage_class':choice})
        assert response.status_code==200,response.json
    assert request(h,'PUT','/api/data/inventory/items/'+lot+'/storage-class',{'storage_class':'regular'},h.foreign).status_code==403
    assert next(i for i in request(h,'GET','/api/data/inventory').json['items'] if i['id']==lot)['quantity']==30


def test_late_member_delete_failure_rolls_back_rows_and_blocked_keys(workflow):
    import psycopg
    from psycopg import sql
    h=workflow;family=h.new_account('rollback')
    body=meal_input(h,day='2026-01-20');body['member_id']=family.member
    saved=request(h,'POST','/api/meal-records',body,family);assert saved.status_code==201
    mid=saved.json['record_id'];proof=delete_proof(h,'member',family.member,family=family)
    with psycopg.connect(h.dsn) as admin:
        before=admin.execute('SELECT settings FROM kini_private.accounts WHERE id=%s',(family.id,)).fetchone()[0]
        admin.execute("CREATE FUNCTION kini_private.qa_perf_reject_delete() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'synthetic late failure' USING ERRCODE='23514'; END $$")
        admin.execute(sql.SQL('CREATE TRIGGER qa_perf_reject_delete BEFORE DELETE ON kini_private.members FOR EACH ROW WHEN (OLD.id={}) EXECUTE FUNCTION kini_private.qa_perf_reject_delete()').format(sql.Literal(family.member)))
    try:
        failed=request(h,'POST','/api/private-data/delete',proof,family)
        assert failed.status_code==503,failed.json
        assert request(h,'GET','/api/meal-records/'+mid,family=family).status_code==200
        with psycopg.connect(h.dsn) as admin:
            assert admin.execute('SELECT settings FROM kini_private.accounts WHERE id=%s',(family.id,)).fetchone()[0]==before
    finally:
        with psycopg.connect(h.dsn) as admin:
            admin.execute('DROP TRIGGER qa_perf_reject_delete ON kini_private.members')
            admin.execute('DROP FUNCTION kini_private.qa_perf_reject_delete()')
    assert request(h,'POST','/api/private-data/delete',proof,family).status_code==200
    retry=request(h,'POST','/api/private-data/delete',proof,family)
    assert retry.status_code==200 and retry.json['replayed'] is True
    assert request(h,'GET','/api/meal-records/'+mid,family=family).status_code in (403,404)


def test_scoped_erase_detects_a_delete_policy_hiding_selected_rows(workflow):
    import psycopg
    from psycopg import sql
    from app.services.lg_kini_repository import Repository
    from app.services import private_deletion as deletion
    h=workflow;family=h.new_account('masked')
    body={'request_id':str(uuid4()),'meal_date':'2026-01-21','participant_ids':[family.member],
          'menu_name':'Synthetic masked outside meal','input_method':'text'}
    response=request(h,'POST','/api/external-meals/catalog/records',body,family)
    assert response.status_code==201;mid=response.json['record_id']
    with psycopg.connect(h.dsn) as admin:
        admin.execute(sql.SQL('CREATE POLICY qa_perf_mask_delete ON kini_private.external_meals AS RESTRICTIVE FOR DELETE TO kini_app USING (id<>{}::uuid)').format(sql.Literal(mid)))
    try:
        with closing(h.connect()) as db:
            db.set_lg_scope(account_id=family.id)
            with pytest.raises(deletion.DeletionError) as error:
                with db:deletion.erase(Repository(db,family.id),'external_meals','account_id=? AND id=?',(family.id,mid))
            assert error.value.status==503
        assert request(h,'GET','/api/meal-records/'+mid,family=family).status_code==200
    finally:
        with psycopg.connect(h.dsn) as admin:admin.execute('DROP POLICY qa_perf_mask_delete ON kini_private.external_meals')


def test_member_delete_batches_many_meals_and_preserves_shared_outside_participant(workflow):
    import psycopg
    h=workflow;family=h.new_account('many')
    other=request(h,'POST',f'/api/households/{family.id}/members',{'name':'Synthetic survivor','age':35,'allergies':[]},family)
    assert other.status_code==201;survivor=other.json['id'];keys=[]
    for day in range(1,4):
        for slot in ('breakfast','lunch','dinner'):
            body=meal_input(h,day=f'2026-02-{day:02d}',slot=slot);body['member_id']=family.member
            assert request(h,'POST','/api/meal-records',body,family).status_code==201
            keys.append(body['request_key'])
    outside={'request_id':str(uuid4()),'meal_date':'2026-02-04','participant_ids':[family.member,survivor],
             'menu_name':'Synthetic shared outside','input_method':'text'}
    assert request(h,'POST','/api/external-meals/catalog/records',outside,family).status_code==201
    proof=delete_proof(h,'member',family.member,family=family)
    result=request(h,'POST','/api/private-data/delete',proof,family);assert result.status_code==200,result.json
    with psycopg.connect(h.dsn) as admin:
        assert admin.execute('SELECT count(*) FROM kini_private.meals WHERE account_id=%s AND member_id=%s',(family.id,family.member)).fetchone()[0]==0
        assert admin.execute('SELECT member_id FROM kini_private.external_meal_members WHERE account_id=%s AND meal_id=%s',(family.id,outside['request_id'])).fetchall()==[(survivor,)]
        settings=admin.execute('SELECT settings FROM kini_private.accounts WHERE id=%s',(family.id,)).fetchone()[0]
        assert set(keys+[outside['request_id']])<=set(settings['private_deletion_v1']['requests'])
    assert request(h,'GET','/api/meal-records/'+outside['request_id'],family=family).status_code==200
    assert request(h,'POST','/api/external-meals/catalog/records',outside,family).status_code==409
