"""Real public facts, isolated SQL/auth, explicitly simulated portion confirmation.

This is NOT a production household session or a user's final portion approval.
Catalog injection is limited to this test; production publication stays pending.
"""
from pathlib import Path
from copy import deepcopy
import json
import pytest
from test_lg_kini_contract import db,http,ACCOUNT,request_conditions
from test_pre_cooking_substitutions import Cache,Inspector,Planner,Search
from app.services.lg_kini_repository import Repository
from app.services import pre_cooking_substitutions as feature

FACTS=Path(__file__).parent/'fixtures/public_shrimp_squid_adaptation.json'

@pytest.fixture
def public_case(http,db,monkeypatch):
    facts=json.loads(FACTS.read_text(encoding='utf-8'))
    catalog=facts['catalog'];recipes=[facts['source'],facts['variant']]
    for row in catalog.values():
        db.execute('INSERT INTO public.ingredients VALUES (?,?,?,?,?,?)',
            (row['id'],row['name'],row['category'],json.dumps(row['nutrition']),json.dumps(row.get('details',{})),row.get('storage_type','unknown')))
    release=next(catalog[i]['details']['release_id'] for i in facts['food_choice_ids'].values())
    db.execute('INSERT INTO sources.registry VALUES (?,?)',('mfds_raw_nutrition','approved'))
    db.execute('INSERT INTO sources.releases VALUES (?,?,?)',(release,'mfds_raw_nutrition','published'))
    db.execute('INSERT INTO sources.active_data_releases VALUES (?,?,?,?)',('mfds_raw_nutrition',release,1,'published'))
    monkeypatch.setattr(Repository,'recipes',lambda repo:deepcopy(recipes))
    # This isolated fixture contains the active raw-food release only.
    # The separate public.foods catalog adapter has its own integration tests.
    from app.services import lg_kini_external_nutrition
    monkeypatch.setattr(lg_kini_external_nutrition,'food_options',lambda *args,**kwargs:[])
    client,headers=http;cache=Cache()
    client.application.config.update(B_PRE_COOKING_CACHE=cache,B_RANKING_INSPECTOR=Inspector(),B_RANKING_CLIENT=Planner(),B_PUBLIC_FOOD_SEARCH=Search())
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',('declared',json.dumps(['새우'])))
    result=client.post('/api/recommendations',json=request_conditions(),headers=headers)
    assert result.status_code==201,result.json
    assert result.json.get('status')=='no_safe_recommendation',result.json
    assert result.json['recommendations']==[]
    assert result.json['allergy_review_candidates'][0]['nutrition_status']=='unconfirmed_reference_scenario'
    rid=result.json['request_id'];source_id=facts['source']['id']
    ctx=feature.context(Repository(db,ACCOUNT),rid,source_id,allow_pending=True)
    items=feature.variants(Repository(db,ACCOUNT),ctx,'ingredient:cocktail-shrimp','오징어')
    assert len(items)==1
    assessment={'role_compatible':True,'method_compatible':True,'texture_similarity':'unknown',
        'comparison':'Actual public squid fried-rice combination, no equal-texture/direct-swap claim.',
        'claims':[{'kind':'same_dish','source_code':'source_1','quote':'오징어볶음밥'},
                  {'kind':'retained_core','source_code':'source_1','quote':'오징어(몸통), 당근, 애호박, 양파, 대파, 밥.'}]}
    proof=feature.verify_evidence(ctx,'ingredient:cocktail-shrimp',items[0],{'sources':facts['sources']},assessment)
    proof['measurement_scope']='isolated_public_data_scenario_not_final_user_approval'
    cache.set(feature.proof_key(ctx,'ingredient:cocktail-shrimp',items[0]),json.dumps(proof).encode(),86400)
    return client,headers,rid,cache,facts


def test_reviewed_public_reference_is_honest_and_rechecked(public_case,db,monkeypatch):
    client,headers,rid,cache,facts=public_case
    result=client.get('/api/recommendations/'+rid,headers=headers)
    assert result.json['allergy_review_candidates'][0]['recipe_ref']['source']=='reviewed_public_recipe'
    changed=deepcopy(facts['source']);changed['_reviewed_public_reference']['version']='changed-manifest'
    monkeypatch.setattr(Repository,'recipes',lambda repo:[changed])
    assert client.get('/api/recommendations/'+rid,headers=headers).json['status']=='stale_unvalidated'


def test_unconfirmed_public_recipe_cannot_start_without_preparation(public_case):
    client,headers,rid,cache,facts=public_case
    response=client.post('/api/cooking-sessions',json={'recommendation_request_id':rid,
        'recipe_id':facts['source']['id'],'confirmed':True},headers=headers)
    assert response.status_code==400

def confirm_portions(case,*,target='source',selection=None,source_token=None):
    client,headers,rid,cache,facts=case
    route='/api/recommendations/'+rid+'/preparation'
    common={'recipe_id':facts['source']['id'],'target':target,**({'selection_token':selection} if selection else {}),
        **({'preparation_token':source_token} if source_token else {})}
    form=client.post(route,json={**common,'action':'inspect'},headers=headers)
    assert form.status_code==200,form.json
    form=form.json['preparation'];lines=[]
    for row in form['lines']:
        chosen={'line_index':row['line_index'],'ingredient_id':row['ingredient_id'],'quantity_g':row['quantity_g']}
        ref=facts['food_choice_ids'].get(row['ingredient_id'])
        if ref:
            food=facts['catalog'][ref]
            chosen.update(food_id=food['details']['external_id'],food_release_id=food['details']['release_id'],food_identity_confirmed=True)
        lines.append(chosen)
    # Deliberately simulated for testing. The actual user has NOT confirmed this.
    response=client.post(route,json={**common,'action':'confirm','confirmation':{
        'snapshot':form['snapshot'],'confirmed':True,'recipe_servings':1.,'planned_servings':1.,'lines':lines}},headers=headers)
    assert response.status_code==200,response.json
    return response.json['preparation_token']

@pytest.mark.parametrize('extra_conflict',[None,'오징어','옥수수'])
def test_actual_public_recipe_candidate_preview_and_isolated_start(public_case,db,extra_conflict):
    client,headers,rid,cache,facts=public_case
    route='/api/recommendations/'+rid+'/pre-cooking-substitutions';source_id=facts['source']['id']
    result=client.post(route,json={'recipe_id':source_id,'source_ingredient_id':'ingredient:cocktail-shrimp'},headers=headers)
    assert result.status_code==200,result.json
    assert [r['name'] for r in result.json['candidates']]==['오징어']
    selection=result.json['candidates'][0]['selection_token']
    pending=client.post(route+'/preview',json={'recipe_id':source_id,'selection_token':selection},headers=headers)
    assert pending.status_code==200 and pending.json['status']=='preparation_required',pending.json
    assert pending.json['alternative_preparation']['lines'][1]['quantity_status']=='unconfirmed_proposal'
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    source_token=confirm_portions(public_case)
    # Rebind the unchanged evidence to the newly confirmed source scope.
    result=client.post(route,json={'recipe_id':source_id,'source_ingredient_id':'ingredient:cocktail-shrimp',
        'preparation_token':source_token},headers=headers)
    assert [r['name'] for r in result.json['candidates']]==['오징어'],result.json
    selection=result.json['candidates'][0]['selection_token']
    alternative_token=confirm_portions(public_case,target='alternative',selection=selection,source_token=source_token)
    plan=client.post(route+'/preview',json={'recipe_id':source_id,'selection_token':selection,
        'preparation_token':source_token,'alternative_preparation_token':alternative_token},headers=headers)
    assert plan.status_code==200 and plan.json['status']=='substitution_preview',plan.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    if extra_conflict:db.execute('UPDATE kini_private.members SET allergies=?',(json.dumps(['새우',extra_conflict]),))
    body={'recommendation_request_id':rid,'recipe_id':source_id,'confirmed':True,'confirmation_token':plan.json['confirmation_token']}
    started=client.post('/api/cooking-sessions',json=body,headers=headers)
    assert started.status_code==(400 if extra_conflict else 201),started.json
    if not extra_conflict:
        assert started.json['steps']==plan.json['steps']
        assert started.json['nutrition_per_serving']==plan.json['nutrition_per_serving']
        assert client.post('/api/cooking-sessions',json=body,headers=headers).json['id']==started.json['id']
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==(0 if extra_conflict else 1)
