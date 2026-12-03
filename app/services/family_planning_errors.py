"""Allowlisted API diagnostics; never echo exception text, prompts or profiles."""
from .ai.openai_client import OpenAIClientError
from .ai.private_ranking import InspectionUnavailable

VALIDATION_RULES=frozenset({'family_action_budget_exceeded','family_participant_output_mismatch',
    'ambiguous_combined_portion_change','duplicate_family_reason','unsupported_family_reason',
    'protein_increase_without_explicit_goal','unsupported_family_quantity','invalid_family_change_direction',
    'unsupported_family_ingredient','invalid_family_ingredient_quantity','invalid_portion_change',
    'numeric_adjustment_without_goal_or_targets','family_context_unavailable',
    'numeric_adjustment_without_verified_ingredient','family_action_goal_mismatch'})
AI_CODES=frozenset({'ai_timeout','ai_connection_error','ai_rate_limited','ai_provider_unavailable',
    'ai_request_rejected','ai_output_incomplete','ai_refusal','ai_output_invalid','ai_client_failure',
    'verification_budget_exhausted'})


def failure(exc):
    status=503;stage='internal';code='family_internal_error';rule=None
    message='가족별 조정 제안을 완료하지 못했습니다. 기존 메뉴는 유지됩니다.'
    if isinstance(exc,InspectionUnavailable):
        stage='privacy_inspection';code='privacy_inspection_unavailable'
        message='개인정보 검사를 완료하지 못해 조정안을 만들지 않았습니다. 잠시 후 다시 시도해 주세요.'
    elif isinstance(exc,OpenAIClientError):
        stage='model_call';candidate=getattr(exc,'code',None)
        code=candidate if candidate in AI_CODES else 'ai_client_failure'
        if code=='ai_timeout':status=504
        elif code in {'ai_output_incomplete','ai_output_invalid','ai_request_rejected'}:status=502
        if code in {'ai_output_incomplete','ai_output_invalid','ai_refusal'}:
            stage='model_response'
            message='AI가 완전한 조정안을 반환하지 못해 표시하지 않았습니다. 잠시 후 다시 시도해 주세요.'
        else:message='AI 연결을 완료하지 못해 조정안을 만들지 않았습니다. 잠시 후 다시 시도해 주세요.'
    elif isinstance(exc,ValueError) and str(exc) in {'private_meal_payload_rejected','meal_inspector_rejected'}:
        stage='privacy_inspection';code='privacy_inspection_rejected'
        message='개인정보 검사를 통과하지 못해 조정안을 만들지 않았습니다.'
    elif isinstance(exc,ValueError) and str(exc) in VALIDATION_RULES:
        stage='result_validation';code='family_output_invalid';rule=str(exc);status=502
        message='AI 조정안이 등록된 가족·재료 조건과 맞지 않아 표시하지 않았습니다.'
    body={'status':'adjustments_unavailable','adjustments':[],'ai_error_code':code,
        'failure_stage':stage,'message':message}
    if rule:body['validation_rule']=rule
    return body,status


def discovery_failure(exc, request_stage):
    """Workflow stage and failing dependency are separate bounded diagnostics."""
    from .substitution_search import SearchUnavailable
    from pydantic import ValidationError
    body,status = failure(exc)
    code,dependency = body['ai_error_code'],body['failure_stage']
    if isinstance(exc, SearchUnavailable):
        allowed = {'search_not_configured','search_budget_unavailable','search_budget_exhausted',
            'search_failed','invalid_public_food','privacy_inspection_unavailable',
            'privacy_inspection_rejected','preparation_cache_unavailable'}
        code = str(exc) if str(exc) in allowed else 'search_unavailable'
        dependency = ('privacy_inspection' if code.startswith('privacy_') else
            'preparation_cache' if code == 'preparation_cache_unavailable' else 'public_search')
    elif isinstance(exc, ValidationError) or (isinstance(exc, ValueError) and str(exc) in {
        'invented_search_plan_term','duplicate_discovery_candidate','unsupported_discovery_evidence','invented_discovery_food'}):
        code,dependency,status = 'discovery_output_invalid','result_validation',502
    elif code == 'family_internal_error':
        code = 'discovery_internal_error'
    stage = request_stage if request_stage in {'plan','evidence','prepare','propose','verify'} else 'unknown'
    return {'status':'discovery_unavailable','candidates':[],'sources':[],
        'request_stage':stage,'failure_stage':dependency,'ai_error_code':code,
        'message':f'대체 검색의 {stage} 단계에서 처리를 완료하지 못했습니다. 기존 메뉴는 유지됩니다.'},status
