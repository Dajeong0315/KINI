"""Explicit paid synthetic smoke. No profile/DB data or raw output is printed.

Run manually in an isolated reviewed release with protected runtime environment.
Calls real Ollama and OpenAI twice; uses the configured persistent usage ledger.
Does not change a service, deployment pointer, schema, inventory or recipe data.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.ai.private_ranking import prepare_payload, apply_selection
from app.services.ai.langchain_ranker import LangChainRanker
from app.services.ai.runtime_inspector import OllamaPrivacyInspector
from app.services.ai.substitution_ranking import rank_candidates


def verify():
    inspector, ranker = OllamaPrivacyInspector(timeout=10), LangChainRanker()
    base = dict(energy_kcal=250., protein_g=10., carbohydrate_g=30., fat_g=5., sodium_mg=100.)
    pool = [{'recipe_id': i, 'cook_time_minutes': 20, 'nutrition_per_serving': dict(base, protein_g=protein),
        'purchase_missing_g': 0, 'ranking_facts': {'disliked_matches': 0, 'recent_meals_7d': 0},
        'warnings': [], 'requires_confirmation': False, 'data_quality': 'verified'} for i, protein in ((1, 15.), (2, 25.))]
    rules = {'status': 'recommendations_available', 'recommendations': pool,
        'profile_snapshot': [{'preferences': [{'kind': 'strategy', 'value': 'protein_management'}]}]}
    request = {'household_id': 1, 'participant_ids': [1], 'meal_type': 'dinner',
        'cook_time_limit_minutes': 30, 'purchase_allowed': False}
    started = time.monotonic()
    payload = prepare_payload(request, rules, inspector)
    selection, _ = ranker.rank(deepcopy(payload))
    result = apply_selection(rules, payload, selection)
    recipe_ms = round((time.monotonic() - started) * 1000)
    assert result['ranking_source'] == 'langchain_openai' and result['recommendations']
    started = time.monotonic()
    choices = {'candidates': [{'nutrition_per_serving': c['nutrition_per_serving']} for c in pool]}
    result = rank_candidates(choices, base, 'higher_protein', inspector, ranker)
    substitution_ms = round((time.monotonic() - started) * 1000)
    assert result['ranking_source'] == 'langchain_openai' and result['candidates']
    return {'status': 'passed', 'synthetic_only': True, 'external_calls': 2,
        'required_inspector': 'ollama', 'provider': 'langchain_openai',
        'recipe_pipeline_ms': recipe_ms, 'substitution_pipeline_ms': substitution_ms,
        'both_within_15s': max(recipe_ms, substitution_ms) <= 15000}


if __name__ == '__main__':
    try:
        print(json.dumps(verify()))
    except Exception as exc:
        print(json.dumps({'status': 'failed', 'error_type': type(exc).__name__, 'synthetic_only': True}))
        raise SystemExit(1)
