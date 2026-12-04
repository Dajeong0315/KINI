"""Synthetic fixtures; clinical/profile/stock uncertainty must survive retrieval."""
from copy import deepcopy

import pytest

from app.services import catalog_recommendations as subject
from app.services.recommendation_repository import open_db


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setenv('KINI_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('KINI_SEED_DEMO', '1')
    db = open_db(tmp_path / 'synthetic.sqlite3')
    nutrients = dict(energy_kcal=300., protein_g=20., carbohydrate_g=30., fat_g=10., sodium_mg=100.)
    rows = [{'external_id':str(i), 'release_id':'synthetic-release', 'name':f'두부 버섯밥 {i}',
        'ingredients_text':'두부 100g, 버섯 50g, 쌀 100g', 'servings':None, 'cook_time_minutes':None,
        'nutrition':{k:{'amount':v, 'basis_amount':1., 'basis_unit':'serving'} for k,v in nutrients.items()}}
        for i in range(1,16)]
    class Catalog:
        def recommendation_rows(self, _db): return ['synthetic-release',1,'approved','published'], rows
    class Combinations:
        def __init__(self, *_, **kwargs): pass
        def check(self, context): return {'supported':True,'other_recipe_count':3}
    monkeypatch.setattr(subject, 'service', Catalog)
    monkeypatch.setattr(subject, 'CombinationIndex', Combinations)
    monkeypatch.setattr(subject, 'catalog_context', lambda _: ['nutrition-release'])
    people = [{'id':1,'age':39,'name':'synthetic-person','preferences':[
        {'kind':'strategy','value':'protein_management'}], 'constraints':[], 'allergies':[]}]
    request = {'household_id':1,'participant_ids':[1],'meal_type':'dinner',
               'purchase_allowed':True, 'cook_time_limit_minutes':None}
    yield db, rows, people, request
    db.close()


def test_catalog_identity_and_unknown_quantities_survive_to_response(fixture):
    db, rows, people, request = fixture
    result = subject.recommend_catalog(db, request, people)
    assert result['catalog_read_count'] == 15
    assert result['eligible_catalog_count'] == 15
    assert len(result['recommendations']) == 4
    for candidate in result['recommendations']:
        assert candidate['recipe_id'] is None
        assert candidate['catalog_release_id'] == 'synthetic-release'
        assert candidate['cook_time_minutes'] is None
        assert candidate['purchase_missing_g'] is None
        assert candidate['stock_status'] == 'unverified'
        assert candidate['requires_confirmation']
    request['purchase_allowed'] = False
    assert subject.recommend_catalog(db, request, people)['status'] == 'no_safe_recommendation'


def test_only_verified_public_links_inherit_weekly_intake(fixture, monkeypatch):
    from datetime import date
    db, rows, people, request = fixture
    monkeypatch.setattr(subject,'kst_today',lambda:date(2026,12,3))
    for at in ('2026-11-18','2026-11-25'):
        session=db.execute("INSERT INTO meal_sessions(household_id,meal_type) VALUES (1,'dinner')").lastrowid
        record=db.execute('INSERT INTO meal_records(session_id,recipe_id,eaten_at) VALUES (?,?,?)',(session,1,at)).lastrowid
        db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,1,1)',(record,))
    monkeypatch.setattr(subject,'linked_recipe_id',lambda _db,external:1 if external=='15' else None)
    result=subject.recommend_catalog(db,request,people)
    regular=next(c for c in result['recommendations'] if c['catalog_recipe_id']=='15')
    assert regular['recipe_id'] is None
    assert regular['ranking_facts']['recurring_weekly'] and regular['personalization_score']>0
    assert all(not c['ranking_facts']['recurring_weekly'] for c in result['recommendations'] if c is not regular)


@pytest.mark.parametrize('mutation', ['missing_nutrient','wrong_basis','grossly_inconsistent','sodium_limit','exclusion','allergy'])
def test_catalog_never_uses_unknown_nutrition_or_bypasses_hard_constraints(fixture, mutation):
    db, rows, people, request = fixture
    if mutation == 'missing_nutrient':
        for row in rows: row['nutrition'].pop('protein_g')
    elif mutation == 'wrong_basis':
        for row in rows: row['nutrition']['protein_g']['basis_unit'] = '100g'
    elif mutation == 'grossly_inconsistent':
        for row in rows: row['nutrition']['protein_g']['amount'] = 807.
    elif mutation == 'sodium_limit': people[0]['constraints'] = [{'kind':'meal_sodium_max_mg','value':'99'}]
    elif mutation == 'exclusion': request['excluded_ingredients'] = ['두부']
    elif mutation == 'allergy': people[0]['allergies'] = ['대두']
    assert subject.recommend_catalog(db, request, people)['recommendations'] == []


def test_more_excludes_public_ids_without_using_private_recipe_ids(fixture):
    db, rows, people, request = fixture
    result = subject.recommend_catalog(db, request, people)
    seen = {c['catalog_recipe_id'] for c in result['recommendations']}
    request['excluded_catalog_recipe_ids'] = sorted(seen)
    more = subject.recommend_catalog(db, request, people)
    assert not seen & {c['catalog_recipe_id'] for c in more['recommendations']}
    assert more['eligible_catalog_count'] == 11
    assert len(more['recommendations']) == 4


def test_small_pool_gives_taste_and_vegetable_goal_a_retrieval_slot(fixture):
    db,rows,people,request=fixture
    # Synthetic pool has strongly competing nutrition and taste preferences.
    for row in rows:
        row['ingredients_text']='두부 100g, 버섯 50g, 쌀 100g'
    rows[-1]['ingredients_text']='치즈 20g, 양파 50g, 당근 20g, 양배추 30g, 쌀 100g'
    people[0]['preferences'] += [{'kind':'nutrition_goal','value':'채소 섭취 확대'},
        {'kind':'dislike','value':'버섯'},{'kind':'like','value':'치즈'}]
    result=subject.recommend_catalog(db,request,people)
    assert len(result['recommendations'])==4
    preferred=next(c for c in result['recommendations'] if c['catalog_recipe_id']=='15')
    assert preferred['ranking_facts']['disliked_matches']==0
    assert preferred['ranking_facts']['liked_matches']==1
    assert preferred['ranking_facts']['vegetable_ingredient_mentions']==3
    # Soft dislikes still allow otherwise eligible recipes into comparison.
    assert result['eligible_catalog_count']==15


def test_required_ingredients_all_must_match_whole_food_names(fixture):
    db, rows, people, request = fixture
    request['required_ingredients'] = ['두부', '브로콜리']
    rows[-1]['ingredients_text'] = '두부 100g, 브로콜리 50g, 쌀 100g'
    rows[-2]['ingredients_text'] = '두부 100g, 브로콜리소스 50g, 쌀 100g'
    result = subject.recommend_catalog(db, request, people)
    assert [c['catalog_recipe_id'] for c in result['recommendations']] == ['15']
    assert result['recommendations'][0]['required_ingredients_verified'] is True


def test_missing_time_cannot_pass_a_hard_time_request(fixture):
    db, rows, people, request = fixture
    request['cook_time_limit_minutes'] = 20
    assert subject.recommend_catalog(db, request, people)['recommendations'] == []


def test_fiber_uses_nutrition_instead_of_vegetable_name_count(fixture):
    db, rows, people, request = fixture
    people[0]['preferences'] = [{'kind':'nutrition_goal','value':'채소 섭취 확대'}]
    rows[-1]['nutrition']['fiber_g'] = {'amount':8.,'basis_amount':1.,'basis_unit':'serving'}
    result = subject.recommend_catalog(db, request, people)
    assert any(c['catalog_recipe_id']=='15' for c in result['recommendations'])
    assert subject._nutrition(rows[0])['fiber_g'] is None


def test_shared_recipe_taste_reaches_public_candidate_only_through_reviewed_identity(fixture,monkeypatch):
    from app.services import recipe_instructions as links
    db,rows,people,request=fixture
    recipe=db.execute('SELECT name,servings FROM recipes WHERE id=1').fetchone()
    approved={'recipe_id':1,'external_id':'15','release_id':'synthetic-release',
        'expected_recipe_name':recipe['name'],'servings':recipe['servings'],
        'expected_public_name':rows[-1]['name'],'reviewed_at':'2026-12-03',
        'review_evidence':'synthetic only','ingredients_sha256':links.ingredient_fingerprint(db,1)}
    monkeypatch.setattr(links,'_instruction_links',lambda:[approved])
    from collections import defaultdict
    from types import SimpleNamespace
    monkeypatch.setattr(links,'service',lambda:SimpleNamespace(read=lambda *args:SimpleNamespace(item={**rows[-1],'steps':[]})))
    state={'explicit':[],'ratings':{1:1},'meals':defaultdict(lambda:defaultdict(set)),'recent':{1:{1,2}}}
    monkeypatch.setattr(subject,'load_preferences',lambda *_,**__:deepcopy(state))
    result=subject.recommend_catalog(db,request,people)
    chosen=next(c for c in result['recommendations'] if c['catalog_recipe_id']=='15')
    assert chosen['ranking_facts']['learned_preference_score']==2
    assert chosen['ranking_facts']['recent_meals_7d']==2
    assert chosen['ranking_facts']['history_known'] is True
    assert all(c['ranking_facts']['learned_preference_score']==0 for c in result['recommendations'] if c['catalog_recipe_id']!='15')
    approved['ingredients_sha256']='unreviewed change'
    unlinked=subject.recommend_catalog(db,request,people)
    assert all(c['ranking_facts']['learned_preference_score']==0 for c in unlinked['recommendations'])
    assert all(c['ranking_facts']['history_known'] is False for c in unlinked['recommendations'])
