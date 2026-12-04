"""먹은 음식 분석·건강 경고 시험. 실제 OpenAI는 호출하지 않는다(요청 내용은 가짜 응답으로 확인)."""
import io
import json

import pytest

from modules.meal_record import meal_analysis as ma
from modules.meal_record.meal_analysis import (FakeMealAnalyzer, HealthProfile, HttpOpenAIMealAnalyzer,
                                               MealAnalysisError, MealInputError, analyze_meal, outbound_request,
                                               parse_result, prepare_input)

# 운영 시연 가구와 같은 모양(preferences.food[kind]) — 값은 시험용
DAD = {'id': 'm-dad', 'name': '아빠', 'allergy_status': 'unknown', 'allergies': [],
       'preferences': {'food': [{'kind': 'health_condition', 'value': '당뇨'}], 'health_constraints': []}}
MOM = {'id': 'm-mom', 'name': '엄마', 'allergy_status': 'none', 'allergies': [],
       'preferences': {'food': [{'kind': 'nutrition_goal', 'value': '탄수화물 섭취 줄이기'},
                                {'kind': 'strategy', 'value': 'weight_management'},
                                {'kind': 'strategy', 'value': 'protein_management'}]}}
GMA = {'id': 'm-gma', 'name': '할머니', 'allergy_status': 'declared', 'allergies': ['땅콩', {'name': '새우'}],
       'preferences': {'food': [{'kind': 'dislike', 'value': '매운 음식'}, {'kind': 'health_condition', 'value': '고혈압'},
                                {'kind': 'health_condition', 'value': '통풍'}]}}
PROFILES = [HealthProfile.from_member(r) for r in (DAD, MOM, GMA)]


def jpeg_with_exif():
    app0 = b'\xff\xe0' + (16).to_bytes(2, 'big') + b'JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'
    exif_body = b'Exif\x00\x00GPS-37.5665,126.9780'
    app1 = b'\xff\xe1' + (len(exif_body) + 2).to_bytes(2, 'big') + exif_body
    return b'\xff\xd8' + app0 + app1 + b'\xff\xda\x00\x08\x01\x01\x00\x00?\x00' + b'\x12\x34pixels' + b'\xff\xd9'


def png_with_text():
    def chunk(kind, data):
        return len(data).to_bytes(4, 'big') + kind + data + b'\x00\x00\x00\x00'
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', b'\x00' * 13) + chunk(b'tEXt', b'Location\x00Seoul home')
            + chunk(b'IDAT', b'pixels') + chunk(b'IEND', b''))


# ---------------------------------------------------------------- 건강 정보 해석

def test_health_profile_maps_conditions_and_goals_to_nutrient_codes():
    dad, mom, gma = PROFILES
    assert set(dad.cautions) == {'limit_sugar', 'limit_carbohydrate'}
    assert dad.cautions['limit_sugar'] == ('당뇨',)
    assert set(mom.cautions) == {'limit_carbohydrate', 'limit_energy'}      # protein_management는 기준 없음
    assert set(gma.cautions) == {'limit_sodium'}
    assert gma.unmapped_conditions == ('통풍',)
    assert gma.allergies == ('땅콩', '새우')


def test_disease_names_never_create_banned_ingredients():
    # FR-182: 질병명만으로 금지 재료를 만들지 않는다 → 코드는 영양소 줄이기뿐
    assert all(code.startswith('limit_') for p in PROFILES for code in p.cautions)


# ---------------------------------------------------------------- 입력 검증

def test_input_requires_text_or_photo():
    for text in (None, '', '   '):
        with pytest.raises(MealInputError) as err:
            prepare_input(text, None)
        assert err.value.code == 'input_required'


def test_text_is_limited_and_contact_details_are_masked():
    with pytest.raises(MealInputError):
        prepare_input('가' * 301)
    cleaned = prepare_input('짬뽕 먹음\x07 010-1234-5678 me@example.com').text
    assert cleaned == '짬뽕 먹음 [가림] [가림]'


def test_jpeg_location_metadata_is_removed_before_sending():
    meal = prepare_input(None, jpeg_with_exif())
    assert meal.image_mime == 'image/jpeg'
    assert b'GPS' not in meal.image_bytes and b'Exif' not in meal.image_bytes
    assert meal.image_bytes.endswith(b'pixels\xff\xd9') and b'JFIF' in meal.image_bytes


def test_png_text_chunks_are_removed():
    meal = prepare_input('', png_with_text())
    assert meal.image_mime == 'image/png' and b'Seoul' not in meal.image_bytes and b'IDAT' in meal.image_bytes


@pytest.mark.parametrize('data,code', [(b'GIF89a....', 'image_type'), (b'\xff\xd8\xff' + b'\x00' * 10, 'image_invalid'),
                                       (b'\xff\xd8\xff' + b'\x00' * (5 * 1024 * 1024), 'image_too_large')],
                         ids=['gif', 'broken_jpeg', 'over_5mb'])
def test_bad_images_are_rejected(data, code):
    with pytest.raises(MealInputError) as err:
        prepare_input(None, data)
    assert err.value.code == code


# ---------------------------------------------------------------- 외부로 나가는 내용

def test_outbound_request_has_no_names_ids_ages_or_disease_names():
    payload = outbound_request(prepare_input('짬뽕'), PROFILES)
    assert payload == {'food_description': '짬뽕', 'has_photo': False,
                       'caution_codes': ['limit_carbohydrate', 'limit_energy', 'limit_sodium', 'limit_sugar'],
                       'allergens_to_check': ['땅콩', '새우']}
    wire = json.dumps(payload, ensure_ascii=False)
    for secret in ('아빠', '엄마', '할머니', 'm-dad', '당뇨', '고혈압', '통풍', '탄수화물 섭취 줄이기'):
        assert secret not in wire


def test_undeclared_allergies_are_not_sent():
    profile = HealthProfile.from_member({**GMA, 'allergy_status': 'unknown'})
    assert outbound_request(prepare_input('밥'), [profile])['allergens_to_check'] == []


# ---------------------------------------------------------------- 응답 검증

def payload():
    return outbound_request(prepare_input('짬뽕'), PROFILES)


def good_raw(**over):
    raw = {'is_food': True, 'foods': [{'name': '짬뽕', 'portion': '1그릇', 'confidence': 'high'}],
           'nutrients_per_serving': {'energy_kcal': 690, 'protein_g': 30, 'carbohydrate_g': 95, 'fat_g': 20,
                                     'sodium_mg': 3000, 'sugar_g': 8, 'fiber_g': None},
           'caution_assessments': [{'code': 'limit_sodium', 'level': 'high', 'reason': '국물이 짜요.'}],
           'allergens_present': ['새우'], 'clarification': None}
    raw.update(over)
    return raw


def test_parse_keeps_valid_values_and_marks_missing_as_pending():
    parsed = parse_result(good_raw(), payload())
    assert parsed['nutrients']['sodium_mg'] == 3000.0 and parsed['nutrients']['fiber_g'] is None
    assert parsed['pending'] == {'fiber_g': 'ai_value_missing'}
    assert parsed['cautions'] == {'limit_sodium': ('high', '국물이 짜요.')}
    assert parsed['allergens'] == ('새우',)


def test_parse_drops_out_of_range_values_unknown_codes_and_unsent_allergens():
    raw = good_raw(nutrients_per_serving={**good_raw()['nutrients_per_serving'], 'sodium_mg': 99999, 'fat_g': -1,
                                          'protein_g': True},
                   caution_assessments=[{'code': 'limit_protein', 'level': 'high', 'reason': 'x'},
                                        {'code': 'limit_fat', 'level': 'high', 'reason': 'x'},
                                        {'code': 'limit_sugar', 'level': 'severe', 'reason': 'x'}],
                   allergens_present=['우유'])
    parsed = parse_result(raw, payload())
    assert parsed['pending'] == {'sodium_mg': 'ai_value_out_of_range', 'fat_g': 'ai_value_out_of_range',
                                 'protein_g': 'ai_value_out_of_range', 'fiber_g': 'ai_value_missing'}
    assert parsed['cautions'] == {} and parsed['allergens'] == ()


@pytest.mark.parametrize('raw', [None, [], {'is_food': 'yes'}, {'is_food': True, 'nutrients_per_serving': []}])
def test_malformed_response_raises(raw):
    with pytest.raises(MealAnalysisError):
        parse_result(raw, payload())


# ---------------------------------------------------------------- 경고

class StaticAnalyzer:
    name = 'openai'

    def __init__(self, raw=None, error=None):
        self.raw, self.error = raw, error

    def analyze(self, payload, meal_input):
        if self.error:
            raise MealAnalysisError(self.error)
        return self.raw


def levels(analysis, member_id):
    return [(w.level, w.kind, w.nutrient) for w in analysis.warnings if w.member_id == member_id]


def test_high_sodium_warns_hypertension_member_and_allergy_is_danger():
    analysis = analyze_meal(prepare_input('짬뽕'), PROFILES, StaticAnalyzer(good_raw()))
    assert analysis.status == 'completed'
    gma = levels(analysis, 'm-gma')
    assert ('danger', 'allergy', None) in gma and ('warning', 'nutrient', 'sodium_mg') in gma
    assert ('info', 'condition_unmapped', None) in gma
    assert analysis.warnings[0].level == 'danger'                       # 위험이 먼저
    assert ('info', 'allergy_unknown', None) in levels(analysis, 'm-dad')
    assert not [w for w in levels(analysis, 'm-dad') if w[1] == 'nutrient']   # 당 관련 판단 없음 → 경고 없음
    message = next(w.message for w in analysis.warnings if w.kind == 'nutrient')
    assert '할머니님(고혈압)' in message and '줄이는 것이 좋아요' in message
    assert '진단' not in message


def test_caution_level_is_softer_than_warning():
    raw = good_raw(caution_assessments=[{'code': 'limit_sugar', 'level': 'caution', 'reason': '조금 달아요.'},
                                        {'code': 'limit_carbohydrate', 'level': 'ok', 'reason': ''}])
    analysis = analyze_meal(prepare_input('짬뽕'), PROFILES, StaticAnalyzer(raw))
    assert [w for w in levels(analysis, 'm-dad') if w[1] == 'nutrient'] == [('caution', 'nutrient', 'sugar_g')]


@pytest.mark.parametrize('kind,status,reason', [('timeout', 'timeout', 'ai_timeout'), ('http', 'failed', 'ai_failed'),
                                                ('config', 'disabled', 'ai_not_configured')])
def test_ai_failure_keeps_local_allergy_check_and_marks_all_nutrients_pending(kind, status, reason):
    analysis = analyze_meal(prepare_input('땅콩 들어간 샐러드'), PROFILES, StaticAnalyzer(error=kind))
    assert analysis.status == status
    assert set(analysis.pending_reasons.values()) == {reason} and all(v is None for v in analysis.nutrients.values())
    assert ('danger', 'allergy', None) in levels(analysis, 'm-gma')
    assert ('info', 'analysis_unavailable', None) in levels(analysis, 'm-dad')


def test_not_food_asks_for_text():
    analysis = analyze_meal(prepare_input(None, png_with_text()), PROFILES,
                            StaticAnalyzer(good_raw(is_food=False, clarification=None)))
    assert analysis.status == 'not_food' and '글로' in analysis.clarification


def test_fake_analyzer_is_offline_and_marked_demo():
    fake = FakeMealAnalyzer()
    analysis = analyze_meal(prepare_input('라면 한 그릇'), PROFILES, fake)
    assert analysis.analyzer == 'demo' and fake.calls[0]['food_description'] == '라면 한 그릇'
    assert analysis.nutrients['sodium_mg'] == 1790


def test_configured_analyzer_is_openai_unless_demo_is_requested(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)                                    # 실제 .env를 읽지 않게
    monkeypatch.delenv('KINI_MEAL_ANALYZER', raising=False)
    assert isinstance(ma.configured_analyzer(), HttpOpenAIMealAnalyzer)
    monkeypatch.setenv('KINI_MEAL_ANALYZER', 'demo')
    assert isinstance(ma.configured_analyzer(), FakeMealAnalyzer)


def test_settings_come_from_dotenv_only_for_known_names(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ('OPENAI_API_KEY', 'OPENAI_MEAL_ANALYSIS_MODEL', 'KINI_MEAL_ANALYZER', 'OTHER_SECRET'):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / '.env').write_text('OPENAI_MEAL_ANALYSIS_MODEL="m-1"\nOTHER_SECRET=x\n', encoding='utf-8')
    assert ma._setting('OPENAI_MEAL_ANALYSIS_MODEL') == 'm-1' and ma._setting('OTHER_SECRET') == ''
    monkeypatch.setenv('OPENAI_MEAL_ANALYSIS_MODEL', 'env-wins')
    assert ma._setting('OPENAI_MEAL_ANALYSIS_MODEL') == 'env-wins'


# ---------------------------------------------------------------- OpenAI 요청 형식(네트워크 없음)

class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_http_analyzer_sends_strict_schema_without_storage(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test-key-123456')
    monkeypatch.setenv('OPENAI_MEAL_ANALYSIS_MODEL', 'test-model')
    seen = {}

    def fake_urlopen(req, timeout):
        seen['body'], seen['timeout'], seen['url'] = json.loads(req.data), timeout, req.full_url
        out = {'status': 'completed', 'output': [{'type': 'message', 'content': [
            {'type': 'output_text', 'text': json.dumps(good_raw(), ensure_ascii=False)}]}]}
        return FakeResponse(json.dumps(out).encode())

    monkeypatch.setattr(ma.request, 'urlopen', fake_urlopen)
    meal = prepare_input('짬뽕', jpeg_with_exif())
    analysis = analyze_meal(meal, PROFILES, HttpOpenAIMealAnalyzer(timeout_seconds=60))
    body = seen['body']
    assert analysis.status == 'completed' and seen['timeout'] == 15.0          # USER-32: 최대 15초
    assert seen['url'] == 'https://api.openai.com/v1/responses'
    assert body['store'] is False and body['model'] == 'test-model'
    assert body['text']['format']['strict'] is True
    image = body['input'][0]['content'][1]
    assert image['type'] == 'input_image' and image['image_url'].startswith('data:image/jpeg;base64,')
    wire = json.dumps(body, ensure_ascii=False)
    for secret in ('할머니', 'm-gma', '고혈압', '당뇨', 'GPS'):
        assert secret not in wire


def test_http_analyzer_timeout_and_missing_key(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_MEAL_ANALYSIS_MODEL', raising=False)
    assert analyze_meal(prepare_input('밥'), PROFILES, HttpOpenAIMealAnalyzer()).status == 'disabled'
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test-key-123456')
    calls = []

    def slow(req, timeout):
        calls.append(json.loads(req.data)['model'])
        raise TimeoutError()

    monkeypatch.setattr(ma.request, 'urlopen', slow)
    assert analyze_meal(prepare_input('밥'), PROFILES, HttpOpenAIMealAnalyzer()).status == 'timeout'
    assert calls == [ma.DEFAULT_MODEL]                                           # 기본 모델, 자동 재시도 없음


# ---------------------------------------------------------------- 오류 안내·직접 시험 명령

@pytest.mark.parametrize('kind,detail,code', [('http', '401', 'http_401'), ('http', '429', 'http_429'),
                                              ('incomplete', 'max_output_tokens', 'incomplete_max_output_tokens'),
                                              ('network', '', 'network'), ('config', '', 'config')])
def test_failures_have_korean_messages(kind, detail, code):
    class Failing:
        name, model = 'openai', 'm-test'

        def analyze(self, payload, meal_input):
            raise MealAnalysisError(kind, detail)
    result = analyze_meal(prepare_input('밥'), PROFILES, Failing()).to_dict()
    assert result['error'] == code and result['model'] == 'm-test'
    assert result['error_message'] == ma.ERROR_MESSAGES[code]


def test_incomplete_openai_response_is_reported(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test-key-123456')
    out = {'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'}, 'output': []}
    monkeypatch.setattr(ma.request, 'urlopen', lambda req, timeout: FakeResponse(json.dumps(out).encode()))
    result = analyze_meal(prepare_input('밥'), PROFILES, HttpOpenAIMealAnalyzer())
    assert (result.status, result.error) == ('failed', 'incomplete_max_output_tokens')


def test_reasoning_effort_is_sent_only_when_configured(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test-key-123456')
    bodies = []

    def capture(req, timeout):
        bodies.append(json.loads(req.data))
        raise TimeoutError()
    monkeypatch.setattr(ma.request, 'urlopen', capture)
    analyze_meal(prepare_input('밥'), [], HttpOpenAIMealAnalyzer())
    monkeypatch.setenv('OPENAI_MEAL_REASONING_EFFORT', 'low')
    analyze_meal(prepare_input('밥'), [], HttpOpenAIMealAnalyzer())
    monkeypatch.setenv('OPENAI_MEAL_ANALYSIS_MODEL', 'gpt-4o-mini')               # 추론 모델 아님 → 보내지 않음
    analyze_meal(prepare_input('밥'), [], HttpOpenAIMealAnalyzer())
    assert 'reasoning' not in bodies[0] and bodies[1]['reasoning'] == {'effort': 'low'}
    assert 'reasoning' not in bodies[2] and bodies[2]['model'] == 'gpt-4o-mini'


def test_try_analysis_command_prints_korean_result(monkeypatch, tmp_path):
    from modules.meal_record import try_analysis
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('KINI_MEAL_ANALYZER', 'demo')
    out = io.StringIO()
    assert try_analysis.main(['--text', '라면 한 그릇'], out=out) == 0
    assert '추정 음식: 라면(1인분)' in out.getvalue() and '나트륨' in out.getvalue()
    out = io.StringIO()
    assert try_analysis.main([], out=out) == 2 and '글로 쓰거나 사진' in out.getvalue()
    out = io.StringIO()
    assert try_analysis.main(['--photo', str(tmp_path / 'none.jpg')], out=out) == 2
    with pytest.raises(SystemExit):
        try_analysis.main(['--text', '밥', '--member', '할머니'], out=io.StringIO())


# ---------------------------------------------------------------- AI가 쓴 주의·경고 문구

def test_ai_written_messages_are_used_with_member_prefix():
    raw = good_raw(caution_assessments=[{'code': 'limit_sodium', 'level': 'high', 'reason': '국물이 짜요.',
                                         'message': '이 식사는 짬뽕 국물 때문에 나트륨이 많은 편이에요. 국물은 남기는 게 좋아요.'},
                                        {'code': 'limit_sugar', 'level': 'ok', 'reason': '', 'message': ''}],
                   allergen_warnings=[{'allergen': '새우', 'message': '짬뽕 해물에 새우가 들어 있을 수 있어요. 재료를 확인해 주세요.'}])
    analysis = analyze_meal(prepare_input('짬뽕'), PROFILES, StaticAnalyzer(raw))
    nutrient = next(w for w in analysis.warnings if w.kind == 'nutrient')
    assert nutrient.message == '할머니님(고혈압): 이 식사는 짬뽕 국물 때문에 나트륨이 많은 편이에요. 국물은 남기는 게 좋아요.'
    assert nutrient.source == 'ai' and nutrient.level == 'warning'
    allergy = next(w for w in analysis.warnings if w.kind == 'allergy')
    assert allergy.message.startswith('할머니님(새우 알레르기): 짬뽕 해물에') and allergy.source == 'ai'
    assert all(w.source == 'system' for w in analysis.warnings if w.level == 'info')   # 판단 한계 안내는 정해진 문구
    assert analysis.to_dict()['warnings'][0]['source'] == 'ai'


@pytest.mark.parametrize('bad', ['', '   ', '당뇨 진단을 받으셨다면 피하세요.', '이 정도는 드셔도 됩니다.', '절대 드시면 안 돼요.',
                                 '<b>짜요</b>', '가' * 161, None, 123])
def test_unsafe_or_missing_ai_message_falls_back_to_fixed_text(bad):
    raw = good_raw(caution_assessments=[{'code': 'limit_sodium', 'level': 'high', 'reason': '국물이 짜요.', 'message': bad}],
                   allergen_warnings=[{'allergen': '새우', 'message': bad}])
    analysis = analyze_meal(prepare_input('짬뽕'), PROFILES, StaticAnalyzer(raw))
    nutrient = next(w for w in analysis.warnings if w.kind == 'nutrient')
    assert nutrient.source == 'system' and '줄이는 것이 좋아요' in nutrient.message
    allergy = next(w for w in analysis.warnings if w.kind == 'allergy')
    assert allergy.source == 'system' and '확인해 주세요' in allergy.message


def test_ai_message_cannot_change_level_or_add_unrequested_warnings():
    raw = good_raw(caution_assessments=[{'code': 'limit_sodium', 'level': 'ok', 'reason': '', 'message': '짜니까 줄이세요.'},
                                        {'code': 'limit_protein', 'level': 'high', 'reason': '', 'message': '단백질이 많아요.'}],
                   allergen_warnings=[{'allergen': '우유', 'message': '우유가 있어요.'}], allergens_present=[])
    analysis = analyze_meal(prepare_input('짬뽕'), PROFILES, StaticAnalyzer(raw))
    assert not [w for w in analysis.warnings if w.kind in ('nutrient', 'allergy')]


def test_porridge_name_is_not_blocked():
    assert ma.safe_ai_message('이 식사는 전복죽이라 나트륨이 조금 있는 편이에요.') is not None


def test_schema_requires_message_fields():
    schema = ma.response_schema(['limit_sodium'], ['새우'])
    assert 'allergen_warnings' in schema['required']
    assert 'message' in schema['properties']['caution_assessments']['items']['required']
    assert schema['properties']['allergen_warnings']['items']['properties']['allergen']['enum'] == ['새우']


def test_demo_analyzer_writes_messages_too():
    analysis = analyze_meal(prepare_input('짬뽕'), PROFILES, FakeMealAnalyzer())
    assert any(w.source == 'ai' and '시연용 문구' in w.message for w in analysis.warnings if w.kind == 'nutrient')
