"""Synthetic review/receipt fixtures, never real recipe evidence."""
import json
from hashlib import sha256
from copy import deepcopy
import pytest
from test_pre_cooking_substitutions import setup,Cache,Inspector,assessment,TEXT,db,http,ACCOUNT
from app.services import external_recipe_reviews as review,pre_cooking_substitutions as feature
from app.services.lg_kini_repository import Repository
from app.services.pre_cooking_preparation import label_key

def packet():
    ingredients='닭고기 100g\n쌀 200g'
    text='2인분\n20분\n'+ingredients+'\n닭고기와 쌀을 볶습니다.\n'+TEXT
    cite=lambda quote:{'source_index':0,'quote':quote}
    return {'status':'approved','source_recipe_id':'recipe:shrimp','source_reference':{
        'source':'mfds_recipe','id':'recipe:shrimp','release_id':None,'version':'1'},
        'source_ingredient_id':'ingredient:shrimp','target_ingredient_id':'ingredient:chicken',
        'name':'닭고기볶음밥','servings':2.,'servings_evidence':cite('2인분'),
        'cook_time_minutes':20,'time_evidence':cite('20분'),'ingredient_list_evidence':cite(ingredients),
        'ingredients':[{'ingredient_id':'ingredient:'+key,'source_name':name,'quantity_g':g,'evidence':cite(name+' '+str(int(g))+'g')}
            for key,name,g in [('chicken','닭고기',100.),('rice','쌀',200.)]],
        'steps':[{'text':'닭고기와 쌀을 볶습니다.','evidence':cite('닭고기와 쌀을 볶습니다.')}],
        'documents':[{'url':'https://www.10000recipe.com/recipe/12345','title':'SYNTHETIC ONLY',
            'text':text,'sha256':sha256(text.encode()).hexdigest()}],
        'assessment':assessment(),'human_review_confirmed':True,'complete_ingredients_confirmed':True,
        'portion_method_confirmed':True,'reviewed_by':'synthetic-reviewer','reviewed_at':'2026-12-08'}

@pytest.mark.parametrize('failure',['digest','quote','grams','review','complete','servings','reverse','time_substring'])
def test_external_review_refuses_invented_facts_or_missing_approval(failure):
    raw=packet()
    if failure=='digest':raw['documents'][0]['sha256']='0'*64
    elif failure=='quote':raw['steps'][0]['evidence']['quote']='invented instructions'
    elif failure=='grams':raw['ingredients'][0]['quantity_g']=101.
    elif failure=='review':raw['human_review_confirmed']=False
    elif failure=='complete':raw['complete_ingredients_confirmed']=False
    elif failure=='servings':raw['servings']=3.
    elif failure=='time_substring':raw['cook_time_minutes']=2
    else:raw['source_reference']['participant_ids']=['never allowed']
    with pytest.raises(ValueError):review.validate_record(raw,require_approval=True)

def test_reviewed_external_recipe_uses_same_preview_start_and_replay_guards(setup,db,tmp_path,monkeypatch):
    client,headers,rid,cache,*_=setup
    repo=Repository(db,ACCOUNT);ctx=feature.context(repo,rid,'recipe:shrimp',allow_pending=True)
    raw=packet();raw['source_reference']=feature.reference(ctx['raw_recipe'])
    path=tmp_path/'review.json';path.write_text(json.dumps({'schema_version':'reviewed-external-recipes-v1','recipes':[raw]}))
    monkeypatch.setattr(review,'REGISTRY',path)
    # No corresponding public alternative recipe is needed after human review.
    db.execute("DELETE FROM public.recipes WHERE id='recipe:chicken'")
    route='/api/recommendations/'+rid+'/pre-cooking-substitutions'
    result=client.post(route,json={'recipe_id':'recipe:shrimp','source_ingredient_id':'ingredient:shrimp'},headers=headers)
    assert result.status_code==200,result.json
    assert result.json['reason_code']=='verified_cache_hit'
    assert [i['name'] for i in result.json['candidates']]==['닭고기']
    assert not setup[-1].calls and not setup[-2].payloads
    plan=client.post(route+'/preview',json={'recipe_id':'recipe:shrimp','selection_token':result.json['candidates'][0]['selection_token']},headers=headers)
    assert plan.status_code==200,plan.json
    assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
    body={'recommendation_request_id':rid,'recipe_id':'recipe:shrimp','confirmed':True,'confirmation_token':plan.json['confirmation_token']}
    started=client.post('/api/cooking-sessions',json=body,headers=headers)
    assert started.status_code==201,started.json
    assert started.json['steps']==plan.json['steps']
    assert client.post('/api/cooking-sessions',json=body,headers=headers).json['id']==started.json['id']
    from app.services.pre_cooking_substitutions import stored_plan
    ingredients = json.loads(db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',
                                        (started.json['id'],)).fetchone()[0])
    evidence = stored_plan({'ingredients': ingredients})['evidence']
    assert evidence['assessment_origin']=='human_reviewed'
    assert evidence['portion_method_evidence']['recipe_ref']['source']=='human_reviewed_external_recipe'

def test_section_headers_do_not_change_food_identity():
    assert label_key('양념 다진 마늘')==label_key('다진 마늘')
    assert label_key('양념장')=='양념장'


def test_contextual_roles_reject_fruit_and_liquid_as_protein():
    rice={'name':'새우볶음밥'}
    assert feature.recipe_role({'name':'건포도','category':'과일류'},rice)=='fruit'
    assert feature.recipe_role({'name':'방울토마토','category':'채소류'},rice)=='vegetable'
    assert feature.recipe_role({'name':'빵가루','category':'곡류'},rice)=='staple'
    assert feature.recipe_role({'name':'우유','category':'기타'},rice)=='liquid_sauce'
    assert feature.recipe_role({'name':'달걀','category':'난류'},{'name':'김치전'})=='binder'
    assert feature.recipe_role({'name':'밀가루','category':'곡류'},{'name':'고기만두'})=='dough'


def test_title_defining_canned_ingredient_is_preserved_without_fresh_mapping():
    recipe={'name':'파인애플볶음밥','ingredients':[
        {'ingredient_id':'shrimp','name':'칵테일새우'},
        {'ingredient_id':'pineapple','name':'파인애플 통조림'},
        {'ingredient_id':'rice','name':'밥'}]}
    assert feature.retained_core({'recipe':recipe},'shrimp')=={'파인애플통조림'}


def test_publisher_receipt_does_not_invent_grams_or_approve_equipment():
    from app.services.public_recipe_documents import parse_document
    raw={'@type':'Recipe','name':'SYNTHETIC ONLY','recipeYield':'4 servings',
         'recipeIngredient':['300g prawns','2 tbsp oil','1 wok'],
         'recipeInstructions':[{'@type':'HowToStep','text':'Fry the ingredients.'}]}
    html='<script type="application/ld+json">'+json.dumps(raw)+'</script>'
    result=parse_document('https://www.bbcgoodfood.com/recipes/synthetic',html)[0]
    assert result['snapshot']['recipeIngredient']==raw['recipeIngredient']
    assert result['snapshot']['recipeYield']=='4 servings'
    assert result['field_review_required'] and not result['selection_allowed']
    assert 'quantity_g' not in json.dumps(result)


def test_raw_food_reference_requires_explicit_identity_confirmation(setup,db,monkeypatch):
    from app.services import pre_cooking_preparation as prep
    from test_pre_cooking_substitutions import preparation,RELEASE
    db.execute('UPDATE public.ingredients SET nutrition=? WHERE id=?',
               (json.dumps({'상태':'종류별 참고 범위'}),'ingredient:shrimp'))
    food={'food_id':'raw-reference','release_id':RELEASE,'name':'새우류, 육, 생것',
          'source':'mfds_raw_nutrition','basis_amount':100.,'basis_unit':'g',
          'identity_confirmation_required':True,
          'nutrition':{'energy_kcal':100.,'protein_g':20.,'carbohydrate_g':0.,'fat_g':1.,'sodium_mg':100.}}
    monkeypatch.setattr(prep,'food_options',lambda repo,row:[food])
    client,headers,*_=setup
    path,body=preparation(setup)
    line=body['confirmation']['lines'][0]
    line.update(food_id=food['food_id'],food_release_id=food['release_id'])
    assert client.post(path,json=body,headers=headers).status_code==400
    line['food_identity_confirmed']=True
    assert client.post(path,json=body,headers=headers).status_code==200
    # Current release is checked again when materializing, not trusted from a token.
    monkeypatch.setattr(prep,'food_options',lambda repo,row:[])
    assert client.post(path,json=body,headers=headers).status_code==400


def test_raw_reference_excludes_prepared_and_nonflesh_items():
    from app.services.pre_cooking_preparation import raw_food_options
    facts={'기준량':100,'기준단위':'g','열량_kcal':100,'단백질_g':20,
           '탄수화물_g':0,'지방_g':1,'나트륨_mg':100}
    rows=[{'id':str(n),'name':name,'category':'어패류','nutrition':facts,
           'details':{'external_id':str(n)}} for n,name in enumerate([
        '새우류, 흰다리새우, 육, 생것','새우류, 흰다리새우, 육, 튀긴것',
        '새우류, 흰다리새우, 껍질, 생것'])]
    class Result:
        def fetchall(self):return rows
    class DB:
        def execute(self,sql,args):
            assert args==('mfds_raw_nutrition','active-release','어패류')
            return Result()
    class Repo:
        db=DB()
        def release(self,source):return {'release_id':'active-release'}
    result=raw_food_options(Repo(),{'name':'칵테일새우','category':'어패류'})
    assert [r['food_id'] for r in result]==['0']
    assert result[0]['identity_confirmation_required']
    repo=Repo();repo.release=lambda source:None
    assert raw_food_options(repo,{'name':'칵테일새우','category':'어패류'})==[]


@pytest.mark.parametrize('name,category,official,allowed,rejected',[
    ('소금','조미식품','조미료류','소금, 천일염, 가는소금','소금, 양념 혼합'),
    ('참깨','견과 및 종실류','견과 및 종실류','참깨, 흰깨, 볶은것','참깨, 양념 혼합'),
    ('식용유','유지류','유지류','옥수수기름','돼지기름')])
def test_nonprotein_raw_references_use_real_salt_seed_oil_forms(name,category,official,allowed,rejected):
    from app.services.pre_cooking_preparation import raw_food_options
    facts={'기준량':100,'기준단위':'g','열량_kcal':100,'단백질_g':0,
           '탄수화물_g':0,'지방_g':1,'나트륨_mg':100}
    rows=[{'id':str(n),'name':value,'category':official,'nutrition':facts,'details':{'external_id':str(n)}}
          for n,value in enumerate([allowed,rejected])]
    class DB:
        def execute(self,sql,args):
            assert args[-1]==official
            class Result:
                def fetchall(self):return rows
            return Result()
    class Repo:
        db=DB()
        def release(self,source):return {'release_id':'active-release'}
    result=raw_food_options(Repo(),{'name':name,'category':category})
    assert [r['food_id'] for r in result]==['0']
    assert result[0]['identity_confirmation_required']

def test_english_lexical_aliases_keep_direction_and_do_not_equate_processing(setup,db):
    from app.services.culinary_terms import canonical_food,present
    assert canonical_food('Scallops')==canonical_food('가리비')
    assert canonical_food('칵테일새우')!=canonical_food('새우')
    assert present('Scallops','가리비')
    assert not present('scalloped potatoes','가리비')
    ctx=feature.context(Repository(db,ACCOUNT),setup[2],'recipe:shrimp')
    item=feature.variants(Repository(db,ACCOUNT),ctx,'ingredient:shrimp','닭고기')[0]
    text='For fried rice replace shrimp with chicken. Cooked shrimp and chicken have similar texture. Add chicken and rice.'
    value=assessment()
    for c in value['claims']:c['quote']=text
    assert feature.verify_evidence(ctx,'ingredient:shrimp',item,{'sources':[{'url':packet()['documents'][0]['url'],'title':'synthetic English','snippet':text}]},value)
    reverse=text.replace('replace shrimp with chicken','replace chicken with shrimp')
    for c in value['claims']:c['quote']=reverse
    proof=feature.verify_evidence(ctx,'ingredient:shrimp',item,{'sources':[{'url':packet()['documents'][0]['url'],'title':'reverse','snippet':reverse}]},value)
    assert not proof['comparison_evidence']['direct_substitution_verified']
