"""Verified public reference facts; API writes remain isolated synthetic SQL."""
import json
import pytest
from test_lg_kini_contract import db, http
from test_pre_cooking_substitutions import setup
from test_recipe_adaptation import generic_case
from app.services import reviewed_food_references as refs
from app.services.recipe_adaptation import check_composition, AdaptationUnavailable


def test_water_sodium_is_from_distinct_official_rows_not_an_assumed_zero():
    choices=refs.options({'name':'물'})
    assert [r['nutrition']['sodium_mg'] for r in choices]==[4,2]
    assert all(r['external_id'] in {'173647','174158'} and r['source_sha256'] for r in choices)
    assert refs.options({'name':'정제수'})==[]  # Not silently equated to US tap water.


@pytest.mark.parametrize('product,allergy,expected',[
    ('lkk-kr-premium-oyster','밀','family_condition_conflict'),
    ('lkk-kr-premium-oyster','굴','family_condition_conflict'),
    ('lkk-kr-premium-oyster','가리비','family_condition_conflict'),
    ('lkk-kr-premium-oyster','새우','composition_unknown'),
    ('lkk-kr-chicken-stock','닭고기','family_condition_conflict'),
    ('lkk-kr-chicken-stock','우유','family_condition_conflict'),
    ('lkk-kr-chicken-stock','새우','composition_unknown'),
])
def test_manufacturer_label_and_facility_warning_do_not_clear_unknown_origins(product,allergy,expected,monkeypatch):
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    record=next(r for r in refs.records() if r['code']==product)
    row={'id':'food:test','name':record['ingredient_labels'][0],'category':'sauce','nutrition':{},'details':{}}
    selected=refs.selected(row,product)
    class Repo:db=None
    ctx={'ingredients':{row['id']:row},'people':[{'allergies':[allergy],'constraints':[],'allergy_status':'declared'}],
        'recommendation':{'conditions':{}}}
    with pytest.raises(AdaptationUnavailable) as error:
        check_composition(Repo(),ctx,{'ingredients':[{'ingredient_id':row['id']}],
            '_nutrition_overrides':{row['id']:selected}})
    assert error.value.code==expected
    assert selected['nutrition']=={}  # No generic sauce nutrient reuse.


def test_reference_tampering_is_rejected():
    row=refs.selected({'id':'water','name':'물','details':{},'nutrition':{}},'water-tap-usda-173647')
    row['nutrition']['sodium_mg']=0
    with pytest.raises(ValueError):refs.verify_snapshot(row)


def test_hot_tuna_requires_exact_product_and_rejects_peanut_facility_label(monkeypatch):
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    row={'id':'tuna','name':'고추참치통조림','category':'수산가공품','nutrition':{},'details':{}}
    choices=refs.options(row)
    assert {r['code'] for r in choices}=={
        'sajo-hot-tuna-100g-20261215','dongwon-hot-tuna-150g-20261215'}
    class Repo:db=None
    ctx={'ingredients':{'tuna':row},'people':[{'allergies':['땅콩'],'constraints':[],
        'allergy_status':'declared'}],'recommendation':{'conditions':{}}}
    recipe={'ingredients':[{'ingredient_id':'tuna'}]}
    with pytest.raises(AdaptationUnavailable) as unknown:
        check_composition(Repo(),ctx,recipe)
    assert unknown.value.code=='composition_unknown'
    sajo=refs.selected(row,'sajo-hot-tuna-100g-20261215')
    recipe['_nutrition_overrides']={'tuna':sajo}
    check_composition(Repo(),ctx,recipe)
    assert sajo['nutrition']['sodium_mg']==580
    assert set(sajo['details']['reviewed_product_composition']['declared_allergens'])=={'토마토','밀','대두'}
    refs.verify_snapshot(sajo)
    dongwon=refs.selected(row,'dongwon-hot-tuna-150g-20261215')
    recipe['_nutrition_overrides']={'tuna':dongwon}
    with pytest.raises(AdaptationUnavailable) as conflict:
        check_composition(Repo(),ctx,recipe)
    assert conflict.value.code=='family_condition_conflict'
    assert '땅콩' in dongwon['details']['reviewed_product_composition']['may_contain']


def test_short_food_choice_precedes_model_call_and_changes_actual_sodium(generic_case,db):
    client,headers,rid,cache,model,*_=generic_case
    db.execute('INSERT INTO public.ingredients(id,name,category,nutrition,details,storage_type) VALUES (?,?,?,?,?,?)',('ingredient:plain-water','물','음료','{}','{}','ambient'))
    db.execute("UPDATE public.recipes SET cooking=? WHERE id='recipe:shrimp'",
        (json.dumps({'조리단계':[{'설명':'물에 원본 재료를 조리합니다.'}]}),))
    original=model.adapt_recipe;calls=[]
    def with_water(payload):
        calls.append(payload)
        raw,stats=original(payload)
        code=next(s.split(':',1)[0] for s in payload['alternative_recipe']['ingredients'] if s.split('|')[0].strip().endswith(': 물'))
        raw['ingredients'].append({'source_index':None,'food_code':code,'quantity_g':300,
            'preparation':'선택한 음용수의 질량을 계량합니다.','reason':'원본 단계의 누락된 물 양에 대한 AI 제안'})
        raw['steps'].insert(0,'물 300g을 냄비에 넣습니다.')
        return raw,stats
    model.adapt_recipe=with_water
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    body={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'}
    result=client.post(path,json=body,headers=headers)
    for _ in range(16):
        if result.json['status']!='research_required':break
        result=client.post(path,json={**body,'stage':result.json['next_stage'],'work_token':result.json['work_token']},headers=headers)
    assert result.json['status']=='food_identity_required',result.json
    assert result.json['clarifications'][0]['ingredient_id']=='ingredient:plain-water'
    assert calls==[]
    continued=client.post(path,json={**body,'stage':result.json['next_stage'],'work_token':result.json['work_token'],
        'food_choices':{'ingredient:plain-water':'water-tap-usda-173647'}},headers=headers)
    assert continued.json['status']=='substitutions_available',continued.json
    plan=client.post(path+'/preview',json={'recipe_id':'recipe:shrimp',
        'selection_token':continued.json['candidates'][0]['selection_token']},headers=headers)
    assert plan.status_code==200,plan.json
    assert plan.json['nutrition_per_serving']['sodium_mg']==57
    assert plan.json['nutrition_comparison']['before']['per_serving']['sodium_mg'] is None
    assert len(calls)==1
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0


def test_privacy_frames_are_bounded_without_creating_an_api_budget(generic_case,db,monkeypatch,tmp_path):
    import sqlite3
    cache_file=tmp_path/'public-privacy-cache.sqlite'
    monkeypatch.setenv('KINI_PUBLIC_EVIDENCE_CACHE_FILE',str(cache_file))
    client,headers,rid,cache,model,*_=generic_case
    inspector=client.application.config['B_RANKING_INSPECTOR']
    db.execute("UPDATE public.recipes SET external_id='12345' WHERE id='recipe:chicken'")
    path='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    result=client.post(path,json={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'},headers=headers)
    selection=result.json['candidates'][0]['selection_token']
    body={'recipe_id':'recipe:shrimp','selection_token':selection}
    for _ in range(16):
        before=len(inspector.payloads)
        result=client.post(path+'/preview',json={**body,'stage':'inspect'},headers=headers)
        assert result.status_code==200,result.json
        assert len(inspector.payloads)-before<=2
        assert model.payloads==[]
        if result.json['status']=='recipe_inspection_ready':break
        assert result.json['status']=='recipe_inspection_pending'
    assert result.json['status']=='recipe_inspection_ready'
    inspected=len(inspector.payloads)
    result=client.post(path+'/preview',json={**body,'stage':'generate'},headers=headers)
    assert result.status_code==200 and result.json['status']=='substitution_preview',result.json
    assert len(inspector.payloads)==inspected
    assert len(model.payloads)==1
    with sqlite3.connect(cache_file) as db:
        assert [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]==['public_evidence_cache']


@pytest.mark.parametrize('change',['remove_allergen','clear_unknown','change_code'])
def test_stored_product_composition_cannot_drift_from_its_source(change):
    row=refs.selected({'id':'sauce','name':'굴소스','details':{},'nutrition':{}},'lkk-kr-premium-oyster')
    if change=='remove_allergen':row['details']['reviewed_product_composition']['declared_allergens']=[]
    elif change=='clear_unknown':row['details']['reviewed_product_composition']['unresolved_components']=[]
    else:row['details']['selected_food_reference']='water-tap-usda-173647'
    with pytest.raises(ValueError):refs.verify_snapshot(row)


def test_contextual_latte_body_and_pancake_family_are_culinary_hints_only():
    from app.services.recipe_combinations import family
    from app.services.pre_cooking_substitutions import recipe_role
    assert family('단호박두부팬케이크')=='pancake'
    assert family('자두 라떼')=='latte'
    source={'name':'자두','category':'과일류'};target={'name':'고구마','category':'서류'}
    assert recipe_role(source,{'name':'자두 라떼'})==recipe_role(target,{'name':'군고구마 라떼'})=='blended_body'
    assert recipe_role({'name':'우유','category':'우유및유제품'},{'name':'자두 라떼'})=='liquid_sauce'
    assert recipe_role(source,{'name':'과일 샐러드'})=='fruit'
    from app.services.ai.pre_cooking_schema import PublicCulinaryPayload
    PublicCulinaryPayload.model_validate({'schema_version':'pre-cooking-public-v1','recipe_title':'자두 라떼',
        'ingredients':['자두','우유'],'steps':['재료를 갈아 줍니다.'],'source_term':'자두',
        'available_replacements':['고구마'],'source_role':'blended_body',
        'replacement_roles':[{'candidate_code':'replacement_1','role':'blended_body'}]})


@pytest.mark.parametrize('code,name',[
    ('hikari-organic-red-miso-ca-500g','미소된장'),
    ('clearspring-brown-rice-miso-soup-4x15g','미소육수')])
def test_official_product_contents_are_checked_against_every_family_member(code,name,monkeypatch):
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    row=refs.selected({'id':'product','name':name,'details':{},'nutrition':{}},code)
    class Repo:db=None
    person=lambda allergy:{'allergies':[allergy],'constraints':[],'allergy_status':'declared'}
    ctx={'ingredients':{'product':row},'people':[person('우유')],'recommendation':{'conditions':{}}}
    recipe={'ingredients':[{'ingredient_id':'product'}]}
    check_composition(Repo(),ctx,recipe)
    ctx['people'].append(person('대두'))
    with pytest.raises(AdaptationUnavailable) as e:check_composition(Repo(),ctx,recipe)
    assert e.value.code=='family_condition_conflict'
    assert row['details']['reviewed_product_composition']['may_contain_status']=='not_published_on_product_page'


def test_manufacturer_serving_basis_and_concentrate_are_not_confused(db):
    from app.services.recipe_adaptation import nutrition_summary
    from app.services.lg_kini_repository import Repository
    from test_lg_kini_contract import ACCOUNT
    miso=refs.selected({'id':'miso','name':'미소된장','details':{},'nutrition':{}},'hikari-organic-red-miso-ca-500g')
    soup=refs.selected({'id':'soup','name':'미소육수','details':{},'nutrition':{}},'clearspring-brown-rice-miso-soup-4x15g')
    assert miso['nutrition']['basis_amount']==18
    ctx={'ingredients':{'miso':miso,'soup':soup},'servings':1}
    recipe={'servings':1,'ingredients':[{'ingredient_id':'miso','quantity_g':18},{'ingredient_id':'soup','quantity_g':15}]}
    after=nutrition_summary(Repository(db,ACCOUNT),ctx,recipe)['total']
    assert after['energy_kcal']==pytest.approx(35+159*.15)
    assert after['sodium_mg']==pytest.approx(830+5520*.15)
    assert after['fiber_g'] is None
    evidence=soup['_food_reference']['nutrition_evidence']['sodium_derivation']
    assert evidence['status']=='derived_from_declared_salt_not_measured_sodium'
    assert soup['_food_reference']['usage']['water_unit']=='ml'
    assert soup['_food_reference']['usage']['product_amount']==15
    assert all(r['code']=='lkk-kr-chicken-stock' for r in refs.options({'name':'닭 육수'}))


@pytest.mark.parametrize('replaced_product',[False,True])
def test_product_instructions_reach_public_model_input_but_removed_product_needs_no_choice(replaced_product,monkeypatch):
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    from app.services.recipe_adaptation import payload_for
    from app.services.ai.pre_cooking_schema import PublicCulinaryEvidencePayload
    facts={'basis_amount':100,'basis_unit':'g','energy_kcal':50,'protein_g':1,'carbohydrate_g':1,'fat_g':1,'sodium_mg':10}
    def food(i,name,category='protein',nutrition=None):return {'id':i,'name':name,'category':category,'details':{},'nutrition':facts if nutrition is None else nutrition}
    source=food('source','된장' if replaced_product else '새우','sauce' if replaced_product else 'protein',{} if replaced_product else facts)
    target=food('target','버섯육수' if replaced_product else '닭고기','sauce' if replaced_product else 'protein')
    stock=food('stock','미소육수','sauce',{})
    cat={r['id']:r for r in (source,target,stock)}
    def recipe(identifier,main):
        rows=[{'ingredient_id':main['id'],'name':main['name'],'quantity_g':70}]
        if not replaced_product:rows.append({'ingredient_id':'stock','name':'미소육수','quantity_g':15})
        return {'id':identifier,'name':main['name']+'국','ingredients':rows,'steps':[main['name']+'를 익힙니다.'],'servings':1}
    ctx={'recipe':recipe('original',source),'ingredients':cat,'servings':1,
        'people':[{'allergies':['대두'] if replaced_product else ['새우'],'constraints':[]}],
        'recommendation':{'conditions':{}},'food_choices':{} if replaced_product else {'stock':'clearspring-brown-rice-miso-soup-4x15g'}}
    item={'target_id':'target','target_name':target['name'],'variant':recipe('reference',target)}
    class Repo:db=None
    payload,mapping=payload_for(Repo(),ctx,'source',item,{'sources':[]})
    PublicCulinaryEvidencePayload.model_validate(payload)
    if replaced_product:assert payload['sources']==[]
    else:
        assert any('200ml' in s['snippet'] and '15g' in s['snippet'] for s in payload['sources'])
        stock=next(r for r in mapping.values() if r['id']=='stock')
        assert stock['_food_reference']['usage']['water_unit']=='ml'



def test_changed_product_form_same_grams_are_ai_proposal(generic_case,db):
    from copy import deepcopy
    from test_lg_kini_contract import ACCOUNT
    from app.services.lg_kini_repository import Repository
    from app.services import pre_cooking_substitutions as pre
    from app.services.recipe_adaptation import materialize
    client,headers,rid,cache,model,*_=generic_case
    repo=Repository(db,ACCOUNT)
    ctx=pre.context(repo,rid,'recipe:shrimp',allow_pending=True,cache=cache)
    ctx['recipe']=deepcopy(ctx['recipe']);ctx['ingredients']=deepcopy(ctx['ingredients'])
    old=ctx['recipe']['ingredients'][1];old['name']='된장'
    selected=refs.selected({**ctx['ingredients'][old['ingredient_id']],'name':'미소된장국베이스'},'clearspring-brown-rice-miso-soup-4x15g')
    ctx['recommendation']['conditions']={'purchase_allowed':True}
    grams=old['quantity_g']*ctx['servings']/ctx['recipe']['servings']
    item={'target_id':'ingredient:chicken','target_name':model.target,'variant':{}}
    raw={'role_compatible':True,'method_compatible':True,'compatibility_reason':'synthetic metadata regression',
        'servings':ctx['servings'],'cook_time_minutes':22,'texture_change':'합성 검증',
        'ingredients':[{'source_index':0,'food_code':'food_1','quantity_g':70,'preparation':'손질','reason':'대체'},
            {'source_index':1,'food_code':'food_2','quantity_g':grams,'preparation':'농축 페이스트','reason':'선택 제품으로 조정한 AI 추정량'}],
        'steps':[model.target+' 70g을 익힙니다.','미소된장국베이스를 넣습니다.']}
    result=materialize(repo,ctx,'ingredient:shrimp',item,{'sources':[]},raw,
        {'food_1':ctx['ingredients']['ingredient:chicken'],'food_2':selected})['variant']
    line=result['ingredients'][1]
    assert line['quantity_g']==grams
    assert line['original_name']=='된장' and line['name']=='미소된장국베이스'
    assert line['quantity_basis']=='ai_adjustment' and line['quantity_status']=='ai_proposed'
    assert result['ingredients'][1]['nutrition_reference']['reference_code']=='clearspring-brown-rice-miso-soup-4x15g'
