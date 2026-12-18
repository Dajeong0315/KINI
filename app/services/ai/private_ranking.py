"""Small disclosure contract for model ranking; never serialize raw profiles.

Categories reduce disclosure, but do not establish legal anonymization. Clinical
restrictions must already be confirmed locally; no diagnosis or BMI prescription
is inferred here.
"""
from copy import deepcopy
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .privacy_gateway import _contains_forbidden, _unsafe_source_field


GOALS = frozenset({'protein_management', 'weight_management', 'inventory_efficiency',
    'nutrition_balance', 'child_custom_diet', 'senior_healthy_diet', 'sodium_management',
    'carbohydrate_control', 'carbohydrate_awareness', 'sodium_awareness', 'vegetable_intake', 'fiber_intake'})
REASONS = ('time_fit', 'nutrient_support', 'inventory_use', 'preference_fit', 'variety')
AWARENESS_GOALS = frozenset({'carbohydrate_awareness', 'sodium_awareness'})


class InspectionUnavailable(RuntimeError):
    pass


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class NutrientFacts(StrictModel):
    energy_kcal: float = Field(ge=0, le=100000)
    protein_g: float = Field(ge=0, le=100000)
    carbohydrate_g: float = Field(ge=0, le=100000)
    fat_g: float = Field(ge=0, le=100000)
    sodium_mg: float = Field(ge=0, le=100000)
    fiber_g: float | None = Field(default=None, ge=0, le=100000)


class CandidateFacts(StrictModel):
    candidate_code: str = Field(pattern=r'^candidate_[1-9][0-9]*$')
    cook_time_minutes: int | None = Field(gt=0, le=600)
    nutrition_per_serving: NutrientFacts
    stock: Literal['complete', 'purchase_required', 'unverified']
    disliked_matches: int = Field(ge=0)
    liked_matches: int = Field(default=0, ge=0)
    inventory_matches: int = Field(default=0, ge=0)
    vegetable_ingredient_mentions: int = Field(default=0, ge=0)
    menu_role: Literal['main', 'side', 'soup', 'other', 'dessert', 'bread', 'drink', 'condiment'] = 'other'
    recent_meals_7d: int = Field(ge=0)
    history_known: bool = True
    required_ingredients_verified: bool = True
    storage_age_days: int = Field(default=0, ge=0)
    weekly_fit_score: float = Field(default=0, ge=-100000, le=100000)
    weekly_nutrients_compared: int = Field(default=0, ge=0, le=7)
    learned_preference_score: float = Field(default=0., ge=-15, le=15)
    taste_fit_score: float = Field(default=0., ge=-1, le=1)
    recurring_weekly: bool = False


class RankingParticipant(StrictModel):
    participant_code: str = Field(pattern=r'^person_[1-9][0-9]*$')
    age_band_start: int | None = Field(ge=0, le=130)
    bmi_interval_start: float | None = Field(ge=0)
    bmi_reference_pending: bool
    goal_codes: list[str]


class RankingPayload(StrictModel):
    schema_version: Literal['private-ranking-v1']
    meal_type: Literal['breakfast', 'lunch', 'dinner', 'snack']
    cook_time_limit_minutes: int | None = Field(gt=0, le=600)
    purchase_allowed: bool
    goal_codes: list[str]
    participant_context: list[RankingParticipant] = Field(default_factory=list, max_length=8)
    candidates: list[CandidateFacts] = Field(min_length=1, max_length=24)
    weekly_nutrition_directions: list[Literal['protein_g:increase', 'fiber_g:increase', 'sodium_mg:decrease', 'sugar_g:decrease']] = Field(default_factory=list, max_length=4)


# Public, constant field names only: no participant facts or request values.
RANKING_INSPECTION_SCHEMA = {
    'request_columns': [k for k in RankingPayload.model_fields if k not in {'participant_context','candidates'}],
    'participant_columns': list(RankingParticipant.model_fields),
    'candidate_columns': list(CandidateFacts.model_fields),
    'nutrient_columns': list(NutrientFacts.model_fields),
}


class RankedItem(StrictModel):
    candidate_code: str
    reason_codes: list[Literal['time_fit', 'nutrient_support', 'inventory_use', 'preference_fit', 'variety']] = Field(min_length=1, max_length=5)


class RankedSelection(StrictModel):
    recommendations: list[RankedItem] = Field(min_length=1, max_length=3)


def local_profile_categories(people):
    """Disclosure bins, not diagnoses or a child growth-chart assessment.

    Five-unit BMI intervals are disclosure buckets, not normal/obese diagnoses.
    Raw measurements and original diagnoses are not included in these bins.
    """
    result = []
    for person in people:
        age = person.get('age')
        age_band = int(age // 10) * 10 if type(age) in (int, float) and math.isfinite(age) and 0 <= age <= 130 else None
        height, weight = person.get('height_cm'), person.get('weight_kg')
        bmi_band = None
        if (type(age) in (int, float) and math.isfinite(age) and age >= 20 and
            all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in (height, weight))):
            bmi = weight / (height / 100) ** 2
            bmi_band = math.floor(bmi / 5) * 5
        # Confirmed dietary constraints carry meaning; disease text never maps
        # itself to a clinical prescription or an externally disclosed label.
        result.append({'age_band_start': age_band, 'bmi_interval_start': bmi_band,
            'confirmed_constraint_kinds': sorted({c['kind'] for c in person.get('constraints', [])
                if c.get('kind') in {'meal_sodium_max_mg', 'excluded_ingredient'}})})
    return result


def profile_goal_codes(person):
    """Coarse comparison interests, never clinical targets or diagnoses.

    The user's demo condition labels only enable nutrient awareness. No
    disease-specific intake cutoff or treatment recommendation is inferred.
    """
    aliases = {'balanced_nutrition':'nutrition_balance', 'weight_energy_management':'weight_management',
        '균형 잡힌 식사':'nutrition_balance', '영양 균형':'nutrition_balance',
        '단백질 관리':'protein_management', '단백질 섭취 늘리기':'protein_management',
        '체중 관리':'weight_management', '체중·열량 관리':'weight_management',
        '나트륨 관리':'sodium_management', '나트륨 줄이기':'sodium_management',
        '탄수화물 섭취 줄이기':'carbohydrate_control', '채소 섭취 확대':'vegetable_intake',
        '채소 섭취 늘리기':'vegetable_intake', '식이섬유 섭취 확대':'fiber_intake'}
    values=[person.get('diet_goal'), *(p.get('value') for p in person.get('preferences', [])
                                     if p.get('kind') in {'strategy','nutrition_goal'})]
    goals={aliases.get(value,value) for value in values if isinstance(value,str)
           and aliases.get(value,value) in GOALS}
    if person.get('health_status') == 'declared':
        awareness = {'diabetes': 'carbohydrate_awareness', 'hypertension': 'sodium_awareness'}
        goals.update(awareness[c['condition_code']] for c in person.get('health_conditions', [])
                     if isinstance(c, dict) and isinstance(c.get('condition_code'), str)
                     and c['condition_code'] in awareness)
    elif person.get('health_status') != 'none':
        for p in person.get('preferences', []):
            if p.get('kind') == 'health_condition':
                if p.get('value') in ('당뇨', '당뇨병'): goals.add('carbohydrate_awareness')
                if p.get('value') == '고혈압': goals.add('sodium_awareness')
    return goals


def _inspection_number(value):
    # JSON numbers keep their exact value; never round a fractional quantity.
    return int(value) if type(value) is float and value.is_integer() else value


def valid_inspection_frame(frame):
    """Revalidate the lossless wire frame before local inference, not a clearance.

    Unknown fields must not be ignored by an LLM interpreting a tabular schema.
    All valid frames still require the unchanged local model's fresh approval.
    """
    try:
        common = {'inspection_schema','shared_columns','shared_values','candidate_count',
                  'candidate_columns','candidate_rows'}
        header = {'request_values','participant_rows'}
        if set(frame) not in (common | header, common | {'schema_version'}): return False
        if frame['inspection_schema'] != RANKING_INSPECTION_SCHEMA: return False
        columns = RANKING_INSPECTION_SCHEMA['candidate_columns']
        shared, varying = frame['shared_columns'], frame['candidate_columns']
        if not isinstance(shared,list) or not isinstance(varying,list): return False
        if any(type(i) is not int for i in shared + varying): return False
        if sorted(shared + varying) != list(range(len(columns))): return False
        if len(shared) != len(frame['shared_values']): return False
        count, rows = frame['candidate_count'], frame['candidate_rows']
        if type(count) is not int or not 1 <= count <= 4 or len(rows) != count: return False
        candidates = []
        for row in rows:
            if not isinstance(row,list) or len(row) != len(varying): return False
            candidate = {**dict(zip((columns[i] for i in shared),frame['shared_values'],strict=True)),
                         **dict(zip((columns[i] for i in varying),row,strict=True))}
            facts = candidate['nutrition_per_serving']
            if not isinstance(facts,list) or len(facts) != len(NutrientFacts.model_fields): return False
            candidate['nutrition_per_serving'] = dict(zip(NutrientFacts.model_fields,facts,strict=True))
            candidates.append(CandidateFacts.model_validate(candidate).model_dump())
        if 'schema_version' in frame:
            return frame['schema_version'] == 'private-ranking-v1'
        request = dict(zip(RANKING_INSPECTION_SCHEMA['request_columns'],frame['request_values'],strict=True))
        people = [dict(zip(RANKING_INSPECTION_SCHEMA['participant_columns'],row,strict=True))
                  for row in frame['participant_rows']]
        payload = RankingPayload.model_validate({**request,'participant_context':people,'candidates':candidates}).model_dump()
        if payload['schema_version'] != 'private-ranking-v1': return False
        if set(payload['goal_codes']) - GOALS or _contains_forbidden(payload): return False
        for person in payload['participant_context']:
            if set(person['goal_codes']) - GOALS: return False
            if person['age_band_start'] is not None and person['age_band_start'] % 10: return False
            if person['bmi_interval_start'] is not None and person['bmi_interval_start'] % 5: return False
        return True
    except (KeyError,TypeError,ValueError):
        return False


def prepare_payload(request, result, inspector):
    if _unsafe_source_field(request):
        raise ValueError('private_source_rejected')
    people = result.get('profile_snapshot', [])
    categories = local_profile_categories(people)
    goals = sorted(set().union(*(profile_goal_codes(person) for person in people)))
    focus_goals = {'higher_protein':'protein_management','higher_fiber':'fiber_intake',
        'lower_sodium':'sodium_management','lower_carbohydrate':'carbohydrate_control'}
    goals = sorted(set(goals) | {focus_goals[g] for g in request.get('nutrition_focus', [])})
    candidates = []
    for index, candidate in enumerate(result['recommendations'], 1):
        facts = candidate['ranking_facts']
        candidates.append({'candidate_code': f'candidate_{index}',
            'cook_time_minutes': candidate['cook_time_minutes'],
            'nutrition_per_serving': {key: (float(candidate['nutrition_per_serving'][key]) if candidate['nutrition_per_serving'].get(key) is not None else None)
                                    for key in NutrientFacts.model_fields},
            'stock': candidate.get('stock_status') or ('purchase_required' if candidate['purchase_missing_g'] else 'complete'),
            'disliked_matches': facts['disliked_matches'], 'liked_matches': facts.get('liked_matches', 0),
            'inventory_matches': facts.get('inventory_matches', 0),
            'vegetable_ingredient_mentions': facts.get('vegetable_ingredient_mentions', 0),
            'menu_role': facts.get('menu_role', 'other'),
            'recent_meals_7d': facts['recent_meals_7d'], 'history_known': facts.get('history_known', True),
            'required_ingredients_verified': candidate.get('required_ingredients_verified', not request.get('required_ingredients')),
            **{key: facts.get(key, 0) for key in ('storage_age_days','weekly_fit_score','weekly_nutrients_compared')},
            'learned_preference_score': float(facts.get('learned_preference_score',0)),
            'taste_fit_score': facts.get('taste_fit_score', 0.),
            'recurring_weekly': facts.get('recurring_weekly',False)})
    payload = RankingPayload.model_validate({'schema_version': 'private-ranking-v1',
        'meal_type': request['meal_type'], 'cook_time_limit_minutes': request.get('cook_time_limit_minutes'),
        'purchase_allowed': bool(request.get('purchase_allowed', False)),
        'goal_codes': goals, 'candidates': candidates,
        'weekly_nutrition_directions': [row['nutrient'] + ':' + row['direction']
            for row in result.get('weekly_nutrition_directions', [])],
        'participant_context': [{'participant_code': f'person_{i}',
            'age_band_start': category['age_band_start'], 'bmi_interval_start': category['bmi_interval_start'],
            'bmi_reference_pending': category['age_band_start'] is not None and category['age_band_start'] < 20,
            'goal_codes': sorted(profile_goal_codes(person))}
            for i,(person,category) in enumerate(zip(people,categories,strict=True),1)]}).model_dump()
    if set(payload['goal_codes']) - GOALS or _contains_forbidden(payload):
        raise ValueError('private_payload_rejected')
    if inspector is None:
        raise InspectionUnavailable('required_inspector_missing')
    # Lossless tabular encoding for the local inspector: every field name and
    # value is inspected, without repeating the same twelve keys for every row.
    # The external payload stays unchanged and strictly validated above.
    inspection = {
        'request_values': [deepcopy(payload[k]) for k in RANKING_INSPECTION_SCHEMA['request_columns']],
        'participant_rows': [[_inspection_number(person[k]) for k in RANKING_INSPECTION_SCHEMA['participant_columns']]
                             for person in payload['participant_context']],
    }
    columns = list(CandidateFacts.model_fields)
    nutrient_columns = list(NutrientFacts.model_fields)
    frames = []
    for offset in range(0, len(payload['candidates']), 4):
        # The normal four-candidate request fits in one complete frame. Do not
        # pay for a separate model generation for its header and each pair.
        # Larger pools remain bounded; the inspector still rejects truncation.
        batch = payload['candidates'][offset:offset+4]
        # Common facts are still inspected, once with their full field names.
        # Factoring them out preserves every row while avoiding repeated tokens.
        shared = {k: _inspection_number(deepcopy(batch[0][k])) for k in columns
                  if len(batch) > 1 and k != 'nutrition_per_serving'
                  and all(candidate[k] == batch[0][k] for candidate in batch)}
        varying = [k for k in columns if k not in shared]
        frames.append({'inspection_schema': deepcopy(RANKING_INSPECTION_SCHEMA),
            **(inspection if offset == 0 else {'schema_version': payload['schema_version']}),
            'shared_columns': [columns.index(k) for k in shared],
            'shared_values': list(shared.values()),
            'candidate_count': len(batch),
            'candidate_columns': [columns.index(k) for k in varying],
            'candidate_rows': [[([_inspection_number(candidate[k][n]) for n in nutrient_columns]
                                if k == 'nutrition_per_serving' else _inspection_number(candidate[k])) for k in varying]
                               for candidate in batch]})
    try:
        if len(payload['participant_context']) >= 3 and getattr(inspector, 'requires_request_prime', True):
            prime = getattr(inspector, 'prime', None)
            if callable(prime): prime()
        for frame in frames:
            decision = inspector.inspect(deepcopy(frame))
            if type(decision) is not bool:
                raise InspectionUnavailable('required_inspector_invalid')
            if decision is not True:
                raise ValueError('required_inspector_rejected')
    except (InspectionUnavailable, ValueError):
        raise
    except Exception as exc:
        failure = InspectionUnavailable('required_inspector_failed')
        failure.code = {'ReadTimeout':'inspector_read_timeout', 'ConnectTimeout':'inspector_connect_timeout',
            'ConnectionError':'inspector_connection_failed'}.get(type(exc).__name__, 'inspector_unavailable')
        raise failure from None
    return payload


def apply_selection(result, payload, selection):
    """Use the model order, while rejecting invented IDs/reasons/unsafe facts."""
    selection = RankedSelection.model_validate(selection)
    entries = selection.recommendations
    codes = [entry.candidate_code for entry in entries]
    if len(codes) != len(set(codes)):
        raise ValueError('duplicate_model_candidate')
    mapping = {row['candidate_code']: (row, candidate)
               for row, candidate in zip(payload['candidates'], result['recommendations'], strict=True)}
    chosen, explanations = [], []
    for entry in entries:
        if entry.candidate_code not in mapping or len(entry.reason_codes) != len(set(entry.reason_codes)):
            raise ValueError('unknown_model_candidate_or_reason')
        facts, candidate = mapping[entry.candidate_code]
        if not facts['required_ingredients_verified']:
            raise ValueError('required_ingredient_not_verified')
        if payload['cook_time_limit_minutes'] is not None and (facts['cook_time_minutes'] is None or facts['cook_time_minutes'] > payload['cook_time_limit_minutes']):
            raise ValueError('time_constraint_violated')
        if not payload['purchase_allowed'] and facts['stock'] != 'complete':
            raise ValueError('inventory_constraint_violated')
        messages = []
        for reason in entry.reason_codes:
            if reason == 'preference_fit':
                if facts['disliked_matches'] or facts['learned_preference_score'] < 0 or facts.get('taste_fit_score', 0) < 0:
                    raise ValueError('unsupported_preference_reason')
                messages.append('최근 두 완료 주에 매주 먹은 메뉴를 참고했습니다.' if facts['recurring_weekly'] else
                    '선택한 가족의 취향을 참고했습니다.' if facts['learned_preference_score'] > 0 or facts.get('taste_fit_score', 0) > 0 else
                    '선택한 가족의 등록된 비선호 재료와 일치하지 않습니다.')
            elif reason == 'variety':
                if facts['recent_meals_7d'] or not facts['history_known']: raise ValueError('unsupported_variety_reason')
                messages.append('최근 7일의 기록된 식사에서 같은 메뉴가 확인되지 않았습니다.')
            elif reason == 'inventory_use':
                if facts['stock'] == 'complete': messages.append('현재 검증된 재고 조건을 통과했습니다.')
                elif facts['inventory_matches']:
                    messages.append('보유 재료와 이름이 일치하는 메뉴입니다. 실제 분량·제품은 확인이 필요합니다.')
                else: raise ValueError('unsupported_inventory_reason')
            elif reason == 'time_fit':
                if facts['cook_time_minutes'] is None: raise ValueError('unsupported_time_reason')
                messages.append(f"확인된 조리 시간은 {facts['cook_time_minutes']}분입니다.")
            elif reason == 'nutrient_support':
                if not payload['goal_codes'] and not (payload.get('weekly_nutrition_directions') and facts['weekly_nutrients_compared']): raise ValueError('unsupported_nutrition_reason')
                messages.append('등록 목표 또는 최근 7일의 기록상 보완 방향과 영양 수치를 비교했습니다. 미기록 식사와 실제 영양 부족 여부는 판단하지 않습니다.')
        selected = deepcopy(candidate)
        if facts['disliked_matches']:
            selected['warnings'] = [*selected.get('warnings', []), '등록된 비선호 재료가 포함된 후보입니다.']
            selected['requires_confirmation'] = True
        chosen.append(selected)
        explanations.append({'recipe_id': candidate['recipe_id'], 'catalog_recipe_id': candidate.get('catalog_recipe_id'), 'reason': ' '.join(messages),
                             'reason_codes': entry.reason_codes})
    updated = dict(result)
    updated['recommendations'] = chosen
    updated['warnings'] = sorted({w for candidate in chosen for w in candidate.get('warnings', [])})
    updated['requires_confirmation'] = any(c.get('requires_confirmation') for c in chosen)
    updated['data_quality'] = ('demo_data' if any(c.get('data_quality') == 'demo_data' for c in chosen)
                               else 'confirmation_required' if updated['requires_confirmation'] else 'verified')
    updated['ranking_source'] = 'langchain_openai'
    updated['ai_explanation'] = {'summary': '가족 조건과 검증된 DB 후보를 비교한 순위입니다.',
                                'candidate_explanations': explanations, 'source': 'validated_model_selection'}
    updated['explanation'] = updated['ai_explanation']['summary']
    return updated
