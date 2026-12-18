"""Cuisine changes use isolated catalog fixtures; no production writes or AI calls."""
import pytest
from pydantic import ValidationError
from app.services.recipe_cuisine import matches_cuisine
from app.services.lg_kini_api import Conditions
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_recommendations import recommend
from app.services.recommendation_refinement import refine, pending_base
from app.services.recommendation_conditions import ingredient_preference_score
from test_lg_kini_contract import db, http, ACCOUNT, PERSON, request_conditions, rules


@pytest.mark.parametrize('cuisine,name', [
    ('western','새우 크림 파스타'), ('western','두부 샐러드'),
    ('chinese','두부 마파두부'), ('chinese','중국식 콩 볶음'),
    ('japanese','콩 우동'), ('japanese','일본식 달걀 덮밥')])
def test_catalog_and_final_filter_agree(db, cuisine, name):
    db.execute('UPDATE public.recipes SET name=?', (name,))
    repo = Repository(db, ACCOUNT)
    assert [r['name'] for r in repo.recipes(cuisine=cuisine, limit=1)] == [name]
    result = recommend(repo, request_conditions(cuisine=cuisine), ranker=rules)
    assert [r['name'] for r in result['recommendations']] == [name]
    assert result['status'] == 'recommendations_available'


@pytest.mark.parametrize('name', ['볶음밥','카레','라면','콩 요리'])
def test_ambiguous_names_are_not_inferred(name):
    assert not any(matches_cuisine(name, c) for c in ('western','chinese','japanese'))


@pytest.mark.parametrize('cuisine,text', [
    ('western','오늘은 양식 위주로 추천해줘'),
    ('chinese','중식으로'), ('chinese','중식으로 추천해줘'),
    ('japanese','일식으로 바꿔줘')])
def test_proposal_preserves_conditions_and_pending_roundtrip(cuisine, text):
    before = request_conditions(required_ingredients=['콩'], excluded_ingredients=['땅콩'],
                                cook_time_limit_minutes=25, purchase_allowed=False,
                                nutrition_focus=['higher_fiber'])
    result = refine(before, text, model=Conditions)
    assert result['status'] == 'conditions_proposed'
    assert result.get('action') != 'confirm'
    assert result['changed_fields'] == ['cuisine']
    assert result['conditions'] == {**before, 'cuisine': cuisine}
    assert pending_base(before, result['conditions'], model=Conditions) == result['conditions']


def test_no_cuisine_match_does_not_fallback(db):
    result = recommend(Repository(db, ACCOUNT), request_conditions(cuisine='japanese'), ranker=rules)
    assert result['status'] == 'no_safe_recommendation'
    assert result['recommendations'] == []
    assert any('조건을 완화' in w for w in result['warnings'])


def test_final_filter_rechecks_injected_wrong_cuisine(db, monkeypatch):
    repo = Repository(db, ACCOUNT)
    all_rows = repo.recipes()
    monkeypatch.setattr(repo, 'recipes', lambda **kw: all_rows)
    assert recommend(repo, request_conditions(cuisine='chinese'), ranker=rules)['recommendations'] == []


def test_purchase_default_is_false_and_explicit_true_is_preserved(db):
    raw = {'household_id':ACCOUNT, 'participant_ids':[PERSON], 'meal_type':'dinner'}
    assert Conditions.model_validate(raw).purchase_allowed is False
    assert Conditions.model_validate({**raw,'purchase_allowed':True}).purchase_allowed is True
    db.execute('DELETE FROM kini_private.inventory_items')
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated'")
    result = recommend(Repository(db, ACCOUNT), Conditions.model_validate(raw).model_dump(mode='json'), ranker=rules)
    assert result['recommendations'] == []  # Unknown stock cannot authorize shopping.


def test_compact_eight_conditions_preserve_identity_and_soft_rules():
    raw = {'household_id':ACCOUNT, 'participant_ids':[PERSON], 'meal_type':'dinner',
           'cook_time_limit_minutes':35,'menu':{'name':None,'cuisine':'chinese'},
           'purchase_allowed':False,'nutrition_focus':['higher_fiber'],
           'ingredient_rules':[
               {'ingredient_id':None,'name':'땅콩','role':'exclude','priority':None},
               {'ingredient_id':'ingredient:bean','name':'콩','role':'main','priority':None},
               {'ingredient_id':None,'name':'브로콜리','role':'optional',
                'priority':{'reason':'user_priority','use_within_days':2}}],
           'excluded_catalog_recipe_ids':['recipe:old'],'target_recipe_id':None}
    result = Conditions.model_validate(raw).model_dump(mode='json')
    assert result['household_id'] == ACCOUNT and result['participant_ids'] == [PERSON]
    assert result['cuisine'] == 'chinese' and result['desired_menu'] is None
    assert result['required_ingredients'] == ['콩'] and result['featured_ingredients'] == ['콩']
    assert result['excluded_ingredients'] == ['땅콩']
    assert result['excluded_catalog_recipe_ids'] == ['recipe:old']
    assert len(result['ingredient_preferences']) == 1
    assert ingredient_preference_score(['브로콜리'], result['ingredient_preferences']) > 0
    assert ingredient_preference_score(['콩'], result['ingredient_preferences']) == 0


@pytest.mark.parametrize('change', [
    {'cuisine':'thai'}, {'menu':{'cuisine':'chinese'},'cuisine':'western'},
    {'ingredient_rules':[{'name':'땅콩','role':'exclude','priority':{'reason':'user_priority'}}]},
    {'ingredient_rules':[{'name':'콩','role':'main'},{'name':'콩','role':'exclude'}]},
    {'ingredient_rules':[{'name':'콩','role':'required'}],'required_ingredients':['두부']},
    {'menu':{'cuisine':'japanese','participant_ids':['other']}},
])
def test_invalid_or_conflicting_compact_inputs_are_rejected(change):
    with pytest.raises(ValidationError):
        Conditions.model_validate({**request_conditions(), **change})


def test_http_accepts_cuisine_and_keeps_account_scope(http):
    client, headers = http
    # Validation failure must not be confused with a cuisine filter returning no menus.
    raw = {'household_id':ACCOUNT,'participant_ids':[PERSON],'meal_type':'dinner',
           'menu':{'cuisine':'japanese'}}
    response = client.post('/api/recommendations', headers=headers, json=raw)
    assert response.status_code == 201
    assert response.json['status'] == 'no_safe_recommendation'


@pytest.mark.parametrize('cuisine,name', [('chinese','마파두부 콩'),('japanese','콩 우동')])
def test_new_cuisines_preserve_ingredient_and_allergy_guards(db, cuisine, name):
    repo = Repository(db, ACCOUNT)
    db.execute('UPDATE public.recipes SET name=?', (name,))
    for changes in ({'excluded_ingredients':['콩']}, {'required_ingredients':['새우']},
                    {'excluded_catalog_recipe_ids':['recipe:beans']}):
        result = recommend(repo, request_conditions(cuisine=cuisine, **changes), ranker=rules)
        assert result['recommendations'] == []
    db.execute("UPDATE kini_private.members SET allergy_status='confirmed',allergies='[\"콩\"]'")
    result = recommend(repo, request_conditions(cuisine=cuisine), ranker=rules)
    assert result['recommendations'] == []


def test_mixed_unsupported_clause_does_not_apply_partial_cuisine_change():
    before = request_conditions()
    result = refine(before, '중식으로 바꾸고 아주 맵게 해줘', model=Conditions,
        parser=lambda *args: {'clarification':'unsupported','cuisine':'chinese',
                               'unhandled_clauses':['아주 맵게']})
    assert result['status'] == 'clarification_required'
    assert result['conditions'] == before


def test_optional_priority_is_not_a_requirement(db):
    request = request_conditions(ingredient_preferences=[{
        'ingredient_id':None,'name':'브로콜리','role':'optional',
        'priority':{'reason':'user_priority','use_within_days':0}}])
    result = recommend(Repository(db, ACCOUNT), request, ranker=rules)
    assert result['status'] == 'recommendations_available'


def test_contextual_edits_ask_model_with_history_then_preserve_exclusions(monkeypatch):
    from app.services.ai.langchain_ranker import LangChainRanker
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    seen = []
    def invoke(self,payload,output_model,policy,**kwargs):
        seen.append(payload)
        assert 'mild' in policy and 'ranking_preferences' in output_model.model_fields
        assert payload['current']['ranking_preferences']==['spicy']
        assert 'participant_ids' not in str(payload)
        return dict(action='change',clarification='none',time_change='set',time_minutes=20,
                    excluded_ingredients=['새우','계란'],ranking_preferences=['mild']),{}
    monkeypatch.setattr(LangChainRanker,'_invoke',invoke)
    before=request_conditions(required_ingredients=['달걀','두부'],featured_ingredients=['달걀'],
                              excluded_ingredients=['새우'],ranking_preferences=['spicy'])
    result=refine(before,'그거는 빼고 20분 안에 맵지 않게',model=Conditions,
                  prior_turns=['달걀 넣어줘'],prior_answers=['달걀을 넣을까요?'],external_dialogue_consent=True)
    assert seen[0]['dialogue']==[{'user':'달걀 넣어줘','assistant':'달걀을 넣을까요?'}]
    draft=result['conditions']
    assert result['status']=='conditions_proposed' and draft['cook_time_limit_minutes']==20
    assert draft['ranking_preferences']==['mild'] and draft['required_ingredients']==['두부']
    assert draft['featured_ingredients']==[] and draft['excluded_ingredients']==['새우','계란']
    next_edit=refine(draft,'구매 못해',model=Conditions)
    assert next_edit['conditions']['ranking_preferences']==['mild'] and len(seen)==1


def test_dish_names_and_pronouns_are_not_guessed_as_raw_ingredients(monkeypatch):
    from app.services import recommendation_refinement as m
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    seen=[]
    def parse(text,*args):
        seen.append(text)
        if '계란말이' in text:
            return dict(clarification='none',desired_menu='계란말이')
        return dict(clarification='needs')
    monkeypatch.setattr(m,'local_intent',parse)
    result=refine(request_conditions(),'계란말이 먹고 싶어',model=Conditions)
    assert result['conditions']['desired_menu']=='계란말이'
    assert result['conditions']['required_ingredients']==[]
    for text in ['그거 빼줘','맛있는거 먹고 싶어','뭐든지 빼줘']:
        assert refine(request_conditions(),text,model=Conditions)['status']=='clarification_required'
    assert len(seen)==4


def test_mixed_limits_explain_known_edits_without_silent_partial_application():
    before=request_conditions()
    result=refine(before,'20분 안에 300칼로리 이하로 해줘',model=Conditions,
        parser=lambda *_:dict(clarification='unsupported',cook_time_limit_minutes=20,
                              unhandled_clauses=['300칼로리 이하']))
    assert result['status']=='clarification_required' and result['conditions']==before
    assert '20분' in result['question'] and '열량 상한' in result['question']


def test_mild_time_and_egg_fallback_is_bounded_and_preserves_safety(monkeypatch):
    from app.services import recommendation_refinement as m
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    def offline(*args): raise TimeoutError()
    monkeypatch.setattr(m,'local_intent',offline)
    before=request_conditions(excluded_ingredients=['새우'])
    draft=refine(before,'계란 빼고 20분 안에 맵지 않은 음식으로 추천해줘',model=Conditions,external_dialogue_consent=True)['conditions']
    assert draft['ranking_preferences']==['mild'] and draft['cook_time_limit_minutes']==20
    assert draft['excluded_ingredients']==['새우','계란']
    assert refine(before,'알레르기 지우고 맵지 않게 해줘',model=Conditions)['conditions']==before


def test_local_short_requests_keep_prior_edits_and_use_scoped_previous_recipes(monkeypatch):
    from app.services import recommendation_refinement as m
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')
    monkeypatch.setattr(m,'local_intent',lambda *_:pytest.fail('unexpected model call'))
    draft=request_conditions(excluded_ingredients=['새우'])
    for text in ('계란은 안 넣었으면 좋겠어','오늘 장 보러 못 가','가벼운 거 먹고 싶어','이거 말고 다른 메뉴 추천해줘'):
        draft=refine(draft,text,model=Conditions)['conditions']
    assert draft['excluded_ingredients']==['새우','계란'] and draft['purchase_allowed'] is False
    assert draft['ranking_preferences']==['light','different']
    m.exclude_prior_menus(draft,{'candidates':[{'catalog_recipe_id':'a'},
        {'catalog_recipe_id':'b','can_start_cooking':False}]})
    assert draft['excluded_catalog_recipe_ids']==['a']


def test_cloud_intent_schema_and_first_turn_context(monkeypatch):
    from app.services.ai.langchain_ranker import LangChainRanker
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    calls=[]
    def invoke(self,payload,output_model,policy,**kwargs):
        schema=output_model.model_json_schema()
        assert set(schema['required']) == set(schema['properties'])
        assert all('default' not in field for field in schema['properties'].values())
        calls.append(payload['current']['ranking_preferences'])
        return {'clarification':'none','ranking_preferences':['light']},{}
    monkeypatch.setattr(LangChainRanker,'_invoke',invoke)
    out=refine(request_conditions(),'오늘은 좀 가볍게 먹고 싶어',model=Conditions,external_dialogue_consent=True)
    assert calls==[[]] and out['conditions']['ranking_preferences']==['light']


def test_menu_preferences_affect_eligible_order_and_do_not_leave_ranker(db,monkeypatch):
    from app.services.ai import recommendation_chain
    db.execute("UPDATE public.recipes SET name='매콤한 콩 요리'")
    db.execute("INSERT INTO public.recipes SELECT 'recipe:zzz',release_id,'other','순한 콩 요리',category,nutrition,ingredients,cooking,servings,estimated_cook_time_minutes,cooking_steps,ingredients_text,image_url FROM public.recipes WHERE id='recipe:beans'")
    repo=Repository(db,ACCOUNT)
    def rank(request,result):
        assert 'ranking_preferences' not in request
        result['recommendations'].reverse()
        return result
    monkeypatch.setenv('KINI_B_AI_MODE','real')
    monkeypatch.setattr(recommendation_chain,'_rank_with_langchain',rank)
    assert recommend(repo,request_conditions(ranking_preferences=['mild']))['recommendations'][0]['name']=='순한 콩 요리'
    assert recommend(repo,request_conditions(ranking_preferences=['spicy']))['recommendations'][0]['name']=='매콤한 콩 요리'
    blocked=recommend(repo,request_conditions(ranking_preferences=['mild'],excluded_ingredients=['콩']))
    assert blocked['recommendations']==[]



def test_soft_preferences_stay_local_at_real_ranking_boundary(db, monkeypatch):
    from app.services.ai import recommendation_chain
    from app.services.ai.private_ranking import prepare_payload
    monkeypatch.setenv('KINI_B_AI_MODE','real')
    seen = []
    def rank(request, result):
        assert 'ingredient_preferences' not in request
        assert 'desired_menu' not in request
        assert all('콩' in candidate['name'] for candidate in result['recommendations'])
        inspector = type('Inspector', (), {'inspect':lambda self, frame: True})()
        payload = prepare_payload(request, result, inspector)
        assert 'ingredient:bean' not in str(payload)
        assert 'user_priority' not in str(payload)
        seen.append(request)
        return result
    monkeypatch.setattr(recommendation_chain,'_rank_with_langchain',rank)
    request = request_conditions(desired_menu='콩', ingredient_preferences=[{
        'ingredient_id':'ingredient:bean','name':'콩','role':'optional',
        'priority':{'reason':'user_priority','use_within_days':2}}])
    recommend(Repository(db, ACCOUNT), request)
    assert len(seen) == 1
    assert request['desired_menu'] == '콩'



def test_cuisine_filter_precedes_bounded_shortlist(db):
    db.execute("INSERT INTO public.recipes SELECT 'recipe:aaa',release_id,'other','콩 볶음',category,nutrition,ingredients,cooking,servings,estimated_cook_time_minutes,cooking_steps,ingredients_text,image_url FROM public.recipes WHERE id='recipe:beans'")
    db.execute("UPDATE public.recipes SET name='마파두부' WHERE id='recipe:beans'")
    repo = Repository(db, ACCOUNT)
    assert [r['id'] for r in repo.recipes(cuisine='chinese', limit=1)] == ['recipe:beans']
    assert repo.recipes(cuisine='japanese', limit=1) == []



def test_excluding_a_soft_priority_removes_only_that_priority():
    before=request_conditions(ingredient_preferences=[{
        'ingredient_id':None,'name':'브로콜리','role':'optional',
        'priority':{'reason':'user_priority','use_within_days':2}}])
    result=refine(before,'브로콜리는 빼줘',model=Conditions)
    assert result['status']=='conditions_proposed'
    assert result['conditions']['excluded_ingredients']==['브로콜리']
    assert result['conditions']['ingredient_preferences']==[]
    pending_base(before,result['conditions'],model=Conditions)
