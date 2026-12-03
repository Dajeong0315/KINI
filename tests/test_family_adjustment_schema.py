from copy import deepcopy
import pytest
from pydantic import ValidationError

from app.services.ai.family_meal_schema import family_adjustment_schema


def fixtures():
    payload={'meal':{'ingredients_text':'닭고기(100g), 브로컬리(20g)','ingredients':[]},
        'participants':[{'participant_code':'person_1','age_band':{'lower':30,'upper':40},'bmi_band':None,'goal_codes':[],'daily_target_intervals':{}},
            {'participant_code':'person_2','age_band':{'lower':70,'upper':80},'bmi_band':{'lower':25,'upper':30},
             'goal_codes':['protein_management'],'daily_target_intervals':{}}]}
    action={'kind':'keep','ingredient_code':None,'ingredient_term':None,'delta_g':None,'portion_multiplier':None,'reason_codes':['age_context']}
    output={'people':{p['participant_code']:{'actions':[deepcopy(action)]} for p in payload['participants']}}
    return payload,output


def test_reason_permissions_are_specific_to_each_participant():
    payload,output=fixtures();schema=family_adjustment_schema(payload)
    output['people']['person_2']['actions'][0]['reason_codes']=['bmi_context','goal']
    schema.model_validate(output)
    output['people']['person_1']['actions'][0]['reason_codes']=['bmi_context']
    with pytest.raises(ValidationError):schema.model_validate(output)


def test_every_required_person_has_exactly_one_slot():
    payload,output=fixtures();schema=family_adjustment_schema(payload)
    del output['people']['person_2']
    with pytest.raises(ValidationError):schema.model_validate(output)
    payload,output=fixtures();output['people']['person_99']=output['people']['person_1']
    with pytest.raises(ValidationError):schema.model_validate(output)


def test_unlinked_food_is_verbatim_and_age_alone_has_no_numeric_change():
    payload,output=fixtures()
    payload['participants'][0]['goal_codes']=['vegetable_intake']
    schema=family_adjustment_schema(payload)
    action=output['people']['person_1']['actions'][0]
    action.update(kind='increase_vegetables',ingredient_term='브로컬리')
    schema.model_validate(output)
    action['ingredient_term']='브로콜리'
    with pytest.raises(ValidationError):schema.model_validate(output)
    action.update(ingredient_term='브로컬리',delta_g=20.)
    with pytest.raises(ValidationError):schema.model_validate(output)
    action.update(delta_g=None,ingredient_code='ingredient_1')
    with pytest.raises(ValidationError):schema.model_validate(output)


def test_linked_food_codes_are_limited_by_cooking_category():
    payload,output=fixtures()
    payload['participants'][0]['goal_codes']=['vegetable_intake']
    payload['meal']['ingredients']=[{'ingredient_code':'ingredient_2','category':'protein'},
        {'ingredient_code':'ingredient_3','category':'vegetable'}]
    schema=family_adjustment_schema(payload)
    action=output['people']['person_1']['actions'][0]
    action.update(kind='increase_vegetables',ingredient_code='ingredient_3')
    schema.model_validate(output)
    action['ingredient_code']='ingredient_2'
    with pytest.raises(ValidationError):schema.model_validate(output)


def test_schema_excludes_disliked_mushrooms_and_keeps_other_vegetables():
    payload,output=fixtures()
    payload['meal']['ingredients_text']='새송이버섯 50g, 양파 50g'
    person=payload['participants'][0]
    person['goal_codes']=['vegetable_intake']
    person['ingredient_preferences']=[{'ingredient_code':None,'ingredient_term':'새송이버섯','disliked':True,'restricted':False}]
    schema=family_adjustment_schema(payload)
    action=output['people']['person_1']['actions'][0]
    action.update(kind='increase_vegetables',ingredient_term='양파',reason_codes=['goal'])
    schema.model_validate(output)
    action['ingredient_term']='새송이버섯'
    with pytest.raises(ValidationError):schema.model_validate(output)


def test_schema_does_not_turn_carbohydrate_goal_into_vegetable_increase():
    payload,output=fixtures();payload['participants'][0]['goal_codes']=['carbohydrate_control']
    schema=family_adjustment_schema(payload)
    output['people']['person_1']['actions'][0].update(kind='increase_vegetables',ingredient_term='브로컬리',reason_codes=['goal'])
    with pytest.raises(ValidationError):schema.model_validate(output)


def test_reduction_goal_cannot_increase_a_known_portion():
    payload,output=fixtures()
    person=payload['participants'][0]
    person['goal_codes']=['carbohydrate_control']
    person['daily_target_intervals']={'carbohydrate_g':{'lower':100,'upper':110}}
    payload['meal']['ingredients']=[{'ingredient_code':'ingredient_1','category':'grain','numeric_change_supported':True}]
    action=output['people']['person_1']['actions'][0]
    action.update(kind='adjust_portion',portion_multiplier=1.5,reason_codes=['goal'])
    with pytest.raises(ValidationError):family_adjustment_schema(payload).model_validate(output)


def test_keep_has_no_hidden_ingredient_or_quantity_change():
    payload,output=fixtures();schema=family_adjustment_schema(payload)
    output['people']['person_1']['actions'][0]['portion_multiplier']=1.
    with pytest.raises(ValidationError):schema.model_validate(output)


def test_large_family_schema_respects_total_action_budget():
    payload,output=fixtures()
    payload['participants']=[{**payload['participants'][0],'participant_code':f'person_{i}'} for i in range(1,9)]
    action=output['people']['person_1']['actions'][0]
    result={'people':{p['participant_code']:{'actions':[deepcopy(action)]} for p in payload['participants']}}
    schema=family_adjustment_schema(payload);schema.model_validate(result)
    result['people']['person_1']['actions'].append(deepcopy(action))
    with pytest.raises(ValidationError):schema.model_validate(result)
