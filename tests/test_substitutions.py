"""Synthetic fixtures, not claims that production food mappings are reviewed."""
import json
from pathlib import Path

from flask import Flask
import pytest

from app.services import substitutions
from app.services.recommendation_repository import open_db


@pytest.fixture
def setup(monkeypatch, tmp_path):
    # Isolate reviewed ratios and atomic apply; corpus admission is tested
    # against actual index logic in test_recipe_combinations.py.
    from app.services import recipe_combinations
    class AdmittedFixture:
        def __init__(self,*args): pass
        def check(self,*args,**kwargs): return {'supported':True,'other_recipe_count':3,'references':[]}
    monkeypatch.setattr(recipe_combinations,'CombinationIndex',AdmittedFixture)
    monkeypatch.setenv('KINI_DB_PATH', str(tmp_path / 'synthetic.sqlite3'))
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE', 'legacy')
    registry = tmp_path / 'pairs.json'
    registry.write_text(json.dumps({'schema_version': 'reviewed-substitutions-v1', 'pairs': [{
        'source_ingredient_id': 4, 'target_ingredient_id': 2, 'grams_ratio': 1.0,
        'recipe_id': 2, 'culinary_role': 'synthetic protein component',
        'evidence_url': 'https://www.usda.gov/synthetic-fixture', 'reviewed_at': '2026-12-01'}]}), encoding='utf-8')
    monkeypatch.setattr(substitutions, 'REGISTRY', registry)
    import app.services.recommendation_api as api
    app = Flask(__name__)
    app.register_blueprint(api.api)
    client = app.test_client()
    request = {'household_id': 1, 'participant_ids': [3], 'meal_type': 'dinner'}
    result = client.post('/api/recommendations', json=request).json
    meal = client.post('/api/meal-sessions', json=request).json
    cooking = client.post('/api/cooking-sessions', json={'meal_session_id': meal['session_id'],
        'recommendation_request_id': result['request_id'], 'recipe_id': 2})
    assert cooking.status_code == 201
    with open_db() as db, db:
        db.execute("UPDATE ingredients SET source_type='verified_product' WHERE id=2")
        # Equivalent facts stored per 200g, to catch accidental per-100g assumptions.
        db.execute("UPDATE ingredient_nutrition SET source_type='verified_product', basis_amount_g=200, energy_kcal=330, protein_g=62, carbohydrate_g=0, fat_g=7.2, sodium_mg=148 WHERE ingredient_id=2")
    return app, client, cooking.json, registry


def query(client, session, goal='higher_protein'):
    return client.post(f"/api/cooking-sessions/{session['id']}/substitutions",
        json={'source_ingredient_id': 4, 'goal': goal})


def selection(result, **changes):
    return dict(source_ingredient_id=4, target_ingredient_id=2, goal='higher_protein',
        snapshot=result['snapshot'], confirmed=True, **changes)


def test_goal_uses_actual_portion_and_normalizes_basis_without_writing(setup):
    _, client, session, _ = setup
    result = query(client, session)
    assert result.status_code == 200
    candidate = result.json['candidates'][0]
    assert candidate['nutrition_per_100g']['protein_g'] == 31
    assert candidate['nutrition_change_per_serving']['protein_g'] > 0
    assert candidate['sugar_g'] is None
    assert client.get(f"/api/cooking-sessions/{session['id']}").json['ingredients'] == session['ingredients']
    assert query(client, session, 'lower_sodium').json['candidates'] == []


def test_confirmed_apply_recalculates_and_rejects_stale_retry(setup):
    _, client, session, _ = setup
    result = query(client, session).json
    url = f"/api/cooking-sessions/{session['id']}/substitutions/apply"
    assert client.post(url, json={**selection(result), 'confirmed': False}).status_code == 400
    response = client.post(url, json=selection(result))
    assert response.status_code == 200
    changed = response.json
    assert 4 not in {i['ingredient_id'] for i in changed['ingredients']}
    assert next(i for i in changed['ingredients'] if i['ingredient_id'] == 5) == next(i for i in session['ingredients'] if i['ingredient_id'] == 5)
    assert changed['nutrition_per_serving'] == result['candidates'][0]['nutrition_per_serving']
    assert client.post(url, json=selection(result)).status_code == 400
    assert client.get(f"/api/cooking-sessions/{session['id']}").json['ingredients'] == changed['ingredients']


@pytest.mark.parametrize('mutation', [
    "INSERT INTO member_allergies VALUES (3,'닭고기')",
    "INSERT INTO member_health_constraints VALUES (3,'excluded_ingredient','닭고기')",
    "INSERT INTO member_health_constraints VALUES (3,'meal_sodium_max_mg','20')",
    "UPDATE ingredient_nutrition SET protein_g=NULL WHERE ingredient_id=2",
    "UPDATE ingredients SET source_type='unknown' WHERE id=2",
    "UPDATE ingredients SET source_type='demo' WHERE id=2",
])
def test_revalidation_rejects_changed_allergy_diet_and_nutrition(setup, mutation):
    _, client, session, _ = setup
    result = query(client, session).json
    assert result['candidates']
    with open_db() as db, db:
        db.execute(mutation)
    response = client.post(f"/api/cooking-sessions/{session['id']}/substitutions/apply", json=selection(result))
    assert response.status_code == 400
    with open_db() as db:
        assert json.loads(db.execute('SELECT ingredients_json FROM cooking_sessions WHERE id=?', (session['id'],)).fetchone()[0]) == session['ingredients']


def test_no_reviewed_pairs_and_tampered_request_never_create_alternatives(setup):
    _, client, session, registry = setup
    registry.write_text('{"schema_version":"reviewed-substitutions-v1","pairs":[]}', encoding='utf-8')
    result = query(client, session).json
    assert result['status'] == 'no_verified_substitution' and not result['candidates']
    url = f"/api/cooking-sessions/{session['id']}/substitutions"
    assert client.post(url, json={'source_ingredient_id': 4, 'question': 'private text'}).status_code == 400
    assert client.post(url, json={'source_ingredient_id': True}).status_code == 400


def test_langchain_failure_never_returns_rule_order_as_ai_success(setup, monkeypatch):
    app, client, session, _ = setup
    monkeypatch.setenv('KINI_RECOMMENDATION_PIPELINE', 'langchain')
    class Denied:
        def inspect(self, payload): return False
    class Ranker:
        def rank_substitutions(self, payload): pytest.fail('must not transmit')
    app.config.update(B_RANKING_INSPECTOR=Denied(), B_RANKING_CLIENT=Ranker())
    response = query(client, session)
    assert response.status_code == 503 and response.json['candidates'] == []


def test_evidence_cannot_query_arbitrary_text_or_unlinked_food(setup):
    _, client, session, _ = setup
    response = client.post(f"/api/cooking-sessions/{session['id']}/substitutions/evidence",
        json={'source_ingredient_id': 4, 'target_ingredient_id': 2})
    assert response.status_code == 503 and not response.json['sources']


def test_registry_is_empty_until_real_data_review():
    registry = Path(__file__).resolve().parents[1] / 'app/config/ingredient_substitutions.json'
    assert json.loads(registry.read_text(encoding='utf-8'))['pairs'] == []
