"""Meal intent, full-release retrieval and family/option regression coverage."""
from copy import deepcopy
from itertools import combinations, chain, product
import json

import pytest
from flask import Flask

from app.services.ai.private_ranking import profile_goal_codes, prepare_payload
from app.services.lg_kini_repository import Repository, recipe
from app.services.lg_kini_recommendations import recommend
from app.services.recipe_meal_roles import menu_role, meal_priority
from app.services.recipe_cuisine import matches_cuisine
from test_lg_kini_contract import db, http, purchase_lot, ACCOUNT, PERSON, request_conditions


@pytest.mark.parametrize('value,expected', [
    ('protein_management', 'protein_management'), ('단백질 관리', 'protein_management'),
    ('단백질 섭취 늘리기', 'protein_management'), ('vegetable_intake', 'vegetable_intake'),
    ('weight_energy_management', 'weight_management'), ('weight_management', 'weight_management'),
    ('sodium_management', 'sodium_management'), ('fiber_intake', 'fiber_intake'),
    ('carbohydrate_control', 'carbohydrate_control'), ('영양 균형', 'nutrition_balance'),
    ('balanced_nutrition','nutrition_balance'), ('체중·열량 관리','weight_management'),
    ('나트륨 관리','sodium_management'), ('채소 섭취 늘리기','vegetable_intake'),
])
def test_stored_goal_codes_and_legacy_labels(value, expected):
    assert profile_goal_codes({'preferences': [{'kind': 'nutrition_goal', 'value': value}]}) == {expected}
    assert profile_goal_codes({'diet_goal':value,'preferences':[]}) == {expected}


def test_member_tastes_rank_only_for_selected_participants(db, monkeypatch):
    add = seed_manre(db, monkeypatch)
    spicy, mild, plain = ('10000recipe:100010', '10000recipe:100020', '10000recipe:100030')
    for key, name in [(spicy, '매운 콩 파스타'), (mild, '순한 채소 덮밥'), (plain, '콩 한 접시')]:
        add(key, name, '일품')
    repo = Repository(db, ACCOUNT)
    req = request_conditions()
    monkeypatch.setenv('KINI_B_AI_MODE', 'rules-only')
    def ids(result):
        return [row['recipe_id'] for row in result['recommendations']]
    assert ids(recommend(repo, req)) == [spicy, mild, plain]
    sample = {'spiciness':'mild', 'saltiness':'normal', 'sweetness':'normal',
              'meal_styles':['vegetable_based', 'light_meal', 'rice_based']}
    db.execute('UPDATE kini_private.members SET preferences=? WHERE id=?', (json.dumps(sample), PERSON))
    assert ids(recommend(repo, req)) == [mild, plain, spicy]
    from uuid import uuid4
    sibling = str(uuid4())
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age,preferences) VALUES (?,?,?,?,?)',
               (sibling, ACCOUNT, '테스트', 30, json.dumps({'spiciness':'hot', 'meal_styles':['bread_noodle_based']})))
    assert ids(recommend(repo, request_conditions(participant_ids=[sibling]))) == [spicy, plain, mild]
    assert ids(recommend(repo, request_conditions(required_ingredients=['새우']))) == []
    db.execute("UPDATE kini_private.members SET allergies=?,allergy_status='declared' WHERE id=?", (json.dumps(['콩']), PERSON))
    assert ids(recommend(repo, req)) == []
    db.execute("UPDATE kini_private.members SET allergies='[]',allergy_status='none' WHERE id=?", (PERSON,))

    def inspect_ranker(request, result):
        wire = prepare_payload(request, result, type('Inspector', (), {'inspect': lambda *_: True})())
        assert [row['taste_fit_score'] for row in wire['candidates']] == [0.5, 0., -0.25]
        assert all(key not in json.dumps(wire) for key in (*sample, 'vegetable_based', 'rice_based'))
        return result
    monkeypatch.setenv('KINI_B_AI_MODE', 'real')
    monkeypatch.setattr('app.services.ai.recommendation_chain._rank_with_langchain', inspect_ranker)
    assert ids(recommend(repo, req)) == [mild, plain, spicy]


def test_taste_fit_uses_supported_evidence_and_balances_participants():
    from app.services.recipe_taste_fit import recipe_taste_score
    recipe = {'name':'안 매운 저염 달콤 두부', 'category':'일품', 'role_ingredients':[
        {'name':'양파', 'ingredient_id':'onion', 'source_role':'auxiliary'}]}
    catalog = {'onion':{'category':'채소류'}}
    def score(*people):
        return recipe_taste_score(recipe, catalog, people)
    assert score({'saltiness':'light', 'sweetness':'sweet', 'spiciness':'mild'}) == 1
    assert score({'saltiness':'salty', 'sweetness':'low', 'spiciness':'hot'}) == -1
    assert score({'spiciness':'mild'}, {'spiciness':'hot'}) == 0
    assert score({'meal_styles':['vegetable_based']}) == 0
    recipe['role_ingredients'][0]['source_role'] = 'main'
    assert score({'meal_styles':['vegetable_based']}) == 1
    recipe['name'] = '단순한 두부 요리'
    assert score({'spiciness':'mild', 'sweetness':'low', 'saltiness':'normal'}) == 0
    recipe['role_ingredients'] = [{'name':'현미', 'source_role':'main'}]
    assert score({'meal_styles':['rice_based']}) == 1


def test_unknown_goal_is_not_transmitted_or_given_a_prescription():
    assert profile_goal_codes({'diet_goal':'unreviewed_goal','preferences':[]}) == set()
    assert profile_goal_codes({'health_status': 'declared', 'health_conditions': [
        {'condition_code': 'other', 'other_text': '당뇨'}, {'condition_code': 'gout'}]}) == set()
    assert profile_goal_codes({'health_status': 'none', 'health_conditions': [],
                               'preferences': [{'kind': 'health_condition', 'value': '당뇨'}]}) == set()


@pytest.mark.parametrize(('code', 'nutrient', 'goal'), [
    ('diabetes', '탄수화물_g', 'carbohydrate_awareness'),
    ('hypertension', '나트륨_mg', 'sodium_awareness'),
])
def test_member_health_affects_only_participants_and_sends_only_comparison_goal(db, monkeypatch, code, nutrient, goal):
    add = seed_manre(db, monkeypatch)
    first, second = '10000recipe:100010', '10000recipe:100020'
    for key, amount in [(first, 40), (second, 10)]:
        add(key, '콩 덮밥', '밥/죽/떡')
        nutrition = json.loads(db.execute('SELECT nutrition FROM public.recipes WHERE id=?', (key,)).fetchone()[0])
        nutrition[nutrient] = amount
        db.execute('UPDATE public.recipes SET nutrition=? WHERE id=?', (json.dumps(nutrition), key))
    db.execute("ALTER TABLE kini_private.members ADD COLUMN health_status TEXT DEFAULT 'unknown'")
    db.execute("ALTER TABLE kini_private.members ADD COLUMN health_conditions TEXT DEFAULT '[]'")
    req = request_conditions()
    repo = Repository(db, ACCOUNT)
    def ranked():
        return recommend(repo, req, ranker=lambda _, result: result)
    assert ranked()['recommendations'][0]['recipe_id'] == first
    items = [{'condition_code': code}, {'condition_code': 'other', 'other_text': '합성 메모'}]
    db.execute("UPDATE kini_private.members SET health_status='declared',health_conditions=? WHERE id=?",
               (json.dumps(items), PERSON))
    result = ranked()
    assert [r['recipe_id'] for r in result['recommendations']] == [second, first]
    def inspect_ranking(request, local_result):
        outgoing = prepare_payload(request, local_result, type('Inspector', (), {'inspect': lambda *_: True})())
        assert outgoing['participant_context'][0]['goal_codes'] == [goal]
        assert all(value not in json.dumps(outgoing, ensure_ascii=False) for value in (code, '합성 메모', 'health_conditions'))
        return local_result
    monkeypatch.setenv('KINI_B_AI_MODE', 'real')
    monkeypatch.setattr('app.services.ai.recommendation_chain._rank_with_langchain', inspect_ranking)
    assert recommend(repo, req)['recommendations'][0]['recipe_id'] == second
    from uuid import uuid4
    sibling = str(uuid4())
    db.execute("INSERT INTO kini_private.members(id,account_id,name,age) VALUES (?,?,?,?)", (sibling, ACCOUNT, '테스트', 30))
    result = recommend(repo, request_conditions(participant_ids=[sibling]), ranker=lambda _, result: result)
    assert result['recommendations'][0]['recipe_id'] == first
    db.execute("UPDATE kini_private.members SET health_status='none',health_conditions='[]' WHERE id=?", (PERSON,))
    assert ranked()['recommendations'][0]['recipe_id'] == first


@pytest.mark.parametrize('category,role', [
    ('메인반찬','main'), ('밥/죽/떡','main'), ('면/만두','main'), ('밑반찬','side'),
    ('샐러드','side'), ('국/탕','soup'), ('찌개','soup'), ('스프','soup'),
    ('디저트','dessert'), ('과자','dessert'), ('빵','bread'), ('차/음료/술','drink'),
    ('양념/소스/잼','condiment'), ('후식','dessert'), ('국&찌개','soup'), ('기타','other'),
])
def test_both_catalog_category_vocabularies(category, role):
    assert menu_role(category) == role


def seed_manre(db, monkeypatch):
    monkeypatch.setenv('KINI_RECIPE_SOURCE','10000recipe')
    release = '10000000-0000-0000-0000-000000000001'
    db.execute("INSERT INTO sources.registry VALUES ('10000recipe','approved')")
    db.execute("INSERT INTO sources.releases VALUES (?,'10000recipe','published')", (release,))
    db.execute("INSERT INTO sources.active_data_releases VALUES ('10000recipe',?,1,'published')", (release,))
    db.execute('CREATE TABLE public.recipe_ingredients(recipe_id TEXT,ingredient_id TEXT)')

    def add(identifier, name, category, minutes=10, protein=20):
        nutrition=json.dumps({'기준량':1,'기준단위':'serving','열량_kcal':300,
            '단백질_g':protein,'탄수화물_g':30,'지방_g':5,'나트륨_mg':300,'식이섬유_g':4})
        db.execute('''INSERT INTO public.recipes(id,release_id,external_id,name,category,nutrition,
            ingredients,cooking,servings,estimated_cook_time_minutes,cooking_steps,ingredients_text,image_url)
            SELECT ?,?,?,?, ?,?,ingredients,cooking,servings,?,cooking_steps,ingredients_text,image_url
            FROM public.recipes WHERE id='recipe:beans' ''',
            (identifier,release,identifier.split(':')[-1],name,category,nutrition,minutes))
        db.execute('INSERT INTO public.recipe_ingredients VALUES (?,?)',(identifier,'ingredient:bean'))
    return add


@pytest.mark.parametrize('view', ['full', 'summary'])
def test_inventory_ready_orders_desserts_last_before_limit(http, db, monkeypatch, view):
    add = seed_manre(db, monkeypatch)
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated' WHERE id='ingredient:bean'")
    purchase_lot(db, quantity=250)
    client, headers = http

    def inventory():
        response = client.get('/api/data/inventory/recipes?view=' + view, headers=headers)
        assert response.status_code == 200
        return {key: [r['name'] for r in response.json[key]] for key in ('ready', 'needs_review')}

    desserts = [('모카칙촉', '과자'), ('생크림 코코넛 파운드', '빵'), ('녹차카라멜', '과자'),
                ('콩 푸딩', '후식'), ('모카 비스코티', '디저트'), ('초코 머핀', '빵')]
    desserts += [(f'쿠키 {n}', '과자') for n in range(4)]
    for n, (name, category) in enumerate(desserts):
        add(f'10000recipe:{100001+n}', name, category)
    names = [name for name, _ in desserts]
    assert inventory()['ready'] == names

    add('10000recipe:100020', '고구마감자 참깨 볼', '밑반찬')
    add('10000recipe:100021', '달걀 샌드위치', '빵')
    add('10000recipe:100022', '토스트', '빵')
    add('10000recipe:100023', '콩 쿠키', '과자')
    add('10000recipe:100024', '콩밥', '밥')
    db.execute("UPDATE public.recipes SET servings=NULL WHERE id IN ('10000recipe:100023','10000recipe:100024')")
    assert inventory() == {
        'ready': ['고구마감자 참깨 볼', '달걀 샌드위치', '토스트', *names[:7]],
        'needs_review': ['콩밥', '콩 쿠키'],
    }
    for n in range(100025, 100105):
        add(f'10000recipe:{n}', '초코 케이크', '디저트')
    add('10000recipe:100105', '분량 미확정 콩국', '국/탕')
    db.execute("UPDATE public.recipes SET servings=NULL WHERE id='10000recipe:100105'")
    add('10000recipe:100106', '콩 덮밥', '밥/죽/떡')
    assert inventory() == {
        'ready': ['고구마감자 참깨 볼', '달걀 샌드위치', '토스트', '콩 덮밥', *names[:6]],
        'needs_review': ['콩밥', '분량 미확정 콩국', '콩 쿠키'],
    }


@pytest.mark.parametrize('view', ['full', 'summary'])
def test_inventory_review_ranks_meals_then_fewer_gaps_then_more_matches(http, db, monkeypatch, view):
    add = seed_manre(db, monkeypatch)
    client, headers = http
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated' WHERE id='ingredient:bean'")
    for key in ('egg', 'milk', 'butter'):
        db.execute("INSERT INTO public.ingredients(id,name,storage_type) VALUES (?,?,'refrigerated')", (key, key))
    purchase_lot(db, quantity=250)
    purchase_lot(db, 'egg', quantity=100)

    def dish(index, name, category, *extras):
        rid = f'10000recipe:{200000+index}'
        add(rid, name, category)
        lines = [{'식자재ID':key, '이름':key, '중량_g':30, '연결상태':'이름 일치'}
                 for key in ('ingredient:bean', *extras)]
        if 'butter' in extras:
            lines[-1]['중량_g'] = None
        db.execute('UPDATE public.recipes SET ingredients=? WHERE id=?', (json.dumps(lines), rid))
        for key in extras:
            db.execute('INSERT INTO public.recipe_ingredients VALUES (?,?)', (rid, key))

    def names():
        response = client.get('/api/data/inventory/recipes?view=' + view, headers=headers)
        assert response.status_code == 200 and response.json['ready'] == []
        return [item['name'] for item in response.json['needs_review']]

    sweets = ['호두팥만주', '초코칩 소보로머핀', '레이즌 크레이프 케이크']
    for n in range(80):
        dish(n, sweets[n] if n < len(sweets) else f'쿠키 {n}', '빵', 'egg', 'milk')
    desserts = names()
    assert len(desserts) == 10 and desserts[:3] == sweets

    # All qualifying meals follow the original 80. A shortage and an unknown
    # quantity count separately, even if more ingredients are already usable.
    dish(81, '콩 수프', '스프', 'egg', 'milk', 'butter')
    dish(82, '콩 볶음', '밑반찬', 'milk')
    dish(83, '콩 달걀 덮밥', '밥', 'egg', 'milk')
    assert names() == ['콩 달걀 덮밥', '콩 볶음', '콩 수프', *desserts[:7]]


def test_meal_beyond_old_eighty_recipe_cutoff_is_found(db, monkeypatch):
    add=seed_manre(db,monkeypatch)
    for n in range(100001,100101):
        add(f'10000recipe:{n}','콩 초콜릿케이크','디저트',protein=6)
    add('10000recipe:999999','콩 식사','메인반찬',protein=30)
    repo=Repository(db,ACCOUNT)
    result=recommend(repo,request_conditions(purchase_allowed=False),ranker=lambda _,r:r)
    assert [c['name'] for c in result['recommendations']]==['콩 식사']
    assert result['recommendations'][0]['ranking_facts']['menu_role']=='main'
    assert result['recommendations'][0]['steps']


def test_no_dessert_substitution_when_no_meal_and_explicit_snack_is_allowed(db,monkeypatch):
    add=seed_manre(db,monkeypatch)
    add('10000recipe:100001','콩 케이크','디저트')
    repo=Repository(db,ACCOUNT)
    assert recommend(repo,request_conditions(),ranker=lambda _,r:r)['status']=='no_safe_recommendation'
    for changes in ({'meal_type':'snack'},{'desired_menu':'케이크'},
                    {'inventory_recipe_external_id':'10000recipe:100001'}):
        result=recommend(repo,request_conditions(**changes),ranker=lambda _,r:r)
        assert result['recommendations'][0]['name']=='콩 케이크'
        ranking_request={k:v for k,v in request_conditions(**changes).items()
                         if k not in {'inventory_recipe_external_id','ingredient_preferences'}}
        if not changes.get('desired_menu'):
            payload=prepare_payload(ranking_request,result,type('Inspector',(),{'inspect':lambda *_:True})())
            assert payload['candidates'][0]['menu_role']=='dessert'


def test_unknown_categories_do_not_displace_known_meals(db,monkeypatch):
    add=seed_manre(db,monkeypatch)
    add('10000recipe:100001','콩 기타','기타',protein=40)
    add('10000recipe:999999','콩 식사','메인반찬',protein=20)
    result=recommend(Repository(db,ACCOUNT),request_conditions(nutrition_focus=['higher_protein']),ranker=lambda _,r:r)
    assert [c['name'] for c in result['recommendations']]==['콩 식사']


@pytest.mark.parametrize('category,name,expected', [
    ('빵','초콜릿 케이크','dessert'), ('밥/죽/떡','쌀가루 머핀','dessert'),
    ('기타','우유 푸딩','dessert'), ('빵','닭가슴살 샌드위치','main'),
    ('빵','달걀 토스트','main'), ('메인반찬','닭가슴살 구이','main'),
])
def test_ambiguous_categories_keep_clear_dish_name_evidence(category,name,expected):
    assert menu_role(category,name)==expected


def test_main_course_precedes_side_and_soup_without_relaxing_stock(db,monkeypatch):
    add=seed_manre(db,monkeypatch)
    add('10000recipe:100001','콩 나물','밑반찬',protein=40)
    add('10000recipe:100002','콩 수프','스프',protein=40)
    add('10000recipe:999999','콩 덮밥','밥/죽/떡',protein=20)
    repo=Repository(db,ACCOUNT)
    result=recommend(repo,request_conditions(nutrition_focus=['higher_protein']),ranker=lambda _,r:r)
    assert [c['name'] for c in result['recommendations']]==['콩 덮밥']
    db.execute("UPDATE public.ingredients SET storage_type='refrigerated'")
    blocked=recommend(repo,request_conditions(purchase_allowed=False),ranker=lambda _,r:r)
    assert blocked['status']=='no_safe_recommendation'


def test_search_projection_is_hydrated_and_release_drift_fails_closed(db,monkeypatch):
    from app.services.lg_kini_recommendations import RecipeCatalogUnavailable
    add=seed_manre(db,monkeypatch)
    add('10000recipe:100001','콩 식사','메인반찬')
    repo=Repository(db,ACCOUNT);original=repo.recipes
    drift=[False]
    def projected(**kw):
        rows=deepcopy(original(**kw))
        if kw.get('search'):
            for row in rows:
                row['_instructions_available']=bool(row['steps']);row['steps']=[]
        elif drift[0]:
            for row in rows: row['version']='unexpected-release-version'
        return rows
    monkeypatch.setattr(repo,'recipes',projected)
    result=recommend(repo,request_conditions(),ranker=lambda _,r:r)
    assert result['recommendations'][0]['steps']
    assert '_instructions_available' not in result['recommendations'][0]
    assert '_meal_priority' not in result['recommendations'][0]
    drift[0]=True
    with pytest.raises(RecipeCatalogUnavailable):
        recommend(repo,request_conditions(),ranker=lambda _,r:r)


def test_compact_public_search_projection_preserves_ingredient_and_role_facts(db):
    row=dict(db.execute("SELECT * FROM public.recipes WHERE id='recipe:beans'").fetchone())
    lines=[{'항목유형':'section','이름':'주재료'},
        {'이름':'콩','원문':'콩 200g','식자재ID':'ingredient:bean','중량_g':200,
         '수량':200,'단위':'g','연결상태':'이름 일치','계량상태':'confirmed'},
        {'항목유형':None,'이름':'장식'}, {'이름':'콩','중량_g':None,'연결상태':'연결 확인 필요'}]
    row['ingredients']=lines
    projected=deepcopy(row);projected.pop('ingredients')
    keys=('항목유형','이름','원문','식자재ID','중량_g','수량','단위','연결상태','계량상태')
    projected['_search_ingredients']=[['항목유형' in line,*(line.get(k) for k in keys)] for line in lines]
    original=recipe(row,1,'10000recipe');index=recipe(projected,1,'10000recipe')
    assert index==original


def test_time_search_matches_only_exact_live_order_and_versions():
    from hashlib import sha256
    from app.services.recipe_search_snapshot import _verified_time_search
    rows = {'a': ('v1', {'estimated_cook_time_minutes': 30}),
            'b': ('v1', {'estimated_cook_time_minutes': None}),
            'c': ('v2', {'estimated_cook_time_minutes': 15}),
            'd': ('v2', {'estimated_cook_time_minutes': 31})}
    class Live:
        manifest = b'1:a:v1\n1:c:v2\n'
        def execute(self, query, params):
            assert 'ORDER BY id' in query and 'WHERE release_id=?' in query
            assert params == ('release', 30)
            return self
        def fetchone(self):
            return {'digest': sha256(self.manifest).hexdigest()}
    db = Live()
    def verified():
        return _verified_time_search(db, rows, 'FROM public.recipes WHERE release_id=? AND estimated_cook_time_minutes BETWEEN 1 AND ?', ('release', 30), 30)
    assert verified() == [rows['a'][1], rows['c'][1]]
    for stale in (b'1:c:v2\n1:a:v1\n', b'1:a:v2\n1:c:v2\n', b'1:c:v2\n'):
        db.manifest = stale
        assert verified() is None


def test_public_search_snapshot_checks_live_scope_and_changed_rows(monkeypatch, tmp_path):
    from app.services import recipe_search_snapshot as snapshot
    from pathlib import Path
    import os
    monkeypatch.setenv(snapshot._SNAPSHOT, '')
    monkeypatch.setattr(snapshot.tempfile, 'tempdir', str(tmp_path))
    release = {'source':'10000recipe', 'release_id':'approved', 'version':2}
    rows = {'a':['old', {'id':'a','name':'before'}], 'b':['same', {'id':'b','name':'kept'}],
            'removed':['unused', {'id':'removed'}]}
    snapshot._publish(release, 'id,name', rows)
    filtered = 'FROM public.recipes WHERE release_id=? AND estimated_cook_time_minutes BETWEEN 1 AND ?'
    params = ('approved', 30)
    calls = []

    class Manifest:
        def fetchone(self):
            return {'versions': [['a','new'],['b','same'],['new','added']]}

    class PublicDB:
        def execute(self, query, args):
            assert filtered in query
            calls.append(args)
            if 'json_agg' in query:
                return Manifest()
            return [{'id':'new','name':'added'}, {'id':'a','name':'after'}]

    def lookup(scope=release, projection='id,name'):
        return snapshot.search(PublicDB(), scope, projection, filtered, params)
    assert lookup({**release,'version':3}) is None
    assert lookup(projection='id') is None
    assert not calls
    assert [r['name'] for r in lookup()] == ['after','kept','added']
    assert calls == [params, (*params, 'a', 'new')]
    path = Path(os.environ[snapshot._SNAPSHOT].split(':', 1)[1])
    path.write_bytes(b'[]')
    assert lookup() is None
    path.unlink()
    assert lookup() is None


@pytest.mark.parametrize('mode',['real','rules-only'])
def test_complete_ranking_boundary_keeps_meal_pool_and_canonical_goals(db,monkeypatch,mode):
    add=seed_manre(db,monkeypatch)
    add('10000recipe:100001','콩 케이크','디저트',protein=40)
    for n in range(4): add(f'10000recipe:{100002+n}',f'콩 식사 {n}','메인반찬',protein=20+n)
    db.execute('UPDATE kini_private.members SET preferences=? WHERE id=?',
        (json.dumps({'food':[{'kind':'nutrition_goal','value':'protein_management'}]}),PERSON))
    calls=[]
    class Ranker:
        def rank(self,payload):
            calls.append(payload)
            assert payload['goal_codes']==['protein_management']
            assert len(payload['candidates'])==4
            assert all(c['menu_role']=='main' for c in payload['candidates'])
            assert '콩 케이크' not in json.dumps(payload,ensure_ascii=False)
            return {'recommendations':[{'candidate_code':c['candidate_code'],
                'reason_codes':['time_fit','nutrient_support']} for c in payload['candidates'][:3]]},{}
    app=Flask(__name__)
    app.config.update(B_AI_MODE=mode,B_RANKING_INSPECTOR=type('Inspector',(),{'inspect':lambda *_:True})(),
                      B_RANKING_CLIENT=Ranker())
    with app.app_context():
        result=recommend(Repository(db,ACCOUNT),request_conditions(cook_time_limit_minutes=30),result_limit=30)
    assert result['status']=='recommendations_available'
    assert len(result['recommendations'])==4
    assert all(c['ranking_facts']['menu_role']=='main' for c in result['recommendations'])
    assert len(calls)==(mode=='real')


def test_family_time_and_option_matrix(db,monkeypatch):
    """All 15 nonempty families; independent option powersets and cross-products.

    A frozen, synthetic read snapshot removes SQL latency from the matrix. The
    real Repository retrieval is separately exercised above (including >80 rows).
    Safety, meal selection and ranking use the production recommend function.
    """
    add=seed_manre(db,monkeypatch)
    for n,(name,category,minutes,protein) in enumerate([
        ('콩 파스타','면/만두',5,30), ('콩 마파두부','메인반찬',10,20),
        ('콩 일본식 우동','면/만두',15,10), ('콩 국','국/탕',20,15),
        ('콩 샐러드','샐러드',30,12), ('콩 케이크','디저트',5,6),
        ('콩 쿠키','과자',10,5), ('콩 빵','빵',5,8), ('콩 음료','차/음료/술',5,2),
    ],100001): add(f'10000recipe:{n}',name,category,minutes,protein)
    original=Repository(db,ACCOUNT)
    people=[]
    for n,goal in enumerate(['protein_management','vegetable_intake','weight_energy_management','sodium_management']):
        person=deepcopy(original.members()[0]);person['id']=f'M{n+1:06}'
        person['preferences']=[{'kind':'like','value':'콩'},{'kind':'nutrition_goal','value':goal}]
        people.append(person)
    recipes=original.recipes()
    ingredients=original.ingredients(include_images=False)

    class Snapshot:
        account_id=ACCOUNT
        def members(self,ids): return [p for p in people if p['id'] in ids]
        def inventory(self): return []
        def release(self): return original.release()
        def meals(self,*_): return []
        def ingredients(self,**_): return ingredients
        def recipes(self,ids=None,term='',max_minutes=None,cuisine=None,required_names=(),**_):
            return [r for r in recipes if (ids is None or r['id'] in ids)
                and (not term or term in r['name']) and matches_cuisine(r['name'],cuisine)
                and (max_minutes is None or r['cook_time_minutes']<=max_minutes)
                and all(t in r['ingredients_text'] for t in required_names)]
    snapshot=Snapshot()
    snapshot.db=db
    focuses=list(chain.from_iterable(combinations(
        ['higher_protein','higher_fiber','lower_sodium','lower_carbohydrate'],n) for n in range(5)))
    # Ingredient options are free text; cover each supported semantic role and
    # contradictory input in API schema tests instead of claiming infinite cases.
    ingredient_options=[{}, {'required_ingredients':['콩']}, {'featured_ingredients':['콩']},
        {'excluded_ingredients':['콩']}, {'required_ingredients':['없는재료']},
        {'ingredient_preferences':[{'name':'콩','role':'optional','priority':None}]},
        {'ingredient_preferences':[{'name':'콩','role':'optional','priority':{
            'reason':'user_priority','use_within_days':1}}]}]
    option_cases=[{'nutrition_focus':list(f),'cuisine':c}
        for f,c in product(focuses,[None,'western','chinese','japanese'])]
    option_cases.extend(ingredient_options)
    count=0
    for size in range(1,5):
        for group in combinations(people,size):
            for minutes,meal,purchase,options in product(
                    [1,5,10,15,20,30,60,240,None],['breakfast','lunch','dinner','snack'],[False,True],option_cases):
                req=request_conditions(participant_ids=[p['id'] for p in group],
                    cook_time_limit_minutes=minutes,meal_type=meal,purchase_allowed=purchase,**options)
                result=recommend(snapshot,req,ranker=lambda _,r:r,result_limit=30)
                expected=[r for r in snapshot.recipes(max_minutes=minutes,cuisine=req.get('cuisine'))
                    if meal_priority(r['category'],req,r['name'])<3
                    and not req['excluded_ingredients'] and req['required_ingredients']!=['없는재료']]
                if expected:
                    assert result['recommendations'], (req,result)
                    priority=min(meal_priority(r['category'],req,r['name']) for r in expected)
                    for candidate in result['recommendations']:
                        category=next(r['category'] for r in recipes if r['id']==candidate['recipe_id'])
                        assert meal_priority(category,req,candidate['name'])==priority
                        assert minutes is None or candidate['cook_time_minutes']<=minutes
                        assert matches_cuisine(candidate['name'],req.get('cuisine'))
                        assert candidate['steps']
                else:
                    assert result['status']=='no_safe_recommendation' and not result['recommendations']
                assert all(profile_goal_codes(p) for p in result['profile_snapshot'])
                count+=1
    assert count==76680
    # The mobile number input permits every minute, not just preset buttons.
    # Sweep the entire API range (which includes mobile's 1..240) for all
    # families and both purchase settings with an independent expected meal set.
    time_cases=0
    for size in range(1,5):
        for group in combinations(people,size):
            for minutes,purchase in product(range(1,601),[False,True]):
                req=request_conditions(participant_ids=[p['id'] for p in group],
                    cook_time_limit_minutes=minutes,meal_type='dinner',purchase_allowed=purchase)
                result=recommend(snapshot,req,ranker=lambda _,r:r,result_limit=30)
                expected={name for name,time in [('콩 파스타',5),('콩 마파두부',10),('콩 일본식 우동',15)]
                          if time<=minutes}
                assert {c['name'] for c in result['recommendations']}==expected
                time_cases+=1
    assert time_cases==18000
