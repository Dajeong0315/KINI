"""Read actual meal/profile data, disclose bounded facts, validate AI proposals.

No schema, inventory, shared cooking draft or intake writes occur here. Proposal
quantities are individual-serving suggestions requiring explicit confirmation.
"""
from copy import deepcopy
from datetime import datetime
import json
import math
from zoneinfo import ZoneInfo

from .recommendation_repository import members, recipe_ingredient_rows
from .recommendation_provider import RecommendationNutritionProvider
from .public_catalog import service
from .ai.private_ranking import GOALS, InspectionUnavailable, profile_goal_codes, AWARENESS_GOALS
from .ai.privacy_gateway import _contains_forbidden, DETAILED_HEALTH_PATTERN, ADDRESS_PATTERN
from .ai.family_meal_schema import FamilyAdjustments

NUTRIENTS = ('energy_kcal', 'protein_g', 'carbohydrate_g', 'fat_g', 'sodium_mg', 'sugar_g')
WIDTH = dict(energy_kcal=100, protein_g=5, carbohydrate_g=10, fat_g=5, sodium_mg=100, sugar_g=5)

# Culinary categories support qualitative instructions, never nutrient identity.
FOOD_GROUPS = {
    'vegetable': ('양파','대파','미나리','버섯','브로콜리','브로컬리','피망','파프리카',
        '당근','양배추','배추','봄동','깻잎','두릅','두릎','애호박','시금치','오이','토마토'),
    'protein': ('닭','닭가슴살','닭다리살','소고기','쇠고기','돼지고기','두부','달걀','계란','생선','갈치','낙지','꼬막','새우','우유','치즈'),
    'seasoning': ('간장','진간장','국간장','양조간장','된장','고추장','소금','후추','후춧가루','설탕'),
}
GOAL_LABELS = {'vegetable_intake':'채소 섭취 확대', 'protein_management':'단백질 관리',
    'carbohydrate_control':'탄수화물 섭취 줄이기', 'weight_management':'체중 관리',
    'sodium_management':'나트륨 관리', 'carbohydrate_awareness':'탄수화물 비교 관심',
    'sodium_awareness':'나트륨 비교 관심', 'nutrition_balance':'영양 균형',
    'child_custom_diet':'어린이 맞춤 식사', 'senior_healthy_diet':'고령자 건강 식사',
    'inventory_efficiency':'보유 재료 활용'}
GAP_LABELS = {'ingredient_mapping_unreviewed':'재료 매핑 검수',
    'ingredient_grams_missing':'재료의 확인된 g 중량',
    'reviewed_nutrition_food_link_missing':'출처가 확인된 영양 식품 연결',
    'recipe_total_servings_missing':'원본 전체 인분 연결',
    'confirmed_change_quantity_missing':'개인 접시에서 실제 바꿀 양',
    'supported_adjustment_unavailable':'목표·취향에 맞는 조정 근거',
    'sugar_nutrition_missing':'레시피 당류 자료'}


def food_category(term):
    from .recipe_combinations import canonical
    name=canonical(term)
    if name.endswith('버섯'): return 'vegetable'
    return next((category for category, terms in FOOD_GROUPS.items()
        if name in {canonical(t) for t in terms}), 'unknown')


def preference_matches(person, name, kind):
    from .recipe_combinations import canonical
    return any(p['kind'] == kind and canonical(p['value']) and
        canonical(p['value']) in canonical(name) for p in person['preferences'])


def bind_meal_preferences(db, context, people, profiles):
    """Only menu-derived public labels leave; arbitrary profile text stays local."""
    from .recipe_combinations import parse_ingredients
    terms = context.get('public_ingredient_terms') or parse_ingredients(context['wire']['ingredients_text']).raw_terms
    linked = context['ingredients']
    for person, profile in zip(people, profiles, strict=True):
        entries = [{'ingredient_code': e['ingredient_code'], 'ingredient_term': None,
            'category': e['category'], 'name': e['display_name']} for e in linked] if linked else [
            {'ingredient_code': None, 'ingredient_term': term, 'category': food_category(term), 'name': term}
            for term in terms]
        profile['ingredient_preferences'] = [{k:v for k,v in e.items() if k != 'name'} | {
            'liked': preference_matches(person, e['name'], 'like'),
            'disliked': preference_matches(person, e['name'], 'dislike'),
            'restricted': known_food_conflict(db, person, [e['name']])} for e in entries]
        profile['ingredient_preferences'] = [e for e in profile['ingredient_preferences']
            if e['liked'] or e['disliked'] or e['restricted']]
        # Restrictions are checked locally on the original data before and after
        # inference. Do not serialize allergy strings or raw preference values.


def action_goal_codes(kind, goals):
    applicable = {
        'increase_vegetables': {'vegetable_intake','nutrition_balance','child_custom_diet'},
        'increase_protein': {'protein_management'},
        'reduce_seasoning': {'sodium_management','sodium_awareness','nutrition_balance'},
        'limit_broth': {'sodium_management','sodium_awareness'},
        'dilute_taste': {'sodium_management','sodium_awareness'},
        'adjust_portion': {'carbohydrate_control','weight_management'},
    }
    return sorted(set(goals) & applicable.get(kind, set(goals)))


def number(value):
    if isinstance(value, bool): return None
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def interval(value, width):
    value = number(value)
    if value is None:
        return None
    lower = math.floor(value / width) * width
    return {'lower': lower, 'upper': lower + width}


def inspect_payload(payload, inspector, *, reuse_approval=False):
    # These sections are constructed exclusively from approved public catalog
    # rows / approved-domain search evidence, never profile or request text.
    # Public nutrition references can discuss a disease without disclosing a
    # participant diagnosis. Keep key/identifier/secret checks on every field.
    def public_reference(value):
        if isinstance(value,str):
            value=DETAILED_HEALTH_PATTERN.sub('[public-health-topic]',value)
            # The legacy address regex also matches normal public cooking text
            # such as "...로 1g". On proven public references, let the required
            # inspector distinguish real addresses from culinary measurements.
            # Private participant fields retain every deterministic check.
            return ADDRESS_PATTERN.sub('[public-reference-pattern]',value)
        if isinstance(value,list): return [public_reference(v) for v in value]
        if isinstance(value,dict): return {k:public_reference(v) for k,v in value.items()}
        return value
    checked=deepcopy(payload)
    if payload.get('schema_version')=='pre-cooking-public-v1':
        # The legacy address detector interprets "중불로 10분" as an address.
        # Match culinary units narrowly, only in this typed public frame. The
        # mandatory inspector still sees the original, complete outgoing text.
        import re
        def culinary_units(value):
            if isinstance(value,str): return re.sub(r'(로|동|구)(\s*\d+(?:\.\d+)?\s*(?:kg|mg|g|mL|ml|분|초|도|℃|cm|큰술|작은술))',r'[culinary-unit]\2',value)
            if isinstance(value,list): return [culinary_units(v) for v in value]
            if isinstance(value,dict): return {k:culinary_units(v) for k,v in value.items()}
            return value
        checked=culinary_units(checked)
        # A three-syllable catalog food such as 강낭콩/오렌지 can match the
        # legacy Korean personal-name heuristic. Namespace only food-name
        # fields of a completely validated public culinary contract. All
        # identifiers/secrets, excerpts and the mandatory original-text local
        # inspection retain their checks.
        from .ai.pre_cooking_schema import PublicCulinaryPayload,PublicCulinaryEvidencePayload
        try:
            schema=PublicCulinaryEvidencePayload if 'alternative_recipe' in payload else PublicCulinaryPayload
            schema.model_validate(payload)
        except ValueError: pass
        else:
            from .ai.privacy_gateway import KOREAN_NAME_PATTERN
            def food_name(value): return 'public_food:'+value if KOREAN_NAME_PATTERN.fullmatch(value) else value
            for field in ('ingredients','available_replacements'): checked[field]=[food_name(v) for v in checked[field]]
            checked['source_term']=food_name(checked['source_term'])
            if 'target_term' in checked: checked['target_term']=food_name(checked['target_term'])
            if 'alternative_recipe' in checked:
                checked['alternative_recipe']['ingredients']=[food_name(v) for v in checked['alternative_recipe']['ingredients']]
    if payload.get('schema_version') in {'family-meal-v1','substitution-discovery-v1'}:
        for key in ('meal','evidence'):
            if key in checked: checked[key]=public_reference(checked[key])
    forbidden = _contains_forbidden(checked)
    if forbidden:
        error=ValueError('private_meal_payload_rejected')
        # Field names only, never rejected text. Distinguish a deterministic
        # rejection from model refusal or a provider outage in diagnostics.
        error.frame_kind='deterministic_'+forbidden
        raise error
    clearance=None
    if reuse_approval:
        # Store only a short-lived exact-input hash and approval, never profiles
        # or model results. Changed facts/model/guard code require a new check.
        from .substitution_discovery import clearance_key,cache_json
        from .substitution_search import PublicEvidenceCache
        cache=PublicEvidenceCache()
        clearance=clearance_key(payload,inspector)
        if cache_json(cache,clearance)=={'approved':True}:
            return
    # Inspect complete fields/objects in bounded frames; never cut an identifier
    # or a source excerpt in half. Every transmitted field is covered and every
    # frame must pass before the external call. One long public excerpt must not
    # starve the local privacy model's existing timeout budget.
    frames=[payload]
    if payload.get('schema_version')=='substitution-discovery-v1':
        base={k:v for k,v in payload.items() if k!='evidence'}
        frames=[base] if len(base)>1 else []
        frames.extend({'schema_version':payload['schema_version'],'evidence':[row]} for row in payload.get('evidence',[]))
    elif payload.get('schema_version')=='family-meal-v1':
        frames=[{k:v for k,v in payload.items() if k!='participants'}]
        batch=[]
        for person in payload['participants']:
            frame={'schema_version':payload['schema_version'],'participants':[*batch,person]}
            if batch and len(json.dumps(frame,ensure_ascii=False).encode())>750:
                frames.append({'schema_version':payload['schema_version'],'participants':batch})
                batch=[]
            batch.append(person)
        if batch:frames.append({'schema_version':payload['schema_version'],'participants':batch})
    elif payload.get('schema_version')=='pre-cooking-public-v1':
        # Every field is checked before external transmission, in bounded frames
        # compatible with the existing local inspector's context window.
        collections={'steps','ingredients','available_replacements','replacement_roles','sources','alternative_recipe'}
        frames=[{k:v for k,v in payload.items() if k not in collections}]
        def public_frames(key, values):
            batch=[]
            for value in values:
                frame={'schema_version':payload['schema_version'],key:[*batch,value]}
                if batch and len(json.dumps(frame,ensure_ascii=False).encode())>750:
                    frames.append({'schema_version':payload['schema_version'],key:batch})
                    batch=[]
                batch.append(value)
            if batch: frames.append({'schema_version':payload['schema_version'],key:batch})
        for key in ('steps','ingredients','available_replacements','replacement_roles','sources'):
            public_frames(key,payload.get(key,[]))
        alternative=payload.get('alternative_recipe')
        if alternative:
            frames.append({'schema_version':payload['schema_version'],
                'alternative_recipe':{'recipe_title':alternative['recipe_title']}})
            public_frames('alternative_steps',alternative['steps'])
            public_frames('alternative_ingredients',alternative['ingredients'])
    frame_cache=None
    if payload.get('schema_version')=='pre-cooking-public-v1':
        # Exact public frames only. Never cache a profile, raw frame or model
        # response; reuse the existing policy/model-bound hash/boolean handoff.
        from .substitution_discovery import clearance_key,cache_json
        from .substitution_search import PublicEvidenceCache
        frame_cache=PublicEvidenceCache()
    for frame in frames:
        frame_key=clearance_key(frame,inspector) if frame_cache is not None else None
        if frame_key and cache_json(frame_cache,frame_key)=={'approved':True}: continue
        try:
            allowed = inspector.inspect(deepcopy(frame))
        except Exception as exc:
            failure = InspectionUnavailable('required_meal_inspector_failed')
            failure.code = {'ReadTimeout':'inspector_read_timeout','ConnectTimeout':'inspector_connect_timeout',
                'ConnectionError':'inspector_connection_failed','ValueError':'inspector_invalid_response',
                'JSONDecodeError':'inspector_invalid_response'}.get(type(exc).__name__,'inspector_unavailable')
            raise failure from None
        if type(allowed) is not bool:
            raise InspectionUnavailable('required_meal_inspector_invalid')
        if not allowed:
            error = ValueError('meal_inspector_rejected')
            error.frame_kind = next((k for k in ('sources','steps','ingredients','available_replacements',
                'alternative_steps','alternative_ingredients','evidence') if k in frame), 'public_metadata')
            raise error
        if frame_key:
            from .integrations.cache import CacheUnavailable
            try: frame_cache.set(frame_key,b'{"approved":true}',300)
            except CacheUnavailable: pass
    if clearance:
        from .integrations.cache import CacheUnavailable
        try:cache.set(clearance,b'{"approved":true}',300)
        except CacheUnavailable:pass


def context_for_request(db, obj, *, catalog=None):
    from .lg_kini_repository import enabled,Repository,uid,obj as json_obj
    if enabled():
        from .lg_kini_catalog import family_context
        repo=Repository(db,obj.household_id)
        repo.members(obj.participant_ids)
        if obj.cooking_session_id is not None:
            row=db.execute('SELECT * FROM kini_private.cooking_sessions WHERE account_id=? AND id=?',
                (repo.account_id,uid(obj.cooking_session_id))).fetchone()
            if not row: raise PermissionError()
            draft=dict(row); draft['ingredients']=json_obj(draft['ingredients'],list)
            ref=json_obj(draft['recipe_ref'])
            return family_context(db,ref['id'],draft=draft)
        return family_context(db,obj.catalog_recipe_id)
    if obj.cooking_session_id is not None:
        from .cooking import _session
        draft = _session(db, obj.cooking_session_id)
        ids = {r[0] for r in db.execute('SELECT member_id FROM meal_session_participants WHERE session_id=?', (draft['meal_session_id'],))}
        if draft['household_id'] != obj.household_id or ids != set(obj.participant_ids):
            raise ValueError('조리안과 가구·참여자가 일치해야 합니다.')
        return meal_context(db, recipe_id=draft['recipe_id'], draft=draft)
    return meal_context(db, recipe_id=obj.recipe_id, catalog_recipe_id=obj.catalog_recipe_id,catalog=catalog)


def meal_context(db, *, recipe_id=None, catalog_recipe_id=None, draft=None,catalog=None):
    if (recipe_id is None) == (catalog_recipe_id is None):
        raise ValueError('메뉴를 하나 선택해 주세요.')
    nutrients = dict.fromkeys(NUTRIENTS)
    ingredients = []
    public_terms = []
    calculation_gaps = []
    tags = []
    if catalog_recipe_id is not None:
        catalog = catalog or service()
        item = catalog.read(db, 'mfds_recipe', 'recipe', catalog_recipe_id).item
        for nutrient, fact in item['nutrition'].items():
            if nutrient in nutrients and fact['basis_unit'] == 'serving':
                amount, basis = number(fact['amount']), number(fact['basis_amount'])
                if amount is not None and basis:
                    nutrients[nutrient] = round(amount / basis, 4)
        title, parts, steps = item['name'], item['ingredients_text'], item['steps']
        if item['servings'] is None: tags.append('recipe_total_servings_pending')
        if item['cook_time_minutes'] is None: tags.append('cook_time_pending')
        tags.append('structured_ingredients_pending')
        if hasattr(catalog, 'adjustment_ingredient_rows'):
            from .recipe_combinations import parse_ingredients
            public_rows = catalog.adjustment_ingredient_rows(db, item['release_id'], item['external_id'])
            public_terms = list(dict.fromkeys(term for r in public_rows
                if isinstance(r['ingredient_name'], str) and 1 <= len(r['ingredient_name']) <= 80
                for term in parse_ingredients(r['ingredient_name']).raw_terms))
            if any(r['mapping_status'] != 'reviewed' for r in public_rows):
                calculation_gaps.append('ingredient_mapping_unreviewed')
            if any(number(r['quantity_g']) is None for r in public_rows):
                calculation_gaps.append('ingredient_grams_missing')
        calculation_gaps.append('reviewed_nutrition_food_link_missing')
        if item['servings'] is None: calculation_gaps.append('recipe_total_servings_missing')
        provenance = {'source': item['source'], 'release_id': item['release_id'], 'recipe_external_id': item['external_id']}
    else:
        recipe = db.execute('SELECT * FROM recipes WHERE id=?', (recipe_id,)).fetchone()
        if not recipe: raise ValueError('레시피를 찾을 수 없습니다.')
        servings = number(recipe['servings'])
        rows = recipe_ingredient_rows(db, recipe_id)
        if draft is not None:
            servings = number(draft.get('planned_servings'))
            rows = []
            for entry in draft['ingredients']:
                row = db.execute('SELECT id,name,category FROM ingredients WHERE id=?', (entry['ingredient_id'],)).fetchone()
                if not row: raise ValueError('조리 재료를 확인해 주세요.')
                rows.append({**dict(row), 'quantity_g':entry['quantity_g']})
        provider = RecommendationNutritionProvider()
        weighted = []
        for i, row in enumerate(rows, 1):
            legacy = db.execute('''SELECT i.*,n.basis_amount_g,n.source_type AS nutrition_source,
                n.energy_kcal,n.protein_g,n.carbohydrate_g,n.fat_g,n.sodium_mg
                FROM ingredients i LEFT JOIN ingredient_nutrition n ON n.ingredient_id=i.id WHERE i.id=?''', (row['id'],)).fetchone()
            record = provider.get(db, row['id'], legacy)
            public_title = f'재료 {i}'
            if record and record.source == 'catalog_published':
                food = provider.catalog.read(db, 'mfds_nutrition', 'food', record.external_id).item
                public_title = food['name']
            quantity = number(row['quantity_g'])
            per_person = quantity / servings if quantity is not None and servings else None
            values = {n: number(record.values.get(n)) if record else None for n in NUTRIENTS}
            basis = number(record.values.get('basis_amount_g')) if record else None
            # Legacy provider values retain their explicit basis on the row.
            basis = basis or (number(legacy['basis_amount_g']) if legacy and record else None)
            entry = {'ingredient_code': f'ingredient_{i}', 'ingredient_id': row['id'],
                'display_name': row['name'], 'public_title': public_title,
                'category': row['category'] if row['category'] in {'protein','vegetable','grain','seasoning'} else 'unknown',
                'grams_per_serving': per_person, 'nutrients': values, 'basis_g': basis}
            entry['numeric_change_supported'] = bool(per_person is not None and basis and record and
                record.source in {'catalog_published','official_imported','verified_product'})
            ingredients.append(entry)
            weighted.append(entry)
            if legacy and legacy['source_type'] in ('demo', 'unknown'): tags.append('ingredient_provenance_pending')
        for n in NUTRIENTS:
            if weighted and all(e['nutrients'][n] is not None and e['basis_g'] and e['grams_per_serving'] is not None for e in weighted):
                nutrients[n] = round(sum(e['nutrients'][n] * e['grams_per_serving'] / e['basis_g'] for e in weighted), 4)
        # Internal names may be user-entered. Only public catalog labels leave.
        title = '재료 기반 공동 메뉴'
        parts = ', '.join(e['public_title'] for e in ingredients)
        steps = []
        provenance = {'source': 'internal_recipe_with_explicit_food_links'}
        if not servings: tags.append('recipe_total_servings_pending')
    if any(value is None for value in nutrients.values()): tags.append('nutrition_partially_pending')
    wire = {'recipe_title': title[:120], 'ingredients_text': parts[:1800],
        'steps': [step[:250] for step in steps[:4]],
        'nutrition_per_serving': nutrients,
        'ingredients': [{k: e[k] for k in ('ingredient_code','public_title','category','grams_per_serving','numeric_change_supported')} for e in ingredients]}
    return {'wire': wire, 'ingredients': ingredients, 'public_ingredient_terms': public_terms,
        'calculation_gaps': sorted(set(calculation_gaps)), 'tags': sorted(set(tags)), 'provenance': provenance,
        'display_recipe_title':item['name'] if catalog_recipe_id is not None else recipe['name']}


def profile_context(db, household_id, participant_ids):
    if len(participant_ids) != len(set(participant_ids)):
        raise ValueError('중복 참여자를 확인해 주세요.')
    people = members(db, household_id, participant_ids, include_physical_profile=True)
    if not people or len(people) != len(participant_ids):
        raise ValueError('참여자는 해당 가구의 구성원이어야 합니다.')
    today = datetime.now(ZoneInfo('Asia/Seoul')).date().isoformat()
    consumed_by_member={}
    target_ids=tuple(p['id'] for p in people if p['targets'])
    from .lg_kini_repository import enabled,Repository,meal_nutrition
    if enabled():
        for m in Repository(db,household_id).meals(today,today,participant_ids):
            if m['status']!='confirmed': continue
            facts=meal_nutrition(m['items'])
            totals=consumed_by_member.setdefault(m['member_id'],{})
            for n,v in facts.items():
                # One incomplete meal makes that day's nutrient unavailable.
                totals[n]=None if v is None or (n in totals and totals[n] is None) else totals.get(n,0)+v
    elif target_ids:
        marks=','.join('?' for _ in target_ids)
        for row in db.execute(f'''SELECT member_id,nutrient,SUM(amount) total
            FROM nutrition_intakes JOIN meal_record_items ON meal_record_items.id=record_item_id
            JOIN meal_records ON meal_records.id=record_id
            WHERE member_id IN ({marks}) AND substr(eaten_at,1,10)=? GROUP BY member_id,nutrient''',(*target_ids,today)):
            consumed_by_member.setdefault(row['member_id'],{})[row['nutrient']]=number(row['total'])
    wire = []
    for i, person in enumerate(people, 1):
        age = number(person.get('age'))
        height, weight = number(person.get('height_cm')), number(person.get('weight_kg'))
        bmi_band = None
        bmi_status = 'unavailable'
        if age is not None and age < 20:
            bmi_status = 'growth_reference_required'
        elif age is not None and height and weight and 30 <= height <= 300 and weight <= 700:
            bmi_band = interval(weight / (height / 100) ** 2, 5)
            bmi_status = 'adult_disclosure_band'
        consumed = consumed_by_member.get(person['id'],{})
        targets = {n: interval(value, WIDTH[n]) for n, value in person['targets'].items() if n in WIDTH and number(value) is not None}
        remaining = {n: interval(max(0, float(person['targets'][n]) - consumed[n]), WIDTH[n])
            if consumed.get(n) is not None else None for n in targets}
        wire.append({'participant_code': f'person_{i}', 'age_band': interval(age, 10),
            'bmi_band': bmi_band, 'bmi_status': bmi_status,
            'goal_codes': sorted(profile_goal_codes(person)),
            'daily_target_intervals': targets, 'recorded_remaining_intervals': remaining,
            'intake_coverage': 'recorded_only_not_complete_diet'})
    return people, wire


def known_food_conflict(db, person, food_names, ingredient_id=None):
    terms = set(person['allergies'])
    terms.update(c['value'] for c in person['constraints'] if c['kind'] == 'excluded_ingredient')
    from .lg_kini_repository import enabled
    if enabled():
        if person.get('allergy_status')=='unknown': return True
        if ingredient_id is not None:
            item=db.execute('SELECT name FROM public.ingredients WHERE id=?',(ingredient_id,)).fetchone()
            if item: food_names=[*food_names,item['name']]
        normalized=[str(n).replace(' ','').casefold() for n in food_names]
        from .allergen_terms import positive_match
        return any(positive_match(t,normalized) for t in terms if t)
    if ingredient_id is not None:
        item = db.execute('SELECT name,category FROM ingredients WHERE id=?', (ingredient_id,)).fetchone()
        if item: food_names = [*food_names, item['name'], item['category']]
        tags = {r[0] for r in db.execute('SELECT allergen_code FROM ingredient_allergen_tags WHERE ingredient_id=?', (ingredient_id,))}
        for term in list(terms):
            aliases = {r[0] for r in db.execute('SELECT allergen_code FROM allergen_aliases WHERE alias=?', (term,))}
            if tags & (aliases | {term}): return True
    for term in list(terms):
        aliases = [r[0] for r in db.execute('SELECT alias FROM allergen_aliases WHERE allergen_code=?', (term,))]
        terms.update(aliases)
    normalized = [str(name).replace(' ', '').casefold() for name in food_names]
    return any(term and any(term.replace(' ', '').casefold() in name for name in normalized) for term in terms)


LABELS = {'increase_vegetables':'채소 재료를 더 먹는 방법', 'increase_protein':'단백질 재료를 더 먹는 방법',
    'adjust_portion':'개인 배식량 조정', 'reduce_seasoning':'양념 사용량 줄이기',
    'limit_broth':'국물 섭취량을 따로 확인해 줄이기', 'dilute_taste':'물을 추가해 짠맛 조절', 'keep':'현재 구성 유지'}


def adjustments(db, obj, inspector, planner):
    context = context_for_request(db, obj)
    people, profiles = profile_context(db, obj.household_id, obj.participant_ids)
    bind_meal_preferences(db, context, people, profiles)
    from .recipe_combinations import CombinationIndex
    support=CombinationIndex(db).check(context)
    # An explicitly selected, approved published recipe already provides its
    # base preparation. Adjusting amounts of its existing ingredients does not
    # invent a new ingredient combination. New substitutes still need repeated
    # DB/external co-use evidence in substitution_discovery.
    from .lg_kini_repository import PUBLIC_RECIPE_SOURCES
    existing_public_recipe=context['provenance'].get('source') in PUBLIC_RECIPE_SOURCES
    support['existing_published_recipe']=existing_public_recipe
    if not support['supported'] and not existing_public_recipe:
        return {'status':'meal_combination_unverified','adjustments':[],'combination_support':support,
            'message':'다른 레시피에서 반복 사용된 재료 조합 근거가 부족해 개별 조정 제안을 보류합니다.'}
    meal=deepcopy(context['wire'])
    # Portion/ingredient adjustment needs the public ingredient list and known
    # nutrition, not a full cooking transcript. Inspect exactly this smaller
    # payload, then send the same fields to OpenAI.
    meal['steps']=[]
    from .recipe_combinations import parse_ingredients
    terms=parse_ingredients(meal['ingredients_text']).raw_terms
    meal['ingredients_text']=(', '.join(context.get('public_ingredient_terms') or terms) if context.get('public_ingredient_terms') or terms else meal['ingredients_text']).encode('utf-8')[:1200].decode('utf-8',errors='ignore')
    payload = {'schema_version': 'family-meal-v1', 'meal': meal, 'participants': profiles}
    inspect_payload(payload, inspector,reuse_approval=True)
    raw, _ = planner.family_adjustments(deepcopy(payload))
    output = FamilyAdjustments.model_validate(raw)
    if sum(len(p.actions) for p in output.adjustments)>8:
        raise ValueError('family_action_budget_exceeded')
    codes = [p.participant_code for p in output.adjustments]
    expected = {p['participant_code']: (person, p) for person, p in zip(people, profiles, strict=True)}
    if len(codes) != len(set(codes)) or set(codes) != set(expected):
        raise ValueError('family_participant_output_mismatch')
    mapping = {e['ingredient_code']: e for e in context['ingredients']}
    result = []
    for proposed in output.adjustments:
        person, profile = expected[proposed.participant_code]
        after = dict(context['wire']['nutrition_per_serving'])
        tags = set(context['tags']) | {'user_confirmation_required', 'recorded_intake_may_be_incomplete',
            'allergen_label_confirmation_required'}
        if profile['bmi_status'] == 'growth_reference_required': tags.add('child_bmi_reference_pending')
        elif profile['bmi_band'] is None: tags.add('bmi_information_pending')
        base_conflict = any(known_food_conflict(db, person, [e['public_title']], e['ingredient_id']) for e in context['ingredients'])
        base_conflict = base_conflict or known_food_conflict(db, person, [context['wire']['ingredients_text']])
        if base_conflict:
            tags.add('base_meal_allergen_or_exclusion_conflict')
        if not context['ingredients']: tags.add('allergen_label_confirmation_required')
        actions, seen = [], set()
        if any(a.kind == 'adjust_portion' for a in proposed.actions) and len(proposed.actions) != 1:
            raise ValueError('ambiguous_combined_portion_change')
        for action in proposed.actions:
            reasons = action.reason_codes
            if len(reasons) != len(set(reasons)):
                raise ValueError('duplicate_family_reason')
            if (action.delta_g is not None or action.portion_multiplier is not None) and not (set(profile['goal_codes']) - AWARENESS_GOALS or profile['daily_target_intervals']):
                raise ValueError('numeric_adjustment_without_goal_or_targets')
            if (('bmi_context' in reasons and profile['bmi_band'] is None) or
                ('age_context' in reasons and profile['age_band'] is None) or
                ('goal' in reasons and not profile['goal_codes']) or
                ('recorded_targets' in reasons and not profile['daily_target_intervals']) or
                ('preference' in reasons and not any(e['liked'] or e['disliked'] for e in profile['ingredient_preferences']))):
                raise ValueError('unsupported_family_reason')
            if action.kind == 'increase_protein' and 'protein_management' not in profile['goal_codes']:
                raise ValueError('protein_increase_without_explicit_goal')
            goals_used = action_goal_codes(action.kind, profile['goal_codes'])
            if action.kind not in {'keep'} and not goals_used:
                raise ValueError('family_action_goal_mismatch')
            entry = mapping.get(action.ingredient_code)
            if action.delta_g is not None and (not entry or not entry.get('numeric_change_supported') or not profile['daily_target_intervals']):
                raise ValueError('numeric_adjustment_without_verified_ingredient')
            ingredient_action = action.kind in {'increase_vegetables','increase_protein','reduce_seasoning'}
            if ingredient_action:
                category = {'increase_vegetables':'vegetable','increase_protein':'protein','reduce_seasoning':'seasoning'}[action.kind]
                name = entry['display_name'] if entry else action.ingredient_term
                if action.kind.startswith('increase_') and name and preference_matches(person, name, 'dislike'):
                    tags.add('disliked_ingredient_increase_blocked'); continue
                if (entry is None and action.ingredient_code is None and action.ingredient_term
                    and action.ingredient_term in (context.get('public_ingredient_terms') or terms)):
                    if food_category(action.ingredient_term) != category:
                        raise ValueError('unsupported_family_ingredient')
                    if action.delta_g is not None:
                        raise ValueError('numeric_adjustment_without_verified_ingredient')
                    if action.portion_multiplier is not None or action.ingredient_term in seen:
                        raise ValueError('unsupported_family_quantity')
                    seen.add(action.ingredient_term)
                    if known_food_conflict(db,person,[action.ingredient_term]):
                        tags.add('ingredient_constraint_conflict'); continue
                    if action.delta_g is not None and (action.delta_g == 0 or (action.delta_g > 0) != (action.kind != 'reduce_seasoning')):
                        raise ValueError('invalid_family_change_direction')
                    tags.update({'food_identity_confirmation_required','quantity_confirmation_required',
                        'culinary_suitability_confirmation_required','nutrition_effect_not_verified'})
                    after = dict.fromkeys(NUTRIENTS)
                    actions.append({**action.model_dump(),'label':LABELS[action.kind], 'ingredient_name':action.ingredient_term,
                        'goal_codes_used':goals_used, 'reason_text':' · '.join(GOAL_LABELS.get(g,g) for g in goals_used) +
                        (' · 좋아하는 재료 활용' if preference_matches(person, action.ingredient_term, 'like') else '')})
                    continue
                if not entry or action.ingredient_term is not None or entry['category'] != category or action.portion_multiplier is not None or action.ingredient_code in seen:
                    raise ValueError('unsupported_family_ingredient')
                seen.add(action.ingredient_code)
                if known_food_conflict(db, person, [entry['public_title']], entry['ingredient_id']):
                    tags.add('ingredient_constraint_conflict'); continue
                if action.delta_g is None:
                    tags.add('quantity_confirmation_required')
                    after = dict.fromkeys(NUTRIENTS)
                else:
                    if action.delta_g == 0 or (action.delta_g > 0) != (action.kind != 'reduce_seasoning'):
                        raise ValueError('invalid_family_change_direction')
                    if entry['grams_per_serving'] is None or entry['grams_per_serving'] + action.delta_g < 0:
                        raise ValueError('invalid_family_ingredient_quantity')
                    for n in NUTRIENTS:
                        value = entry['nutrients'][n]
                        after[n] = round(after[n] + value * action.delta_g / entry['basis_g'], 4) if after[n] is not None and value is not None and entry['basis_g'] else None
            elif action.kind == 'adjust_portion':
                if not context['ingredients'] or not all(e.get('numeric_change_supported') for e in context['ingredients']) or not profile['daily_target_intervals']:
                    raise ValueError('numeric_adjustment_without_verified_ingredient')
                if action.ingredient_code is not None or action.ingredient_term is not None or action.delta_g is not None or action.portion_multiplier is None:
                    raise ValueError('invalid_portion_change')
                if action.portion_multiplier >= 1:
                    raise ValueError('invalid_family_change_direction')
                after = {n: round(v * action.portion_multiplier, 4) if v is not None else None for n,v in after.items()}
            else:
                if action.ingredient_code is not None or action.ingredient_term is not None or action.delta_g is not None or action.portion_multiplier is not None:
                    raise ValueError('unsupported_family_quantity')
                if action.kind == 'limit_broth':
                    tags.add('broth_consumption_quantity_pending'); after = dict.fromkeys(NUTRIENTS)
                if action.kind == 'dilute_taste': tags.add('dilution_does_not_reduce_total_sodium')
            actions.append({**action.model_dump(), 'label': LABELS[action.kind],
                'ingredient_name': entry['display_name'] if entry else None,
                'goal_codes_used':goals_used, 'reason_text':
                    ('근거 있는 변경을 확정하기 어려워 현재 구성 유지' +
                        (' · 참고 목표: ' + ' · '.join(GOAL_LABELS.get(g,g) for g in goals_used) if goals_used else ''))
                    if action.kind == 'keep' else ' · '.join(GOAL_LABELS.get(g,g) for g in goals_used)})
        invalid = False
        for constraint in person['constraints']:
            if constraint['kind'] == 'meal_sodium_max_mg':
                limit = number(constraint['value'])
                if not limit or after['sodium_mg'] is None:
                    tags.add('sodium_limit_check_pending')
                    if not limit: invalid=True
                elif after['sodium_mg'] > limit: invalid = True; tags.add('sodium_limit_exceeded')
            elif constraint['kind'] != 'excluded_ingredient':
                invalid=True; tags.add('unsupported_constraint_review_required')
        if invalid or base_conflict: actions = []; after = dict.fromkeys(NUTRIENTS)
        if not actions:
            after = dict.fromkeys(NUTRIENTS)
        changed = any(a['kind'] not in {'keep','dilute_taste'} for a in actions)
        gaps = list(context.get('calculation_gaps', [])) if changed and any(v is None for v in after.values()) else []
        if any(a['kind'] in {'increase_vegetables','increase_protein','reduce_seasoning','limit_broth'} and
            a['delta_g'] is None for a in actions): gaps.append('confirmed_change_quantity_missing')
        if not actions: gaps.append('supported_adjustment_unavailable')
        if after['sugar_g'] is None: gaps.append('sugar_nutrition_missing')
        if any(after[n] is None and n != 'sugar_g' for n in NUTRIENTS) and not gaps:
            gaps.append('ingredient_nutrition_missing')
        if any(v is None for v in after.values()): tags.add('nutrition_partially_pending')
        result.append({'member_id': person['id'], 'actions': actions,
            'basis': {k: profile[k] for k in ('age_band','bmi_band','bmi_status','goal_codes')},
            'nutrition_per_serving_before': dict(context['wire']['nutrition_per_serving']),
            'nutrition_delta': {n: round(after[n] - context['wire']['nutrition_per_serving'][n], 4)
                if after[n] is not None and context['wire']['nutrition_per_serving'][n] is not None else None for n in NUTRIENTS},
            'calculation_gaps': sorted(set(gaps)),
            'calculation_message': ('계산 대기: ' + ' · '.join(GAP_LABELS.get(g,'재료별 영양 자료') for g in sorted(set(gaps)))) if gaps else '연결된 자료로 계산한 1인분 영양입니다.',
            'nutrition_status': 'pending' if all(v is None for v in after.values()) else
                'partially_available' if any(v is None for v in after.values()) else 'calculated',
            'nutrition_per_serving_after': after, 'tags': sorted(tags), 'requires_confirmation': True})
    return {'status': 'adjustments_proposed', 'adjustments': result, 'context_tags': context['tags'],
        'combination_support':support,
        'provenance': context['provenance'], 'source': 'langchain_openai',
        'message': '같은 메뉴의 개인별 배식·재료 조정 제안입니다. 실제 분량을 확인하기 전에는 조리안이나 섭취 기록을 바꾸지 않습니다.'}
