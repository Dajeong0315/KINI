"""먹은 음식 글·사진을 OpenAI로 바로 분석해 보는 명령 (직접 시험용, 저장 없음).

  python -m modules.meal_record.try_analysis --text "짬뽕 한 그릇"
  python -m modules.meal_record.try_analysis --photo 점심.jpg --account <계정 UUID> --member 할머니,아빠
키는 환경변수 또는 현재 폴더 .env의 OPENAI_API_KEY. Supabase는 --account를 줄 때만 조회(읽기 전용)한다.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .meal_analysis import (NUTRIENT_LABELS, NUTRIENTS, HealthProfile, MealInputError, analyze_meal,
                            configured_analyzer, outbound_request, prepare_input)


def _profiles(account: str | None, names: list[str]) -> list[HealthProfile]:
    if not account:
        if names:
            raise SystemExit('--member는 --account(가구 UUID)와 함께 써 주세요.')
        return []
    from .meal_reminder_kini_private import KiniPrivateMealSource, _connect_from_env
    rows = KiniPrivateMealSource(_connect_from_env()).member_profiles(account)
    profiles = [HealthProfile.from_member(r) for r in rows]
    if not names:
        return []
    chosen = [p for p in profiles if p.name in names or p.member_id in names]
    missing = set(names) - {p.name for p in chosen} - {p.member_id for p in chosen}
    if missing:
        raise SystemExit(f'구성원을 찾지 못했어요: {", ".join(sorted(missing))} (있는 이름: {", ".join(p.name for p in profiles)})')
    return chosen


def main(argv=None, out=sys.stdout) -> int:
    parser = argparse.ArgumentParser(prog='try_analysis', description='먹은 음식 OpenAI 바로 분석(저장 없음)')
    parser.add_argument('--text', help='먹은 음식 설명(300자 이내)')
    parser.add_argument('--photo', help='음식 사진 파일(JPG·PNG, 5MB 이하)')
    parser.add_argument('--account', help='Supabase kini_private 가구 UUID(구성원 건강 정보 조회용)')
    parser.add_argument('--member', default='', help='쉼표로 구분한 구성원 이름 또는 UUID')
    parser.add_argument('--json', action='store_true', help='전체 결과를 JSON으로 출력')
    args = parser.parse_args(argv)
    try:
        image = Path(args.photo).read_bytes() if args.photo else None
    except OSError:
        print(f'사진 파일을 열 수 없어요: {args.photo}', file=out)
        return 2
    try:
        meal_input = prepare_input(args.text, image)
    except MealInputError as exc:
        print(exc.message, file=out)
        return 2
    profiles = _profiles(args.account, [n.strip() for n in args.member.split(',') if n.strip()])
    analyzer = configured_analyzer()
    print(f'분석 중… ({analyzer.name} {getattr(analyzer, "model", "")})', file=out)
    result = analyze_meal(meal_input, profiles, analyzer).to_dict()
    if args.json:
        print(json.dumps({**result, 'sent_to_ai': outbound_request(meal_input, profiles)}, ensure_ascii=False, indent=2), file=out)
        return 0 if result['status'] == 'completed' else 1
    if result['status'] != 'completed':
        print(f'분석 실패: {result["error_message"] or result["clarification"] or result["status"]}', file=out)
    else:
        print('추정 음식: ' + (', '.join(f'{f["name"]}({f["portion"]})' for f in result['foods']) or '-'), file=out)
        if result['clarification']:
            print(f'확인 질문: {result["clarification"]}', file=out)
        print('1인분 기준 대략적인 영양:', file=out)
        for n in NUTRIENTS:
            value = result['nutrients_per_serving'][n]
            label, unit = NUTRIENT_LABELS[n]
            print(f'  {label:5} {"반영 대기" if value is None else f"{value:.1f} {unit}"}', file=out)
    for w in result['warnings']:
        print(f'[{ {"danger": "위험", "warning": "주의", "caution": "참고", "info": "안내"}[w["level"]] }] {w["message"]}', file=out)
    if any(w['level'] != 'info' for w in result['warnings']):
        print(result['disclaimer'], file=out)
    return 0 if result['status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
