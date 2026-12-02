"""Offline branch tests; production Supabase verification is a separate script."""
from copy import deepcopy
import json
from types import SimpleNamespace

from flask import Flask
import pytest

from app.services.recommendation_repository import open_db
from app.services import family_meals, substitution_discovery
from app.services.recommendation_models import FamilyMealRequest, DiscoveryRequest
from app.services.recipe_combinations import CombinationIndex as RealCombinationIndex


class Inspector:
    def __init__(self): self.payloads = []
    def inspect(self, payload):
        self.payloads.append(deepcopy(payload))
        return True


def action(kind, code=None, delta=None, portion=None, reasons=None):
    return dict(kind=kind, ingredient_code=code, ingredient_term=None, delta_g=delta,
        portion_multiplier=portion, reason_codes=reasons or ['age_context'])


class Planner:
    def family_adjustments(self, payload):
        self.payload = payload
        return {'adjustments': [dict(participant_code=p['participant_code'],
            actions=[action('increase_protein','ingredient_2',30.,reasons=['goal','bmi_context'])]
                if p['goal_codes'] and 'protein_management' in p['goal_codes'] else
                [action('increase_vegetables','ingredient_3',None)]) for p in payload['participants']]}, {}


@pytest.fixture
def db(tmp_path, monkeypatch):
    # These profile/nutrition/protocol tests isolate culinary admission. Real
    # index/parser and fail-closed service tests live in test_recipe_combinations.
    from app.services import recipe_combinations
    class AdmittedFixture:
        def __init__(self,*args): pass
        def check(self,*args,**kwargs): return {'supported':True,'other_recipe_count':3,'references':[]}
    monkeypatch.setattr(recipe_combinations,'CombinationIndex',AdmittedFixture)
    monkeypatch.setattr(substitution_discovery,'CombinationIndex',AdmittedFixture)
    monkeypatch.setenv('KINI_DB_BACKEND','sqlite')
    monkeypatch.setenv('KINI_DB_PATH',str(tmp_path/'synthetic.sqlite3'))
    monkeypatch.setenv('KINI_TAVILY_BUDGET_FILE',str(tmp_path/'public-evidence.sqlite3'))
    connection = open_db()
    connection.execute("UPDATE members SET height_cm=180,weight_kg=90 WHERE id=1")
    connection.execute("UPDATE members SET height_cm=140,weight_kg=40 WHERE id=3")
    # Synthetic reviewed-product arithmetic fixture, never an actual DB mapping.
    connection.execute("UPDATE ingredient_nutrition SET source_type='verified_product'")
    connection.commit()
    yield connection
    connection.close()


def request(ids=(1,3)):
    return FamilyMealRequest(household_id=1, participant_ids=list(ids), recipe_id=1)


def test_real_profile_fields_are_bucketed_and_drive_separate_actions(db):
    inspector, planner = Inspector(), Planner()
    baseline = family_meals.meal_context(db,recipe_id=1)['wire']['nutrition_per_serving']
    result = family_meals.adjustments(db,request(),inspector,planner)
    people = planner.payload['participants']
    assert people[0]['age_band'] == {'lower':40,'upper':50}
    assert people[0]['bmi_band'] == {'lower':25,'upper':30}
    assert people[1]['bmi_band'] is None and people[1]['bmi_status']=='growth_reference_required'
    wire = json.dumps(inspector.payloads)
    for forbidden in ('height_cm','weight_kg','member_id','household_id','아빠','아이','reference_sex'):
        assert forbidden not in wire
    assert result['adjustments'][0]['actions'][0]['kind']=='increase_protein'
    assert result['adjustments'][1]['actions'][0]['kind']=='increase_vegetables'
    assert result['adjustments'][0]['nutrition_per_serving_after']['protein_g'] == pytest.approx(baseline['protein_g']+9.3)
    assert 'child_bmi_reference_pending' in result['adjustments'][1]['tags']


def test_inspection_denial_prevents_openai(db):
    class Deny:
        def inspect(self,payload): return False
    class Never:
        def family_adjustments(self,payload): pytest.fail('external call on privacy denial')
    with pytest.raises(ValueError): family_meals.adjustments(db,request(),Deny(),Never())


def test_family_approval_reuse_is_exact_expires_and_stores_no_profiles(db):
    import os,sqlite3
    inspector=Inspector();obj=request()
    family_meals.adjustments(db,obj,inspector,Planner())
    count=len(inspector.payloads)
    family_meals.adjustments(db,obj,inspector,Planner())
    assert len(inspector.payloads)==count
    with sqlite3.connect(os.environ['KINI_TAVILY_BUDGET_FILE']) as cache:
        rows=cache.execute("SELECT payload FROM public_evidence_cache WHERE cache_key LIKE 'kini:v1:privacy-handoff:%'").fetchall()
        assert rows and all(json.loads(row[0])=={'approved':True} for row in rows)
        cache.execute("UPDATE public_evidence_cache SET expires_at=0")
    family_meals.adjustments(db,obj,inspector,Planner())
    assert len(inspector.payloads)>count
    count=len(inspector.payloads)
    db.execute('UPDATE members SET weight_kg=100 WHERE id=1')
    family_meals.adjustments(db,obj,inspector,Planner())
    assert len(inspector.payloads)>count


def test_water_changes_taste_without_claiming_sodium_reduction(db):
    db.execute("INSERT INTO member_preferences VALUES (1,'strategy','sodium_management')")
    class Dilute:
        def family_adjustments(self,payload):
            return {'adjustments':[{'participant_code':'person_1','actions':[action('dilute_taste')]}]},{}
    before=family_meals.meal_context(db,recipe_id=1)['wire']['nutrition_per_serving']
    result=family_meals.adjustments(db,request((1,)),Inspector(),Dilute())['adjustments'][0]
    assert result['nutrition_per_serving_after']['sodium_mg']==before['sodium_mg']
    assert 'dilution_does_not_reduce_total_sodium' in result['tags']


def test_known_allergy_and_invalid_member_or_code_never_pass_as_safe(db):
    db.execute("INSERT INTO member_allergies VALUES (1,'닭고기')")
    result=family_meals.adjustments(db,request((1,)),Inspector(),Planner())['adjustments'][0]
    assert not result['actions'] and 'ingredient_constraint_conflict' in result['tags']
    with pytest.raises(ValueError):
        family_meals.adjustments(db,FamilyMealRequest(household_id=2,participant_ids=[1],recipe_id=1),Inspector(),Planner())


def discovery_fixture(monkeypatch):
    context={'wire':{'recipe_title':'파스타','ingredients_text':'일반 면 100g, 토마토 50g, 마늘 5g','ingredients':[],
        'nutrition_per_serving':dict.fromkeys(family_meals.NUTRIENTS), 'steps':['면을 삶는다.']},
        'ingredients':[], 'tags':[], 'provenance':{'source':'synthetic'}}
    monkeypatch.setattr(substitution_discovery,'context_for_request',lambda *_,**kwargs:context)
    class Search:
        def verify_combination(self,dish,target,anchor,inspector):
            return {'supported':False}
        def discover(self,title,ingredient,inspector):
            self.arguments=(title,ingredient)
            return {'sources':[{'title':'두부면을 면 대신 사용','snippet':'파스타 면 대신 두부면을 사용할 수 있습니다.',
                'url':'https://www.foodsafetykorea.go.kr/synthetic'}]}
    class DiscoveryPlanner:
        def substitution_search_plan(self,payload):
            return {'dish_term':'파스타','source_term':'일반 면','culinary_role':'noodle'},{}
        def discover_substitutions(self,payload):
            self.payload=payload
            return {'candidates':[{'source_term':'일반 면','target_term':'두부면',
                'catalog_search_terms':['두부면'],
                'proposed_quantity_g':100.,'evidence_codes':['source_1']}]},{}
    class Catalog:
        def food_matches(self,db,term):
            assert term=='두부면'
            return [dict(food_id='synthetic-food',release_id='synthetic-release',name='두부면',
                basis_amount=200,basis_unit='g',nutrients=dict(protein_g=20,energy_kcal=200),identity_confirmed=False)]
    monkeypatch.setattr(substitution_discovery,'service',lambda:Catalog())
    return Search(),DiscoveryPlanner()


def discovery_flow(db,obj,inspector,planner,search):
    substitution_discovery.discover(db,obj.model_copy(update={'stage':'plan'}),inspector,planner,search)
    evidence=substitution_discovery.discover(db,obj.model_copy(update={'stage':'evidence'}),inspector,planner,search)
    if not evidence['sources']: return evidence
    ready=substitution_discovery.discover(db,obj.model_copy(update={'stage':'prepare'}),inspector,planner,search)
    if ready['status']!='proposal_ready': return ready
    proposed=substitution_discovery.discover(db,obj.model_copy(update={'stage':'propose'}),inspector,planner,search)
    if proposed['status']=='combination_verification_required':
        return substitution_discovery.discover(db,obj.model_copy(update={'stage':'verify','candidate_index':0}),inspector,planner,search)
    return proposed


def test_search_creates_new_candidate_with_provenance_and_real_catalog_contract(db,monkeypatch):
    search,planner=discovery_fixture(monkeypatch)
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic-recipe',goal='higher_protein')
    result=discovery_flow(db,obj,Inspector(),planner,search)
    candidate=result['candidates'][0]
    assert search.arguments==('파스타','일반 면')
    assert 'participants' not in planner.payload and 'bmi' not in json.dumps(planner.payload)
    assert candidate['catalog_matches'][0]['nutrition_per_100g']['protein_g']==10
    assert candidate['sources'][0]['url'].startswith('https://')
    assert 'food_identity_confirmation_required' in candidate['tags']
    assert not candidate['can_auto_apply']


@pytest.mark.parametrize('restriction',['allergy','exclusion'])
def test_cached_public_analysis_still_reads_changed_family_restrictions(db,monkeypatch,restriction):
    search,planner=discovery_fixture(monkeypatch)
    inspector=Inspector()
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic')
    assert discovery_flow(db,obj,inspector,planner,search)['candidates']
    planner.discover_substitutions=lambda *_:pytest.fail('unchanged public analysis should be cached')
    if restriction=='allergy':db.execute("INSERT INTO member_allergies VALUES (1,'두부')")
    else:db.execute("INSERT INTO member_health_constraints VALUES (1,'excluded_ingredient','두부면')")
    result=substitution_discovery.discover(db,obj,inspector,planner,search)
    assert not result['candidates']


def test_expired_privacy_handoff_blocks_cached_analysis(db,monkeypatch):
    import os,sqlite3
    search,planner=discovery_fixture(monkeypatch);inspector=Inspector()
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic')
    assert discovery_flow(db,obj,inspector,planner,search)['candidates']
    with sqlite3.connect(os.environ['KINI_TAVILY_BUDGET_FILE']) as cache_db:
        cache_db.execute("UPDATE public_evidence_cache SET expires_at=0 WHERE cache_key LIKE 'kini:v1:privacy-handoff:%'")
    planner.discover_substitutions=lambda *_:pytest.fail('expired inspection cannot call OpenAI')
    result=substitution_discovery.discover(db,obj,inspector,planner,search)
    assert result['status']=='inspection_required' and not result['candidates']


def test_plan_does_not_load_profile_targets_or_recipe_corpus(db,monkeypatch):
    search,planner=discovery_fixture(monkeypatch)
    monkeypatch.setattr(substitution_discovery,'CombinationIndex',lambda *_:pytest.fail('plan must not scan recipe corpus'))
    queries=[];db.set_trace_callback(queries.append)
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic',stage='plan')
    assert substitution_discovery.discover(db,obj,Inspector(),planner,search)['status']=='search_plan_ready'
    assert not any(table in sql for sql in queries for table in ('member_nutrition_targets','nutrition_intakes','member_preferences'))


def test_reused_recipe_excerpts_are_rechecked_without_scanning_db_corpus(db,monkeypatch):
    from app.services.substitution_search import TavilyPublicFoodSearch
    from app.services.integrations.cache import MemoryCache
    original,planner=discovery_fixture(monkeypatch)
    class CachedSearch(TavilyPublicFoodSearch):
        def discover(self,*args,cache_only=False,**kwargs):
            return None if cache_only else original.discover(*args)
        def _search(self,*args,**kwargs):
            return {'sources':[{'url':f'https://www.10000recipe.com/recipe/{i}',
                'title':'두부면 토마토 파스타','snippet':'재료: 두부면 100g, 토마토 50g. 넣고 볶아 조리합니다.'} for i in range(3)]}
    search=CachedSearch(MemoryCache());inspector=Inspector()
    assert search.verify_combination('pasta','두부면','토마토',inspector)['supported']
    monkeypatch.setattr(substitution_discovery,'CombinationIndex',lambda *_:pytest.fail('adequate rechecked external proof needs no DB corpus scan'))
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic')
    result=discovery_flow(db,obj,inspector,planner,search)
    assert result['candidates'][0]['combination_support']['other_recipe_count']==3
    assert result['candidates'][0]['combination_support']['db_support_checked'] is False


def test_discovery_excludes_known_allergy(db,monkeypatch):
    search,planner=discovery_fixture(monkeypatch)
    db.execute("INSERT INTO member_allergies VALUES (1,'두부')")
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic')
    assert not discovery_flow(db,obj,Inspector(),planner,search)['candidates']


def test_model_cannot_promote_target_without_repeated_retained_combination(db,monkeypatch):
    search,planner=discovery_fixture(monkeypatch)
    rows=[{'external_id':str(i),'name':f'토마토 파스타 {i}',
        'ingredients_text':'일반 면 100g, 토마토 50g, 마늘 5g'} for i in range(3)]
    # Target appears in three recipes, but with different retained ingredients.
    rows += [{'external_id':f't{i}','name':f'두부면 파스타 {i}',
        'ingredients_text':'두부면 100g, 바나나 50g'} for i in range(3)]
    catalog=SimpleNamespace(combination_recipe_rows=lambda db:('r1',rows))
    corpus=RealCombinationIndex(None,catalog)
    monkeypatch.setattr(substitution_discovery,'CombinationIndex',lambda db:corpus)
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic')
    result=discovery_flow(db,obj,Inspector(),planner,search)
    assert result['status']=='no_evidence_candidates'
    assert result['discarded_unverified_candidates']==1


def test_missing_db_pair_can_be_corroborated_with_external_recipes(db,monkeypatch):
    search,planner=discovery_fixture(monkeypatch)
    catalog=SimpleNamespace(combination_recipe_rows=lambda db:('r1',[]))
    corpus=RealCombinationIndex(None,catalog)
    monkeypatch.setattr(substitution_discovery,'CombinationIndex',lambda db:corpus)
    calls=[]
    def verify(dish,target,anchor,inspector):
        calls.append((dish,target,anchor))
        return {'supported':True,'scope':'core_pair_in_dish_family','other_recipe_count':3,
            'references':[{'url':f'https://www.10000recipe.com/recipe/{i}','recipe_name':'합성 레시피'} for i in range(3)]}
    search.verify_combination=verify
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic')
    result=discovery_flow(db,obj,Inspector(),planner,search)
    assert result['status']=='substitution_proposals'
    assert calls==[('pasta','두부면','토마토')]
    assert result['candidates'][0]['combination_support']['db_other_recipe_count']==0
    assert not result['candidates'][0]['can_auto_apply']


def test_api_auth_scope_and_input_contract(db,monkeypatch):
    import app.services.recommendation_api as api
    app=Flask(__name__); app.register_blueprint(api.api)
    app.config.update(B_RANKING_INSPECTOR=Inspector(), B_RANKING_CLIENT=Planner())
    client=app.test_client()
    response=client.post('/api/meal-plans/adjustments',json=request().model_dump())
    assert response.status_code==200 and response.json['status']=='adjustments_proposed'
    assert client.post('/api/meal-plans/adjustments',json={**request().model_dump(),'diagnosis':'private'}).status_code==400
    assert client.post('/api/meal-plans/adjustments',json={**request().model_dump(),'participant_ids':[1,1]}).status_code==400


def test_public_evidence_cache_never_contains_family_profiles(monkeypatch):
    from app.services.substitution_search import TavilyPublicFoodSearch
    from app.services.integrations.cache import MemoryCache
    calls=[]
    search=TavilyPublicFoodSearch(MemoryCache())
    monkeypatch.setattr(search,'_search',lambda query: calls.append(query) or {
        'status':'evidence_only','sources':[{'url':'https://www.usda.gov/','title':'tofu','snippet':'tofu noodles'}]})
    inspector=Inspector()
    assert search.discover('파스타',None,inspector)['evidence_cache']=='miss'
    assert search.discover('파스타',None,inspector)['evidence_cache']=='hit'
    assert len(calls)==1 and all(set(p)=={'schema_version','public_food_terms'} for p in inspector.payloads)


def test_public_health_reference_is_distinct_from_private_diagnosis():
    payload={'schema_version':'substitution-discovery-v1','meal':{'ingredients_text':'우유'},
        'evidence':[{'source_code':'source_1','snippet':'고혈압 일반 식품 영양 자료. 큰술로 1g을 넣습니다.'}]}
    family_meals.inspect_payload(payload,Inspector())
    with pytest.raises(ValueError):
        family_meals.inspect_payload({**payload,'participants':[{'diagnosis':'고혈압'}]},Inspector())


def test_public_cache_survives_request_objects_without_changing_usage(tmp_path,monkeypatch):
    import sqlite3
    from app.services.substitution_search import PublicEvidenceCache
    path=tmp_path/'ledger.sqlite3'
    monkeypatch.setenv('KINI_TAVILY_BUDGET_FILE',str(path))
    assert PublicEvidenceCache().get('public-key') is None
    assert not path.exists()
    with sqlite3.connect(path) as ledger:
        ledger.execute('CREATE TABLE budget(id INTEGER PRIMARY KEY,calls INTEGER,reserved_usd TEXT)')
        ledger.execute("INSERT INTO budget VALUES (1,7,'0.056')")
    PublicEvidenceCache().set('public-key',b'{"sources":[]}',86400)
    assert PublicEvidenceCache().get('public-key')==b'{"sources":[]}'
    with sqlite3.connect(path) as ledger:
        assert ledger.execute('SELECT calls,reserved_usd FROM budget').fetchone()==(7,'0.056')


def test_evidence_stage_does_not_invoke_openai(db,monkeypatch):
    search,planner=discovery_fixture(monkeypatch)
    class Never:
        def discover_substitutions(self,payload): pytest.fail('evidence stage must not invoke OpenAI')
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic',stage='evidence')
    substitution_discovery.discover(db,obj.model_copy(update={'stage':'plan'}),Inspector(),planner,search)
    result=substitution_discovery.discover(db,obj,Inspector(),Never(),search)
    assert result['status']=='evidence_ready' and result['sources'] and not result['candidates']


def test_discovery_cannot_skip_or_reuse_changed_privacy_preparation(db,monkeypatch):
    search,planner=discovery_fixture(monkeypatch)
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],catalog_recipe_id='synthetic')
    inspector=Inspector()
    substitution_discovery.discover(db,obj.model_copy(update={'stage':'plan'}),inspector,planner,search)
    assert substitution_discovery.discover(db,obj,inspector,planner,search)['status']=='inspection_required'
    assert substitution_discovery.discover(db,obj.model_copy(update={'stage':'prepare'}),inspector,planner,search)['status']=='proposal_ready'
    assert substitution_discovery.discover(db,obj,inspector,planner,search)['candidates']
    # A different goal changes the search plan and the exact-payload handoff.
    changed=obj.model_copy(update={'goal':'lower_sodium'})
    assert substitution_discovery.discover(db,changed,inspector,planner,search)['status']=='search_plan_required'


def test_public_ingredient_proposal_preserves_unknown_nutrition(db,monkeypatch):
    context={'wire':{'recipe_title':'공개 우유 요리','ingredients_text':'우유 100g',
        'ingredients':[],'steps':[], 'nutrition_per_serving':dict.fromkeys(family_meals.NUTRIENTS,100.)},
        'ingredients':[], 'tags':['structured_ingredients_pending'],'provenance':{'source':'mfds_recipe'}}
    from app.services import recipe_combinations
    monkeypatch.setattr(recipe_combinations.CombinationIndex,'check',lambda *_args,**_kwargs:{'supported':False})
    monkeypatch.setattr(family_meals,'context_for_request',lambda *_:context)
    class PublicPlanner:
        def family_adjustments(self,payload):
            proposed=action('increase_protein',reasons=['goal'])
            proposed['ingredient_term']='우유'
            return {'adjustments':[{'participant_code':'person_1','actions':[proposed]}]},{}
    result=family_meals.adjustments(db,request((1,)),Inspector(),PublicPlanner())['adjustments'][0]
    assert result['actions'][0]['ingredient_name']=='우유'
    assert all(v is None for v in result['nutrition_per_serving_after'].values())
    assert 'food_identity_confirmation_required' in result['tags']
    assert result['nutrition_per_serving_before']['protein_g'] == 100.
    assert result['nutrition_delta']['protein_g'] is None
    assert 'confirmed_change_quantity_missing' in result['calculation_gaps']


def test_public_numeric_amount_is_rejected_even_with_registered_goal(db,monkeypatch):
    context={'wire':{'recipe_title':'공개 닭 요리','ingredients_text':'닭고기 100g',
        'ingredients':[],'steps':[], 'nutrition_per_serving':dict.fromkeys(family_meals.NUTRIENTS,100.)},
        'ingredients':[], 'tags':[], 'provenance':{'source':'mfds_recipe'}}
    monkeypatch.setattr(family_meals,'context_for_request',lambda *_:context)
    class Numeric:
        def family_adjustments(self,payload):
            proposed=action('increase_protein',delta=20.,reasons=['goal'])
            proposed['ingredient_term']='닭고기'
            return {'adjustments':[{'participant_code':'person_1','actions':[proposed]}]},{}
    with pytest.raises(ValueError,match='numeric_adjustment_without_verified_ingredient'):
        family_meals.adjustments(db,request((1,)),Inspector(),Numeric())


def test_disliked_mushroom_increase_is_blocked_after_inference(db,monkeypatch):
    db.execute("INSERT INTO member_preferences VALUES (3,'dislike','버섯')")
    db.execute("INSERT INTO member_preferences VALUES (3,'nutrition_goal','채소 섭취 확대')")
    context={'wire':{'recipe_title':'버섯 요리','ingredients_text':'새송이버섯 50g, 양파 50g',
        'ingredients':[],'steps':[], 'nutrition_per_serving':dict.fromkeys(family_meals.NUTRIENTS,100.)},
        'ingredients':[], 'tags':[], 'provenance':{'source':'mfds_recipe'}}
    monkeypatch.setattr(family_meals,'context_for_request',lambda *_:context)
    class Disliked:
        def family_adjustments(self,payload):
            assert any(e['ingredient_term']=='새송이버섯' and e['disliked'] for e in payload['participants'][0]['ingredient_preferences'])
            proposed=action('increase_vegetables',reasons=['goal'])
            proposed['ingredient_term']='새송이버섯'
            return {'adjustments':[{'participant_code':'person_1','actions':[proposed]}]},{}
    result=family_meals.adjustments(db,request((3,)),Inspector(),Disliked())['adjustments'][0]
    assert not result['actions']
    assert 'disliked_ingredient_increase_blocked' in result['tags']
    assert all(v is None for v in result['nutrition_per_serving_after'].values())


def test_unknown_daily_intake_does_not_become_zero_consumption(db):
    _,profiles=family_meals.profile_context(db,1,[1])
    assert profiles[0]['daily_target_intervals']
    assert all(v is None for v in profiles[0]['recorded_remaining_intervals'].values())


def test_compound_sauce_is_not_classified_as_a_protein_ingredient():
    assert family_meals.food_category('간장새우소스')=='unknown'
    assert family_meals.food_category('닭가슴살')=='protein'
    assert family_meals.food_category('새송이버섯')=='vegetable'
