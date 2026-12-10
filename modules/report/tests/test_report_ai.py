from datetime import date
import io
import json

import pytest

from modules.report import report_ai
from modules.report.report_data import analyze_member, monthly_period, weekly_period
from modules.report.tests.helpers import ACCOUNT, MEMBER, full_day, member

TODAY = date(2026, 12, 7)


def _analysis(kind='weekly', **member_kw):
    row = member(name='홍길순', age=52, allergy_status='declared', allergies=['새우'],
                 preferences={'food': [{'kind': 'health_condition', 'value': '고혈압'},
                                       {'kind': 'dislike', 'value': '가지'}]}, **member_kw)
    meals = [m for d in (1, 2, 3) for m in full_day(date(2026, 12, d))]
    period = weekly_period(TODAY) if kind == 'weekly' else monthly_period(date(2027, 1, 3))
    return analyze_member(row, meals, period)


def test_payload_excludes_personal_information():
    for kind, build in (('weekly', report_ai.weekly_payload), ('monthly', report_ai.monthly_payload)):
        text = json.dumps(build(_analysis(kind)), ensure_ascii=False)
        for secret in ('홍길순', MEMBER, ACCOUNT, '고혈압', '2026-12', '"age"', '52'):
            assert secret not in text, (kind, secret)
        assert 'limit_sodium' in text and '새우' in text and '가지' in text


def _payload():
    return report_ai.weekly_payload(_analysis())


def test_validate_weekly_keeps_only_local_directions():
    payload = _payload()
    direction = {d['nutrient']: d['direction'] for d in payload['directions']}
    assert direction['sodium_mg'] == 'decrease'
    raw = {'headline': '지난주 요약', 'summary': '김치찌개를 자주 드셨어요.',
           'nutrient_guidance': [
               {'nutrient': 'sodium_mg', 'direction': 'increase', 'message': '더 드세요.', 'foods_to_add': [],
                'foods_to_reduce': []},                                              # 방향 불일치 → 버림
               {'nutrient': 'sodium_mg', 'direction': 'decrease', 'message': '국물을 남겨 보세요.',
                'foods_to_add': ['새우볶음', '맑은 국'], 'foods_to_reduce': ['김치찌개', '피자']},
               {'nutrient': 'fat_g', 'direction': 'decrease', 'message': 'x', 'foods_to_add': [],
                'foods_to_reduce': []}],                                             # 로컬 판정 없음 → 버림
           'meal_tips': ['새우 요리는 피하세요.', '채소를 곁들여 보세요.'], 'closing': '응원해요.'}
    result = report_ai.validate_weekly(raw, payload)
    assert set(result['guidance']) == {'sodium_mg'}
    g = result['guidance']['sodium_mg']
    assert g['message'] == '국물을 남겨 보세요.'
    assert g['foods_to_add'] == ['맑은 국']                     # 알레르기 재료 제거
    assert g['foods_to_reduce'] == ['김치찌개']                 # 근거 메뉴만
    assert result['meal_tips'] == ['채소를 곁들여 보세요.']


def test_allergy_related_foods_and_contradicting_directions_are_dropped():
    row = member(allergy_status='declared', allergies=['땅콩'])
    meals = [m for d in (1, 2, 3) for m in full_day(date(2026, 12, d))]
    payload = report_ai.weekly_payload(analyze_member(row, meals, weekly_period(TODAY)))
    assert '견과' in payload['avoid_foods']
    raw = {'headline': '요약', 'summary': '요약이에요.',
           'nutrient_guidance': [{'nutrient': 'protein_g', 'direction': 'increase', 'message': '단백질을 채워 보세요.',
                                  'foods_to_add': ['견과류', '두부', '피넛버터 토스트'], 'foods_to_reduce': []}],
           'meal_tips': ['아침에 견과류를 곁들여 보세요.', '열량을 높여 보세요.',
                         '나트륨은 줄이고 단백질은 늘려 보세요.', '단백질은 줄여 보세요.'],
           'closing': '응원해요.'}
    result = report_ai.validate_weekly(raw, payload)
    assert result['guidance']['protein_g']['foods_to_add'] == ['두부']
    assert result['meal_tips'] == ['나트륨은 줄이고 단백질은 늘려 보세요.']   # 로컬 판정과 같은 문장만


def test_monthly_status_text_must_match_local_status():
    payload = report_ai.monthly_payload(_analysis('monthly'))
    status = {r['nutrient']: r['status'] for r in payload['nutrients']}
    assert status['sodium_mg'] == 'above' and status['protein_g'] == 'below'
    raw = {'headline': 'h', 'habit_summary': 's', 'favorite_comments': [], 'dislike_comments': [],
           'pattern_insights': [], 'closing': 'c', 'management_plan': [],
           'nutrition_status': [{'nutrient': 'sodium_mg', 'message': '나트륨이 기준보다 높아요.'},
                                {'nutrient': 'protein_g', 'message': '단백질이 충분히 많아요.'}]}
    result = report_ai.validate_monthly(raw, payload)
    assert result['nutrition_status'] == {'sodium_mg': '나트륨이 기준보다 높아요.'}


@pytest.mark.parametrize('text', ['고혈압 진단을 받으세요.', '하루 1234mg을 넘기면 안 돼요.', '<b>굵게</b>', '절대 드시지 마세요.'])
def test_unsafe_or_ungrounded_text_is_dropped(text):
    assert report_ai.safe_text(text, report_ai._allowed_numbers(_payload())) is None


def test_numbers_from_payload_are_allowed():
    payload = _payload()
    mean = next(d for d in payload['directions'] if d['nutrient'] == 'sodium_mg')['daily_mean']
    text = f'나트륨이 하루 평균 {mean:,.0f}mg으로 많은 편이에요.'
    assert report_ai.safe_text(text, report_ai._allowed_numbers(payload)) == text


def test_run_failure_returns_status_without_raising():
    writer = report_ai.DemoReportWriter()
    writer.fail_with = 'timeout'
    text, info = report_ai.run(writer, 'weekly', _payload())
    assert text is None and info['status'] == 'timeout' and '15초' in info['error_message']
    malformed = report_ai.DemoReportWriter()
    malformed.override = {'nutrient_guidance': 'not a list'}
    text, info = report_ai.run(malformed, 'weekly', _payload())
    assert info['status'] in ('completed', 'failed')
    disabled, info = report_ai.run(None, 'weekly', _payload())
    assert disabled is None and info['status'] == 'disabled'


def test_openai_writer_without_key_is_config_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)                                  # 작업 폴더 .env를 읽지 않게
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    text, info = report_ai.run(report_ai.OpenAIReportWriter(), 'weekly', _payload())
    assert info['status'] == 'disabled' and info['error'] == 'config'


@pytest.mark.parametrize('model,effort', [('gpt-5.4-mini','low'),('gpt-6-luna','none'),('gpt-6.2-sol','low')])
def test_openai_request_shape(monkeypatch, tmp_path, model, effort):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    monkeypatch.delenv('OPENAI_REPORT_MODEL', raising=False)
    monkeypatch.delenv('OPENAI_MEAL_ANALYSIS_MODEL', raising=False)
    monkeypatch.delenv('OPENAI_REPORT_REASONING_EFFORT', raising=False)
    monkeypatch.setenv('OPENAI_REPORT_MODEL', model)
    seen = {}
    answer = {'headline': '요약', 'summary': '좋아요.', 'nutrient_guidance': [], 'meal_tips': [], 'closing': '응원해요.'}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout):
        seen['timeout'], seen['body'] = timeout, json.loads(req.data)
        return Response(json.dumps({'status': 'completed', 'output': [{'type': 'message', 'content': [
            {'type': 'output_text', 'text': json.dumps(answer, ensure_ascii=False)}]}]}).encode())

    monkeypatch.setattr(report_ai.request, 'urlopen', fake_urlopen)
    text, info = report_ai.run(report_ai.OpenAIReportWriter(timeout_seconds=60), 'weekly', _payload())
    body = seen['body']
    assert info['status'] == 'completed' and text['headline'] == '요약'
    assert seen['timeout'] == 15.0                               # USER-32 상한
    assert body['store'] is False and body['model'] == model and body['reasoning'] == {'effort': effort}
    assert body['text']['format']['strict'] is True
    assert '홍길순' not in json.dumps(body, ensure_ascii=False)
