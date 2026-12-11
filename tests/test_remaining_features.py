from contextlib import closing
from datetime import date
from uuid import uuid4

import pytest

from test_b_runtime import store, login, payload
from app.b_runtime import internal_app
from app.services.recommendation_repository import open_db
from app.services import inventory_events, meal_reporting
from app.services.purchase_suggestions import suggestions


@pytest.mark.parametrize(('location', 'eligible'), [
    ('refrigerator', True), ('freezer', True), ('ambient', False), (None, False),
])
def test_purchase_uses_confirmed_outflow_once_and_sums_all_lots(store, location, eligible):
    client = internal_app('synthetic-fake').test_client()
    headers = login(client)
    token = headers['Authorization'][7:]
    with closing(open_db()) as db:
        lot = db.execute('SELECT id,ingredient_id,quantity_g FROM inventory_items WHERE household_id=1 AND quantity_g>0 ORDER BY id').fetchone()
        with db:
            db.execute('UPDATE inventory_items SET storage_location=? WHERE id=?', (location, lot['id']))
        event = inventory_events.ingest(db, token, dict(client_event_id=str(uuid4()), source='manual', action='stock_out', detected_label='synthetic'))
        confirmation = dict(ingredient_id=lot['ingredient_id'], inventory_item_id=lot['id'], quantity_g=lot['quantity_g'])
        inventory_events.confirm(db, token, event['event_id'], confirmation)
        inventory_events.confirm(db, token, event['event_id'], confirmation)
        own = suggestions(db, 1)['items']
        items = [row for row in own if row['ingredient_id'] == lot['ingredient_id']]
        assert bool(items) == eligible
        if items:
            assert items[0]['use_count'] == 1 and items[0]['suggested_purchase_quantity_g'] is None
        assert suggestions(db, 2)['items'] == []
        incoming = inventory_events.ingest(db, token, dict(client_event_id=str(uuid4()), source='manual', action='stock_in', detected_label='synthetic'))
        inventory_events.confirm(db, token, incoming['event_id'], dict(ingredient_id=lot['ingredient_id'], quantity_g=1))
        assert not any(row['ingredient_id'] == lot['ingredient_id'] for row in suggestions(db, 1)['items'])
    assert client.get('/api/purchase-suggestions').status_code == 401
    assert client.get('/api/purchase-suggestions?days=7', headers=headers).status_code == 400


def test_daily_needs_do_not_diagnose_or_fill_missing_records(store):
    with closing(open_db()) as db:
        empty = meal_reporting.daily_needs(db, 1, date(2030, 1, 1), member_id=1)['members'][0]
        assert empty['nutrients']['protein_g']['remaining'] is None
        assert empty['recording_completeness'] == 'unconfirmed'
        with db:
            session = db.execute("INSERT INTO meal_sessions(household_id,meal_type) VALUES (1,'dinner')").lastrowid
            record = db.execute("INSERT INTO meal_records(session_id,recipe_id,eaten_at) VALUES (?,1,'2030-01-01T18:00:00+09:00')", (session,)).lastrowid
            item = db.execute('INSERT INTO meal_record_items(record_id,member_id,servings) VALUES (?,1,1)', (record,)).lastrowid
            db.executemany('INSERT INTO nutrition_intakes VALUES (?,?,?)', [(item, n, v) for n, v in dict(energy_kcal=500, protein_g=20, carbohydrate_g=40, fat_g=10, sodium_mg=500).items()])
        facts = meal_reporting.daily_needs(db, 1, date(2030, 1, 1), member_id=1)
        nutrients = facts['members'][0]['nutrients']
        assert facts['diagnosis'] is False
        assert nutrients['protein_g']['remaining'] == 40
        assert nutrients['sodium_mg']['kind'] == 'management_budget'
        assert nutrients['carbohydrate_g']['status'] == 'recorded'
        assert nutrients['carbohydrate_g']['target_source'] == 'kini_amdr_planning'
        assert nutrients['carbohydrate_g']['remaining'] is None
        assert nutrients['carbohydrate_g']['remaining_range'] == {'min': 185, 'max': 252.5}
        with db:
            db.execute("DELETE FROM nutrition_intakes WHERE nutrient='protein_g'")
        missing = meal_reporting.daily_needs(db, 1, date(2030, 1, 1), member_id=1)['members'][0]['nutrients']['protein_g']
        assert missing['remaining'] is None and missing['status'] == 'unavailable'


def test_questions_and_needs_enforce_household_scope(store):
    client = internal_app('synthetic-fake').test_client()
    headers = login(client)
    assert client.post('/api/chat', json={'question': '재고 목록'}).status_code == 401
    stock = client.post('/api/chat', headers=headers, json={'question': '재고 목록'})
    assert stock.status_code == 200 and stock.json['answer_source'] == 'household_inventory'
    assert stock.json['selected_items']
    scoped = client.post('/api/inventory/questions', headers=headers, json={'question': '재고 목록'})
    assert scoped.status_code == 200 and scoped.json['answer_source'] == 'household_inventory'
    from app.main import app
    local = app.test_client()
    assert local.post('/api/inventory/questions', json={'question': '재고 목록'}).status_code == 401
    assert local.post('/api/inventory/questions', headers=headers, json={'question': '재고 목록'}).json['answer_source'] == 'household_inventory'
    assert client.post('/api/chat', headers=headers, json={'question': 'x' * 501}).status_code == 400
    safety = client.post('/api/chat', headers=headers, json={'question': '먹어도 안전해?'})
    assert safety.json['answer_source'] == 'local_guidance' and safety.json['model'] is None
    assert client.get('/api/reports/nutrition/needs?period=today&household_id=2', headers=headers).status_code == 403
    assert client.get('/api/reports/nutrition/needs?period=week', headers=headers).status_code == 400
    result = client.get('/api/reports/nutrition/needs?period=today', headers=headers)
    assert result.status_code == 200 and result.json['basis'] == 'recorded_intake_only'
    rec = client.post('/api/recommendations', headers=headers, json=payload()).json
    meal = client.post('/api/meal-sessions', headers=headers, json=payload()).json
    cook = client.post('/api/cooking-sessions', headers=headers, json=dict(meal_session_id=meal['session_id'], recommendation_request_id=rec['request_id'], recipe_id=rec['recommendations'][0]['recipe_id'])).json
    path = f"/api/cooking-sessions/{cook['id']}/questions"
    other = login(client, 'synthetic-b-other', 2)
    assert client.post(path, headers=other, json={'question': '짜요'}).status_code == 403
    assert client.post(path, headers=headers, json={'question': '짜요'}).status_code == 200


def test_recipe_instructions_require_review_and_unchanged_ingredients(store, tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from app.services import recipe_instructions as module
    link_file = tmp_path / 'links.json'
    monkeypatch.setattr(module, 'LINKS', link_file)
    with closing(open_db()) as db:
        recipe = db.execute('SELECT id,name,servings FROM recipes ORDER BY id LIMIT 1').fetchone()
        link_file.write_text('{"version":1,"links":[]}', encoding='utf-8')
        assert module.instructions(db, recipe['id'])['status'] == 'unlinked'
        assert module.linked_recipe_id(db, 'synthetic-recipe') is None
        link = dict(recipe_id=recipe['id'], expected_recipe_name=recipe['name'], servings=recipe['servings'],
                    ingredients_sha256=module.ingredient_fingerprint(db, recipe['id']),
                    reviewed_at='2030-01-01', review_evidence='synthetic review', external_id='synthetic-recipe',
                    release_id='synthetic-release', expected_public_name='synthetic source')
        link_file.write_text(json.dumps({'version': 1, 'links': [link]}), encoding='utf-8')
        class Catalog:
            def read(self, _db, source, kind, external_id):
                assert (source, kind, external_id) == ('mfds_recipe', 'recipe', 'synthetic-recipe')
                return SimpleNamespace(item=dict(external_id=external_id, release_id='synthetic-release', name='synthetic source', steps=['synthetic instruction']))
        monkeypatch.setattr(module, 'service', Catalog)
        assert module.instructions(db, recipe['id'])['steps'] == ['synthetic instruction']
        assert module.linked_recipe_id(db, 'synthetic-recipe') == recipe['id']
        with db:
            db.execute('UPDATE recipe_ingredients SET quantity_g=quantity_g+1 WHERE recipe_id=?', (recipe['id'],))
        assert module.instructions(db, recipe['id'])['status'] == 'unlinked'
        assert module.linked_recipe_id(db, 'synthetic-recipe') is None
