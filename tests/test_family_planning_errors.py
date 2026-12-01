import json
import pytest

from app.services.family_planning_errors import failure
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
