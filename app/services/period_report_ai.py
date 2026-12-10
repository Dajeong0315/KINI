"""Explicit consent and the existing persistent paid-call budget for reports."""
import json
import os

from modules.report.report_ai import OpenAIReportWriter, ReportAIError
from .ai.call_budget import reserve
from .ai.openai_client import OpenAIClientError
from .ai.dialogue_privacy import sanitize


class RuntimeReportWriter(OpenAIReportWriter):
    def __init__(self, names=()):
        self.names=tuple(name for name in names if isinstance(name,str) and name)
        super().__init__(before_send=self.reserve)

    @property
    def model(self):
        return os.getenv('OPENAI_REPORT_MODEL') or os.getenv('OPENAI_RECOMMENDATION_MODEL','')

    @staticmethod
    def reserve(size,tokens,model):
        try:
            reserve(size,tokens,model)
        except OpenAIClientError:
            raise ReportAIError('config') from None

    def write(self,kind,payload,schema,instructions):
        # All profile fields and dates are excluded by report_ai's allowlist.
        # Menu/food labels may still contain user text; remove known names too.
        def clean(value):
            if isinstance(value,str):
                for name in self.names:
                    value=value.replace(name,'[이름]')
                return sanitize(value) if value.strip() else value
            if isinstance(value,list):return [clean(v) for v in value]
            if isinstance(value,dict):return {k:clean(v) for k,v in value.items()}
            return value
        try:
            value=clean(payload)
        except ValueError:
            raise ReportAIError('malformed') from None
        if len(json.dumps(value).encode())>48000:
            raise ReportAIError('malformed')
        return super().write(kind,value,schema,instructions)
