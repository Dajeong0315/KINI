"""Catalog removal preserves old records and never re-enables cooking."""
import json
from uuid import uuid4
import pytest
from app.services.lg_kini_repository import Repository
from app.services.historical_references import archived_cooking, permits_replay
from test_lg_kini_contract import db, http, ACCOUNT, OTHER


@pytest.fixture(params=['10000recipe:removed', 'R000001'])
def archived(db, monkeypatch, request):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', 'compact_v2')
    identifier = str(uuid4())
    db.execute("INSERT INTO kini_private.cooking_sessions(id,account_id,recipe_ref,menu_name,planned_servings,ingredients) VALUES(?,?,?,?,?,?)",
               (identifier, ACCOUNT, json.dumps({'id':request.param}), 'Historical menu', 2,
                json.dumps([{'ingredient_id':'ingredient:bean','name':'Historical material','quantity_g':10}])))
    return identifier


def test_archived_lookup_is_scoped_and_external_reviews_are_separate(db, archived):
    assert archived_cooking(Repository(db,ACCOUNT),archived)['menu_name']=='Historical menu'
    with pytest.raises(PermissionError):
        archived_cooking(Repository(db,OTHER),archived)
    db.execute('UPDATE kini_private.cooking_sessions SET recipe_ref=? WHERE id=?',
               (json.dumps({'id':'reviewed-external:verified'}),archived))
    assert archived_cooking(Repository(db,ACCOUNT),archived) is None


@pytest.mark.parametrize('value', ['R1', 'R000001suffix', 'r000001', 'reviewed-external:verified'])
def test_R_namespace_does_not_claim_unrelated_external_identifiers(db, archived, value, monkeypatch):
    db.execute('UPDATE kini_private.cooking_sessions SET recipe_ref=? WHERE id=?',
               (json.dumps({'id':value}), archived))
    repo=Repository(db,ACCOUNT)
    monkeypatch.setattr(repo,'recipes',lambda **kwargs: pytest.fail('Unrelated external namespace queried as catalog'))
    assert archived_cooking(repo,archived) is None


def test_current_R_recipe_must_exist_in_catalog(db, archived, monkeypatch):
    db.execute('UPDATE kini_private.cooking_sessions SET recipe_ref=? WHERE id=?',
               (json.dumps({'id':'R000001'}), archived))
    repo=Repository(db,ACCOUNT);seen=[]
    monkeypatch.setattr(repo,'recipes',lambda **kwargs: seen.append(kwargs['ids']) or [{'id':'R000001'}])
    assert archived_cooking(repo,archived) is None
    assert seen==[['R000001']]


@pytest.mark.parametrize('endpoint', ['ingredients','complete','dialogue','substitutions',
                                     'substitutions/apply','substitutions/evidence','review','eat'])
def test_archived_mutations_stop_before_handlers(db, http, archived, endpoint):
    client, headers=http
    response=client.post('/api/cooking-sessions/'+archived+'/'+endpoint,json={},headers=headers)
    assert response.status_code==409
    assert response.json['code']=='historical_recipe_unavailable'
    assert db.execute('SELECT count(*) FROM kini_private.inventory_events').fetchone()[0]==0
    assert db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',(archived,)).fetchone()[0]==json.dumps([{'ingredient_id':'ingredient:bean','name':'Historical material','quantity_g':10}])


def test_archived_get_preserves_snapshot_and_marks_unavailable(db,http,archived):
    from app.services.lg_kini_cooking import session
    session(Repository(db,ACCOUNT),archived)
    client, headers=http
    response=client.get('/api/cooking-sessions/'+archived,headers=headers)
    assert response.status_code==200
    assert response.json['catalog_reference_status']=='archived_unavailable'
    assert response.json['ingredients'][0]['name']=='Historical material'
    assert response.json['ingredients'][0]['quantity_g']==10


def test_only_existing_confirmation_keys_reach_exact_replay_verifier():
    from app.services.lg_kini_cooking_review import KEY
    key=str(uuid4()); meal_key=str(uuid4())
    row={'status':'completed','ingredients':[{'name':'Prior','quantity_g':10,KEY:{'request_key':key,'meal_request_key':meal_key}}]}
    assert permits_replay(row,'cooking_review_save',{'request_id':key})
    assert permits_replay(row,'cooking_review_eat',{'request_id':meal_key})
    assert permits_replay(row,'cooking_complete',{})
    assert not permits_replay(row,'cooking_review_save',{'request_id':str(uuid4())})
    assert not permits_replay({**row,'status':'active'},'cooking_review_eat',{'request_id':meal_key})
    assert not permits_replay(row,'apply_substitution',{})
