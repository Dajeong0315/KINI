"""Portion predictions are display-only, with explicit unmeasured assumptions."""
import copy

from app.services.recipe_portions import display_fields, estimate, grams, weight_prediction, review_issues


def row(name='합성 채소볶음',lines=None,**extra):
    return {'id':'synthetic:1','name':name,'category':'반찬','method':'볶기','cooking':{},
            'servings':2,'lines':lines or [],**extra}


def test_parts_and_specific_names_do_not_use_whole_item_weights():
    assert grams(['양배추',.25,'통',None,'양배추 ¼통'])[0]==200
    assert grams(['달걀노른자',1,'개',None,'달걀노른자 1개'])[0]==18
    assert grams(['노른자',1,'개',None,'노른자 1개'])[0]==18
    assert grams(['달걀 흰자',1,'개',None,'흰자 1개'])[0]==32
    assert grams(['대구',5,'토막',None,'대구 5토막'])[0]==425


def test_cooking_loss_and_servings_divisor_and_input_are_preserved():
    recipe=row(lines=[['당근',200,'g',200,'당근 200g'],['닭고기',100,'g',100,'닭고기 100g']])
    before=copy.deepcopy(recipe)
    value=weight_prediction(recipe,2)
    assert value['per_serving_g']==130
    assert value['total_g']==260
    assert recipe==before and value['status']=='estimated'


def test_frying_bath_is_not_the_whole_edible_weight():
    value=weight_prediction(row(lines=[['감자',200,'g',200,'감자 200g'],['식용유',1000,'g',1000,'식용유 1kg']]),1)
    assert value['per_serving_g']<250


def test_grain_absorption_does_not_count_boiling_water_twice():
    recipe=row('합성 쌀밥',[['쌀',100,'g',100,'쌀 100g'],['물',150,'g',150,'물 150g']],category='밥')
    assert weight_prediction(recipe,1)['per_serving_g']==240


def test_unknown_core_quantity_and_invalid_source_use_visible_low_confidence_reference():
    recipe=row('합성 덮밥',[['밥',None,None,None,'밥']])
    value=weight_prediction(recipe,2)
    assert value['basis']=='menu_type_assumption' and value['confidence']=='low'
    assert value['per_serving_g']==300
    recipe=row(lines=[['메밀묵',140,'kg',140000,'메밀묵 140kg']])
    assert 'source_weight_conflict' in review_issues(recipe)
    assert weight_prediction(recipe,2)['basis']=='menu_type_assumption'


def test_namul_substring_and_pickle_alias_and_main_grains():
    lines=[['콩나물',300,'g',300,'콩나물 300g']]
    assert estimate(row('콩나물부추볶음',lines))['servings']==2
    assert estimate(row('합성 짱아찌',lines))['dish_type']=='preserve'
    assert estimate(row('합성 복합요리',[['쌀',200,'g',200,'쌀 200g']]))['dish_type']=='staple'


def test_invalid_divisor_and_stored_numbers_never_display_nan_or_infinity():
    for value in (0,-1,True,float('nan'),float('inf'),None):
        assert weight_prediction(row(),value)['status']=='unavailable'
        fields=display_fields({'servings':value,'cooking':{'중량추정':{'status':'estimated','per_serving_g':value}}})
        assert fields['servings'] is None and fields['estimated_weight_per_serving_g'] is None
    assert display_fields({'servings':2,'cooking':'broken json'})['weight_estimate_status']=='unavailable'


def test_private_evidence_is_not_exposed_in_public_projection():
    fields=display_fields({'servings':2,'cooking':{'private_snapshot':'secret',
        '인분검토필요':['source_weight_conflict'],'인분추정':{'status':'estimated'},
        '중량추정':{'status':'estimated','per_serving_g':180,'confidence':'low','basis':'menu_type_assumption'}}})
    assert fields['servings_status']=='needs_review'
    assert fields['estimated_weight_per_serving_g']==180
    assert 'secret' not in str(fields) and len(fields)==6


def test_preview_detail_reads_and_returns_the_same_portion_contract():
    from flask import Flask,g
    from app.services.lg_kini_preview_catalog import recipe_details
    value={'id':'synthetic','name':'합성 요리','image_url':None,'estimated_cook_time_minutes':10,
           'servings':2,'cooking':{'인분추정':{'status':'estimated'},
           '중량추정':{'status':'estimated','per_serving_g':150,'confidence':'low','basis':'menu_type_assumption'}},
           'nutrition':{},'ingredients_text':'재료 100g','cooking_steps':[]}
    class DB:
        def execute(self,sql,args):
            assert 'servings,cooking' in sql and args==('synthetic',)
            return self
        def fetchone(self):return value
    with Flask('portion-preview-test').test_request_context():
        g.db=DB()
        item=recipe_details.__wrapped__('synthetic').json['item']
    assert item['servings']==2 and item['servings_status']=='estimated'
    assert item['estimated_weight_per_serving_g']==150
    assert 'cooking' not in item
