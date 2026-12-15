from copy import deepcopy
import json

import pytest
import requests

from app.services.ai.runtime_inspector import OllamaPrivacyInspector, INSPECTION_POLICY, PUBLIC_COOKING_POLICY


def ranking_frame():
    from app.services.ai.private_ranking import CandidateFacts, RANKING_INSPECTION_SCHEMA
    request={'schema_version':'private-ranking-v1','meal_type':'dinner',
        'cook_time_limit_minutes':30,'purchase_allowed':True,'goal_codes':['protein_management'],
        'weekly_nutrition_directions':[]}
    candidate=CandidateFacts.model_validate({'candidate_code':'candidate_1','cook_time_minutes':15,
        'nutrition_per_serving':{'energy_kcal':500.,'protein_g':20.,'carbohydrate_g':60.,'fat_g':15.,'sodium_mg':300.},
        'stock':'complete','disliked_matches':0,'recent_meals_7d':0}).model_dump()
    values=[list(value.values()) if key=='nutrition_per_serving' else value for key,value in candidate.items()]
    return {'inspection_schema':deepcopy(RANKING_INSPECTION_SCHEMA),
        'request_values':[request[key] for key in RANKING_INSPECTION_SCHEMA['request_columns']],
        'participant_rows':[['person_1',40,25.,False,['protein_management']]],
        'shared_columns':[],'shared_values':[],'candidate_count':1,
        'candidate_columns':list(range(len(candidate))),'candidate_rows':[values]}


@pytest.fixture
def wire(monkeypatch):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    monkeypatch.setenv('KINI_PRIVACY_INSPECTOR_MODE','isolated')
    monkeypatch.setenv('OLLAMA_BASE_URL','https://must-never-be-used.invalid')
    calls = []
    reply = {'done':True,'response':'true','prompt_eval_count':550}
    class Response:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return deepcopy(reply)
    class Session:
        trust_env = True
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def get(self,url,**kwargs):
            assert self.trust_env is False
            calls.append(('GET',url,kwargs))
            return type('Ready',(),{'status_code':200,'raise_for_status':lambda _:None,
                'json':lambda _:{'models':[{'name':'synthetic-model','context_length':2048}]}})()
        def post(self,url,**kwargs):
            assert self.trust_env is False
            calls.append(('POST',url,kwargs))
            return Response()
    monkeypatch.setattr(requests,'Session',Session)
    return calls, reply


def test_isolation_uses_fixed_loopback_and_inspects_changed_payload_every_time(wire):
    calls, _ = wire
    inspector = OllamaPrivacyInspector(timeout=15)
    assert inspector.requires_request_prime is False
    assert inspector.url == 'http://127.0.0.1:11435'
    for amount in (100,125):
        assert inspector.inspect({'public_energy_kcal':amount}) is True
    posts = [c for c in calls if c[0]=='POST']
    assert len(posts)==2
    assert [json.loads(c[2]['json']['prompt']) for c in posts] == [
        {'public_energy_kcal':100},{'public_energy_kcal':125}]
    assert all(c[1]=='http://127.0.0.1:11435/api/generate' for c in posts)
    assert all(c[2]['json']['system']==INSPECTION_POLICY for c in posts)
    assert all(c[2]['json']['options']['num_ctx']==2048 for c in posts)
    assert all(c[2]['json']['options']['num_predict']==8 for c in posts)
    assert all(c[2]['timeout']==(1,15) and c[2]['allow_redirects'] is False for c in posts)


def test_public_cooking_frames_use_recipe_specific_privacy_instruction(wire):
    calls, _ = wire
    inspector = OllamaPrivacyInspector(timeout=15)
    assert inspector.inspect({'schema_version':'pre-cooking-public-v1','steps':['물을 끓인다.']}) is True
    assert inspector.inspect({'public_food_name':'두부'}) is True
    posts = [c for c in calls if c[0]=='POST']
    assert posts[0][2]['json']['system'] == PUBLIC_COOKING_POLICY
    assert posts[1][2]['json']['system'] == INSPECTION_POLICY


def test_full_changed_ranking_frame_always_reaches_same_policy_and_local_model(wire):
    calls,_=wire
    frame=ranking_frame()
    for amount in (500.,525.):
        frame['candidate_rows'][0][2][0]=amount
        assert OllamaPrivacyInspector().inspect(deepcopy(frame)) is True
    posts=[c for c in calls if c[0]=='POST']
    assert len(posts)==2
    assert [json.loads(c[2]['json']['prompt'])['candidate_rows'][0][2][0] for c in posts]==[500.,525.]
    assert all(c[2]['json']['system']==INSPECTION_POLICY for c in posts)


@pytest.mark.parametrize('bad', ['extra','personal_age','candidate_secret','wrong_schema','wrong_partition'])
def test_malformed_or_private_frame_is_blocked_before_inference(wire,bad):
    calls,_=wire
    frame=ranking_frame()
    if bad=='extra':frame['unexpected_sensitive_field']={'email':'synthetic@example.test'}
    elif bad=='personal_age':frame['participant_rows'][0][1]=37
    elif bad=='candidate_secret':frame['candidate_rows'][0][0]='sk-proj-synthetic-private-key'
    elif bad=='wrong_schema':frame['inspection_schema']['unknown']='password'
    else:frame['candidate_columns'][1]=frame['candidate_columns'][0]
    assert OllamaPrivacyInspector().inspect(frame) is False
    assert calls==[]


@pytest.mark.parametrize('shared_weights',['0','1'])
@pytest.mark.parametrize('reply',[
    {'done':False,'response':'true'}, {'done':True,'response':'"true"'},
    {'done':True,'response':'true','prompt_eval_count':1900},
])
def test_isolation_never_approves_incomplete_invalid_or_truncated_responses(wire,reply,monkeypatch,shared_weights):
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS',shared_weights)
    calls, response = wire
    response.clear(); response.update(reply)
    with pytest.raises(ValueError): OllamaPrivacyInspector().inspect({'public_value':1})
    assert all('127.0.0.1:11435/' in call[1] for call in calls)


@pytest.mark.parametrize('shared_weights',['0','1'])
def test_isolated_failure_has_no_shared_fallback(wire,monkeypatch,shared_weights):
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS',shared_weights)
    calls, _ = wire
    class Unavailable:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def get(self,url,**kwargs):
            calls.append(('GET',url,kwargs))
            raise requests.ConnectionError('synthetic isolated process unavailable')
    monkeypatch.setattr(requests,'Session',Unavailable)
    with pytest.raises(requests.ConnectionError): OllamaPrivacyInspector().inspect({'public_value':1})
    assert len(calls)==1 and calls[0][1]=='http://127.0.0.1:11435/api/ps'


def test_shared_default_and_invalid_configuration(monkeypatch):
    monkeypatch.setenv('OLLAMA_MODEL','synthetic-model')
    monkeypatch.delenv('KINI_PRIVACY_INSPECTOR_MODE',raising=False)
    shared = OllamaPrivacyInspector()
    assert shared.requires_request_prime and shared.url=='http://127.0.0.1:11434'
    monkeypatch.setenv('KINI_PRIVACY_INSPECTOR_MODE','https://remote.invalid')
    with pytest.raises(ValueError,match='invalid privacy inspector mode'): OllamaPrivacyInspector()


def test_shared_weights_model_false_still_denies_private_clearance(wire,monkeypatch):
    monkeypatch.setenv('KINI_OLLAMA_SHARED_WEIGHTS','1')
    calls,response=wire
    response['response']='false'
    assert OllamaPrivacyInspector().inspect({'public_value':1}) is False
    assert len([c for c in calls if c[0]=='POST'])==1
