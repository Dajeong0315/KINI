"""Published menus are recommendations, not verified stock/intake transactions.

Keep recipe identity and serving nutrient basis separate from private recipe IDs
and total batch servings. Unknown weights/time remain unknown throughout.
"""
import hashlib
import json
import math

from .ai.private_ranking import profile_goal_codes
from .weekly_preferences import load_preferences, score_preferences
from .recipe_instructions import linked_recipe_id
from .family_meals import known_food_conflict
from .freshness import assess_inventory
from .meal_reporting import kst_today
from .public_catalog import service
from .recipe_combinations import CombinationIndex, canonical, parse_ingredients, NON_ANCHORS
from .recommendation_provider import NUTRIENTS, catalog_context
from .recommendation_context import missing_required, weekly_memory, candidate_memory, storage_priority, bind_storage_classes, focus_score
from .recipe_meal_roles import menu_role, meal_priority
from .recipe_cuisine import matches_cuisine

# Text-presence facts only, never vegetable grams, portions or nutrition links.
VEGETABLE_TERMS = ('브로콜리', '시금치', '당근', '양파', '토마토', '버섯', '파프리카',
                   '피망', '양배추', '배추', '애호박', '상추', '청경채', '가지', '오이')


def recipe_context(db):
    catalog = service()
    return catalog.context(db, 'mfds_recipe') if hasattr(catalog, 'context') else None


def _nutrition(row):
    result = {}
    for key in NUTRIENTS:
        fact = row['nutrition'].get(key, {})
        value, basis = fact.get('amount'), fact.get('basis_amount')
        if (type(value) not in (int, float) or not math.isfinite(value) or value < 0 or
                type(basis) not in (int, float) or not math.isfinite(basis) or basis <= 0 or
                fact.get('basis_unit') != 'serving'):
            return None
        result[key] = round(value / basis, 2)
    fiber = row['nutrition'].get('fiber_g', {})
    value, basis = fiber.get('amount'), fiber.get('basis_amount')
    result['fiber_g'] = (value / basis if type(value) in (int, float) and math.isfinite(value) and value >= 0
        and type(basis) in (int, float) and math.isfinite(basis) and basis > 0 and fiber.get('basis_unit') == 'serving' else None)
    # Obvious source-data contradictions, not a dietary prescription. Published
    # values may round or omit fibre, so this only catches gross inconsistencies.
    energy = result['energy_kcal']
    macro_energy = 4 * (result['protein_g'] + result['carbohydrate_g']) + 9 * result['fat_g']
    if energy <= 0 or macro_energy > energy * 2 + 50:
        return None
    return result


def _contains(term, text):
    normalized = canonical(term)
    return bool(normalized) and normalized in canonical(text)


def recommend_catalog(db, req, people, *, nutrition_context=None, release_pointer=None):
    catalog = service()
    context, rows = catalog.recommendation_rows(db)
    today = kst_today()
    memory = weekly_memory(db, req['household_id'], people, today=today, include_learning=False)
    preference_state = load_preferences(db, req['household_id'], people, today=today)
    stock = [dict(r) for r in db.execute('''SELECT x.*,i.name,i.canonical_name
        FROM inventory_items x JOIN ingredients i ON i.id=x.ingredient_id
        WHERE x.household_id=? AND i.active=TRUE ORDER BY x.id''', (req['household_id'],))]
    bind_storage_classes(db, stock)
    usable = [x for x in stock if assess_inventory(x, today, None)['usable'] and
              (x['quantity_g'] is None or x['quantity_g'] > 0)]
    combinations = CombinationIndex(db, catalog, records=(context[0], rows)) if context else CombinationIndex(db, catalog)
    candidates, excluded = [], []
    goals = set().union(*(profile_goal_codes(p) for p in people))
    focus_goals = {'higher_protein':'protein_management','higher_fiber':'fiber_intake',
        'lower_sodium':'sodium_management','lower_carbohydrate':'carbohydrate_control'}
    goals.update(focus_goals[g] for g in req.get('nutrition_focus', []))
    for row in rows:
        external = str(row['external_id'])
        if external in req.get('excluded_catalog_recipe_ids', []):
            continue
        nutrition = _nutrition(row)
        reasons = []
        text = row['ingredients_text'] or ''
        parsed = parse_ingredients(text)
        if req.get('featured_ingredients'):
            # This retired catalog path has names without structured roles or
            # complete gram quantities. Never silently treat inclusion as main.
            reasons.append('주재료 근거 확인 불가')
        absent = missing_required(req.get('required_ingredients', []), parsed.names)
        if absent: reasons.append('필수 포함 재료 확인 불가: ' + ', '.join(absent))
        if not nutrition or not text.strip(): reasons.append('영양 기준 또는 재료 원문 확인 필요')
        if any(_contains(t, text) for t in req.get('excluded_ingredients', [])):
            reasons.append('사용자 제외 재료')
        persisted_cuisine = row.get('cuisine')
        if req.get('cuisine') and persisted_cuisine and persisted_cuisine != req['cuisine']:
            reasons.append('요청한 음식 유형과 분류가 다름')
        elif req.get('cuisine') and not persisted_cuisine and not matches_cuisine(row.get('name', ''), req['cuisine']):
            reasons.append('요청한 음식 유형 근거 확인 불가')
        for person in people:
            if any(c['kind'] not in {'meal_sodium_max_mg', 'excluded_ingredient'} for c in person['constraints']):
                raise ValueError('지원하지 않는 필수 제한이 있습니다.')
            if known_food_conflict(db, person, [text]): reasons.append('알레르기 또는 섭취 제한 재료')
            # Ingredient text does not establish packaged-product allergen or
            # cross-contact clearance. Never promote a label-check to clearance.
            if person['allergies']: reasons.append('알레르기 성분표 검수 필요')
            for constraint in person['constraints']:
                if constraint['kind'] == 'meal_sodium_max_mg':
                    limit = float(constraint['value'])
                    if not math.isfinite(limit) or limit <= 0: raise ValueError('나트륨 상한 확인 필요')
                    if not nutrition or nutrition['sodium_mg'] > limit: reasons.append('등록한 식사 나트륨 상한 초과')
        time = row['cook_time_minutes']
        if time is not None and (type(time) is not int or not 0 < time <= 600):
            reasons.append('조리 시간 형식 확인 필요')
        if time is None and req.get('cook_time_limit_minutes'):
            reasons.append('지정 시간 검증에 필요한 조리 시간 확인 필요')
        if time and req.get('cook_time_limit_minutes') and time > req['cook_time_limit_minutes']:
            reasons.append('확인된 조리 시간이 제한 초과')
        meal = {'ingredients': [], 'wire': {'recipe_title': row['name'], 'ingredients_text': text},
                'provenance': {'recipe_external_id': external, 'release_id': str(row['release_id'])}}
        support = combinations.check(meal)
        if not support['supported']: reasons.append('주요 재료 조합의 반복 근거 부족')
        if reasons:
            excluded.append({'catalog_recipe_id': external, 'name': row['name'], 'reasons': sorted(set(reasons))})
            continue
        # Culinary spellings express potential use only; they are never used to
        # transfer nutrient identities or infer grams from a pack or a piece.
        matched = sorted({x['canonical_name'] or x['name'] for x in usable
            if _contains(x['canonical_name'] or x['name'], text)})
        terms = set(parsed.names) - NON_ANCHORS
        missing = sorted(t for t in terms if not any(_contains(t, n) or _contains(n, t) for n in matched))
        if not req.get('purchase_allowed', False):
            # A no-purchase guarantee requires complete quantity/identity data.
            # This catalog route cannot supply that guarantee yet.
            excluded.append({'catalog_recipe_id': external, 'name': row['name'],
                             'reasons': ['구매 불가 조건: 전체 재료와 보유 중량 확인 필요']})
            continue
        dislikes = sum(_contains(p['value'], text) for person in people for p in person['preferences'] if p['kind'] == 'dislike')
        likes = sum(_contains(p['value'], text) for person in people for p in person['preferences'] if p['kind'] == 'like')
        vegetable_terms = {term for term in VEGETABLE_TERMS if _contains(term, text)}
        vegetable_mentions = sum(not any(term != other and term in other for other in vegetable_terms)
            for term in vegetable_terms)
        role = menu_role(row.get('category'), row.get('name',''))
        priority = meal_priority(row.get('category'), req, row.get('name', ''))
        warnings = ['공개 레시피 1인분 영양이며 개인 목표 충족·질환 적합 판정이 아닙니다.',
                    '재료·제품 성분표와 실제 보유량을 확인해 주세요. 재고 충족은 검증 전입니다.']
        if time is None: warnings.append('조리 시간이 없어 요청한 시간 내 완료 여부는 확인이 필요합니다.')
        if row['servings'] is None: warnings.append('레시피 전체 인분이 없어 가족 수에 맞춘 재료량 확인이 필요합니다.')
        if goals & {'fiber_intake','vegetable_intake'} and nutrition['fiber_g'] is None:
            warnings.append('식이섬유 영양값이 없어 식이섬유 보완 여부는 확인할 수 없습니다.')
        history_id = linked_recipe_id(db, external)
        personal_score, applied, ignored, recurring = score_preferences(
            preference_state, people, history_id, parsed.names)
        candidate = {'recipe_id': None, 'catalog_recipe_id': external,
            'catalog_release_id': str(row['release_id']), 'candidate_key': 'catalog:' + external,
            'name': row['name'], 'cook_time_minutes': time, 'nutrition_per_serving': nutrition,
            'nutrition_confidence': '공개 DB 1인분 기준', 'inventory_usage': [], 'scores': {},
            'purchase_missing_g': None, 'stock_status': 'unverified', 'matched_inventory_names': matched,
            'unconfirmed_ingredient_names': missing, 'ingredients_text': text,
            'data_quality': 'confirmation_required', 'requires_confirmation': True, 'warnings': warnings,
            'adjustments': [], 'personalization_score': personal_score, 'combination_support': support,
            'applied_preference_signals': applied, 'ignored_preference_signals': ignored,
            'ranking_facts': {'disliked_matches': int(dislikes), 'liked_matches': int(likes),
                'inventory_matches': len(matched), 'vegetable_ingredient_mentions': vegetable_mentions,
                'menu_role': role, 'recent_meals_7d': len(preference_state['recent'].get(history_id, ())),
                'meal_priority': priority,
                'history_known': history_id is not None, 'learned_preference_score': personal_score,
                'recurring_weekly': recurring},
            'source': {'provider': 'mfds_recipe', 'release_id': str(row['release_id']), 'external_id': external}}
        candidate['required_ingredients_verified'] = not absent
        nutrition_memory = candidate_memory(memory, nutrition, parsed.names, recipe_id=history_id, people=people)
        candidate['ranking_facts'].update({k:nutrition_memory[k] for k in ('weekly_fit_score','weekly_nutrients_compared')})
        candidate['ranking_facts']['history_known'] = history_id is not None
        storage = [storage_priority(x, today) for x in usable
                   if canonical(x['canonical_name'] or x['name']) in parsed.names]
        candidate['storage_priority'] = storage
        candidate['ranking_facts']['storage_age_days'] = max((s['ranking_days'] for s in storage), default=0)
        candidate['scores'] = {k: candidate['ranking_facts'][k] for k in
            ('weekly_fit_score', 'learned_preference_score', 'storage_age_days')}
        candidates.append(candidate)
    # Transparent bounded retrieval, followed by actual AI ordering. Rotate
    # retrieval criteria so one protein score cannot erase other family goals.
    criteria = [lambda c: (-c['ranking_facts']['inventory_matches'], c['ranking_facts']['disliked_matches'],
                            -c['ranking_facts']['liked_matches'])]
    if any(c['ranking_facts']['storage_age_days'] for c in candidates):
        criteria.insert(0, lambda c: -c['ranking_facts']['storage_age_days'])
    if any(c['ranking_facts']['learned_preference_score'] for c in candidates):
        criteria.insert(0, lambda c: -c['ranking_facts']['learned_preference_score'])
    if memory['directions']:
        criteria.insert(0, lambda c: -c['ranking_facts']['weekly_fit_score'])
    # Reserve early retrieval opportunities for taste and vegetable goals.
    # With four slots, appending these after several density orders starved them.
    if any(p['kind'] in {'like','dislike'} for person in people for p in person['preferences']):
        criteria.insert(0, lambda c: (c['ranking_facts']['disliked_matches'], -c['ranking_facts']['liked_matches'],
            -c['ranking_facts']['inventory_matches']))
    if 'vegetable_intake' in goals or 'fiber_intake' in goals:
        criteria.insert(1, lambda c: (c['ranking_facts']['disliked_matches'],
            c['nutrition_per_serving']['fiber_g'] is None,
            -(c['nutrition_per_serving']['fiber_g'] or 0) / c['nutrition_per_serving']['energy_kcal']))
    if 'protein_management' in goals:
        criteria.append(lambda c: -c['nutrition_per_serving']['protein_g'] / c['nutrition_per_serving']['energy_kcal'])
    if goals & {'carbohydrate_control', 'carbohydrate_awareness'}:
        criteria.append(lambda c: c['nutrition_per_serving']['carbohydrate_g'] / c['nutrition_per_serving']['energy_kcal'])
    if goals & {'sodium_management', 'sodium_awareness'}:
        criteria.append(lambda c: c['nutrition_per_serving']['sodium_mg'] / c['nutrition_per_serving']['energy_kcal'])
    criteria.append(lambda c: (c['ranking_facts']['disliked_matches'], -c['ranking_facts']['liked_matches']))
    if req.get('nutrition_focus'):
        criteria.insert(0, lambda c: (-focus_score(c['nutrition_per_serving'], req['nutrition_focus']),
                                     c['ranking_facts']['disliked_matches']))
    if any(c['personalization_score'] for c in candidates):
        criteria.insert(0, lambda c: (c['ranking_facts']['disliked_matches'], -c['personalization_score']))
    # Meal suitability is a hard ordering dimension for ordinary meals. This
    # keeps dessert/drink/condiment rows behind main/side/soup rows even when
    # their generic nutrition or preference score happens to be high.
    criteria.insert(0, lambda c: c['ranking_facts']['meal_priority'])
    ordered = [iter(sorted(candidates, key=lambda c: (criterion(c), c['candidate_key']))) for criterion in criteria]
    pool, seen = [], set()
    while len(pool) < min(4, len(candidates)):
        for iterator in ordered:
            candidate = next((c for c in iterator if c['candidate_key'] not in seen), None)
            if candidate is not None:
                seen.add(candidate['candidate_key']); pool.append(candidate)
            if len(pool) >= min(4, len(candidates)): break
    pointer = release_pointer if release_pointer is not None else db.execute('SELECT nutrition_release_id,allergen_reference_version_id FROM data_release_pointers WHERE id=1').fetchone()
    snapshot = {'request': req, 'people': people, 'inventory': stock, 'catalog': context,
                'pool': pool, 'weekly_memory': memory, 'policy': 'catalog-menu-context-v2'}
    return {'rules_version': 'catalog-menu-v1', 'prompt_version': 'private-ranking-v1',
        'db_version': 'published-public-catalog', 'input_snapshot_hash': hashlib.sha256(
            json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest(),
        'participant_ids': sorted(req['participant_ids']), 'profile_snapshot': people, 'inventory_snapshot': stock,
        'recommendations': pool, 'status': 'recommendations_available' if pool else 'no_safe_recommendation',
        'excluded': excluded, 'excluded_candidates': excluded, 'as_of': today.isoformat(),
        'nutrition_data_release_id': pointer['nutrition_release_id'] if pointer else None,
        'allergen_reference_version_id': pointer['allergen_reference_version_id'] if pointer else None,
        '_catalog_context': nutrition_context if nutrition_context is not None else catalog_context(db), '_recipe_catalog_context': context,
        'candidate_pool_count': len(pool), 'eligible_catalog_count': len(candidates),
        'catalog_read_count': len(rows), 'retrieval_policy': 'round_robin_preference_vegetable_inventory_goal_density_v2',
        'weekly_memory': memory, 'weekly_nutrition_directions': memory['directions'],
        'ranking_source': 'pending_langchain', 'requires_confirmation': True, 'data_quality': 'confirmation_required',
        'warnings': ['공개 메뉴 추천은 재고 차감·섭취 기록 확정과 별도입니다.'],
        'validated_constraint_codes': ['nutrition:locally_validated'],
        'data_provenance_summary': '현재 승인·공개된 Supabase 레시피와 1인분 영양 자료'}
