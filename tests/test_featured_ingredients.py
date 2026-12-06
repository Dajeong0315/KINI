"""Main-ingredient evidence never promotes a garnish or guesses missing weights."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.services.recommendation_context import featured_ingredient_evidence
from app.services.recommendation_models import RecommendationRequest
from app.services.lg_kini_repository import recipe
from app.services.recommendation_refinement import refine


def line(name,grams,role=None):
    return dict(name=name,quantity_g=grams,source_role=role,original_text=name)


@pytest.mark.parametrize('name,lines,supported',[
    ('브로콜리 견과류볶음',[line('브로콜리',70),line('호두',10)],True),
    ('콩국물소스를 곁들인 게살 냉채',[line('브로콜리',3,'main'),line('게살',70,'main')],False),
    ('브로콜리 장식 냉채',[line('브로콜리',80,'garnish'),line('게살',70)],False),
    ('브로콜리 볶음',[line('브로콜리',30),line('쇠고기',70)],False),
    ('브로콜리 볶음',[line('브로콜리',70),line('양파',None)],False),
    ('브로콜리 볶음',[line('브로콜리',70),line('물',500)],True),
    ('브로콜리소스 닭구이',[line('브로콜리',70,'main')],False),
    ('브로콜리를 곁들인 게살 냉채',[line('브로콜리',70,'main')],False),
    ('브로콜리 장식 냉채',[line('브로콜리',70)],False),
    ('닭가슴살 브로콜리 만두',[line('브로콜리',100,'main'),line('소금',None)],True),
    ('브로콜리 볶음',[line('브로콜리',0,'main')],False),
    ('브로콜리 볶음',[line('브로콜리소스',100,'main')],False),
])
def test_featured_evidence_requires_title_and_main_role_or_complete_weight(name,lines,supported):
    assert bool(featured_ingredient_evidence(name,lines,['브로콜리'])) is supported


def test_source_sections_are_preserved_without_mutating_the_recipe():
    row=dict(id='recipe:example',name='브로콜리 볶음',release_id='release',nutrition={},cooking={},
        ingredients=[{'항목유형':'재료 구분 제목','이름':'주재료'},
                     {'이름':'브로콜리','중량_g':70,'원문':'브로콜리70g'},
                     {'항목유형':'재료 구분 제목','이름':'장식'},
                     {'이름':'당근','중량_g':3,'원문':'당근3g'}])
    before=deepcopy(row);parsed=recipe(row,'1')
    assert [item['source_role'] for item in parsed['role_ingredients']]==['main','garnish']
    assert all('source_role' not in item and 'quantity_status' not in item for item in parsed['ingredients'])
    assert featured_ingredient_evidence(parsed['name'],parsed['role_ingredients'],['브로콜리'])
    assert not featured_ingredient_evidence(parsed['name'],parsed['role_ingredients'],['당근'])
    assert row==before


def test_missing_name_or_estimated_weight_never_becomes_main_evidence():
    assert not featured_ingredient_evidence('브로콜리 볶음',[line(None,70)],['브로콜리'])
    assert not featured_ingredient_evidence('브로콜리 볶음',
        [{**line('브로콜리',70),'quantity_status':'추정 중량'}],['브로콜리'])


def test_featured_request_implies_inclusion_and_rejects_exclusions():
    raw=dict(household_id=1,participant_ids=[1],meal_type='dinner',featured_ingredients=['브로콜리'])
    before=deepcopy(raw);result=RecommendationRequest.model_validate(raw)
    assert result.required_ingredients==['브로콜리'] and raw==before
    for patch in [dict(featured_ingredients=['브로콜리','브로콜리']),
                  dict(excluded_ingredients=['브로콜리']),dict(featured_ingredients='브로콜리')]:
        with pytest.raises(ValidationError): RecommendationRequest.model_validate({**raw,**patch})


@pytest.mark.parametrize('text',[
    '브로콜리가 주재료인 요리로 추천해줘','브로콜리를 주재료로 하는 메뉴를 추천해주세요',
    '브로콜리가 메인인 요리로 추천해줘요','브로콜리 먹고 싶어','브로콜리가 주 재료인 요리로 추천해줘',
])
def test_featured_language_and_replacement_keep_time_and_nutrition(monkeypatch,text):
    from app.services import recommendation_refinement as module
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    base=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=20,
        nutrition_focus=['higher_fiber'])
    proposed=refine(base,text)
    assert proposed['status']=='conditions_proposed'
    draft=proposed['conditions']
    assert draft['featured_ingredients']==draft['required_ingredients']==['브로콜리']
    assert draft['cook_time_limit_minutes']==20 and draft['nutrition_focus']==['higher_fiber']
    replaced=refine(draft,'브로콜리는 빼고 두부로 바꿔줘')['conditions']
    assert replaced['featured_ingredients']==replaced['required_ingredients']==['두부']
    assert replaced['excluded_ingredients']==['브로콜리']
    removed=refine(draft,'브로콜리는 빼줘')['conditions']
    assert removed['featured_ingredients']==removed['required_ingredients']==[]
