import json
import pytest

from app.services.family_planning_errors import failure, discovery_failure
from app.services.ai.langchain_ranker import RankingCallError
from app.services.ai.openai_client import OpenAIClientError
from app.services.ai.private_ranking import InspectionUnavailable


@pytest.mark.parametrize('exception,code,stage,status',[
    (RankingCallError('ai_timeout'),'ai_timeout','model_call',504),
    (RankingCallError('ai_output_incomplete'),'ai_output_incomplete','model_response',502),
    (ValueError('unsupported_family_reason'),'family_output_invalid','result_validation',502),
    (ValueError('meal_inspector_rejected'),'privacy_inspection_rejected','privacy_inspection',503),
    (InspectionUnavailable('sk-SENSITIVE'),'privacy_inspection_unavailable','privacy_inspection',503),
    (OpenAIClientError('sk-SENSITIVE'),'ai_client_failure','model_call',503),
    (ValueError('sk-SENSITIVE'),'family_internal_error','internal',503)])
def test_classified_failures_are_empty_and_sanitized(exception,code,stage,status):
    body,http=failure(exception)
    assert http==status and body['ai_error_code']==code and body['failure_stage']==stage
    assert body['adjustments']==[] and 'SENSITIVE' not in json.dumps(body)


@pytest.mark.parametrize('exception,code,dependency',[
    (InspectionUnavailable('sk-SENSITIVE'),'privacy_inspection_unavailable','privacy_inspection'),
    (RankingCallError('ai_timeout'),'ai_timeout','model_call'),
    (ValueError('invented_search_plan_term'),'discovery_output_invalid','result_validation'),
    (RuntimeError('sk-SENSITIVE'),'discovery_internal_error','internal')])
def test_discovery_preserves_workflow_stage_without_exception_text(exception,code,dependency):
    body,_=discovery_failure(exception,'propose')
    assert body['status']=='discovery_unavailable'
    assert body['request_stage']=='propose' and body['failure_stage']==dependency
    assert body['ai_error_code']==code and body['candidates']==[]
    assert 'SENSITIVE' not in json.dumps(body)


def test_search_dependency_errors_are_distinguished_from_no_candidates():
    from app.services.substitution_search import SearchUnavailable
    body,http=discovery_failure(SearchUnavailable('search_failed'),'evidence')
    assert http==503 and body['ai_error_code']=='search_failed'
    assert body['failure_stage']=='public_search' and body['status']!='no_evidence_candidates'
