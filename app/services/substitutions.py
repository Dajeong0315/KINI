"""Reviewed substitutions only; search/model output never creates a food link.

Quantities are total recipe grams. A pair's reviewed ratio determines the
replacement amount, never an inferred piece-to-gram conversion or model value.
"""
from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from .ai.pre_cooking_schema import ReviewedPreCookingProof

from . import cooking
from .data_quality import inspect_ingredient
from .recommendation_provider import RecommendationNutritionProvider, NUTRIENTS
from .recommendation_repository import members
from .substitution_search import approved_url, SearchUnavailable, TavilyPublicFoodSearch


REGISTRY = Path(__file__).resolve().parents[2] / 'app/config/ingredient_substitutions.json'


class Pair(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    source_ingredient_id: int = Field(gt=0)
    target_ingredient_id: int = Field(gt=0)
    recipe_id: int = Field(gt=0)
    culinary_role: str = Field(min_length=1, max_length=80)
    grams_ratio: float = Field(gt=0, le=100)
    evidence_url: str
    reviewed_at: str = Field(min_length=10, max_length=40)
    pre_cooking: ReviewedPreCookingProof | None = None


def reviewed_pairs(*, model=Pair):
    data = json.loads(REGISTRY.read_text(encoding='utf-8'))
    if set(data) != {'schema_version', 'pairs'} or data['schema_version'] != 'reviewed-substitutions-v1':
        raise ValueError('대체 재료 검토 목록을 확인해 주세요.')
    if not isinstance(data['pairs'], list) or len(data['pairs']) > 1000:
        raise ValueError('대체 재료 검토 목록을 확인해 주세요.')
    result, identities = [], set()
    for raw in data['pairs']:
        pair = model.model_validate(raw)
        identity = (pair.recipe_id, pair.source_ingredient_id, pair.target_ingredient_id)
        if (identity[1] == identity[2] or identity in identities or not approved_url(pair.evidence_url)):
            raise ValueError('대체 재료 검토 근거를 확인해 주세요.')
        identities.add(identity)
        date.fromisoformat(pair.reviewed_at)
        result.append(pair)
    return result


def snapshot(session):
    # Optimistic concurrency token contains no profile values. Apply also holds
    # a database lock and revalidates the current registry/nutrition/constraints.
    data = {k: session.get(k) for k in ('id', 'recipe_id', 'planned_servings', 'ingredients', 'status')}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _draft(session, source_id, target_id, quantity):
    draft = deepcopy(session)
    draft['ingredients'] = [x for x in draft['ingredients'] if x['ingredient_id'] != source_id]
    existing = next((x for x in draft['ingredients'] if x['ingredient_id'] == target_id), None)
    if existing:
        existing['quantity_g'] += quantity
    else:
        draft['ingredients'].append({'ingredient_id': target_id, 'quantity_g': quantity})
    draft['ingredients'].sort(key=lambda x: x['ingredient_id'])
    return draft


def candidates(db, session_id, source_id, goal='compare'):
    session = cooking._session(db, session_id)
    if session['status'] != 'active':
        raise ValueError('진행 중인 조리에서만 대체할 수 있습니다.')
    source = next((x for x in session['ingredients'] if x['ingredient_id'] == source_id), None)
    if source is None:
        raise ValueError('조리안에 있는 재료를 선택해 주세요.')
    before = cooking.validate(db, session)
    ids = [r[0] for r in db.execute('SELECT member_id FROM meal_session_participants WHERE session_id=?', (session['meal_session_id'],))]
    people = members(db, session['household_id'], ids)
    provider = RecommendationNutritionProvider()
    inventory = [dict(r) for r in db.execute('SELECT * FROM inventory_items WHERE household_id=?', (session['household_id'],))]
    _, _, original = inspect_ingredient(db, source_id, people,
        [x for x in inventory if x['ingredient_id'] == source_id], provider)
    results = []
    for pair in reviewed_pairs():
        if pair.source_ingredient_id != source_id or pair.recipe_id != session['recipe_id']:
            continue
        target_id = pair.target_ingredient_id
        codes, flags, quality = inspect_ingredient(db, target_id, people,
            [x for x in inventory if x['ingredient_id'] == target_id], provider)
        # A demo/unknown ingredient must never become a reviewed alternative.
        if codes or not quality or quality['source_type'] in ('unknown', 'demo'):
            continue
        quantity = source['quantity_g'] * pair.grams_ratio
        if not 0 < quantity <= 10000:
            continue
        draft = _draft(session, source_id, target_id, quantity)
        from .family_meals import meal_context
        from .recipe_combinations import CombinationIndex
        support=CombinationIndex(db).check(meal_context(db,recipe_id=session['recipe_id'],draft=draft))
        if not support['supported']:
            continue
        try:
            after = cooking.validate(db, draft)
        except ValueError:
            continue
        goal_change = {'higher_protein': ('protein_g', 1),
            'lower_carbohydrate': ('carbohydrate_g', -1), 'lower_sodium': ('sodium_mg', -1)}
        if goal not in (*goal_change, 'compare'):
            raise ValueError('지원하는 영양 목표를 선택해 주세요.')
        if goal in goal_change:
            nutrient, direction = goal_change[goal]
            if (after[nutrient] - before[nutrient]) * direction <= 0:
                continue
        results.append({'ingredient_id': target_id, 'name': quality['name'], 'quantity_g': quantity,
            'nutrition_per_100g': {n: round(quality[n] * 100 / quality['basis_amount_g'], 4) for n in NUTRIENTS},
            'original_nutrition_per_100g': {n: round(original[n] * 100 / original['basis_amount_g'], 4) for n in NUTRIENTS},
            'nutrition_per_serving': after,
            'nutrition_change_per_serving': {n: round(after[n] - before[n], 2) for n in NUTRIENTS},
            'sugar_g': None, 'nutrition_equivalence': 'not_verified',
            'evidence_url': pair.evidence_url, 'reviewed_at': pair.reviewed_at,
            'culinary_role': pair.culinary_role,
            'combination_support':support,
            'warnings': flags, 'requires_confirmation': True})
    token = hashlib.sha256(json.dumps({'session': snapshot(session), 'before': before,
        'candidates': results}, sort_keys=True).encode()).hexdigest()
    return {'status': 'substitutions_available' if results else 'no_verified_substitution',
        'source_ingredient_id': source_id, 'goal': goal, 'snapshot': token, 'candidates': results,
        'message': '검토된 대체안입니다. 분량과 영양 차이를 확인한 뒤 선택하세요.' if results else '확인된 대체 재료가 없습니다. 기존 조리안은 유지됩니다.'}


def apply(db, session_id, obj):
    if getattr(db, 'is_postgres', False):
        db.execute('SELECT id FROM cooking_sessions WHERE id=? FOR UPDATE', (session_id,)).fetchone()
    else:
        # Serialize SQLite read/validate/write too. API authorization may already
        # have opened a PostgreSQL transaction; SQLite SELECT does not start one.
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
    current = cooking._session(db, session_id)
    result = candidates(db, session_id, obj.source_ingredient_id, obj.goal)
    if result['snapshot'] != obj.snapshot:
        raise ValueError('조리안 또는 대체 근거가 변경됐습니다. 다시 조회해 주세요.')
    chosen = next((c for c in result['candidates'] if c['ingredient_id'] == obj.target_ingredient_id), None)
    if chosen is None:
        raise ValueError('현재 검증 가능한 대체안이 아닙니다. 다시 조회해 주세요.')
    draft = _draft(current, obj.source_ingredient_id, obj.target_ingredient_id, chosen['quantity_g'])
    inspection = []
    nutrition = cooking.validate(db, draft, inspection=inspection)
    db.execute('UPDATE cooking_sessions SET ingredients_json=? WHERE id=?', (json.dumps(draft['ingredients']), session_id))
    result = cooking.state(db, session_id, checked=(nutrition, inspection))
    result['substitution'] = {'source_ingredient_id': obj.source_ingredient_id,
        'target_ingredient_id': obj.target_ingredient_id, 'evidence_url': chosen['evidence_url']}
    return result


def evidence(db, session_id, obj, inspector=None, search=None):
    result = candidates(db, session_id, obj.source_ingredient_id, obj.goal)
    if not any(c['ingredient_id'] == obj.target_ingredient_id for c in result['candidates']):
        raise ValueError('검토된 대체안만 검색할 수 있습니다.')
    provider = RecommendationNutritionProvider()
    # Read the actual approved public catalog name. Never use a user's raw
    # question, inventory name, profile, or even a private ingredient label.
    link = provider.catalog.ingredient_link(db, obj.target_ingredient_id) if hasattr(provider.catalog, 'ingredient_link') else None
    if not link:
        raise SearchUnavailable('public_food_link_required')
    food = provider.catalog.read(db, 'mfds_nutrition', 'food', link['food_id']).item
    if food['release_id'] != str(link['release_id']) or food['name'] != link['expected_name']:
        raise SearchUnavailable('public_food_link_changed')
    if inspector is None:
        from .ai.runtime_inspector import OllamaPrivacyInspector
        inspector = OllamaPrivacyInspector(timeout=10)
    payload = {'public_food_name': food['name']}
    try:
        decision = inspector.inspect(deepcopy(payload))
    except Exception:
        raise SearchUnavailable('privacy_inspection_unavailable') from None
    if decision is not True:
        raise SearchUnavailable('privacy_inspection_rejected')
    return (search or TavilyPublicFoodSearch()).search(food['name'])
