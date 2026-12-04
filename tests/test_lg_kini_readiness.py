from datetime import date
from copy import deepcopy

from test_lg_kini_contract import db, http, ACCOUNT, OTHER
from app.services.lg_kini_readiness import inventory_readiness, recipe_readiness
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_recommendations import fiber_from_ingredients


def test_stock_requires_all_evidence_and_does_not_mutate():
    source = [{'id':'a','name':'콩','ingredient_id':'bean','quantity':2,'unit':'개',
               'weight_info':{'status':'estimated','grams':100},'expires_on':None},
              {'id':'b','name':'콩','ingredient_id':'bean','quantity':100,'unit':'g',
               'weight_info':{'status':'exact','grams':100},'expires_on':'2026-12-05'}]
    before = deepcopy(source)
    result = inventory_readiness(source,{'bean':{}},today=date(2026,12,4))
    assert result['ready_rows'] == 1 and result['ready_ingredient_types'] == 1
    assert set(result['rows'][0]['gaps']) == {'verified_grams_missing','expiry_missing_or_invalid'}
    assert source == before


def test_recipe_gaps_and_exact_metric_proposals_are_review_only(db):
    repo = Repository(db,ACCOUNT)
    recipe = repo.recipes()[0]; ingredients = repo.ingredients()
    assert recipe_readiness(recipe,ingredients)['fiber_per_serving'] == 5
    recipe['servings'] = None
    recipe['ingredients_text'] = '재료 (2인분): 콩 200g'
    recipe['ingredients'][0].update(quantity_g=None,quantity=0.2,unit='kg')
    before = deepcopy(recipe)
    result = recipe_readiness(recipe,ingredients)
    assert result['fiber_per_serving'] is None
    assert {'recipe_total_servings_missing','ingredient_grams_missing'} <= set(result['gaps'])
    assert [p['value'] for p in result['review_proposals']] == [2,200]
    assert recipe == before
    recipe['ingredients_text'] = '2인분 또는 4인분'
    assert all(p['field'] != 'servings' for p in recipe_readiness(recipe,ingredients)['review_proposals'])


def test_fiber_requires_reviewed_mapping_and_preserves_zero(db):
    repo = Repository(db,ACCOUNT); recipe = repo.recipes()[0]
    ingredients = repo.ingredients()
    recipe['ingredients'][0]['mapping_status'] = '연결 확인 필요'
    assert fiber_from_ingredients(recipe,ingredients) is None
    recipe['nutrition'].update(fiber_g=0)
    recipe['nutrition_basis'] = {'amount':2,'unit':'serving'}
    assert fiber_from_ingredients(recipe,ingredients) == 0
    recipe['nutrition']['fiber_g'] = 6
    assert fiber_from_ingredients(recipe,ingredients) == 3
    recipe['nutrition_basis']['unit'] = 'g'
    assert fiber_from_ingredients(recipe,ingredients) is None


def test_readiness_is_authenticated_scoped_and_selects_only_requested_recipes(http,db):
    client,headers = http
    assert client.get('/api/data-quality/readiness').status_code == 401
    assert client.get('/api/data-quality/readiness?household_id='+OTHER,headers=headers).status_code == 403
    empty = client.get('/api/data-quality/readiness',headers=headers)
    assert empty.status_code == 200 and empty.json['recipe_selection_required'] is True
    result = client.get('/api/data-quality/readiness?recipe_id=recipe:beans',headers=headers)
    assert result.status_code == 200
    assert result.json['recipes'][0]['fiber_calculable'] is True
    assert client.get('/api/data-quality/readiness?recipe_id=unknown',headers=headers).status_code == 400
