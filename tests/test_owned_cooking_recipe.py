"""Existing owned cooking may resolve approved published MFDS history only."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import lg_kini_cooking as cooking
from app.services.cooking_storage import CONFIRMATION
from app.services.lg_kini_repository import Repository, WEEK_NUTRIENTS, recipe


def public_row():
    return {'id':'R000123','name':'preserved recipe','release_id':'RL000003',
            'external_id':'preserved-external-id','category':'dessert','servings':1,
            'nutrition':{'energy_kcal':136,'basis_amount':1,'basis_unit':'serving'},
            'ingredients':[],'cooking':{},'cooking_steps':['preserved step'],
            'estimated_cook_time_minutes':20,'ingredients_text':'','image_url':None}


class Cursor:
    def __init__(self,rows):self.rows=rows
    def fetchone(self):return self.rows[0] if self.rows else None
    def fetchall(self):return self.rows


def test_repository_query_binds_actual_owned_session_and_published_approved_mfds(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS','short_v1')
    class DB:
        is_postgres=True
        def execute(self,query,args):
            self.query,self.args=query,args
            return Cursor([{'owned_recipe':{**public_row(),'owned_source_code':'mfds_recipe','owned_content_sha256':'b'*64}}])
    db=DB();repo=Repository(db,'H000001')
    value=repo.owned_cooking_recipe('CS000001')
    assert db.args==('H000001','CS000001')
    assert db.query.strip()=='SELECT kini_private.read_owned_cooking_recipe(?,?) AS owned_recipe'
    assert value['id']=='R000123' and value['version']=='published:RL000003:'+'b'*64
    assert value['steps']==['preserved step']
    assert value['nutrition']['energy_kcal']==136


def test_repository_absent_foreign_or_unapproved_join_is_not_replaced(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS','short_v1')
    db=SimpleNamespace(is_postgres=True,execute=lambda *args:Cursor([]))
    assert Repository(db,'H000002').owned_cooking_recipe('CS000001') is None


def test_resolver_rejects_identity_race_instead_of_aliasing_another_recipe():
    repo=SimpleNamespace(owned_cooking_recipe=lambda identifier:{'id':'R000124'})
    assert cooking._owned_recipe(repo,{'id':'CS000001','recipe_ref':{'id':'R000123'}}) is None


def session_repo(*, owned=True, confirmed=False):
    state={}
    ingredients=[{'id':str(uuid4()),'ingredient_id':'ingredient:salt','name':'salt',
                  'quantity_g':None,'quantity':None,'unit':'g'}]
    if confirmed:
        ingredients[0][CONFIRMATION]={'usage':[],'portions':[{'member_id':'M000001','servings':1,
                                  'nutrition':dict.fromkeys(WEEK_NUTRIENTS)}]}
    raw={'id':'CS000001','account_id':'H000001','request_key':str(uuid4()),
         'recipe_ref':{'id':'R000123'},'ingredients':ingredients,'planned_servings':1,
         'recommendation_id':'RC000001','status':'completed' if confirmed else 'active',
         'revision':1}
    class DB:
        def execute(self,query,args):
            if 'SELECT * FROM kini_private.cooking_sessions' in query:
                return Cursor([deepcopy(raw)] if owned else [])
            if 'SELECT id FROM kini_private.meals' in query:return Cursor([])
            if 'SELECT ingredient_id,unit FROM kini_private.inventory_items' in query:return []
            raise AssertionError('unexpected SQL path')
    class Repo:
        account_id='H000001'
        db=DB()
        def recipes(self,**kwargs):return []
        def release(self,*args):return None
        def owned_cooking_recipe(self,identifier):
            state['fallback_calls']=state.get('fallback_calls',0)+1
            return recipe(public_row(),'published:RL000003:'+'b'*64,'mfds_recipe')
        def recommendation(self,identifier):return {'participant_ids':['M000001'],'candidates':[]}
        def ingredients(self,**kwargs):return {}
        def members(self,ids):return [{'id':'M000001','constraints':[],'revision':1}]
    return Repo(),state,raw


def test_session_expands_reference_without_filling_stored_unknown_nutrition(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS','short_v1')
    repo,state,raw=session_repo(confirmed=True);before=deepcopy(raw)
    result=cooking.session(repo,'CS000001')
    assert result['recipe_ref']['source']=='mfds_recipe'
    assert result['recipe_ref']['release_id']=='RL000003'
    assert result['steps']==['preserved step'] and result['instructions_status']=='linked'
    assert result['nutrition_per_serving']==dict.fromkeys(WEEK_NUTRIENTS)
    assert raw==before and state['fallback_calls']==1


def test_foreign_session_stops_before_fallback_lookup(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS','short_v1')
    repo,state,_=session_repo(owned=False)
    with pytest.raises(PermissionError):cooking.session(repo,'CS000001')
    assert state=={}


def test_existing_context_uses_preserved_steps_and_current_profile_version(monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS','short_v1')
    monkeypatch.setattr('app.services.family_meals.known_food_conflict',lambda *args:False)
    repo,_,_=session_repo()
    draft=cooking.session(repo,'CS000001')
    context=cooking.dialogue_context(repo,draft)
    assert context['steps']==['preserved step']
    assert context['source']['source']=='mfds_recipe' and context['blocked_ids']==[]
    assert len(context['version'])==64
    repo.members=lambda ids:[{'id':'M000001','constraints':[{'kind':'excluded_ingredient','value':'salt'}],'revision':2}]
    changed=cooking.dialogue_context(repo,draft)
    assert changed['version']!=context['version']
    assert changed['blocked_ids']==['ingredient:salt']


def test_archived_http_gate_accepts_only_the_exact_approved_owned_fallback(monkeypatch):
    from app.services.historical_references import archived_cooking
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS','short_v1')
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    repo,_,raw=session_repo()
    assert archived_cooking(repo,'CS000001') is None
    repo.owned_cooking_recipe=lambda identifier:None
    assert archived_cooking(repo,'CS000001')['id']==raw['id']
    repo.owned_cooking_recipe=lambda identifier:{'id':'R000124'}
    assert archived_cooking(repo,'CS000001')['id']==raw['id']


def test_recipe_shortlist_does_not_use_existing_cooking_fallback():
    class DB:
        is_postgres=True
        def execute(self,*args):raise AssertionError('no active release means no catalog scan')
    repo=Repository(DB(),'H000001')
    repo.release=lambda:None
    repo.owned_cooking_recipe=lambda identifier:pytest.fail('new recipe listing cannot borrow cooking ownership')
    assert repo.recipes(ids=['R000123'])==[]


def test_definer_boundary_is_readonly_scoped_and_has_no_public_execution():
    from pathlib import Path
    sql=(Path(cooking.__file__).resolve().parents[1]/'db/owned_cooking_recipe.sql').read_text(encoding='utf-8')
    assert 'STABLE SECURITY DEFINER' in sql and 'SET search_path=pg_catalog' in sql
    assert 'OWNER TO postgres' in sql and 'FROM PUBLIC' in sql
    assert "'anon','authenticated'" in sql
    assert "s.account_id=p_account AND s.id=p_session" in sql
    assert "r.id=s.recipe_ref->>'id'" in sql
    assert "l.source_code='mfds_recipe' AND l.status='published' AND g.rights_status='approved'" in sql
    assert "current_setting('kini.account_id',true) IS DISTINCT FROM p_account" in sql
    assert 'active_data_releases' not in sql
    assert "has_function_privilege(role_name" in sql
    assert 'owned_cooking_recipe_effective_execute_forbidden' in sql
    body=sql.split('AS $owned_recipe$',1)[1].split('END $owned_recipe$',1)[0]
    assert not any(word in body.upper() for word in ('INSERT ','UPDATE ','DELETE ','EXECUTE '))
