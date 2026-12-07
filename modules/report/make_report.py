"""주간·월간 식사 보고서 실행 명령 (담당: 조민준).

  # 합성 시연 가구(네트워크·DB 없이 AI 없이)
  python -m modules.report.make_report weekly  --sample --no-ai
  # 합성 시연 가구 + OpenAI 해설(.env의 OPENAI_API_KEY)
  python -m modules.report.make_report monthly --sample
  # 운영 kini_private(읽기 전용, .env의 KINI_PRIVATE_DATABASE_URL)
  python -m modules.report.make_report accounts
  python -m modules.report.make_report members --account <가구 UUID>
  python -m modules.report.make_report weekly  --account <가구 UUID> [--member <구성원 UUID>] [--week-of 2026-11-30]
  python -m modules.report.make_report monthly --account <가구 UUID> [--member <구성원 UUID>] [--month 2026-11]

결과는 --out 폴더(기본 reports/)에 Markdown·JSON으로 저장한다. reports/는 git에 올리지 않는다.
"""
from __future__ import annotations

import argparse
from datetime import date
import json
import os
import sys

from . import report_ai
from .meal_report_service import build_reports
from .render import render
from .report_data import ESTIMATE_POLICIES
from .sample_data import SAMPLE_ACCOUNT_ID, sample_household
from .sources import JsonReportSource, KiniPrivateReportSource, ReportSourceError, connect_from_env


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError('날짜는 YYYY-MM-DD 형식으로 입력해 주세요.') from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='make_report', description='주간·월간 식사 보고서 만들기')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('accounts', 'members', 'weekly', 'monthly'):
        p = sub.add_parser(name)
        src = p.add_mutually_exclusive_group()
        src.add_argument('--sample', action='store_true', help='합성 시연 가구 사용(DB 접속 없음)')
        src.add_argument('--data', help='같은 모양의 JSON 자료 파일')
        if name != 'accounts':
            p.add_argument('--account', help='가구 계정 UUID(--sample이면 생략 가능)')
        if name in ('weekly', 'monthly'):
            p.add_argument('--member', help='구성원 UUID. 생략하면 가구 전체 구성원')
            p.add_argument('--today', type=_date, help='기준 날짜(KST). 생략하면 오늘')
            p.add_argument('--estimates', choices=ESTIMATE_POLICIES,
                           help='AI 추정 영양값: reference(참고로 포함, 기본) | exclude(확정 계산값만)')
            p.add_argument('--no-ai', action='store_true', help='OpenAI 없이 정해진 문구로만 작성')
            p.add_argument('--out', default='reports', help='저장 폴더(기본 reports)')
            p.add_argument('--format', choices=('md', 'json', 'both'), default='both')
        if name == 'weekly':
            p.add_argument('--week-of', type=_date, help='이 날짜가 속한 월~일 주(완료된 주만)')
        if name == 'monthly':
            p.add_argument('--month', help='YYYY-MM(완료된 달만). 생략하면 지난달')
    sub.add_parser('export-sample', help='합성 시연 가구 JSON 출력(자료 형식 확인용)')
    return parser


def _source(args):
    if getattr(args, 'sample', False):
        return JsonReportSource(sample_household())
    if getattr(args, 'data', None):
        return JsonReportSource.from_file(args.data)
    return KiniPrivateReportSource(connect_from_env())


def main(argv=None, *, out=sys.stdout) -> int:
    if hasattr(out, 'reconfigure'):
        try:
            out.reconfigure(encoding='utf-8')
        except (ValueError, OSError):
            pass
    args = _parser().parse_args(argv)
    if args.command == 'export-sample':
        print(json.dumps(sample_household(), ensure_ascii=False, indent=1), file=out)
        return 0
    try:
        source = _source(args)
        if args.command == 'accounts':
            print(json.dumps(source.accounts(), ensure_ascii=False, indent=2), file=out)
            return 0
        account = args.account or (SAMPLE_ACCOUNT_ID if args.sample else None)
        if not account:
            print('--account에 가구 계정 UUID를 넣어 주세요(accounts 명령으로 확인).', file=sys.stderr)
            return 2
        if args.command == 'members':
            rows = [{'member_id': m['id'], 'name': m['name']} for m in source.members(account)]
            print(json.dumps(rows, ensure_ascii=False, indent=2), file=out)
            return 0
        reports = build_reports(args.command, source, account, args.member, today=args.today,
                                week_of=getattr(args, 'week_of', None), month=getattr(args, 'month', None),
                                writer=None if args.no_ai else report_ai.configured_writer(),
                                policy=args.estimates)
    except ReportSourceError as error:
        print(str(error), file=sys.stderr)
        return 2
    except ValueError as error:
        print(f'입력값을 확인해 주세요: {error}', file=sys.stderr)
        return 2
    os.makedirs(args.out, exist_ok=True)
    for report in reports:
        stem = os.path.join(args.out, f'{report["report_type"]}_{report["period"]["start"]}_{report["member"]["id"][:8]}')
        if args.format in ('md', 'both'):
            with open(stem + '.md', 'w', encoding='utf-8') as handle:
                handle.write(render(report))
        if args.format in ('json', 'both'):
            with open(stem + '.json', 'w', encoding='utf-8') as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2, default=str)
        ai = report['ai']
        state = f'AI {ai["status"]}' + (f' ({ai["error_message"]})' if ai['error_message'] and ai['status'] != 'disabled' else '')
        print(f'{report["title"]} · {report["period"]["label"]} · {state} → {stem}.{"md" if args.format != "json" else "json"}',
              file=out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
