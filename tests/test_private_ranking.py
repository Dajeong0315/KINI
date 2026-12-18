from copy import deepcopy
import json
import pytest

from app.services.ai.private_ranking import prepare_payload, apply_selection, local_profile_categories, InspectionUnavailable
from app.services.ai.substitution_ranking import rank_candidates


class Inspector:
    def inspect(self, payload): return True


@pytest.fixture
def rules():
    nutrients = dict(energy_kcal=100., protein_g=10., carbohydrate_g=5., fat_g=1., sodium_mg=20.)
    return {'status': 'recommendations_available', 'profile_snapshot': [{'name': 'sensitive-person',
        'age': 47, 'height_cm': 170., 'weight_kg': 80., 'preferences': [{'kind': 'strategy', 'value': 'protein_management'}]}],
        'recommendations': [{'recipe_id': i, 'name': f'private-label-{i}', 'cook_time_minutes': 15,
            'nutrition_per_serving': nutrients, 'purchase_missing_g': 0,
            'ranking_facts': {'disliked_matches': 0, 'recent_meals_7d': 0},
            'warnings': [], 'requires_confirmation': False, 'data_quality': 'verified'} for i in (1, 2)]}


REQUEST = {'household_id': 12, 'participant_ids': [98], 'meal_type': 'dinner', 'purchase_allowed': False}


def test_only_allowlisted_numeric_facts_and_categories_reach_inspector(rules):
    class MutatingInspector:
        def inspect(self, payload):
            wire = json.dumps(payload)
            assert all(s not in wire for s in ('sensitive-person', 'height_cm', 'weight_kg', 'private-label', 'household_id', 'member_id'))
            if 'goal_codes' in payload: payload['goal_codes'].append('tampered')
            return True
    payload = prepare_payload(REQUEST, rules, MutatingInspector())
    assert payload['goal_codes'] == ['protein_management']
    assert local_profile_categories(rules['profile_snapshot'])[0]['age_band_start'] == 40


def test_ranking_schema_requires_top_three_without_inventing_extra_candidates(rules, monkeypatch):
    from app.services.ai.langchain_ranker import LangChainRanker
    ranker = LangChainRanker()
    for size in (2, 4):
        candidates = [deepcopy(rules['recommendations'][0]) for _ in range(size)]
        payload = prepare_payload(REQUEST, {**rules, 'recommendations': candidates}, Inspector())
        def invoke(facts, model, policy, *, menu_ranking):
            assert menu_ranking is True
            schema = model.model_json_schema()['properties']['recommendations']
            assert schema['minItems'] == schema['maxItems'] == min(3, size)
            return {'recommendations': []}, {}
        monkeypatch.setattr(ranker, '_invoke', invoke)
        ranker.rank(payload)


@pytest.mark.parametrize('inspector', [None, type('Deny', (), {'inspect': lambda *_: False})(),
    type('Malformed', (), {'inspect': lambda *_: 'true'})()])
def test_required_ollama_cannot_be_skipped(rules, inspector):
    with pytest.raises((ValueError, InspectionUnavailable)): prepare_payload(REQUEST, rules, inspector)


def test_model_order_is_used_and_invented_or_duplicate_candidates_rejected(rules):
    payload = prepare_payload(REQUEST, rules, Inspector())
    output = {'recommendations': [{'candidate_code': 'candidate_2', 'reason_codes': ['preference_fit']},
        {'candidate_code': 'candidate_1', 'reason_codes': ['variety']}]}
    before = deepcopy(rules)
    result = apply_selection(rules, payload, output)
    assert [c['recipe_id'] for c in result['recommendations']] == [2, 1]
    assert rules == before
    for code in ('candidate_99', 'candidate_1'):
        output['recommendations'][0]['candidate_code'] = code
        with pytest.raises(ValueError): apply_selection(rules, payload, output)


def test_dislike_is_soft_but_does_not_support_preference_fit_claim(rules):
    rules['recommendations'][0]['ranking_facts']['disliked_matches'] = 1
    payload = prepare_payload(REQUEST, rules, Inspector())
    result = apply_selection(rules, payload, {'recommendations': [{'candidate_code': 'candidate_1', 'reason_codes': ['time_fit']}]})
    assert result['recommendations'][0]['requires_confirmation']
    with pytest.raises(ValueError):
        apply_selection(rules, payload, {'recommendations': [{'candidate_code': 'candidate_1', 'reason_codes': ['preference_fit']}]})


def test_catalog_unknowns_cannot_become_verified_reasons(rules):
    candidate = rules['recommendations'][0]
    candidate.update(recipe_id=None, catalog_recipe_id='663', cook_time_minutes=None,
                     stock_status='unverified', purchase_missing_g=None)
    candidate['ranking_facts'].update(inventory_matches=2, history_known=False)
    payload = prepare_payload({**REQUEST, 'purchase_allowed': True}, rules, Inspector())
    for reason in ('time_fit', 'variety'):
        with pytest.raises(ValueError):
            apply_selection(rules, payload, {'recommendations':[{'candidate_code':'candidate_1', 'reason_codes':[reason]}]})
    result = apply_selection(rules, payload, {'recommendations':[{'candidate_code':'candidate_1', 'reason_codes':['inventory_use']}]})
    assert result['ai_explanation']['candidate_explanations'][0]['catalog_recipe_id'] == '663'
    assert '분량' in result['ai_explanation']['candidate_explanations'][0]['reason']


def test_demo_goals_are_minimized_without_diagnoses_or_numeric_prescriptions(rules):
    rules['profile_snapshot'][0]['preferences'] += [
        {'kind':'health_condition','value':'당뇨'},
        {'kind':'nutrition_goal','value':'탄수화물 섭취 줄이기'}]
    payload = prepare_payload(REQUEST, rules, Inspector())
    assert {'carbohydrate_awareness','carbohydrate_control'} <= set(payload['goal_codes'])
    assert '당뇨' not in json.dumps(payload, ensure_ascii=False)


def test_awareness_alone_never_enables_numeric_family_adjustments():
    from app.services.ai.family_meal_schema import family_adjustment_schema
    from pydantic import ValidationError
    payload = {'meal':{'ingredients':[], 'ingredients_text':'두부 100g, 당근 50g'},
        'participants':[{'participant_code':'person_1', 'age_band':{'lower':40,'upper':50},
            'bmi_band':None, 'goal_codes':['carbohydrate_awareness'], 'daily_target_intervals':{}}]}
    schema = family_adjustment_schema(payload)
    action = dict(kind='adjust_portion',ingredient_code=None,ingredient_term=None,
                  delta_g=None,portion_multiplier=.5,reason_codes=['goal'])
    with pytest.raises(ValidationError):
        schema.model_validate({'people':{'person_1':{'actions':[action]}}})
    action.update(kind='increase_vegetables', ingredient_term='당근', portion_multiplier=None, delta_g=20.)
    with pytest.raises(ValidationError):
        schema.model_validate({'people':{'person_1':{'actions':[action]}}})
    action['delta_g'] = None
    with pytest.raises(ValidationError):
        schema.model_validate({'people':{'person_1':{'actions':[action]}}})
    action.update(kind='keep',ingredient_term=None)
    schema.model_validate({'people':{'person_1':{'actions':[action]}}})


def test_substitution_ranking_uses_only_scoped_numeric_candidates(rules):
    facts = rules['recommendations'][0]['nutrition_per_serving']
    result = {'candidates': [{'ingredient_id': 99, 'name': 'private label', 'nutrition_per_serving': facts}]}
    class Ranker:
        def rank_substitutions(self, payload):
            assert 'private label' not in json.dumps(payload) and 'ingredient_id' not in json.dumps(payload)
            return {'candidate_codes': ['candidate_1']}, {}
    assert rank_candidates(result, facts, 'higher_protein', Inspector(), Ranker())['candidates'] == result['candidates']


def test_weekly_signal_and_required_names_remain_local(rules):
    rules['weekly_memory']={'private_raw_history':'never send this'}
    rules['weekly_nutrition_directions']=[{'nutrient':'fiber_g','direction':'increase'}]
    rules['recommendations'][0]['required_ingredients_verified']=True
    rules['recommendations'][1]['required_ingredients_verified']=True
    rules['recommendations'][0]['ranking_facts']['weekly_nutrients_compared']=1
    request={**REQUEST,'required_ingredients':['브로콜리'],'nutrition_focus':['higher_fiber']}
    payload=prepare_payload(request,rules,Inspector())
    wire=json.dumps(payload,ensure_ascii=False)
    assert '브로콜리' not in wire and 'private_raw_history' not in wire
    assert payload['weekly_nutrition_directions']==['fiber_g:increase']
    payload['candidates'][0]['required_ingredients_verified']=False
    with pytest.raises(ValueError): apply_selection(rules,payload,dict(recommendations=[dict(candidate_code='candidate_1',reason_codes=['nutrient_support'])]))


def test_unknown_time_rejected_even_with_a_different_reason(rules):
    rules['recommendations'][0]['cook_time_minutes']=None
    payload=prepare_payload({**REQUEST,'cook_time_limit_minutes':15},rules,Inspector())
    with pytest.raises(ValueError):
        apply_selection(rules,payload,dict(recommendations=[dict(candidate_code='candidate_1',reason_codes=['preference_fit'])]))


def test_one_required_match_is_returned_without_inventing_three(rules,monkeypatch):
    from flask import Flask
    from app.services.ai.recommendation_chain import enrich_with_ai
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE','langchain')
    rules['recommendations']=rules['recommendations'][:1]
    rules['recommendations'][0]['required_ingredients_verified']=True
    class Ranker:
        def rank(self,payload):
            assert len(payload['candidates'])==1
            return dict(recommendations=[dict(candidate_code='candidate_1',reason_codes=['preference_fit'])]),{}
    app=Flask(__name__)
    app.config.update(B_RANKING_INSPECTOR=Inspector(),B_RANKING_CLIENT=Ranker())
    with app.app_context():
        result=enrich_with_ai({**REQUEST,'required_ingredients':['두부']},rules)
    assert result['status']=='recommendations_available' and len(result['recommendations'])==1

@pytest.mark.parametrize('count', [4, 7, 24])
@pytest.mark.parametrize('people_count', [1, 4, 8])
def test_inspection_frames_are_small_and_lossless(rules, count, people_count):
    frames=[]
    rules['profile_snapshot']=[{**deepcopy(rules['profile_snapshot'][0]),'age':7+10*i} for i in range(people_count)]
    class RecordingInspector:
        def inspect(self,payload):frames.append(payload);return True
    rules['recommendations']=[{**deepcopy(rules['recommendations'][0]),'recipe_id':i} for i in range(count)]
    payload=prepare_payload(REQUEST,rules,RecordingInspector())
    batches=frames
    assert all(1<=len(frame['candidate_rows'])<=4 for frame in batches)
    assert sum(len(frame['candidate_rows']) for frame in batches)==len(payload['candidates'])
    assert len(frames)==(count+3)//4
    schema=frames[0]['inspection_schema']
    header=dict(zip(schema['request_columns'],frames[0]['request_values'],strict=True))
    header['participant_context']=[dict(zip(schema['participant_columns'],row,strict=True)) for row in frames[0]['participant_rows']]
    assert header=={k:v for k,v in payload.items() if k!='candidates'}
    restored=[]
    for frame in frames:
        columns=[frame['inspection_schema']['candidate_columns'][i] for i in frame['candidate_columns']]
        shared=dict(zip((frame['inspection_schema']['candidate_columns'][i] for i in frame['shared_columns']),frame['shared_values'],strict=True))
        assert not set(shared) & set(columns)
        for row in frame['candidate_rows']:
            candidate={**deepcopy(shared),**dict(zip(columns,row,strict=True))}
            candidate['nutrition_per_serving']=dict(zip(frame['inspection_schema']['nutrient_columns'],candidate['nutrition_per_serving'],strict=True))
            restored.append(candidate)
    assert restored==payload['candidates']
    wire=json.dumps(frames)
    assert 'sensitive-person' not in wire and 'height_cm' not in wire and 'weight_kg' not in wire



def test_normal_four_candidate_request_is_inspected_once_and_denial_stops_ranking(rules):
    frames=[]
    class Deny:
        def inspect(self,frame):
            frames.append(frame)
            return False
    rules['recommendations']=[deepcopy(rules['recommendations'][0]) for _ in range(4)]
    with pytest.raises(ValueError,match='required_inspector_rejected'):
        prepare_payload(REQUEST,rules,Deny())
    assert len(frames)==1 and len(frames[0]['candidate_rows'])==4
    assert frames[0]['participant_rows'][0][0]=='person_1'


def test_inspection_numeric_compaction_does_not_round_or_coerce_booleans():
    from app.services.ai.private_ranking import _inspection_number
    assert _inspection_number(40.0)==40 and type(_inspection_number(40.0)) is int
    assert _inspection_number(1.23456789)==1.23456789
    assert _inspection_number(True) is True and _inspection_number(False) is False
    assert _inspection_number(None) is None


def test_large_family_requires_actual_inspection_after_policy_priming(rules):
    events=[]
    rules['profile_snapshot']=[deepcopy(rules['profile_snapshot'][0]) for _ in range(4)]
    class Inspector:
        def prime(self):events.append('prime')
        def inspect(self,payload):events.append('inspect');return False
    with pytest.raises(ValueError,match='required_inspector_rejected'):
        prepare_payload(REQUEST,rules,Inspector())
    assert events==['prime','inspect']


def test_ranking_inspection_starts_with_the_constant_primer_prefix(rules):
    import json
    from app.services.ai.private_ranking import RANKING_INSPECTION_SCHEMA
    frames=[]
    class Inspector:
        def inspect(self,frame):frames.append(frame);return True
    prepare_payload(REQUEST,rules,Inspector())
    prefix=json.dumps({'inspection_schema':RANKING_INSPECTION_SCHEMA},ensure_ascii=False,separators=(',',':'))[:-1]
    assert all(json.dumps(frame,ensure_ascii=False,separators=(',',':')).startswith(prefix+',') for frame in frames)
    assert 'person_1' not in prefix and 'candidate_1' not in prefix


def test_isolated_context_skips_only_repeated_prime_not_full_inspection(rules):
    events=[]
    rules['profile_snapshot']=[deepcopy(rules['profile_snapshot'][0]) for _ in range(4)]
    class Inspector:
        requires_request_prime=False
        def prime(self):pytest.fail('startup-only isolated preparation repeated')
        def inspect(self,frame):events.append(deepcopy(frame));return True
    first=prepare_payload(REQUEST,rules,Inspector())
    rules['recommendations'][0]['nutrition_per_serving']['energy_kcal']=125.
    second=prepare_payload(REQUEST,rules,Inspector())
    assert len(events)==2 and events[0]!=events[1]
    assert first['candidates'][0]['nutrition_per_serving']['energy_kcal']==100.
    assert second['candidates'][0]['nutrition_per_serving']['energy_kcal']==125.
    class Deny(Inspector):
        def inspect(self,frame):return False
    with pytest.raises(ValueError,match='required_inspector_rejected'):
        prepare_payload(REQUEST,rules,Deny())


def test_inspection_frame_revalidation_rejects_unknown_or_malformed_private_values(rules):
    from app.services.ai.private_ranking import valid_inspection_frame
    frames=[]
    class Capture:
        def inspect(self,frame):frames.append(deepcopy(frame));return True
    prepare_payload(REQUEST,rules,Capture())
    frame=frames[0]
    assert valid_inspection_frame(frame)
    unknown=deepcopy(frame);unknown['unexpected_sensitive_field']={'email':'synthetic@example.test'}
    assert not valid_inspection_frame(unknown)
    wrong=deepcopy(frame);wrong['candidate_count']+=1
    assert not valid_inspection_frame(wrong)
    duplicate=deepcopy(frame);duplicate['candidate_columns'][0]=duplicate['shared_columns'][0]
    assert not valid_inspection_frame(duplicate)
    invalid=deepcopy(frame);invalid['participant_rows'][0][1]=47
    assert not valid_inspection_frame(invalid)
    invalid=deepcopy(frame);invalid['participant_rows'][0][-1]=['private-diagnosis']
    assert not valid_inspection_frame(invalid)
    invalid=deepcopy(frame);invalid['inspection_schema']['extra_column']='password'
    assert not valid_inspection_frame(invalid)


@pytest.mark.parametrize('count',[1,4,5,24])
def test_all_complete_bounded_frames_pass_local_revalidation(rules,count):
    from app.services.ai.private_ranking import valid_inspection_frame
    rules['recommendations']=[deepcopy(rules['recommendations'][0]) for _ in range(count)]
    rules['weekly_nutrition_directions']=[{'nutrient':'sodium_mg','direction':'decrease'}]
    frames=[]
    class Capture:
        def inspect(self,frame):frames.append(frame);return True
    prepare_payload(REQUEST,rules,Capture())
    assert all(valid_inspection_frame(frame) for frame in frames)


@pytest.mark.parametrize('failure',['connection','timeout'])
def test_isolated_failure_stops_external_ranking_without_shared_fallback(rules,monkeypatch,failure):
    from flask import Flask
    import requests
    from app.services.ai.recommendation_chain import enrich_with_ai
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE','langchain')
    monkeypatch.setenv('KINI_PRIVACY_INSPECTOR_MODE','isolated')
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    called=[]
    class Unavailable:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,url,**kwargs):
            called.append(url)
            if failure=='timeout':raise requests.ReadTimeout('synthetic private endpoint timeout')
            raise requests.ConnectionError('synthetic private endpoint unavailable')
    monkeypatch.setattr(requests,'Session',Unavailable)
    class Ranker:
        def rank(self,*args):pytest.fail('external AI invoked without local privacy clearance')
    app=Flask('isolated-fail-closed');app.config['B_RANKING_CLIENT']=Ranker()
    with app.app_context():result=enrich_with_ai(REQUEST,rules)
    assert result['status']=='api_error' and result['recommendations']==[]
    assert result['ai_error_code']==('inspector_read_timeout' if failure=='timeout' else 'inspector_connection_failed')
    assert called==['http://127.0.0.1:11435/api/ps']
