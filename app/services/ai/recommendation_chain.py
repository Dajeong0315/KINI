from __future__ import annotations

from typing import Any

from .openai_client import OpenAIClientError, OpenAIRecommendationClient, configured_recommendation_client
from .privacy_gateway import PrivacyGateway

API_ERROR_MESSAGE = "AI 연결 오류로 추천을 만들지 못했습니다. 잠시 후 다시 시도해 주세요."


def is_current_rules_only_result(result):
    from ..recommendation_engine import RULES_VERSION
    return (result.get('ai_mode') == 'rules-only' and result.get('ai_status') == 'disabled'
            and result.get('rules_version') == RULES_VERSION
            and 'nutrition:locally_validated' in result.get('validated_constraint_codes', []))


def enrich_with_ai(request: dict[str, Any], rule_result: dict[str, Any], *, gateway: PrivacyGateway | None = None, client: OpenAIRecommendationClient | None = None) -> dict[str, Any]:
    from flask import has_app_context, current_app
    import os
    if os.getenv('KINI_RECOMMENDATION_PIPELINE', 'legacy') == 'langchain':
        return _rank_with_langchain(request, rule_result)
    if has_app_context():
        if current_app.config.get('B_RULES_ONLY') is True:
            # Explicit deployment choice; never an AI exception fallback.
            # Candidate generation and safety validation have already run locally.
            result = dict(rule_result)
            result.update(ai_mode='rules-only', ai_status='disabled',
                          explanation='공개 영양 자료와 안전 규칙으로 계산한 추천입니다. AI 설명은 사용하지 않았습니다.')
            return result
        gateway = gateway or current_app.config.get('B_PRIVACY_GATEWAY')
        client = client or current_app.config.get('B_AI_CLIENT')
    if rule_result.get("status") != "recommendations_available":
        return rule_result
    decision = (gateway or PrivacyGateway()).prepare(request, rule_result)
    if decision.status != "allowed":
        if decision.status == "api_error":
            return _terminal("api_error", API_ERROR_MESSAGE, rule_result, decision.reason)
        return _terminal("privacy_blocked", "개인정보 보호를 위해 AI 추천을 처리할 수 없습니다.", rule_result, decision.reason)
    try:
        response = (client or configured_recommendation_client()).explain(decision.payload or {})
        validated = _validated_explanations(rule_result["recommendations"], response.candidate_explanations)
    except OpenAIClientError as exc:
        code = getattr(exc, 'code', type(exc).__name__)
        message = '승인된 AI 호출 한도에 도달했습니다. 운영 한도를 확인해 주세요.' if code == 'verification_budget_exhausted' else API_ERROR_MESSAGE
        return _terminal("api_error", message, rule_result, code)
    except ValueError:
        return _terminal("api_error", API_ERROR_MESSAGE, rule_result, "unsafe_ai_structure")
    result = dict(rule_result)
    # Model prose is never user-visible.  It could contain unsafe claims even
    # when JSON shape is valid, so this deterministic local template is the
    # only explanation returned to the API/UI.
    summary = "로컬 안전 규칙으로 검증된 후보를 안내합니다."
    result["ai_explanation"] = {"summary": summary, "candidate_explanations": validated, "latency_ms": response.latency_ms, "usage": response.usage, "source": "local_template"}
    result["explanation"] = summary
    if has_app_context() and current_app.config.get('B_AI_MODE') == 'real':
        import os
        result.update(ai_mode='real', ai_status='completed', ai_provider='openai',
                      ai_model=os.environ.get('OPENAI_RECOMMENDATION_MODEL'),
                      privacy_inspector='ollama')
    return result


def _rank_with_langchain(request, rule_result):
    from flask import has_app_context, current_app
    import os
    from .private_ranking import prepare_payload, apply_selection
    from .langchain_ranker import LangChainRanker
    from .runtime_inspector import OllamaPrivacyInspector
    if rule_result.get('status') != 'recommendations_available':
        return rule_result
    pool = rule_result.get('recommendations', [])
    if not pool or len(pool) > 24:
        result = dict(rule_result)
        result.update(status='no_safe_recommendation', recommendations=[], requires_confirmation=True,
            ranking_source='insufficient_verified_candidates',
            message='현재 조건을 통과한 레시피가 없거나 후보 범위 검토가 필요합니다. 조건을 확인해 주세요.')
        return result
    try:
        inspector = current_app.config.get('B_RANKING_INSPECTOR') if has_app_context() else None
        ranker = current_app.config.get('B_RANKING_CLIENT') if has_app_context() else None
        from ..recommendation_progress import report
        inspector = inspector if inspector is not None else OllamaPrivacyInspector(timeout=15)
        ranker = ranker if ranker is not None else LangChainRanker()
        report('privacy_inspection')
        payload = prepare_payload(request, rule_result, inspector)
        from copy import deepcopy
        report('external_ranking')
        selection, metadata = ranker.rank(deepcopy(payload))
        result = apply_selection(rule_result, payload, selection)
        result['ai_explanation'].update(metadata)
        result.update(ai_mode='real', ai_status='completed', ai_provider='openai',
                      ai_model=os.environ.get('OPENAI_RECOMMENDATION_MODEL'), privacy_inspector='ollama')
        return result
    except ValueError:
        return _terminal('privacy_blocked', '외부 전송 정보 또는 AI 추천 근거를 확인할 수 없어 추천을 보류합니다.', rule_result, 'ranking_policy_rejected')
    except Exception as exc:
        # All dependency/model/inspection failures are terminal, no legacy/fake
        # order is returned as a successful personalized recommendation.
        code = getattr(exc, 'code', 'ranking_unavailable')
        return _terminal('api_error', API_ERROR_MESSAGE, rule_result, code)


def _validated_explanations(candidates: list[dict[str, Any]], explanations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    expected = {f"candidate_{index}": candidate["recipe_id"] for index, candidate in enumerate(candidates, start=1)}
    received = [item.get("candidate_code") for item in explanations if isinstance(item, dict)]
    if len(received) != len(expected) or len(set(received)) != len(received) or set(received) != set(expected):
        raise ValueError("AI output candidate codes do not match local facts")
    # Model prose is deliberately discarded; it cannot introduce ingredients,
    # safety guarantees, nutrition values, or medical suggestions.
    return [{"recipe_id": recipe_id, "reason": "로컬 규칙 엔진이 검증한 후보입니다."} for recipe_id in expected.values()]


def _terminal(status: str, message: str, original: dict[str, Any], reason: str | None) -> dict[str, Any]:
    return {
        "request_id": original.get("request_id"), "rules_version": original.get("rules_version"),
        "prompt_version": original.get("prompt_version"), "status": status, "message": message,
        "recommendations": [], "excluded": [], "excluded_candidates": [],
        "data_quality": original.get("data_quality", "confirmation_required"),
        "warnings": list(original.get("warnings", [])), "requires_confirmation": original.get("requires_confirmation", True),
        "ai_error_code": reason,
    }
