"""Exercise only the pre-existing, explicitly synthetic deployment household.

Run on the server; credentials and bearer tokens never leave the process.
Creates a synthetic meal and evaluations, and confirms/rejects Vision events.
No direct DB writes, failure injection, external AI requests, or deletions.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

import requests


def smoke(url):
    credential = json.loads(Path('/etc/kini-b/step2-demo.json').read_text())
    assert credential.get('synthetic') is True
    http = requests.Session()
    http.trust_env = False

    def call(method, path, body=None, expected=(200,)):
        response = http.request(method, url + path, json=body, timeout=35 if path == '/health/ready' else 20)
        assert response.status_code in expected, (method, path.split('?')[0], response.status_code)
        return response.json()

    ready = call('GET', '/health/ready')
    assert ready['ai_mode'] == 'rules-only' and ready['storage'] == 'postgres'
    auth = call('POST', '/api/auth/login', {k: credential[k] for k in ('login_name', 'password', 'household_id')})
    token = auth['access_token']
    # Cookie restoration is tested before the explicit Bearer is added.
    restored = call('GET', '/api/auth/session')
    assert restored['access_token'] == token
    http.headers['Authorization'] = 'Bearer ' + token
    family = call('GET', f"/api/households/{credential['household_id']}")
    assert family['name'] == '[시연] 합성 가구'
    assert family['activity_level_supported']
    inventory = call('GET', '/api/data/inventory')
    assert inventory['items'] and all(row['category'] for row in inventory['items'])
    for ingredient_id in sorted({row['ingredient_id'] for row in inventory['items']}):
        facts = call('GET', f'/api/nutrition?ingredient_id={ingredient_id}')
        assert facts['source'] == 'catalog_published' and facts['serving_size'] == '100 g'
    page = call('GET', '/api/data/catalog/recipes')
    assert page['items']
    recipe = call('GET', '/api/data/catalog/recipes/' + page['items'][0]['external_id'])
    assert recipe['item']['steps']

    request = dict(household_id=credential['household_id'], participant_ids=credential['participant_ids'],
                   meal_type='dinner', purchase_allowed=False)
    rec = call('POST', '/api/recommendations', request, (201,))
    assert rec['ai_status'] == 'disabled' and rec['recommendations']
    meal = call('POST', '/api/meal-sessions', request, (201,))
    cooking = call('POST', '/api/cooking-sessions', dict(meal_session_id=meal['session_id'],
        recommendation_request_id=rec['request_id'], recipe_id=rec['recommendations'][0]['recipe_id']), (201,))
    ids = []
    before = call('GET', '/api/data/inventory')
    for item in cooking['ingredients']:
        lot = next(row for row in before['items'] if row['ingredient_id'] == item['ingredient_id']
                   and row['quantity_g'] >= item['quantity_g'])
        event = call('POST', '/api/data/inventory/events', dict(source='manual', action='stock_out',
            client_event_id=str(uuid4()), detected_label=lot['name']))
        confirmation = dict(ingredient_id=lot['ingredient_id'], inventory_item_id=lot['id'], quantity_g=item['quantity_g'])
        path = f"/api/data/inventory/events/{event['event_id']}/confirm"
        assert call('POST', path, confirmation) == call('POST', path, confirmation)
        ids.append(event['event_id'])
    after = call('GET', '/api/data/inventory')
    for item in cooking['ingredients']:
        total = lambda snapshot: sum(row['quantity_g'] for row in snapshot['items'] if row['ingredient_id'] == item['ingredient_id'])
        assert round(total(before) - total(after), 6) == item['quantity_g']
    done = call('POST', f"/api/cooking-sessions/{cooking['id']}/complete", dict(confirmed=True,
        eaten_at=datetime.now(timezone.utc).isoformat(),
        items=[dict(member_id=credential['participant_ids'][0], servings=.5)], inventory_event_ids=ids), (201,))
    receipt = call('GET', f"/api/cooking-sessions/{cooking['id']}")
    assert receipt['meal_record_id'] == done['record_id'] and receipt['status'] == 'completed'
    assert call('GET', '/api/data/inventory') == after
    detail = call('GET', f"/api/meal-records/{done['record_id']}")
    assert detail['items'][0]['servings'] == .5
    feedback_path = f"/api/meal-records/{done['record_id']}/feedback"
    for taste in ('okay', 'good'):
        feedback = dict(taste=taste, salt='balanced', difficulty='normal')
        assert call('POST', feedback_path, feedback)['feedback'] == feedback
        assert call('GET', feedback_path)['feedback'] == feedback
    assert call('GET', '/api/reports/nutrition?period=today')['meal_record_count'] >= 1

    # A synthetic Vision stock-in plus balancing stock-out leaves stock unchanged.
    lot = after['items'][0]
    for action in ('stock_in', 'stock_out'):
        event = call('POST', '/api/data/inventory/events', dict(source='yolo', action=action,
            client_event_id=str(uuid4()), detected_label=lot['name'], confidence=.9))
        pending = call('GET', '/api/data/inventory')['pending_events']
        assert any(row['event_id'] == event['event_id'] for row in pending)
        payload = dict(ingredient_id=lot['ingredient_id'], quantity_g=1)
        if action == 'stock_out':
            payload['inventory_item_id'] = vision_lot
        path = f"/api/data/inventory/events/{event['event_id']}/confirm"
        applied = call('POST', path, payload)
        assert applied == call('POST', path, payload)
        if action == 'stock_in':
            vision_lot = applied['inventory_item_id']
    event = call('POST', '/api/data/inventory/events', dict(source='yolo', action='stock_in',
        client_event_id=str(uuid4()), detected_label='synthetic-rejection'))
    path = f"/api/data/inventory/events/{event['event_id']}/reject"
    assert call('POST', path, {})['status'] == 'rejected'
    assert call('POST', path, {})['status'] == 'rejected'
    final = call('GET', '/api/data/inventory')
    for ingredient_id in {row['ingredient_id'] for row in after['items']}:
        total = lambda snapshot: sum(row['quantity_g'] for row in snapshot['items'] if row['ingredient_id'] == ingredient_id)
        assert total(final) == total(after)
    call('POST', '/api/auth/logout', {})
    call('GET', '/api/data/inventory', expected=(401,))
    return dict(status='passed', official_nutrition=True, categories=True, public_recipe_steps=True,
                cookie_restore_logout=True, confirmed_outflows_deduct_once=True,
                cooking_completion_does_not_deduct_again=True, saved_meal_reloaded=True,
                account_feedback_saved_and_edited=True, vision_confirm_reject=True,
                real_phone_tested=False, model_calls=0, record_id=done['record_id'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:5101')
    args = parser.parse_args()
    try:
        print(json.dumps(smoke(args.url)))
    except Exception as error:
        import traceback
        frame = traceback.extract_tb(error.__traceback__)[-1]
        print(json.dumps(dict(status='failed', error_type=type(error).__name__, line=frame.lineno)))
        raise SystemExit(1)
