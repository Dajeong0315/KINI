import json
from uuid import uuid4
import pytest
from app.services.lg_kini_api import Conditions
from app.services.recommendation_refinement import refine
from app.services.recommendation_context import missing_required
from test_lg_kini_contract import db,http,ACCOUNT,PERSON,request_conditions
from test_cooking_interview import seed_cooking

def test_western_refinement_preserves_safety_and_participants():
    request=request_conditions(required_ingredients=['새우','브로콜리'],excluded_ingredients=['땅콩'])
    result=refine(request,'오늘은 양식 위주로 추천해줘',model=Conditions)
    assert result['conditions']['cuisine']=='western'
    for key in ('participant_ids','household_id','required_ingredients','excluded_ingredients'):
        assert result['conditions'][key]==request[key]
    assert result['changed_fields']==['cuisine']

def test_shrimp_culinary_alias_does_not_accept_seasoning():
    assert missing_required(['새우'],['칵테일새우'])==[]
    assert missing_required(['새우'],['새우젓'])==['새우']

def test_recipe_spec_has_both_noodles_and_vegetables():
    from pathlib import Path
    spec=json.loads((Path(__file__).parents[1]/'scripts/catalog/data/shrimp_broccoli_cream_pasta.json').read_text(encoding='utf8'))
    assert {'ingredient:pasta','ingredient:shrimp','ingredient:broccoli'} <= {i['id'] for i in spec['ingredients']}
    assert 'ingredient:heavy-cream' in {i['id'] for i in spec['ingredients']}
    assert 'ingredient:cheese' not in {i['id'] for i in spec['ingredients']}
    assert spec['servings']==2 and spec['source_url'].startswith('https://www.10000recipe.com/recipe/')

@pytest.mark.parametrize('bad',[False,True])
def test_individual_intake_scales_only_that_person_and_replays(http,db,monkeypatch,bad):
    from app.services import lg_kini_cooking_review as service
    from app.services.lg_kini_cooking import session,dialogue_context
    from app.services.lg_kini_repository import Repository
    client,headers=http; cooking=seed_cooking(db,client,headers)
    repo=Repository(db,ACCOUNT)
    # Keep the existing one-person batch; per-person intake may
    # reduce the eaten share but must never rewrite cooked usage or profiles.
    monkeypatch.setattr(service,'deduct_known_usage',lambda *args:([],[]))
    draft=session(repo,cooking['id']);context=dialogue_context(repo,draft)
    path='/api/cooking-sessions/'+cooking['id']
    review=client.post(path+'/review',headers=headers,json={'request_id':str(uuid4()),'confirmed':True,
        'context_version':context['version'],'capture':{'phase':'review','participant_ids':[PERSON]}})
    assert review.status_code==200
    allocated=client.get(path,headers=headers).json['cooking_review']['portions'][0]['servings']
    body={'request_id':str(uuid4()),'confirmed':True,'eaten_at':'2026-12-11T12:00:00+09:00',
        'portions':[{'member_id':PERSON,'servings':allocated+.1 if bad else allocated*.8}]}
    done=client.post(path+'/eat',headers=headers,json=body)
    if bad:
        assert done.status_code==400
        assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==0
    else:
        assert done.status_code==201
        item=json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])[0]
        assert item['quantity']==pytest.approx(allocated*.8)
        assert client.post(path+'/eat',headers=headers,json=body).json['replayed']
        assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==1
        for ingredient in item['ingredients']:
            if ingredient.get('allocated_quantity') is not None:
                assert ingredient['consumed_quantity']==pytest.approx(ingredient['allocated_quantity']*.8)
