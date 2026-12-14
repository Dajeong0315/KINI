"""Compact cooking storage preserves policy facts; isolated data and no models."""
from copy import deepcopy
import json
from uuid import uuid4

import pytest
from app.services.cooking_storage import (
    CONFIRMATION, PLAN, UNMEASURED, decode_ingredients, decode_row,
    encode_ingredients, storage_values, update_ingredients,
)
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_cooking import session, dialogue_context
from app.services.pre_cooking_substitutions import stored_plan, effective_steps, fingerprint
from test_lg_kini_contract import db, http, ACCOUNT, PERSON
from test_cooking_interview import seed_cooking


def test_refs_keep_unknowns_inventory_exact_and_personal_quantities():
    identifier=str(uuid4())
    base=[{'id':'planned','ingredient_id':'ingredient:bean','name':'콩',
           'quantity_g':100,'quantity':100,'unit':'g',
           'line_index':0,'original_text':'콩 100g'}]
    base[0][UNMEASURED]=[{'id':'unknown','ingredient_id':'ingredient:salt','name':'소금',
                         'quantity_g':None,'quantity':1,'unit':'작은술'}]
    base[0][CONFIRMATION]={
        'request_key':str(uuid4()),'payload_hash':'a'*64,'changes':[],
        'usage':[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':130,'inventory_exact':False},
                 {'ingredient_id':'ingredient:tofu','name':'두부','quantity_g':50,'inventory_exact':True}],
        'portions':[{'member_id':'M000001','ingredients':[
            {'ingredient_id':'ingredient:bean','name':'콩','quantity_g':80},
            {'ingredient_id':'ingredient:tofu','name':'두부','quantity_g':50,
             'original_quantity':.25,'original_unit':'모','inventory_exact':False}]}]}
    original=deepcopy(base)
    materials,review=encode_ingredients(base,session_id=identifier)
    assert base==original
    assert all(set(line)=={'id','ingredient_id','name','grams','input'} for line in materials)
    assert review['confirmation']['usage'][0]['inventory_exact'] is False
    assert review['unmeasured_lines']==['unknown']
    unknown=next(line for line in materials if line['id']=='unknown')
    assert unknown['grams'] is None and unknown['input']=={'quantity':1,'unit':'작은술'}
    restored=decode_ingredients(materials,review)
    assert len(restored)==1  # Confirmed-only tofu is not part of the original planned recipe.
    assert restored[0][CONFIRMATION]==original[0][CONFIRMATION]
    assert restored[0][UNMEASURED]==original[0][UNMEASURED]
    second_materials,second_review=encode_ingredients(restored,session_id=identifier)
    assert second_review==review
    assert {line['id'] for line in second_materials}=={line['id'] for line in materials}


def test_confirmed_plan_hash_is_stable_and_raw_review_never_leaks():
    facts=[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':100}]
    plan={'steps':['익히기'],'ingredients_hash':fingerprint(facts),'planned_servings':1,
          'nutrition_per_serving':{'energy_kcal':100},'evidence':{'public_title':'콩 조리'}}
    original=[{**facts[0],'id':'line','quantity':100,'unit':'g',PLAN:plan}]
    materials,review=encode_ingredients(original,session_id='cook')
    row=decode_row({'id':'cook','ingredients':materials,'review':review,'planned_servings':1})
    assert 'review' not in row
    assert stored_plan(row)==plan
    assert effective_steps(row)==['익히기']
    row['ingredients'][0]['quantity_g']=90
    assert effective_steps(row)==[]


def test_legacy_storage_is_untouched_and_compact_update_is_atomic(monkeypatch):
    lines=[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':100}]
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    assert len(storage_values(lines))==1
    assert json.loads(storage_values(lines)[0])==lines
    calls=[]
    class Database:
        def execute(self,sql,args): calls.append((sql,args))
    repo=type('Repo',(),{'db':Database(),'account_id':'H000001'})()
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    update_ingredients(repo,'cook',lines,completed=True)
    assert len(calls)==1 and 'review=?::jsonb' in calls[0][0]
    assert "status='completed'" in calls[0][0]
    assert calls[0][1][-2:]==('H000001','cook')
    assert set(json.loads(calls[0][1][0])[0])=={'id','ingredient_id','name','grams','input'}


@pytest.mark.parametrize('bad',[{'line_id':'missing'}, {'line_id':'line','grams':-1},
                                 {'line_id':'line','grams':float('nan')}])
def test_invalid_confirmation_reference_cannot_invent_materials(bad):
    lines=[{'id':'line','ingredient_id':'ingredient:bean','name':'콩','grams':100,'input':None}]
    with pytest.raises(ValueError):
        decode_ingredients(lines,{'confirmation':{'usage':[bad],'portions':[]}})


@pytest.mark.parametrize('short_mode', [False, True])
@pytest.mark.parametrize('nonce_mode', ['legacy_uuid', 'n23_v1'])
def test_compact_change_review_eat_and_replays_use_the_same_business_data(http,db,monkeypatch,short_mode,nonce_mode):
    from app.services import lg_kini_cooking_review as service
    from app.services.private_nonces import runtime_key
    monkeypatch.setenv('KINI_SERVER_NONCES',nonce_mode)
    client,headers=http
    cooking=seed_cooking(db,client,headers)
    db.execute("ALTER TABLE kini_private.cooking_sessions ADD COLUMN review TEXT DEFAULT '{}'")
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_COOKING_LINE_IDS','short_v1' if short_mode else '')
    deductions=[]
    monkeypatch.setattr(service,'deduct_known_usage',lambda *args:(deductions.append(args) or ([],[])))
    path='/api/cooking-sessions/'+cooking['id']
    changed=client.post(path+'/ingredients',headers=headers,json={'ingredient':'콩','quantity_g':90})
    assert changed.status_code==200,changed.json
    stored=db.execute('SELECT ingredients,review FROM kini_private.cooking_sessions WHERE id=?',(cooking['id'],)).fetchone()
    assert json.loads(stored['ingredients'])[0]['grams']==90
    assert 'quantity_g' not in json.loads(stored['ingredients'])[0]
    if short_mode:
        assert json.loads(stored['ingredients'])[0]['id']=='L001'
        assert runtime_key(json.loads(stored['review'])['line_keys']['L001'])==changed.json['ingredients'][0]['id']
    assert 'review' not in changed.json
    draft=session(Repository(db,ACCOUNT),cooking['id'])
    body={'confirmed':True,'request_id':str(uuid4()),
          'context_version':dialogue_context(Repository(db,ACCOUNT),draft)['version'],
          'capture':{'phase':'review','participant_ids':[PERSON]}}
    saved=client.post(path+'/review',headers=headers,json=body)
    assert saved.status_code==200,saved.json
    assert client.post(path+'/review',headers=headers,json=body).json['replayed']
    assert len(deductions)==1
    row=db.execute('SELECT ingredients,review FROM kini_private.cooking_sessions WHERE id=?',(cooking['id'],)).fetchone()
    confirmation=json.loads(row['review'])['confirmation']
    assert all('line_id' in line and 'name' not in line for line in confirmation['usage'])
    assert client.get(path,headers=headers).json['cooking_review']['usage'][0]['quantity_g']==90
    meal={'confirmed':True,'request_id':str(uuid4()),'eaten_at':'2026-12-07T12:00:00+09:00'}
    eaten=client.post(path+'/eat',headers=headers,json=meal)
    assert eaten.status_code==201,eaten.json
    assert client.post(path+'/eat',headers=headers,json=meal).json['replayed']
    assert len(deductions)==1
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==1
    loaded=client.get(path,headers=headers).json
    assert loaded['cooking_review']['meal_record_ids']==eaten.json['record_ids']



def test_member_deletion_clears_compact_review_and_preserves_shared_unknown_material(monkeypatch):
    from app.services import private_deletion as deletion
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    lines=[{'id':'planned','ingredient_id':'ingredient:bean','name':'콩','quantity_g':100,
            CONFIRMATION:{'participant_ids':['M000001','M000002'],
                'usage':[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':100}],
                'portions':[{'member_id':'M000001','name':'삭제 대상','ingredients':[]},
                            {'member_id':'M000002','name':'남은 가족','ingredients':[]}]},
            UNMEASURED:[{'id':'unknown','ingredient_id':'ingredient:salt','name':'소금','quantity_g':None}]}]
    materials,review=encode_ingredients(lines,session_id='cook')
    snapshot={'meals':[],'external':[],
        'recommendations':[{'id':'RC000001','participant_ids':['M000001','M000002'],
                            'conditions':{'meal_type':'dinner','menu':{'name':None,'cuisine':'chinese'},
                                          'ingredient_rules':[],'purchase_allowed':False,'cook_time_limit_minutes':None,
                                          'nutrition_focus':[],'excluded_catalog_recipe_ids':[],'target_recipe_id':None}}],
        'cooking':[{'id':'cook','recommendation_id':'RC000001','status':'active',
                    'ingredients':materials,'review':review}]}
    calls=[]
    class Database:
        def execute(self,sql,args=()):
            calls.append((sql,args))
            return type('Cursor',(),{'rowcount':1})()
    repo=type('Repo',(),{'db':Database(),'account_id':'H000001',
                         '_deletion_member_snapshot':('M000001',snapshot)})()
    monkeypatch.setattr(deletion,'exists',lambda *args:False)
    monkeypatch.setattr(deletion,'erase',lambda *args:None)
    deletion.remove_member(repo,'M000001')
    query,params=next(call for call in calls if call[0].startswith('UPDATE kini_private.cooking_sessions'))
    assert 'review=?::jsonb' in query and 'recommendation_id=NULL' in query
    stored_lines,stored_review=json.loads(params[0]),json.loads(params[1])
    assert {line['id'] for line in stored_lines}=={'planned','unknown'}
    assert next(line for line in stored_lines if line['id']=='unknown')['grams'] is None
    assert 'confirmation' not in stored_review and 'plan' not in stored_review
    assert 'M000001' not in params[1] and '삭제 대상' not in params[1]
    rec=next(call for call in calls if call[0].startswith('UPDATE kini_private.recommendations'))
    conditions=json.loads(rec[1][1])
    assert conditions['menu']['cuisine']=='chinese' and 'participant_ids' not in conditions


def test_em_member_cleanup_uses_text_ids_and_preserves_other_participants(monkeypatch):
    from app.services import private_deletion as deletion
    calls=[]; erased=[]; saved=[]
    class Database:
        is_postgres=True
        def execute(self,sql,args):
            calls.append((sql,args));return type('Cursor',(),{'rowcount':1})()
    repo=type('Repo',(),{'db':Database(),'account_id':'H000001'})()
    monkeypatch.setattr(deletion,'settings',lambda repo:{})
    monkeypatch.setattr(deletion,'save_settings',lambda repo,value:saved.append(value))
    monkeypatch.setattr(deletion,'erase',lambda *args:erased.append(args))
    deletion.remove_member_external(repo,'M000001',[{'meal_id':'EM000001'}])
    assert 'meal_id::text=ANY(?::text[])' in calls[0][0]
    assert calls[0][1]==('H000001','M000001',['EM000001'])
    assert 'NOT EXISTS' in erased[0][2]
    assert saved[0][deletion.STATE]['requests']==['EM000001']


def test_short_line_ids_preserve_wire_and_frozen_hashes_across_reorder_and_delete(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_COOKING_LINE_IDS','short_v1')
    wire1,wire2,wire3=map(str,[uuid4(),uuid4(),uuid4()])
    plan={'approved':True,'ingredients_hash':'a'*64,'context':{'line_id':wire1}}
    original=[{'id':wire1,'ingredient_id':'ingredient:bean','name':'콩','quantity_g':100,
               'quantity':100,'unit':'g',PLAN:plan},
              {'id':wire2,'ingredient_id':'ingredient:salt','name':'소금','quantity_g':None,
               'quantity':1,'unit':'작은술'}]
    legacy,old_review=encode_ingredients(original,session_id='cook',short_ids=False)
    stored,review=encode_ingredients(decode_ingredients(legacy,old_review),session_id='cook',
        previous_ingredients=legacy,previous_review=old_review)
    assert [x['id'] for x in stored]==['L001','L002']
    assert review['line_keys']=={'L001':wire1,'L002':wire2}
    assert review['plan']==plan
    assert decode_ingredients(stored,review)==decode_ingredients(legacy,old_review)
    # Reordering retains each row identity; deleting L001 never assigns it to another row.
    runtime=decode_ingredients(stored,review)
    reordered,next_review=encode_ingredients(list(reversed(runtime)),session_id='cook',
        previous_ingredients=stored,previous_review=review)
    assert [x['id'] for x in reordered]==['L002','L001']
    runtime=decode_ingredients(reordered,next_review)
    runtime=[x for x in runtime if x['id']!=wire1]
    runtime.append({'id':wire3,'ingredient_id':'ingredient:tofu','name':'두부','quantity_g':50})
    final,final_review=encode_ingredients(runtime,session_id='cook',previous_ingredients=reordered,
        previous_review=next_review)
    assert [x['id'] for x in final]==['L002','L003']
    assert final_review['line_keys']['L001']==wire1
    assert final_review['line_keys']['L003']==wire3
    assert decode_ingredients(final,final_review)[0]['id']==wire2
    assert all('line_keys' not in x for x in decode_ingredients(final,final_review))


def test_short_confirmation_line_refs_and_personal_quantities_roundtrip(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_COOKING_LINE_IDS','short_v1')
    identifier=str(uuid4())
    original=[{'id':identifier,'ingredient_id':'ingredient:bean','name':'콩','quantity_g':100,
      CONFIRMATION:{'payload_hash':'b'*64,'request_key':str(uuid4()),
       'usage':[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':120,'inventory_exact':False}],
       'portions':[{'member_id':'M000001','ingredients':[{'ingredient_id':'ingredient:bean',
          'name':'콩','quantity_g':80}]}]}}]
    old,old_review=encode_ingredients(original,session_id='cook',short_ids=False)
    new,review=encode_ingredients(decode_ingredients(old,old_review),session_id='cook',
        previous_ingredients=old,previous_review=old_review)
    assert new[0]['id']=='L001'
    assert review['confirmation']['usage'][0]['line_id']=='L001'
    assert review['confirmation']['portions'][0]['ingredients'][0]['line_id']=='L001'
    assert review['confirmation']['payload_hash']=='b'*64
    assert decode_ingredients(new,review)==decode_ingredients(old,old_review)


def test_short_lines_use_session_scoped_mapping_and_reject_missing_alias(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_COOKING_LINE_IDS','short_v1')
    line=[{'ingredient_id':'ingredient:bean','name':'콩','quantity_g':100}]
    one,first=encode_ingredients(line,session_id='cook-one')
    two,second=encode_ingredients(line,session_id='cook-two')
    assert one[0]['id']==two[0]['id']=='L001'
    assert first['line_keys']!=second['line_keys']
    with pytest.raises(ValueError):
        encode_ingredients(line,session_id='cook-one',previous_ingredients=one,previous_review={})


def test_ambiguous_short_wire_aliases_fail_before_material_selection():
    wire=str(uuid4())
    lines=[{'id':'L001','ingredient_id':'ingredient:bean','name':'콩','grams':100,'input':None},
           {'id':'L002','ingredient_id':'ingredient:salt','name':'소금','grams':1,'input':None}]
    with pytest.raises(ValueError):
        decode_ingredients(lines,{'line_keys':{'L001':wire,'L002':wire}})
    with pytest.raises(ValueError):
        decode_ingredients(lines,{'line_keys':{'L001':wire}})
