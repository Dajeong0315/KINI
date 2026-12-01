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
    'nutrition_balance', 'child_custom_diet', 'senior_healthy_diet', 'sodium_management'})
REASONS = ('time_fit', 'nutrient_support', 'inventory_use', 'preference_fit', 'variety')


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


class CandidateFacts(StrictModel):
    candidate_code: str = Field(pattern=r'^candidate_[1-9][0-9]*$')
    cook_time_minutes: int = Field(gt=0, le=600)
    nutrition_per_serving: NutrientFacts
    stock: Literal['complete', 'purchase_required']
    disliked_matches: int = Field(ge=0)
    recent_meals_7d: int = Field(ge=0)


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


def prepare_payload(request, result, inspector):
    if _unsafe_source_field(request):
        raise ValueError('private_source_rejected')
    people = result.get('profile_snapshot', [])
    categories = local_profile_categories(people)
    goals = sorted({p['value'] for person in people for p in person.get('preferences', [])
                    if p.get('value') in GOALS and p.get('kind') != 'dislike'})
    candidates = []
    for index, candidate in enumerate(result['recommendations'], 1):
        facts = candidate['ranking_facts']
        candidates.append({'candidate_code': f'candidate_{index}',
            'cook_time_minutes': candidate['cook_time_minutes'],
            'nutrition_per_serving': {key: float(candidate['nutrition_per_serving'][key])
                                    for key in NutrientFacts.model_fields},
            'stock': 'purchase_required' if candidate['purchase_missing_g'] else 'complete',
            'disliked_matches': facts['disliked_matches'], 'recent_meals_7d': facts['recent_meals_7d']})
    payload = RankingPayload.model_validate({'schema_version': 'private-ranking-v1',
        'meal_type': request['meal_type'], 'cook_time_limit_minutes': request.get('cook_time_limit_minutes'),
        'purchase_allowed': bool(request.get('purchase_allowed', False)),
        'goal_codes': goals, 'candidates': candidates,
        'participant_context': [{'participant_code': f'person_{i}',
            'age_band_start': category['age_band_start'], 'bmi_interval_start': category['bmi_interval_start'],
            'bmi_reference_pending': category['age_band_start'] is not None and category['age_band_start'] < 20,
            'goal_codes': sorted({p['value'] for p in person.get('preferences', [])
                if p.get('kind') == 'strategy' and p.get('value') in GOALS})}
            for i,(person,category) in enumerate(zip(people,categories,strict=True),1)]}).model_dump()
    if set(payload['goal_codes']) - GOALS or _contains_forbidden(payload):
        raise ValueError('private_payload_rejected')
    if inspector is None:
        raise InspectionUnavailable('required_inspector_missing')
    try:
        decision = inspector.inspect(deepcopy(payload))
    except Exception:
        raise InspectionUnavailable('required_inspector_failed') from None
    if type(decision) is not bool:
        raise InspectionUnavailable('required_inspector_invalid')
    if decision is not True:
        raise ValueError('required_inspector_rejected')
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
        if facts['disliked_matches'] and any(row['disliked_matches'] == 0 for row in payload['candidates']):
            raise ValueError('avoidable_disliked_candidate')
        if payload['cook_time_limit_minutes'] is not None and facts['cook_time_minutes'] > payload['cook_time_limit_minutes']:
            raise ValueError('time_constraint_violated')
        if not payload['purchase_allowed'] and facts['stock'] != 'complete':
            raise ValueError('inventory_constraint_violated')
        messages = []
        for reason in entry.reason_codes:
            if reason == 'preference_fit':
                if facts['disliked_matches']: raise ValueError('unsupported_preference_reason')
                messages.append('선택한 가족의 등록된 비선호 재료와 일치하지 않습니다.')
            elif reason == 'variety':
                if facts['recent_meals_7d']: raise ValueError('unsupported_variety_reason')
                messages.append('최근 7일의 기록된 식사에서 같은 메뉴가 확인되지 않았습니다.')
            elif reason == 'inventory_use':
                if facts['stock'] != 'complete': raise ValueError('unsupported_inventory_reason')
                messages.append('현재 검증된 재고 조건을 통과했습니다.')
            elif reason == 'time_fit':
                messages.append(f"확인된 조리 시간은 {facts['cook_time_minutes']}분입니다.")
            elif reason == 'nutrient_support':
                if not payload['goal_codes']: raise ValueError('unsupported_nutrition_reason')
                messages.append('설정된 식사 목표와 공개 영양 수치를 비교해 선택한 후보입니다. 목표 충족을 보장하지 않습니다.')
        selected = deepcopy(candidate)
        if facts['disliked_matches']:
            selected['warnings'] = [*selected.get('warnings', []), '등록된 비선호 재료가 포함된 후보입니다.']
            selected['requires_confirmation'] = True
        chosen.append(selected)
        explanations.append({'recipe_id': candidate['recipe_id'], 'reason': ' '.join(messages),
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
