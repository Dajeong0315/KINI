"""Real preview HTTP handler with isolated SQL and synthetic auth context."""
import json
import pytest
from flask import Flask,g
from test_lg_kini_contract import db,ACCOUNT,request_conditions
from app.services import lg_kini_preview_recommendations as preview

@pytest.mark.parametrize('status,allergies,expected',[
    ('declared',['새우'],{'recipe:beans':True,'recipe:shrimp':False}),
    ('declared',['새우','콩'],{'recipe:beans':False,'recipe:shrimp':False}),
    ('unknown',[],{}),('none',[],{'recipe:beans':True,'recipe:shrimp':True})])
def test_actual_preview_handler_does_not_drop_all_menus_for_known_allergy(db,monkeypatch,status,allergies,expected):
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',(status,json.dumps(allergies)))
    db.execute("INSERT INTO public.recipes SELECT 'recipe:shrimp',release_id,'shrimp','새우볶음밥',category,nutrition,ingredients,cooking,servings,estimated_cook_time_minutes,cooking_steps,'콩, 새우',image_url FROM public.recipes WHERE id='recipe:beans'")
    monkeypatch.setattr(preview,'PostgresConnection',lambda connection:connection)
    monkeypatch.setattr(preview,'inventory_rows',lambda:[])
    app=Flask('preview-allergy');app.config['B_RULES_ONLY']=True
    @app.before_request
    def synthetic_auth():g.db=db;g.account={'id':ACCOUNT}
    app.add_url_rule('/api/recommendations',view_func=preview.recommendations.__wrapped__,methods=['POST'])
    response=app.test_client().post('/api/recommendations',json=request_conditions())
    assert response.status_code==200,response.json
    result=response.json
    assert {r['recipe_id']:r['can_start_cooking'] for r in result['recommendations']}=={k:v for k,v in expected.items() if v}
    assert {r['recipe_id']:r['can_start_cooking'] for r in result['allergy_review_candidates']}=={k:v for k,v in expected.items() if not v}
    assert result['status']==('recommendations_available' if any(expected.values()) else 'no_safe_recommendation')
    assert result['ranking_source']=='rules_only'
    if status=='unknown':assert '알레르기 확인' in result['message']
    if allergies==['새우']:
        assert result['recommendations'][0]['can_start_cooking']
        assert result['allergy_review_candidates'][0]['allergen_conflicts']==['새우']

@pytest.mark.parametrize('changes',[
    {'purchase_allowed':False},{'cook_time_limit_minutes':1},{'excluded_ingredients':['콩']},
    {'required_ingredients':['없는재료']}])
def test_preview_keeps_other_required_conditions(db,monkeypatch,changes):
    db.execute('UPDATE kini_private.members SET allergy_status=?,allergies=?',('declared',json.dumps(['새우'])))
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated'")
    monkeypatch.setattr(preview,'PostgresConnection',lambda connection:connection)
    monkeypatch.setattr(preview,'inventory_rows',lambda:[])
    app=Flask('preview-conditions');app.config['B_RULES_ONLY']=True
    @app.before_request
    def synthetic_auth():g.db=db;g.account={'id':ACCOUNT}
    app.add_url_rule('/api/recommendations',view_func=preview.recommendations.__wrapped__,methods=['POST'])
    response=app.test_client().post('/api/recommendations',json=request_conditions(**changes))
    assert response.status_code==200,response.json
    assert response.json['recommendations']==[]
