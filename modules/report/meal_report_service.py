"""주간·월간 식사 보고서 만들기 (담당: 조민준).

흐름: 데이터 조회(읽기 전용) → 로컬 집계(report_data) → AI 문구(report_ai, 1회·15초) → 검사 → 보고서.
AI가 없거나 실패해도 정해진 문구로 같은 구성의 보고서를 만든다(FR-101·103).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Mapping

from . import report_ai
from .report_data import (ESTIMATE_POLICIES, KST, LABELS, SLOT_LABELS, analyze_member, kst_today,
                          monthly_period, weekly_period)

_DEFAULT = object()

# AI 문구가 없을 때 쓰는 일반 예시 음식(정해진 문구). 알레르기·비선호 이름과 겹치면 뺀다.
FOOD_HINTS = {
    ('protein_g', 'increase'): ('두부', '달걀', '생선구이', '닭가슴살', '콩자반'),
    ('fiber_g', 'increase'): ('나물 반찬', '잡곡밥', '브로콜리', '미역', '사과'),
    ('carbohydrate_g', 'increase'): ('잡곡밥', '고구마', '감자'),
    ('fat_g', 'increase'): ('들기름 나물', '고등어구이', '아보카도'),
    ('sodium_mg', 'decrease'): ('맑은 국', '생채소 쌈', '구이·찜 요리'),
    ('sugar_g', 'decrease'): ('생과일 조금', '무가당 요구르트', '보리차'),
    ('carbohydrate_g', 'decrease'): ('채소 반찬', '두부 요리', '잡곡밥 2/3공기'),
    ('fat_g', 'decrease'): ('구이·찜 요리', '두부 요리', '나물 무침'),
    ('energy_kcal', 'decrease'): ('채소 위주 반찬', '국물 적은 요리', '구이·찜 요리'),
}


def _josa(word: str, with_final: str, without_final: str) -> str:
    last = word[-1] if word else ''
    has_final = '가' <= last <= '힣' and (ord(last) - 0xAC00) % 28 != 0
    return with_final if has_final else without_final


def fmt(value, unit: str = '') -> str:
    return '-' if value is None else f'{value:,.1f}{unit}'


def target_text(info: Mapping) -> str:
    if info.get('target_range'):
        r = info['target_range']
        return f'{fmt(r["min"])}~{fmt(r["max"], info["unit"])}'
    return fmt(info.get('target'), info['unit']) if info.get('target') is not None else '목표 없음'


def _hints(nutrient: str, direction: str, avoid: Iterable[str]) -> list[str]:
    avoid = list(avoid)
    return [f for f in FOOD_HINTS.get((nutrient, direction), ())
            if not any(a in f or f in a for a in avoid)][:3]


STATUS_PHRASES = {'below': '목표보다 적은 편이에요', 'met': '목표에 도달했어요',
                  'below_range': '권장 범위보다 적은 편이에요', 'within_range': '권장 범위 안이에요',
                  'above_range': '권장 범위보다 많은 편이에요', 'above': '목표보다 많은 편이에요',
                  'within_limit': '목표 이내예요'}


def _system_direction_message(d: Mapping, horizon: str = '다음 주') -> str:
    label, unit = d['label'], d['unit']
    josa = _josa(label, '이', '가')
    est = '(AI 추정 포함)' if d['basis'] == 'includes_estimate' else ''
    goal = target_text(d)
    if d['direction'] == 'increase':
        return (f'{label}{josa} 하루 평균 {fmt(d["daily_mean"], unit)}{est}로 목표({goal})보다 적은 편이에요. '
                f'{horizon}에는 {label}{josa} 많은 음식을 한 끼에 하나씩 곁들여 보세요.')
    return (f'{label}{josa} 하루 평균 {fmt(d["daily_mean"], unit)}{est}로 목표({goal})보다 많은 편이에요. '
            f'{horizon}에는 {label}{josa} 많은 메뉴의 양이나 횟수를 조금씩 줄여 보세요.')


def _avoid(analysis: Mapping) -> list[str]:
    """권장 음식에서 뺄 이름: 알레르기 재료·관련어(로컬 규칙)와 비선호 음식."""
    return list(dict.fromkeys([*report_ai.allergy_terms(analysis['allergens']),
                               *(d['name'] for d in analysis['dislikes'])]))


def _top_menu_text(analysis: Mapping, n: int = 3) -> str | None:
    menus = analysis['menus'][:n]
    return ', '.join(f'{m["name"]}({m["count"]}번)' for m in menus) if menus else None


# ---------------------------------------------------------------- 주간

def weekly_sections(analysis: Mapping, ai: Mapping | None) -> dict:
    ai = ai or {}
    rec, suf = analysis['recording'], analysis['sufficiency']
    avoid = _avoid(analysis)
    top = _top_menu_text(analysis)
    summary = (f'지난주에는 {rec["recorded_meals"]}끼를 기록했고, 아침·점심·저녁이 모두 기록된 날은 '
               f'{rec["full_record_days"]}일이에요.' + (f' 자주 드신 메뉴는 {top}이에요.' if top else ''))
    guidance = ai.get('guidance') or {}
    fill, reduce = [], []
    for d in analysis['directions']:
        g = guidance.get(d['nutrient']) or {}
        row = {'nutrient': d['nutrient'], 'label': d['label'], 'unit': d['unit'],
               'daily_mean': d['daily_mean'], 'target': target_text(d), 'basis': d['basis'],
               'complete_days': d['complete_days'],
               'message': g.get('message') or _system_direction_message(d),
               'message_source': 'ai' if g.get('message') else 'system',
               'foods_to_add': g.get('foods_to_add') or _hints(d['nutrient'], d['direction'], avoid),
               'sources': [{'menu': s['menu'], 'count': s['count'], 'per_meal': s['per_meal']} for s in d['top_sources']]}
        if d['direction'] == 'increase':
            fill.append(row)
        else:
            row['foods_to_reduce'] = g.get('foods_to_reduce') or [s['menu'] for s in d['top_sources'][:2]]
            reduce.append(row)
    tips = list(ai.get('meal_tips') or [])
    if not tips:
        if not suf['sufficient']:
            tips.append('아침·점심·저녁을 빠짐없이 기록하면 다음 주 보고서에서 영양을 더 정확하게 안내해 드릴 수 있어요.')
        empty = max(rec['slot_counts'].items(), key=lambda kv: kv[1].get('unrecorded', 0) + kv[1].get('draft', 0))
        if empty[1].get('unrecorded', 0) + empty[1].get('draft', 0) >= 3:
            tips.append(f'{empty[0]} 기록이 자주 비어 있어요. {empty[0]}을 드신 뒤 바로 기록해 보세요.')
        if not analysis['directions'] and suf['sufficient']:
            tips.append('지난주 기록에서는 크게 늘리거나 줄일 영양소가 보이지 않았어요. 지금처럼 골고루 드세요.')
    return {'headline': ai.get('headline') or '지난주 식사 돌아보기',
            'summary': ai.get('summary') or summary,
            'fill': fill, 'reduce': reduce, 'tips': tips[:3],
            'closing': ai.get('closing') or '다음 주도 꾸준히 기록해 보세요.',
            'record_question': suf['question']}


# ---------------------------------------------------------------- 월간

def monthly_sections(analysis: Mapping, ai: Mapping | None) -> dict:
    ai = ai or {}
    rec = analysis['recording']
    top = _top_menu_text(analysis, 5)
    repeated = [r['menu'] for r in analysis['repeated_menus'][:3]]
    habit = [f'지난달에는 {rec["recorded_meals"]}끼를 기록했어요(먹지 않음 {rec["skipped_meals"]}끼, '
             f'기록 없음 {rec["unrecorded_meals"]}끼).']
    if top:
        habit.append(f'자주 드신 메뉴는 {top}이에요.')
    if repeated:
        habit.append(f'{", ".join(repeated)}{_josa(repeated[-1], "은", "는")} 2주 이상 연속으로 매주 드셨어요.')
    patterns = list(ai.get('pattern_insights') or [])
    if not patterns:
        for slot, counts in rec['slot_counts'].items():
            if counts.get('skipped', 0) >= 4:
                patterns.append(f'{slot}을 거른 날이 {counts["skipped"]}일 있었어요.')
            missing = counts.get('unrecorded', 0) + counts.get('draft', 0)
            if missing >= 7:
                patterns.append(f'{slot} 기록이 없는 날이 {missing}일이에요. 기록이 없는 날은 분석에서 빠졌어요.')
    status_rows = []
    for n, info in analysis['nutrients'].items():
        message = (ai.get('nutrition_status') or {}).get(n)
        if not message:
            if info['status'] in ('insufficient', 'no_target'):
                message = ('계산 가능한 날이 부족해 판단하지 않았어요.' if info['status'] == 'insufficient'
                           else '설정된 목표가 없어 섭취량만 보여 드려요.')
            else:
                message = f'하루 평균 {fmt(info["daily_mean"], info["unit"])}로 {STATUS_PHRASES[info["status"]]}.'
        status_rows.append({'nutrient': n, 'label': info['label'], 'unit': info['unit'],
                            'daily_mean': info['daily_mean'], 'complete_days': info['complete_days'],
                            'target': target_text(info), 'status': info['status'],
                            'status_label': info['status_label'], 'direction': info['direction'],
                            'basis': info['basis'], 'message': message})
    plan = list(ai.get('management_plan') or [])
    if not plan:
        avoid = _avoid(analysis)
        for d in analysis['directions'][:3]:
            verb = '채워 가기' if d['direction'] == 'increase' else '줄여 가기'
            hints = _hints(d['nutrient'], d['direction'], avoid)
            actions = [_system_direction_message(d, '다음 달')]
            if hints:
                actions.append(f'예: {", ".join(hints)}')
            plan.append({'title': f'{d["label"]} {verb}', 'actions': actions})
        if not plan:
            plan.append({'title': '기록 이어 가기', 'actions': [
                '아침·점심·저녁을 모두 기록한 날이 많을수록 영양 상태를 더 정확하게 볼 수 있어요.']})
    fav = ai.get('favorite_comments') or {}
    dis = ai.get('dislike_comments') or {}
    return {'headline': ai.get('headline') or '지난달 식습관 돌아보기',
            'habit_summary': ai.get('habit_summary') or ' '.join(habit),
            'favorites': [{**f, 'comment': fav.get(f['name'])} for f in analysis['favorites']],
            'dislikes': [{**d, 'comment': dis.get(d['name'])} for d in analysis['dislikes']],
            'patterns': patterns[:3], 'nutrition_status': status_rows, 'plan': plan[:3],
            'weekly_trend': analysis['weekly_trend'],
            'closing': ai.get('closing') or '다음 달도 꾸준히 기록하며 건강한 식습관을 이어 가요.'}


# ---------------------------------------------------------------- 진입점

def _policy(policy: str | None) -> str:
    policy = policy or report_ai.setting('KINI_REPORT_ESTIMATES') or 'reference'
    if policy not in ESTIMATE_POLICIES:
        raise ValueError(f'AI 추정값 사용 방식은 {"/".join(ESTIMATE_POLICIES)} 중 하나여야 해요.')
    return policy


def build_reports(kind: str, source, account_id: str, member_id: str | None = None, *, today: date | None = None,
                  week_of: date | None = None, month: str | None = None, writer=_DEFAULT,
                  policy: str | None = None) -> list[dict]:
    """구성원별 보고서 목록. writer=None이면 AI 없이 정해진 문구만 쓴다."""
    if kind not in ('weekly', 'monthly'):
        raise ValueError("kind must be 'weekly' or 'monthly'")
    today = today or kst_today()
    period = weekly_period(today, week_of) if kind == 'weekly' else monthly_period(today, month)
    policy = _policy(policy)
    writer = report_ai.configured_writer() if writer is _DEFAULT else writer
    members = source.members(account_id, member_id)
    if not members:
        raise ValueError('보고서를 만들 구성원을 찾을 수 없어요.')
    history_start = period.start - timedelta(days=7)       # 반복 선호(연속 두 주) 판단용 직전 주
    meals = source.meals(account_id, history_start, period.end, [m['id'] for m in members])
    reports = []
    for row in members:
        analysis = analyze_member(row, [m for m in meals if _day(m) >= period.start], period, policy=policy,
                                  history=[m for m in meals if _day(m) < period.start])
        if hasattr(source,'supplement_analysis'):
            source.supplement_analysis(analysis,meals,policy)
        payload = (report_ai.weekly_payload if kind == 'weekly' else report_ai.monthly_payload)(analysis)
        ai_text, ai_info = report_ai.run(writer, kind, payload)
        sections = (weekly_sections if kind == 'weekly' else monthly_sections)(analysis, ai_text)
        notices = list(analysis['notices'])
        if ai_info['error_message']:
            notices.append(ai_info['error_message'])
        name = analysis['member']['name']
        title = (f'{name}님의 주간 식사 보고서' if kind == 'weekly' else f'{name}님의 월간 식사 보고서')
        reports.append({'report_type': kind, 'title': title,
                        'generated_at': datetime.now(timezone.utc).astimezone(KST).isoformat(timespec='seconds'),
                        'member': analysis['member'], 'period': analysis['period'], 'estimate_policy': policy,
                        'sections': sections, 'analysis': analysis, 'ai': ai_info, 'notices': notices,
                        'disclaimer': report_ai.DISCLAIMER, 'basis': 'recorded_meals_only', 'diagnosis': False})
    return reports


def _day(meal: Mapping) -> date:
    value = meal['meal_date']
    return value if isinstance(value, date) else date.fromisoformat(str(value))


__all__ = ['build_reports', 'weekly_sections', 'monthly_sections', 'LABELS', 'SLOT_LABELS']
