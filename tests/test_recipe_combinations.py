"""Synthetic recipe records test admission, not real-world recipe popularity."""
from types import SimpleNamespace

from app.services.recipe_combinations import CombinationIndex, parse_ingredients, family
from app.services import family_meals, substitution_discovery


def test_count_and_fraction_units_extract_names_without_inventing_grams():
    parsed=parse_ingredients('닭(1마리), 미나리(½줌), 두부(1모)')
    assert parsed.raw_terms==('닭','미나리','두부')
    assert parsed.grams==()


def context(text='스파게티면 100g, 토마토 50g, 마늘 5g',title='토마토 파스타'):
    return {'wire':{'recipe_title':title,'ingredients_text':text},'ingredients':[],
            'provenance':{'recipe_external_id':'current','release_id':'r1'}}


def index(text='두부면 100g, 토마토 50g, 마늘 5g',count=3,title='토마토 파스타'):
    rows=[{'external_id':str(i),'name':f'{title} {i}','ingredients_text':text} for i in range(count)]
    catalog=SimpleNamespace(combination_recipe_rows=lambda db:('r1',rows))
    return CombinationIndex(None,catalog)


def test_core_pair_does_not_require_same_secondary_ingredients():
    result=index().check(context(),source_term='스파게티면',target_term='두부면')
    assert result['supported'] and result['other_recipe_count']==3
    assert len(result['references'])==3
    assert not index(count=2).check(context(),source_term='스파게티면',target_term='두부면')['supported']
    assert index('두부면 100g, 토마토 50g, 양파 20g, 소금 1g').check(
        context('스파게티면 100g, 토마토 50g, 버섯 20g, 마늘 5g'),
        source_term='스파게티면',target_term='두부면')['supported']


def test_target_alone_wrong_dish_and_strange_combinations_are_blocked():
    for corpus in (index('두부면 100g, 설탕 5g'),index(title='두부면 샐러드'),
                   index('딸기 100g, 소금 5g',title='딸기 샐러드')):
        assert not corpus.check(context(),source_term='스파게티면',target_term='두부면')['supported']
    assert not index('딸기 100g, 배추 100g',title='딸기 샐러드').check(
        context('배추 100g, 고춧가루 10g','배추 김치'),source_term='고춧가루',target_term='딸기')['supported']
    assert not index().check(context('스파게티면 100g, 바나나 50g','바나나크림파스타'))['supported']


def test_duplicates_current_recipe_release_change_and_unparsed_input_fail_closed():
    corpus=index(); corpus.parsed=[corpus.parsed[0]]*4
    assert corpus.check(context(),source_term='스파게티면',target_term='두부면')['other_recipe_count']==1
    corpus=index(); obj=context(); obj['provenance']['release_id']='old'
    assert not corpus.check(obj)['supported']
    obj=context('면 100g 토마토 20g','파스타')
    assert not corpus.check(obj)['supported']
    obj=context('스파게티면 100g, 소금 1g','파스타')
    assert not corpus.check(obj,source_term='스파게티면',target_term='두부면')['supported']
    obj=context('두부면 100g, 토마토 50g, 마늘 5g'); obj['provenance']['recipe_external_id']='0'
    assert not index().check(obj)['supported']


def test_ingredients_are_not_arbitrary_substrings_and_noodles_are_not_soup():
    assert parse_ingredients('토마토(완숙) 50g, 마늘 5g').names=={'토마토','마늘'}
    assert family('잔치국수')=='noodles'
    assert not index('두부면 100g, 방울토마토 50g, 마늘 5g').check(
        context(),source_term='스파게티면',target_term='두부면')['supported']


def test_unsupported_meal_stops_before_inspection_search_or_model(monkeypatch):
    import app.services.recipe_combinations as module
    corpus=index()
    monkeypatch.setattr(module,'CombinationIndex',lambda db:corpus)
    monkeypatch.setattr(substitution_discovery,'CombinationIndex',lambda db:corpus)
    bad=context('스파게티면 100g, 바나나 50g','바나나크림파스타')
    monkeypatch.setattr(family_meals,'context_for_request',lambda *args:bad)
    monkeypatch.setattr(family_meals,'profile_context',lambda *args:([],[]))
    obj=SimpleNamespace(household_id=1,participant_ids=[1])
    result=family_meals.adjustments(None,obj,None,None)
    assert result['status']=='meal_combination_unverified'


def test_water_never_becomes_a_core_ingredient_from_the_word_seafood():
    result=index('김치 50g, 물 200g, 양파 30g',title='해물김치찌개').check(
        context('김치 50g, 물 200g, 양파 30g','해물김치찌개'))
    assert '물' not in result['matched_ingredients']


def test_primary_foods_survive_realistic_headers_and_preparation_descriptors():
    parsed=parse_ingredients('•필수재료 : 닭 정육(90g), 무(70g), 양파(20g)\n•육수재료 : 닭뼈(200g), 물(600g)')
    assert '닭고기' in parsed.names
    result=index('닭 정육(90g), 무(70g), 양파(10g)',title='닭곰탕').check(
        context('•필수재료 : 닭 정육(90g), 무(70g), 양파(20g)\n•육수재료 : 닭뼈(200g), 물(600g)','닭곰탕'))
    assert result['supported'] and result['matched_ingredients']==['닭고기','무']
    parsed=parse_ingredients('소고기(불고기용, 250g), 쌀(150g)')
    assert parsed.names=={'소고기','쌀'}
    assert dict(parsed.grams)['소고기']==250
