"""Only goal codes, temporary candidate codes and public nutrition cross the wire."""
from copy import deepcopy
from typing import Literal
from pydantic import Field
from .private_ranking import StrictModel, NutrientFacts
from .privacy_gateway import _contains_forbidden

Goal = Literal['higher_protein', 'lower_carbohydrate', 'lower_sodium', 'compare']


class SubstituteFacts(StrictModel):
    candidate_code: str = Field(pattern=r'^candidate_[1-9][0-9]*$')
    nutrition_per_serving: NutrientFacts


class SubstitutionPayload(StrictModel):
    schema_version: Literal['private-substitution-v1']
    goal: Goal
    original_nutrition_per_serving: NutrientFacts
    candidates: list[SubstituteFacts] = Field(min_length=1, max_length=24)


class SubstitutionSelection(StrictModel):
    candidate_codes: list[str] = Field(min_length=1, max_length=3)


def rank_candidates(result, before, goal, inspector, ranker):
    pool = result['candidates']
    payload = SubstitutionPayload.model_validate({'schema_version': 'private-substitution-v1',
        'goal': goal, 'original_nutrition_per_serving': before,
        'candidates': [{'candidate_code': f'candidate_{i}',
            'nutrition_per_serving': c['nutrition_per_serving']} for i, c in enumerate(pool, 1)]}).model_dump()
    if _contains_forbidden(payload) or inspector.inspect(deepcopy(payload)) is not True:
        raise ValueError('substitution_privacy_rejected')
    output, _ = ranker.rank_substitutions(deepcopy(payload))
    codes = SubstitutionSelection.model_validate(output).candidate_codes
    mapping = {f'candidate_{i}': c for i, c in enumerate(pool, 1)}
    if len(set(codes)) != len(codes) or any(code not in mapping for code in codes):
        raise ValueError('substitution_model_selection_rejected')
    result = dict(result)
    result['candidates'] = [deepcopy(mapping[code]) for code in codes]
    result['ranking_source'] = 'langchain_openai'
    return result
