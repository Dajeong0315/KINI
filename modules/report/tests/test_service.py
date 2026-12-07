from datetime import date
import json

from modules.report import make_report, report_ai
from modules.report.meal_report_service import build_reports
from modules.report.render import render
from modules.report.sample_data import SAMPLE_ACCOUNT_ID, sample_household
from modules.report.sources import JsonReportSource
from modules.report.tests.helpers import ACCOUNT, full_day, member

TODAY = date(2026, 12, 7)


def _source(meals, row=None):
    row = row or member()
    for m in meals:
        m['meal_date'] = m['meal_date'].isoformat()
    return JsonReportSource({'accounts': [{'id': ACCOUNT, 'members': [row], 'meals': meals}]})


def test_weekly_report_with_ai_failure_falls_back_to_system_text():
    meals = [m for d in (1, 2, 3) for m in full_day(date(2026, 12, d))]
    writer = report_ai.DemoReportWriter()
    writer.fail_with = 'network'
    [report] = build_reports('weekly', _source(meals), ACCOUNT, today=TODAY, writer=writer)
    s = report['sections']
    assert report['ai']['status'] == 'failed'
    assert {r['nutrient'] for r in s['reduce']} == {'sodium_mg'}
    assert s['reduce'][0]['message_source'] == 'system' and '나트륨' in s['reduce'][0]['message']
    assert s['reduce'][0]['foods_to_reduce'] == ['김치찌개']
    assert any('OpenAI에 연결하지 못했어요' in n for n in report['notices'])
    md = render(report)
    assert '## 앞으로 채워 나갈 영양소·음식' in md and '## 앞으로 줄여 갈 영양소·음식' in md


def test_weekly_insufficient_record_asks_question():
    [report] = build_reports('weekly', _source(full_day(date(2026, 12, 1))), ACCOUNT, today=TODAY, writer=None)
    assert report['sections']['record_question'].startswith('주간 기록이 충분하지 않아요')
    assert report['sections']['fill'] == [] and report['sections']['reduce'] == []
    assert '[기록하기]' in render(report)


def test_ai_text_is_used_when_valid():
    meals = [m for d in (1, 2, 3) for m in full_day(date(2026, 12, d))]
    writer = report_ai.DemoReportWriter()
    [report] = build_reports('weekly', _source(meals), ACCOUNT, today=TODAY, writer=writer)
    assert report['ai']['status'] == 'completed'
    assert report['sections']['reduce'][0]['message_source'] == 'ai'
    kind, payload = writer.calls[0]
    assert kind == 'weekly' and '시험엄마' not in json.dumps(payload, ensure_ascii=False)


def test_sample_household_monthly_and_weekly(tmp_path):
    source = JsonReportSource(sample_household())
    for kind in ('weekly', 'monthly'):
        reports = build_reports(kind, source, SAMPLE_ACCOUNT_ID, today=TODAY, writer=report_ai.DemoReportWriter())
        assert len(reports) == 2
        for report in reports:
            md = render(report)
            assert report['member']['name'] in md and report['disclaimer'] in md
            json.dumps(report, ensure_ascii=False, default=str)
    monthly = build_reports('monthly', source, SAMPLE_ACCOUNT_ID, today=TODAY, writer=None)
    mom = next(r for r in monthly if r['member']['name'] == '엄마')
    assert mom['sections']['dislikes'][0]['name'] == '가지'
    assert mom['analysis']['directions'][0]['nutrient'] == 'sodium_mg'      # 고혈압 → 나트륨 우선


def test_cli_writes_markdown_and_json(tmp_path, capsys):
    code = make_report.main(['weekly', '--sample', '--no-ai', '--today', '2026-12-07', '--out', str(tmp_path)])
    assert code == 0
    assert len(list(tmp_path.glob('*.md'))) == 2 and len(list(tmp_path.glob('*.json'))) == 2
    assert make_report.main(['monthly', '--sample', '--no-ai', '--today', '2026-12-07', '--month', '2026-12',
                             '--out', str(tmp_path)]) == 2                    # 끝나지 않은 달
