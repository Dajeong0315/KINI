from contextlib import closing
from functools import wraps
import os
from flask import Blueprint, jsonify, request
from pydantic import ValidationError
from .recommendation_repository import open_db
from . import inventory_events
from .inventory_recipes import recipes_from_inventory
from .public_catalog import service as catalog_service,PublicRecordMissing

api = Blueprint('data_status', __name__)


@api.get('/api/nutrition')
def ingredient_nutrition():
    """Use the same reviewed ingredient mapping as the recommendation engine.

    Never send inventory names to an external search API or guess a food match.
    """
    from .recommendation_repository import ingredient_nutrition_row
    from .recommendation_provider import RecommendationNutritionProvider
    args = request.args
    if (set(args) not in ({'ingredient_id'}, {'food_name'})
            or any(len(args.getlist(key)) != 1 for key in args)):
        return jsonify({'error': '조회할 식재료 ID 또는 이름 하나를 지정해 주세요.'}), 400
    with closing(open_db(seed_demo=False)) as db:
        if 'ingredient_id' in args:
            value = args['ingredient_id']
            if not value.isascii() or not value.isdigit() or len(value) > 19 or not 0 < int(value) <= 9223372036854775807:
                return jsonify({'error': '식재료 ID를 확인해 주세요.'}), 400
            ingredient_id = int(value)
        else:
            name = args['food_name'].strip()
            if not name or len(name) > 100:
                return jsonify({'error': '조회할 식재료 이름을 확인해 주세요.'}), 400
            rows = db.execute('''SELECT DISTINCT i.id FROM ingredients i
                LEFT JOIN ingredient_aliases a ON a.ingredient_id=i.id
                WHERE i.active=TRUE AND (i.name=? OR i.canonical_name=? OR a.alias=? OR a.normalized_alias=?)''',
                (name, name, name, name)).fetchall()
            if len(rows) != 1:
                return jsonify({'error': '일치하는 식재료 하나를 선택해 주세요.'}), 404
            ingredient_id = rows[0]['id']
        row = ingredient_nutrition_row(db, ingredient_id)
        facts = RecommendationNutritionProvider().get(db, ingredient_id, row) if row and row['active'] else None
        if not facts:
            return jsonify({'error': '이 식재료에 연결된 검증 가능한 영양 정보가 없습니다.'}), 404
        return jsonify({'ingredient_id': ingredient_id, 'food_name': row['name'],
                        **{k: v for k, v in facts.values.items() if k != 'basis_amount_g'},
                        'serving_size': f"{facts.values.get('basis_amount_g', row['basis_amount_g']):g} g",
                        'source': '데모 추정치' if facts.source == 'demo' else facts.source,
                        'release_id': facts.release_id, 'external_id': facts.external_id,
                        'match_note': '식재료에 명시적으로 연결된 영양 정보입니다.'})


@api.get('/api/data/status')
def data_status():
    with closing(open_db()) as db:
        mode = db.execute("SELECT value FROM metadata WHERE key='dataset_mode'").fetchone()
        releases = [dict(r) for r in db.execute('SELECT source_code,release_id,cache_version FROM active_data_releases ORDER BY source_code')]
    return jsonify({'dataset_mode': mode[0] if mode else 'demo', 'releases': releases,
                    'meal_feedback_enabled': os.getenv('KINI_B_MEAL_FEEDBACK_ENABLED','0') == '1',
                    'catalog_projection': 'not_connected_to_recommendation_engine',
                    'supabase': {'purpose': 'public_food_catalog_and_daily_metrics', 'automatic_export_enabled': False,
                                 'catalog_sync_enabled': False},
                    'authentication': {'repository_available': True, 'http_enforced': False,
                                       'inventory_events_http_enforced': True}})


def local_session(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        header = request.headers.get('Authorization', '')
        if not header.startswith('Bearer ') or not header[7:].strip():
            return jsonify({'error': '로컬 로그인 세션이 필요합니다.'}), 401
        try:
            with closing(open_db()) as db:
                return fn(db, header[7:].strip(), *args, **kwargs)
        except PermissionError:
            return jsonify({'error': '세션 또는 가구 권한을 확인하세요.'}), 403
        except LookupError:
            return jsonify({'error': '이벤트를 찾을 수 없습니다.'}), 404
        except inventory_events.EventConflict:
            return jsonify({'error': '이벤트 ID 또는 반영 상태가 충돌합니다.'}), 409
        except (ValueError, ValidationError):
            return jsonify({'error': '재료·수량·이벤트 형식을 확인하세요.'}), 400
    return wrapped


@api.post('/api/data/inventory/events')
@local_session
def inventory_event_ingest(db, token):
    return jsonify(inventory_events.ingest(db, token, request.get_json(silent=True) or {})), 200


@api.post('/api/data/inventory/events/<int:event_id>/confirm')
@local_session
def inventory_event_confirm(db, token, event_id):
    return jsonify(inventory_events.confirm(db, token, event_id, request.get_json(silent=True) or {}))


@api.post('/api/data/inventory/events/<int:event_id>/reject')
@local_session
def inventory_event_reject(db, token, event_id):
    return jsonify(inventory_events.reject(db, token, event_id))


@api.get('/api/data/inventory')
@local_session
def inventory_snapshot(db, token):
    return jsonify(inventory_events.snapshot(db, token))


@api.post('/api/inventory/usage-preview')
@local_session
def inventory_usage_preview(db, token):
    from .local_identity import authorize
    from .quantity_models import UsagePreviewRequest
    from .quantity_service import preview
    obj=UsagePreviewRequest.model_validate(request.get_json(silent=True))
    return jsonify(preview(db,authorize(db,token)['household_id'],obj))


@api.put('/api/data/inventory/items/<int:item_id>/capacity')
@local_session
def inventory_capacity(db, token, item_id):
    from .local_identity import authorize
    from .quantity_models import CapacityConfirmation
    from .quantity_service import confirm_capacity
    obj=CapacityConfirmation.model_validate(request.get_json(silent=True))
    with db:
        db.execute('BEGIN' if getattr(db,'is_postgres',False) else 'BEGIN IMMEDIATE')
        identity=authorize(db,token,write=True)
        result=confirm_capacity(db,identity['household_id'],item_id,obj)
        return jsonify(result),409 if result.get('status')=='capacity_storage_pending' else 200


@api.get('/api/purchase-suggestions')
@local_session
def purchase_suggestions(db, token):
    from .local_identity import authorize
    from .purchase_suggestions import suggestions
    if request.args:
        return jsonify({'error': '구매 제안은 현재 가구의 최근 30일 기준으로 조회합니다.'}), 400
    return jsonify(suggestions(db, authorize(db, token)['household_id']))


@api.post('/api/chat')
@api.post('/api/inventory/questions')
@local_session
def stock_question(db, token):
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or set(body) != {'question'} or
            not isinstance(body['question'], str) or not 1 <= len(body['question'].strip()) <= 500):
        return jsonify({'error': '질문은 1~500자로 입력해 주세요.'}), 400
    question = body['question'].strip()
    items = inventory_events.snapshot(db, token)['items']
    if any(word in question.replace('보관일', '') for word in ('먹어', '안전', '상했', '괜찮', '보관')):
        return jsonify({'answer': '등록된 재고만으로 섭취 안전이나 보관 상태를 판단할 수 없습니다. 제품의 보관 안내와 실제 상태를 확인하고, 의심되면 사용하지 마세요.',
                        'answer_source': 'local_guidance', 'selected_items': [], 'model': None})
    aliases = {}
    for row in db.execute('SELECT ingredient_id,alias FROM ingredient_aliases'):
        if row['alias'] and row['alias'] in question:
            aliases[row['ingredient_id']] = True
    matches = [item for item in items if item['quantity_g'] and
               (item['name'] in question or item['ingredient_id'] in aliases)]
    if not matches:
        if any(word in question for word in ('재고', '식재료', '뭐', '무엇', '남아', '목록', '보관일')):
            matches = [item for item in items if item['quantity_g']]
        else:
            return jsonify({'answer': '재료 이름과 수량·보관일을 질문해 주세요. 현재 가구의 등록된 재고만 조회하며 재고를 변경하지 않습니다.',
                            'answer_source': 'household_inventory', 'selected_items': [], 'model': None})
    selected = matches[:10]
    lines = [f"{item['name']}: {item['quantity_g']:g} g · 보관일 {item.get('received_at') or '미확인'}" for item in selected]
    answer = '\n'.join(lines) if lines else '현재 등록된 잔여 재고가 없습니다.'
    if len(matches) > 10:
        answer += '\n앞의 10개 재고를 표시했습니다. 전체 목록은 식재료 화면에서 확인해 주세요.'
    return jsonify({'answer': answer, 'answer_source': 'household_inventory',
                    'selected_items': selected, 'model': None})


@api.get('/api/data/inventory/recipes')
@local_session
def inventory_recipes(db, token):
    from .local_identity import authorize
    if request.args:
        return jsonify({'error': '재고 기준 메뉴는 로그인한 가구에서 조회합니다.'}), 400
    if getattr(db, 'is_postgres', False):
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    else:
        db.execute('BEGIN')
    household_id = authorize(db, token)['household_id']
    response = jsonify(recipes_from_inventory(db, catalog_service(), household_id))
    response.headers['Cache-Control'] = 'no-store'
    return response


def _public_detail(kind,external_id):
    expected={'source'}
    if set(request.args)-expected:
        return jsonify({'error':'공개 조회에는 개인 조건이나 원문을 전달할 수 없습니다.'}),400
    source=request.args.get('source','mfds_nutrition' if kind=='food' else 'mfds_recipe')
    try:
        with closing(open_db()) as db:
            result=catalog_service().read(db,source,kind,external_id)
            response = {'item': result.item, 'cache': {'status': result.cache_status, 'backend': result.backend}}
            if kind == 'recipe' and source == 'mfds_recipe':
                from .recipe_instructions import linked_recipe_id
                response['cooking_available'] = linked_recipe_id(db, external_id) is not None
        return jsonify(response)
    except PublicRecordMissing:
        return jsonify({'error':'배포 승인된 공개 자료를 찾을 수 없습니다.'}),404
    except ValueError:
        return jsonify({'error':'공개 자료 ID 또는 서버 설정을 확인하세요.'}),400


@api.get('/api/data/catalog/foods/<external_id>')
def public_food(external_id):
    return _public_detail('food',external_id)


@api.get('/api/data/catalog/recipes')
def public_recipes():
    offsets = request.args.getlist('offset')
    offset = offsets[0] if offsets else '0'
    if (set(request.args) - {'offset'} or len(offsets) > 1
            or not (offset.isascii() and offset.isdigit() and len(offset) <= 6)
            or int(offset) > 100_000):
        return jsonify({'error': '레시피 목록 위치를 확인해 주세요.'}), 400
    with closing(open_db(seed_demo=False)) as db:
        return jsonify(catalog_service().recipe_page(db, int(offset)))


@api.get('/api/data/catalog/recipes/<external_id>')
def public_recipe(external_id):
    return _public_detail('recipe',external_id)


@api.get('/api/recipes/<int:recipe_id>/instructions')
def recipe_instructions(recipe_id):
    from .recipe_instructions import instructions
    if request.args or not 0 < recipe_id <= 9223372036854775807:
        return jsonify({'error': '레시피 ID를 확인해 주세요.'}), 400
    try:
        with closing(open_db(seed_demo=False)) as db:
            return jsonify(instructions(db, recipe_id))
    except PublicRecordMissing:
        return jsonify({'error': '연결된 원본 레시피를 찾을 수 없습니다.'}), 404
    except (ValueError, KeyError, OSError):
        return jsonify({'error': '조리 순서 연결을 확인할 수 없습니다.'}), 503


@api.get('/api/data/cache/status')
@local_session
def cache_status(db,token):
    from .local_identity import authorize
    authorize(db,token)
    current=catalog_service()
    return jsonify({'backend':current.cache.backend,'statistics':current.stats.summary(),
                    'personal_data_cached':False,'pattern_scope':'bounded_process_local_counts'})
