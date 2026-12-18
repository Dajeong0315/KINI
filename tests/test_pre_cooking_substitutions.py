"""Synthetic public recipes/evidence; no production data or external API calls."""
from copy import deepcopy
import json
from uuid import uuid4
import pytest

from test_lg_kini_contract import db, http, ACCOUNT, PERSON, OTHER, RELEASE, request_conditions
from app.services import pre_cooking_substitutions as subject
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_cooking import dialogue_context
from app.services.lg_kini_cooking import meal_menu_name
from app.services.substitution_search import SearchUnavailable, TavilyPublicFoodSearch


class Cache:
    def __init__(self): self.values={}
    def get(self,key): return self.values.get(key)
    def set(self,key,value,ttl): self.values[key]=value


class Inspector:
    def __init__(self): self.payloads=[]
    def inspect(self,payload): self.payloads.append(deepcopy(payload)); return True


class Planner:
    def __init__(self): self.payloads=[]
    def pre_cooking_leads(self,payload):
        self.payloads.append(payload)
        return {'candidates':[{'target_term':'닭고기','role_compatible':True,'method_compatible':True,
            'texture_similarity':'similar','comparison':'공개 조리 역할 비교'}]},{}
    def pre_cooking_evidence(self,payload):
        self.payloads.append(payload)
        return assessment(),{}


TEXT='볶음밥에서 새우 대신 닭고기를 사용합니다. 익힌 새우와 닭고기의 식감은 비슷합니다. 닭고기와 쌀을 볶아 만듭니다.'
def assessment():
    return {'role_compatible':True,'method_compatible':True,'texture_similarity':'similar','comparison':'모델 비교 의견',
        'claims':[{'kind':kind,'source_code':'source_1','quote':TEXT} for kind in
                  ('same_dish','retained_core','direct_substitution','texture')]}


class Search:
    def __init__(self): self.calls=[]
    def replacement_evidence(self,*args):
        self.calls.append(args[:3])
        return {'sources':[{'url':'https://www.10000recipe.com/recipe/12345','title':'합성 닭고기 볶음밥','snippet':TEXT}]}


def test_peanut_udon_offers_published_menu_change_without_swap_claim(monkeypatch):
    facts={'기준량':100,'기준단위':'g','열량_kcal':100,'단백질_g':10,'탄수화물_g':10,
           '지방_g':2,'나트륨_mg':10}
    catalog={key:{'id':key,'name':name,'category':category,'nutrition':facts}
             for key,name,category in [('noodle','우동면','grain'),('peanut','땅콩버터','dairy'),
                                        ('tuna','고추참치','protein'),('onion','양파','vegetable')]}
    original={'id':'10000recipe:original','name':'땅콩버터 볶음우동','servings':1,
              'ingredients':[{'ingredient_id':'noodle','name':'우동면','quantity_g':100},
                             {'ingredient_id':'peanut','name':'땅콩버터','quantity_g':16}],
              'steps':['우동면과 땅콩버터를 섞는다.']}
    alternative={'id':'10000recipe:6934543','name':'고추참치 볶음우동','servings':1,
                 'servings_status':'source_confirmed',
                 'ingredients':[{'ingredient_id':'noodle','name':'우동면','quantity_g':100},
                                {'ingredient_id':'tuna','name':'고추참치','quantity_g':50},
                                {'ingredient_id':'onion','name':'양파','quantity_g':20}],
                 'steps':['양파와 고추참치를 볶고 우동면을 넣는다.']}
    checked=[]
    def validate(repo,ctx,recipe,**kwargs):
        if not kwargs: raise ValueError('필수 재료 누락')
        checked.append(recipe['id'])
        assert all('땅콩' not in line['name'] for line in recipe['ingredients'])
        assert kwargs['family_source_id']=='peanut'
    monkeypatch.setattr(subject,'validate_final',validate)
    ctx={'recipe':original,'recipes':[original,alternative],'ingredients':catalog,'allow_pending':False,
         'recommendation':{'conditions':{'required_ingredients':['땅콩']}}}
    items=subject.variants(object(),ctx,'peanut')
    assert len(items)==1 and items[0]['menu_alternative'] is True
    assert items[0]['variant']['id']==alternative['id'] and items[0]['target_name'].startswith('메뉴 변경:')
    assert checked and set(checked)=={alternative['id']}
    assert subject.original_only_requirements(ctx,'peanut')=={'땅콩'}


def test_alternative_recipe_search_uses_target_without_forcing_allergen_co_use(monkeypatch):
    queries=[];search=TavilyPublicFoodSearch(cache=Cache())
    monkeypatch.setattr(search,'_search',lambda query,**kwargs:queries.append(query) or {'sources':[]})
    search.replacement_evidence('새우볶음밥','새우','오징어',Inspector())
    assert 'squid' in queries[-1] and 'shrimp' not in queries[-1]
    search.replacement_evidence('새우볶음밥','새우','오징어',Inspector(),evidence_kind='direct_substitution')
    assert 'squid' in queries[-1] and 'shrimp' in queries[-1]


def test_recipe_heading_and_core_step_are_bound_within_same_document_only(setup,db):
    ctx=subject.context(Repository(db,ACCOUNT),setup[2],'recipe:shrimp')
    item=subject.variants(Repository(db,ACCOUNT),ctx,'ingredient:shrimp','닭고기')[0]
    text='닭고기볶음밥. 쌀을 넣고 볶습니다.'
    value=assessment();value['texture_similarity']='unknown';value['claims']=[
        {'kind':'same_dish','source_code':'source_1','quote':'닭고기볶음밥'},
        {'kind':'retained_core','source_code':'source_1','quote':'쌀을 넣고 볶습니다.'}]
    found={'sources':[{'url':'https://www.10000recipe.com/recipe/12345','title':'합성 닭고기볶음밥','snippet':text}]}
    assert subject.verify_evidence(ctx,'ingredient:shrimp',item,found,value)['application_basis']=='verified_alternative_recipe'
    found['sources'].append({'url':'https://www.10000recipe.com/recipe/23456','title':'별도 일반 글','snippet':'쌀을 넣고 볶습니다.'})
    value['claims'][1]['source_code']='source_2'
    with pytest.raises(ValueError):subject.verify_evidence(ctx,'ingredient:shrimp',item,found,value)


@pytest.fixture
def setup(http,db):
    client,headers=http
    facts={'기준량':100,'기준단위':'g','열량_kcal':100,'단백질_g':10,'탄수화물_g':10,
           '지방_g':2,'나트륨_mg':10,'식이섬유_g':1}
    for iid,name,category in [('shrimp','새우','protein'),('chicken','닭고기','protein'),('rice','쌀','grain'),('yogurt','요거트','dairy')]:
        db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',('ingredient:'+iid,name,category,json.dumps(facts),'{}','refrigerated'))
    def recipe(iid,name,protein,steps):
        rows=[{'식자재ID':'ingredient:'+protein,'이름':{'shrimp':'새우','chicken':'닭고기','yogurt':'요거트'}[protein],'중량_g':100,'연결상태':'이름 일치'},
              {'식자재ID':'ingredient:rice','이름':'쌀','중량_g':200,'연결상태':'이름 일치'}]
        db.execute('INSERT INTO public.recipes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',('recipe:'+iid,RELEASE,'source-'+iid,name,'밥',
            json.dumps({'기준량':1,'기준단위':'serving','열량_kcal':200,'단백질_g':20,'탄수화물_g':20,'지방_g':4,'나트륨_mg':50}),
            json.dumps(rows),json.dumps({'조리단계':[{'설명':s} for s in steps]}),2,20,None,
            ', '.join(i['이름']+' '+str(i['중량_g'])+'g' for i in rows),None))
    recipe('shrimp','새우볶음밥','shrimp',['새우와 쌀을 볶습니다.'])
    recipe('chicken','닭고기볶음밥','chicken',['닭고기를 익힙니다.','쌀을 넣고 볶습니다.'])
    recipe('yogurt','요거트볶음밥','yogurt',['요거트와 쌀을 섞습니다.'])
    db.execute("UPDATE kini_private.members SET allergy_status='declared',allergies=?",(json.dumps(['새우']),))
    response=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert response.status_code==201
    request_id=response.json['request_id']
    cache=Cache(); inspector=Inspector();planner=Planner();search=Search()
    client.application.config.update(B_PRE_COOKING_CACHE=cache,B_RANKING_INSPECTOR=inspector,B_RANKING_CLIENT=planner,B_PUBLIC_FOOD_SEARCH=search)
    return client,headers,request_id,cache,inspector,planner,search


def research(setup):
    client,headers,rid,*_=setup
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
    first=client.post(path,json=body,headers=headers)
    assert first.status_code==200,first.json
    assert first.json['status']=='research_required',first.json
    second=client.post(path,json={**body,'stage':'suggest','work_token':first.json['work_token']},headers=headers)
    assert second.status_code==200,second.json
    assert second.json['status']=='research_required',second.json
    third=client.post(path,json={**body,'stage':'verify','work_token':second.json['work_token']},headers=headers)
    assert third.status_code==200,third.json
    for _ in range(9):
        if third.json['status']!='research_required':break
        third=client.post(path,json={**body,'stage':third.json['next_stage'],'work_token':third.json['work_token']},headers=headers)
        assert third.status_code==200,third.json
    return path,body,third.json


def preview(setup):
    path,body,result=research(setup)
    assert result['status']=='substitutions_available',result
    assert [c['name'] for c in result['candidates']]==['닭고기']
    assert set(result['candidates'][0])=={'name','selection_token'}
    client,headers,*_=setup
    response=client.post(path+'/preview',json={'recipe_id':body['recipe_id'],'selection_token':result['candidates'][0]['selection_token']},headers=headers)
    assert response.status_code==200,response.json
    return response.json


def test_conflict_free_menu_starts_but_original_conflict_cannot_start(setup,db):
    client,headers,rid,*_=setup
    source=client.get('/api/recommendations/'+rid,headers=headers).json
    assert next(c for c in source['allergy_review_candidates'] if c['recipe_id']=='recipe:shrimp')['can_start_cooking'] is False
    assert all(c['can_start_cooking'] for c in source['recommendations'])
    body={'recommendation_request_id':rid,'confirmed':True}
    assert client.post('/api/cooking-sessions',json={**body,'recipe_id':'recipe:shrimp'},headers=headers).status_code==400
    assert client.post('/api/cooking-sessions',json={**body,'recipe_id':'recipe:chicken'},headers=headers).status_code==201


def test_research_preview_start_and_replay_use_one_consistent_plan(setup,db):
    client,headers,rid,cache,inspector,planner,search=setup
    plan=preview(setup)
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    assert plan['ingredients'][0]['name']=='닭고기'
    assert plan['ingredients'][0]['quantity_g']==50
    body={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,'confirmation_token':plan['confirmation_token']}
    created=client.post('/api/cooking-sessions',json=body,headers=headers)
    assert created.status_code==201,created.json
    assert created.json['steps']==plan['steps']
    assert created.json['nutrition_per_serving']==plan['nutrition_per_serving']
    context=dialogue_context(Repository(db,ACCOUNT),created.json)
    assert context['steps']==plan['steps'] and context['recipe_changed'] is False
    cache.values.clear()
    replay=client.post('/api/cooking-sessions',json=body,headers=headers)
    assert replay.status_code==201 and replay.json['id']==created.json['id']
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==1
    outbound=json.dumps(planner.payloads+inspector.payloads,ensure_ascii=False)
    assert all(private not in outbound for private in (ACCOUNT,PERSON,'Synthetic profile','allergies','participant_ids'))
    assert search.calls==[('새우볶음밥','새우','닭고기')]
    ingredients = json.loads(db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',
                                        (created.json['id'],)).fetchone()[0])
    evidence = subject.stored_plan({'ingredients': ingredients})['evidence']
    assert '_pre_cooking_evidence' not in Repository(db,ACCOUNT).recommendation(rid)['conditions']
    assert evidence['verified_claims'] and evidence['popularity']=='not_measured'
    assert 'evidence' not in created.json['ingredients'][0][subject.META]
    assert 'evidence' not in replay.json['ingredients'][0][subject.META]
    loaded = client.get('/api/cooking-sessions/' + created.json['id'], headers=headers)
    assert 'evidence' not in loaded.json['ingredients'][0][subject.META]


def test_family_original_is_scoped_to_non_allergic_eater(setup, db):
    client, headers, _, cache, inspector, planner, search = setup
    mother = str(uuid4())
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age,allergy_status,allergies,profile) VALUES (?,?,?,?,?,?,?)',
               (mother, ACCOUNT, '합성 엄마', 35, 'none', '[]', json.dumps({'habitual_servings': 1})))
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',
               (json.dumps({'habitual_servings': 1}), PERSON))
    response = client.post('/api/recommendations', json=request_conditions(participant_ids=[PERSON,mother]), headers=headers)
    assert response.status_code == 201, response.json
    family_setup = (client, headers, response.json['request_id'], cache, inspector, planner, search)
    plan = preview(family_setup)
    body = {'recommendation_request_id':response.json['request_id'], 'recipe_id':'recipe:shrimp',
            'confirmed':True, 'confirmation_token':plan['confirmation_token']}
    rejected = client.post('/api/cooking-sessions', json={**body,'original_member_ids':[PERSON]}, headers=headers)
    assert rejected.status_code == 400, rejected.json
    malformed = client.post('/api/cooking-sessions', json={**body,'original_member_ids':[{'id':mother}]}, headers=headers)
    assert malformed.status_code == 400, malformed.json
    created = client.post('/api/cooking-sessions', json={**body,'original_member_ids':[mother]}, headers=headers)
    assert created.status_code == 201, created.json
    assert {row['member_id']:row['mode'] for row in created.json['family_plans']} == {
        PERSON:'replacement',mother:'original'}
    changed_selection = client.post('/api/cooking-sessions', json=body, headers=headers)
    assert changed_selection.status_code == 400, changed_selection.json
    changes = created.json['ingredients'][0][subject.META]['family_changes']
    assert {(item['member_id'], item['ingredient_id'], item['operation']) for item in changes} == {
        (mother,'ingredient:chicken','exclude'),(mother,'ingredient:shrimp','add')}
    path = '/api/cooking-sessions/' + created.json['id']
    started = client.post(path+'/dialogue', headers=headers, json={
        'request_id':'start','purpose':'change_tracking','action':'start'})
    assert started.status_code == 200, started.json
    ended = client.post(path+'/dialogue', headers=headers, json={
        'request_id':'end','purpose':'change_tracking','action':'complete','state':started.json['state']})
    assert ended.status_code == 200, ended.json
    saved = client.post(path+'/review', headers=headers, json={
        'confirmed':True,'request_id':str(uuid4()),'context_version':ended.json['state']['context_version'],
        'capture':ended.json['state']['capture']})
    assert saved.status_code == 200, saved.json
    portions = {row['member_id']:row for row in saved.json['review']['portions']}
    assert 'ingredient:shrimp' not in {row['ingredient_id'] for row in portions[PERSON]['ingredients']}
    assert 'ingredient:shrimp' in {row['ingredient_id'] for row in portions[mother]['ingredients']}
    assert all(row['nutrition']['energy_kcal'] is not None for row in portions.values())
    eaten = client.post(path+'/eat', headers=headers, json={
        'request_id':str(uuid4()),'confirmed':True,'eaten_at':'2026-12-15T12:00:00+09:00',
        'portions':[{'member_id':PERSON,'servings':portions[PERSON]['servings']},
                    {'member_id':mother,'servings':portions[mother]['servings']}]})
    assert eaten.status_code == 201, eaten.json
    meals = db.execute('SELECT member_id,items FROM kini_private.meals WHERE account_id=?', (ACCOUNT,)).fetchall()
    assert len(meals) == 2
    names = {row['member_id']:json.loads(row['items'])[0]['name'] for row in meals}
    assert names[mother] == '새우볶음밥'
    assert names[PERSON] == created.json['menu_name']
    legacy_draft = {'menu_name':created.json['menu_name'], 'recipe_ref':{'id':'recipe:shrimp'},
                    'ingredients':[{}]}
    # Older sessions may lack the persisted original title; resolve it from the recommendation.
    legacy_draft['ingredients'][0][subject.META] = {'family_original_member_ids':[mother]}
    recommendation = {'candidates':[{'recipe_id':'recipe:shrimp', 'name':'새우볶음밥'}]}
    assert meal_menu_name(legacy_draft,recommendation,mother) == '새우볶음밥'
    food_ids = {row['member_id']:{item['ingredient_id'] for item in json.loads(row['items'])[0]['ingredients']} for row in meals}
    assert 'ingredient:shrimp' not in food_ids[PERSON]
    assert 'ingredient:shrimp' in food_ids[mother]


def test_cancel_cooking_requires_confirmation_and_keeps_history(setup, db):
    client, headers, rid, *_ = setup
    body = {'recommendation_request_id': rid, 'recipe_id': 'recipe:shrimp', 'confirmed': True,
            'confirmation_token': preview(setup)['confirmation_token']}
    sid = client.post('/api/cooking-sessions', headers=headers, json=body).json['id']
    path = f'/api/cooking-sessions/{sid}/cancel'
    def post(data):
        return client.post(path, headers=headers, json=data)

    for data in ({}, {'confirmed':False}, {'confirmed':1}, {'confirmed':True, 'account_id':ACCOUNT}):
        assert post(data).status_code == 400
    assert client.post(f'/api/cooking-sessions/{uuid4()}/cancel', headers=headers, json={'confirmed':True}).status_code == 403
    revision = db.execute('SELECT revision FROM kini_private.cooking_sessions WHERE id=?', (sid,)).fetchone()[0]
    for _ in range(2):
        response = post({'confirmed':True})
        assert response.status_code == 200, response.json
        assert response.json == {'id':sid, 'status':'cancelled'}
    row = db.execute('SELECT * FROM kini_private.cooking_sessions WHERE id=?', (sid,)).fetchone()
    assert row['status'] == 'cancelled' and row['completed_at'] and row['revision'] == revision + 1
    assert not db.execute('SELECT id FROM kini_private.inventory_events WHERE cooking_session_id=?', (sid,)).fetchall()
    assert not db.execute('SELECT id FROM kini_private.meals').fetchall()
    stale = client.post(f'/api/cooking-sessions/{sid}/dialogue', headers=headers, json={'action':'start'})
    assert stale.status_code == 409 and '취소' in stale.json['error']
    assert client.post('/api/cooking-sessions', headers=headers, json=body).status_code == 400
    assert client.post('/api/recommendations', headers=headers, json=request_conditions()).status_code == 201


@pytest.mark.parametrize('status', ['pending', 'applied'])
def test_cancel_cooking_protects_inventory_events(setup, db, status):
    client, headers, rid, *_ = setup
    created = client.post('/api/cooking-sessions', headers=headers, json={
        'recommendation_request_id':rid, 'recipe_id':'recipe:shrimp', 'confirmed':True,
        'confirmation_token':preview(setup)['confirmation_token']})
    sid = created.json['id']
    with db:
        db.execute('INSERT INTO kini_private.inventory_events(account_id,cooking_session_id,status) VALUES (?,?,?)',
                   (ACCOUNT, sid, status))
    response = client.post(f'/api/cooking-sessions/{sid}/cancel', headers=headers, json={'confirmed':True})
    assert response.status_code == 409 and response.json['code'] == 'cooking_cancel_conflict'
    assert db.execute('SELECT status FROM kini_private.cooking_sessions WHERE id=?', (sid,)).fetchone()[0] == 'active'
    assert db.execute('SELECT status FROM kini_private.inventory_events WHERE cooking_session_id=?', (sid,)).fetchone()[0] == status


def test_confirmed_alternative_nutrition_survives_review_and_meal_save(setup, db):
    client, headers, rid, *_ = setup
    db.execute('UPDATE kini_private.members SET profile=? WHERE id=?',
               (json.dumps({'habitual_servings': 1}), PERSON))
    plan = preview(setup)
    created = client.post('/api/cooking-sessions', headers=headers, json={
        'recommendation_request_id': rid, 'recipe_id': 'recipe:shrimp', 'confirmed': True,
        'confirmation_token': plan['confirmation_token'],
    })
    assert created.status_code == 201, created.json
    path = f"/api/cooking-sessions/{created.json['id']}"
    state = client.post(path + '/dialogue', headers=headers, json={
        'request_id': 'start', 'purpose': 'change_tracking', 'action': 'start',
    }).json['state']
    state = client.post(path + '/dialogue', headers=headers, json={
        'request_id': 'end', 'purpose': 'change_tracking', 'action': 'complete', 'state': state,
    }).json['state']
    saved = client.post(path + '/review', headers=headers, json={
        'confirmed': True, 'request_id': str(uuid4()), 'context_version': state['context_version'],
        'capture': state['capture'],
    })
    assert saved.status_code == 200, saved.json
    assert client.post(path + '/cancel', headers=headers, json={'confirmed': True}).status_code == 409
    portion = saved.json['review']['portions'][0]
    assert portion['nutrition'] == plan['nutrition_per_serving']
    assert portion['nutrition_source'] == 'confirmed_cooking_plan'
    meal = client.post(path + '/eat', headers=headers, json={
        'confirmed': True, 'request_id': str(uuid4()), 'eaten_at': '2026-12-08T12:00:00+09:00',
    })
    assert meal.status_code == 201, meal.json
    record = client.get('/api/meal-records/' + meal.json['record_ids'][0], headers=headers).json
    assert record['nutrition_totals']['energy_kcal'] == plan['nutrition_per_serving']['energy_kcal']
    assert record['items'][0]['estimate']['nutrition_source'] == 'confirmed_cooking_plan'


@pytest.mark.parametrize('change',['allergy','profile','recipe','inventory','required','servings'])
def test_changed_context_or_additional_allergy_invalidates_confirmation(setup,db,change):
    client,headers,rid,*_=setup
    plan=preview(setup)
    if change=='allergy': db.execute('UPDATE kini_private.members SET allergies=?',(json.dumps(['새우','닭고기']),))
    elif change=='profile': db.execute('UPDATE kini_private.members SET age=41')
    elif change=='recipe': db.execute("UPDATE public.recipes SET ingredients_text='changed' WHERE id='recipe:chicken'")
    elif change=='inventory': db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',(json.dumps({'기준량':100,'기준단위':'g'}),'ingredient:chicken'))
    elif change=='required':
        row=Repository(db,ACCOUNT).recommendation(rid); row['conditions']['required_ingredients']=['새우']
        db.execute('UPDATE kini_private.recommendations SET conditions=? WHERE id=?',(json.dumps(row['conditions']),rid))
    else:
        token=plan['confirmation_token'];key='kini:v1:pre-cooking:confirmation:'+token
        value=json.loads(setup[3].values[key]);value['servings']=3;setup[3].values[key]=json.dumps(value).encode()
    response=client.post('/api/cooking-sessions',json={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,'confirmation_token':plan['confirmation_token']},headers=headers)
    assert response.status_code==400,response.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_verified_cache_does_not_repeat_external_calls(setup):
    path,body,result=research(setup)
    assert result['candidates']
    client,headers,*_=setup
    again=client.post(path,json=body,headers=headers)
    assert again.json['reason_code']=='verified_cache_hit'
    assert len(setup[-1].calls)==1


@pytest.mark.parametrize('failure',['missing_same_dish','invented_quote','missing_retained_core','timeout','budget'])
def test_missing_evidence_or_external_failure_never_creates_session(setup,db,failure):
    planner=setup[-2];search=setup[-1]
    original=planner.pre_cooking_evidence
    if failure in ('timeout','budget'):
        def fail(*_): raise SearchUnavailable('search_budget_exhausted' if failure=='budget' else 'search_failed')
        search.replacement_evidence=fail
    else:
        def answer(payload):
            value,_=original(payload)
            if failure=='missing_same_dish': value['claims']=[c for c in value['claims'] if c['kind']!='same_dish']
            elif failure=='invented_quote': value['claims'][0]['quote']='invented quote'
            else: value['claims']=[c for c in value['claims'] if c['kind']!='retained_core']
            return value,{}
        planner.pre_cooking_evidence=answer
    _,_,result=research(setup)
    assert result['candidates']==[]
    assert result['status'] in ('no_verified_substitution','substitution_unavailable')
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_reposted_sources_are_not_counted_as_usage_frequency(setup,db):
    repo=Repository(db,ACCOUNT)
    ctx=subject.context(repo,setup[2],'recipe:shrimp')
    item=subject.variants(repo,ctx,'ingredient:shrimp','닭고기')[0]
    row={'url':'https://www.10000recipe.com/recipe/12345','title':'same title','snippet':TEXT}
    proof=subject.verify_evidence(ctx,'ingredient:shrimp',item,{'sources':[row,{**row,'url':row['url']+'?utm_source=copy'},
        {**row,'url':'https://www.allrecipes.com/recipe/12345/copy'}]},assessment())
    assert proof['distinct_recipe_documents']==1
    assert proof['independent_authors_verified'] is False


def test_tavily_transport_uses_public_terms_and_cache_only(monkeypatch):
    cache=Cache();inspector=Inspector();search=TavilyPublicFoodSearch(cache)
    calls=[]
    monkeypatch.setattr(search,'_search',lambda query,**kw: calls.append((query,kw)) or {'sources':[]})
    search.replacement_evidence('새우볶음밥','새우','닭고기',inspector)
    search.replacement_evidence('새우볶음밥','새우','닭고기',inspector)
    assert len(calls)==1 and calls[0][1]=={'recipe_evidence':True}
    with pytest.raises(SearchUnavailable): search.replacement_evidence('가족 전화 010-1234-5678','새우','닭고기',inspector)


def test_reviewed_database_pair_is_reused_before_any_external_call(setup,db,monkeypatch,tmp_path):
    from app.services import substitutions
    registry=tmp_path/'reviewed.json'
    registry.write_text(json.dumps({'schema_version':'reviewed-substitutions-v1','pairs':[{
        'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp','target_ingredient_id':'ingredient:chicken',
        'culinary_role':'main protein','grams_ratio':1.0,'reviewed_at':'2026-12-08',
        'evidence_url':'https://www.10000recipe.com/recipe/12345',
        'pre_cooking':{'variant_recipe_id':'recipe:chicken','assessment':assessment(),'sources':[
            {'url':'https://www.10000recipe.com/recipe/12345','title':'reviewed synthetic recipe','snippet':TEXT}]}
    }]}),encoding='utf-8')
    monkeypatch.setattr(substitutions,'REGISTRY',registry)
    client,headers,rid,*_=setup
    response=client.post('/api/recommendations/'+rid+'/pre-cooking-substitutions',headers=headers,
        json={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'})
    assert response.json['status']=='substitutions_available',response.json
    assert not setup[-1].calls and not setup[-2].payloads


def test_incompatible_yogurt_is_rejected_even_when_model_proposes_it(setup,db):
    planner=setup[-2]
    def yogurt(payload):
        return {'candidates':[{'target_term':'요거트','role_compatible':True,'method_compatible':True,
            'texture_similarity':'similar','comparison':'untrusted model judgment'}]},{}
    planner.pre_cooking_leads=yogurt
    client,headers,rid,*_=setup
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
    first=client.post(path,json=body,headers=headers).json
    result=client.post(path,json={**body,'stage':'suggest','work_token':first['work_token']},headers=headers)
    assert result.json['status']=='no_verified_substitution'
    assert not setup[-1].calls


def test_usage_metrics_include_no_private_context(setup,caplog):
    with caplog.at_level('INFO',logger=subject.__name__): research(setup)
    messages=' '.join(record.getMessage() for record in caplog.records if record.name==subject.__name__)
    assert 'complete=1' in messages and 'shown=1' in messages
    assert all(value not in messages for value in (ACCOUNT,PERSON,'새우','닭고기','Synthetic profile'))


def test_reverse_substitution_quote_is_never_recorded_as_forward_substitution(setup,db):
    repo=Repository(db,ACCOUNT);ctx=subject.context(repo,setup[2],'recipe:shrimp')
    item=subject.variants(repo,ctx,'ingredient:shrimp','닭고기')[0]
    reverse=TEXT.replace('새우 대신 닭고기','닭고기 대신 새우')
    value=assessment()
    for claim in value['claims']:claim['quote']=reverse
    proof=subject.verify_evidence(ctx,'ingredient:shrimp',item,{'sources':[
        {'url':'https://www.10000recipe.com/recipe/12345','title':'reverse','snippet':reverse}]},value)
    assert 'direct_substitution' not in {c['kind'] for c in proof['verified_claims']}
    assert not proof['comparison_evidence']['direct_substitution_verified']


@pytest.mark.parametrize('texture',['unknown','different'])
def test_actual_alternative_recipe_can_start_without_direct_or_equal_texture_claim(setup,db,texture):
    text='닭고기와 쌀로 볶음밥을 만듭니다.'
    setup[-1].replacement_evidence=lambda *_:{'sources':[
        {'url':'https://www.10000recipe.com/recipe/12345','title':'합성 닭고기볶음밥','snippet':text}]}
    def evidence(payload):
        value=assessment();value['texture_similarity']=texture
        value['claims']=[{'kind':kind,'source_code':'source_1','quote':text} for kind in ('same_dish','retained_core')]
        return value,{}
    setup[-2].pre_cooking_evidence=evidence
    plan=preview(setup)
    client,headers,rid,*_=setup
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    response=client.post('/api/cooking-sessions',json={'recommendation_request_id':rid,
        'recipe_id':'recipe:shrimp','confirmed':True,'confirmation_token':plan['confirmation_token']},headers=headers)
    assert response.status_code==201,response.json
    ingredients = json.loads(db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',
                                        (response.json['id'],)).fetchone()[0])
    proof = subject.stored_plan({'ingredients': ingredients})['evidence']
    assert proof['application_basis']=='verified_alternative_recipe'
    assert not proof['comparison_evidence']['direct_substitution_verified']
    assert not proof['comparison_evidence']['texture_similarity_verified']


@pytest.mark.parametrize('additional_allergy',[False,True])
def test_shrimp_to_squid_recipe_change_keeps_allergy_and_duplicate_guards(setup,db,additional_allergy):
    facts=json.loads(db.execute("SELECT nutrition FROM public.ingredients WHERE id='ingredient:chicken'").fetchone()[0])
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',
        ('ingredient:squid','오징어','protein',json.dumps(facts),'{}','refrigerated'))
    rows=json.loads(db.execute("SELECT ingredients FROM public.recipes WHERE id='recipe:chicken'").fetchone()[0])
    rows[0].update(식자재ID='ingredient:squid',이름='오징어')
    db.execute("UPDATE public.recipes SET name=?,ingredients=?,ingredients_text=?,cooking=? WHERE id='recipe:chicken'",
        ('오징어볶음밥',json.dumps(rows),'오징어100g 쌀200g',json.dumps({'조리단계':[{'설명':'오징어와 쌀을 볶습니다.'}]})))
    text='오징어와 쌀을 넣고 볶음밥을 만듭니다.'
    setup[-2].pre_cooking_leads=lambda payload:({'candidates':[{'target_term':'오징어',
        'role_compatible':True,'method_compatible':True,'texture_similarity':'different','comparison':'합성 의견'}]}, {})
    setup[-2].pre_cooking_evidence=lambda payload:({'role_compatible':True,'method_compatible':True,
        'texture_similarity':'unknown','comparison':'식감 동등성 미확인','claims':[
            {'kind':kind,'source_code':'source_1','quote':text} for kind in ('same_dish','retained_core')]},{})
    setup[-1].replacement_evidence=lambda *_:{'sources':[
        {'url':'https://www.10000recipe.com/recipe/12345','title':'SYNTHETIC ONLY 오징어볶음밥','snippet':text}]}
    route,body,result=research(setup)
    assert [c['name'] for c in result['candidates']]==['오징어']
    client,headers,rid,*_=setup
    response=client.post(route+'/preview',json={'recipe_id':'recipe:shrimp',
        'selection_token':result['candidates'][0]['selection_token']},headers=headers)
    assert response.status_code==200,response.json
    plan=response.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    if additional_allergy:
        db.execute('UPDATE kini_private.members SET allergies=?',(json.dumps(['새우','오징어']),))
    request={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,
             'confirmation_token':plan['confirmation_token']}
    started=client.post('/api/cooking-sessions',json=request,headers=headers)
    assert started.status_code==(400 if additional_allergy else 201),started.json
    if not additional_allergy:
        assert started.json['steps']==plan['steps']
        assert client.post('/api/cooking-sessions',json=request,headers=headers).json['id']==started.json['id']
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==(0 if additional_allergy else 1)


@pytest.mark.parametrize('condition',[{'required_ingredients':['새우']},{'purchase_allowed':False},
    {'cook_time_limit_minutes':1},{'excluded_ingredients':['닭고기']}])
def test_existing_conditions_are_never_relaxed_for_replacement(setup,db,condition):
    repo=Repository(db,ACCOUNT);row=repo.recommendation(setup[2]);row['conditions'].update(condition)
    db.execute('UPDATE kini_private.recommendations SET conditions=? WHERE id=?',(json.dumps(row['conditions']),setup[2]))
    ctx=subject.context(repo,setup[2],'recipe:shrimp')
    assert not subject.variants(repo,ctx,'ingredient:shrimp','닭고기')
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


@pytest.mark.parametrize('storage_type,available',[
    ('ambient',True),('refrigerated',False),('frozen',False),
])
def test_replacement_without_purchase_uses_catalog_storage_policy(setup,db,storage_type,available):
    db.execute('UPDATE public.ingredients SET storage_type=?',(storage_type,))
    repo=Repository(db,ACCOUNT);row=repo.recommendation(setup[2])
    row['conditions']['purchase_allowed']=False
    db.execute('UPDATE kini_private.recommendations SET conditions=? WHERE id=?',
               (json.dumps(row['conditions']),setup[2]))
    ctx=subject.context(repo,setup[2],'recipe:shrimp')
    assert bool(subject.variants(repo,ctx,'ingredient:shrimp','닭고기'))==available
    assert db.execute('SELECT count(*) FROM kini_private.inventory_items').fetchone()[0]==0


def test_dish_title_does_not_create_an_ingredient_allergy_conflict(setup,db):
    from app.services.lg_kini_recommendations import recommend
    db.execute("UPDATE public.recipes SET name=? WHERE id='recipe:chicken'",('새우 없는 닭고기볶음밥',))
    result=recommend(Repository(db,ACCOUNT),request_conditions(),only_recipe_id='recipe:chicken',ranker=lambda req,r:r)
    assert result['recommendations'][0]['can_start_cooking'] is True


def test_started_plan_retains_confirmed_nutrition_and_invalidates_steps_on_amount_change(setup,db):
    from app.services.lg_kini_cooking import session,change
    client,headers,rid,*_=setup
    plan=preview(setup)
    body={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,'confirmation_token':plan['confirmation_token']}
    created=client.post('/api/cooking-sessions',json=body,headers=headers).json
    repo=Repository(db,ACCOUNT)
    db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',(json.dumps({}),'ingredient:chicken'))
    assert session(repo,created['id'])['nutrition_per_serving']==plan['nutrition_per_serving']
    changed=change(repo,created['id'],{'ingredient':'ingredient:chicken','quantity_g':75})
    assert changed['steps']==[] and changed['instructions_status']=='changed_plan_review_required'


def preparation(setup, *, target='source', selection=None):
    client,headers,rid,*_=setup
    path='/api/recommendations/'+rid+'/preparation'
    base={'recipe_id':'recipe:shrimp','target':target,**({'selection_token':selection} if selection else {})}
    result=client.post(path,json={**base,'action':'inspect'},headers=headers)
    assert result.status_code==200,result.json
    form=result.json['preparation']
    lines=[{'line_index':r['line_index'],'ingredient_id':r['ingredient_id'],'quantity_g':float(r['quantity_g'])} for r in form['lines']]
    body={**base,'action':'confirm','confirmation':{'confirmed':True,'snapshot':form['snapshot'],
        'recipe_servings':1.0,'planned_servings':1.0,'lines':lines}}
    return path,body


def test_preparation_snapshot_ignores_catalog_image_bytes(setup, db):
    db.execute('ALTER TABLE public.ingredients ADD COLUMN image_bytes BLOB')
    ingredient = 'ingredient:rice'
    db.execute('UPDATE public.ingredients SET image_bytes=? WHERE id=?', (b'first image', ingredient))
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        _, first = preparation(setup)
    finally:
        db.connection.set_trace_callback(None)
    assert [query for query in queries if 'FROM public.ingredients ORDER BY id' in query] == [
        'SELECT id,name,category,nutrition,details,storage_type FROM public.ingredients ORDER BY id',
    ]

    db.execute('UPDATE public.ingredients SET image_bytes=? WHERE id=?', (b'replacement image', ingredient))
    _, second = preparation(setup)
    assert second['confirmation']['snapshot'] == first['confirmation']['snapshot']

    db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?', (json.dumps({'열량_kcal': 120}), ingredient))
    _, third = preparation(setup)
    assert third['confirmation']['snapshot'] != first['confirmation']['snapshot']


def test_explicit_preparation_resolves_exact_name_and_estimated_servings_without_master_write(setup,db):
    client,headers,rid,*_=setup
    source=json.loads(db.execute("SELECT ingredients FROM public.recipes WHERE id='recipe:shrimp'").fetchone()[0])
    source[0]['식자재ID']=None
    db.execute("UPDATE public.recipes SET ingredients=? WHERE id='recipe:shrimp'",(json.dumps(source),))
    # Refresh the selected public reference only; no product recommendation/session writes.
    path,body=preparation(setup)
    response=client.post(path,json=body,headers=headers)
    assert response.status_code==200,response.json
    assert response.json['recipe']['ingredients'][0]['ingredient_id']=='ingredient:shrimp'
    assert json.loads(db.execute("SELECT ingredients FROM public.recipes WHERE id='recipe:shrimp'").fetchone()[0])[0]['식자재ID'] is None
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    # Confirmed portions are not allergy clearance.
    started=client.post('/api/cooking-sessions',json={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp',
        'confirmed':True,'preparation_token':response.json['preparation_token']},headers=headers)
    assert started.status_code==400


def test_preparation_cannot_hide_allergens_by_mapping_to_an_unrelated_food(setup):
    client,headers,*_=setup
    path,body=preparation(setup)
    body['confirmation']['lines'][0]['ingredient_id']='ingredient:chicken'
    assert client.post(path,json=body,headers=headers).status_code==400
    body['confirmation']['lines'][0]['ingredient_id']='ingredient:shrimp'
    body['confirmation']['lines'][0]['quantity_g']=0
    assert client.post(path,json=body,headers=headers).status_code==400


def test_pending_alternative_requires_confirmed_grams_before_final_start(setup,db):
    client,headers,rid,*_=setup
    path,body=preparation(setup)
    confirmed=client.post(path,json=body,headers=headers).json
    # Missing alternate grams can be researched, never silently filled or applied.
    raw=json.loads(db.execute("SELECT ingredients FROM public.recipes WHERE id='recipe:chicken'").fetchone()[0])
    raw[0]['중량_g']=None
    db.execute("UPDATE public.recipes SET ingredients=? WHERE id='recipe:chicken'",(json.dumps(raw),))
    # Source confirmation is invalidated by public ingredient/recipe changes if relevant.
    # Here only the alternative recipe changed; redo the public evidence search.
    route='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    req={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp','preparation_token':confirmed['preparation_token']}
    first=client.post(route,json=req,headers=headers).json
    second=client.post(route,json={**req,'stage':'suggest','work_token':first['work_token']},headers=headers).json
    third=client.post(route,json={**req,'stage':'verify','work_token':second['work_token']},headers=headers).json
    for _ in range(9):
        if third['status']!='research_required':break
        third=client.post(route,json={**req,'stage':third['next_stage'],'work_token':third['work_token']},headers=headers).json
    assert third['candidates'],third
    token=third['candidates'][0]['selection_token']
    pending=client.post(route+'/preview',json={'recipe_id':'recipe:shrimp','selection_token':token,
        'preparation_token':confirmed['preparation_token']},headers=headers)
    assert pending.status_code==200,pending.json
    assert pending.json['status']=='preparation_required'
    assert 'alternative_preparation' in pending.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    form=pending.json['alternative_preparation']
    alternative=client.post('/api/recommendations/'+rid+'/preparation',json={
        'recipe_id':'recipe:shrimp','target':'alternative','selection_token':token,
        'preparation_token':confirmed['preparation_token'],'action':'confirm','confirmation':{
            'confirmed':True,'snapshot':form['snapshot'],'recipe_servings':1.,'planned_servings':1.,
            'lines':[{'line_index':r['line_index'],'ingredient_id':r['ingredient_id'],
                'quantity_g':50. if r['quantity_g'] is None else float(r['quantity_g'])} for r in form['lines']]}},headers=headers)
    assert alternative.status_code==200,alternative.json
    final=client.post(route+'/preview',json={'recipe_id':'recipe:shrimp','selection_token':token,
        'preparation_token':confirmed['preparation_token'],
        'alternative_preparation_token':alternative.json['preparation_token']},headers=headers)
    assert final.status_code==200,final.json
    assert final.json['status']=='substitution_preview'
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    started=client.post('/api/cooking-sessions',json={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp',
        'confirmed':True,'confirmation_token':final.json['confirmation_token']},headers=headers)
    assert started.status_code==201,started.json
    assert started.json['steps']==final.json['steps']


def test_unknown_food_nutrition_cannot_be_confirmed_as_zero(setup,db,monkeypatch):
    from app.services import pre_cooking_preparation as prep
    db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',(json.dumps({'상태':'종류별 참고 범위'}),'ingredient:shrimp'))
    monkeypatch.setattr(prep,'food_options',lambda repo,row:[])
    client,headers,*_=setup
    path,body=preparation(setup)
    assert client.post(path,json=body,headers=headers).status_code==400


def test_original_proportions_use_published_nutrition_when_one_ingredient_is_incomplete(setup, db, monkeypatch):
    from app.services import pre_cooking_preparation as prep

    client, headers, rid, *_ = setup
    db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',
               (json.dumps({'기준량': 100, '기준단위': 'g', '열량_kcal': 100}), 'ingredient:rice'))
    monkeypatch.setattr(prep, 'food_options', lambda repo, row: [])
    path = f'/api/recommendations/{rid}/preparation'
    request = {'recipe_id': 'recipe:chicken'}
    recipes = Repository.recipes

    def selected_recipe_only(repo, **kwargs):
        assert kwargs.get('ids') == ['recipe:chicken']
        return recipes(repo, **kwargs)

    with monkeypatch.context() as preparation_patch:
        preparation_patch.setattr(Repository, 'recipes', selected_recipe_only)
        form = client.post(path, json={**request, 'action': 'inspect'}, headers=headers).json['preparation']
    assert form['published_nutrition_available']
    rice = next(row for row in form['lines'] if row['ingredient_id'] == 'ingredient:rice')
    assert rice['ingredient_options'][0]['nutrition_selection_required']
    lines = [{'line_index': row['line_index'], 'ingredient_id': row['ingredient_id'],
              'quantity_g': row['quantity_g'] * 4 / form['recipe_servings']} for row in form['lines']]
    confirmation = {'confirmed': True, 'snapshot': form['snapshot'], 'recipe_servings': 4.0,
                    'planned_servings': 4.0, 'lines': lines}
    body = {**request, 'action': 'confirm', 'confirmation': confirmation}
    changed = deepcopy(body)
    changed['confirmation']['lines'][rice['line_index']]['quantity_g'] += 1
    assert client.post(path, json=changed, headers=headers).status_code == 400

    result = client.post(path, json=body, headers=headers)
    assert result.status_code == 200, result.json
    assert result.json['nutrition_per_serving']['energy_kcal'] == 200
    assert result.json['nutrition_per_serving']['sodium_mg'] == 50
    started = client.post('/api/cooking-sessions', headers=headers, json={
        **request, 'recommendation_request_id': rid, 'confirmed': True,
        'preparation_token': result.json['preparation_token'],
    })
    assert started.status_code == 201, started.json
    assert started.json['planned_servings'] == 4
    assert started.json['nutrition_per_serving']['energy_kcal'] == 200
    assert started.json['nutrition_per_serving']['sodium_mg'] == 50


@pytest.mark.parametrize('water_grams, sodium_limit, expected_sodium', [
    (20, None, 51), (30, None, None), (30, 100, None),
])
def test_plain_water_does_not_require_food_selection_when_changing_recipe_amounts(
        setup, db, water_grams, sodium_limit, expected_sodium):
    client, headers, *_ = setup
    water = 'ingredient:water'
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)', (water, '물', 'other', json.dumps({
        '기준량': 100, '기준단위': 'g', '기준형태': '무첨가 물',
        '열량_kcal': 0, '단백질_g': 0, '탄수화물_g': 0, '지방_g': 0,
    }), '{}', 'ambient'))
    rows = json.loads(db.execute('SELECT ingredients FROM public.recipes WHERE id=?',
                                 ('recipe:chicken',)).fetchone()[0])
    rows.append({'식자재ID': water, '이름': '물', '중량_g': 20})
    db.execute('UPDATE public.recipes SET ingredients=? WHERE id=?', (json.dumps(rows), 'recipe:chicken'))
    if sodium_limit is not None:
        db.execute('UPDATE kini_private.members SET preferences=? WHERE id=?', (json.dumps({
            'health_constraints': [{'kind': 'meal_sodium_max_mg', 'value': sodium_limit}],
        }), PERSON))
    reply = client.post('/api/recommendations', json=request_conditions(), headers=headers)
    assert reply.status_code == 201, reply.json
    rid = reply.json['request_id']
    path = f'/api/recommendations/{rid}/preparation'
    request = {'recipe_id': 'recipe:chicken'}
    form = client.post(path, json={**request, 'action': 'inspect'}, headers=headers).json['preparation']
    water_row = next(row for row in form['lines'] if row['ingredient_id'] == water)
    assert water_row['ingredient_options'][0]['use_recipe_water_nutrition']
    lines = [{'line_index': row['line_index'], 'ingredient_id': row['ingredient_id'],
              'quantity_g': row['quantity_g']} for row in form['lines']]
    next(line for line in lines if line['ingredient_id'] == 'ingredient:rice')['quantity_g'] += 20
    lines[water_row['line_index']]['quantity_g'] = water_grams
    result = client.post(path, headers=headers, json={**request, 'action': 'confirm', 'confirmation': {
        'confirmed': True, 'snapshot': form['snapshot'], 'recipe_servings': 2.0, 'planned_servings': 2.0,
        'lines': lines,
    }})
    assert result.status_code == 200, result.json
    assert result.json['nutrition_per_serving']['energy_kcal'] == 210
    assert result.json['nutrition_per_serving']['sodium_mg'] == expected_sodium
    started = client.post('/api/cooking-sessions', headers=headers, json={
        **request, 'recommendation_request_id': rid, 'confirmed': True,
        'preparation_token': result.json['preparation_token'],
    })
    if sodium_limit is not None:
        assert started.status_code == 400, started.json
        assert '물의 나트륨 값' in started.json['error']
        return
    assert started.status_code == 201, started.json
    assert started.json['nutrition_per_serving']['energy_kcal'] == 210
    assert started.json['nutrition_per_serving']['sodium_mg'] == expected_sodium
    assert next(row for row in started.json['ingredients'] if row['ingredient_id'] == water)['quantity_g'] == water_grams


def test_confirmed_food_variant_supplies_range_nutrition_but_does_not_clear_allergy(setup,db,monkeypatch):
    from app.services import pre_cooking_preparation as prep
    db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',(json.dumps({'상태':'종류별 참고 범위'}),'ingredient:shrimp'))
    food={'food_id':'verified-shrimp','release_id':RELEASE,'name':'새우, 생것','source':'mfds_food_csv',
        'basis_amount':100.,'basis_unit':'g','nutrition':{'energy_kcal':99.,'protein_g':20.,'carbohydrate_g':0.,'fat_g':1.,'sodium_mg':10.}}
    monkeypatch.setattr(prep,'food_options',lambda repo,row:[food])
    client,headers,rid,*_=setup
    path,body=preparation(setup)
    body['confirmation']['lines'][0].update(food_id=food['food_id'],food_release_id=food['release_id'])
    response=client.post(path,json=body,headers=headers)
    assert response.status_code==200,response.json
    ctx=subject.context(Repository(db,ACCOUNT),rid,'recipe:shrimp',allow_pending=True,
        preparation_token=response.json['preparation_token'],cache=setup[3])
    assert prep.complete_nutrition(ctx['recipe']['_nutrition_overrides']['ingredient:shrimp'])
    assert not prep.needed(ctx['recipe'],ctx['ingredients'])
    with pytest.raises(ValueError):subject.validate_final(Repository(db,ACCOUNT),ctx,ctx['recipe'])


def original_preview_request(setup, db):
    client, headers, *_ = setup
    db.execute("UPDATE public.ingredients SET name='진간장',details=? WHERE id='ingredient:chicken'",
               (json.dumps({'compound':True}),))
    response = client.post('/api/recommendations', json=request_conditions(), headers=headers)
    assert response.status_code == 201, response.json
    item = next(c for c in response.json['recommendations'] if c['recipe_id'] == 'recipe:chicken')
    hint = item['source_preview']
    assert hint['names'] == ['진간장', '쌀']
    assert hint['label_checks'] == ['진간장']
    assert all('source_preview' not in r for r in response.json['allergy_review_candidates'])
    return {'recipe_id':item['recipe_id'], 'recommendation_request_id':response.json['request_id'],
            'confirmed':True, 'preparation':{'confirmed':True, 'source_preview':hint['snapshot']}}


@pytest.mark.parametrize('compact', [False, True])
def test_original_compound_preview_start_and_finish(setup, db, monkeypatch, compact):
    monkeypatch.delenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION', raising=False)
    client, headers, *_ = setup
    body = original_preview_request(setup, db)
    if compact:
        db.execute("ALTER TABLE kini_private.cooking_sessions ADD COLUMN review TEXT DEFAULT '{}'")
        monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', 'compact_v2')
        monkeypatch.setenv('KINI_COOKING_LINE_IDS', 'short_v1')
    path = '/api/cooking-sessions'
    response = client.post(path, headers=headers, json=body)
    assert response.status_code == 201, response.json
    created = response.json
    assert [line['quantity_g'] for line in created['ingredients']] == [50, 100]
    assert client.post(path, headers=headers, json=body).json['id'] == created['id']
    seed = created['initial_dialogue']
    review = client.post(path+'/'+created['id']+'/review', headers=headers, json={
        'confirmed':True, 'request_id':str(uuid4()), 'defer_intake':True,
        'context_version':seed['context_version'], 'capture':dict(seed['capture'],phase='review')})
    assert review.status_code == 200, review.json


def test_original_older_result_inspection_still_allows_compound(setup, db, monkeypatch):
    monkeypatch.delenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION', raising=False)
    client, headers, rid, *_ = setup
    db.execute("UPDATE public.ingredients SET name='파마산치즈' WHERE id='ingredient:chicken'")
    recipe = 'recipe:chicken'
    form = client.post(f'/api/recommendations/{rid}/preparation', headers=headers,
                       json={'recipe_id':recipe, 'action':'inspect'}).json['preparation']
    assert form['label_checks'] == ['파마산치즈']
    prep = {'confirmed':True, 'snapshot':form['snapshot'], 'recipe_servings':1, 'planned_servings':1,
            'lines':[{k:r[k] for k in ('line_index','ingredient_id','quantity_g')} for r in form['lines']]}
    response = client.post('/api/cooking-sessions', headers=headers, json={
        'recipe_id':recipe, 'recommendation_request_id':rid, 'confirmed':True, 'preparation':prep})
    assert response.status_code == 201, response.json


def test_original_preview_refuses_changed_or_untrusted_inputs(setup, db):
    client, headers, *_ = setup
    body = original_preview_request(setup, db)
    def submit(**extra):
        return client.post('/api/cooking-sessions', headers=headers,
                           json={**body, 'preparation':{**body['preparation'], **extra}})
    assert submit(lines=[]).status_code == 400
    assert submit(confirmed=False).status_code == 400
    assert submit(source_preview='0'*64).json['code'] == 'preparation_refresh_required'
    db.execute("UPDATE public.ingredients SET details=? WHERE id='ingredient:chicken'",
               (json.dumps({'compound':True,'component_ingredient_ids':['ingredient:shrimp']}),))
    assert submit().json['code'] == 'family_condition_conflict'
    db.execute("UPDATE kini_private.members SET allergies=? WHERE id=?", (json.dumps(['달걀']),PERSON))
    assert submit().json['code'] == 'preparation_refresh_required'
    assert not db.execute('SELECT id FROM kini_private.cooking_sessions').fetchall()


def test_original_starts_in_one_post_with_only_selected_recipe(setup, monkeypatch):
    client, headers, rid, cache, *_ = setup
    recipe_id = 'recipe:chicken'
    form = client.post(f'/api/recommendations/{rid}/preparation', headers=headers,
                       json={'recipe_id':recipe_id, 'action':'inspect'}).json['preparation']
    preparation = {'confirmed':True, 'snapshot':form['snapshot'], 'recipe_servings':1, 'planned_servings':1,
                   'lines':[{'line_index':row['line_index'], 'ingredient_id':row['ingredient_id'],
                             'quantity_g':row['quantity_g']} for row in form['lines']]}
    body = {'recipe_id':recipe_id, 'recommendation_request_id':rid, 'confirmed':True, 'preparation':preparation}
    def post(**changes):
        return client.post('/api/cooking-sessions', headers=headers, json={**body, **changes})

    def selected_only(repo, **kwargs):
        assert kwargs.get('ids') == [recipe_id]
        return recipes(repo, **kwargs)

    recipes = Repository.recipes
    monkeypatch.setattr(Repository, 'recipes', selected_only)
    monkeypatch.setattr(Repository, 'recommendation', lambda *_: pytest.fail('full recommendation reload'))
    assert post(preparation_token='a'*64).status_code == 400
    assert post(preparation={**preparation, 'snapshot':'0'*64}).status_code == 400
    assert post(preparation={**preparation, 'lines':preparation['lines'][:1]}).status_code == 400
    created = post()
    assert created.status_code == 201, created.json
    assert created.json['steps'] == form['steps']
    assert created.json['nutrition_per_serving']['energy_kcal'] > 0
    assert post().json['id'] == created.json['id']
    assert post(preparation={**preparation, 'planned_servings':2}).status_code == 400
    assert not cache.values


@pytest.mark.parametrize('compact', [False, True])
def test_prepared_review_uses_persisted_version_and_revalidates_profile(setup, db, monkeypatch, compact):
    client, headers, rid, *_ = setup
    if compact:
        db.execute("ALTER TABLE kini_private.cooking_sessions ADD COLUMN review TEXT DEFAULT '{}'")
        monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', 'compact_v2')
        monkeypatch.setenv('KINI_COOKING_LINE_IDS', 'short_v1')
    recipe = 'recipe:chicken'
    form = client.post(f'/api/recommendations/{rid}/preparation', headers=headers,
                       json={'recipe_id':recipe,'action':'inspect'}).json['preparation']
    prep = {'confirmed':True, 'snapshot':form['snapshot'], 'recipe_servings':1, 'planned_servings':1,
            'lines':[{k:r[k] for k in ('line_index','ingredient_id','quantity_g')} for r in form['lines']]}
    queries = []
    db.connection.set_trace_callback(queries.append)
    try:
        response = client.post('/api/cooking-sessions', headers=headers, json={
            'recipe_id':recipe, 'recommendation_request_id':rid, 'confirmed':True, 'preparation':prep})
    finally:
        db.connection.set_trace_callback(None)
    assert response.status_code == 201
    reads = [q for q in queries if q.strip().startswith('SELECT')]
    assert sum('FROM public.recipes ' in q for q in reads) == 1
    assert sum('FROM kini_private.recommendations ' in q for q in reads) == 1
    assert not any('FROM kini_private.meals ' in q or 'SELECT * FROM kini_private.cooking_sessions' in q for q in reads)
    created = response.json
    path = '/api/cooking-sessions/' + created['id']
    seed = created['initial_dialogue']
    assert seed['cooking_session_id'] == created['id']
    assert seed['capture']['participant_ids'] == [PERSON]
    assert set(seed) == {'cooking_session_id','context_version','mode','capture'}
    started = client.post(path+'/dialogue', headers=headers, json={
        'request_id':'check','purpose':'change_tracking','action':'start'})
    assert seed['context_version'] == started.json['state']['context_version']
    assert seed['capture'] == started.json['state']['capture']
    db.execute('UPDATE kini_private.members SET allergies=? WHERE id=?', (json.dumps(['닭고기']),PERSON))
    db.connection.commit()
    body = {'confirmed':True, 'request_id':str(uuid4()), 'defer_intake':True,
            'context_version':seed['context_version'], 'capture':dict(seed['capture'],phase='review')}
    stale = client.post(path+'/review', headers=headers, json=body)
    assert stale.status_code == 409 and stale.json['code'] == 'cooking_review_context_changed'
    assert not client.get(path, headers=headers).json['cooking_review']


def test_inline_start_rejects_changed_profile_and_current_allergy(setup, db):
    client, headers, rid, *_ = setup
    def prepare():
        form = client.post(f'/api/recommendations/{rid}/preparation', headers=headers,
                           json={'recipe_id':'recipe:chicken', 'action':'inspect'}).json['preparation']
        return {'recipe_id':'recipe:chicken', 'recommendation_request_id':rid, 'confirmed':True,
                'preparation':{'confirmed':True, 'snapshot':form['snapshot'], 'recipe_servings':1,
                               'planned_servings':1, 'lines':[{'line_index':r['line_index'],
                               'ingredient_id':r['ingredient_id'], 'quantity_g':r['quantity_g']} for r in form['lines']]}}
    before = prepare()
    db.execute('UPDATE kini_private.members SET allergies=?', (json.dumps(['닭고기']),))
    for body in (before, prepare()):
        assert client.post('/api/cooking-sessions', headers=headers, json=body).status_code == 400
    assert not db.execute('SELECT id FROM kini_private.cooking_sessions WHERE recommendation_id=?', (rid,)).fetchall()


def test_prepared_conflict_free_original_starts_once_and_keeps_food_snapshot(setup):
    client,headers,rid,cache,*_=setup
    path='/api/recommendations/'+rid+'/preparation'
    form=client.post(path,json={'recipe_id':'recipe:chicken','action':'inspect'},headers=headers).json['preparation']
    body={'recipe_id':'recipe:chicken','action':'confirm','confirmation':{'confirmed':True,'snapshot':form['snapshot'],
        'recipe_servings':1.,'planned_servings':1.,'lines':[{'line_index':r['line_index'],'ingredient_id':r['ingredient_id'],
        'quantity_g':float(r['quantity_g'])} for r in form['lines']]}}
    result=client.post(path,json=body,headers=headers)
    assert result.status_code==200,result.json
    previous_token = result.json['preparation_token']
    cache.values.clear()
    reopened = client.post(path, headers=headers, json={
        'recipe_id': 'recipe:chicken', 'action': 'inspect', 'preparation_token': previous_token,
    })
    assert reopened.status_code == 200, reopened.json
    assert reopened.json['preparation']['snapshot'] == form['snapshot']
    result = client.post(path, headers=headers, json={**body, 'preparation_token': previous_token})
    assert result.status_code == 200, result.json
    assert result.json['preparation_token'] != previous_token
    request={'recipe_id':'recipe:chicken','recommendation_request_id':rid,'confirmed':True,'preparation_token':result.json['preparation_token']}
    created=client.post('/api/cooking-sessions',json=request,headers=headers)
    assert created.status_code==201,created.json
    assert created.json['steps']==form['steps']
    again=client.post('/api/cooking-sessions',json=request,headers=headers)
    assert again.json['id']==created.json['id']


def test_prepared_tuna_keeps_required_identity_when_catalog_name_is_canned(setup,db,monkeypatch):
    client,headers,_,*_=setup
    monkeypatch.setenv('KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION','1')
    db.execute("UPDATE public.ingredients SET name='참치통조림' WHERE id='ingredient:chicken'")
    recipe=db.execute("SELECT ingredients FROM public.recipes WHERE id='recipe:chicken'").fetchone()
    lines=json.loads(recipe['ingredients'])
    lines[0]['이름']='참치'
    db.execute("UPDATE public.recipes SET name='참치볶음밥',ingredients=?,ingredients_text='참치 100g, 쌀 200g' WHERE id='recipe:chicken'",
               (json.dumps(lines),))
    result=client.post('/api/recommendations',json=request_conditions(required_ingredients=['참치']),headers=headers)
    assert result.status_code==201 and result.json['recommendations'],result.json
    rid=result.json['request_id']
    route='/api/recommendations/'+rid+'/preparation'
    response=client.post(route,json={'recipe_id':'recipe:chicken','action':'inspect'},headers=headers)
    assert response.status_code==200,response.json
    form=response.json['preparation']
    assert form['lines'][0]['name']=='참치'
    assert form['lines'][0]['ingredient_options'][0]['name']=='참치통조림'
    confirmation={'confirmed':True,'snapshot':form['snapshot'],'recipe_servings':1.,'planned_servings':1.,
                  'lines':[{'line_index':row['line_index'],'ingredient_id':row['ingredient_id'],
                            'quantity_g':float(row['quantity_g'])} for row in form['lines']]}
    prepared=client.post(route,json={'recipe_id':'recipe:chicken','action':'confirm','confirmation':confirmation},headers=headers)
    assert prepared.status_code==200,prepared.json
    started=client.post('/api/cooking-sessions',json={'recommendation_request_id':rid,'recipe_id':'recipe:chicken',
        'confirmed':True,'preparation_token':prepared.json['preparation_token']},headers=headers)
    assert started.status_code==201,started.json


def test_public_source_cleaning_does_not_bypass_guard_or_invent_evidence():
    from app.services.public_recipe_evidence import clean_text
    raw='작성자 김가나\n연락처 010-1234-5678\n새우 대신 닭고기를 사용합니다.\n메일 foo@example.com'
    cleaned=clean_text(raw)
    assert '김가나' not in cleaned and '010-1234' not in cleaned and 'foo@example.com' not in cleaned
    assert '새우 대신 닭고기를 사용합니다.' in raw and '새우 대신 닭고기를 사용합니다.' in cleaned


def test_rejected_search_document_is_excluded_while_approved_document_is_inspected(setup):
    inspector=setup[-3]
    original=inspector.inspect
    def inspect(payload):
        if any('untrusted contact' in s.get('snippet','') for s in payload.get('sources',[])):return False
        return original(payload)
    inspector.inspect=inspect
    search=setup[-1];fetch=search.replacement_evidence
    def evidence(*args):
        good=fetch(*args)['sources'][0]
        return {'sources':[{'url':'https://www.allrecipes.com/recipe/777/bad','title':'bad','snippet':'untrusted contact'},good]}
    search.replacement_evidence=evidence
    _,_,result=research(setup)
    assert result['candidates'],result
    assert all('untrusted contact' not in json.dumps(payload) for payload in setup[-2].payloads)


def test_public_cooking_measurement_is_not_an_address_but_real_address_still_rejected():
    from app.services.family_meals import inspect_payload
    inspector=Inspector()
    text='중불로 10분 볶습니다.'
    inspect_payload({'schema_version':'pre-cooking-public-v1','steps':[text]},inspector)
    assert any(text in p.get('steps',[]) for p in inspector.payloads)
    with pytest.raises(ValueError):
        inspect_payload({'schema_version':'pre-cooking-public-v1','steps':['서울시 강남구 123번지']},inspector)
    with pytest.raises(ValueError):
        inspect_payload({'schema_version':'pre-cooking-public-v1','member_id':PERSON,'steps':[text]},inspector)
    payload={'schema_version':'pre-cooking-public-v1','recipe_title':'볶음밥','source_term':'새우',
        'ingredients':['새우','강낭콩'],'steps':[text],'available_replacements':['오렌지']}
    inspect_payload(payload,inspector)
    assert any('강낭콩' in p.get('ingredients',[]) for p in inspector.payloads)
    class Refusing:
        def inspect(self,payload):return False
    with pytest.raises(ValueError):inspect_payload(payload,Refusing())


def test_external_only_recipe_is_review_material_and_cannot_start(setup,db):
    planner=setup[-2]
    def leads(payload):
        return {'candidates':[{'target_term':'관자','role_compatible':True,'method_compatible':True,
            'texture_similarity':'similar','comparison':'model hypothesis'}]},{}
    planner.pre_cooking_leads=leads
    _,_,result=research(setup)
    assert result['candidates']==[]
    assert result['review_materials'][0]['name']=='관자'
    assert result['review_materials'][0]['selection_allowed'] is False
    assert result['review_materials'][0]['portion_nutrition_status']=='not_confirmed'
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


@pytest.mark.parametrize('allergen,food',[('대두','두부'),('대두','템페'),('생선','동태살'),('생선','민어'),('생선','코다리'),('우유','치즈'),('참깨','참기름'),('달걀','계란')])
def test_positive_allergen_aliases_veto_related_foods_without_blocking_chicken(allergen,food):
    from app.services.allergen_terms import positive_match
    assert positive_match(allergen,[food])
    assert not positive_match(allergen,['닭고기','쌀'])
    assert not positive_match('새우',['연어','두부'])


def test_public_search_food_name_is_inspected_before_transport(monkeypatch):
    search=TavilyPublicFoodSearch(cache=Cache())
    calls=[]
    monkeypatch.setattr(search,'_search',lambda *args,**kwargs:calls.append(args) or {'sources':[]})
    inspector=Inspector()
    search.replacement_evidence('볶음밥','새우','오징어',inspector)
    assert inspector.payloads[0]['public_food_terms']==['볶음밥','새우','오징어']
    assert len(calls)==1
    class Refuse:
        def inspect(self,payload):return False
    with pytest.raises(SearchUnavailable):search.replacement_evidence('파스타','새우','오징어',Refuse())
    assert len(calls)==1


def test_second_allergen_in_retained_ingredients_vetoes_whole_alternative(setup,db):
    db.execute('UPDATE kini_private.members SET allergies=?',(json.dumps(['새우','달걀']),))
    facts=json.loads(db.execute("SELECT nutrition FROM public.ingredients WHERE id='ingredient:chicken'").fetchone()[0])
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',('ingredient:egg','달걀','protein',json.dumps(facts),'{}','refrigerated'))
    rows=json.loads(db.execute("SELECT ingredients FROM public.recipes WHERE id='recipe:chicken'").fetchone()[0])
    rows.append({'식자재ID':'ingredient:egg','이름':'달걀','중량_g':50,'연결상태':'이름 일치'})
    db.execute("UPDATE public.recipes SET ingredients=? WHERE id='recipe:chicken'",(json.dumps(rows),))
    repo=Repository(db,ACCOUNT)
    ctx=subject.context(repo,setup[2],'recipe:shrimp',allow_pending=True)
    assert not subject.variants(repo,ctx,'ingredient:shrimp','닭고기')
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_evidence_stages_cannot_skip_inspection_or_reuse_changed_family(setup,db):
    client,headers,rid,*_=setup
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
    first=client.post(path,json=body,headers=headers).json
    suggested=client.post(path,json={**body,'stage':'suggest','work_token':first['work_token']},headers=headers).json
    found=client.post(path,json={**body,'stage':'verify','work_token':suggested['work_token']},headers=headers).json
    assert found['next_stage']=='inspect' and len(setup[-2].payloads)==1
    skipped=client.post(path,json={**body,'stage':'assess','work_token':found['work_token']},headers=headers).json
    assert skipped['status']=='substitution_unavailable' and len(setup[-2].payloads)==1
    inspected=client.post(path,json={**body,'stage':'inspect','work_token':found['work_token']},headers=headers).json
    assert inspected['next_stage']=='assess'
    db.execute('UPDATE kini_private.members SET allergies=?',(json.dumps(['새우','닭고기']),))
    changed=client.post(path,json={**body,'stage':'assess','work_token':inspected['work_token']},headers=headers).json
    assert changed['status']=='substitution_unavailable' and len(setup[-2].payloads)==1


def test_portion_confirmation_uses_ingredient_identity_lookup_not_dish_substring(monkeypatch):
    from app.services import pre_cooking_preparation as prep,lg_kini_external_nutrition as external
    calls=[]
    def lookup(db,term,*,ingredient=False,ingredient_category=None):
        calls.append((term,ingredient,ingredient_category));return []
    monkeypatch.setattr(external,'food_options',lookup)
    class Repo:
        db=None
        def release(self,source):return None
    assert prep.food_options(Repo(),{'name':'새우','category':'어패류','nutrition':{}})==[]
    assert calls==[('새우',True,'어패류')]


def test_estimated_original_cannot_bypass_portion_confirmation_using_legacy_start(setup,db):
    client,headers,rid,*_=setup
    cooking=json.loads(db.execute("SELECT cooking FROM public.recipes WHERE id='recipe:chicken'").fetchone()[0])
    cooking['인분추정']={'status':'estimated'}
    db.execute("UPDATE public.recipes SET cooking=? WHERE id='recipe:chicken'",(json.dumps(cooking),))
    result=client.post('/api/cooking-sessions',json={'recommendation_request_id':rid,'recipe_id':'recipe:chicken','confirmed':True},headers=headers)
    assert result.status_code==400,result.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
