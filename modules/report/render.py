"""보고서 dict → Markdown (담당: 조민준). 화면 연결 전 확인·공유용 출력이다."""
from __future__ import annotations

from typing import Mapping

from .meal_report_service import _josa, fmt, target_text
from .report_data import SLOTS, SLOT_LABELS

_STATE = {'skipped': '먹지 않음', 'unrecorded': '기록 없음', 'draft': '작성 중'}


def _cell(cell: Mapping) -> str:
    if cell['state'] == 'recorded':
        return ', '.join(cell['menus']) or '기록'
    return f'_{_STATE.get(cell["state"], cell["state"])}_'


def _escape(text) -> str:
    return str(text).replace('|', '/').replace('\n', ' ')


def _header(report: Mapping) -> list[str]:
    period = report['period']
    kind = '지난 월~일' if report['report_type'] == 'weekly' else '지난달'
    est = 'AI 추정값 참고 포함' if report['estimate_policy'] == 'reference' else '확정 계산값만 사용'
    ai = report['ai']
    ai_text = f'AI 해설: {ai["writer"]}·{ai["model"]}' if ai['status'] == 'completed' else 'AI 해설 없음(정해진 문구)'
    return [f'# {report["title"]}', '',
            f'> 기간: {period["label"]} ({kind}, 한국 시간) · {est} · {ai_text}  ',
            f'> {report["disclaimer"]}', '']


def _sources(row: Mapping) -> str:
    unit = row['unit']
    return ', '.join(f'{s["menu"]}({s["count"]}번, 한 번에 약 {fmt(s["per_meal"], unit)})' for s in row['sources'])


def _record_table(analysis: Mapping) -> list[str]:
    lines = ['| 날짜 | ' + ' | '.join(SLOT_LABELS[s] for s in SLOTS) + ' |', '| --- | --- | --- | --- |']
    for day in analysis['recording']['by_day']:
        cells = ' | '.join(_escape(_cell(day['slots'][s])) for s in SLOTS)
        lines.append(f'| {day["date"][5:]}({day["weekday"]}) | {cells} |')
    return lines


def _nutrient_table(analysis: Mapping) -> list[str]:
    lines = ['| 영양소 | 하루 평균 | 계산 가능한 날 | 목표 | 상태 |', '| --- | --- | --- | --- | --- |']
    for info in analysis['nutrients'].values():
        mean = fmt(info['daily_mean'], info['unit'])
        if info['basis'] == 'includes_estimate':
            mean += ' (추정 포함)'
        lines.append(f'| {info["label"]} | {mean} | {info["complete_days"]}일 | {target_text(info)} | '
                     f'{info["status_label"]} |')
    return lines


def render_weekly(report: Mapping) -> str:
    s, a = report['sections'], report['analysis']
    out = _header(report)
    out += [f'## {s["headline"]}', '', s['summary'], '']
    if s['record_question']:
        out += [f'**{s["record_question"]}** — [기록하기] / [지금은 안 할게요]', '']
    out += ['## 끼니별 기록', ''] + _record_table(a) + ['']
    out += ['## 영양 섭취 요약 (하루 평균, 3끼 모두 계산 가능한 날 기준)', ''] + _nutrient_table(a) + ['']
    out += ['## 앞으로 채워 나갈 영양소·음식', '']
    if s['fill']:
        for row in s['fill']:
            out += [f'### {row["label"]} 채우기', '', row['message'], '']
            if row['foods_to_add']:
                out.append(f'- 곁들이면 좋은 음식: {", ".join(row["foods_to_add"])}')
            if row['sources']:
                out.append(f'- 지난주 {row["label"]}{_josa(row["label"], "을", "를")} 많이 준 메뉴: {_sources(row)}')
            out.append('')
    else:
        out += ['이번 기록에서 더 채워야 한다고 판단한 영양소는 없어요.', '']
    out += ['## 앞으로 줄여 갈 영양소·음식', '']
    if s['reduce']:
        for row in s['reduce']:
            out += [f'### {row["label"]} 줄이기', '', row['message'], '']
            if row['foods_to_reduce']:
                out.append(f'- 줄여 볼 메뉴: {", ".join(row["foods_to_reduce"])}')
            if row['foods_to_add']:
                out.append(f'- 대신 고를 만한 음식: {", ".join(row["foods_to_add"])}')
            if row['sources']:
                out.append(f'- 근거: {_sources(row)}')
            out.append('')
    else:
        out += ['이번 기록에서 줄여야 한다고 판단한 영양소는 없어요.', '']
    if s['tips']:
        out += ['## 다음 주 식단 팁', ''] + [f'- {t}' for t in s['tips']] + ['']
    out += [f'_{s["closing"]}_', '', '## 판단 기준과 한계', ''] + [f'- {n}' for n in report['notices']]
    return '\n'.join(out) + '\n'


def render_monthly(report: Mapping) -> str:
    s, a = report['sections'], report['analysis']
    out = _header(report)
    out += [f'## {s["headline"]}', '', s['habit_summary'], '']
    out += ['## 자주 먹은 음식', '', '| 메뉴 | 횟수 | 먹은 날 | 끼니 |', '| --- | --- | --- | --- |']
    for m in a['menus'][:10]:
        slots = ', '.join(f'{k} {v}' for k, v in m['slots'].items())
        out.append(f'| {_escape(m["name"])} | {m["count"]} | {m["days"]}일 | {slots} |')
    if not a['menus']:
        out.append('| (기록 없음) | - | - | - |')
    out += ['', '## 좋아하는 음식', '']
    for f in s['favorites']:
        line = f'- **{f["name"]}** — 근거: {", ".join(f["evidence"])}'
        out.append(line + (f'  \n  {f["comment"]}' if f.get('comment') else ''))
    if not s['favorites']:
        out.append('- 아직 좋아한다고 볼 만한 반복 메뉴·평가가 없어요.')
    out += ['', '## 피하는 음식', '']
    for d in s['dislikes']:
        line = f'- **{d["name"]}** — 근거: {", ".join(d["evidence"])}'
        out.append(line + (f'  \n  {d["comment"]}' if d.get('comment') else ''))
    if not s['dislikes']:
        out.append('- 직접 입력한 비선호나 "별로였어요" 평가가 없어요. (먹지 않은 것만으로 싫어한다고 추정하지 않아요.)')
    if a['allergens']:
        out.append(f'- 알레르기(항상 제외): {", ".join(a["allergens"])}')
    out += ['', '## 끼니 패턴', '', '| 끼니 | 기록 | 먹지 않음 | 기록 없음 |', '| --- | --- | --- | --- |']
    for slot, c in a['recording']['slot_counts'].items():
        out.append(f'| {slot} | {c.get("recorded", 0)} | {c.get("skipped", 0)} | '
                   f'{c.get("unrecorded", 0) + c.get("draft", 0)} |')
    out += [''] + [f'- {p}' for p in s['patterns']] + ['']
    out += ['## 영양 상태 (하루 평균, 3끼 모두 계산 가능한 날 기준)', '',
            '| 영양소 | 하루 평균 | 계산 가능한 날 | 목표 | 상태 | 설명 |', '| --- | --- | --- | --- | --- | --- |']
    for r in s['nutrition_status']:
        mean = fmt(r['daily_mean'], r['unit']) + (' (추정 포함)' if r['basis'] == 'includes_estimate' else '')
        out.append(f'| {r["label"]} | {mean} | {r["complete_days"]}일 | {r["target"]} | {r["status_label"]} | '
                   f'{_escape(r["message"])} |')
    if s['weekly_trend']:
        out += ['', '### 주차별 추이 (하루 평균)', '',
                '| 주차 | 계산 가능한 날 | 열량 | 단백질 | 나트륨 | 당류 |', '| --- | --- | --- | --- | --- | --- |']
        for i, w in enumerate(s['weekly_trend'], 1):
            m = w['daily_mean']
            out.append(f'| {i}주차 ({w["week_start"][5:]}~{w["week_end"][5:]}) | {w["complete_days"]}일 | '
                       f'{fmt(m["energy_kcal"], "kcal")} | {fmt(m["protein_g"], "g")} | {fmt(m["sodium_mg"], "mg")} | '
                       f'{fmt(m["sugar_g"], "g")} |')
    out += ['', '## 다음 달 영양 관리 계획', '']
    for p in s['plan']:
        out += [f'### {p["title"]}', ''] + [f'- {x}' for x in p['actions']] + ['']
    out += [f'_{s["closing"]}_', '', '## 판단 기준과 한계', ''] + [f'- {n}' for n in report['notices']]
    return '\n'.join(out) + '\n'


def render(report: Mapping) -> str:
    return render_weekly(report) if report['report_type'] == 'weekly' else render_monthly(report)
