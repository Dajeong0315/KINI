"""먹은 음식(텍스트·사진)의 대략적 영양 추정과 건강 주의 안내 (담당: 조민준).

원칙
- 외부 AI(OpenAI)에는 음식 설명·사진과 '줄일 영양소 코드'·알레르기 재료명만 보낸다.
  구성원 이름·ID·나이·질환명은 보내지 않는다(app/services/ai/privacy_gateway.py의 금지 항목과 같은 방향).
  질환 → 영양소 코드 변환과 경고 문구 작성은 이 모듈이 로컬에서 한다.
- AI 결과는 '추정'이다. 영양 상태를 'estimated'로 두고 'calculated'(검증된 레시피 근거)로 바꾸지 않는다.
  그래서 기존 영양 합계(lg_kini_repository.meal_nutrition)는 이 값을 더하지 않는다.
- 외부 요청은 최대 15초(USER-32)이고 자동 재시도하지 않는다(USER-33). 실패해도 메뉴·섭취량 저장은 막지 않는다(FR-078).
- 경고는 의학적 진단·치료 판단이 아니다(FR-105, OUT-05). 알레르기는 로컬 규칙으로도 항상 확인한다.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import math
import os
import re
import time
from typing import Any, Iterable, Mapping, Protocol
from urllib import error, request

NUTRIENTS = ('energy_kcal', 'protein_g', 'carbohydrate_g', 'fat_g', 'sodium_mg', 'sugar_g', 'fiber_g')
NUTRIENT_LABELS = {'energy_kcal': ('열량', 'kcal'), 'protein_g': ('단백질', 'g'), 'carbohydrate_g': ('탄수화물', 'g'),
                   'fat_g': ('지방', 'g'), 'sodium_mg': ('나트륨', 'mg'), 'sugar_g': ('당류', 'g'),
                   'fiber_g': ('식이섬유', 'g')}
# 1인분 추정값으로 받아들일 상한. 넘으면 그 항목만 버리고 반영 대기로 둔다(임의 보정하지 않음).
NUTRIENT_UPPER = {'energy_kcal': 4000, 'protein_g': 300, 'carbohydrate_g': 600, 'fat_g': 300,
                  'sodium_mg': 15000, 'sugar_g': 400, 'fiber_g': 150}
CAUTION_NUTRIENT = {'limit_energy': 'energy_kcal', 'limit_carbohydrate': 'carbohydrate_g',
                    'limit_sugar': 'sugar_g', 'limit_fat': 'fat_g', 'limit_sodium': 'sodium_mg'}
CAUTION_LEVELS = ('ok', 'caution', 'high')
TIMEOUT_SECONDS = 15.0
DEFAULT_MODEL = 'gpt-5.4-mini'      # Vision(modules/vision/config.py)의 사진 분석 기본 모델과 같은 값
_DOTENV_NAMES = ('OPENAI_API_KEY', 'OPENAI_MEAL_ANALYSIS_MODEL', 'OPENAI_MEAL_REASONING_EFFORT', 'KINI_MEAL_ANALYZER')
MAX_TEXT = 300
MAX_IMAGE_BYTES = 5 * 1024 * 1024
DISCLAIMER = 'AI가 추정한 대략적인 값이며 의학적 진단이 아니에요. 질환 관리는 의료진의 안내를 따르세요.'

# [설계 초안·검수 대상] 직접 입력한 건강 정보 → 줄일 영양소 코드. 질병명으로 새 금지 재료를 만들지 않는다(FR-182).
_CONDITION_RULES = (
    (re.compile(r'당뇨|혈당'), ('limit_sugar', 'limit_carbohydrate')),
    (re.compile(r'고혈압|혈압'), ('limit_sodium',)),
    (re.compile(r'고지혈|이상지질|콜레스테롤|중성지방'), ('limit_fat',)),
)
_GOAL_RULES = (
    (re.compile(r'탄수화물.*(줄|제한|낮)'), ('limit_carbohydrate',)),
    (re.compile(r'당(류|분)?.*(줄|제한|낮)'), ('limit_sugar',)),
    (re.compile(r'나트륨|저염|싱겁'), ('limit_sodium',)),
    (re.compile(r'weight_management|체중|다이어트'), ('limit_energy',)),
)
# 저장된 목표 코드 → 화면 표시 이름(경고 앞 '이름님(근거)'에 쓴다)
_GOAL_LABELS = {'weight_management': '체중 관리'}
_PHONE = re.compile(r'(?:\+?\d{1,3}[-. ]?)?\d{2,4}[-. ]?\d{3,4}[-. ]?\d{4}')
_EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[\w.]+')
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


def _setting(name: str, path: str = '.env') -> str:
    """환경변수 → 현재 폴더 .env 순서로 읽는다. .env에서는 이 모듈이 쓰는 이름만 읽고 값은 기록하지 않는다."""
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


class MealInputError(ValueError):
    """사용자 입력 오류. message는 그대로 화면에 보여 줄 한국어 문구다."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


ERROR_MESSAGES = {
    'config': 'OpenAI 키(OPENAI_API_KEY)가 설정되지 않았어요. .env에 키를 넣고 서버를 다시 켜 주세요.',
    'http_401': 'OpenAI 키가 올바르지 않아요. 키를 확인해 주세요.',
    'http_403': '이 OpenAI 키로는 해당 모델을 쓸 수 없어요. 조직 인증·권한을 확인해 주세요.',
    'http_404': '모델을 찾을 수 없어요. OPENAI_MEAL_ANALYSIS_MODEL 값을 확인해 주세요.',
    'http_400': 'OpenAI가 요청을 거절했어요. 사진이 너무 크거나 모델이 사진·형식을 지원하지 않을 수 있어요.',
    'http_429': 'OpenAI 사용 한도를 넘었어요. 잠시 후 다시 시도하거나 결제·한도를 확인해 주세요.',
    'timeout': '분석이 15초 안에 끝나지 않았어요. 다시 시도해 주세요.',
    'network': 'OpenAI에 연결하지 못했어요. 인터넷 연결을 확인해 주세요.',
    'incomplete_max_output_tokens': '답변이 너무 길어 중간에 끊겼어요. 다시 시도해 주세요.',
    'malformed': 'OpenAI 답변 형식이 예상과 달라요. 다시 시도해 주세요.',
    'failed': '분석에 실패했어요. 다시 시도해 주세요.',
}


class MealAnalysisError(RuntimeError):
    """분석 실패. kind: config | timeout | http | network | malformed | incomplete"""

    def __init__(self, kind: str, detail: str = ''):
        super().__init__(f'{kind}: {detail}' if detail else kind)
        self.kind = kind


# ---------------------------------------------------------------- 건강 정보

def _texts(values) -> list[str]:
    out = []
    for value in values if isinstance(values, list) else []:
        if isinstance(value, str):
            text = value
        elif isinstance(value, Mapping):
            text = value.get('name') or value.get('value') or value.get('label')
        else:
            text = None
        if isinstance(text, str) and text.strip():
            out.append(text.strip()[:60])
    return out


@dataclass(frozen=True)
class HealthProfile:
    """구성원 건강 정보(로컬 전용). 외부로는 caution 코드와 알레르기 재료명만 나간다."""
    member_id: str
    name: str
    allergy_status: str = 'unknown'                 # unknown | none | declared
    allergies: tuple[str, ...] = ()
    conditions: tuple[str, ...] = ()                # 예: 당뇨, 고혈압 (직접 입력값, 자동 수정하지 않음)
    goals: tuple[str, ...] = ()                     # nutrition_goal·strategy
    cautions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)   # 코드 → 근거(질환·목표 이름)
    unmapped_conditions: tuple[str, ...] = ()

    @classmethod
    def from_member(cls, row: Mapping) -> 'HealthProfile':
        """kini_private.members 한 행(id·name·allergy_status·allergies·preferences)을 해석한다."""
        prefs = row.get('preferences') if isinstance(row.get('preferences'), Mapping) else {}
        conditions, goals = [], []
        for entry in prefs.get('food', []) if isinstance(prefs.get('food'), list) else []:
            if not isinstance(entry, Mapping) or not isinstance(entry.get('value'), str):
                continue
            if entry.get('kind') == 'health_condition':
                conditions.append(entry['value'].strip())
            elif entry.get('kind') in ('nutrition_goal', 'strategy'):
                goals.append(_GOAL_LABELS.get(entry['value'].strip(), entry['value'].strip()))
        conditions += _texts(prefs.get('health_constraints'))
        cautions: dict[str, list[str]] = {}
        unmapped = []
        for condition in conditions:
            codes = [c for pattern, cs in _CONDITION_RULES if pattern.search(condition) for c in cs]
            if not codes:
                unmapped.append(condition)
            for code in codes:
                cautions.setdefault(code, []).append(condition)
        for goal in goals:
            for pattern, codes in _GOAL_RULES:
                if pattern.search(goal):
                    for code in codes:
                        cautions.setdefault(code, []).append(goal)
        status = row.get('allergy_status') if row.get('allergy_status') in ('unknown', 'none', 'declared') else 'unknown'
        return cls(str(row['id']), str(row.get('name') or '구성원'), status, tuple(_texts(row.get('allergies'))),
                   tuple(conditions), tuple(goals),
                   {code: tuple(dict.fromkeys(src)) for code, src in cautions.items()}, tuple(unmapped))


# ---------------------------------------------------------------- 입력 검증

@dataclass(frozen=True)
class MealInput:
    text: str | None
    image_bytes: bytes | None = field(default=None, repr=False)
    image_mime: str | None = None

    @property
    def has_image(self) -> bool:
        return self.image_bytes is not None


def _strip_jpeg_metadata(data: bytes) -> bytes:
    """JPEG의 APP1(EXIF·XMP, 위치 정보 포함 가능)·APP13·COM 구간을 뺀다. 화소 데이터는 그대로 둔다."""
    out, i = bytearray(data[:2]), 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise MealInputError('image_invalid', '사진 파일을 읽을 수 없어요. 다른 사진을 골라 주세요.')
        marker = data[i + 1]
        if marker == 0xDA:                      # 화소 데이터 시작: 나머지는 그대로
            out += data[i:]
            return bytes(out)
        length = int.from_bytes(data[i + 2:i + 4], 'big')
        if length < 2 or i + 2 + length > len(data):
            raise MealInputError('image_invalid', '사진 파일이 손상됐어요. 다른 사진을 골라 주세요.')
        if marker not in (0xE1, 0xED, 0xFE):
            out += data[i:i + 2 + length]
        i += 2 + length
    raise MealInputError('image_invalid', '사진 파일이 손상됐어요. 다른 사진을 골라 주세요.')


def _strip_png_metadata(data: bytes) -> bytes:
    """PNG의 텍스트·EXIF·시각 청크를 뺀다."""
    out, i = bytearray(data[:8]), 8
    while i + 12 <= len(data):
        length = int.from_bytes(data[i:i + 4], 'big')
        kind = data[i + 4:i + 8]
        end = i + 12 + length
        if end > len(data):
            break
        if kind not in (b'tEXt', b'zTXt', b'iTXt', b'eXIf', b'tIME'):
            out += data[i:end]
        i = end
        if kind == b'IEND':
            return bytes(out)
    raise MealInputError('image_invalid', '사진 파일이 손상됐어요. 다른 사진을 골라 주세요.')


def prepare_input(text: str | None = None, image: bytes | None = None) -> MealInput:
    """텍스트·사진 중 하나 이상을 검증한다. 전화번호·이메일은 가리고, 사진의 위치 등 부가 정보는 지운다."""
    clean = None
    if text is not None:
        if not isinstance(text, str):
            raise MealInputError('text_invalid', '먹은 음식을 글자로 입력해 주세요.')
        clean = re.sub(r'\s+', ' ', _CONTROL.sub(' ', text)).strip() or None
        if clean and len(clean) > MAX_TEXT:
            raise MealInputError('text_too_long', f'음식 설명은 {MAX_TEXT}자 이내로 줄여 주세요.')
        if clean:
            clean = _EMAIL.sub('[가림]', _PHONE.sub('[가림]', clean))
    if image is not None and not isinstance(image, (bytes, bytearray)):
        raise MealInputError('image_invalid', '사진 파일을 읽을 수 없어요.')
    if image is not None and len(image) == 0:
        image = None
    if clean is None and image is None:
        raise MealInputError('input_required', '먹은 음식을 글로 쓰거나 사진을 올려 주세요.')
    if image is None:
        return MealInput(clean)
    image = bytes(image)
    if len(image) > MAX_IMAGE_BYTES:
        raise MealInputError('image_too_large', '사진이 너무 커요(최대 5MB). 더 작은 사진을 올려 주세요.')
    if image[:3] == b'\xff\xd8\xff':
        return MealInput(clean, _strip_jpeg_metadata(image), 'image/jpeg')
    if image[:8] == b'\x89PNG\r\n\x1a\n':
        return MealInput(clean, _strip_png_metadata(image), 'image/png')
    raise MealInputError('image_type', 'JPG 또는 PNG 사진만 올릴 수 있어요.')


# ---------------------------------------------------------------- 외부 요청 내용

def outbound_request(meal_input: MealInput, profiles: Iterable[HealthProfile]) -> dict:
    """외부 AI로 나갈 내용만 새로 만든다. 이름·ID·질환명·나이는 들어가지 않는다."""
    profiles = list(profiles)
    codes = sorted({code for p in profiles for code in p.cautions})
    allergens = sorted({a for p in profiles if p.allergy_status == 'declared' for a in p.allergies})
    payload = {'food_description': meal_input.text or '', 'has_photo': meal_input.has_image,
               'caution_codes': codes, 'allergens_to_check': allergens}
    assert set(payload) == {'food_description', 'has_photo', 'caution_codes', 'allergens_to_check'}
    return payload


INSTRUCTIONS = """너는 가정용 식사 기록 앱의 영양 추정 도우미다. 사용자가 먹은 음식을 설명한 글과 사진(있으면)을 보고 JSON으로만 답한다.
- foods: 사진·글에서 확인되는 음식 이름(한국어)과 대략적인 양. 확실하지 않으면 confidence를 low로 한다.
- nutrients_per_serving: 사용자가 먹은 1인분 기준 대략적인 추정값. 모르는 항목은 null. 숫자를 지어내지 말고 일반적인 조리 기준으로 추정한다.
- caution_assessments: caution_codes 각각에 대해 이 식사가 그 영양소를 줄여야 하는 사람에게 ok/caution/high 중 무엇인지와 짧은 이유(한국어 1문장). high는 한 끼로 그 영양소가 상당히 많은 경우에만 쓴다.
  - message: 그 사람에게 화면에 그대로 보여 줄 주의·경고 문구(한국어 해요체 1~2문장, 120자 이내). level이 ok면 빈 문자열.
    문장은 반드시 "~해요", "~좋아요"로 끝나는 해요체로 쓴다("~좋다", "~하라"처럼 끝내지 않는다).
    high는 줄이기를 권하는 경고로, caution은 가볍게 참고하라는 말로 쓴다. 이 식사의 어떤 음식·부분 때문에 그 영양소가 많은지와,
    이번 끼니에서 바로 할 수 있는 조언 하나(예: 국물은 남기기, 밥 양 줄이기)를 담는다.
    high 예시: "이 식사는 짬뽕 국물 때문에 나트륨이 많은 편이에요. 이런 음식은 줄이는 것이 좋고, 이번에는 국물을 남겨 보세요."
    caution 예시: "군만두에 지방이 조금 있는 편이에요. 다음 끼니는 담백하게 드시면 좋아요."
    받는 사람의 이름·질환은 알려 주지 않으므로 추측하거나 쓰지 말고 "이 식사는 …"처럼 음식 중심으로 쓴다.
- allergens_present: allergens_to_check 중 이 음식에 들어 있을 수 있는 재료만 고른다.
- allergen_warnings: allergens_present 각각에 대해 화면에 보여 줄 경고 문구(한국어 해요체 1~2문장, 120자 이내). 어떤 음식에 그 재료가
  들어 있을 수 있는지 말하고 먹기 전에 재료를 확인하라고 안내한다. "괜찮다", "안전하다"처럼 먹어도 된다는 말은 하지 않는다.
- is_food: 음식이 아니거나 판단할 수 없으면 false.
- clarification: 음식이나 양을 판단하기 어려우면 사용자에게 물을 질문 1문장, 아니면 null.
질병 진단, 치료, 약에 대한 말은 하지 않고, 겁을 주거나 단정하는 표현(예: 절대, 치명적, 위험합니다)은 쓰지 않는다."""


def response_schema(codes: list[str], allergens: list[str]) -> dict:
    number = {'type': ['number', 'null']}
    code_schema = {'type': 'string', 'enum': codes} if codes else {'type': 'string', 'enum': ['none']}
    allergen_schema = {'type': 'string', 'enum': allergens} if allergens else {'type': 'string', 'enum': ['none']}
    return {'type': 'object', 'additionalProperties': False,
            'required': ['is_food', 'foods', 'nutrients_per_serving', 'caution_assessments', 'allergens_present',
                         'allergen_warnings', 'clarification'],
            'properties': {
                'is_food': {'type': 'boolean'},
                'foods': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                          'required': ['name', 'portion', 'confidence'],
                          'properties': {'name': {'type': 'string'}, 'portion': {'type': 'string'},
                                         'confidence': {'type': 'string', 'enum': ['high', 'medium', 'low']}}}},
                'nutrients_per_serving': {'type': 'object', 'additionalProperties': False, 'required': list(NUTRIENTS),
                                          'properties': {n: number for n in NUTRIENTS}},
                'caution_assessments': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                                        'required': ['code', 'level', 'reason', 'message'],
                                        'properties': {'code': code_schema,
                                                       'level': {'type': 'string', 'enum': list(CAUTION_LEVELS)},
                                                       'reason': {'type': 'string'}, 'message': {'type': 'string'}}}},
                'allergens_present': {'type': 'array', 'items': allergen_schema},
                'allergen_warnings': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                                      'required': ['allergen', 'message'],
                                      'properties': {'allergen': allergen_schema, 'message': {'type': 'string'}}}},
                'clarification': {'type': ['string', 'null']}}}


class MealAnalyzer(Protocol):
    name: str

    def analyze(self, payload: dict, meal_input: MealInput) -> dict: ...


class HttpOpenAIMealAnalyzer:
    """OpenAI Responses API 호출. 키·모델은 호출 시점에 환경변수·.env에서 읽는다. 요청 저장(store)은 끈다."""
    name = 'openai'

    @property
    def model(self) -> str:
        return _setting('OPENAI_MEAL_ANALYSIS_MODEL') or DEFAULT_MODEL

    def __init__(self, timeout_seconds: float = TIMEOUT_SECONDS):
        self.timeout_seconds = min(float(timeout_seconds), TIMEOUT_SECONDS)

    def analyze(self, payload: dict, meal_input: MealInput) -> dict:
        api_key = _setting('OPENAI_API_KEY')
        model = self.model
        if not api_key:
            raise MealAnalysisError('config', 'OPENAI_API_KEY is required')
        content = [{'type': 'input_text', 'text': json.dumps(payload, ensure_ascii=False)}]
        if meal_input.has_image:
            encoded = base64.b64encode(meal_input.image_bytes).decode('ascii')
            content.append({'type': 'input_image', 'image_url': f'data:{meal_input.image_mime};base64,{encoded}',
                            'detail': 'low'})
        body = {'model': model, 'instructions': INSTRUCTIONS, 'input': [{'role': 'user', 'content': content}],
                'text': {'format': {'type': 'json_schema', 'name': 'meal_nutrition_estimate', 'strict': True,
                                    'schema': response_schema(payload['caution_codes'], payload['allergens_to_check'])}},
                'store': False, 'max_output_tokens': 4000}
        effort = _setting('OPENAI_MEAL_REASONING_EFFORT')
        # 추론 모델(gpt-5·o 계열)만 reasoning을 받는다. gpt-4o 등에 보내면 400으로 거절된다.
        if effort in ('none', 'minimal', 'low', 'medium', 'high') and model.startswith(('gpt-5', 'o1', 'o3', 'o4')):
            body['reasoning'] = {'effort': effort}
        req = request.Request('https://api.openai.com/v1/responses', data=json.dumps(body).encode('utf-8'),
                              headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
                              method='POST')
        try:
            with request.urlopen(req, timeout=self.timeout_seconds) as response:
                raw = json.loads(response.read().decode('utf-8'))
        except TimeoutError:
            raise MealAnalysisError('timeout') from None
        except error.HTTPError as exc:
            raise MealAnalysisError('http', str(exc.code)) from None   # 응답 본문(키 일부가 있을 수 있음)은 쓰지 않는다
        except error.URLError as exc:
            raise MealAnalysisError('timeout' if isinstance(exc.reason, TimeoutError) else 'network') from None
        except ValueError:
            raise MealAnalysisError('malformed') from None
        try:
            if raw.get('status') == 'incomplete':
                raise MealAnalysisError('incomplete', str((raw.get('incomplete_details') or {}).get('reason') or ''))
            if raw.get('status') != 'completed':
                raise ValueError('not completed')
            texts = [part['text'] for item in raw['output'] if item.get('type') == 'message'
                     for part in item.get('content', []) if part.get('type') == 'output_text']
            if len(texts) != 1:
                raise ValueError('expected one text')
            return json.loads(texts[0])
        except (KeyError, TypeError, ValueError, AttributeError):
            raise MealAnalysisError('malformed') from None


# 시연용 고정값: 실제 영양 근거가 아니다. 네트워크 없이 흐름을 확인하는 데만 쓴다.
_DEMO_FOODS = (
    ('라면', {'energy_kcal': 500, 'protein_g': 10, 'carbohydrate_g': 79, 'fat_g': 16, 'sodium_mg': 1790, 'sugar_g': 4, 'fiber_g': 3}),
    ('짜장면', {'energy_kcal': 800, 'protein_g': 20, 'carbohydrate_g': 120, 'fat_g': 25, 'sodium_mg': 2400, 'sugar_g': 15, 'fiber_g': 5}),
    ('김치찌개', {'energy_kcal': 250, 'protein_g': 15, 'carbohydrate_g': 10, 'fat_g': 15, 'sodium_mg': 1900, 'sugar_g': 4, 'fiber_g': 3}),
    ('떡볶이', {'energy_kcal': 480, 'protein_g': 9, 'carbohydrate_g': 95, 'fat_g': 6, 'sodium_mg': 1300, 'sugar_g': 22, 'fiber_g': 2}),
    ('짬뽕', {'energy_kcal': 690, 'protein_g': 30, 'carbohydrate_g': 95, 'fat_g': 20, 'sodium_mg': 3000, 'sugar_g': 8, 'fiber_g': 5}),
    ('땅콩', {'energy_kcal': 170, 'protein_g': 7, 'carbohydrate_g': 6, 'fat_g': 14, 'sodium_mg': 5, 'sugar_g': 1, 'fiber_g': 2}),
    ('샐러드', {'energy_kcal': 150, 'protein_g': 5, 'carbohydrate_g': 12, 'fat_g': 9, 'sodium_mg': 300, 'sugar_g': 5, 'fiber_g': 4}),
    ('비빔밥', {'energy_kcal': 600, 'protein_g': 20, 'carbohydrate_g': 90, 'fat_g': 15, 'sodium_mg': 1000, 'sugar_g': 8, 'fiber_g': 6}),
    ('케이크', {'energy_kcal': 350, 'protein_g': 5, 'carbohydrate_g': 45, 'fat_g': 17, 'sodium_mg': 200, 'sugar_g': 30, 'fiber_g': 1}),
)
_DEMO_HIGH = {'energy_kcal': 700, 'carbohydrate_g': 90, 'sugar_g': 20, 'fat_g': 25, 'sodium_mg': 1500}


class FakeMealAnalyzer:
    """네트워크 없는 시연·시험용 분석기. 위 표의 음식 이름만 알아본다(시연용 고정값)."""
    name = 'demo'

    def __init__(self):
        self.calls: list[dict] = []          # 시험에서 외부로 나갈 내용을 확인하려고 기록
        self.fail_with: str | None = None    # 'timeout' 등을 넣으면 그 실패를 흉내 낸다

    def analyze(self, payload: dict, meal_input: MealInput) -> dict:
        self.calls.append(payload)
        if self.fail_with:
            raise MealAnalysisError(self.fail_with)
        text = payload['food_description']
        hits = [(name, facts) for name, facts in _DEMO_FOODS if name in text]
        if not hits:
            return {'is_food': bool(text) or payload['has_photo'], 'foods': [], 'allergens_present': [],
                    'nutrients_per_serving': dict.fromkeys(NUTRIENTS), 'caution_assessments': [], 'allergen_warnings': [],
                    'clarification': '어떤 음식을 얼마나 드셨는지 조금 더 알려 주세요.'}
        totals = {n: sum(f[n] for _, f in hits) for n in NUTRIENTS}
        cautions = []
        for code in payload['caution_codes']:
            nutrient = CAUTION_NUTRIENT[code]
            value, high = totals[nutrient], _DEMO_HIGH[nutrient]
            level = 'high' if value >= high else 'caution' if value >= high / 2 else 'ok'
            label, unit = NUTRIENT_LABELS[nutrient]
            names = '·'.join(n for n, _ in hits)
            message = {'high': f'이 식사는 {names} 때문에 {label}{_josa(label, "이", "가")} 많은 편이에요(약 {value:g}{unit}). '
                               '이런 음식은 줄이는 것이 좋아요. 이번에는 양을 조금 덜어 드세요.',
                       'caution': f'{names}에 {label}{_josa(label, "이", "가")} 조금 있는 편이에요(약 {value:g}{unit}). 참고해 주세요.',
                       'ok': ''}[level]
            cautions.append({'code': code, 'level': level, 'message': message + ' (시연용 문구)' if message else '',
                             'reason': f'{label}{_josa(label, "은", "는")} 약 {value:g}{unit}으로 추정돼요(시연용 값).'})
        present = [a for a in payload['allergens_to_check'] if a in text]
        return {'is_food': True, 'foods': [{'name': n, 'portion': '1인분', 'confidence': 'medium'} for n, _ in hits],
                'nutrients_per_serving': totals, 'caution_assessments': cautions, 'allergens_present': present,
                'allergen_warnings': [{'allergen': a, 'message': f'입력한 음식에 {a}{_josa(a, "이", "가")} 들어 있을 수 있어요. '
                                                                 '드시기 전에 재료를 꼭 확인해 주세요. (시연용 문구)'} for a in present],
                'clarification': None}


def configured_analyzer() -> MealAnalyzer:
    """기본은 OpenAI. 네트워크 없는 시연용 분석기는 KINI_MEAL_ANALYZER=demo일 때만 쓴다(시험·오프라인 시연)."""
    return FakeMealAnalyzer() if _setting('KINI_MEAL_ANALYZER') == 'demo' else HttpOpenAIMealAnalyzer()


# ---------------------------------------------------------------- 결과 검증·경고

@dataclass(frozen=True)
class FoodGuess:
    name: str
    portion: str
    confidence: str


@dataclass(frozen=True)
class HealthWarning:
    member_id: str
    member_name: str
    level: str          # danger(알레르기) | warning(줄이는 것이 좋음) | caution(참고) | info(판단 한계)
    kind: str           # allergy | nutrient | allergy_unknown | condition_unmapped | analysis_unavailable
    message: str
    nutrient: str | None = None
    source: str = 'system'   # ai(AI가 쓴 문구를 검사해 사용) | system(정해진 문구: 판단 한계, AI 문구 없음·부적합)

    def to_dict(self) -> dict:
        return {'member_id': self.member_id, 'member_name': self.member_name, 'level': self.level,
                'kind': self.kind, 'nutrient': self.nutrient, 'message': self.message, 'source': self.source}


@dataclass(frozen=True)
class MealAnalysis:
    status: str                              # completed | not_food | failed | timeout | disabled
    analyzer: str
    foods: tuple[FoodGuess, ...] = ()
    nutrients: Mapping[str, float | None] = field(default_factory=dict)   # 1인분 추정값
    cautions: Mapping[str, tuple[str, str]] = field(default_factory=dict)  # 코드 → (level, reason)
    allergens_present: tuple[str, ...] = ()
    clarification: str | None = None
    warnings: tuple[HealthWarning, ...] = ()
    pending_reasons: Mapping[str, str] = field(default_factory=dict)       # 영양소 → 대기 사유
    latency_ms: float | None = None
    error: str | None = None                                               # 예: http_401, timeout, incomplete_max_output_tokens
    model: str | None = None

    def to_dict(self) -> dict:
        return {'status': self.status, 'analyzer': self.analyzer,
                'foods': [f.__dict__ for f in self.foods],
                'nutrients_per_serving': {n: self.nutrients.get(n) for n in NUTRIENTS},
                'pending_reasons': dict(self.pending_reasons),
                'cautions': {c: {'level': lv, 'reason': r} for c, (lv, r) in self.cautions.items()},
                'allergens_present': list(self.allergens_present), 'clarification': self.clarification,
                'warnings': [w.to_dict() for w in self.warnings],
                'disclaimer': DISCLAIMER, 'latency_ms': self.latency_ms, 'error': self.error,
                'error_message': ERROR_MESSAGES.get(self.error or '', ERROR_MESSAGES['failed'] if self.error else None),
                'model': self.model}


def _short(value, limit) -> str | None:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


# AI 문구에 있으면 쓰지 않고 정해진 문구로 바꾸는 표현(진단·치료·약, 먹어도 된다는 단정, 과한 위협)
_BLOCKED_PHRASES = ('진단', '처방', '치료', '복용', '약물', '약을', '완치', '괜찮아요', '괜찮습니다', '안전해요', '안전합니다',
                    '드셔도 돼요', '드셔도 됩니다', '먹어도 돼요', '먹어도 됩니다', '절대', '치명', '사망')
AI_MESSAGE_LIMIT = 160


def safe_ai_message(value) -> str | None:
    """AI가 쓴 안내 문구를 화면에 써도 되는지 검사한다. 부적합하면 None(정해진 문구로 대신한다)."""
    if not isinstance(value, str):
        return None
    text = ' '.join(value.split())
    if not text or len(text) > AI_MESSAGE_LIMIT or any(c in text for c in '<>{}`') \
            or any(phrase in text for phrase in _BLOCKED_PHRASES):
        return None
    return text


def parse_result(raw: Any, payload: dict) -> dict:
    """AI 응답을 검증한다. 구조가 틀리면 MealAnalysisError('malformed'), 값 하나가 이상하면 그 값만 버린다."""
    if not isinstance(raw, Mapping) or not isinstance(raw.get('is_food'), bool):
        raise MealAnalysisError('malformed', 'is_food')
    foods = []
    for item in raw.get('foods') or []:
        if isinstance(item, Mapping) and _short(item.get('name'), 60):
            confidence = item.get('confidence') if item.get('confidence') in ('high', 'medium', 'low') else 'low'
            foods.append(FoodGuess(_short(item['name'], 60), _short(item.get('portion'), 60) or '', confidence))
    nutrients, pending = {}, {}
    source = raw.get('nutrients_per_serving')
    if not isinstance(source, Mapping):
        raise MealAnalysisError('malformed', 'nutrients')
    for n in NUTRIENTS:
        value = source.get(n)
        if value is None:
            nutrients[n], pending[n] = None, 'ai_value_missing'
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
                or not 0 <= value <= NUTRIENT_UPPER[n]:
            nutrients[n], pending[n] = None, 'ai_value_out_of_range'
        else:
            nutrients[n] = float(value)
    allowed = set(payload['caution_codes'])
    cautions, messages = {}, {}
    for item in raw.get('caution_assessments') or []:
        if isinstance(item, Mapping) and item.get('code') in allowed and item.get('level') in CAUTION_LEVELS:
            cautions[item['code']] = (item['level'], _short(item.get('reason'), 200) or '')
            message = safe_ai_message(item.get('message'))
            if message and item['level'] != 'ok':
                messages[item['code']] = message
    allergens = tuple(a for a in raw.get('allergens_present') or [] if a in payload['allergens_to_check'])
    allergen_messages = {}
    for item in raw.get('allergen_warnings') or []:
        if isinstance(item, Mapping) and item.get('allergen') in payload['allergens_to_check']:
            message = safe_ai_message(item.get('message'))
            if message:
                allergen_messages[item['allergen']] = message
    return {'is_food': raw['is_food'], 'foods': tuple(foods), 'nutrients': nutrients, 'pending': pending,
            'cautions': cautions, 'messages': messages, 'allergens': allergens, 'allergen_messages': allergen_messages,
            'clarification': _short(raw.get('clarification'), 200)}


def _josa(word: str, with_final: str, without_final: str) -> str:
    last = word[-1] if word else ''
    has_final = '가' <= last <= '힣' and (ord(last) - 0xAC00) % 28 != 0
    return with_final if has_final else without_final


def build_warnings(profiles: Iterable[HealthProfile], meal_input: MealInput, foods: Iterable[FoodGuess],
                   cautions: Mapping[str, tuple[str, str]], allergens_present: Iterable[str],
                   analysis_ok: bool, messages: Mapping[str, str] | None = None,
                   allergen_messages: Mapping[str, str] | None = None) -> tuple[HealthWarning, ...]:
    """구성원별 경고. 주의·경고 문구 본문은 AI가 쓴 것(검사 통과분)을 쓰고, 앞에 '이름님(근거):'만 붙인다.
    경고를 낼지와 단계는 AI 판정(level)과 로컬 알레르기 확인으로 정한다. AI 문구가 없거나 부적합하면 정해진 문구를 쓴다.
    알레르기는 AI 결과가 없어도 입력 글·음식 이름에서 로컬로 확인한다. 판단 한계(info) 안내는 항상 정해진 문구다."""
    messages, allergen_messages = messages or {}, allergen_messages or {}
    haystack = ' '.join([meal_input.text or ''] + [f.name for f in foods])
    flagged = set(allergens_present)
    warnings = []
    for p in profiles:
        if p.allergy_status == 'declared':
            for allergen in p.allergies:
                if allergen in flagged or allergen in haystack:
                    ai = allergen_messages.get(allergen)
                    warnings.append(HealthWarning(p.member_id, p.name, 'danger', 'allergy',
                                                  f'{p.name}님({allergen} 알레르기): {ai}' if ai else
                                                  f'{p.name}님은 {allergen} 알레르기가 있어요. 이 음식에 {allergen}{_josa(allergen, "이", "가")} '
                                                  '들어 있을 수 있으니 확인해 주세요.', source='ai' if ai else 'system'))
        elif p.allergy_status == 'unknown':
            warnings.append(HealthWarning(p.member_id, p.name, 'info', 'allergy_unknown',
                                          f'{p.name}님의 알레르기 정보가 아직 확인되지 않아 알레르기 확인은 하지 못했어요.'))
        for code, sources in p.cautions.items():
            nutrient = CAUTION_NUTRIENT[code]
            label = NUTRIENT_LABELS[nutrient][0]
            level, reason = cautions.get(code, (None, ''))
            basis = '·'.join(sources)
            ai = messages.get(code)
            if level == 'high':
                warnings.append(HealthWarning(p.member_id, p.name, 'warning', 'nutrient',
                                              f'{p.name}님({basis}): {ai}' if ai else
                                              f'{p.name}님({basis}): 이 식사는 {label}{_josa(label, "이", "가")} 많은 편으로 추정돼요. '
                                              f'이런 음식은 줄이는 것이 좋아요. {reason}'.strip(), nutrient, 'ai' if ai else 'system'))
            elif level == 'caution':
                warnings.append(HealthWarning(p.member_id, p.name, 'caution', 'nutrient',
                                              f'{p.name}님({basis}): {ai}' if ai else
                                              f'{p.name}님({basis}): {label} 섭취를 조금 주의해 주세요. {reason}'.strip(), nutrient,
                                              'ai' if ai else 'system'))
        if p.cautions and not analysis_ok:
            warnings.append(HealthWarning(p.member_id, p.name, 'info', 'analysis_unavailable',
                                          f'영양 분석이 없어 {p.name}님의 건강 정보에 맞는 주의 여부를 판단하지 못했어요.'))
        for condition in p.unmapped_conditions:
            warnings.append(HealthWarning(p.member_id, p.name, 'info', 'condition_unmapped',
                                          f'{p.name}님의 건강 정보 "{condition}"는 아직 분석 기준이 없어 반영하지 못했어요.'))
    order = {'danger': 0, 'warning': 1, 'caution': 2, 'info': 3}
    return tuple(sorted(warnings, key=lambda w: order[w.level]))


def analyze_meal(meal_input: MealInput, profiles: Iterable[HealthProfile], analyzer: MealAnalyzer) -> MealAnalysis:
    """사용자가 '분석'을 누를 때 한 번 호출한다. 실패해도 예외 대신 실패 상태를 돌려준다(자동 재시도 없음)."""
    profiles = list(profiles)
    payload = outbound_request(meal_input, profiles)
    model = getattr(analyzer, 'model', None)
    started = time.perf_counter()
    try:
        parsed = parse_result(analyzer.analyze(payload, meal_input), payload)
    except MealAnalysisError as exc:
        status = {'timeout': 'timeout', 'config': 'disabled'}.get(exc.kind, 'failed')
        reason = {'timeout': 'ai_timeout', 'config': 'ai_not_configured'}.get(exc.kind, 'ai_failed')
        code = f'{exc.kind}_{exc.args[0].split(": ", 1)[1]}' if exc.kind in ('http', 'incomplete') and ': ' in exc.args[0] else exc.kind
        return MealAnalysis(status, analyzer.name, nutrients=dict.fromkeys(NUTRIENTS),
                            warnings=build_warnings(profiles, meal_input, (), {}, (), False),
                            pending_reasons=dict.fromkeys(NUTRIENTS, reason), error=code, model=model)
    latency = round((time.perf_counter() - started) * 1000, 1)
    if not parsed['is_food']:
        return MealAnalysis('not_food', analyzer.name, nutrients=dict.fromkeys(NUTRIENTS),
                            clarification=parsed['clarification'] or '음식을 알아보지 못했어요. 드신 음식을 글로 알려 주세요.',
                            warnings=build_warnings(profiles, meal_input, (), {}, (), False),
                            pending_reasons=dict.fromkeys(NUTRIENTS, 'not_food'), latency_ms=latency, model=model)
    analysis_ok = any(v is not None for v in parsed['nutrients'].values())
    return MealAnalysis('completed', analyzer.name, parsed['foods'], parsed['nutrients'], parsed['cautions'],
                        parsed['allergens'], parsed['clarification'],
                        build_warnings(profiles, meal_input, parsed['foods'], parsed['cautions'],
                                       parsed['allergens'], analysis_ok, parsed['messages'], parsed['allergen_messages']),
                        parsed['pending'], latency, model=model)
