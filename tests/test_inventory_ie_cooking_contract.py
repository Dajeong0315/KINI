"""I/E text references survive the complete cooking HTTP and compact JSON flows."""
import json
from uuid import uuid4
from tests.test_lg_kini_contract import db,http,ACCOUNT,PERSON,request_conditions


def test_ie_outflow_completion_retries_preserve_refs_without_second_deduction(http,db):
    client,headers=http
    db.connection.create_function('gen_random_uuid',0,lambda:'E000001')
    stock='I000001'
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info,received_at) VALUES (?,?,?,?,?,?,?,?)',(stock,ACCOUNT,'ingredient:bean','콩',200,'g','{}','2026-11-01T00:00:00+09:00'))
    recommendation=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert recommendation.status_code==201
    created=client.post('/api/cooking-sessions',json={'recommendation_request_id':recommendation.json['request_id'],'recipe_id':'recipe:beans','confirmed':True},headers=headers)
    assert created.status_code==201
    sid=created.json['id']
    body={'source':'manual','action':'stock_out','client_event_id':str(uuid4()),'detected_label':'콩','ingredient_id':'ingredient:bean','inventory_item_id':stock,'quantity_g':100,'cooking_session_id':sid}
    first=client.post('/api/data/inventory/events',json=body,headers=headers)
    assert first.status_code==201 and first.json['event_id']=='E000001'
    assert client.post('/api/data/inventory/events',json=body,headers=headers).json['event_id']=='E000001'
    path='/api/data/inventory/events/E000001/confirm'
    confirmation={k:body[k] for k in ('ingredient_id','inventory_item_id','quantity_g','cooking_session_id')}
    assert client.post(path,json=confirmation,headers=headers).status_code==200
    assert client.post(path,json=confirmation,headers=headers).status_code==200
    complete={'confirmed':True,'eaten_at':'2026-11-29T09:00:00+09:00','items':[{'member_id':PERSON,'servings':1}],'inventory_event_ids':['E000001']}
    saved=client.post('/api/cooking-sessions/'+sid+'/complete',json=complete,headers=headers)
    assert saved.status_code==201
    replay=client.post('/api/cooking-sessions/'+sid+'/complete',json=complete,headers=headers)
    assert replay.status_code==201 and replay.json['record_id']==saved.json['record_id']
    assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=?',(stock,)).fetchone()[0]==100
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==1
    event=db.execute('SELECT items FROM kini_private.inventory_events WHERE id=?',('E000001',)).fetchone()
    assert json.loads(event['items'])[0]['inventory_item_id']==stock


def test_compact_confirmation_preserves_e_refs_and_uuid_request_hash(monkeypatch):
    from copy import deepcopy
    from app.services.cooking_storage import encode_ingredients,decode_ingredients,CONFIRMATION
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_COOKING_LINE_IDS','short_v1')
    request=str(uuid4());line=str(uuid4());session=str(uuid4())
    review={'request_key':request,'payload_hash':'b'*64,'inventory_event_ids':['E000123'],
            'inventory_pending':[],'usage':[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':25,'inventory_exact':True}],
            'portions':[{'member_id':'M000001','ingredients':[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':25}]}]}
    original=[{'id':line,'ingredient_id':'ingredient:bean','name':'콩','quantity':25,'quantity_g':25,'unit':'g',CONFIRMATION:review}]
    before=deepcopy(original)
    materials,stored=encode_ingredients(original,session_id=session)
    restored=decode_ingredients(materials,stored)
    assert original==before
    assert restored[0][CONFIRMATION]==review
    assert stored['confirmation']['inventory_event_ids']==['E000123']
    assert stored['confirmation']['request_key']==request and stored['confirmation']['payload_hash']=='b'*64
