import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.services import substitution_preview as preview
from app.services.recommendation_models import DiscoveryRequest,DiscoveryPreviewRequest
from app.services.substitution_search import PublicEvidenceCache


@pytest.fixture
def scenario(tmp_path,monkeypatch):
    monkeypatch.setenv('KINI_TAVILY_BUDGET_FILE',str(tmp_path/'evidence.sqlite3'))
    context={'wire':{'ingredients_text':'파스타, 토마토','nutrition_per_serving':dict.fromkeys(preview.NUTRIENTS,100.)},'provenance':{'release_id':'r1'}}
    foods={key:{'external_id':key,'release_id':'r1','name':name,'basis_amount':basis,'basis_unit':'g',
        'nutrients':dict.fromkeys(preview.NUTRIENTS,n)} for key,name,basis,n in [('original','일반 파스타',50,10),('target','두부면',100,30)]}
    class Catalog:
        def food_matches(self,db,term):return [{'food_id':'original','name':'일반 파스타','release_id':'r1'}]
        def read(self,db,source,kind,key):return SimpleNamespace(item=deepcopy(foods[key]))
    person={'id':1,'allergies':[],'constraints':[]}
    monkeypatch.setattr(preview,'validate_participants',lambda *a:None)
    monkeypatch.setattr(preview,'context_for_request',lambda *a,**kw:deepcopy(context))
    monkeypatch.setattr(preview,'service',Catalog)
    monkeypatch.setattr(preview,'members',lambda *a:[deepcopy(person)])
    monkeypatch.setattr(preview,'known_food_conflict',lambda db,p,names:any(term in name for term in p['allergies'] for name in names))
    monkeypatch.setattr(preview,'CombinationIndex',lambda *a:SimpleNamespace(check=lambda *a,**kw:{'supported':True}))
    obj=DiscoveryRequest(household_id=1,participant_ids=[1],recipe_id=1,goal='higher_protein')
    candidate={'source_term':'파스타','target_term':'두부면','combination_support':{'supported':True},
        'catalog_matches':[{'food_id':'target','release_id':'r1'}]}
    cache=PublicEvidenceCache();token=preview.issue(cache,obj,context,candidate)
    request=DiscoveryPreviewRequest(household_id=1,participant_ids=[1],recipe_id=1,proposal_token=token,
        source_food_id='original',target_food_id='target',source_quantity_g=100.,target_quantity_g=150.,confirmed=True)
    return request,cache,context,foods,person


def test_selected_portion_recalculates_explicit_basis_and_preserves_database(scenario):
    obj,cache,_,_,_=scenario
    result=preview.preview(None,obj,cache)
    assert result['nutrition_per_100g_before']['protein_g']==20
    assert result['selected_portion_after']['protein_g']==45
    assert result['nutrition_change']['protein_g']==25
    assert result['meal_nutrition_after']['protein_g'] is None
    assert result['tags']==['meal_portion_baseline_pending']
    assert result['goal_direction_met'] is True
    assert result['can_auto_apply'] is False


def test_selection_is_explicit_and_pending_values_never_become_zero(scenario):
    obj,cache,_,foods,_=scenario
    assert preview.preview(None,obj.model_copy(update={'confirmed':False}),cache)['status']=='food_selection_required'
    foods['target']['basis_unit']='piece'
    result=preview.preview(None,obj,cache)
    assert result['nutrition_change']['protein_g'] is None and result['goal_direction_met'] is None


@pytest.mark.parametrize('change',[{'household_id':2},{'participant_ids':[2]},{'recipe_id':2}])
def test_candidate_is_bound_to_current_household_and_selected_menu(scenario,change):
    obj,cache,context,_,_=scenario
    if 'recipe_id' in change:context['wire']['ingredients_text']='다른 메뉴'
    with pytest.raises(ValueError):preview.preview(None,obj.model_copy(update=change),cache)


def test_expired_or_unknown_food_selection_is_rejected(scenario):
    obj,cache,*_=scenario
    with pytest.raises(ValueError):preview.preview(None,obj.model_copy(update={'target_food_id':'invented'}),cache)
    cache.delete('kini:v1:preview:'+obj.proposal_token)
    with pytest.raises(ValueError):preview.preview(None,obj,cache)


def test_fresh_allergy_and_sodium_constraints_override_earlier_proposal(scenario):
    obj,cache,context,_,person=scenario
    context['ingredients']=[{'public_title':'일반 파스타','grams_per_serving':100.}]
    person['allergies']=['두부']
    person['constraints']=[{'kind':'meal_sodium_max_mg','value':'50'}]
    result=preview.preview(None,obj,cache)
    check=result['participant_checks'][0]
    assert check['known_conflict'] and 'sodium_limit_exceeded' in check['tags']
    assert result['meal_nutrition_after']['protein_g']==125


def test_missing_or_zero_quantities_are_not_accepted(scenario):
    obj,cache,*_=scenario
    with pytest.raises(ValueError):preview.preview(None,obj.model_copy(update={'source_quantity_g':None}),cache)
    with pytest.raises(ValueError):DiscoveryPreviewRequest.model_validate({**obj.model_dump(),'target_quantity_g':0})
