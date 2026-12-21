"""Authenticated read-only adapter for the transient cooking dialogue reducer."""
from contextlib import closing
import hashlib
import json
import sqlite3

from flask import Blueprint, jsonify, request
from pydantic import ValidationError

from .cooking_dialogue import DialogueRequest, StaleDialogue, advance
from .cooking_dialogue_ai import select_step, understand, explain_step
from .local_identity import authorize, AuthenticationError, AuthorizationError
from .public_catalog import PublicRecordMissing
from .recommendation_repository import open_db, members
from . import recipe_instructions


api = Blueprint('cooking_dialogue', __name__)


def context_for(db, session):
    ingredients = []
    allowed_units = {}
    entries = json.loads(session['ingredients_json'])
    for entry in entries:
        row = db.execute('SELECT id,name,canonical_name,category FROM ingredients WHERE id=?',
                         (entry['ingredient_id'],)).fetchone()
        if not row:
            raise ValueError('Missing ingredient')
        ingredients.append({'ingredient_id': row['id'], 'name': row['name'],
                            'aliases': sorted({row['name'], row['canonical_name']} - {None, ''}),
                            'category': row['category']})
        units = db.execute('SELECT unit FROM inventory_items WHERE household_id=? AND ingredient_id=? AND data_status=?',
                           (session['household_id'], row['id'], 'verified')).fetchall()
        allowed_units[row['id']] = sorted({value['unit'] for value in units if value['unit'] in
            {'개','모','통','봉','팩','장','알','송이','줄기','쪽'}})
    ids = [row[0] for row in db.execute('SELECT member_id FROM meal_session_participants WHERE session_id=?',
                                      (session['meal_session_id'],))]
    people = members(db, session['household_id'], ids)
    if not ids or len(people) != len(ids):
        raise ValueError('Missing participants')
    blocked = []
    for item in ingredients:
        names = set(item['aliases']) | {item['category']}
        for person in people:
            unsupported = any(constraint['kind'] not in {'excluded_ingredient', 'meal_sodium_max_mg'}
                              for constraint in person['constraints'])
            # Count drafts cannot validate sodium without an approved recipe
            # nutrition mapping, so retain that restriction as a blocked edit.
            restricted = any(constraint['kind'] == 'meal_sodium_max_mg' or
                             constraint['kind'] == 'excluded_ingredient' and constraint['value'] in names
                             for constraint in person['constraints'])
            if unsupported or restricted or names.intersection(person['allergies']):
                blocked.append(item['ingredient_id'])
                break
    try:
        linked = recipe_instructions.instructions(db, session['recipe_id'])
    except (PublicRecordMissing, ValueError, KeyError, OSError):
        linked = {'status': 'unavailable', 'steps': []}
    steps = linked.get('steps', [])
    if not isinstance(steps, list) or len(steps) > 1000 or any(
            not isinstance(step, str) or not step.strip() or len(step) > 8000 for step in steps):
        linked = {'status': 'unavailable'}
        steps = []
    if linked.get('status') != 'linked':
        steps = []
    original = [dict(row) for row in db.execute(
        'SELECT ingredient_id,quantity_g FROM recipe_ingredients WHERE recipe_id=? ORDER BY ingredient_id',
        (session['recipe_id'],))]
    servings = db.execute('SELECT servings FROM recipes WHERE id=?', (session['recipe_id'],)).fetchone()
    ratio = session['planned_servings'] / servings[0] if servings and servings[0] else None
    expected = {row['ingredient_id']: row['quantity_g'] * ratio for row in original
                if ratio and row['quantity_g'] is not None}
    actual = {row['ingredient_id']: row['quantity_g'] for row in entries}
    changed = expected.keys() != actual.keys() or any(
        actual[key] is None or abs(actual[key] - value) > 1e-6 for key, value in expected.items())
    source = {key: linked[key] for key in ('source', 'external_id', 'release_id') if key in linked}
    context = {'session_id': session['id'], 'ingredients': ingredients, 'blocked_ids': blocked,
               'allowed_units': allowed_units,
               'steps': steps, 'source': source, 'instructions_status': linked['status'],
               'recipe_changed': changed}
    context['version'] = hashlib.sha256(json.dumps(
        {'context': context, 'entries': entries, 'recipe_id': session['recipe_id'],
         'planned_servings': session['planned_servings']}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    context['base_ingredients'] = [{**item, 'quantity_g': actual[item['ingredient_id']]}
                                   for item in ingredients]
    context['planned_servings'] = session['planned_servings']
    return context


@api.after_request
def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


@api.post('/api/cooking-sessions/<int:session_id>/dialogue')
def dialogue(session_id):
    scheme, _, token = request.headers.get('Authorization', '').partition(' ')
    if scheme.lower() != 'bearer' or not token.strip():
        return jsonify({'error': '가구 로그인이 필요합니다.'}), 401
    try:
        obj = DialogueRequest.model_validate(request.get_json(silent=True))
        with closing(open_db()) as db:
            identity = authorize(db, token.strip())
            session = db.execute('SELECT * FROM cooking_sessions WHERE id=?', (session_id,)).fetchone()
            if not session or session['household_id'] != identity['household_id']:
                return jsonify({'error': '해당 조리 세션에 접근할 수 없습니다.'}), 403
            if session['status'] != 'active':
                return jsonify({'error': '이미 완료된 조리입니다.', 'code': 'cooking_not_active'}), 409
            context = context_for(db, session)
        return jsonify(advance(context, obj, select_step=select_step, interpret=understand, explain_step=explain_step))
    except AuthenticationError:
        return jsonify({'error': '가구 로그인이 필요합니다.'}), 401
    except AuthorizationError:
        return jsonify({'error': '해당 가구에 접근할 수 없습니다.'}), 403
    except StaleDialogue as error:
        return jsonify({'error': str(error), 'code': 'dialogue_context_changed'}), 409
    except (ValidationError, ValueError, TypeError, KeyError, sqlite3.IntegrityError):
        return jsonify({'error': '대화 요청과 조리 문맥을 확인해 주세요.', 'code': 'invalid_dialogue_request'}), 400
