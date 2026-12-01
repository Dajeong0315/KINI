import json
import pytest

from app.services.substitution_search import recipe_support,TavilyPublicFoodSearch,SearchUnavailable
from app.services.integrations.cache import MemoryCache


def sources(count=3):
    return [{'url':f'https://www.10000recipe.com/recipe/{i}','title':'두부면 토마토 파스타',
        'snippet':'재료: 두부면 100g, 토마토 50g. 양파를 넣고 볶아 조리합니다.'} for i in range(count)]


def test_different_recipes_on_same_platform_count_but_translations_do_not():
    rows=sources()
    assert recipe_support(rows,'pasta','두부면','토마토')['supported']
    rows=[rows[0],{**rows[0],'url':'https://www.10000recipe.com/en/0/translated'},rows[1]]
    result=recipe_support(rows,'pasta','두부면','토마토')
    assert not result['supported'] and result['other_recipe_count']==2


def test_titles_wrong_dish_target_only_and_unapproved_sources_do_not_count():
    for rows in ([{**s,'snippet':''} for s in sources()],
                 [{**s,'title':'두부면 샐러드','snippet':'재료: 두부면 100g, 토마토 50g'} for s in sources()],
                 [{**s,'title':'두부면 파스타','snippet':'재료: 두부면 100g, 설탕 5g'} for s in sources()],
                 [{**s,'url':'https://invalid.example/recipe'} for s in sources()]):
        assert not recipe_support(rows,'pasta','두부면','토마토')['supported']


def test_inspector_denial_blocks_search_and_only_public_terms_reach_query():
    class Inspector:
        def inspect(self,payload):
            assert set(payload)=={'schema_version','public_food_terms','dish_family'}
            return False
    class Search(TavilyPublicFoodSearch):
        def _search(self,*args,**kwargs): pytest.fail('search on privacy denial')
    with pytest.raises(SearchUnavailable,match='privacy_inspection_rejected'):
        Search(MemoryCache()).verify_combination('pasta','두부면','토마토',Inspector())


def test_real_recipe_excerpts_are_cached_and_rechecked_locally():
    calls=[]
    class Inspector:
        def inspect(self,payload): return True
    class Search(TavilyPublicFoodSearch):
        def _search(self,query,**kwargs):
            calls.append(query); assert kwargs=={'recipe_evidence':True}
            return {'sources':sources()}
    search=Search(MemoryCache())
    assert search.verify_combination('pasta','두부면','토마토',Inspector())['supported']
    assert search.verify_combination('pasta','두부면','토마토',None)['evidence_cache']=='hit'
    assert len(calls)==1 and 'tofu noodles' in calls[0]


def test_ai_hypothesis_focuses_recipe_search_without_becoming_approval():
    inspected=[];queries=[]
    class Inspector:
        def inspect(self,payload):inspected.append(payload);return True
    class Search(TavilyPublicFoodSearch):
        def _search(self,query,**kwargs):queries.append(query);return {'status':'evidence_only','sources':sources()}
    result=Search(MemoryCache()).discover('파스타','펜네',Inspector(),candidate_term='두부면',anchor_term='토마토')
    assert inspected[0]['public_food_terms']==['파스타','두부면','토마토']
    assert '펜네' not in queries[0] and '두부면' in queries[0]
    assert result['status']=='evidence_only' and 'candidates' not in result


def test_cache_only_never_starts_an_uninspected_external_request():
    class Never(TavilyPublicFoodSearch):
        def _search(self,*args,**kwargs):pytest.fail('cache miss must not send a request')
    search=Never(MemoryCache())
    assert search.discover('파스타','펜네',None,cache_only=True) is None
    assert search.verify_combination('pasta','두부면','토마토',None,cache_only=True) is None


def test_cached_two_recipe_excerpts_still_fail_the_three_recipe_rule():
    class Inspector:
        def inspect(self,payload):return True
    class Search(TavilyPublicFoodSearch):
        def _search(self,*args,**kwargs):return {'sources':sources(2)}
    search=Search(MemoryCache())
    assert not search.verify_combination('pasta','두부면','토마토',Inspector())['supported']
    assert not search.verify_combination('pasta','두부면','토마토',None,cache_only=True)['supported']
