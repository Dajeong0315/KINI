"""주간·월간 식사 보고서 문구를 OpenAI로 작성한다 (담당: 조민준).

원칙 (95번 문서·PRD API-LEARN-IMPLEMENTED-01과 같은 방향)
- 외부로는 로컬에서 계산한 집계값·메뉴 이름·줄일 영양소 코드·알레르기/비선호 음식 이름만 보낸다.
  구성원 이름·ID·나이·신체정보·질환명·식사 날짜·계정 정보는 보내지 않는다.
- 숫자 계산과 늘리기/줄이기 판정은 로컬(report_data)이 한다. AI는 문장만 쓴다.
  AI 문구가 로컬 판정과 맞지 않거나(FR-102) 입력에 없는 숫자를 쓰거나 금지 표현이 있으면 버리고 정해진 문구를 쓴다.
- 외부 요청은 최대 15초(USER-32), 자동 재시도 없음(USER-33). 실패해도 수치 보고서는 만든다(FR-103).
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Mapping, Protocol
from urllib import error, request

TIMEOUT_SECONDS = 15.0
DEFAULT_MODEL = 'gpt-5.4-mini'           # 95번 영양 분석과 같은 기본 모델
DEFAULT_EFFORT = 'low'                   # 15초 안에 끝나도록 낮은 추론 강도를 기본으로 한다
MAX_OUTPUT_TOKENS = 6000
_DOTENV_NAMES = ('OPENAI_API_KEY', 'OPENAI_REPORT_MODEL', 'OPENAI_MEAL_ANALYSIS_MODEL',
                 'OPENAI_REPORT_REASONING_EFFORT', 'KINI_REPORT_WRITER', 'KINI_REPORT_ESTIMATES')
DISCLAIMER = ('기록된 식사로 만든 참고용 보고서이며 의학적 진단이 아니에요. '
              '질환 관리는 의료진의 안내를 따르세요.')


def setting(name: str, path: str = '.env') -> str:
    """환경변수 → 현재 폴더 .env 순서로 읽는다. .env에서는 이 모듈이 쓰는 이름만 읽는다."""
    value = os.getenv(name, '').strip()
    if value or name not in _DOTENV_NAMES:
        return value
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                key, sep, raw = line.strip().partition('=')
                if sep and key.strip() == name:
                    return raw.strip().strip('"').strip("'")
    except OSError:
        pass
    return ''


class ReportAIError(RuntimeError):
    """kind: config | timeout | http | network | malformed | incomplete"""

    def __init__(self, kind: str, detail: str = ''):
        super().__init__(f'{kind}: {detail}' if detail else kind)
        self.kind = kind
        self.code = f'{kind}_{detail}' if detail and kind in ('http', 'incomplete') else kind


ERROR_MESSAGES = {
    'config': 'OpenAI 키(OPENAI_API_KEY)가 없어 AI 해설 없이 수치만 보여 드려요.',
    'http_401': 'OpenAI 키가 올바르지 않아 AI 해설 없이 수치만 보여 드려요.',
    'http_403': '이 OpenAI 키로 해당 모델을 쓸 수 없어 AI 해설 없이 수치만 보여 드려요.',
    'http_404': '모델을 찾을 수 없어요. OPENAI_REPORT_MODEL 값을 확인해 주세요.',
    'http_429': 'OpenAI 사용 한도를 넘었어요. 잠시 후 다시 만들어 주세요.',
    'timeout': 'AI 해설이 15초 안에 끝나지 않았어요. 다시 만들어 주세요.',
    'network': 'OpenAI에 연결하지 못했어요. 인터넷 연결을 확인해 주세요.',
    'malformed': 'AI 답변 형식이 예상과 달라 AI 해설 없이 수치만 보여 드려요.',
    'incomplete_max_output_tokens': 'AI 답변이 너무 길어 끊겼어요. 다시 만들어 주세요.',
    'disabled': 'AI 해설을 끈 상태라 수치와 정해진 안내만 보여 드려요.',
}


def error_message(code: str | None) -> str | None:
    if not code:
        return None
    return ERROR_MESSAGES.get(code) or 'AI 해설을 만들지 못해 수치와 정해진 안내만 보여 드려요.'


# ---------------------------------------------------------------- 알레르기 관련어

# 알레르기 재료 → 같이 피해야 할 관련어. 이름 포함 여부만으로는 '땅콩'과 '견과류'를 구분하지 못해 보강한다.
# [검수 대상] 의학적 교차반응 목록이 아니라 권장 문구 걸러내기용 최소 목록이다.
ALLERGEN_RELATED = {
    '땅콩': ('견과', '피넛'), '호두': ('견과',), '잣': ('견과',), '아몬드': ('견과',),
    '견과': ('땅콩', '호두', '아몬드', '잣', '캐슈', '피스타치오', '피넛'),
    '우유': ('유제품', '치즈', '요구르트', '요거트', '버터', '크림', '라떼'),
    '달걀': ('계란', '난류', '마요네즈', '에그'), '계란': ('달걀', '난류', '마요네즈', '에그'),
    '밀': ('밀가루', '빵', '국수', '파스타', '면', '만두', '부침개', '튀김'),
    '대두': ('콩', '두부', '두유', '된장', '간장', '청국장'), '콩': ('두부', '두유', '된장', '청국장', '콩류'),
    '새우': ('갑각류', '해산물'), '게': ('갑각류', '게살', '꽃게', '해산물'),
    '갑각류': ('새우', '게살', '꽃게', '랍스터', '가재'),
    '고등어': ('생선', '등푸른'), '생선': ('고등어', '연어', '참치', '갈치', '삼치', '꽁치', '조기'),
    '조개': ('조개류', '굴', '홍합', '전복', '바지락'), '메밀': ('메밀국수', '냉면'),
    '복숭아': ('복숭', '천도'), '돼지고기': ('돼지', '제육', '돈가스', '삼겹살'),
    '쇠고기': ('소고기', '불고기'), '닭고기': ('닭', '치킨'),
}


def allergy_terms(allergens, *, for_sentences: bool = False) -> list[str]:
    """알레르기 이름 + 관련어. 문장 검사에는 한 글자 단어를 빼서('게'→'가볍게' 오탐) 두 글자 이상만 쓴다."""
    terms = []
    for name in allergens:
        for term in (name, *ALLERGEN_RELATED.get(name, ())):
            if term not in terms and (len(term) >= 2 or not for_sentences):
                terms.append(term)
    return terms


# ---------------------------------------------------------------- 외부로 보낼 내용

def _r(value, digits=1):
    return None if value is None else round(float(value), digits)


def _range(bounds):
    return None if not bounds else {'min': _r(bounds['min']), 'max': _r(bounds['max'])}


def _nutrient_rows(analysis: Mapping) -> list[dict]:
    return [{'nutrient': n, 'label': v['label'], 'unit': v['unit'], 'daily_mean': _r(v['daily_mean']),
             'complete_days': v['complete_days'], 'target': _r(v['target']), 'target_range': _range(v['target_range']),
             'status': v['status'], 'basis': v['basis']} for n, v in analysis['nutrients'].items()]


def _directions(analysis: Mapping) -> list[dict]:
    return [{'nutrient': d['nutrient'], 'label': d['label'], 'unit': d['unit'], 'direction': d['direction'],
             'daily_mean': _r(d['daily_mean']), 'target': _r(d['target']), 'target_range': _range(d['target_range']),
             'basis': d['basis'],
             'top_sources': [{'menu': s['menu'], 'count': s['count'], 'amount_per_meal': _r(s['per_meal'])}
                             for s in d['top_sources']]} for d in analysis['directions']]


def _record_status(analysis: Mapping) -> dict:
    rec, suf = analysis['recording'], analysis['sufficiency']
    return {'sufficient': suf['sufficient'], 'required_complete_days': suf['required_days'],
            'best_complete_days': suf['best_complete_days'], 'full_record_days': rec['full_record_days'],
            'recorded_meals': rec['recorded_meals'], 'skipped_meals': rec['skipped_meals'],
            'unrecorded_meals': rec['unrecorded_meals']}


def weekly_payload(analysis: Mapping) -> dict:
    """주간 보고서용 외부 전송 내용. 이름·ID·날짜·나이·질환명은 넣지 않는다."""
    return {'report_type': 'weekly', 'period_days': analysis['period']['day_count'],
            'record_status': _record_status(analysis),
            'nutrients': _nutrient_rows(analysis), 'directions': _directions(analysis),
            'menus': [{'name': m['name'], 'count': m['count'], 'slots': m['slots']} for m in analysis['menus'][:15]],
            'repeated_menus': [r['menu'] for r in analysis['repeated_menus']][:10],
            'caution_codes': list(analysis['caution_codes']),
            'allergens': list(analysis['allergens']),
            'allergy_related_terms': allergy_terms(analysis['allergens']),
            'disliked_foods': [d['name'] for d in analysis['dislikes']],
            'avoid_foods': list(dict.fromkeys([*allergy_terms(analysis['allergens']),
                                               *(d['name'] for d in analysis['dislikes'])])),
            'liked_foods': list(analysis['explicit_likes'])}


def _slot_pattern(analysis: Mapping) -> dict:
    """끼니별 개수. 키 이름으로 '먹지 않음 확인'과 '기록 없음'을 분명히 구분한다."""
    return {slot: {'ate_and_recorded': c.get('recorded', 0), 'confirmed_not_eaten': c.get('skipped', 0),
                   'no_record': c.get('unrecorded', 0) + c.get('draft', 0)}
            for slot, c in analysis['recording']['slot_counts'].items()}


def monthly_payload(analysis: Mapping) -> dict:
    """월간 보고서용 외부 전송 내용. 주차는 날짜 대신 순번으로 보낸다."""
    payload = weekly_payload(analysis)
    payload.update(
        report_type='monthly',
        slot_pattern=_slot_pattern(analysis),
        favorites=[{'name': f['name'], 'evidence': f['evidence']} for f in analysis['favorites']],
        dislikes=[{'name': d['name'], 'evidence': d['evidence']} for d in analysis['dislikes']],
        component_foods=[f['name'] for f in analysis['foods'][:10]],
        weekly_trend=[{'week_index': i, 'complete_days': w['complete_days'],
                       'daily_mean': {n: _r(v) for n, v in w['daily_mean'].items() if v is not None}}
                      for i, w in enumerate(analysis['weekly_trend'], 1)])
    return payload


# ---------------------------------------------------------------- 지시문·응답 형식

_COMMON_RULES = """
공통 규칙:
- 숫자는 입력 JSON에 있는 값만 그대로 쓴다. 새 수치를 만들거나 계산해서 쓰지 않는다. 숫자를 꼭 쓸 필요는 없다.
- status가 insufficient(기록 부족)·no_target(목표 없음)인 영양소는 많다/적다고 말하지 않는다.
- basis가 includes_estimate이면 'AI 추정이 포함된 대략적인 값'임을 알 수 있게 쓴다.
- avoid_foods(알레르기 재료·관련어·비선호 음식)에 있는 음식·재료와 그것이 들어간 음식은 권하는 음식으로 쓰지 않는다.
- directions에 없는 영양소를 늘리거나 줄이라고 권하지 않는다(예: directions에 열량이 없으면 열량을 높이라고 쓰지 않는다).
- 분석은 간식을 제외한 기록된 끼니 기준이다. 기록되지 않은 끼니를 '안 먹었다'고 단정하지 않는다.
- 받는 사람의 이름·나이·질환은 알려 주지 않으므로 추측해서 쓰지 않는다. caution_codes는 줄이는 것이 좋은 영양소라는 뜻이다.
- 모든 문장은 해요체("~해요", "~좋아요")로 쓴다. 진단·치료·약·처방·보충제·영양제는 말하지 않고, 겁을 주거나 단정하는 표현을 쓰지 않는다.
- 한국 가정식에서 구하기 쉬운 음식·식재료로 구체적으로 조언한다."""

_CONCISE_RULES = """
응답 길이 규칙:
- 수치 표와 전체 메뉴 목록은 앱이 따로 표시한다. 본문에서 표를 다시 풀어 쓰지 않는다.
- 각 문장은 45자 이내로 간결하게 쓴다. 한 필드의 내용을 다른 필드에서 반복하지 않는다.
- 영양소별 message는 판정 방향과 실천 행동만 한 문장으로 쓴다.
- 음식 목록은 필요한 최소 개수만 쓴다. 긴 배경 설명과 서론은 쓰지 않는다."""

WEEKLY_INSTRUCTIONS = """너는 가정용 식사 기록 앱의 '주간 식사 보고서' 작성 도우미다. 입력 JSON은 한 사람의 지난주(월~일) 식사 기록을 앱이 미리 계산한 결과다. JSON으로만 답한다.
목적: 이번 주에 먹은 음식을 근거로, 다음 주에 채워 나갈 영양소·음식과 줄여 갈 영양소·음식을 안내한다.
- headline: 한 줄 요약(40자 이내).
- summary: 이번 주 식사를 2~3문장으로 정리. 자주 먹은 메뉴와 기록 상태를 담는다.
- nutrient_guidance: directions에 있는 영양소마다 하나씩, 같은 direction으로 쓴다(increase=채워 나가기, decrease=줄여 가기). directions가 비어 있으면 빈 배열.
  - message: 1~2문장. 왜 그런지(목표 대비)와 다음 주에 할 수 있는 행동 하나.
  - foods_to_add: increase면 그 영양소를 채우는 데 도움이 되는 음식·식재료 2~4개. decrease면 대신 먹을 만한 음식 1~3개.
  - foods_to_reduce: decrease면 top_sources의 메뉴 이름 중에서만 고른다. increase면 빈 배열.
- meal_tips: 다음 주 식단 팁 1~3개(각 1문장). record_status.sufficient가 false면 첫 팁은 기록을 더 남기면 다음 보고서가 정확해진다는 안내로 쓴다.
- closing: 응원 한 문장.
record_status.sufficient가 false면 영양이 많다/적다고 말하지 않는다.""" + _COMMON_RULES + _CONCISE_RULES

MONTHLY_INSTRUCTIONS = """너는 가정용 식사 기록 앱의 '월간 식사 보고서' 작성 도우미다. 입력 JSON은 한 사람의 지난달 식사 기록을 앱이 미리 계산한 결과다. JSON으로만 답한다.
목적: 한 달의 식습관(자주 먹는 음식, 좋아하는 음식, 피하는 음식, 끼니 패턴)을 파악하고 다음 달 영양 관리 방향을 안내한다.
- headline: 한 줄 요약(40자 이내).
- habit_summary: 한 달 식습관을 3~4문장으로 정리(자주 먹은 메뉴·반복 메뉴·끼니 패턴).
- favorite_comments: favorites의 음식마다 왜 좋아하는 음식으로 보이는지(evidence 근거)와 건강하게 즐기는 방법 1문장.
- dislike_comments: dislikes의 음식마다 1문장. 그 음식 대신 비슷한 영양을 얻을 수 있는 다른 음식을 제안한다. 억지로 먹으라고 하지 않는다.
- pattern_insights: slot_pattern·weekly_trend에서 보이는 끼니·추이 특징 1~3개(각 1문장).
  slot_pattern의 confirmed_not_eaten은 사용자가 '먹지 않았다'고 확인한 끼니, no_record는 기록이 없는 끼니(먹었는지 모름)다. 둘을 섞지 않는다.
- nutrition_status: nutrients 중 status가 insufficient·no_target가 아닌 영양소마다 현재 상태를 1문장으로. direction이 있는 영양소(directions)는 그 방향을 분명히 쓴다.
- management_plan: 다음 달 영양 관리 목표 2개. 각 title(20자 이내)과 실천 행동 actions 2개(각 1문장). directions가 있으면 그것을 우선한다.
- closing: 응원 한 문장.""" + _COMMON_RULES + _CONCISE_RULES


def _enum(values) -> dict:
    values = list(dict.fromkeys(values))
    return {'type': 'string', 'enum': values or ['none']}


_TEXT = {'type': 'string'}
_TEXTS = {'type': 'array', 'items': _TEXT}


def _obj(props: dict) -> dict:
    return {'type': 'object', 'additionalProperties': False, 'required': list(props), 'properties': props}


def weekly_schema(payload: Mapping) -> dict:
    return _obj({'headline': _TEXT, 'summary': _TEXT,
                 'nutrient_guidance': {'type': 'array', 'items': _obj({
                     'nutrient': _enum(d['nutrient'] for d in payload['directions']),
                     'direction': {'type': 'string', 'enum': ['increase', 'decrease']},
                     'message': _TEXT, 'foods_to_add': _TEXTS, 'foods_to_reduce': _TEXTS})},
                 'meal_tips': _TEXTS, 'closing': _TEXT})


def monthly_schema(payload: Mapping) -> dict:
    judged = [r['nutrient'] for r in payload['nutrients'] if r['status'] not in ('insufficient', 'no_target')]
    return _obj({'headline': _TEXT, 'habit_summary': _TEXT,
                 'favorite_comments': {'type': 'array', 'items': _obj({
                     'food': _enum(f['name'] for f in payload['favorites']), 'comment': _TEXT})},
                 'dislike_comments': {'type': 'array', 'items': _obj({
                     'food': _enum(d['name'] for d in payload['dislikes']), 'comment': _TEXT})},
                 'pattern_insights': _TEXTS,
                 'nutrition_status': {'type': 'array', 'items': _obj({'nutrient': _enum(judged), 'message': _TEXT})},
                 'management_plan': {'type': 'array', 'items': _obj({'title': _TEXT, 'actions': _TEXTS})},
                 'closing': _TEXT})


# ---------------------------------------------------------------- 호출

class ReportWriter(Protocol):
    name: str

    def write(self, kind: str, payload: dict, schema: dict, instructions: str) -> dict: ...


class OpenAIReportWriter:
    """OpenAI Responses API. 키·모델은 호출 시점에 환경변수·.env에서 읽는다. 요청 저장(store)은 끈다."""
    name = 'openai'

    def __init__(self, timeout_seconds: float = TIMEOUT_SECONDS, before_send=None):
        self.timeout_seconds = min(float(timeout_seconds), TIMEOUT_SECONDS)
        self.before_send = before_send

    @property
    def model(self) -> str:
        return setting('OPENAI_REPORT_MODEL') or setting('OPENAI_MEAL_ANALYSIS_MODEL') or DEFAULT_MODEL

    def write(self, kind: str, payload: dict, schema: dict, instructions: str) -> dict:
        api_key = setting('OPENAI_API_KEY')
        if not api_key:
            raise ReportAIError('config', 'OPENAI_API_KEY is required')
        model = self.model
        body = {'model': model, 'instructions': instructions,
                'input': [{'role': 'user', 'content': [{'type': 'input_text',
                                                        'text': json.dumps(payload, ensure_ascii=False)}]}],
                'text': {'format': {'type': 'json_schema', 'name': f'meal_{kind}_report', 'strict': True,
                                    'schema': schema}},
                'store': False, 'max_output_tokens': MAX_OUTPUT_TOKENS}
        effort = setting('OPENAI_REPORT_REASONING_EFFORT') or DEFAULT_EFFORT
        # Use the same reviewed Luna/Sol effort as the ranking client; omitting
        # it must not silently select a slower provider default for reports.
        if model in ('gpt-6-luna', 'gpt-6.2-sol'):
            body['reasoning'] = {'effort': 'none' if model == 'gpt-6-luna' else 'low'}
        elif effort in ('none', 'minimal', 'low', 'medium', 'high') and model.startswith(('gpt-5', 'o1', 'o3', 'o4')):
            body['reasoning'] = {'effort': effort}
        wire = json.dumps(body).encode('utf-8')
        if self.before_send:
            self.before_send(len(wire),MAX_OUTPUT_TOKENS,model)
        req = request.Request('https://api.openai.com/v1/responses', data=wire,
                              headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
                              method='POST')
        try:
            with request.urlopen(req, timeout=self.timeout_seconds) as response:
                raw = json.loads(response.read().decode('utf-8'))
        except TimeoutError:
            raise ReportAIError('timeout') from None
        except error.HTTPError as exc:
            raise ReportAIError('http', str(exc.code)) from None      # 응답 본문은 쓰지 않는다
        except error.URLError as exc:
            raise ReportAIError('timeout' if isinstance(exc.reason, TimeoutError) else 'network') from None
        except ValueError:
            raise ReportAIError('malformed') from None
        try:
            if raw.get('status') == 'incomplete':
                raise ReportAIError('incomplete', str((raw.get('incomplete_details') or {}).get('reason') or ''))
            if raw.get('status') != 'completed':
                raise ValueError('not completed')
            texts = [part['text'] for item in raw['output'] if item.get('type') == 'message'
                     for part in item.get('content', []) if part.get('type') == 'output_text']
            if len(texts) != 1:
                raise ValueError('expected one text')
            return json.loads(texts[0])
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ReportAIError('malformed') from None


class DemoReportWriter:
    """네트워크 없는 시연·시험용. 입력 집계로 정해진 문장을 만든다(실제 AI 품질과 무관)."""
    name = 'demo'
    model = 'demo'

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fail_with: str | None = None
        self.override: dict | None = None

    def write(self, kind: str, payload: dict, schema: dict, instructions: str) -> dict:
        self.calls.append((kind, payload))
        if self.fail_with:
            raise ReportAIError(self.fail_with)
        if self.override is not None:
            return self.override
        top = payload['menus'][0]['name'] if payload['menus'] else None
        head = f'자주 드신 메뉴는 {top}이에요. (시연용 문구)' if top else '기록된 식사가 적어요. (시연용 문구)'
        if kind == 'weekly':
            return {'headline': '지난주 식사 돌아보기', 'summary': head,
                    'nutrient_guidance': [{'nutrient': d['nutrient'], 'direction': d['direction'],
                                           'message': f'다음 주에는 {d["label"]}을 신경 써 보세요. (시연용 문구)',
                                           'foods_to_add': ['두부', '달걀'] if d['direction'] == 'increase' else ['나물 반찬'],
                                           'foods_to_reduce': [s['menu'] for s in d['top_sources'][:1]]
                                           if d['direction'] == 'decrease' else []}
                                          for d in payload['directions']],
                    'meal_tips': ['끼니마다 채소 반찬을 한 가지씩 곁들여 보세요. (시연용 문구)'],
                    'closing': '다음 주도 기록을 이어 가 보세요. (시연용 문구)'}
        return {'headline': '지난달 식습관 돌아보기', 'habit_summary': head,
                'favorite_comments': [{'food': f['name'], 'comment': '자주 드신 음식이에요. (시연용 문구)'}
                                      for f in payload['favorites']],
                'dislike_comments': [{'food': d['name'], 'comment': '비슷한 영양의 다른 음식으로 바꿔 보세요. (시연용 문구)'}
                                     for d in payload['dislikes']],
                'pattern_insights': ['끼니별 기록을 확인해 보세요. (시연용 문구)'],
                'nutrition_status': [{'nutrient': r['nutrient'], 'message': f'{r["label"]} 상태를 확인했어요. (시연용 문구)'}
                                     for r in payload['nutrients'] if r['status'] not in ('insufficient', 'no_target')],
                'management_plan': [{'title': '채소 반찬 늘리기', 'actions': ['하루 한 끼는 나물 반찬을 곁들여 보세요. (시연용 문구)']}],
                'closing': '다음 달도 응원해요. (시연용 문구)'}


def configured_writer() -> ReportWriter:
    """기본은 OpenAI. 네트워크 없는 시연용은 KINI_REPORT_WRITER=demo일 때만."""
    return DemoReportWriter() if setting('KINI_REPORT_WRITER') == 'demo' else OpenAIReportWriter()


# ---------------------------------------------------------------- 결과 검사

_BLOCKED = ('진단', '처방', '치료', '복용', '약물', '약을', '완치', '결핍증', '영양실조', '괜찮아요', '괜찮습니다',
            '안전해요', '안전합니다', '드셔도 돼요', '드셔도 됩니다', '먹어도 돼요', '먹어도 됩니다', '절대', '치명', '사망',
            '위험합니다', '당뇨', '고혈압', '고지혈', '질환', '병원', '보충제', '영양제')
_NUMBER = re.compile(r'\d[\d,]*(?:\.\d+)?')


def _allowed_numbers(payload: Any) -> set[str]:
    found: set[str] = set()

    def walk(value):
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            for v in (value, round(value), round(value, 1)):
                found.add(f'{v:g}' if isinstance(v, float) else str(v))
                found.add(str(int(v)) if float(v).is_integer() else f'{v}')
        elif isinstance(value, str):
            found.update(m.replace(',', '') for m in _NUMBER.findall(value))
        elif isinstance(value, Mapping):
            for v in value.values():
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)

    walk(payload)
    return found


def safe_text(value, allowed_numbers: set[str], limit: int = 220) -> str | None:
    """AI 문장을 화면에 써도 되는지. 금지 표현·입력에 없는 숫자(10 초과)·형식 문자가 있으면 None."""
    if not isinstance(value, str):
        return None
    text = ' '.join(value.split())
    if not text or len(text) > limit or any(c in text for c in '<>{}`') or any(p in text for p in _BLOCKED):
        return None
    for number in _NUMBER.findall(text):
        plain = number.replace(',', '')
        try:
            small = float(plain) <= 10
        except ValueError:
            return None
        if not small and plain not in allowed_numbers and plain.rstrip('0').rstrip('.') not in allowed_numbers:
            return None
    return text


NUTRIENT_WORDS = {'energy_kcal': ('열량', '칼로리', '에너지'), 'protein_g': ('단백질',),
                  'carbohydrate_g': ('탄수화물',), 'fat_g': ('지방',),
                  'sodium_mg': ('나트륨', '염분', '소금', '짠 음식', '짠맛'),
                  'sugar_g': ('당류', '당분', '설탕', '단 음식', '단맛'), 'fiber_g': ('식이섬유', '섬유질')}
_INCREASE = ('늘려', '늘리', '높여', '높이', '채워', '채우', '보충', '보강', '더 드', '더 먹', '많이 드', '많이 먹')
_DECREASE = ('줄여', '줄이', '낮춰', '낮추', '덜 ', '제한', '피해', '피하', '삼가')
_LOW = ('부족', '적은', '적어', '적게', '낮아', '낮은', '모자')
_HIGH = ('많은', '많아', '많이 드셨', '초과', '높아', '높은', '넘었', '넘어')
_CLAUSE = re.compile(r'[,.!?;]|(?<=고)\s|(?<=며)\s|그리고|하지만')


def _clauses(text: str) -> list[str]:
    return [c for c in _CLAUSE.split(text) if c and c.strip()]


def _nutrients_in(clause: str) -> list[str]:
    return [n for n, words in NUTRIENT_WORDS.items() if any(w in clause for w in words)]


class _Checker:
    """AI 문장 검사기. 로컬 판정과 다르게 늘리기/줄이기를 권하거나(FR-102) 알레르기 관련 음식을 권하면 버린다."""

    def __init__(self, payload: Mapping):
        self.numbers = _allowed_numbers(payload)
        self.directions = {d['nutrient']: d['direction'] for d in payload['directions']}
        self.status = {r['nutrient']: r['status'] for r in payload['nutrients']}
        self.allergy_words = allergy_terms(payload['allergens'], for_sentences=True)
        self.allergy_foods = allergy_terms(payload['allergens'])
        self.dislikes = list(payload['disliked_foods'])

    def text(self, value, limit: int = 220, *, recommends: bool = False, allow_dislikes: bool = False) -> str | None:
        text = safe_text(value, self.numbers, limit)
        if not text:
            return None
        if any(w in text for w in self.allergy_words):
            return None
        if recommends and not allow_dislikes and any(d in text for d in self.dislikes):
            return None
        for clause in _clauses(text):
            found = _nutrients_in(clause)
            if any(cue in clause for cue in _INCREASE) and any(self.directions.get(n) != 'increase' for n in found):
                return None
            if any(cue in clause for cue in _DECREASE) and any(self.directions.get(n) != 'decrease' for n in found):
                return None
        return text

    def status_text(self, nutrient: str, value) -> str | None:
        """영양 상태 설명. 로컬 상태와 반대로 말하면(적은데 많다 등) 버린다."""
        text = self.text(value)
        if not text:
            return None
        status = self.status.get(nutrient)
        low, high = any(c in text for c in _LOW), any(c in text for c in _HIGH)
        if status in ('below', 'below_range') and high or status in ('above', 'above_range') and low \
                or status in ('met', 'within_range', 'within_limit') and (low or high):
            return None
        return text

    def foods(self, values, limit: int) -> list[str]:
        out = []
        for value in values if isinstance(values, list) else []:
            text = safe_text(value, self.numbers, 30)
            if text and not any(a in text or text in a for a in (*self.allergy_foods, *self.dislikes)) \
                    and text not in out:
                out.append(text)
        return out[:limit]


def validate_weekly(raw: Any, payload: Mapping) -> dict:
    """AI 주간 문구 검사. 로컬 판정(directions)과 맞지 않는 항목은 버린다(FR-102)."""
    if not isinstance(raw, Mapping):
        raise ReportAIError('malformed', 'root')
    check = _Checker(payload)
    expected = {d['nutrient']: d for d in payload['directions']}
    guidance = {}
    for item in raw.get('nutrient_guidance') or []:
        if not isinstance(item, Mapping):
            continue
        local = expected.get(item.get('nutrient'))
        if not local or item.get('direction') != local['direction'] or item['nutrient'] in guidance:
            continue
        sources = [s['menu'] for s in local['top_sources']]
        reduce = [f for f in item.get('foods_to_reduce') or [] if isinstance(f, str) and f in sources] \
            if local['direction'] == 'decrease' else []
        guidance[item['nutrient']] = {
            'message': check.text(item.get('message'), recommends=True, allow_dislikes=bool(reduce)),
            'foods_to_add': check.foods(item.get('foods_to_add'), 4),
            'foods_to_reduce': list(dict.fromkeys(reduce))[:3]}
    tips = [t for t in (check.text(v, recommends=True) for v in raw.get('meal_tips') or []) if t][:3]
    return {'headline': check.text(raw.get('headline'), 60), 'summary': check.text(raw.get('summary'), 400),
            'guidance': guidance, 'meal_tips': tips, 'closing': check.text(raw.get('closing'), 120)}


def validate_monthly(raw: Any, payload: Mapping) -> dict:
    if not isinstance(raw, Mapping):
        raise ReportAIError('malformed', 'root')
    check = _Checker(payload)

    def keyed(items, key, allowed, judge):
        out = {}
        for item in items if isinstance(items, list) else []:
            if isinstance(item, Mapping) and item.get(key) in allowed and item[key] not in out:
                text = judge(item[key], item.get('comment') if 'comment' in item else item.get('message'))
                if text:
                    out[item[key]] = text
        return out

    judged = {r['nutrient'] for r in payload['nutrients'] if r['status'] not in ('insufficient', 'no_target')}
    plan = []
    for item in raw.get('management_plan') or []:
        if not isinstance(item, Mapping):
            continue
        title = check.text(item.get('title'), 30, recommends=True)
        actions = [a for a in (check.text(v, recommends=True) for v in item.get('actions') or []) if a][:3]
        if title and actions:
            plan.append({'title': title, 'actions': actions})
    return {'headline': check.text(raw.get('headline'), 60),
            'habit_summary': check.text(raw.get('habit_summary'), 500),
            'favorite_comments': keyed(raw.get('favorite_comments'), 'food', {f['name'] for f in payload['favorites']},
                                       lambda _, v: check.text(v, recommends=True)),
            'dislike_comments': keyed(raw.get('dislike_comments'), 'food', {d['name'] for d in payload['dislikes']},
                                      lambda _, v: check.text(v, recommends=True, allow_dislikes=True)),
            'pattern_insights': [t for t in (check.text(v) for v in raw.get('pattern_insights') or []) if t][:3],
            'nutrition_status': keyed(raw.get('nutrition_status'), 'nutrient', judged, check.status_text),
            'management_plan': plan[:3],
            'closing': check.text(raw.get('closing'), 120)}


def run(writer: ReportWriter | None, kind: str, payload: dict) -> tuple[dict | None, dict]:
    """AI 한 번 호출(자동 재시도 없음). (검사된 문구 또는 None, 호출 정보)."""
    if writer is None:
        return None, {'status': 'disabled', 'writer': None, 'model': None, 'error': 'disabled',
                      'error_message': error_message('disabled'), 'latency_ms': None}
    instructions, schema, validate = ((WEEKLY_INSTRUCTIONS, weekly_schema(payload), validate_weekly) if kind == 'weekly'
                                      else (MONTHLY_INSTRUCTIONS, monthly_schema(payload), validate_monthly))
    model = getattr(writer, 'model', None)
    started = time.perf_counter()
    try:
        try:
            result = validate(writer.write(kind, payload, schema, instructions), payload)
        except (TypeError, AttributeError, KeyError):
            raise ReportAIError('malformed') from None
    except ReportAIError as exc:
        status = 'timeout' if exc.kind == 'timeout' else 'disabled' if exc.kind == 'config' else 'failed'
        return None, {'status': status, 'writer': writer.name, 'model': model, 'error': exc.code,
                      'error_message': error_message(exc.code), 'latency_ms': None}
    latency = round((time.perf_counter() - started) * 1000, 1)
    return result, {'status': 'completed', 'writer': writer.name, 'model': model, 'error': None,
                    'error_message': None, 'latency_ms': latency}
