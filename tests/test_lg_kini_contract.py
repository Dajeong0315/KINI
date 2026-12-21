"""Revised DB contract tests use only isolated in-memory synthetic rows."""
import json
import sqlite3
from datetime import date, timedelta
from uuid import UUID,uuid4

import pytest
from flask import Flask

from app.services.lg_kini_repository import Repository, nutrients, weekly_memory
from app.services.lg_kini_recommendations import recommend, stock_for, reference, fiber_from_ingredients
from app.services.lg_kini_api import api, Conditions
from app.services.recommendation_refinement import refine, pending_base

ACCOUNT=str(uuid4()); OTHER=str(uuid4()); PERSON=str(uuid4()); RELEASE=str(uuid4())


def test_inventory_photos_use_only_owned_current_same_slot_crops(http, db, monkeypatch):
    from app.services import fridge_photos as photos
    client, headers = http
    url = '/api/fridges/inventory-photos'
    db.execute('CREATE TABLE kini_private.fridges(id TEXT,account_id TEXT,latest_objects TEXT)')
    for field in ('fridge_id','loc_x','loc_y'):
        db.execute(f'ALTER TABLE kini_private.inventory_items ADD COLUMN {field} TEXT')
    crop = dict(name='콩', ingredient_id='ingredient:bean', loc='L,2', unknown=False,
                change='added', path='F000001/c1/obj_1.jpg')
    frame = dict(capture_id='c1', bucket='fridge-photos', objects=[
        {**crop, 'unknown':True, 'path':'F000001/c1/obj_2.jpg'},
        {**crop, 'path':'F000002/c1/obj_3.jpg'}, {**crop, 'path':'F000001/old/obj_4.jpg'},
        {**crop, 'change':'removed', 'path':'F000001/c1/obj_5.jpg'}, crop,
        {**crop, 'name':'두유', 'ingredient_id':None, 'change':'kept', 'path':'F000001/c1/obj_6.jpg'}])
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?)', ('F000001',ACCOUNT,json.dumps(frame)))
    for n in range(1,9):
        db.execute('''INSERT INTO kini_private.inventory_items
            (id,account_id,fridge_id,ingredient_id,name,loc_x,loc_y,quantity,unit)
            VALUES (?,?,?,?,?,?,?,?,?)''', (f'I{n:06}', OTHER if n==3 else ACCOUNT,
            'F000002' if n==4 else 'F000001', None if n==8 else 'other' if n==5 else 'ingredient:bean',
            '두유' if n==8 else '콩', 'R' if n==6 else 'L', 2, 0 if n==7 else 1, '개'))
    ids = ','.join(f'I{n:06}' for n in range(1,9))
    # Two lots of the same food and slot, received in different captures.
    for n in range(1,9):
        lines = [{'inventory_item_id':f'I{n:06}', 'capture_id':'older' if n == 1 else 'c1'}]
        db.execute("INSERT INTO kini_private.inventory_events(account_id,source,event_type,status,items) "
                   "VALUES (?,'vision','stock_in','applied',?)", (ACCOUNT, json.dumps(lines)))
    db.execute("INSERT INTO kini_private.inventory_events(account_id,source,event_type,status,items) "
               "VALUES (?,'vision','stock_in','applied',?)",
               (OTHER, json.dumps([{'inventory_item_id':'I000001','capture_id':'c1'}])))
    assert client.get(url+'?items='+ids).status_code == 401
    for query in ('','?items=bad','?items=I000001&path=other','?items='+','.join(['I000001']*11)):
        assert client.get(url+query, headers=headers).status_code == 400
    calls = []
    def sign(paths):
        calls.append(paths)
        return {path: 'signed'+str(i) for i,path in enumerate(paths)}
    monkeypatch.setattr(photos,'sign_crops',sign)
    result = client.get(url+'?items='+ids,headers=headers)
    assert result.headers['Cache-Control']=='no-store'
    assert result.json == {'photos':{'I000002':'signed0','I000008':'signed1'}}
    assert calls == [[crop['path'],'F000001/c1/obj_6.jpg']]
    assert client.get(url+'?items=I000001',headers=headers).json == {'photos':{}}
    db.execute('UPDATE kini_private.fridges SET latest_objects=NULL')
    assert client.get(url+'?items='+ids,headers=headers).json == {'photos':{}}
    assert len(calls)==1


def test_unknown_fridge_name_prompt_requires_explicit_boolean_from_vision(http, db):
    client, headers = http
    url = '/api/fridges/unknown-objects'
    db.execute('CREATE TABLE kini_private.fridges(id TEXT, account_id TEXT, latest_objects TEXT)')
    frame = {'capture_id': 'c1', 'new_unknown_count': 1, 'objects': [
        {'object_id': 'legacy', 'name': 'Unknown', 'change': 'added'},
        {'object_id': 'no-flag', 'unknown': True, 'is_new': True},
        {'object_id': 'string', 'unknown': True, 'needs_name': 'true'},
        {'object_id': 'number', 'unknown': True, 'needs_name': 1},
        {'object_id': 'known', 'unknown': False, 'name': '콩', 'is_new': True, 'needs_name': False},
        {'object_id': 'gone', 'unknown': True, 'change': 'removed', 'needs_name': True},
        {'object_id': 'fresh', 'unknown': True, 'track_id': 7, 'is_new': True, 'needs_name': True},
    ]}
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?)', ('F000001', ACCOUNT, json.dumps(frame)))
    result = client.get(url, headers=headers).json
    assert len(result['objects']) == 5
    assert [result['needs_name'][k] for k in result['objects']] == [False, False, False, False, True]
    assert result['new_unknown_count'] == 1

    # The same track has a new capture key. A stale total must not trigger the prompt.
    frame.update(capture_id='c2', objects=[
        {'object_id': 'moved', 'unknown': True, 'change': 'moved', 'track_id': 7,
         'is_new': False, 'needs_name': False}])
    db.execute('UPDATE kini_private.fridges SET latest_objects=?', (json.dumps(frame),))
    moved = client.get(url, headers=headers).json
    assert moved['needs_name'] == {moved['objects'][0]: False}
    assert moved['new_unknown_count'] == 0


@pytest.mark.parametrize(('label', 'matched_id'), [
    ('콩', 'ingredient:bean'), ('우리집 순대, 매운맛', None), ('콩 (화장품)', None),
])
def test_unknown_fridge_objects_scoped_photo_and_single_registration(http, db, monkeypatch, label, matched_id):
    from app.services import fridge_photos
    from app.services.private_nonces import nonce_storage
    client, headers = http
    url = '/api/fridges/unknown-objects'
    db.execute('CREATE TABLE kini_private.fridges(id TEXT, account_id TEXT, latest_objects TEXT)')
    for field in ('fridge_id','loc_x','loc_y'):
        db.execute(f'ALTER TABLE kini_private.inventory_items ADD COLUMN {field} TEXT')
    frame = {'capture_id':'capture-1','bucket':'fridge-photos', 'captured_at':'2026-12-15T00:00:00Z',
             'objects':[{'unknown':True, 'name':None, 'object_id':'a', 'path':'F000001/capture-1/obj_0.jpg'},
                        {'unknown':False, 'name':'콩', 'object_id':'b'},
                        {'name':'Unknown', 'object_id':'c','path':'F000002/capture-1/obj_2.jpg'},
                        {'name':'unknown', 'change':'removed', 'object_id':'d'}]}
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?)', ('F000002', OTHER, json.dumps(frame)))
    assert client.get(url).status_code == 401
    assert client.get(url, headers=headers).json['objects'] == []
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?)', ('F000001', ACCOUNT, json.dumps(frame)))
    signed = []
    monkeypatch.setattr(fridge_photos, 'sign_photo', lambda path: signed.append(path) or 'signed')
    result = client.get(url,headers=headers)
    assert result.headers['Cache-Control'] == 'no-store'
    first, second = result.json['objects']
    assert result.json['needs_name'] == {first: False, second: False}
    assert result.json['new_unknown_count'] == 0
    assert not signed
    assert client.get(url+'?photo='+first,headers=headers).json == {'url':'signed'}
    assert client.get(url+'?photo='+second,headers=headers).status_code == 503
    assert client.get(url+'?photo='+str(uuid4()),headers=headers).status_code == 409
    assert signed == ['F000001/capture-1/obj_0.jpg']
    body = {'object_id':first, 'name':' '+label+' ', 'count':3}
    for changes in ({'count':0},{'count':True},{'count':1.5},{'name':'unknown'},{'name':'  '},
                    {'name':'가'*151},{'name':'악성\x00입력'},{'path':'bad'}):
        assert client.post(url,headers=headers,json={**body,**changes}).status_code == 400
    execute = db.execute
    def journal(sql, params=()):
        if 'apply_inventory_event(' not in sql:
            return execute(sql, params)
        owner, key, digest, _, lot, ingredient, unit, after, delta = params
        assert (owner,key,ingredient,unit,after,delta) == (ACCOUNT,first,matched_id,'개',3,3)
        execute("UPDATE kini_private.inventory_items SET quantity=3 WHERE id=?", (lot,))
        execute("INSERT INTO kini_private.inventory_events(id,account_id,request_key,status,event_type,items) "
                "VALUES (?,?,?,'applied','stock_in',?)",
                ('E000001', owner, nonce_storage(key), json.dumps([{'inventory_item_id':lot}])))
        return execute("SELECT 'E000001' AS event_id")
    monkeypatch.setattr(db, 'execute', journal)
    saved = client.post(url,headers=headers,json=body)
    assert saved.status_code == 200 and saved.json['status'] == 'applied'
    saved_item = next(i for i in client.get('/api/data/inventory', headers=headers).json['items']
                      if i['id'] == saved.json['inventory_item_id'])
    assert (saved_item['name'], saved_item['ingredient_id'], saved_item['quantity'], saved_item['unit']) == (label, matched_id, 3, '개')
    assert saved_item['has_nutrition'] is bool(matched_id)
    if not matched_id:
        assert db.execute('SELECT id FROM public.ingredients WHERE name=?', (label,)).fetchone() is None
    assert db.execute('SELECT fridge_id FROM kini_private.inventory_items WHERE id=?',
                      (saved.json['inventory_item_id'],)).fetchone()[0] == 'F000001'
    assert client.get(url,headers=headers).json['objects'] == [second]
    assert client.post(url,headers=headers,json=body).status_code == 409
    lot = saved.json['inventory_item_id']
    db.execute("INSERT INTO kini_private.inventory_items(id,account_id,fridge_id,ingredient_id,name,quantity,unit) "
               "VALUES ('I000055',?,'F000001','ingredient:bean','콩',2,'개')", (ACCOUNT,))
    monkeypatch.setattr(fridge_photos,'sign_crops',lambda paths:{p:'signed:'+p for p in paths})
    thumbnails = '/api/fridges/inventory-photos?items=I000055,' + lot
    # An old manual registration retains its catalog image even if its raw frame still exists.
    assert client.get(thumbnails,headers=headers).json['photos'] == {}
    db.execute('UPDATE kini_private.fridges SET latest_objects=NULL WHERE account_id=?',(ACCOUNT,))
    assert client.post(url,headers=headers,json={**body,'object_id':second}).status_code == 409


def test_unknown_fridge_shared_queue_survives_capture_and_is_consumed_once(http, db, monkeypatch):
    from app.services import fridge_photos as photos
    client, headers = http
    url = '/api/fridges/unknown-objects'
    db.execute("CREATE TABLE kini_private.fridges(id TEXT, account_id TEXT, latest_objects TEXT, pending_objects TEXT DEFAULT '{}')")
    for field in ('fridge_id','loc_x','loc_y'):
        db.execute(f'ALTER TABLE kini_private.inventory_items ADD COLUMN {field} TEXT')
    frame = {'capture_id':'c1','captured_at':'2026-12-15T10:00:00Z','objects':[
        {'unknown':True, 'object_id':i, 'needs_name':True, 'image':'data:image/jpeg;base64,/9j/dGVzdP/Z'} for i in range(3)]}
    db.execute('INSERT INTO kini_private.fridges(id,account_id,latest_objects) VALUES (?,?,?)',
               ('F000001', ACCOUNT, json.dumps(frame)))
    db.execute('INSERT INTO kini_private.fridges(id,account_id,latest_objects) VALUES (?,?,?)',
               ('F000002', OTHER, json.dumps(frame)))
    def listing():
        return client.get(url,headers=headers).json
    def post(key, **fields):
        return client.post(url, headers=headers,json={'object_id':key,**fields})
    a, b, c = listing()['objects']
    assert listing()['new_unknown_count'] == 3
    assert post(a,action='defer').status_code == 503
    monkeypatch.setattr(photos,'shared_queue',lambda repo: True)
    monkeypatch.setattr(photos,'storage_config',lambda: ('https://synthetic.supabase.co',{}))
    uploaded, deleted = [], []
    def upload(target, **kw):
        assert kw['data'].startswith(b'\xff\xd8\xff')
        uploaded.append(target)
        return type('Response', (), {'status_code':200})()
    monkeypatch.setattr(photos.requests, 'post', upload)
    monkeypatch.setattr(photos.requests, 'delete', lambda *args,**kw: deleted.extend(kw['json']['prefixes']) or
                        type('Response', (), {'status_code':200})())
    monkeypatch.setattr(photos, 'sign_photo',lambda path:'signed' if uploaded[0].endswith(path) else None)
    for key in (a,a,b):
        assert post(key,action='defer').status_code == 200
    assert len(uploaded)==2
    assert listing()['needs_name'] == {a: False, b: False, c: True}
    assert listing()['new_unknown_count'] == 1
    assert post(c,action='dismiss').status_code == 200
    assert c not in listing()['objects']
    assert listing()['new_unknown_count'] == 0
    assert not deleted
    assert db.execute('SELECT pending_objects FROM kini_private.fridges WHERE account_id=?',(OTHER,)).fetchone()[0]=='{}'
    db.execute('UPDATE kini_private.fridges SET latest_objects=NULL WHERE account_id=?',(ACCOUNT,))
    assert set(listing()['deferred']) == {a,b}
    assert listing()['captured_at'][a] == frame['captured_at']
    assert client.get(url+'?photo='+a,headers=headers).json == {'url':'signed'}
    assert post(b,action='dismiss').status_code == 200
    assert post(b,action='dismiss').status_code == 409
    assert post(b,name='콩',quantity=1,unit='개').status_code == 409
    assert len(deleted)==1 and uploaded[1].endswith(deleted[0])
    for value, unit in [(0,'g'),(True,'개'),(1001,'kg'),(-1,'팩'),(1,'bad')]:
        assert post(a,name='콩',quantity=value,unit=unit).status_code == 400
    execute = db.execute
    def journal(sql, params=()):
        if 'apply_inventory_event(' not in sql:
            return execute(sql,params)
        assert params[6]=='kg' and float(params[7])==0.75
        execute("UPDATE kini_private.inventory_items SET quantity=0.75 WHERE id=?", (params[4],))
        execute("INSERT INTO kini_private.inventory_events(account_id,request_key,status) VALUES (?,?,'applied')",
                (ACCOUNT,params[1]))
        return execute("SELECT 'E000001' AS event_id")
    monkeypatch.setattr(db,'execute',journal)
    lot = post(a,name='집에서 만든 콩자반',quantity=0.75,unit='kg').json['inventory_item_id']
    assert post(a,name='집에서 만든 콩자반',quantity=0.75,unit='kg').status_code == 409
    assert listing()['objects']==[] and len(deleted)==1 and len(uploaded)==2
    assert client.get(url+'?photo='+a,headers=headers).status_code == 409
    monkeypatch.setattr(photos,'sign_crops',lambda paths:{p:'signed:'+p for p in paths})
    thumbnails = '/api/fridges/inventory-photos?items=' + lot
    first = client.get(thumbnails,headers=headers).json['photos'][lot]
    assert uploaded[0].endswith(first.removeprefix('signed:'))
    # The same ingredient in a subsequent capture gets its own durable copy.
    frame['capture_id'] = 'c2'
    db.execute('UPDATE kini_private.fridges SET latest_objects=? WHERE account_id=?',(json.dumps(frame),ACCOUNT))
    new_key = listing()['objects'][0]
    second = post(new_key,name='집에서 만든 콩자반',quantity=0.75,unit='kg').json['inventory_item_id']
    assert second != lot
    stocks = db.execute("SELECT id,quantity FROM kini_private.inventory_items WHERE id IN (?,?)",(lot,second))
    assert {r['id']:r['quantity'] for r in stocks} == {lot:0.75, second:0.75}
    assert len(uploaded)==3 and len(deleted)==1
    db.execute('UPDATE kini_private.fridges SET latest_objects=NULL WHERE account_id=?',(ACCOUNT,))
    thumbnails += ',' + second
    both = client.get(thumbnails,headers=headers).json['photos']
    assert set(both)=={lot,second} and both[lot]==first
    assert uploaded[2].endswith(both[second].removeprefix('signed:'))
    db.execute("UPDATE kini_private.inventory_items SET quantity=0 WHERE id=?", (lot,))
    assert client.get(thumbnails,headers=headers).json['photos']=={second:both[second]}
    frame['capture_id'] = 'c3'
    db.execute('UPDATE kini_private.fridges SET latest_objects=? WHERE account_id=?',(json.dumps(frame),ACCOUNT))
    third, fourth, _ = listing()['objects']
    assert post(third,name='콩',quantity=0.75,unit='kg').status_code == 200
    assert len(deleted)==2 and uploaded[0].endswith(deleted[1])
    assert client.get(thumbnails,headers=headers).json['photos']=={second:both[second]}
    def unavailable():
        raise photos.PhotoUnavailable()
    monkeypatch.setattr(photos,'storage_config',unavailable)
    assert post(fourth,name='콩',quantity=0.75,unit='kg').status_code == 200
    assert fourth not in listing()['objects']


def test_unknown_fridge_inline_crop_is_private_and_validated(http, db, monkeypatch):
    import base64
    from app.services import fridge_photos
    client, headers = http
    url = '/api/fridges/unknown-objects'
    db.execute('CREATE TABLE kini_private.fridges(id TEXT, account_id TEXT, latest_objects TEXT)')
    monkeypatch.setattr(fridge_photos, 'sign_photo', lambda _: pytest.fail('unexpected Storage call'))
    jpeg = 'data:image/jpeg;base64,' + base64.b64encode(b'\xff\xd8\xfftest\xff\xd9').decode()
    crop = {'unknown': True, 'name': None, 'object_id': 'obj-1', 'image': jpeg, 'change': 'added'}
    frame = {'capture_id': 'capture-1', 'objects': [crop]}
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?)', ('F000001', ACCOUNT, json.dumps(frame)))
    listing = client.get(url, headers=headers)
    assert jpeg not in listing.text
    key, = listing.json['objects']
    photo = url + '?photo=' + key
    assert client.get(photo).status_code == 401
    result = client.get(photo, headers=headers)
    assert result.headers['Cache-Control'] == 'no-store'
    assert result.json == {'url': jpeg}
    for value in ['https://other.invalid/', 'data:image/svg+xml;base64,AAAA',
                  'data:image/jpeg;base64,AAAA', jpeg + '!', None]:
        crop['image'] = value
        db.execute('UPDATE kini_private.fridges SET latest_objects=?', (json.dumps(frame),))
        assert client.get(photo, headers=headers).status_code == 503
    monkeypatch.setattr(fridge_photos, 'MAX_CROP_BYTES', 5)
    crop['image'] = jpeg
    db.execute('UPDATE kini_private.fridges SET latest_objects=?', (json.dumps(frame),))
    assert client.get(photo, headers=headers).status_code == 503


def test_fridge_photos_are_scoped_and_never_cache_links(http, db, monkeypatch):
    from app.services import fridge_photos
    fridge, other_fridge = str(uuid4()), str(uuid4())
    db.execute('CREATE TABLE kini_private.fridges(id TEXT, account_id TEXT, latest_photo TEXT)')
    photo = lambda fid: json.dumps({'bucket':'fridge-photos', 'path':f'{fid}/capture-1.jpg',
        'capture_id':'capture-1', 'captured_at':'2026-12-10T07:30:00+00:00'})
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?)', (fridge, ACCOUNT, photo(fridge)))
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?)', (other_fridge, OTHER, photo(other_fridge)))
    signed = []
    monkeypatch.setattr(fridge_photos, 'sign_photo', lambda path: signed.append(path) or 'https://synthetic.invalid/signed')
    client, headers = http
    path = '/api/fridges/latest-photos'
    assert client.get(path).status_code == 401
    assert client.get(path + '?household_id=' + OTHER, headers=headers).status_code == 403
    assert client.get(path + '?path=other/photo.jpg', headers=headers).status_code == 400
    assert signed == []
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.json['photos'][0]['fridge_id'] == fridge
    assert response.json['photos'][0]['expires_in'] == 120
    assert signed == [f'{fridge}/capture-1.jpg']
    db.execute('UPDATE kini_private.fridges SET latest_photo=NULL WHERE account_id=?', (ACCOUNT,))
    assert client.get(path, headers=headers).json == {'photos':[]}
    db.execute('UPDATE kini_private.fridges SET latest_photo=? WHERE account_id=?', (photo(other_fridge), ACCOUNT))
    assert client.get(path, headers=headers).status_code == 503
    assert len(signed) == 1


def test_member_feature_consents_are_saved_and_checked_for_that_member(http, db, monkeypatch):
    from app.services.feature_consents import decision
    client, headers = http
    sibling, foreign = str(uuid4()), str(uuid4())
    for member, account in ((sibling, ACCOUNT), (foreign, OTHER)):
        db.execute('INSERT INTO kini_private.members(id,account_id,name,age) VALUES (?,?,?,?)',
                   (member, account, '합성 구성원', 27))
    db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?', (json.dumps({
        'feature_consents': {'report_ai': decision('report_ai', True), 'voice_reminders': decision('voice_reminders', True)},
    }), ACCOUNT))
    repo = Repository(db, ACCOUNT)
    assert not repo.member_feature_consent(PERSON, 'voice_reminders')
    member_path = f'/api/households/{ACCOUNT}/members/{PERSON}'
    assert client.patch(member_path, headers=headers, json={'feature_consents': {'report_ai': 'true'}}).status_code == 400
    assert client.patch(f'/api/households/{ACCOUNT}/members/{foreign}', headers=headers,
                        json={'feature_consents': {'report_ai': True}}).status_code == 403
    saved = client.patch(member_path, headers=headers, json={'feature_consents': {'report_ai': True, 'voice_reminders': True}})
    assert saved.status_code == 200 and saved.headers['Cache-Control'] == 'no-store'
    assert all(value['granted'] for value in saved.json['feature_consents'].values())
    assert repo.member_feature_consent(PERSON, 'report_ai') and not repo.member_feature_consent(sibling, 'report_ai')
    assert client.patch(member_path, headers=headers, json={'feature_consents': {'voice_reminders': False}}).status_code == 200
    household = client.get(f'/api/households/{ACCOUNT}', headers=headers).json
    people = {person['id']: person for person in household['members']}
    assert people[PERSON]['feature_consents']['report_ai']['granted']
    assert not people[PERSON]['feature_consents']['voice_reminders']['granted']
    assert not any(value['granted'] for value in people[sibling]['feature_consents'].values())
    assert 'feature_consents' not in repo.members([PERSON])[0]
    monkeypatch.setenv('KINI_PERIOD_REPORTS_ENABLED', '1')
    report = client.post('/api/reports/period/weekly', headers=headers,
                         json={'member_id': sibling, 'report_ai_consent': True})
    assert report.status_code == 403 and report.json['code'] == 'report_consent_required'
    from app.services import meal_reminder_voice_api
    claims = []
    monkeypatch.setattr(meal_reminder_voice_api, 'config', lambda: {})
    monkeypatch.setattr(meal_reminder_voice_api.voice, 'claim', lambda repo, config, data: claims.append(data['member_id']))
    voice_path = '/api/meal-reminders/voice/claim'
    voice_body = {'member_id': PERSON, 'meal_date': '2026-12-14', 'meal_slot': 'lunch',
                  'attempt': 1, 'device_ready': True}
    voice = client.post(voice_path, headers=headers, json=voice_body)
    assert voice.status_code == 403 and voice.json['code'] == 'voice_consent_required'
    assert not claims
    assert client.patch(member_path, headers=headers, json={'feature_consents': {'voice_reminders': True}}).status_code == 200
    assert client.post(voice_path, headers=headers, json={**voice_body, 'member_id': sibling}).status_code == 403
    assert client.post(voice_path, headers=headers, json=voice_body).status_code == 200
    assert claims == [PERSON]


class Database:
    """SQLite SQL syntax shim, not a replacement for live PostgreSQL checks."""
    def __init__(self):
        self.connection=sqlite3.connect(':memory:'); self.connection.row_factory=sqlite3.Row
        # Model the real UUID DEFAULT used by inventory INSERT ... RETURNING.
        self.connection.create_function("gen_random_uuid", 0, lambda: str(uuid4()))
        self.connection.create_function("to_regclass", 1, lambda table: None)
        self.connection.create_function("hashtextextended", 2, lambda *args: 0)
        self.connection.create_function("pg_advisory_xact_lock", 1, lambda value: None)
        for schema in ('kini_private','public','sources'):
            self.connection.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
    def execute(self,sql,params=()):
        # Preserve old six-field fixtures while modelling the deployed image
        # metadata column used by projected inventory/search queries.
        sql = sql.replace('INSERT INTO public.ingredients VALUES',
            'INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES')
        sql = sql.replace("(settings-'external_dialogue_consent') || ?::jsonb",
                          "json_patch(json_remove(settings,'$.external_dialogue_consent'),?)")
        return self.connection.execute(sql.replace('::jsonb','').replace(' FOR UPDATE',''),tuple(str(p) if isinstance(p,UUID) else p for p in params))
    def set_lg_scope(self, *, account_id=None, login_name=None):
        self.scope = (account_id, login_name)
    def __enter__(self): return self
    def __exit__(self,*args): return self.connection.__exit__(*args)
    def close(self): pass  # fixture owns the memory database across HTTP calls


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    # Existing fixtures explicitly model the legacy catalog.
    monkeypatch.setenv('KINI_RECIPE_SOURCE','mfds_recipe')
    monkeypatch.setenv('KINI_SESSION_SECRET','synthetic-test-secret-at-least-32-characters')
    db=Database()
    db.connection.executescript('''
      CREATE TABLE kini_private.accounts(id TEXT PRIMARY KEY,login_name TEXT,password_hash TEXT,household_name TEXT,
        settings TEXT DEFAULT '{}',active BOOLEAN DEFAULT TRUE,auth_version INTEGER DEFAULT 1,updated_at TEXT);
      CREATE TABLE kini_private.members(id TEXT PRIMARY KEY DEFAULT ('M-'||lower(hex(randomblob(8)))),account_id TEXT,name TEXT,age INTEGER,profile TEXT DEFAULT '{}',
        allergy_status TEXT DEFAULT 'none',allergies TEXT DEFAULT '[]',preferences TEXT DEFAULT '{}',nutrition_targets TEXT DEFAULT '{}',
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
      CREATE TABLE kini_private.inventory_items(id TEXT PRIMARY KEY DEFAULT (gen_random_uuid()),account_id TEXT,ingredient_id TEXT,name TEXT,quantity REAL,
        unit TEXT,weight_info TEXT,received_at TEXT,expires_on TEXT,updated_at TEXT);
      CREATE TABLE kini_private.meals(id TEXT PRIMARY KEY DEFAULT ('ME-'||lower(hex(randomblob(8)))),account_id TEXT,member_id TEXT,meal_date TEXT,meal_slot TEXT,
        status TEXT,items TEXT,feedback TEXT DEFAULT '{}',save_request_key TEXT,payload_hash TEXT,revision INTEGER DEFAULT 1,
        confirmed_at TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(account_id,member_id,meal_date,meal_slot),UNIQUE(account_id,save_request_key,member_id));
      CREATE TABLE kini_private.recommendations(id TEXT PRIMARY KEY,account_id TEXT,request_key TEXT,participant_ids TEXT,
        conditions TEXT,candidates TEXT,status TEXT,completed_at TEXT,selected_candidate_id TEXT);
      CREATE TABLE kini_private.cooking_sessions(id TEXT PRIMARY KEY,account_id TEXT,recommendation_id TEXT,recipe_ref TEXT,
        menu_name TEXT,planned_servings REAL,ingredients TEXT,status TEXT DEFAULT 'active',revision INTEGER DEFAULT 1,
        current_step INTEGER DEFAULT 1,started_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP,completed_at TEXT);
      CREATE TABLE kini_private.inventory_events(id TEXT PRIMARY KEY DEFAULT (gen_random_uuid()),account_id TEXT,request_key TEXT,payload_hash TEXT,event_type TEXT,
        source TEXT,status TEXT,items TEXT,cooking_session_id TEXT,applied_at TEXT,UNIQUE(account_id,request_key));
      CREATE TABLE public.ingredients(id TEXT PRIMARY KEY,name TEXT,category TEXT,nutrition TEXT,details TEXT,storage_type TEXT,image_url TEXT);
      CREATE TABLE public.recipes(id TEXT PRIMARY KEY,release_id TEXT,external_id TEXT,name TEXT,category TEXT,
        nutrition TEXT,ingredients TEXT,cooking TEXT,servings REAL,estimated_cook_time_minutes INTEGER,
        cooking_steps TEXT,ingredients_text TEXT,image_url TEXT);
      CREATE TABLE sources.active_data_releases(source_code TEXT,release_id TEXT,cache_version INTEGER,release_status TEXT);
      CREATE TABLE sources.registry(code TEXT,rights_status TEXT);
      CREATE TABLE sources.releases(id TEXT,source_code TEXT,status TEXT);
    ''')
    from werkzeug.security import generate_password_hash
    db.execute('INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (?,?,?,?)',
        (ACCOUNT,'synthetic',generate_password_hash('synthetic-password'),'Synthetic household'))
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age,nutrition_targets) VALUES (?,?,?,?,?)',
        (PERSON,ACCOUNT,'Synthetic profile',30,json.dumps({'fiber_g':{'amount':25,'source_type':'configured'}})))
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',('ingredient:bean','콩','protein',json.dumps({
        '기준량':100,'기준단위':'g','열량_kcal':100,'단백질_g':10,'탄수화물_g':10,'지방_g':2,'나트륨_mg':0,'식이섬유_g':5}),
        '{}','ambient'))
    db.execute('INSERT INTO public.recipes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',('recipe:beans',RELEASE,'source-17','콩 요리','반찬',
        json.dumps({'기준량':1,'기준단위':'serving','열량_kcal':200,'단백질_g':20,'탄수화물_g':20,'지방_g':4,'나트륨_mg':50}),
        json.dumps([{'식자재ID':'ingredient:bean','이름':'콩','중량_g':200,'연결상태':'이름 일치'}]),
        json.dumps({'조리단계':[{'설명':'콩을 익힙니다.'}]}),2,20,None,'콩 200g',None))
    db.execute('INSERT INTO sources.active_data_releases VALUES (?,?,?,?)',('mfds_recipe',RELEASE,5,'published'))
    db.execute('INSERT INTO sources.registry VALUES (?,?)',('mfds_recipe','approved'))
    db.execute('INSERT INTO sources.releases VALUES (?,?,?)',(RELEASE,'mfds_recipe','published'))
    db.connection.execute('''CREATE TRIGGER kini_private.apply_test_journal AFTER UPDATE OF status ON inventory_events
        WHEN NEW.status='applied' AND OLD.status='pending' BEGIN
        UPDATE inventory_items SET quantity=json_extract(NEW.items,'$[0].after')
        WHERE id=json_extract(NEW.items,'$[0].inventory_item_id'); END''')
    db.connection.commit()
    yield db
    db.connection.close()


def request_conditions(**changes):
    return Conditions.model_validate({'household_id':ACCOUNT,'participant_ids':[PERSON],
        'meal_type':'dinner','purchase_allowed':True,**changes}).model_dump(mode='json')


def test_inventory_normalize_prefers_exact_catalog_name_over_preparation_alias(http, db):
    client, headers = http
    for ingredient_id, name in (
        ('ingredient:onion', '양파'),
        ('ingredient:onion-dried', '양파 (건조)'),
        ('ingredient:pasta', '파스타면'),
        ('ingredient:spaghetti', '스파게티'),
    ):
        db.execute('INSERT INTO public.ingredients(id,name) VALUES (?,?)', (ingredient_id, name))

    for name, expected in (
        ('양파', 'ingredient:onion'),
        ('양파 (건조)', 'ingredient:onion-dried'),
        ('파스타면', 'ingredient:pasta'),
        ('스파게티', 'ingredient:spaghetti'),
    ):
        response = client.post('/api/inventory/normalize', headers=headers,
                               json={'name': name, 'quantity': 40, 'unit': 'g'})
        assert response.status_code == 200
        assert response.json['ingredient']['ingredient_id'] == expected

    ambiguous = client.post('/api/inventory/normalize', headers=headers,
                            json={'name': '양파 (미확인)', 'quantity': 40, 'unit': 'g'})
    assert ambiguous.status_code == 200
    assert ambiguous.json['ingredient']['ingredient_id'] is None


def rules(req,result):
    result['recommendations']=result['recommendations'][:3]
    return result


def purchase_lot(db, ingredient='ingredient:bean', *, quantity=0, account=ACCOUNT, unit='g'):
    lot = str(uuid4())
    db.execute('''INSERT INTO kini_private.inventory_items
        (id,account_id,ingredient_id,name,quantity,unit,weight_info) VALUES (?,?,?,?,?,?,?)''',
        (lot, account, ingredient, '합성 재고', quantity, unit, '{"status":"unknown"}'))
    return lot


def purchase_event(db, lots, *, at='2030-01-30T12:00:00+09:00', kind='stock_out', status='applied', account=ACCOUNT):
    identifier = str(uuid4())
    db.execute('''INSERT INTO kini_private.inventory_events
        (id,account_id,request_key,event_type,status,items,applied_at) VALUES (?,?,?,?,?,?,?)''',
        (identifier, account, identifier, kind, status,
         json.dumps([{'inventory_item_id': lot, 'delta': -1} for lot in lots]), at))
    return identifier


@pytest.fixture
def purchase_catalog(db):
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated' WHERE id='ingredient:bean'")


@pytest.fixture
def purchase_today(monkeypatch, purchase_catalog):
    from app.services import purchase_suggestions
    monkeypatch.setattr(purchase_suggestions, 'kst_today', lambda: date(2030, 1, 30))


def test_purchase_lg_counts_events_once_per_ingredient_and_ranks(db, purchase_today):
    from app.services.purchase_suggestions import lg_suggestions
    bean1, bean2 = purchase_lot(db), purchase_lot(db)
    db.execute("INSERT INTO public.ingredients VALUES ('ingredient:egg','달걀','protein','{}','{}','refrigerated')")
    db.execute("UPDATE public.ingredients SET image_url='/static/images/ingredients/egg.webp' WHERE id='ingredient:egg'")
    egg = purchase_lot(db, 'ingredient:egg')
    purchase_event(db, [bean1, bean2])  # Two lots, one use; no ingredient_id in the journal.
    purchase_event(db, [bean1], kind='cooking', at='2030-01-29T12:00:00+09:00')
    purchase_event(db, [egg])
    result = lg_suggestions(Repository(db, ACCOUNT))
    assert [(item['name'], item['use_count']) for item in result['items']] == [('콩', 2), ('달걀', 1)]
    assert [item['thumbnail_url'] for item in result['items']] == [None, '/static/images/ingredient-thumbnails/egg.webp']
    assert result['automatic_ordering'] is False
    assert all(item['current_quantity_g'] == 0 and item['suggested_purchase_quantity_g'] is None for item in result['items'])
    assert result['start_date'] == '2030-01-01' and result['end_date'] == '2030-01-30'
    assert '외부 구매 연결' in result['notice']


def test_purchase_lg_suggests_only_cold_storage_ingredients(db, purchase_today):
    from app.services.purchase_suggestions import lg_suggestions
    purchase_event(db, [purchase_lot(db)])
    for name, storage_type in [('쌀', 'ambient'), ('미분류 재료', 'unknown'), ('냉동 새우', 'frozen')]:
        db.execute('INSERT INTO public.ingredients VALUES (?,?,?,?,?,?)', (name, name, '', '{}', '{}', storage_type))
        purchase_event(db, [purchase_lot(db, name)], kind='cooking')
    result = lg_suggestions(Repository(db, ACCOUNT))
    assert {item['name'] for item in result['items']} == {'콩', '냉동 새우'}


def test_purchase_lg_excludes_pending_adjustments_and_kst_window_boundaries(db, purchase_today):
    from app.services.purchase_suggestions import lg_suggestions
    lot = purchase_lot(db)
    purchase_event(db, [lot], at='2029-12-31T14:59:59+00:00')  # Before Jan 1 KST.
    purchase_event(db, [lot], at='2030-01-30T15:00:00+00:00')  # Jan 31 KST.
    for kind in ('stock_in', 'adjust', 'restore'):
        purchase_event(db, [lot], kind=kind)
    for status in ('pending', 'rejected'):
        purchase_event(db, [lot], status=status)
    assert lg_suggestions(Repository(db, ACCOUNT))['items'] == []
    purchase_event(db, [lot], at='2029-12-31T15:00:00+00:00')  # Inclusive first midnight.
    purchase_event(db, [lot], at='2030-01-30T14:59:59+00:00')
    item, = lg_suggestions(Repository(db, ACCOUNT))['items']
    assert item['use_count'] == 2 and item['last_used_at'] == '2030-01-30T23:59:59+09:00'


@pytest.mark.parametrize('quantity,unit', [(1, 'g'), (1, '개'), (None, 'g')])
def test_purchase_lg_checks_every_lot_in_original_units(db, purchase_today, quantity, unit):
    from app.services.purchase_suggestions import lg_suggestions
    depleted = purchase_lot(db)
    purchase_event(db, [depleted])
    # Even an unweighed positive count is stock, never zero grams.
    purchase_lot(db, quantity=quantity, unit=unit)
    assert lg_suggestions(Repository(db, ACCOUNT))['items'] == []


def test_purchase_lg_is_household_scoped_and_resolves_only_owned_lots(http, db, purchase_today):
    from app.services.lg_kini_api import permitted_route
    client, headers = http
    lot = purchase_lot(db)
    other = purchase_lot(db, account=OTHER, quantity=10)
    purchase_event(db, [lot])
    purchase_event(db, [other])  # A malformed cross-household reference never counts.
    purchase_event(db, [lot], account=OTHER)
    before = db.connection.total_changes
    assert client.get('/api/purchase-suggestions').status_code == 401
    result = client.get('/api/purchase-suggestions', headers=headers)
    assert result.status_code == 200 and result.json['items'][0]['use_count'] == 1
    assert db.connection.total_changes == before
    assert client.get('/api/purchase-suggestions?days=7', headers=headers).status_code == 400
    assert client.get(f'/api/purchase-suggestions?household_id={OTHER}', headers=headers).status_code == 403
    assert permitted_route('GET', '/api/purchase-suggestions')


def test_purchase_lg_tiebreaks_recent_use_and_limits_twenty(db, purchase_today):
    from app.services.purchase_suggestions import lg_suggestions
    for index in range(22):
        key = f'ingredient:purchase-{index:02}'
        db.execute('INSERT INTO public.ingredients VALUES (?,?,?,?,?,?)', (key, key, '', '{}', '{}', 'refrigerated'))
        lot = purchase_lot(db, key)
        purchase_event(db, [lot], at=f'2030-01-{index + 1:02}T12:00:00+09:00')
    result = lg_suggestions(Repository(db, ACCOUNT))['items']
    assert len(result) == 20
    assert result[0]['ingredient_id'] == 'ingredient:purchase-21'
    assert result[-1]['ingredient_id'] == 'ingredient:purchase-02'


def test_purchase_lg_confirmation_retry_does_not_duplicate_usage(http, db, purchase_catalog):
    client, headers = http
    lot = purchase_lot(db, quantity=10)
    draft = dict(source='manual', action='stock_out', client_event_id=str(uuid4()),
                 detected_label='콩', ingredient_id='ingredient:bean', inventory_item_id=lot, quantity_g=10)
    created = client.post('/api/data/inventory/events', headers=headers, json=draft)
    assert created.status_code == 201
    event_id = created.json['event_id']
    assert client.post('/api/data/inventory/events', headers=headers, json=draft).json['event_id'] == event_id
    confirmation = dict(ingredient_id='ingredient:bean', inventory_item_id=lot, quantity_g=10)
    for _ in range(2):
        assert client.post(f'/api/data/inventory/events/{event_id}/confirm', headers=headers, json=confirmation).status_code == 200
    result = client.get('/api/purchase-suggestions', headers=headers)
    assert result.status_code == 200 and result.json['items'][0]['use_count'] == 1


def test_featured_ingredient_filters_garnish_before_any_ranker_and_never_writes(db):
    db.execute("UPDATE public.recipes SET name=?,ingredients=? WHERE id='recipe:beans'",('브로콜리 견과류볶음',json.dumps([
        {'이름':'브로콜리','중량_g':70},{'이름':'호두','중량_g':10}])))
    db.execute('''INSERT INTO public.recipes SELECT 'recipe:garnish',release_id,'source-garnish',
        '콩국물소스를 곁들인 게살 냉채',category,nutrition,?,cooking,servings,estimated_cook_time_minutes,
        cooking_steps,ingredients_text,image_url FROM public.recipes WHERE id='recipe:beans' ''',
        (json.dumps([{'항목유형':'재료 구분 제목','이름':'주재료'},
                    {'이름':'브로콜리','중량_g':3},{'이름':'게살','중량_g':70}]),))
    before=db.connection.total_changes;seen=[]
    def ranker(req,result):
        seen.extend(c['catalog_recipe_id'] for c in result['recommendations'])
        return rules(req,result)
    result=recommend(Repository(db,ACCOUNT),request_conditions(featured_ingredients=['브로콜리']),ranker=ranker)
    assert seen==['recipe:beans']
    assert result['recommendations'][0]['featured_ingredient_evidence'][0]['ingredient']=='브로콜리'
    assert any(row['catalog_recipe_id']=='recipe:garnish' and any('주재료' in reason for reason in row['reasons'])
        for row in result['excluded'])
    assert db.connection.total_changes==before


def test_featured_condition_is_never_relaxed_when_no_candidate_is_verified(db):
    result=recommend(Repository(db,ACCOUNT),request_conditions(featured_ingredients=['브로콜리']),ranker=rules)
    assert result['status']=='no_safe_recommendation' and result['recommendations']==[]
    assert '주재료' in result['message']


def test_revised_ids_basis_and_fiber_are_preserved(db):
    repo=Repository(db,ACCOUNT); person=repo.members()[0]; r=repo.recipes()[0]
    assert person['id']==PERSON and person['targets']['fiber_g']==25
    assert r['id']=='recipe:beans' and r['external_id']=='source-17'
    assert r['cook_time_minutes']==20 and r['cook_time_status']=='estimated'
    assert r['nutrition']['fiber_g'] is None
    assert fiber_from_ingredients(r,repo.ingredients())==5
    r['servings']=None
    assert fiber_from_ingredients(r,repo.ingredients()) is None
    assert nutrients({'기준량':100,'기준단위':'g','세부영양':[{'code':'fiber_g','basis_amount':1,'basis_unit':'serving','amount':20}]})[0]['fiber_g'] is None


@pytest.mark.parametrize('change,reason',[
    ({'required_ingredients':['고추']},'필수 재료'),
    ({'excluded_ingredients':['콩']},'제외 재료'),
    ({'cook_time_limit_minutes':10},'시간 초과'),
    ({'purchase_allowed':False},'구매 불가'),
])
def test_required_ingredients_and_hard_constraints_precede_ranker(db,change,reason):
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated'")
    result=recommend(Repository(db,ACCOUNT),request_conditions(**change),ranker=rules)
    assert result['recommendations']==[]
    assert any(reason in why for row in result['excluded'] for why in row['reasons'])


@pytest.mark.parametrize('spoken,listed', [('계란','달걀'),('달걀','계란'),('계란','달걀흰자')])
def test_dialogue_excludes_egg_alias_before_ranking_and_checks_cold_stock(db,spoken,listed):
    from app.services.recommendation_refinement import refine
    from app.services.recommendation_storage import conditions_for_storage, conditions_for_runtime
    original = request_conditions()
    result = refine(original, spoken+' 빼줘', model=Conditions)
    saved = conditions_for_storage(result['conditions'])
    draft = conditions_for_runtime(saved, ACCOUNT, [PERSON])
    db.execute('UPDATE public.recipes SET ingredients_text=?', ('콩, '+listed,))
    rejected = recommend(Repository(db,ACCOUNT),draft,ranker=rules)
    assert not rejected['recommendations']
    assert '사용자 제외 재료' in rejected['excluded'][0]['reasons']
    db.execute('UPDATE public.recipes SET ingredients_text=?', ('콩',))
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated'")
    assert recommend(Repository(db,ACCOUNT),draft,ranker=rules)['recommendations']
    draft = refine(draft, '부족한 재료 구매 가능 못해', model=Conditions)['conditions']
    assert draft['excluded_ingredients'] == [spoken] and draft['purchase_allowed'] is False
    assert not recommend(Repository(db,ACCOUNT),draft,ranker=rules)['recommendations']


@pytest.mark.parametrize('storage_type,expected',[
    ('ambient','complete'),('refrigerated','purchase_required'),
    ('frozen','purchase_required'),('unknown','unverified'),(None,'unverified'),
])
def test_recommendation_uses_catalog_storage_without_inventory(db,storage_type,expected):
    db.execute('UPDATE public.ingredients SET storage_type=?',(storage_type,))
    repo=Repository(db,ACCOUNT)
    result=recommend(repo,request_conditions(),ranker=rules)
    assert result['recommendations'][0]['stock_status']==expected
    result=recommend(repo,request_conditions(purchase_allowed=False),ranker=rules)
    assert bool(result['recommendations'])==(expected=='complete')


@pytest.mark.parametrize('storage_type',['refrigerated','frozen'])
def test_storage_policy_keeps_mapping_and_cold_quantity_checks(db,storage_type):
    repo=Repository(db,ACCOUNT)
    recipe=repo.recipes()[0]
    recipe['ingredients'][0]['mapping_status']='연결 확인 필요'
    assert stock_for(recipe,[],1,storage_catalog=repo.ingredients())['status']=='unverified'
    recipe['ingredients'][0]['mapping_status']='이름 일치'
    db.execute('UPDATE public.ingredients SET storage_type=?',(storage_type,))
    stock=[{'ingredient_id':'ingredient:bean','quantity':99,'unit':'g','weight_info':{}}]
    assert stock_for(recipe,stock,1,storage_catalog=repo.ingredients())['status']=='purchase_required'
    stock[0]['quantity']=100
    assert stock_for(recipe,stock,1,storage_catalog=repo.ingredients())['status']=='complete'


@pytest.mark.parametrize('storage_type',['refrigerated','frozen'])
@pytest.mark.parametrize('quantity,weight_info,expires_on,expected',[
    (0,{},None,'purchase_required'),
    (-1,{},None,'purchase_required'),
    (100,{},'2026-12-07','purchase_required'),
    (100,{'status':'estimated'},None,'purchase_required'),
    (100,{},'2026-12-08','complete'),
])
def test_cold_storage_requires_positive_unexpired_verified_stock(
        db,storage_type,quantity,weight_info,expires_on,expected):
    db.execute('UPDATE public.ingredients SET storage_type=?',(storage_type,))
    repo=Repository(db,ACCOUNT)
    stock=[{'ingredient_id':'ingredient:bean','quantity':quantity,'unit':'g',
            'weight_info':weight_info,'expires_on':expires_on}]
    assert stock_for(repo.recipes()[0],stock,1,today=date(2026,12,8),
                     storage_catalog=repo.ingredients())['status']==expected


@pytest.mark.parametrize('unit', ['개', '알'])
def test_reference_egg_stock_matches_servings_and_rechecks_current_balance(db, http, unit):
    from app.services.lg_kini_recommendations import verified_grams

    db.execute("UPDATE public.ingredients SET id='ingredient:egg', name='달걀', storage_type='refrigerated'")
    db.execute("UPDATE public.recipes SET id='recipe:eggs', name='달걀찜', ingredients=?, ingredients_text='달걀 200g'",
               (json.dumps([{'식자재ID':'ingredient:egg','이름':'달걀','중량_g':200,'연결상태':'이름 일치'}]),))
    db.execute('CREATE TABLE public.ingredient_conversions(ingredient_id TEXT, basis_quantity REAL, grams REAL, unit_name TEXT, source_payload TEXT)')
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('ingredient:egg',1,50,'개',NULL)")
    lot = purchase_lot(db, 'ingredient:egg', quantity=4, unit=unit)
    db.execute("UPDATE kini_private.inventory_items SET name='달걀' WHERE id=?", (lot,))
    second = str(uuid4())
    db.execute("INSERT INTO kini_private.members(id,account_id,name,age) VALUES (?,?,'Second',40)", (second,ACCOUNT))
    req = request_conditions(participant_ids=[PERSON,second], purchase_allowed=False, required_ingredients=['달걀'])
    repo = Repository(db,ACCOUNT)
    item, = repo.inventory()
    assert item['quantity_g'] == 200 and verified_grams(item) is None
    result = recommend(repo,req,ranker=rules)
    assert [r['stock_status'] for r in result['recommendations']] == ['complete']
    client, headers = http
    listing = client.get('/api/data/inventory/recipes',headers=headers).json
    assert listing['ready'][0]['matched'] == [{'name':'달걀','needed_g':100}]

    db.execute('UPDATE kini_private.inventory_items SET quantity=3 WHERE id=?', (lot,))
    checked = recommend(repo,req,ranker=rules,only_recipe_id='recipe:eggs',revalidate_only=True)
    assert not checked['recommendations'] and '구매 불가' in checked['excluded'][0]['reasons'][0]
    assert stock_for(repo.recipes()[0],repo.inventory(),2)['missing'] == [
        {'ingredient_id':'ingredient:egg','missing_g':50}]
    assert recommend(repo,{**req,'participant_ids':[PERSON]},ranker=rules)['recommendations']
    db.execute("INSERT INTO public.ingredient_conversions VALUES ('ingredient:egg',1,60,'개',NULL)")
    assert stock_for(repo.recipes()[0],repo.inventory(),1)['status'] == 'purchase_required'


def test_menu_stock_prefers_confirmed_weight_and_rejects_unusable_references(db):
    recipe = {'servings':1,'ingredients':[{'ingredient_id':'ingredient:tofu','quantity_g':300}]}
    lot = purchase_lot(db, 'ingredient:tofu', quantity=1, unit='팩')
    db.execute("UPDATE kini_private.inventory_items SET name='두부' WHERE id=?", (lot,))
    repo = Repository(db,ACCOUNT)
    assert stock_for(recipe,repo.inventory(),1)['status'] == 'complete'
    capacity = {'amount':250,'unit':'g','per_unit':'팩','source':'package_label','confirmed':True}
    db.execute('UPDATE kini_private.inventory_items SET weight_info=? WHERE id=?',
               (json.dumps({'package_capacity':capacity}),lot))
    assert stock_for(recipe,repo.inventory(),1)['missing'] == [{'ingredient_id':'ingredient:tofu','missing_g':50}]
    db.execute("UPDATE kini_private.inventory_items SET weight_info='{}', expires_on='2026-12-01' WHERE id=?", (lot,))
    assert stock_for(recipe,repo.inventory(),1,today=date(2026,12,2))['status'] == 'purchase_required'
    db.execute("UPDATE kini_private.inventory_items SET expires_on=NULL, unit='봉' WHERE id=?", (lot,))
    assert stock_for(recipe,repo.inventory(),1)['status'] == 'purchase_required'


@pytest.mark.parametrize('storage_type',['refrigerated','frozen'])
def test_mixed_recipe_ignores_ambient_shortage_but_requires_cold_stock(db,storage_type):
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',
               ('ingredient:cold','냉장 또는 냉동 재료','fixture','{}','{}',storage_type))
    repo=Repository(db,ACCOUNT);recipe=repo.recipes()[0]
    recipe['ingredients'].append({'ingredient_id':'ingredient:cold','name':'냉장 또는 냉동 재료',
                                  'quantity_g':100,'mapping_status':'이름 일치'})
    catalog=repo.ingredients();before=db.connection.total_changes
    check=stock_for(recipe,[],2,storage_catalog=catalog)
    assert check['missing']==[{'ingredient_id':'ingredient:cold','missing_g':100}]
    stock=[{'ingredient_id':'ingredient:cold','quantity':100,'unit':'g','weight_info':{}}]
    check=stock_for(recipe,stock,2,storage_catalog=catalog)
    assert check['status']=='complete' and check['missing']==[] and check['matched']==1
    assert db.connection.total_changes==before


@pytest.mark.parametrize('status,allergies', [('unknown', [])])
def test_unconfirmed_allergy_keeps_the_confirmation_guard(db,status,allergies):
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',(status,json.dumps(allergies)))
    result=recommend(Repository(db,ACCOUNT),request_conditions(),ranker=rules)
    assert result['recommendations']==[]
    assert any('알레르기' in reason and '확인해 주세요' in reason
        for row in result['excluded'] for reason in row['reasons'])


@pytest.mark.parametrize('preview',[False,True])
def test_known_allergy_preserves_safe_menu_and_blocks_only_conflicting_start(db,preview):
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',('declared',json.dumps(['땅콩'])))
    result=recommend(Repository(db,ACCOUNT),request_conditions(),include_allergy_review=preview,ranker=rules)
    assert result['status']=='recommendations_available'
    assert result['requires_confirmation'] is True
    assert result['allergy_review_candidates']==[]
    assert result['recommendations'][0]['can_start_cooking'] is True
    assert result['recommendations'][0]['allergen_conflicts']==[]
    db.execute('UPDATE public.recipes SET ingredients_text=?',('콩과 땅콩',))
    conflict=recommend(Repository(db,ACCOUNT),request_conditions(),include_allergy_review=preview,ranker=rules)
    assert conflict['status']=='no_safe_recommendation'
    assert conflict['recommendations']==[]
    assert conflict['allergy_review_candidates'][0]['can_start_cooking'] is False
    assert conflict['allergy_review_candidates'][0]['allergen_conflicts']==['땅콩']


def test_conflicting_shortlist_cannot_hide_eligible_menus_from_ranker(db):
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',('declared',json.dumps(['땅콩'])))
    for index in range(4):
        db.execute('''INSERT INTO public.recipes SELECT ?,release_id,?,? ,category,nutrition,ingredients,cooking,
            servings,estimated_cook_time_minutes,cooking_steps,'콩, 땅콩',image_url
            FROM public.recipes WHERE id='recipe:beans' ''',
            (f'recipe:a{index}',f'conflict-{index}',f'충돌 메뉴 {index}'))
    calls=[]
    def ranker(req,result):
        calls.append(result)
        assert [c['recipe_id'] for c in result['recommendations']]==['recipe:beans']
        assert all(c['can_start_cooking'] is False for c in result['allergy_review_candidates'])
        return rules(req,result)
    result=recommend(Repository(db,ACCOUNT),request_conditions(),ranker=ranker)
    assert len(calls)==1 and len(result['allergy_review_candidates'])==4
    assert not {c['recipe_id'] for c in result['recommendations']} & {c['recipe_id'] for c in result['allergy_review_candidates']}


def test_review_only_is_persisted_and_restored_without_ranking_or_original_start(http,db,monkeypatch):
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',('declared',json.dumps(['땅콩'])))
    db.execute("UPDATE public.recipes SET ingredients_text='콩, 땅콩'")
    result=recommend(Repository(db,ACCOUNT),request_conditions(),ranker=lambda *_:pytest.fail('No ranker for review-only menus'))
    assert result['recommendations']==[] and result['allergy_review_candidates']
    client,headers=http
    response=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert response.status_code==201,response.json
    saved=response.json
    assert saved['status']=='no_safe_recommendation' and saved['recommendations']==[]
    restored=client.get('/api/recommendations/'+saved['request_id'],headers=headers).json
    assert restored['allergy_review_candidates']==saved['allergy_review_candidates']
    assert restored['recommendations']==[] and restored['status']=='no_safe_recommendation'
    stored=Repository(db,ACCOUNT).recommendation(saved['request_id'])
    assert stored['status']=='completed' and len(stored['candidates'])==1
    from app.services.pre_cooking_substitutions import context
    assert context(Repository(db,ACCOUNT),saved['request_id'],'recipe:beans',allow_pending=True)['recipe']['id']=='recipe:beans'
    compact_repo=Repository(db,ACCOUNT)
    loaded=compact_repo.recommendation
    compact_repo.recommendation=lambda request_id:{**loaded(request_id),'status':'no_safe_recommendation'}
    assert context(compact_repo,saved['request_id'],'recipe:beans',allow_pending=True)['recipe']['id']=='recipe:beans'
    denied=client.post('/api/cooking-sessions',json={'recommendation_request_id':saved['request_id'],
        'recipe_id':'recipe:beans','confirmed':True},headers=headers)
    assert denied.status_code==400
    assert db.execute('SELECT COUNT(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_failed_ranking_with_review_candidates_stays_failed_on_saved_lookup(http,db):
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',('declared',json.dumps(['땅콩'])))
    db.execute("UPDATE public.recipes SET ingredients_text='콩, 땅콩'")
    repo=Repository(db,ACCOUNT)
    result=recommend(repo,request_conditions(),ranker=rules)
    assert result['requires_confirmation'] and result['warnings']
    result.update(status='api_error',ai_error_code='inspector_read_timeout',processing_stage='privacy_inspection',provider_body='synthetic-provider-detail-must-not-be-stored')
    saved=repo.save_recommendation(request_conditions(),result)
    assert repo.recommendation(saved['request_id'])['status']=='failed'
    client,headers=http
    restored=client.get('/api/recommendations/'+saved['request_id'],headers=headers).json
    assert restored['status']=='api_error' and restored['recommendations']==[]

    assert restored['ai_error_code']=='inspector_read_timeout'
    assert restored['processing_stage']=='privacy_inspection'
    assert 'provider_body' not in repo.recommendation(saved['request_id'])['conditions']['_outcome']


def test_legacy_synthetic_mode_cannot_start_real_external_ranking(db,monkeypatch):
    from app.services.ai import recommendation_chain
    monkeypatch.setattr(recommendation_chain,'_rank_with_langchain',lambda *args:pytest.fail('Unexpected external ranking'))
    app=Flask('synthetic_mode'); app.config['B_AI_MODE']='synthetic-ollama'
    with app.app_context():
        result=recommend(Repository(db,ACCOUNT),request_conditions())
    assert result['status']=='api_error' and result['ai_error_code']=='v2_ai_mode_not_configured'
    assert result['recommendations']==[]


@pytest.mark.parametrize('selector',[None,'recipe:beans'])
def test_real_ranking_removes_consumed_catalog_selector_before_privacy_check(db,monkeypatch,selector):
    from app.services.ai import recommendation_chain
    from app.services.ai.private_ranking import prepare_payload
    frames=[]
    class Inspector:
        def inspect(self,payload):
            frames.append(json.dumps(payload))
            return True
    def checked(request,result):
        assert 'inventory_recipe_external_id' not in request
        payload=prepare_payload(request,result,Inspector())
        assert len(payload['candidates'])==1
        return result
    monkeypatch.setattr(recommendation_chain,'_rank_with_langchain',checked)
    app=Flask('real_catalog_selector'); app.config['B_AI_MODE']='real'
    request=request_conditions(inventory_recipe_external_id=selector)
    with app.app_context():
        result=recommend(Repository(db,ACCOUNT),request,only_recipe_id=selector)
    assert result['status']=='recommendations_available'
    assert request['inventory_recipe_external_id']==selector
    assert all('inventory_recipe_external_id' not in frame and 'recipe:beans' not in frame for frame in frames)


def test_ingredient_search_projects_metadata_and_treats_wildcards_literally(http, db):
    client, headers = http
    for i, name in enumerate(('콩100%', '콩1000', '콩_가루', '콩!가루')):
        db.execute('INSERT INTO public.ingredients VALUES (?,?,?,?,?,?)',
            (f'search:{i}', name, 'protein', '{}', '{}', 'ambient'))
    for query, expected in (('100%', ['콩100%']), ('_', ['콩_가루']), ('!', ['콩!가루'])):
        response = client.get('/api/ingredients/search', query_string={'q': query}, headers=headers)
        assert response.status_code == 200
        assert [r['canonical_name'] for r in response.json['ingredients']] == expected
        assert set(response.json['ingredients'][0]) == {'id','ingredient_id','canonical_name','category','image_url'}


def test_grams_and_storage_group_are_independent_of_storage_location(db):
    repo=Repository(db,ACCOUNT); item_id=str(uuid4())
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info,received_at,expires_on) VALUES (?,?,?,?,?,?,?,?,?)',
        (item_id,ACCOUNT,'ingredient:bean','콩',200,'g',json.dumps({'status':'unknown','grams':None}),'2026-11-01T01:00:00+09:00',None))
    stock=repo.inventory(); assert stock[0]['storage_type']=='ambient'
    assert stock[0]['storage_class'] is None
    check=stock_for(repo.recipes()[0],stock,2,today=date(2026,12,3))
    assert check['status']=='complete' and check['storage_age_days']==0
    db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?',(json.dumps({'inventory_storage_classes':{item_id:'regular'}}),ACCOUNT))
    check=stock_for(repo.recipes()[0],repo.inventory(),2,today=date(2026,12,3))
    assert check['storage_age_days']==32
    db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?',(json.dumps({'inventory_storage_classes':{item_id:'long_term'}}),ACCOUNT))
    assert stock_for(repo.recipes()[0],repo.inventory(),2,today=date(2026,12,3))['storage_age_days']==0


def insert_meal(db,day,slot,*,fiber=1,status='confirmed',taste=None,account=ACCOUNT,person=PERSON):
    r=Repository(db,ACCOUNT).recipes()[0]
    item={'name':'Synthetic food','quantity':1,'quantity_type':'servings','recipe_ref':reference(r),
        'nutrition':{'fiber_g':{'amount':fiber,'status':'calculated' if fiber is not None else 'pending'}}}
    db.execute('INSERT INTO kini_private.meals(id,account_id,member_id,meal_date,meal_slot,status,items,feedback) VALUES (?,?,?,?,?,?,?,?)',
        (str(uuid4()),account,person,str(day),slot,status,json.dumps([item] if status=='confirmed' else []),json.dumps({'taste':taste} if taste else {})))


def test_weekly_memory_uses_previous_monday_sunday_and_latest_records(db):
    repo=Repository(db,ACCOUNT)
    before=db.execute('SELECT nutrition_targets FROM kini_private.members').fetchone()[0]
    for day in (date(2026,11,23),date(2026,11,24),date(2026,11,29)):
        for slot in ('breakfast','lunch','dinner'): insert_meal(db,day,slot)
    for slot in ('breakfast','lunch','dinner'): insert_meal(db,date(2026,11,30),slot,fiber=100)
    memory=weekly_memory(repo,repo.members(),today=date(2026,12,3))
    assert (memory['window_start'],memory['window_end'])==('2026-11-23','2026-11-29')
    assert memory['directions']==[{'nutrient':'fiber_g','direction':'increase'}]
    db.execute("UPDATE kini_private.meals SET status='skipped',items='[]' WHERE meal_date='2026-11-23'")
    assert weekly_memory(repo,repo.members(),today=date(2026,12,3))['directions']==[]
    assert db.execute('SELECT nutrition_targets FROM kini_private.members').fetchone()[0]==before


def test_taste_learning_is_personal_and_skip_edit_does_not_resurrect(db):
    repo=Repository(db,ACCOUNT)
    for index in range(6): insert_meal(db,date(2026,12,2)-timedelta(days=index),'dinner',taste='good')
    memory=weekly_memory(repo,repo.members(),today=date(2026,12,3))
    assert len(memory['learned'])==1 and memory['learned'][0]['member_id']==PERSON
    db.execute("UPDATE kini_private.meals SET feedback='{}' WHERE meal_date>='2026-12-01'")
    assert weekly_memory(repo,repo.members(),today=date(2026,12,3))['learned']==[]
    assert weekly_memory(Repository(db,OTHER),[],today=date(2026,12,3))['learned']==[]


def test_pending_conditions_are_merged_without_changing_household_or_profiles():
    initial=request_conditions(required_ingredients=['콩'],cook_time_limit_minutes=20)
    draft={**initial,'cook_time_limit_minutes':15,'nutrition_focus':['higher_fiber']}
    base=pending_base(initial,draft,model=Conditions)
    result=refine(base,'싫어 콩 말고 다른걸로',model=Conditions)
    assert result['conditions']['cook_time_limit_minutes']==15
    assert result['conditions']['required_ingredients']==[] and result['conditions']['excluded_ingredients']==['콩']
    assert result['conditions']['nutrition_focus']==['higher_fiber']
    with pytest.raises(ValueError): pending_base(initial,{**draft,'household_id':OTHER},model=Conditions)
    fast=refine(request_conditions(),'20분 안에 두부는 꼭 넣고 단백질이 많은 메뉴로 바꿔줘',model=Conditions)
    assert fast['conditions']['required_ingredients']==['두부']
    assert fast['conditions']['nutrition_focus']==['higher_protein']
    assert fast['conditions']['cook_time_limit_minutes']==20
    assert refine(initial,'콩은 빼줘',model=Conditions)['conditions']['excluded_ingredients']==['콩']


@pytest.fixture
def http(db,monkeypatch):
    import app.services.lg_kini_api as module
    import app.services.lg_kini_recommendations as recommend_module
    monkeypatch.setattr(module,'open_db',lambda:db)
    original=recommend_module.recommend
    monkeypatch.setattr(recommend_module,'recommend',lambda repo,req,**kwargs:original(repo,req,ranker=kwargs.pop('ranker',rules),**kwargs))
    app=Flask('test_lg_kini'); app.register_blueprint(api); app.config.update(TESTING=True)
    client=app.test_client()
    login=client.post('/api/auth/login',json={'login_name':'synthetic','password':'synthetic-password'})
    assert login.status_code==200
    headers={'Authorization':'Bearer '+login.json['access_token']}
    return client,headers


def test_string_ids_connect_login_members_recommendations_and_meal_records(db, monkeypatch):
    from flask import Flask
    from app.services import lg_kini_api

    household, member = 'A-01001', 'M-02001'
    db.execute('UPDATE kini_private.accounts SET id=? WHERE id=?', (household, ACCOUNT))
    db.execute('UPDATE kini_private.members SET id=?,account_id=? WHERE id=?', (member, household, PERSON))
    db.connection.commit()
    monkeypatch.setattr(lg_kini_api, 'open_db', lambda: db)
    app = Flask('string-id-contract')
    app.register_blueprint(lg_kini_api.api)
    client = app.test_client()
    credentials = {'login_name': 'synthetic', 'password': 'synthetic-password'}
    login = client.post('/api/auth/login', json=credentials)
    assert login.status_code == 200 and login.json['household_id'] == household
    headers = {'Authorization': 'Bearer ' + login.json['access_token']}
    session = client.get('/api/auth/session').json
    assert session['household_id'] == household and 'household' not in session
    family_url = f'/api/households/{household}'
    family = client.get(family_url, headers=headers)
    assert family.json['members'][0]['id'] == member
    restored = client.get('/api/auth/session?include_household=1')
    assert restored.json['household'] == family.json
    assert app.test_client().get('/api/auth/session?include_household=1').status_code == 401
    assert client.get('/api/households/a-01001', headers=headers).status_code == 403
    assert client.get('/api/households/A-01002', headers=headers).status_code == 403
    created = client.post(f'{family_url}/members', json={'name': 'New member', 'age': 30}, headers=headers)
    assert created.status_code == 201 and created.json['id'].startswith('M-')
    edited = client.patch(f'{family_url}/members/{member}', json={'name': 'Updated'}, headers=headers)
    assert edited.status_code == 200 and edited.json['id'] == member

    response = client.post('/api/recommendations',
        json=request_conditions(household_id=household, participant_ids=[member]), headers=headers)
    assert response.status_code == 201
    assert response.json['participant_ids'] == [member]
    assert UUID(response.json['request_id'])

    meal = {'member_id': member, 'meal_date': '2026-11-23', 'meal_slot': 'dinner',
            'status': 'confirmed', 'request_key': str(uuid4()),
            'items': [{'name': 'Synthetic', 'quantity': 1, 'quantity_type': 'servings'}]}
    saved = client.post('/api/meal-records', json=meal, headers=headers)
    assert saved.status_code == 201, saved.json
    record_id = saved.json['record_id']
    assert record_id.startswith('ME-')
    assert client.get(f'/api/meal-records/{record_id}', headers=headers).json['record_id'] == record_id
    assert client.post('/api/meal-records', json=meal, headers=headers).json['record_id'] == record_id
    assert client.get('/api/meal-records/ME-unknown', headers=headers).status_code == 403


def test_summary_cards_keep_portions_and_fetch_complete_detail_separately(http):
    client, headers = http
    full = client.get('/api/data/catalog/recipes', headers=headers).json
    small = client.get('/api/data/catalog/recipes?view=summary', headers=headers).json
    assert small['total'] == full['total']
    assert len(small['items']) == len(full['items'])
    for card, original in zip(small['items'], full['items']):
        assert card == {key: original[key] for key in card}
        assert not {'steps', 'ingredients', 'role_ingredients', 'nutrition'} & card.keys()
        detail = client.get('/api/data/catalog/recipes/' + card['external_id'], headers=headers)
        assert detail.status_code == 200 and detail.json['item']['steps']
    assert client.get('/api/data/catalog/recipes?view=invalid', headers=headers).status_code == 400
    assert client.get('/api/data/catalog/recipes?view=summary').status_code == 401


@pytest.mark.parametrize('compact', [False, True])
def test_household_settings_save_and_restore_without_replacing_other_settings(http, db, monkeypatch, compact):
    if compact: monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    client, headers = http
    path = f'/api/households/{ACCOUNT}'
    existing = {'inventory_storage_classes': {'synthetic-lot': 'long_term'}}
    db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?', (json.dumps(existing), ACCOUNT))
    db.connection.commit()
    before = client.get(path, headers=headers).json
    assert before['name'] == 'Synthetic household'
    assert before['meal_times'] == {}

    meals = {'breakfast': {'enabled': True, 'time': '07:30'},
             'lunch': {'enabled': False, 'time': None},
             'dinner': {'enabled': True, 'time': '18:30'}}
    setup = {'name': '  햇살네 집  ', 'meal_times': meals}
    assert client.put(path + '/settings', json=setup).status_code == 401
    assert client.put(f'/api/households/{OTHER}/settings', json=setup, headers=headers).status_code == 403
    for invalid in ('24:00', '08:60', None):
        wrong = {**setup, 'meal_times': {**meals, 'breakfast': {'enabled': True, 'time': invalid}}}
        assert client.put(path + '/settings', json=wrong, headers=headers).status_code == 400
    updated = client.put(path + '/settings', json=setup, headers=headers)
    assert updated.status_code == 200
    assert updated.json == {'name': '햇살네 집', 'meal_times': meals}
    restored = client.get(path, headers=headers).json
    assert restored['name'] == '햇살네 집' and restored['meal_times'] == meals
    row = db.execute('SELECT household_name,settings FROM kini_private.accounts WHERE id=?', (ACCOUNT,)).fetchone()
    if compact:
        assert row['household_name'] == '햇살네 집'
        assert json.loads(row['settings']) == {**existing, 'household_meals':[
            {'meal_type':key,'enabled':value['enabled'],'meal_time':value['time']} for key,value in meals.items()]}
    else:
        assert row['household_name'] == 'Synthetic household'
        assert json.loads(row['settings']) == {**existing, 'household_setup': updated.json}


@pytest.mark.parametrize('explicit_source', [True, False])
def test_manre_demo_flow_reads_a_shortlist_and_requires_cooking_confirmation(http, db, monkeypatch, tmp_path, explicit_source):
    client, headers = http
    if explicit_source:
        monkeypatch.setenv('KINI_RECIPE_SOURCE', '10000recipe')
    else:
        monkeypatch.delenv('KINI_RECIPE_SOURCE')
    monkeypatch.setenv('KINI_PUBLIC_EVIDENCE_CACHE_FILE', str(tmp_path / 'public-evidence.sqlite3'))
    recipe_id = '10000recipe:900001'
    release = str(uuid4())
    db.execute("INSERT INTO sources.registry VALUES ('10000recipe','review_required')")
    db.execute("INSERT INTO sources.releases VALUES (?,'10000recipe','staging')", (release,))
    blocked = client.post('/api/recommendations', headers=headers, json=request_conditions())
    assert blocked.status_code == 503 and blocked.json['code'] == 'recipe_catalog_unavailable'

    db.execute("UPDATE sources.registry SET rights_status='approved' WHERE code='10000recipe'")
    db.execute("UPDATE sources.releases SET status='published' WHERE id=?", (release,))
    db.execute("INSERT INTO sources.active_data_releases VALUES ('10000recipe',?,1,'published')", (release,))
    db.execute('CREATE TABLE public.recipe_ingredients(recipe_id TEXT,ingredient_id TEXT)')
    db.execute('''WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<15000)
        INSERT INTO public.recipes(id,release_id,external_id,name,category,nutrition,ingredients,cooking,
            servings,estimated_cook_time_minutes,cooking_steps,ingredients_text,image_url)
        SELECT '10000recipe:'||(900000+i),?,CAST(900000+i AS TEXT),
            CASE WHEN i=1 THEN '시연 콩 요리' ELSE '일반 요리' END,
            category,nutrition,ingredients,json_set(cooking,'$.영양추정.status','estimated'),
            servings,estimated_cook_time_minutes,cooking_steps,ingredients_text,image_url
        FROM n CROSS JOIN public.recipes WHERE public.recipes.id='recipe:beans' ''', (release,))
    db.execute('INSERT INTO public.recipe_ingredients VALUES (?,?)', (recipe_id, 'ingredient:bean'))
    image_url = 'https://recipe1.ezmember.co.kr/cache/recipe/test-beans.jpg'
    db.execute('UPDATE public.recipes SET image_url=? WHERE id=?', (image_url, recipe_id))
    db.execute('''INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info)
        VALUES (?,?,?,?,?,?,?)''', (str(uuid4()),ACCOUNT,'ingredient:bean','콩',200,'g','{}'))

    assert len(Repository(db, ACCOUNT).recipes(limit=80)) == 80
    listing = client.get('/api/data/catalog/recipes', headers=headers, query_string={'limit':5}).json
    assert (listing['total'], len(listing['items'])) == (15000, 5)
    assert listing['release']['source'] == '10000recipe'
    assert client.get('/api/data/catalog/recipes/recipe:beans', headers=headers).status_code == 404
    detail = client.get('/api/data/catalog/recipes/' + recipe_id, headers=headers).json['item']
    assert detail['source'] == '10000recipe' and detail['image_url'] == image_url
    assert client.get('/api/recipes/' + recipe_id + '/instructions', headers=headers).json['steps']
    assert client.get('/api/data-quality/summary', headers=headers).json['recipes'] == 15000

    monkeypatch.setenv('KINI_DEMO_RECIPE_IDS', recipe_id)
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        result = client.post('/api/recommendations', headers=headers,
                             json=request_conditions(desired_menu='콩 요리', cook_time_limit_minutes=30))
    finally:
        db.connection.set_trace_callback(None)
    assert result.status_code == 201 and result.json['recommendations'], result.json
    assert [c['recipe_id'] for c in result.json['recommendations']] == [recipe_id]
    assert result.json['recommendations'][0]['recipe_ref']['source'] == '10000recipe'
    assert result.json['recommendations'][0]['image_url'] == image_url
    assert result.json['recommendations'][0]['nutrition_status'] == 'estimated'
    recipe_queries = [q for q in queries if 'SELECT recipes.* FROM public.recipes' in q]
    assert len(recipe_queries) == 2
    assert 'LIMIT 80' in recipe_queries[0] and 'item.ingredient_id' in recipe_queries[0]
    assert all(recipe_id in q for q in recipe_queries)
    ingredient_queries = [q for q in queries if 'FROM public.ingredients' in q]
    assert len(ingredient_queries) == 2 and all("WHERE id IN ('ingredient:bean')" in q for q in ingredient_queries)

    request_id = result.json['request_id']
    db.execute("UPDATE kini_private.recommendations SET candidates=json_remove(candidates,'$[0].image_url') WHERE id=?",
               (request_id,))
    saved = client.get('/api/recommendations/' + request_id, headers=headers).json
    assert saved['recommendations'][0]['image_url'] == image_url
    db.execute('UPDATE public.recipes SET image_url=? WHERE id=?',
               ('https://recipe1.ezmember.co.kr.example.test/beans.jpg', recipe_id))
    blocked_image = client.get('/api/recommendations/' + request_id, headers=headers).json
    assert blocked_image['recommendations'][0]['image_url'] is None
    start = {'recommendation_request_id':request_id, 'recipe_id':recipe_id, 'confirmed':True}
    assert client.post('/api/cooking-sessions', headers=headers, json=start).status_code == 400
    route = f'/api/recommendations/{request_id}/preparation'
    form = client.post(route, headers=headers, json={'recipe_id':recipe_id}).json['preparation']
    confirmation = {'snapshot':form['snapshot'], 'recipe_servings':2, 'planned_servings':1, 'confirmed':True,
                    'lines':[{'line_index':0,'ingredient_id':'ingredient:bean','quantity_g':200}]}
    prepared = client.post(route, headers=headers, json={'recipe_id':recipe_id,'action':'confirm','confirmation':confirmation})
    assert prepared.status_code == 200, prepared.json
    started = client.post('/api/cooking-sessions', headers=headers,
                          json={**start,'preparation_token':prepared.json['preparation_token']})
    assert started.status_code == 201, started.json
    assert started.json['recipe_ref']['source'] == '10000recipe'
    assert started.json['recipe_ref']['release_id'] == release


@pytest.mark.parametrize('catalog_state', ['published', 'missing_release', 'empty'])
def test_manre_readiness_checks_public_release_without_private_account(db, monkeypatch, catalog_state):
    from types import SimpleNamespace
    from app import b_runtime
    from app.services import recommendation_repository

    monkeypatch.delenv('KINI_RECIPE_SOURCE')
    monkeypatch.setenv('KINI_B_MEAL_FEEDBACK_ENABLED', '0')
    monkeypatch.setattr(b_runtime, 'settings', lambda: ('rules-only', 'postgres', 15))
    monkeypatch.setattr(b_runtime.logging, 'disable', lambda level: None)
    monkeypatch.setattr(recommendation_repository, 'connect', lambda: db)
    for table in ('registry', 'releases', 'active_data_releases'):
        column = 'code' if table == 'registry' else 'source_code'
        db.execute(f"UPDATE sources.{table} SET {column}='10000recipe' WHERE {column}='mfds_recipe'")
    if catalog_state == 'missing_release':
        db.execute('DELETE FROM sources.active_data_releases')
    elif catalog_state == 'empty':
        db.execute('DELETE FROM public.recipes')
    sent = []
    b_runtime.child(SimpleNamespace(send=sent.append, close=lambda: None), 'ready', None)
    body, status = sent[0]
    assert status == (200 if catalog_state == 'published' else 503)
    if catalog_state == 'published':
        assert body['status'] == 'ready'
    else:
        assert body['ai_error_code'] == 'recipe_catalog_unavailable'


def test_recipe_portion_predictions_reach_api_without_changing_nutrition(http,db):
    client,headers=http
    metadata={'인분추정':{'status':'estimated'},'중량추정':{'status':'estimated',
        'per_serving_g':180,'confidence':'low','basis':'menu_type_assumption'}}
    db.execute("UPDATE public.recipes SET cooking=? WHERE id='recipe:beans'",(json.dumps(metadata),))
    item=client.get('/api/data/catalog/recipes/recipe:beans',headers=headers).json['item']
    assert item['servings_status']=='estimated'
    assert item['estimated_weight_per_serving_g']==180
    assert item['weight_estimate_basis']=='menu_type_assumption'
    assert item['nutrition']['energy_kcal']['amount']==200
    metadata['중량추정']['per_serving_g']=700
    db.execute("UPDATE public.recipes SET cooking=? WHERE id='recipe:beans'",(json.dumps(metadata),))
    second=client.get('/api/data/catalog/recipes/recipe:beans',headers=headers).json['item']
    assert second['estimated_weight_per_serving_g']==700
    assert second['nutrition']==item['nutrition']
    metadata['인분검토필요']=['source_weight_conflict']
    db.execute("UPDATE public.recipes SET cooking=? WHERE id='recipe:beans'",(json.dumps(metadata),))
    result=recommend(Repository(db,ACCOUNT),request_conditions(),ranker=rules)
    assert not result['recommendations']
    assert any('재검토' in reason for entry in result['excluded'] for reason in entry['reasons'])


def test_dialogue_consent_is_account_scoped_and_reversible(http,db,monkeypatch):
    client,headers=http
    monkeypatch.setenv('KINI_MEAL_REMINDERS_ENABLED','1')
    monkeypatch.setenv('KINI_PERIOD_REPORTS_ENABLED','1')
    existing = {'feature_consents': {'report_ai': {'decision': 'withdrawn'}},
                'household_meals': [{'meal_type': 'breakfast', 'enabled': True, 'meal_time': '08:00'}]}
    db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?', (json.dumps(existing), ACCOUNT))
    assert client.get(f'/api/households/{ACCOUNT}',headers=headers).json['external_dialogue_consent'] is False
    granted=client.put('/api/account/dialogue-consent',headers=headers,json={'granted':True})
    assert granted.status_code==200 and granted.json['external_dialogue_consent'] is True
    household=client.get(f'/api/households/{ACCOUNT}',headers=headers).json
    assert household['external_dialogue_consent'] is True
    assert household['meal_reminders_enabled'] is True
    assert household['period_reports_enabled'] is True
    stored=json.loads(db.execute('SELECT settings FROM kini_private.accounts WHERE id=?',(ACCOUNT,)).fetchone()['settings'])
    assert stored['external_dialogue_consent']['version']=='openai-dialogue-v1'
    assert {key: stored[key] for key in existing} == existing
    revoked=client.put('/api/account/dialogue-consent',headers=headers,json={'granted':False})
    assert revoked.status_code==200 and revoked.json['external_dialogue_consent'] is False
    assert client.get(f'/api/households/{ACCOUNT}',headers=headers).json['external_dialogue_consent'] is False
    stored=json.loads(db.execute('SELECT settings FROM kini_private.accounts WHERE id=?',(ACCOUNT,)).fetchone()['settings'])
    assert stored == existing


def test_ingredient_image_is_read_from_catalog_by_ingredient_id(http, db):
    client, headers = http
    url = '/static/images/ingredients/bean.webp'
    db.execute('ALTER TABLE public.ingredients ADD COLUMN image_bytes BLOB')
    db.execute('UPDATE public.ingredients SET image_url=?,image_bytes=? WHERE id=?',
               (url, b'synthetic photo', 'ingredient:bean'))
    lot = str(uuid4())
    db.execute(
        '''INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info)
           VALUES (?,?,?,?,?,?,?)''',
        (lot, ACCOUNT, 'ingredient:bean', '재고에 표시할 별도 이름', 100, 'g', '{}'),
    )
    db.connection.commit()
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        item = client.get('/api/data/inventory', headers=headers).json['items'][0]
        candidate = client.get('/api/ingredients/search', query_string={'q': '콩'}, headers=headers).json['ingredients'][0]
    finally:
        db.connection.set_trace_callback(None)
    catalog_queries = [query for query in queries if 'FROM public.ingredients' in query or 'JOIN public.ingredients' in query]
    assert len(catalog_queries) == 2
    assert 'LEFT JOIN public.ingredients' in catalog_queries[0] and 'WHERE i.account_id=' in catalog_queries[0]
    for query in catalog_queries:
        fields = query.partition('FROM ')[0]
        assert 'image_url' in fields and 'image_bytes' not in fields and 'c.*' not in fields
    assert (item['id'], item['image_url']) == (lot, url)
    assert (candidate['ingredient_id'], candidate['image_url']) == ('ingredient:bean', url)


@pytest.mark.parametrize('member', [None, PERSON])
@pytest.mark.parametrize('offset', [0, 1, 100])
def test_bundled_history_matches_separate_queries_and_uses_batch(http, db, member, offset):
    client, headers = http
    insert_meal(db, date.today(), 'dinner', fiber=8)
    # Run the PostgreSQL batching branch against isolated SQL fixtures too.
    batches = []
    def read_batch(statements):
        batches.append(statements)
        return [db.execute(sql, args) for sql, args in statements]
    db.read_batch = read_batch
    query = f'period=month&limit=1&offset={offset}' + (f'&member_id={member}' if member else '')
    history = client.get('/api/meal-records?' + query, headers=headers).json
    report = client.get('/api/reports/nutrition?' + query, headers=headers).json
    bundled = client.get('/api/reports/nutrition?' + query + '&include_history=1', headers=headers)
    assert bundled.status_code == 200
    value = bundled.json
    assert (date.fromisoformat(value['end_date']) - date.fromisoformat(value['start_date'])).days == 29
    assert value.pop('history') == history
    assert value == report
    assert len(batches) == 3 and all(len(batch) == 3 for batch in batches)
    assert client.get('/api/reports/nutrition?include_history=1').status_code == 401
    assert client.get('/api/reports/nutrition?include_history=true', headers=headers).status_code == 400
    assert client.get('/api/reports/nutrition/needs?include_history=1', headers=headers).status_code == 400
    assert client.get(f'/api/reports/nutrition?include_history=1&member_id={OTHER}', headers=headers).status_code == 403


def test_inventory_join_matches_supplied_catalog_including_unmatched_lots(db):
    purchase_lot(db, quantity=250)
    purchase_lot(db, ingredient='unmatched:ingredient', quantity=1, unit='개')
    repo = Repository(db, ACCOUNT)
    catalog = repo.ingredients()
    assert repo.inventory() == repo.inventory(ingredient_catalog=catalog)
    assert all(not any(key.startswith('catalog_') for key in row) for row in repo.inventory())


def test_inventory_questions_read_current_household_lots(http, db, monkeypatch):
    from datetime import date
    from app.services import inventory_questions

    client, headers = http
    monkeypatch.setattr(inventory_questions, 'kst_today', lambda: date(2026, 12, 21))
    own = purchase_lot(db, quantity=2, unit='개')
    other = purchase_lot(db, quantity=99, account=OTHER)
    empty = purchase_lot(db, quantity=0)
    db.execute("UPDATE kini_private.inventory_items SET name='달걀', received_at='2026-12-18T20:00:00+09:00', expires_on='2026-12-23' WHERE id=?", (own,))
    db.execute("UPDATE kini_private.inventory_items SET name='달걀' WHERE id IN (?,?)", (other, empty))
    endpoint = '/api/inventory/questions'
    assert client.post(endpoint, json={'question':'계란 남아 있어?'}, headers={'Authorization':'Bearer invalid'}).status_code == 401
    result = client.post(endpoint, json={'question':'계란 남아 있어?'}, headers=headers)
    assert result.status_code == 200 and result.headers['Cache-Control'] == 'no-store'
    assert result.json['household_id'] == ACCOUNT
    assert [i['id'] for i in result.json['selected_items']] == [own]
    assert result.json['selected_items'][0]['storage_days'] == 3
    assert result.json['selected_items'][0]['expiry_days'] == 2
    assert '2개' in result.json['answer'] and '99' not in result.json['answer']
    for question in ('달걀말이 남아 있어?', '두부 남아 있어?', '두부 재고 목록'):
        missing = client.post(endpoint, json={'question':question}, headers=headers).json
        assert not missing['selected_items'] and '확인되지' in missing['answer']
    listed = client.post(endpoint, json={'question':'냉장고에 뭐 있어?'}, headers=headers).json
    assert len(listed['selected_items']) == 1
    assert '섭취 안전을 판단할 수 없' in client.post(endpoint, json={'question':'달걀 먹어도 될까?'}, headers=headers).json['answer']
    assert client.post(endpoint, json={'question':' '}, headers=headers).status_code == 400


def test_inventory_voice_scope_does_not_require_a_recommendation(http):
    client, headers = http
    client.application.config.update(B_STT_TRANSCRIBER=lambda _: '두부 남아 있어?',
                                     B_TTS_SYNTHESIZER=lambda _: b'wave')
    path = '/api/recommendations/transcribe?scope=inventory'
    result = client.post(path, data=b'audio', content_type='audio/wav', headers=headers)
    assert result.status_code == 200 and result.json == {'scope':'inventory', 'transcript':'두부 남아 있어?'}
    result = client.post('/api/recommendations/speech', json={'scope':'inventory', 'text':'두부가 있어요.'}, headers=headers)
    assert result.status_code == 200 and result.json['scope'] == 'inventory'
    assert client.post(path + '&request_id=invalid', data=b'audio', content_type='audio/wav', headers=headers).status_code == 400
    assert client.post(path, data=b'audio', content_type='audio/wav', headers={'Authorization':'Bearer invalid'}).status_code == 401


def test_inventory_voice_rounds_only_displayed_quantities():
    from app.services.inventory_questions import answer_inventory_question

    lots = [
        {'id':'tofu-1', 'name':'두부', 'quantity':0.416666666667, 'unit':'팩',
         'quantity_g':125.0, 'mass_basis_source':'tofu_pack_default'},
        {'id':'tofu-2', 'name':'두부', 'quantity':0.0049, 'unit':'팩', 'quantity_g':1.47},
        {'id':'egg-1', 'name':'달걀', 'quantity':2.0, 'unit':'개', 'quantity_g':100.0},
    ]
    result = answer_inventory_question('두부 남아 있어?', lots)
    assert '두부 약 0.42팩 남아 있어요' in result['answer']
    assert '약 0.42팩(약 125g)' in result['answer']
    assert '0.01팩 미만(1.47g)' in result['answer']
    assert '0.416666666667' not in result['answer']
    assert [item['quantity'] for item in result['selected_items']] == [0.416666666667, 0.0049]
    assert [item['quantity_g'] for item in result['selected_items']] == [125.0, 1.47]
    listed = answer_inventory_question('냉장고에 뭐 있어?', lots)
    assert '두부 약 0.42팩' in listed['answer'] and '달걀 2개' in listed['answer']
    assert '0.416666666667' not in listed['answer']
    # Two small lots are summed before display rounding; neither is treated as zero.
    tiny = [dict(lots[1], id='tiny-1'), dict(lots[1], id='tiny-2')]
    assert '두부 0.01팩 미만' in answer_inventory_question('냉장고에 뭐 있어?', tiny)['answer']


@pytest.mark.parametrize(('nutrition', 'shown'), [({},False), ({'energy_kcal':None},False), ({'energy_kcal':0},True)])
def test_inventory_nutrition_status_distinguishes_zero_from_missing(http, db, nutrition, shown):
    client, headers = http
    db.execute("UPDATE public.ingredients SET nutrition=? WHERE id='ingredient:bean'", (json.dumps(nutrition),))
    lot = purchase_lot(db, quantity=250)
    item = next(i for i in client.get('/api/data/inventory', headers=headers).json['items'] if i['id']==lot)
    assert item['has_nutrition'] is shown
    assert 'catalog_nutrition' not in item


@pytest.mark.parametrize(('term','offset'), [('',0),('',100),('콩',0),('%',0)])
def test_batched_recipe_count_page_matches_regular_query(db, term, offset):
    repo = Repository(db, ACCOUNT)
    expected = repo.recipe_page(term, 1, offset, summary=True)
    batches = []
    def read_batch(statements):
        batches.append(statements)
        return [db.execute(sql, args) for sql, args in statements]
    db.read_batch = read_batch
    assert repo.recipe_page(term, 1, offset, summary=True) == expected
    assert len(batches) == 1 and len(batches[0]) == 2


@pytest.mark.parametrize(('params', 'lookup_column'), [
    ({'ingredient_id': 'ingredient:bean', 'food_name': '재고 표시 이름'}, 'id'),
    ({'food_name': '콩'}, 'name'),
])
def test_ingredient_nutrition_reads_only_matching_nutrition_fields(http, db, params, lookup_column):
    client, headers = http
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        response = client.get('/api/nutrition', query_string=params, headers=headers)
    finally:
        db.connection.set_trace_callback(None)

    assert response.status_code == 200
    assert response.json['ingredient_id'] == 'ingredient:bean'
    assert response.json['energy_kcal'] == 100
    assert response.json['serving_size'] == '100 g'
    catalog_queries = [query for query in queries if 'FROM public.ingredients' in query]
    assert len(catalog_queries) == 1
    assert catalog_queries[0].startswith(f'SELECT id, name, nutrition FROM public.ingredients WHERE {lookup_column} = ')


def test_ingredient_nutrition_rejects_ambiguous_names_and_unknown_ids(http, db):
    client, headers = http
    unknown = client.get('/api/nutrition', query_string={'ingredient_id': 'unknown', 'food_name': '콩'}, headers=headers)
    db.execute('INSERT INTO public.ingredients(id,name,nutrition) VALUES (?,?,?)', ('ingredient:bean-other', '콩', '{}'))
    db.connection.commit()
    duplicate = client.get('/api/nutrition', query_string={'food_name': '콩'}, headers=headers)

    assert duplicate.status_code == unknown.status_code == 404


def test_inventory_recipe_separates_cold_shortages_pantry_and_unknowns(http, db):
    client, headers = http
    ingredients = [
        ('ingredient:carrot', '당근', 'refrigerated'),
        ('ingredient:milk', '우유', 'refrigerated'),
        ('ingredient:shrimp', '새우', 'frozen'),
        ('ingredient:spice', '향신료', 'unknown'),
    ]
    for ingredient_id, name, storage_type in ingredients:
        db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',
                   (ingredient_id, name, 'fixture', '{}', '{}', storage_type))
    for ingredient_id, name, quantity, unit in (
        ('ingredient:carrot', '당근', 20, 'g'),
        ('ingredient:milk', '우유', 1, '팩'),
    ):
        db.execute('''INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info)
                      VALUES (?,?,?,?,?,?,?)''', (str(uuid4()), ACCOUNT, ingredient_id, name, quantity, unit, '{}'))
    lines = [{'식자재ID': ingredient_id, '이름': name, '중량_g': grams}
             for ingredient_id, name, grams in (
                 ('ingredient:carrot', '당근', 60), ('ingredient:milk', '우유', 80),
                 ('ingredient:shrimp', '새우', 40), ('ingredient:spice', '향신료', 4),
                 ('ingredient:bean', '콩', 200), (None, '미등록 양념', None),
             )]
    db.execute("UPDATE public.recipes SET ingredients=? WHERE id='recipe:beans'", (json.dumps(lines),))
    response = client.get('/api/data/inventory/recipes', headers=headers)
    assert response.status_code == 200
    assert response.json['ready'] == []
    recipe = response.json['needs_review'][0]
    assert recipe['ambient'] == ['콩']
    assert [(item['name'], item['storage_type'], item['missing_g']) for item in recipe['missing']] == [
        ('당근', 'refrigerated', 10), ('새우', 'frozen', 20),
    ]
    assert set(recipe['unverified']) == {
        '우유 재고 중량 확인 필요', '향신료 식자재 정보 확인 필요', '미등록 양념 식자재 정보 확인 필요',
    }
    db.execute("UPDATE public.recipes SET ingredients=?,servings=NULL WHERE id='recipe:beans'",
               (json.dumps(lines[:1] + lines[4:5]),))
    recipe = client.get('/api/data/inventory/recipes', headers=headers).json['needs_review'][0]
    assert recipe['ambient'] == ['콩']
    assert recipe['missing'] == []
    assert recipe['unverified'] == ['당근 필요량 확인 필요']


def test_uuid_recommendation_round_trip_and_cross_account_denial(http,db):
    client,headers=http
    image = 'https://www.foodsafetykorea.go.kr/upload/beans.jpg'
    db.execute('UPDATE public.recipes SET image_url=?', (image.replace('https:', 'http:'),))
    response=client.post('/api/recommendations',json=request_conditions(required_ingredients=['콩']),headers=headers)
    assert response.status_code==201
    identifier=response.json['request_id']; assert str(__import__('uuid').UUID(identifier))==identifier
    assert response.json['recommendations'][0]['image_url'] == image
    assert client.get('/api/recommendations/'+identifier,headers=headers).json['recommendations'][0]['image_url'] == image
    row=db.execute('SELECT conditions FROM kini_private.recommendations').fetchone()
    assert 'profile_snapshot' not in row[0] and 'weekly_memory' not in row[0]
    assert client.post('/api/recommendations',json=request_conditions(household_id=OTHER),headers=headers).status_code==403
    assert client.get('/api/households/'+OTHER,headers=headers).status_code==403
    db.execute('UPDATE kini_private.recommendations SET account_id=?',(OTHER,))
    assert client.get('/api/recommendations/'+identifier,headers=headers).status_code==403


def test_recommendation_batch_preserves_ai_shortlist_and_saves_all_visible_cards(db, monkeypatch):
    from app.services import lg_kini_api
    from app.services.ai import recommendation_chain

    for index in range(40):
        db.execute('''INSERT INTO public.recipes
            SELECT ?,release_id,?,name,category,nutrition,ingredients,cooking,servings,
                estimated_cook_time_minutes,cooking_steps,ingredients_text,image_url
            FROM public.recipes WHERE id='recipe:beans' ''', (f'recipe:batch-{index:02}', f'batch-{index:02}'))
    monkeypatch.setattr(lg_kini_api, 'open_db', lambda: db)
    app = Flask('recommendation-batch')
    app.register_blueprint(api)
    app.config.update(TESTING=True, B_AI_MODE='real')
    calls = []

    def rank(conditions, result):
        assert 'result_limit' not in conditions
        calls.append([candidate['recipe_id'] for candidate in result['recommendations']])
        return {**result, 'recommendations': result['recommendations'][1:4], 'ranking_source': 'langchain_openai'}

    monkeypatch.setattr(recommendation_chain, '_rank_with_langchain', rank)
    client = app.test_client()
    login = client.post('/api/auth/login', json={'login_name': 'synthetic', 'password': 'synthetic-password'})
    headers = {'Authorization': 'Bearer ' + login.json['access_token']}
    conditions = request_conditions()
    baseline = client.post('/api/recommendations', json=conditions, headers=headers)
    assert baseline.status_code == 201 and len(baseline.json['recommendations']) == 3
    batch = client.post('/api/recommendations', json={**conditions, 'result_limit': 30}, headers=headers)
    assert batch.status_code == 201, batch.json
    ids = [candidate['recipe_id'] for candidate in batch.json['recommendations']]
    assert len(ids) == len(set(ids)) == 30
    assert ids[:3] == [candidate['recipe_id'] for candidate in baseline.json['recommendations']]
    assert len(calls) == 2 and len(calls[0]) == 4 and calls[0] == calls[1]
    saved = client.get('/api/recommendations/' + batch.json['request_id'], headers=headers)
    assert [candidate['recipe_id'] for candidate in saved.json['recommendations']] == ids
    assert client.post('/api/recommendations', json={**conditions, 'result_limit': 31}, headers=headers).status_code == 400


def test_recommendation_reads_only_needed_ingredient_fields_once_per_pass(http, db):
    client, headers = http
    db.execute("INSERT INTO public.ingredients(id,name) VALUES ('ingredient:unrelated','다른 식재료')")
    db.execute('ALTER TABLE public.ingredients ADD COLUMN image_bytes BLOB')
    db.execute('UPDATE public.ingredients SET image_bytes=?', (b'synthetic photo',))
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        response = client.post('/api/recommendations', json=request_conditions(), headers=headers)
    finally:
        db.connection.set_trace_callback(None)
    assert response.status_code == 201 and response.json['recommendations'], response.json
    catalog_queries = [query for query in queries if 'FROM public.ingredients' in query]
    # Only the fresh pass also projects a boolean for the product-label reminder.
    ranking, fresh = catalog_queries
    fields = 'SELECT id,name,category,nutrition,storage_type'
    source = " FROM public.ingredients WHERE id IN ('ingredient:bean') ORDER BY id"
    assert ranking == fields + source
    assert fresh.startswith(fields + ',') and fresh.endswith(' AS label_check' + source)
    assert 'image' not in fresh and ',details,' not in fresh


def test_logout_invalidates_previous_bearer(http):
    client,headers=http
    assert client.get('/api/members',headers=headers).status_code==200
    assert client.post('/api/auth/logout',json={}).status_code==200
    assert client.get('/api/members',headers=headers).status_code==401


def test_allergy_confirmation_preserves_other_profile_fields(http,db):
    client,headers=http
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',
        (json.dumps({'habitual_servings':.5,'height_cm':170}),PERSON))
    before=dict(db.execute('SELECT * FROM kini_private.members WHERE id=?',(PERSON,)).fetchone())
    path=f'/api/households/{ACCOUNT}/members/{PERSON}'
    registered=client.patch(path,headers=headers,json={'allergies':['땅콩']})
    assert registered.status_code==200
    assert registered.json['allergy_status']=='declared' and registered.json['allergies']==['땅콩']
    confirmed=client.patch(path,headers=headers,json={'allergies':[]})
    assert confirmed.status_code==200
    assert confirmed.json['allergy_status']=='none' and confirmed.json['allergies']==[]
    after=dict(db.execute('SELECT * FROM kini_private.members WHERE id=?',(PERSON,)).fetchone())
    allowed={'allergies','allergy_status','updated_at'}
    assert {k:v for k,v in before.items() if k not in allowed}=={k:v for k,v in after.items() if k not in allowed}


def test_authentication_sets_rls_scope_before_account_reads(http, db, monkeypatch):
    from app.services.lg_kini_api import signer
    client, headers = http
    original = db.execute
    reads = []

    def guarded(sql, params=()):
        if 'FROM kini_private.accounts' in sql:
            if 'lower(login_name)' in sql:
                assert db.scope == (None, 'synthetic')
                assert 'SELECT *' not in sql.upper()
            else:
                assert db.scope == (str(params[0]), None)
            reads.append(db.scope)
        return original(sql, params)

    monkeypatch.setattr(db, 'execute', guarded)
    assert client.post('/api/auth/login', json={
        'login_name': ' SYNTHETIC ', 'password': 'synthetic-password'}).status_code == 200
    assert client.get('/api/members', headers=headers).status_code == 200
    assert db.lg_account_id == ACCOUNT  # Used by existing substitution safety checks.
    assert reads == [(None, 'synthetic'), (ACCOUNT, None)]
    before = list(reads)
    assert client.get('/api/members', headers={'Authorization': 'Bearer invalid'}).status_code == 401
    assert reads == before  # An unverified account never reaches the RLS context.
    other = signer().dumps({'account_id': OTHER, 'auth_version': 1})
    assert client.get('/api/members', headers={'Authorization': 'Bearer ' + other}).status_code == 401
    assert reads[-1] == (OTHER, None)


@pytest.mark.parametrize('boundary', ['commit', 'rollback', 'context_commit', 'context_rollback'])
def test_postgres_lg_scope_survives_transaction_boundaries_without_session_state(boundary):
    """Model transaction-local GUC reset; real pooler/RLS checks remain separate."""
    from types import SimpleNamespace
    from app.services.postgres_repository import PostgresConnection

    class Raw:
        scope = None
        applications = 0

        def execute(self, query, params=()):
            if 'set_config(' in query:
                assert query.count(', true)') == 2
                self.scope = tuple(params)
                self.applications += 1
            else:
                assert self.scope is not None, 'RLS context missing after transaction boundary'
            return SimpleNamespace(description=None, fetchone=lambda: self.scope)

        def commit(self):
            self.scope = None

        rollback = commit

    raw = Raw()
    db = PostgresConnection(raw)
    db.set_lg_scope(login_name='synthetic')
    assert db.execute('SELECT protected_value').fetchone() == ('', 'synthetic')
    db.set_lg_scope(account_id=ACCOUNT)
    assert db.execute('SELECT protected_value').fetchone() == (ACCOUNT, '')
    if boundary.startswith('context_'):
        try:
            with db:
                if boundary == 'context_rollback':
                    raise ValueError('synthetic failure')
        except ValueError:
            pass
    else:
        getattr(db, boundary)()
    assert raw.scope is None
    assert db.execute('SELECT protected_value').fetchone() == (ACCOUNT, '')
    assert raw.applications == 3
    assert db.execute('SELECT protected_value').fetchone() == (ACCOUNT, '')
    assert raw.applications == 3  # No extra scope round trip within one transaction.


def test_legacy_postgres_connections_do_not_set_lg_scope():
    from unittest.mock import Mock, call
    from app.services.postgres_repository import PostgresConnection
    raw = Mock()
    raw.execute.return_value.description = None
    db = PostgresConnection(raw)
    db.execute('SELECT 1')
    db.commit()
    db.execute('SELECT 2')
    assert raw.execute.call_args_list == [call('SELECT 1', ()), call('SELECT 2', ())]


@pytest.mark.parametrize('compact', [False, True])
def test_meal_intake_uses_database_nutrition_not_browser_totals(http,db,monkeypatch,compact):
    if compact: monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    client,headers=http; recipe=Repository(db,ACCOUNT).recipes()[0]
    body={'member_id':PERSON,'meal_date':'2026-11-23','meal_slot':'dinner','status':'confirmed','request_key':str(uuid4()),
        'items':[{'name':'Synthetic','quantity':2,'quantity_type':'servings','recipe_ref':reference(recipe),
            'nutrition':{'fiber_g':{'amount':99999,'status':'calculated'}}}]}
    response=client.post('/api/meal-records',json=body,headers=headers)
    assert response.status_code==201
    items=json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])
    if compact:
        assert items[0]['nutrition']['fiber_g']['amount']==10
        assert 'additional_nutrition' not in items[0] and 'recipe_ref' not in items[0]
        assert items[0]['recipe_id']==recipe['id']
        assert items[0]['ingredients'][0]['allocated_quantity']==items[0]['ingredients'][0]['consumed_quantity']
    else:
        assert items[0]['additional_nutrition']['fiber_g']['amount']==10
    assert items[0]['nutrition']['protein_g']['amount']==40
    replay=client.post('/api/meal-records',json=body,headers=headers)
    assert replay.json['replayed'] is True
    body['items'][0]['quantity']=1
    assert client.post('/api/meal-records',json=body,headers=headers).status_code==409


def test_recommendation_and_cooking_draft_match_live_json_contract(http,db):
    client,headers=http
    result=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert result.status_code==201
    candidate=result.json['recommendations'][0]
    assert candidate['recipe_ref']['version']=='5'
    payload={'recommendation_request_id':result.json['request_id'],'recipe_id':'recipe:beans','confirmed':True}
    cooking=client.post('/api/cooking-sessions',headers=headers,json=payload)
    assert cooking.status_code==201
    sid=cooking.json['id']; line=cooking.json['ingredients'][0]
    assert str(UUID(line['id']))==line['id']
    assert line['quantity']==line['quantity_g']==100 and line['unit']=='g'
    duplicate=client.post('/api/cooking-sessions',headers=headers,json=payload)
    assert duplicate.json['id']==sid and duplicate.json['ingredients'][0]['id']==line['id']
    changed=client.post(f'/api/cooking-sessions/{sid}/ingredients',headers=headers,
        json={'ingredient':line['ingredient_id'],'quantity_g':90})
    assert changed.status_code==200
    updated=changed.json['ingredients'][0]
    assert updated['id']==line['id'] and updated['quantity']==updated['quantity_g']==90
    assert updated['unit']=='g'


@pytest.mark.parametrize('missing',['servings','ingredient_weight'])
def test_unmeasured_recipe_does_not_create_zero_filled_cooking_draft(http,db,missing):
    client,headers=http
    if missing=='servings': db.execute('UPDATE public.recipes SET servings=NULL')
    else: db.execute('UPDATE public.recipes SET ingredients=?',
        (json.dumps([{'식자재ID':'ingredient:bean','이름':'콩','중량_g':None}]),))
    result=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert result.status_code==201 and result.json['recommendations']
    response=client.post('/api/cooking-sessions',headers=headers,json={
        'recommendation_request_id':result.json['request_id'],'recipe_id':'recipe:beans','confirmed':True})
    assert response.status_code==400
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


@pytest.mark.parametrize('salt_grams', [None, 1.25])
def test_cooking_start_accepts_optional_recipe_weight(http, db, salt_grams):
    client, headers = http
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',
               ('ingredient:salt', '소금', 'seasoning', '{}', '{}', 'ambient'))
    db.execute('UPDATE public.recipes SET ingredients=?', (json.dumps([
        {'식자재ID': 'ingredient:bean', '이름': '콩', '중량_g': 200},
        {'식자재ID': 'ingredient:salt', '이름': '소금', '원문': '소금 적당량'},
    ]),))
    detail = client.get('/api/data/catalog/recipes/recipe:beans', headers=headers)
    assert detail.json['item']['missing_cooking_weights'] == [{'line_index': 1, 'name': '소금', 'optional': True}]
    result = client.post('/api/recommendations', json=request_conditions(), headers=headers)
    assert result.status_code == 201 and result.json['recommendations']
    payload = {'recommendation_request_id': result.json['request_id'], 'recipe_id': 'recipe:beans', 'confirmed': True}
    for weights in ({'0': 20, '1': 1.25}, {'1': -1}, {'1': '1.25'}):
        invalid = client.post('/api/cooking-sessions', headers=headers, json={**payload, 'missing_weights_g': weights})
        assert invalid.status_code == 400
        assert invalid.json['code'] == 'cooking_weight_confirmation_required'
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0] == 0

    if salt_grams is not None:
        payload['missing_weights_g'] = {'1': salt_grams}
    cooking = client.post('/api/cooking-sessions', headers=headers, json=payload)
    assert cooking.status_code == 201
    expected = [('콩', 100, 100, 'g')]
    if salt_grams is not None:
        expected.append(('소금', salt_grams, salt_grams, 'g'))
    assert [(line['name'], line['quantity'], line['quantity_g'], line['unit'])
            for line in cooking.json['ingredients']] == expected
    if salt_grams is not None:
        assert cooking.json['unmeasured_ingredients'] == []
        return

    unmeasured = {'ingredient_id': 'ingredient:salt', 'name': '소금', 'quantity_g': None}
    assert cooking.json['unmeasured_ingredients'] == [unmeasured]
    assert cooking.json['nutrition_per_serving']['sodium_mg'] == 50
    stock = str(uuid4())
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit) VALUES (?,?,?,?,?,?)',
               (stock, ACCOUNT, 'ingredient:salt', '소금', 100, 'g'))
    assert client.patch(f'/api/households/{ACCOUNT}/members/{PERSON}', headers=headers,
                        json={'habitual_servings': 1}).status_code == 200
    path = f"/api/cooking-sessions/{cooking.json['id']}"
    dialogue = {'purpose': 'change_tracking'}
    state = client.post(path + '/dialogue', headers=headers,
                        json={**dialogue, 'request_id': 'start', 'action': 'start'}).json['state']
    state = client.post(path + '/dialogue', headers=headers,
                        json={**dialogue, 'request_id': 'end', 'action': 'complete', 'state': state}).json['state']
    saved = client.post(path + '/review', headers=headers, json={'confirmed': True, 'request_id': str(uuid4()),
                        'context_version': state['context_version'], 'capture': state['capture']})
    assert saved.status_code == 200
    assert unmeasured in saved.json['review']['portions'][0]['ingredients']
    assert saved.json['review']['portions'][0]['nutrition']['energy_kcal'] == 200
    assert saved.json['review']['portions'][0]['nutrition_source'] == 'published_recipe'
    assert any(line['ingredient_id'] == 'ingredient:salt' for line in saved.json['review']['inventory_pending'])
    assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=?', (stock,)).fetchone()[0] == 100
    eaten = client.post(path + '/eat', headers=headers, json={'confirmed': True, 'request_id': str(uuid4()),
                        'eaten_at': '2026-12-08T12:00:00+09:00'})
    assert eaten.status_code == 201
    detail = client.get('/api/meal-records/' + eaten.json['record_ids'][0], headers=headers)
    assert detail.json['nutrition_totals']['energy_kcal'] == 200
    assert detail.json['items'][0]['estimate']['nutrition_source'] == 'published_recipe'


def test_new_schema_cooking_outflow_and_intake_are_replay_safe(http,db):
    client,headers=http
    stock=str(uuid4())
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info,received_at) VALUES (?,?,?,?,?,?,?,?)',
        (stock,ACCOUNT,'ingredient:bean','콩',200,'g','{}','2026-11-01T00:00:00+09:00'))
    result=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert result.status_code==201
    cooking=client.post('/api/cooking-sessions',headers=headers,json={
        'recommendation_request_id':result.json['request_id'],'recipe_id':'recipe:beans','confirmed':True})
    assert cooking.status_code==201
    sid=cooking.json['id']
    assert cooking.json['ingredients'][0]['quantity_g']==100
    choices=client.post('/api/cooking-sessions/'+sid+'/substitutions',headers=headers,
        json={'source_ingredient_id':'ingredient:bean','goal':'compare'})
    assert choices.status_code==200 and choices.json['status']=='no_verified_substitution'
    fake=client.post('/api/cooking-sessions/'+sid+'/substitutions/apply',headers=headers,
        json={'source_ingredient_id':'ingredient:bean','target_ingredient_id':'ingredient:invented','goal':'compare',
            'snapshot':choices.json['snapshot'],'confirmed':True})
    assert fake.status_code==400
    body={'source':'manual','action':'stock_out','client_event_id':str(uuid4()),'detected_label':'콩','ingredient_id':'ingredient:bean','inventory_item_id':stock,'quantity_g':100,'cooking_session_id':sid}
    first=client.post('/api/data/inventory/events',json=body,headers=headers)
    assert first.status_code==201
    assert client.post('/api/data/inventory/events',json=body,headers=headers).json['event_id']==first.json['event_id']
    path='/api/data/inventory/events/'+first.json['event_id']+'/confirm'
    confirmation={'ingredient_id':'ingredient:bean','inventory_item_id':stock,'quantity_g':100,'cooking_session_id':sid}
    assert client.post(path,json=confirmation,headers=headers).status_code==200
    assert client.post(path,json=confirmation,headers=headers).status_code==200
    assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=?',(stock,)).fetchone()[0]==100
    complete={'confirmed':True,'eaten_at':'2026-11-29T09:00:00+09:00','items':[{'member_id':PERSON,'servings':1}],
        'inventory_event_ids':[first.json['event_id']]}
    saved=client.post('/api/cooking-sessions/'+sid+'/complete',json=complete,headers=headers)
    assert saved.status_code==201
    replay=client.post('/api/cooking-sessions/'+sid+'/complete',json=complete,headers=headers)
    assert replay.status_code==201 and replay.json['record_id']==saved.json['record_id']
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==1
    snapshot=json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])[0]
    assert snapshot['additional_nutrition']['fiber_g']['amount']==5
    assert snapshot['nutrition']['sugar_g']['status']=='pending'
    changed=client.post(path,json={**confirmation,'quantity_g':50},headers=headers)
    assert changed.status_code==400


def test_family_context_uses_public_opaque_ingredients_and_no_legacy_tables(db):
    from app.services.family_meals import context_for_request,profile_context
    from app.services.lg_kini_api import FamilyInput
    value=FamilyInput.model_validate({'household_id':ACCOUNT,'participant_ids':[PERSON],'catalog_recipe_id':'recipe:beans'})
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        context=context_for_request(db,value)
    finally:
        db.connection.set_trace_callback(None)
    assert [query for query in queries if 'FROM public.ingredients' in query] == [
        "SELECT id,name,nutrition FROM public.ingredients WHERE id IN ('ingredient:bean')",
    ]
    assert context['ingredients'][0]['ingredient_id']=='ingredient:bean'
    assert context['ingredients'][0]['grams_per_serving']==100
    people,wire=profile_context(db,ACCOUNT,[PERSON])
    assert PERSON not in json.dumps(wire) and ACCOUNT not in json.dumps(wire)
    assert 'Synthetic profile' not in json.dumps(wire)


def test_published_food_adapter_retains_json_fiber_and_actual_release_code(db):
    from app.services.lg_kini_catalog import LGPublicCatalog
    db.execute('CREATE TABLE public.foods(release_id TEXT,external_id TEXT,name TEXT,basis_amount REAL,basis_unit TEXT,nutrition TEXT)')
    food_release=str(uuid4())
    db.execute('INSERT INTO sources.active_data_releases VALUES (?,?,?,?)',('mfds_food_csv',food_release,1,'published'))
    db.execute('INSERT INTO sources.registry VALUES (?,?)',('mfds_food_csv','approved'))
    db.execute('INSERT INTO sources.releases VALUES (?,?,?)',(food_release,'mfds_food_csv','published'))
    db.execute('INSERT INTO public.foods VALUES (?,?,?,?,?,?)',(food_release,'food:bean','콩',100,'g',json.dumps({'dietary_fiber_g':5})))
    catalog=LGPublicCatalog(); row=catalog.read(db,'mfds_nutrition','food','food:bean').item
    assert row['release_id']==food_release and row['nutrients']['fiber_g']==5
    assert row['nutrients']['sodium_mg'] is None
    db.execute('UPDATE public.foods SET nutrition=?',(json.dumps({'dietary_fiber_g':5,'basis_amount':1,'basis_unit':'serving'}),))
    assert catalog.read(db,'mfds_nutrition','food','food:bean').item['nutrients']['fiber_g'] is None
    assert nutrients({'dietary_fiber_g':0},basis_amount=100,basis_unit='g')[0]['fiber_g']==0
    assert nutrients({'식이섬유_g':1,'dietary_fiber_g':2,'기준량':100,'기준단위':'g'})[0]['fiber_g'] is None
    db.execute("UPDATE sources.registry SET rights_status='pending' WHERE code='mfds_food_csv'")
    from app.services.public_catalog import PublicRecordMissing
    with pytest.raises(PublicRecordMissing): catalog.read(db,'mfds_nutrition','food','food:bean')


def test_report_and_per_profile_taste_use_existing_frontend_response_shape(http,db):
    client,headers=http
    empty=client.get('/api/reports/nutrition?period=week',headers=headers)
    assert empty.status_code==200 and empty.json['meal_record_count']==0
    assert empty.json['nutrition_totals']['fiber_g'] is None
    assert len(empty.json['daily'])==7 and empty.json['members'][0]['member_id']==PERSON
    insert_meal(db,date(2026,11,29),'dinner')
    record=db.execute('SELECT id FROM kini_private.meals').fetchone()[0]
    detail=client.get('/api/meal-records/'+record,headers=headers).json
    assert detail['participants'][0]['id']==PERSON and detail['items'][0]['member_name']=='Synthetic profile'
    path='/api/meal-records/'+record+'/feedback'
    assert client.get(path,headers=headers).json['feedback'] is None
    assert client.post(path,json={'taste':'good','salt':None,'difficulty':'easy'},headers=headers).status_code==200
    assert client.get(path,headers=headers).json['feedback']['taste']=='good'


@pytest.mark.parametrize('local', [False, True], ids=['operating', 'local'])
def test_only_confirmed_cooking_records_can_be_rated(http, db, monkeypatch, local):
    client, headers = http
    if local:
        from contextlib import contextmanager
        from app.lg_kini import api as preview_routes  # Register inventory routes before Flask freezes the blueprint.
        from app.services import lg_kini_preview_api as preview, postgres_repository

        @contextmanager
        def database():
            with db:
                yield db

        monkeypatch.setattr(preview, 'database', database)
        monkeypatch.setattr(preview, 'account_for_token', lambda connection, token: ({'id': ACCOUNT}, None))
        monkeypatch.setattr(postgres_repository, 'PostgresConnection', lambda connection: connection)
        app = Flask('test_local_feedback')
        app.register_blueprint(preview_routes)

        @app.errorhandler(preview.ScopeError)
        def preview_error(error):
            return {'error': str(error)}, error.status

        client = app.test_client()

    insert_meal(db, date(2026, 12, 7), 'lunch')
    insert_meal(db, date(2026, 12, 7), 'dinner', status='skipped')
    insert_meal(db, date(2026, 12, 7), 'breakfast', account=OTHER)
    db.connection.commit()
    rows = {row['meal_slot']: row for row in db.execute('SELECT id, meal_slot, items FROM kini_private.meals')}
    path = f"/api/meal-records/{rows['lunch']['id']}/feedback"
    rating = {'taste': 'good', 'salt': 'balanced', 'difficulty': 'easy'}

    assert client.get(path).status_code == 401
    assert client.get(path, headers=headers).json['feedback'] is None
    assert client.post(path, json={'taste': 'invalid'}, headers=headers).status_code == 400
    for record_id in (rows['dinner']['id'], rows['breakfast']['id'], str(uuid4())):
        assert client.post(f'/api/meal-records/{record_id}/feedback', json=rating, headers=headers).status_code == 404
    assert client.post(path, json={**rating, 'respondent_member_id': OTHER}, headers=headers).status_code == 403

    assert client.post(path, json=rating, headers=headers).json['feedback'] == rating
    assert client.post(path, json=rating, headers=headers).json['feedback'] == rating
    assert client.post(path, json={'salt': 'salty'}, headers=headers).status_code == 200
    assert client.get(path, headers=headers).json['feedback'] == {**rating, 'salt': 'salty'}
    saved = db.execute('SELECT items, revision FROM kini_private.meals WHERE id=?', (rows['lunch']['id'],)).fetchone()
    assert saved['items'] == rows['lunch']['items']
    assert saved['revision'] == 3


@pytest.mark.parametrize('compact', [False, True])
def test_profile_draft_and_report_recalculate_nutrition_goals(http, db, monkeypatch, compact):
    if compact:
        monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
        db.execute('ALTER TABLE kini_private.members ADD COLUMN diet_goal TEXT')
    client, headers = http
    household = f'/api/households/{ACCOUNT}'
    path = f'{household}/nutrition-targets/preview'
    body = {'age': 40, 'reference_sex': 'male', 'height_cm': 175, 'weight_kg': 70, 'activity_level': 'sedentary'}
    before = db.connection.total_changes
    preview = client.post(path, json=body, headers=headers)
    assert preview.status_code == 200
    assert preview.json['targets']['energy_kcal'] == pytest.approx(2338.8)
    assert client.post(path, json={**body, 'height_cm': -1}, headers=headers).status_code == 400
    assert client.post(path.replace(ACCOUNT, OTHER), json=body, headers=headers).status_code == 403
    assert db.connection.total_changes == before

    member_path = f'{household}/members/{PERSON}'
    saved = client.patch(member_path, json=body, headers=headers)
    assert saved.status_code == 200
    assert saved.json['targets']['energy_kcal'] == preview.json['targets']['energy_kcal']
    assert saved.json['stored_targets'] == {'fiber_g': 25}
    updated = client.patch(member_path, json={'activity_level': 'active'}, headers=headers)
    assert updated.status_code == 200
    assert updated.json['targets']['energy_kcal'] == pytest.approx(2853.3)
    report = client.get('/api/reports/nutrition?period=today', headers=headers).json['members'][0]
    assert report['targets'] == updated.json['targets']
    assert report['target_ranges'] == updated.json['target_ranges']
    stored = db.execute('SELECT nutrition_targets FROM kini_private.members WHERE id=?', (PERSON,)).fetchone()[0]
    assert json.loads(stored) == ({'dietary_fiber_g': {'amount':25,'source':'configured','unit':'g'}} if compact
                                  else {'fiber_g': {'amount': 25, 'source_type': 'configured'}})
    if compact:
        goal=client.patch(member_path,json={'nutrition_goals':['vegetable_intake'],'likes':['두부'],'reference_sex':'female'},headers=headers)
        assert goal.status_code==200
        row=db.execute('SELECT profile,preferences,diet_goal FROM kini_private.members WHERE id=?',(PERSON,)).fetchone()
        assert row['diet_goal']=='vegetable_intake'
        assert json.loads(row['profile'])['sex']=='female' and 'reference_sex' not in json.loads(row['profile'])
        assert json.loads(row['preferences'])['food_preferences']['likes']==['두부']
        assert 'food' not in json.loads(row['preferences'])


def test_report_uses_one_third_per_logged_meal_in_both_periods(http, db, monkeypatch):
    from app.services import lg_kini_reporting
    from app.services.meal_reporting import kst_today

    client, headers = http
    today = kst_today()
    db.execute('UPDATE kini_private.members SET age=10,profile=? WHERE id=?',
               (json.dumps({'reference_sex': 'male'}), PERSON))
    insert_meal(db, today - timedelta(days=1), 'dinner', fiber=8)
    db.connection.commit()
    meal = {'meal_date': today.isoformat(), 'data_quality': 'estimated', 'items': [
        {'member_id': PERSON, 'portion': {'amount': 200}, 'nutrition': {'energy_kcal': 560, 'fiber_g': 2}},
        {'member_id': OTHER, 'portion': {'amount': 100}, 'nutrition': {'energy_kcal': 280, 'fiber_g': 1}},
    ]}
    monkeypatch.setattr(lg_kini_reporting, 'external_records', lambda *args, **kwargs: [meal])

    day = client.get(f'/api/reports/nutrition?period=today&member_id={PERSON}', headers=headers).json['members'][0]
    assert day['meal_comparison']['meal_count'] == 1
    assert day['meal_comparison']['targets']['energy_kcal'] == 666.67
    assert day['meal_comparison']['nutrition_totals']['energy_kcal'] == 560
    assert day['nutrition_balance']['energy_kcal'] == 'below'

    week = client.get(f'/api/reports/nutrition?period=week&member_id={PERSON}', headers=headers).json['members'][0]
    assert week['meal_comparison']['meal_count'] == 2
    assert week['meal_comparison']['nutrient_meal_counts']['energy_kcal'] == 1
    assert week['meal_comparison']['targets']['energy_kcal'] == 666.67
    assert week['meal_comparison']['nutrition_totals']['energy_kcal'] == 560
    assert week['meal_comparison']['nutrient_meal_counts']['fiber_g'] == 2
    assert week['meal_comparison']['nutrition_totals']['fiber_g'] == 10
    assert week['nutrition_balance']['energy_kcal'] == 'below'

    needs = client.get(f'/api/reports/nutrition/needs?period=today&member_id={PERSON}', headers=headers).json['members'][0]
    assert needs['nutrients']['energy_kcal']['remaining'] == 106.67


def test_external_meal_without_nutrition_counts_but_is_not_a_zero_intake():
    from app.services.lg_kini_reporting import recorded_comparison

    compared = recorded_comparison([], [{'items': [{'member_id': PERSON, 'nutrition': {}}]}], PERSON, {
        'targets': {'protein_g': 50}, 'target_ranges': {},
    })
    assert compared['meal_comparison']['meal_count'] == 1
    assert compared['meal_comparison']['nutrient_meal_counts']['protein_g'] == 0
    assert 'protein_g' not in compared['meal_comparison']['targets']
    assert compared['meal_comparison']['nutrition_totals']['protein_g'] is None
    assert compared['nutrition_balance']['protein_g'] == 'unavailable'


def test_report_keeps_partial_foods_and_scopes_shared_external_meals():
    from app.services.lg_kini_preview_api import report_summary
    from app.services.lg_kini_reporting import recorded_comparison, summary
    from app.services.lg_kini_catalog_meals import measured_records
    from app.services.lg_kini_repository import WEEK_NUTRIENTS

    def food(member, **values):
        return {'member_id':member, 'nutrition':dict.fromkeys(WEEK_NUTRIENTS) | values, 'portion':{'amount':100},
                'servings':1, 'data_quality':'incomplete'}
    regular = [{'status':'confirmed', 'meal_date':'2026-12-16', 'meal_type':'lunch',
                'data_quality':'incomplete', 'items':[food(PERSON, energy_kcal=300), food(PERSON)]}]
    outside = [{'meal_date':'2026-12-16', 'data_quality':'incomplete', 'items':[
        food(PERSON, energy_kcal=200, protein_g=0), food(OTHER, energy_kcal=1200)]}]
    goals = {'targets':{'energy_kcal':1800, 'protein_g':60}, 'target_ranges':{}}
    compare = recorded_comparison(regular, outside, PERSON, goals)['meal_comparison']
    assert compare['targets'] == {'energy_kcal':1200, 'protein_g':20}
    for build in (summary, report_summary):
        personal = build(regular, measured_records(outside, PERSON))
        assert personal['nutrition_totals'] == compare['nutrition_totals']
        assert personal['nutrition_totals']['energy_kcal'] == 500
        assert personal['nutrition_totals']['protein_g'] == 0
        assert build(regular, [])['nutrition_totals']['energy_kcal'] == 300
        assert build(regular, measured_records(outside))['nutrition_totals']['energy_kcal'] == 1700


@pytest.mark.parametrize('period', ['week', 'month'])
def test_partial_meals_only_skip_missing_nutrients_in_calculations(http, db, period):
    from app.services.meal_reporting import kst_today

    client, headers = http
    today = kst_today()
    def food(name, **amounts):
        return {'name':name, 'quantity':1, 'quantity_type':'servings',
                'nutrition':{k:{'status':'calculated','amount':v} for k,v in amounts.items()}}
    meals = {
        'breakfast':[food('밥', energy_kcal=200, carbohydrate_g=40, sodium_mg=0),
                     food('반찬', energy_kcal=50), food('미등록 반찬')],
        'lunch':[food('외식 메뉴', protein_g=12, sodium_mg=10)],
        'dinner':[food('직접 입력한 음식')],
    }
    db.execute('UPDATE kini_private.members SET age=10,profile=? WHERE id=?',
               (json.dumps({'reference_sex':'male'}), PERSON))
    for slot, items in meals.items():
        insert_meal(db, today, slot)
        db.execute('UPDATE kini_private.meals SET items=? WHERE member_id=? AND meal_slot=?',
                   (json.dumps(items), PERSON, slot))
    db.connection.commit()
    url = f'/api/reports/nutrition?period={period}&include_history=1'
    for suffix in ('', f'&member_id={PERSON}'):
        report = client.get(url+suffix, headers=headers).json
        member = report['members'][0]
        comparison = member['meal_comparison']
        assert report['history']['total'] == report['meal_record_count'] == comparison['meal_count'] == 3
        assert {r['meal_type']:[i['name'] for i in r['items']] for r in report['history']['records']} == {
            slot:[item['name'] for item in items] for slot,items in meals.items()}
        for scope in (report, member, report['daily'][-1], comparison):
            totals = scope['nutrition_totals']
            assert totals['energy_kcal'] == 250 and totals['protein_g'] == 12
            assert totals['sodium_mg'] == 10 and totals['fiber_g'] is None
        assert comparison['nutrient_meal_counts']['sodium_mg'] == 2
        assert comparison['nutrient_meal_counts']['energy_kcal'] == 1
        assert comparison['targets']['energy_kcal'] == 666.67
        assert comparison['target_ranges']['carbohydrate_g']['max'] == round(member['target_ranges']['carbohydrate_g']['max']/3,2)
        assert member['nutrition_balance']['energy_kcal'] == 'below'
    history = client.get(f'/api/meal-records?period={period}',headers=headers).json
    assert history == report['history']
    needs = client.get(f'/api/reports/nutrition/needs?period={period}',headers=headers).json['members'][0]['nutrients']
    assert needs['energy_kcal']['remaining'] == 416.67
    assert needs['fiber_g']['status'] == 'unavailable'


def test_v2_cooking_dialogue_keeps_uuids_and_never_persists_drafts(http,db):
    client,headers=http
    result=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    cooking=client.post('/api/cooking-sessions',headers=headers,json={
        'recommendation_request_id':result.json['request_id'],'recipe_id':'recipe:beans','confirmed':True})
    sid=cooking.json['id']; path='/api/cooking-sessions/'+sid+'/dialogue'
    reply=client.post(path,json={'request_id':'synthetic','action':'start'},headers=headers)
    assert reply.status_code==200 and reply.json['state']['cooking_session_id']==sid
    state=reply.json['state']
    response=client.post(path,json={'request_id':'synthetic2','action':'utterance','text':'콩 빼줘','state':state},headers=headers)
    assert response.status_code==200 and response.json['state']['draft'][0]['ingredient_id']=='ingredient:bean'
    assert response.json['persisted'] is False
    assert Repository(db,ACCOUNT).recipes()[0]['ingredients'][0]['quantity_g']==200
    own=json.loads(db.execute('SELECT ingredients FROM kini_private.cooking_sessions').fetchone()[0])
    assert own[0]['quantity_g']==100
    stale={**state,'cooking_session_id':OTHER}
    assert client.post(path,json={'request_id':'synthetic3','action':'next','state':stale},headers=headers).status_code==400


def test_reviewed_opaque_substitution_recalculates_and_rechecks_current_restrictions(http,db,monkeypatch,tmp_path):
    from app.services import substitutions
    from app.services import recipe_combinations
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',('ingredient:tofu','두부','protein',json.dumps({
        '기준량':100,'기준단위':'g','열량_kcal':150,'단백질_g':20,'탄수화물_g':2,'지방_g':5,'나트륨_mg':10,'식이섬유_g':1}),
        '{}','refrigerated'))
    registry=tmp_path/'synthetic-pairs.json'
    registry.write_text(json.dumps({'schema_version':'reviewed-substitutions-v1','pairs':[{
        'source_ingredient_id':'ingredient:bean','target_ingredient_id':'ingredient:tofu','recipe_id':'recipe:beans',
        'culinary_role':'synthetic reviewed test pair','grams_ratio':1.0,
        'evidence_url':'https://www.foodsafetykorea.go.kr/test-evidence','reviewed_at':'2026-12-01'}]}),encoding='utf-8')
    monkeypatch.setattr(substitutions,'REGISTRY',registry)
    # Co-use verification is independently tested by the combination suite;
    # here isolate the JSON adapter, measured arithmetic and revalidation.
    class SyntheticCoUse:
        def __init__(self,*args): pass
        def check(self,*args,**kwargs): return {'supported':True,'other_recipe_count':2}
    monkeypatch.setattr(recipe_combinations,'CombinationIndex',SyntheticCoUse)
    client,headers=http
    result=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    created=client.post('/api/cooking-sessions',headers=headers,json={
        'recommendation_request_id':result.json['request_id'],'recipe_id':'recipe:beans','confirmed':True})
    path='/api/cooking-sessions/'+created.json['id']+'/substitutions'
    request={'source_ingredient_id':'ingredient:bean','goal':'higher_protein'}
    choices=client.post(path,json=request,headers=headers)
    assert choices.status_code==200 and len(choices.json['candidates'])==1
    candidate=choices.json['candidates'][0]
    assert candidate['nutrition_change_per_serving']['protein_g']==10
    assert candidate['nutrition_per_serving']['fiber_g']==1
    apply={**request,'target_ingredient_id':'ingredient:tofu','snapshot':choices.json['snapshot'],'confirmed':True}
    db.execute('UPDATE kini_private.members SET preferences=?',(json.dumps({'health_constraints':[{'kind':'excluded_ingredient','value':'두부'}]}),))
    assert client.post(path+'/apply',json=apply,headers=headers).status_code==409
    db.execute("UPDATE kini_private.members SET preferences='{}'")
    changed=client.post(path+'/apply',json=apply,headers=headers)
    assert changed.status_code==200 and changed.json['ingredients'][0]['ingredient_id']=='ingredient:tofu'
    assert changed.json['nutrition_per_serving']['protein_g']==20
    assert Repository(db,ACCOUNT).recipes()[0]['ingredients'][0]['ingredient_id']=='ingredient:bean'


def test_native_two_completed_weeks_and_current_rating_follow_main_policy(db):
    from app.services.lg_kini_repository import recipe_key
    from app.services.recommendation_context import candidate_memory
    repo=Repository(db,ACCOUNT)
    ref=reference(repo.recipes()[0]); key=recipe_key(ref)
    insert_meal(db,date(2026,11,25),'dinner')
    memory=weekly_memory(repo,repo.members(),today=date(2026,12,3))
    assert not memory['preference_scores'][key]['recurring_weekly']
    insert_meal(db,date(2026,11,18),'dinner')
    memory=weekly_memory(repo,repo.members(),today=date(2026,12,3))
    facts=candidate_memory(memory,{'energy_kcal':100},[],recipe_id=key,people=repo.members())
    assert facts['recurring_weekly'] and facts['learned_preference_score']==2
    db.execute("UPDATE kini_private.meals SET feedback=? WHERE meal_date='2026-11-25'",(json.dumps({'taste':'good'}),))
    memory=weekly_memory(repo,repo.members(),today=date(2026,12,3))
    assert memory['preference_scores'][key]['points']==2  # no rating/repeat double bonus
    db.execute("UPDATE kini_private.meals SET feedback=? WHERE meal_date='2026-11-25'",(json.dumps({'taste':'bad'}),))
    memory=weekly_memory(repo,repo.members(),today=date(2026,12,3))
    assert memory['preference_scores'][key]=={'points':-2,'recurring_weekly':False}
    db.execute("DELETE FROM kini_private.meals WHERE meal_date='2026-11-18'")
    assert not weekly_memory(repo,repo.members(),today=date(2026,12,3))['preference_scores'][key]['recurring_weekly']


def test_native_single_current_rating_needs_no_retired_threshold(db):
    from app.services.lg_kini_repository import recipe_key
    repo=Repository(db,ACCOUNT); key=recipe_key(reference(repo.recipes()[0]))
    insert_meal(db,date(2026,12,2),'dinner',taste='good')
    memory=weekly_memory(repo,repo.members(),today=date(2026,12,3))
    assert memory['preference_scores'][key]=={'points':2,'recurring_weekly':False}
    assert weekly_memory(Repository(db,OTHER),[],today=date(2026,12,3))['preference_scores']=={}
    db.execute("UPDATE kini_private.meals SET feedback='{}'")
    assert weekly_memory(repo,repo.members(),today=date(2026,12,3))['preference_scores'][key]['points']==0


@pytest.mark.parametrize('phrase,accepted',[
    ('아니, 지금 좋아, 이대로 진행해줘',True),
    ('아니요 지금 좋아요 이대로 진행해주세요',True),
    ('지금 좋아, 그대로 추천해줘',True),
    ('아니, 지금 좋아, 이대로 진행하지 마',False),
    ('아니, 지금 좋아, 이대로 추천하지 마',False),
    ('좋아 하지만 아직 추천하지 마',False),
    ('이대로 진행해줘 아니 추천하지 마',False),
])
def test_saved_conversation_requires_explicit_affirmative_action(phrase,accepted):
    from app.services.recommendation_conversations import normalized_request
    body={'turn_id':str(uuid4()),'base_revision':1,'action':'confirm','text':phrase,
          'input_mode':'voice','confirmed_turn_id':str(uuid4())}
    if accepted:assert normalized_request(body)['action']=='confirm'
    else:
        with pytest.raises(ValueError):normalized_request(body)

@pytest.mark.parametrize('compact',[False,True])
def test_deleted_edited_meal_cannot_replay_any_earlier_save(http,db,monkeypatch,compact):
    if compact:monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    from app.services.private_deletion import remove_personal_meal
    db.execute('CREATE TABLE kini_private.operation_logs(account_id TEXT,member_id TEXT,category TEXT,details TEXT)')
    client,headers=http
    original={'member_id':PERSON,'meal_date':'2026-01-02','meal_slot':'lunch','status':'confirmed',
              'request_key':str(uuid4()),'items':[{'name':'Synthetic meal','quantity':1,'quantity_type':'servings'}]}
    saved=client.post('/api/meal-records',json=original,headers=headers)
    assert saved.status_code==201
    mid=saved.json['record_id'];versions=[original]
    for amount in (1.2,1.5):
        detail=client.get('/api/meal-records/'+mid,headers=headers).json
        updated={**original,'request_key':str(uuid4()),'revision':detail['revision'],
                 'items':[{'name':'Synthetic edited meal','quantity':amount,'quantity_type':'servings'}]}
        assert client.post('/api/meal-records',json=updated,headers=headers).status_code==201
        versions.append(updated)
    with db:
        row=dict(db.execute('SELECT * FROM kini_private.meals WHERE id=?',(mid,)).fetchone())
        remove_personal_meal(Repository(db,ACCOUNT),row,offer=False)
    for version in versions:
        response=client.post('/api/meal-records',json=version,headers=headers)
        assert response.status_code==409 and response.json['code']=='deleted_record_cannot_be_replayed'
    assert db.execute('SELECT count(*) FROM kini_private.meals WHERE id=?',(mid,)).fetchone()[0]==0

@pytest.mark.parametrize('label,code',[('영양 균형','balanced_nutrition'),('체중·열량 관리','weight_energy_management'),
    ('나트륨 줄이기','sodium_management'),('단백질 관리','protein_management'),('채소 섭취 확대','vegetable_intake')])
def test_compact_onboarding_goal_labels_store_canonical_codes(http,db,monkeypatch,label,code):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    db.execute('ALTER TABLE kini_private.members ADD COLUMN diet_goal TEXT')
    client,headers=http
    path=f'/api/households/{ACCOUNT}/members'
    payload={'name':'Synthetic wizard member','age':30,'reference_sex':'male','allergies':[],
             'nutrition_goals':[label],'likes':[],'dislikes':[]}
    created=client.post(path,json=payload,headers=headers)
    assert created.status_code==201
    mid=created.json['id']
    assert db.execute('SELECT diet_goal FROM kini_private.members WHERE id=?',(mid,)).fetchone()[0]==code
    for invalid in (['Unsupported goal'],[label,'protein_management']):
        assert client.patch(path+'/'+mid,json={'nutrition_goals':invalid},headers=headers).status_code==400
    assert db.execute('SELECT diet_goal FROM kini_private.members WHERE id=?',(mid,)).fetchone()[0]==code


@pytest.mark.parametrize('view', ['full', 'summary'])
@pytest.mark.parametrize('source', ['mfds_recipe', '10000recipe'])
@pytest.mark.parametrize('other_account', [False, True])
@pytest.mark.parametrize('case', ['valid', 'custom_classes', 'unknown_grams', 'expired', 'empty_stock',
                                  'missing_release', 'disabled_registry', 'unpublished_pointer', 'draft_release'])
def test_inventory_recipe_batch_preserves_full_json_and_one_fewer_flight(
        http, db, monkeypatch, view, source, other_account, case):
    """Same scoped rows, source gate, matching and warnings; only roundtrips change."""
    from app.services import lg_kini_api
    from werkzeug.security import generate_password_hash
    monkeypatch.setattr(lg_kini_api, 'kst_today', lambda: date(2026, 12, 14))
    monkeypatch.setenv('KINI_RECIPE_SOURCE', source)
    if source != 'mfds_recipe':
        for table, column in [('active_data_releases','source_code'), ('registry','code'), ('releases','source_code')]:
            db.execute(f'UPDATE sources.{table} SET {column}=?', (source,))
    db.execute('CREATE TABLE public.recipe_ingredients(recipe_id TEXT,ingredient_id TEXT)')
    db.execute("INSERT INTO public.recipe_ingredients VALUES ('recipe:beans','ingredient:bean')")
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated' WHERE id='ingredient:bean'")
    db.execute('INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (?,?,?,?)',
               (OTHER, 'batch-other', generate_password_hash('synthetic-password'), 'Other synthetic'))
    own = purchase_lot(db, quantity=250)
    other = purchase_lot(db, quantity=50, account=OTHER)
    account, lot = (OTHER, other) if other_account else (ACCOUNT, own)
    if case == 'custom_classes':
        db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?',
                   (json.dumps({'inventory_storage_classes': {lot: 'short'}}), account))
    elif case == 'unknown_grams':
        db.execute("UPDATE kini_private.inventory_items SET unit='개',weight_info='{}' WHERE id=?", (lot,))
    elif case == 'expired':
        db.execute("UPDATE kini_private.inventory_items SET expires_on='2026-12-13' WHERE id=?", (lot,))
    elif case == 'empty_stock':
        db.execute('UPDATE kini_private.inventory_items SET quantity=0 WHERE account_id=?', (account,))
    elif case == 'missing_release': db.execute('DELETE FROM sources.active_data_releases')
    elif case == 'disabled_registry': db.execute("UPDATE sources.registry SET rights_status='review_required'")
    elif case == 'unpublished_pointer': db.execute("UPDATE sources.active_data_releases SET release_status='staging'")
    elif case == 'draft_release': db.execute("UPDATE sources.releases SET status='staging'")
    client, headers = http
    if other_account:
        response=client.post('/api/auth/login', json={'login_name':'batch-other','password':'synthetic-password'})
        assert response.status_code == 200
        headers={'Authorization':'Bearer '+response.json['access_token']}
    original_execute=db.execute;flights=[];batches=[]
    def observed(sql, args=()):
        flights.append('single');return original_execute(sql,args)
    db.execute=observed
    path='/api/data/inventory/recipes?view='+view
    baseline=client.get(path,headers=headers);before_flights=len(flights)
    assert baseline.status_code == 200
    flights.clear()
    def read_batch(statements):
        flights.append('batch');batches.append(statements)
        return [original_execute(sql,args) for sql,args in statements]
    db.read_batch=read_batch
    actual=client.get(path,headers=headers)
    assert actual.status_code == 200
    assert json.dumps(actual.json,sort_keys=True)==json.dumps(baseline.json,sort_keys=True)
    assert len(flights)==before_flights-1
    assert len(batches)==1 and len(batches[0])==2
    assert batches[0][0][1]==(account,) and batches[0][1][1]==(source,)
    assert all(sql.lstrip().startswith('SELECT') for sql,args in batches[0])
    if case in {'missing_release','disabled_registry','unpublished_pointer','draft_release','empty_stock','expired'}:
        # MFDS exposes catalog availability independently from matching stock.
        catalog_available = source == 'mfds_recipe' and case in {'empty_stock','expired'}
        assert actual.json == {'catalog_available':catalog_available,'ready':[],'needs_review':[]}
    else:
        assert actual.json['catalog_available'] is True
        candidates=actual.json['ready']+actual.json['needs_review']
        assert len(candidates)==1 and candidates[0]['id']=='recipe:beans'
        if case=='valid':assert bool(actual.json['ready']) is (not other_account)
    assert client.get(path).status_code==401
