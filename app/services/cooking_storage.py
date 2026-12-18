"""Storage boundary for compact cooking rows, without changing cooking policy.

Runtime calculations keep quantity_g and the existing plan/review objects.
Only compact_v2 persists five material keys and line references in review.
"""
from copy import deepcopy
import json
import math
import os
import re
from uuid import NAMESPACE_URL, uuid5
from .private_nonces import runtime_key, server_key

PLAN = '_pre_cooking_plan'
CONFIRMATION = '_confirmed_cooking_review'
UNMEASURED = '_unmeasured_recipe_ingredients'
WRAPPERS = {PLAN, CONFIRMATION, UNMEASURED}
MATERIAL_KEYS = {'id', 'ingredient_id', 'name', 'grams', 'input'}


def compact_storage():
    return os.getenv('KINI_PRIVATE_STORAGE_VERSION') == 'compact_v2'


def short_line_storage():
    return compact_storage() and os.getenv('KINI_COOKING_LINE_IDS') == 'short_v1'


def _object(value, kind=dict):
    if isinstance(value, str):
        value = json.loads(value)
    return deepcopy(value) if isinstance(value, kind) else kind()


def _grams(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError('조리 중량 형식을 확인해 주세요.')
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError('조리 중량을 확인해 주세요.')
    return value if isinstance(value, (int, float)) else number


def _line_id(session_id, marker):
    return str(uuid5(NAMESPACE_URL, 'kini:cooking:' + str(session_id) + ':' + marker))


def _line_keys(state):
    keys = state.get('line_keys', {})
    if not isinstance(keys, dict) or any(
            not re.fullmatch(r'L[0-9]{3,}', key) or int(key[1:]) < 1
            or not isinstance(value, str) or not value for key, value in keys.items()):
        raise ValueError('조리 재료 행의 저장 연결을 확인해 주세요.')
    keys = {key: runtime_key(value) for key, value in keys.items()}
    if len(set(keys.values())) != len(keys):
        raise ValueError('조리 재료 행의 요청 연결이 중복되어 있습니다.')
    return deepcopy(keys)


def decode_ingredients(ingredients, review=None):
    """Expand line references once; never mutate stored rows or fill unknown grams."""
    materials = _object(ingredients, list)
    state = _object(review)
    if not any('grams' in line or 'input' in line for line in materials):
        return materials
    sources = _object(state.get('line_sources'))
    wire_keys = _line_keys(state)
    by_id = {}
    ordinary, unmeasured = [], []
    unmeasured_ids = set(state.get('unmeasured_lines', []))
    for line in materials:
        identifier = line.get('id')
        if not identifier or identifier in by_id:
            raise ValueError('조리 재료 행 연결을 확인해 주세요.')
        if wire_keys and re.fullmatch(r'L[0-9]{3,}', identifier) and identifier not in wire_keys:
            raise ValueError('조리 재료 행의 원래 요청 연결이 없습니다.')
        grams = _grams(line.get('grams'))
        source = _object(sources.get(identifier))
        review_only = source.pop('review_only', False)
        entered = line.get('input')
        if entered is not None and (not isinstance(entered, dict) or set(entered) != {'quantity', 'unit'}):
            raise ValueError('조리 입력 단위를 확인해 주세요.')
        value = {**source, 'id': wire_keys.get(identifier, identifier), 'ingredient_id': line.get('ingredient_id'),
                 'name': line.get('name'), 'quantity_g': grams,
                 'quantity': entered['quantity'] if entered is not None else grams,
                 'unit': entered['unit'] if entered is not None else 'g'}
        by_id[identifier] = value
        if not review_only:
            (unmeasured if identifier in unmeasured_ids else ordinary).append(value)

    def expand(reference):
        if not isinstance(reference, dict) or reference.get('line_id') not in by_id:
            raise ValueError('확정한 조리 재료 연결을 확인해 주세요.')
        if {'id', 'ingredient_id', 'name', 'quantity_g'} & reference.keys():
            raise ValueError('확정 재료의 원본 연결을 확인해 주세요.')
        line = by_id[reference['line_id']]
        result = {'ingredient_id': line['ingredient_id'], 'name': line['name'],
                  'quantity_g': _grams(reference['grams']) if 'grams' in reference else line['quantity_g']}
        result.update({k: deepcopy(v) for k, v in reference.items() if k not in {'line_id', 'grams'}})
        return result

    confirmation = _object(state.get('confirmation'))
    if confirmation:
        for key in ('request_key', 'meal_request_key'):
            if key in confirmation:
                confirmation[key] = runtime_key(confirmation[key])
        confirmation['usage'] = [expand(line) for line in confirmation.get('usage', [])]
        for portion in confirmation.get('portions', []):
            portion['ingredients'] = [expand(line) for line in portion.get('ingredients', [])]
    if not ordinary and unmeasured:
        # A malformed/legacy all-unknown row stays unknown; no synthetic numeric line.
        ordinary, unmeasured = unmeasured, []
    if ordinary:
        if state.get('plan'):
            ordinary[0][PLAN] = deepcopy(state['plan'])
        if confirmation:
            ordinary[0][CONFIRMATION] = confirmation
        if unmeasured:
            ordinary[0][UNMEASURED] = unmeasured
    elif state.get('plan') or confirmation:
        raise ValueError('확정 조리의 재료 목록을 확인해 주세요.')
    return ordinary


def decode_row(row):
    result = dict(row)
    result['ingredients'] = decode_ingredients(result.get('ingredients'), result.pop('review', None))
    return result


def encode_ingredients(ingredients, *, session_id=None, previous_ingredients=None,
                       previous_review=None, short_ids=None):
    """Keep planned lines separate from additional confirmed-only materials."""
    business = _object(ingredients, list)
    state, materials, sources, unmeasured_ids = {}, [], {}, []
    short_ids = short_line_storage() if short_ids is None else short_ids
    previous = _object(previous_review)
    line_keys = _line_keys(previous) if short_ids else {}
    if short_ids:
        for line in _object(previous_ingredients, list):
            key = str(line.get('id') or '')
            if re.fullmatch(r'L[0-9]{3,}', key) and key not in line_keys:
                raise ValueError('조리 재료 행의 원래 요청 연결이 없습니다.')
            if not re.fullmatch(r'L[0-9]{3,}', key) and key and key not in line_keys.values():
                number = max((int(k[1:]) for k in line_keys), default=0) + 1
                line_keys[f'L{number:03d}'] = key
    wire_to_short = {value: key for key, value in line_keys.items()}
    planned = []
    for line in business:
        for old_key, new_key in ((PLAN, 'plan'), (CONFIRMATION, 'confirmation')):
            if isinstance(line.get(old_key), dict):
                if new_key in state and state[new_key] != line[old_key]:
                    raise ValueError('조리 확인 정보가 중복되어 있습니다.')
                state[new_key] = deepcopy(line[old_key])
        planned.append((line, False))
        planned.extend((extra, True) for extra in _object(line.get(UNMEASURED), list))
    by_id = {}
    by_food = {}

    def material(line, marker, *, unmeasured=False, review_only=False):
        wire_id = str(line.get('id') or _line_id(session_id, marker))
        identifier = wire_id
        if short_ids:
            identifier = wire_to_short.get(wire_id)
            if identifier is None:
                number = max((int(k[1:]) for k in line_keys), default=0) + 1
                identifier = f'L{number:03d}'
                line_keys[identifier] = wire_id
                wire_to_short[wire_id] = identifier
        if identifier in by_id:
            raise ValueError('조리 재료 행 ID가 중복되어 있습니다.')
        grams = _grams(line.get('quantity_g', line.get('grams')))
        entered = None
        if 'quantity' in line or 'unit' in line:
            quantity, unit = line.get('quantity'), line.get('unit')
            if not (unit == 'g' and quantity == grams):
                entered = {'quantity': quantity, 'unit': unit}
        value = {'id': identifier, 'ingredient_id': line.get('ingredient_id'),
                 'name': line.get('name'), 'grams': grams, 'input': entered}
        if not isinstance(value['name'], str) or not value['name']:
            raise ValueError('조리 재료 이름을 확인해 주세요.')
        extra = {k: deepcopy(v) for k, v in line.items()
                 if k not in MATERIAL_KEYS | WRAPPERS | {'quantity', 'unit', 'quantity_g'}}
        if review_only:
            extra['review_only'] = True
        if extra:
            sources[identifier] = extra
        materials.append(value)
        by_id[identifier] = value
        by_food.setdefault((value['ingredient_id'], value['name']), []).append(value)
        if unmeasured:
            unmeasured_ids.append(identifier)
        return value

    for index, (line, unknown) in enumerate(planned):
        material(line, 'planned/' + str(index), unmeasured=unknown)

    def reference(line):
        if not isinstance(line, dict):
            raise ValueError('확정 조리 재료 형식을 확인해 주세요.')
        found = by_id.get(wire_to_short.get(line.get('id'), line.get('id')))
        if found is None:
            found = next(iter(by_food.get((line.get('ingredient_id'), line.get('name')), [])), None)
        if found is None:
            key = json.dumps([line.get('ingredient_id'), line.get('name')], ensure_ascii=False)
            found = material({'ingredient_id': line.get('ingredient_id'), 'name': line.get('name'),
                              'quantity_g': line.get('quantity_g')}, 'confirmed/' + key, review_only=True)
        result = {'line_id': found['id']}
        grams = _grams(line.get('quantity_g'))
        if grams != found['grams']:
            result['grams'] = grams
        # Preserve inventory_exact and original-unit facts at their own scope.
        result.update({k: deepcopy(v) for k, v in line.items()
                       if k not in {'id', 'ingredient_id', 'name', 'quantity_g'}})
        return result

    confirmation = state.get('confirmation')
    if confirmation:
        confirmation['usage'] = [reference(line) for line in confirmation.get('usage', [])]
        for portion in confirmation.get('portions', []):
            portion['ingredients'] = [reference(line) for line in portion.get('ingredients', [])]
    if sources:
        state['line_sources'] = sources
    if unmeasured_ids:
        state['unmeasured_lines'] = unmeasured_ids
    if short_ids and line_keys:
        # Removed lines keep only opaque wire keys, so their L number is never reused.
        # Frozen plan/confirmation payloads are not rewritten or implicitly approved.
        state['line_keys'] = {key: server_key(value) for key, value in line_keys.items()}
    if confirmation:
        for key in ('request_key', 'meal_request_key'):
            if key in confirmation:
                confirmation[key] = server_key(confirmation[key])
    return materials, state


def storage_values(ingredients, *, session_id=None, previous_ingredients=None, previous_review=None):
    if compact_storage():
        materials, review = encode_ingredients(ingredients, session_id=session_id,
            previous_ingredients=previous_ingredients, previous_review=previous_review)
        return (json.dumps(materials, ensure_ascii=False, allow_nan=False),
                json.dumps(review, ensure_ascii=False, allow_nan=False))
    return (json.dumps(ingredients, ensure_ascii=False, allow_nan=False),)


def recipe_ref_json(reference):
    value = {'id': reference['id']} if compact_storage() else reference
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def update_ingredients(repo, identifier, ingredients, *, completed=False, detached=False):
    """Use the caller's lock/transaction, persisting both columns atomically."""
    columns = ['ingredients=?::jsonb']
    previous = None
    if short_line_storage():
        previous = repo.db.execute('SELECT ingredients,review FROM kini_private.cooking_sessions '
            'WHERE account_id=? AND id=?' + (' FOR UPDATE' if getattr(repo.db, 'is_postgres', False) else ''),
            (repo.account_id, identifier)).fetchone()
        if previous is None:
            raise PermissionError('조리에 접근할 수 없습니다.')
    values = list(storage_values(ingredients, session_id=identifier,
        previous_ingredients=previous['ingredients'] if previous else None,
        previous_review=previous['review'] if previous else None))
    if compact_storage():
        columns.append('review=?::jsonb')
    columns.extend(['revision=revision+1', 'updated_at=CURRENT_TIMESTAMP'])
    if completed:
        columns.extend(["status='completed'", 'completed_at=CURRENT_TIMESTAMP'])
    if detached:
        columns.extend(['recommendation_id=NULL',
                        "status=CASE WHEN status IN ('active','paused') THEN 'cancelled' ELSE status END",
                        'completed_at=COALESCE(completed_at,CURRENT_TIMESTAMP)'])
    query = ('UPDATE kini_private.cooking_sessions SET ' + ','.join(columns)
             + ' WHERE account_id=? AND id=?')
    return repo.db.execute(query, (*values, repo.account_id, identifier))



def insert_cooking(repo, identifier, recommendation_id, recipe_ref, menu_name, planned_servings, ingredients,
                   *, return_row=False):
    from .private_ids import canonical_private_storage
    from .private_nonces import nonce_storage
    short = canonical_private_storage()
    columns = ('request_key' if short else 'id') + ',account_id,recommendation_id,recipe_ref,menu_name,planned_servings,ingredients'
    marks = '?,?,?,?::jsonb,?,?,?::jsonb'
    if compact_storage():
        columns += ',review'
        marks += ',?::jsonb'
    returning = ' RETURNING *' if return_row else ' RETURNING id' if short else ''
    return repo.db.execute('INSERT INTO kini_private.cooking_sessions (' + columns + ') VALUES (' + marks + ')' + returning,
        (nonce_storage(identifier) if short else identifier, repo.account_id, recommendation_id, recipe_ref_json(recipe_ref), menu_name, planned_servings,
         *storage_values(ingredients, session_id=identifier)))
