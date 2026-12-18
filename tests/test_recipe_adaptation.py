"""Isolated SQL/API flow, simulated model and search. No paid or business writes."""
from copy import deepcopy
import json
import re
from uuid import uuid4
import pytest
from test_lg_kini_contract import db, http, ACCOUNT, PERSON, request_conditions
from test_pre_cooking_substitutions import setup, Cache, Inspector
from app.services import pre_cooking_substitutions as feature
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_cooking import dialogue_context
from app.services.recipe_adaptation import AdaptationUnavailable, check_composition


class DraftModel:
    def __init__(self, source, target, dish):
        self.source,self.target,self.dish=source,target,dish
        self.payloads=[]
    def pre_cooking_leads(self, payload):
        self.payloads.append(deepcopy(payload))
        return {'candidates':[{'target_term':self.target,'role_compatible':True,'method_compatible':True,
            'texture_similarity':'different','comparison':'식감과 가열 시간이 달라집니다.'}]},{}
    def pre_cooking_evidence(self, payload):
        self.payloads.append(deepcopy(payload))
        quote=payload['sources'][0]['snippet']
        return {'role_compatible':True,'method_compatible':True,'texture_similarity':'different',
            'comparison':'다른 식감으로 조리 시간을 조정합니다.',
            'claims':[{'kind':kind,'source_code':'source_1','quote':quote} for kind in ('same_dish','retained_core')]},{}
    def adapt_recipe(self,payload):
        self.payloads.append(deepcopy(payload))
        foods=payload['alternative_recipe']['ingredients']
        servings=float(re.search(r'planned recipe servings ([0-9.]+)',payload['ingredients'][0]).group(1))
        code=lambda name:next(f.split(':',1)[0] for f in foods if f.split('|')[0].strip().endswith(': '+name))
        return {'role_compatible':True,'method_compatible':True,'compatibility_reason':'합성 공개 조리 근거에 따른 역할/가열 조정', 'servings':servings,'cook_time_minutes':22,'ingredients':[
            {'source_index':0,'food_code':code(self.target),'quantity_g':70*servings,
             'preparation':'생 재료의 가식부를 씻어 1cm로 손질합니다.','reason':'대체 식품의 수분과 조리 역할을 반영한 AI 제안'},
            {'source_index':1,'food_code':code('쌀'),'quantity_g':100*servings,
             'preparation':'원본과 동일하게 준비합니다.','reason':'원본 유지'}],
            'steps':[f'{self.target} {70*servings:g}g을 중불에서 5분간 중심까지 익힙니다.',
                     '쌀을 넣어 원본 순서대로 3분 더 조리합니다.'],
            'texture_change':'원본과 식감이 다르며 가열 시간은 AI 추정입니다.'},{}


class RecipeSearch:
    def __init__(self,target,dish):self.target,self.dish=target,dish
    def replacement_evidence(self,*args):
        return {'sources':[{'url':'https://www.10000recipe.com/recipe/12345',
            'title':self.target+self.dish,'snippet':self.target+self.dish+'. '+self.target+'와 쌀을 넣어 조리합니다.'}]}


@pytest.fixture(params=[('새우','닭고기','볶음밥','protein'),('달걀','감자전분','전','binder'),('우유','두유','수프','dairy')])
def generic_case(setup,db,request):
    client,headers,_,cache,*_=setup
    source,target,dish,category=request.param
    for iid,name in [('shrimp',source),('chicken',target)]:
        db.execute('UPDATE public.ingredients SET name=?,category=? WHERE id=?',(name,category,'ingredient:'+iid))
    # A genuine nutrient change, independently computed from catalog facts.
    db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',(json.dumps({
        '기준량':100,'기준단위':'g','열량_kcal':200,'단백질_g':15,'탄수화물_g':20,'지방_g':4,'나트륨_mg':50}), 'ingredient:chicken'))
    for rid,food,name in [('shrimp','shrimp',source),('chicken','chicken',target)]:
        row=db.execute('SELECT ingredients FROM public.recipes WHERE id=?',('recipe:'+rid,)).fetchone()
        lines=json.loads(row[0]);lines[0]['이름']=name
        db.execute('UPDATE public.recipes SET name=?,ingredients=?,ingredients_text=?,cooking=? WHERE id=?',
            (name+dish,json.dumps(lines),name+' 100g, 쌀 200g',json.dumps({'조리단계':[{'설명':name+'와 쌀을 조리합니다.'}]}),'recipe:'+rid))
    db.execute('UPDATE kini_private.members SET allergies=?,profile=? WHERE id=?',
        (json.dumps([source]),json.dumps({'habitual_servings':1}),PERSON))
    model=DraftModel(source,target,dish)
    client.application.config.update(B_RANKING_CLIENT=model,B_PUBLIC_FOOD_SEARCH=RecipeSearch(target,dish))
    response=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert response.status_code==201,response.json
    return client,headers,response.json['request_id'],cache,model,source,target


def get_plan(case):
    client,headers,rid,*_=case
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
    result=client.post(path,json=body,headers=headers)
    for _ in range(16):
        assert result.status_code==200,result.json
        if result.json['status']!='research_required':break
        result=client.post(path,json={**body,'stage':result.json['next_stage'],'work_token':result.json['work_token']},headers=headers)
    assert result.json['status']=='substitutions_available',result.json
    return client.post(path+'/preview',json={'recipe_id':'recipe:shrimp',
        'selection_token':result.json['candidates'][0]['selection_token']},headers=headers)


def test_generic_ai_draft_to_cooking_voice_review_and_meal(generic_case,db):
    client,headers,rid,cache,model,source,target=generic_case
    result=get_plan(generic_case)
    assert result.status_code==200,result.json
    plan=result.json
    assert plan['requires_confirmation'] is False
    assert plan['ingredients'][0]['name']==target
    assert plan['ingredients'][0]['quantity_g']==70
    assert plan['ingredients'][0]['quantity_basis']=='ai_adjustment'
    assert '70g' in plan['steps'][0] and '140g' not in plan['steps'][0]
    assert plan['ingredients'][1]['quantity_g']==100
    compare=plan['nutrition_comparison']
    assert compare['after']['per_serving']['energy_kcal']==240
    assert compare['before']['per_serving']['energy_kcal']==150
    assert compare['after']['per_serving']['fiber_g'] is None
    assert compare['after']['total']['energy_kcal']==240
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==0
    assert db.execute('SELECT count(*) FROM kini_private.inventory_events').fetchone()[0]==0
    body={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,'confirmation_token':plan['confirmation_token']}
    started=client.post('/api/cooking-sessions',headers=headers,json=body)
    assert started.status_code==201,started.json
    assert started.json['steps']==plan['steps']
    assert started.json['nutrition_per_serving']==plan['nutrition_per_serving']
    assert dialogue_context(Repository(db,ACCOUNT),started.json)['steps']==plan['steps']
    cache.values.clear()
    assert client.post('/api/cooking-sessions',headers=headers,json=body).json['id']==started.json['id']
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==1
    lot=str(uuid4())
    db.execute('INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info,received_at) VALUES (?,?,?,?,?,?,?,?)',
        (lot,ACCOUNT,'ingredient:chicken',target,200,'g','{}','2026-12-08T12:00:00+09:00'))
    outflow={'source':'manual','action':'stock_out','client_event_id':str(uuid4()),'detected_label':target,
        'ingredient_id':'ingredient:chicken','inventory_item_id':lot,'quantity_g':70,'cooking_session_id':started.json['id']}
    event=client.post('/api/data/inventory/events',headers=headers,json=outflow)
    assert event.status_code==201,event.json
    assert client.post('/api/data/inventory/events',headers=headers,json=outflow).json['event_id']==event.json['event_id']
    confirmation={k:outflow[k] for k in ('ingredient_id','inventory_item_id','quantity_g','cooking_session_id')}
    route='/api/data/inventory/events/'+event.json['event_id']+'/confirm'
    assert client.post(route,headers=headers,json=confirmation).status_code==200
    assert client.post(route,headers=headers,json=confirmation).status_code==200
    assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=?',(lot,)).fetchone()[0]==130
    # Existing review/outflow/meal path receives the changed ingredient IDs and grams.
    path='/api/cooking-sessions/'+started.json['id']
    state=client.post(path+'/dialogue',headers=headers,json={'request_id':'start','purpose':'change_tracking','action':'start'}).json['state']
    state=client.post(path+'/dialogue',headers=headers,json={'request_id':'end','purpose':'change_tracking','action':'complete','state':state}).json['state']
    review=client.post(path+'/review',headers=headers,json={'confirmed':True,'request_id':str(uuid4()),'context_version':state['context_version'],'capture':state['capture']})
    assert review.status_code==200,review.json
    assert review.json['review']['portions'][0]['nutrition']==plan['nutrition_per_serving']
    saved=client.post(path+'/eat',headers=headers,json={'confirmed':True,'request_id':str(uuid4()),'eaten_at':'2026-12-08T12:00:00+09:00'})
    assert saved.status_code==201,saved.json
    text=json.dumps(model.payloads,ensure_ascii=False)
    assert ACCOUNT not in text and PERSON not in text and 'allergies' not in text
    assert db.execute("SELECT ingredients_text FROM public.recipes WHERE id='recipe:shrimp'").fetchone()[0].startswith(source)


@pytest.mark.parametrize('failure',['profile_change','candidate_conflict','missing_nutrition','compound_unknown','compound_conflict'])
def test_fail_closed_generic_cases(generic_case,db,failure):
    client,headers,rid,cache,model,source,target=generic_case
    if failure=='missing_nutrition':
        db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',('{}','ingredient:chicken'))
    if failure in {'compound_unknown','compound_conflict'}:
        details={'compound':True}
        if failure=='compound_conflict':details.update(composition_status='verified',composition_source='synthetic-label',component_ingredient_ids=['ingredient:shrimp'])
        db.execute('UPDATE public.ingredients SET details=? WHERE id=?',(json.dumps(details),'ingredient:rice'))
    if failure=='candidate_conflict':
        db.execute('UPDATE kini_private.members SET allergies=?',(json.dumps([source,target]),))
    if failure=='profile_change':
        plan=get_plan(generic_case).json
        db.execute('UPDATE kini_private.members SET allergies=?',(json.dumps([source,target]),))
        response=client.post('/api/cooking-sessions',headers=headers,json={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,'confirmation_token':plan['confirmation_token']})
        assert response.status_code==400
    else:
        path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
        body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
        response=client.post(path,json=body,headers=headers)
        for _ in range(16):
            if response.json['status']!='research_required':break
            response=client.post(path,json={**body,'stage':response.json['next_stage'],'work_token':response.json['work_token']},headers=headers)
        assert response.json['status'] in {'no_verified_substitution','substitution_unavailable'},response.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_demo_allows_unknown_composition_but_still_blocks_known_allergen(generic_case,db,monkeypatch):
    client,headers,rid,*_=generic_case
    monkeypatch.setenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION','1')
    db.execute('UPDATE public.ingredients SET details=? WHERE id=?',
               (json.dumps({'compound':True}),'ingredient:rice'))
    plan=get_plan(generic_case)
    assert plan.status_code==200,plan.json
    started=client.post('/api/cooking-sessions',headers=headers,json={
        'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,
        'confirmation_token':plan.json['confirmation_token']})
    assert started.status_code==201,started.json
    db.execute('UPDATE public.ingredients SET details=? WHERE id=?',
               (json.dumps({'compound':True,
                            'component_ingredient_ids':['ingredient:shrimp']}),'ingredient:rice'))
    repo=Repository(db,ACCOUNT)
    ctx=feature.context(repo,rid,'recipe:chicken')
    with pytest.raises(AdaptationUnavailable) as error:
        check_composition(repo,ctx,ctx['recipe'])
    assert error.value.code=='family_condition_conflict'


def test_official_database_recipe_reuses_evidence_and_rechecks_version(generic_case,db):
    client,headers,rid,cache,model,*_=generic_case
    db.execute("UPDATE public.recipes SET external_id='12345' WHERE id='recipe:chicken'")
    class NoSearch:
        def replacement_evidence(self,*args):raise AssertionError('DB evidence must precede paid search')
    client.application.config['B_PUBLIC_FOOD_SEARCH']=NoSearch()
    result=get_plan(generic_case)
    assert result.status_code==200,result.json
    plan=result.json
    assert plan['adaptation']['database_reference']['id']=='recipe:chicken'
    assert len(model.payloads)==1  # Adaptation only; no lead/evidence model calls.
    repeated=get_plan(generic_case)
    assert repeated.status_code==200 and repeated.json['steps']==plan['steps']
    assert repeated.json['ingredients']==plan['ingredients']
    assert len(model.payloads)==1  # A repeat selection must not spend another call.
    db.execute("UPDATE public.recipes SET cooking='{}' WHERE id='recipe:chicken'")
    started=client.post('/api/cooking-sessions',headers=headers,json={
        'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,
        'confirmation_token':plan['confirmation_token']})
    assert started.status_code==400,started.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_binary_public_provenance_digest_binds_without_exposing_bytes():
    value=b'public-database-byte-digest'
    assert feature.fingerprint(value)==feature.fingerprint(memoryview(value))
    assert feature.fingerprint(value)!=feature.fingerprint(value+b'changed')


def test_another_selected_family_members_allergy_vetoes_replacement(generic_case,db):
    client,headers,_,cache,model,source,target=generic_case
    other=str(uuid4())
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age,allergy_status,allergies) VALUES (?,?,?,?,?,?)',
        (other,ACCOUNT,'Synthetic second family member',35,'declared',json.dumps([target])))
    response=client.post('/api/recommendations',headers=headers,json={**request_conditions(),'participant_ids':[PERSON,other]})
    assert response.status_code==201,response.json
    rid=response.json['request_id']
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
    result=client.post(path,json=body,headers=headers)
    for _ in range(16):
        if result.json['status']!='research_required':break
        result=client.post(path,json={**body,'stage':result.json['next_stage'],'work_token':result.json['work_token']},headers=headers)
    assert not result.json['candidates'],result.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_unique_nutrition_reference_exposes_actual_form_to_model_and_user(generic_case,db,monkeypatch):
    client,headers,rid,cache,model,source,target=generic_case
    from app.services import pre_cooking_preparation as preparation
    db.execute("UPDATE public.ingredients SET nutrition='{}' WHERE id='ingredient:chicken'")
    option={'name':target+' 생것','source':'mfds_food_csv','release_id':'synthetic-food-release','food_id':'synthetic-food-1',
        'basis_amount':100,'basis_unit':'g','nutrition':{'energy_kcal':180,'protein_g':15,'carbohydrate_g':10,'fat_g':7,'sodium_mg':20}}
    monkeypatch.setattr(preparation,'food_options',lambda repo,row:[option] if row['id']=='ingredient:chicken' else [])
    result=get_plan(generic_case)
    assert result.status_code==200,result.json
    reference=result.json['ingredients'][0]['nutrition_reference']
    assert reference['food_form']==option['name'] and reference['food_id']==option['food_id']
    assert any('DB form: '+option['name'] in value for value in model.payloads[-1]['alternative_recipe']['ingredients'])
    assert result.json['nutrition_per_serving']['energy_kcal']==226


@pytest.mark.parametrize('failure',['unknown_food','missing_line','hidden_allergen','invalid_quantity','role_unverified','step_mass_exceeds_total'])
def test_model_draft_cannot_bypass_server_validation(generic_case,db,failure):
    client,headers,rid,cache,model,source,*_=generic_case
    original=model.adapt_recipe
    def broken(payload):
        raw,stats=original(payload)
        if failure=='unknown_food':raw['ingredients'][0]['food_code']='food_999'
        elif failure=='missing_line':raw['ingredients'].pop()
        elif failure=='hidden_allergen':raw['steps'].append(source+'를 다시 넣습니다.')
        elif failure=='role_unverified':raw['role_compatible']=False
        elif failure=='step_mass_exceeds_total':raw['steps'][0]=raw['steps'][0].replace('70g','700g')
        else:raw['ingredients'][0]['quantity_g']=float('nan')
        return raw,stats
    model.adapt_recipe=broken
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
    result=client.post(path,json=body,headers=headers)
    for _ in range(16):
        if result.json['status']!='research_required':break
        result=client.post(path,json={**body,'stage':result.json['next_stage'],'work_token':result.json['work_token']},headers=headers)
    assert result.json['status'] in {'substitution_unavailable','no_verified_substitution'},result.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
