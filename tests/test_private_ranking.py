from copy import deepcopy
import json
import pytest

from app.services.ai.private_ranking import prepare_payload, apply_selection, local_profile_categories, InspectionUnavailable
from app.services.ai.substitution_ranking import rank_candidates


class Inspector:
    def inspect(self, payload): return True


@pytest.fixture
def rules():
    nutrients = dict(energy_kcal=100., protein_g=10., carbohydrate_g=5., fat_g=1., sodium_mg=20.)
    return {'status': 'recommendations_available', 'profile_snapshot': [{'name': 'sensitive-person',
        'age': 47, 'height_cm': 170., 'weight_kg': 80., 'preferences': [{'kind': 'strategy', 'value': 'protein_management'}]}],
        'recommendations': [{'recipe_id': i, 'name': f'private-label-{i}', 'cook_time_minutes': 15,
            'nutrition_per_serving': nutrients, 'purchase_missing_g': 0,
            'ranking_facts': {'disliked_matches': 0, 'recent_meals_7d': 0},
            'warnings': [], 'requires_confirmation': False, 'data_quality': 'verified'} for i in (1, 2)]}


REQUEST = {'household_id': 12, 'participant_ids': [98], 'meal_type': 'dinner', 'purchase_allowed': False}


def test_only_allowlisted_numeric_facts_and_categories_reach_inspector(rules):
    class MutatingInspector:
        def inspect(self, payload):
            wire = json.dumps(payload)
            assert all(s not in wire for s in ('sensitive-person', 'height_cm', 'weight_kg', 'private-label', 'household_id', 'member_id'))
            payload['goal_codes'].append('tampered')
            return True
    payload = prepare_payload(REQUEST, rules, MutatingInspector())
    assert payload['goal_codes'] == ['protein_management']
    assert local_profile_categories(rules['profile_snapshot'])[0]['age_band_start'] == 40


@pytest.mark.parametrize('inspector', [None, type('Deny', (), {'inspect': lambda *_: False})(),
    type('Malformed', (), {'inspect': lambda *_: 'true'})()])
def test_required_ollama_cannot_be_skipped(rules, inspector):
    with pytest.raises((ValueError, InspectionUnavailable)): prepare_payload(REQUEST, rules, inspector)


def test_model_order_is_used_and_invented_or_duplicate_candidates_rejected(rules):
    payload = prepare_payload(REQUEST, rules, Inspector())
    output = {'recommendations': [{'candidate_code': 'candidate_2', 'reason_codes': ['preference_fit']},
        {'candidate_code': 'candidate_1', 'reason_codes': ['variety']}]}
    before = deepcopy(rules)
    result = apply_selection(rules, payload, output)
    assert [c['recipe_id'] for c in result['recommendations']] == [2, 1]
    assert rules == before
    for code in ('candidate_99', 'candidate_1'):
        output['recommendations'][0]['candidate_code'] = code
        with pytest.raises(ValueError): apply_selection(rules, payload, output)


def test_disliked_candidate_cannot_displace_available_non_disliked(rules):
    rules['recommendations'][0]['ranking_facts']['disliked_matches'] = 1
    payload = prepare_payload(REQUEST, rules, Inspector())
    with pytest.raises(ValueError):
        apply_selection(rules, payload, {'recommendations': [{'candidate_code': 'candidate_1', 'reason_codes': ['time_fit']}]})


def test_substitution_ranking_uses_only_scoped_numeric_candidates(rules):
    facts = rules['recommendations'][0]['nutrition_per_serving']
    result = {'candidates': [{'ingredient_id': 99, 'name': 'private label', 'nutrition_per_serving': facts}]}
    class Ranker:
        def rank_substitutions(self, payload):
            assert 'private label' not in json.dumps(payload) and 'ingredient_id' not in json.dumps(payload)
            return {'candidate_codes': ['candidate_1']}, {}
    assert rank_candidates(result, facts, 'higher_protein', Inspector(), Ranker())['candidates'] == result['candidates']
