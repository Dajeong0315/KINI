from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib import error, request


class OpenAIClientError(RuntimeError): pass
class OpenAITimeoutError(OpenAIClientError): pass
class OpenAIMalformedResponseError(OpenAIClientError): pass


class OpenAIBudgetExceeded(OpenAIClientError):
    code = 'verification_budget_exhausted'


class OpenAIHTTPError(OpenAIClientError):
    def __init__(self, status, code=None, message=''):
        if code is None and isinstance(message, str):
            lowered = message.lower()
            if 'organization' in lowered and ('verif' in lowered):
                code = 'organization_verification_required'
            elif 'json_object' in lowered:
                code = 'json_object_format_rejected'
        safe = code if isinstance(code, str) and re.fullmatch(r'[a-z_]{1,64}', code) else 'request_failed'
        self.code = f'openai_http_{status}_{safe}'
        super().__init__(self.code)


@dataclass(frozen=True)
class AIExplanation:
    summary: str
    candidate_explanations: list[dict[str, Any]]
    latency_ms: float | None = None
    usage: dict[str, Any] | None = None


class OpenAIRecommendationClient(Protocol):
    def explain(self, payload: dict[str, Any]) -> AIExplanation: ...


class FakeOpenAIRecommendationClient:
    """Offline deterministic client used by default and by tests; makes no network call."""
    def explain(self, payload: dict[str, Any]) -> AIExplanation:
        started = time.perf_counter()
        items = [{"candidate_code": item["candidate_code"], "reason": "ignored by the local display policy"} for item in payload["validated_candidates"]]
        return AIExplanation("로컬 안전 규칙으로 검증된 후보를 안내합니다.", items, (time.perf_counter() - started) * 1000)


class HttpOpenAIRecommendationClient:
    """Minimal HTTP adapter. The key is read only from environment at call time."""
    def __init__(self, timeout_seconds: float = 10.0):
        self.timeout_seconds = timeout_seconds

    def explain(self, payload: dict[str, Any]) -> AIExplanation:
        from .wire_schema import OutboundRecommendation
        try:
            payload = OutboundRecommendation.model_validate(payload).model_dump(exclude_unset=True)
        except ValueError:
            raise OpenAIClientError("External payload rejected") from None
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise OpenAIClientError("OPENAI_API_KEY is not configured")
        model = os.getenv("OPENAI_RECOMMENDATION_MODEL")
        if not model:
            raise OpenAIClientError("OPENAI_RECOMMENDATION_MODEL is not configured")
        instructions = (Path(__file__).resolve().parents[2] / "prompts" / "openai_recommendation.md").read_text(encoding="utf-8")
        schema = {'type': 'object', 'properties': {
            'summary': {'type': 'string'},
            'candidate_explanations': {'type': 'array', 'items': {'type': 'object',
                'properties': {'candidate_code': {'type': 'string', 'enum': [item['candidate_code'] for item in payload['validated_candidates']]}, 'reason': {'type': 'string'}},
                'required': ['candidate_code', 'reason'], 'additionalProperties': False}}},
            'required': ['summary', 'candidate_explanations'], 'additionalProperties': False}
        body = {"model": model, "instructions": instructions, "input": [{"role": "user", "content": [{"type": "input_text", "text": json.dumps(payload, ensure_ascii=False)}]}], "text": {"format": {"type": "json_schema", "name": "validated_candidate_explanations", "strict": True, "schema": schema}},
                "store": False, "max_output_tokens": 768, "service_tier": "default"}
        if model == 'gpt-6-luna':
            body['reasoning'] = {'effort': 'none'}
        wire = json.dumps(body).encode("utf-8")
        if len(wire) > 16000:
            raise OpenAIClientError('OpenAI input budget exceeded')
        from .call_budget import reserve
        reserve(len(wire), body['max_output_tokens'], model)
        req = request.Request("https://api.openai.com/v1/responses", data=wire, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
        started = time.perf_counter()
        try:
            with request.urlopen(req, timeout=self.timeout_seconds) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except TimeoutError as exc:
            raise OpenAITimeoutError("OpenAI request timed out") from exc
        except error.HTTPError as exc:
            try:
                details = json.loads(exc.read(16384)).get('error', {})
                code, message = details.get('code'), details.get('message', '')
            except (ValueError, TypeError, AttributeError):
                code, message = None, ''
            raise OpenAIHTTPError(exc.code, code, message) from None
        except error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise OpenAITimeoutError("OpenAI request timed out") from exc
            raise OpenAIClientError("OpenAI request failed") from exc
        except ValueError as exc:
            raise OpenAIClientError("OpenAI request failed") from exc
        try:
            if raw.get('status') != 'completed':
                raise ValueError('incomplete response')
            texts = [part['text'] for item in raw['output'] if item.get('type') == 'message'
                     for part in item.get('content', []) if part.get('type') == 'output_text']
            if len(texts) != 1:
                raise ValueError('expected one text response')
            text = texts[0]
            parsed = json.loads(text)
            return _parse_response(parsed, (time.perf_counter() - started) * 1000, raw.get("usage"))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise OpenAIMalformedResponseError("OpenAI response is malformed") from exc


def _parse_response(value: Any, latency_ms: float | None = None, usage: dict[str, Any] | None = None) -> AIExplanation:
    if not isinstance(value, dict) or not isinstance(value.get("summary"), str) or not isinstance(value.get("candidate_explanations"), list):
        raise OpenAIMalformedResponseError("OpenAI response is malformed")
    explanations = value["candidate_explanations"]
    if any(not isinstance(item, dict) or not isinstance(item.get("candidate_code"), str) or not isinstance(item.get("reason"), str) for item in explanations):
        raise OpenAIMalformedResponseError("OpenAI response is malformed")
    return AIExplanation(value["summary"], explanations, latency_ms, usage)


def configured_recommendation_client() -> OpenAIRecommendationClient:
    # Opt-in external execution keeps tests and local demos offline by default.
    return HttpOpenAIRecommendationClient() if os.getenv("KINI_USE_OPENAI") == "1" else FakeOpenAIRecommendationClient()
