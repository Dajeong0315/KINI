"""현장(실제 냉장고) 검증 집계 — 정답표 CSV 와 captures/<촬영 ID>/result.json 을 대조해 REQ-11 지표를 계산.

  python tools/eval_field.py --template field_truth.csv     # 빈 정답표(예시 행 포함) 만들기 → 엑셀로 열어 채움
  python tools/eval_field.py field_truth.csv                # 전체 시행 집계
  python tools/eval_field.py field_truth.csv --split test   # 검증용(test) 시행만 (튜닝용 tune 제외)
  python tools/eval_field.py field_truth.csv --out reports/field_eval   # 보고서·시행별 판정 CSV 저장

정답표 열 (UTF-8, 엑셀에서 'CSV UTF-8' 로 저장)
  trial_id   시행 번호 (자유)
  scenario   S1~S10 등 (자유, 시나리오별 집계에 씀)
  split      tune(튜닝용) / test(검증용). 비우면 test
  capture_id 촬영 ID 전체 또는 끝부분 (예: 175108-057, 175108). 하나로 특정돼야 함
  added      넣은 것   예: "치즈 1, 오렌지 2" · "cheese 1 @R1" · 비우면 없음
  removed    꺼낸 것   형식 같음
  note       메모 (집계에 안 씀)

품목 이름은 한글 이름(우유)·영문 id(milk)·이름의 일부(햄·소시지 → 햄)·사용자가 붙인 이름(감자) 모두 됨.
개수를 안 쓰면 1개. '@L1'(또는 '@L,1') 처럼 칸을 쓰면 칸 정확도도 셈 (L/R × 1=위 칸, 2=아래 칸).

지표 (정답의 '변화 항목' = 품목 × 넣음/꺼냄 1개 단위)
  종류 정확도   정답 변화 항목 중, 결과에도 같은 품목·같은 방향(넣음/꺼냄)이 있는 비율
  개수 일치율   정답 변화 항목 중, 품목·방향·개수까지 같은 비율
  시행 완전 일치 시행의 결과 변화가 정답과 정확히 같은 비율 (정답에 없는 변화가 하나라도 있으면 불일치)
  오탐          정답에 없는 변화 항목 수 / 변화 없음(정답이 비어 있는) 시행 중 변화를 보고한 비율
  처리 시간     result.json latency_sec (문 닫힘 촬영 → 결과 후보 준비). 95번째 백분위수와 10초 이내 비율
DB 원장 정합성(확인 전 불변·재전송 중복)은 이 도구가 보지 않음 → tools/show_vision_ledger.py 로 따로 확인.
사진·DB 를 바꾸지 않고 읽기만 함.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TARGET_ACC = 0.90
TARGET_LATENCY = 10.0
TARGET_LATENCY_SHARE = 0.95
TARGET_FP = 0.05
COLUMNS = ["trial_id", "scenario", "split", "capture_id", "added", "removed", "note"]
TEMPLATE_ROWS = [
    ["1", "S1 단일 입고", "test", "175108-057", "치즈 1 @R1", "", "예시 행 — 지우고 쓰세요"],
    ["2", "S2 단일 출고", "test", "180436-053", "", "치즈 1", ""],
    ["3", "S3 복수 입출고", "tune", "", "사과 1, 오렌지 2", "우유 1", "capture_id 는 촬영 후 화면·로그에서 복사"],
    ["4", "S5 변화 없음", "test", "", "", "", "문만 열었다 닫기"],
]


# ---------------------------------------------------------------- 품목 이름 → id
def _key(s: str) -> str:
    return re.sub(r"[\s_\-·.()]", "", str(s)).lower()


def build_aliases(items: dict) -> dict[str, str]:
    """한글 이름·영문 id·'·' 로 나뉜 이름 조각 → item_id."""
    out = {}
    for iid, info in items.items():
        name = info.get("name", "")
        for a in [iid, name, *re.split(r"[·/]", name)]:
            if a and _key(a):
                out.setdefault(_key(a), iid)
    return out


def load_aliases() -> dict[str, str]:
    try:
        import config  # noqa: WPS433 (실행 위치와 무관하게 ROOT 의 config)
        return build_aliases(config.ITEMS)
    except Exception as e:  # config 를 못 읽어도 사용자 이름·영문 id 비교는 됨
        print(f"[경고] config.ITEMS 를 읽지 못해 이름 별칭 없이 비교합니다 ({type(e).__name__})", file=sys.stderr)
        return {}


def canon(name: str, aliases: dict[str, str]) -> str:
    """비교용 품목 키. 알려진 품목이면 item_id, 아니면(사용자 이름 등) 이름 그대로 정규화."""
    k = _key(name)
    return aliases.get(k, k)


# ---------------------------------------------------------------- 정답 문자열 해석
_ENTRY = re.compile(r"^\s*(?P<name>.+?)\s*(?:[x×*]?\s*(?P<qty>\d+)\s*개?)?\s*(?:@\s*(?P<loc>[LRC]\s*[,\-/]?\s*\d))?\s*$", re.I)


def parse_changes(text: str) -> list[tuple[str, int, str | None]]:
    """'치즈 1 @R,1, 오렌지 2' → [('치즈', 1, 'R,1'), ('오렌지', 2, None)]."""
    text = (text or "").strip()
    if not text or text in ("-", "없음", "0"):
        return []
    # 칸 표기의 쉼표(R,1)는 항목 구분이 아니므로 먼저 보호
    protected = re.sub(r"@\s*([LRC])\s*,\s*(\d)", r"@\1#\2", text, flags=re.I)
    out = []
    for part in re.split(r"[,;\n]", protected):
        part = part.strip().replace("#", ",")
        if not part:
            continue
        m = _ENTRY.match(part)
        # 칸 표기가 틀렸거나('@2,L') 이름 없이 숫자만 있으면 오류 — 잘못 적은 정답을 조용히 다른 품목으로 세지 않게
        if not m or "@" in m.group("name") or not re.search(r"[^\d\s]", m.group("name")):
            raise ValueError(f"해석할 수 없는 항목: {part!r} (예: '치즈 1', '오렌지 2 @L1')")
        loc = m.group("loc")
        loc = re.sub(r"[\s,\-/]", "", loc).upper() if loc else None     # R1 · R,1 · R-1 → 'R,1'
        out.append((m.group("name").strip(), int(m.group("qty") or 1), f"{loc[0]},{loc[1:]}" if loc else None))
    return out


# ---------------------------------------------------------------- 촬영 결과
def find_capture(cap_dir: Path, cid: str, all_ids: list[str]) -> tuple[Path | None, str]:
    cid = (cid or "").strip()
    if not cid:
        return None, "capture_id 비어 있음"
    if (cap_dir / cid / "result.json").exists():
        return cap_dir / cid, ""
    hits = [c for c in all_ids if c.endswith(cid) or cid in c]
    if len(hits) == 1:
        return cap_dir / hits[0], ""
    return None, ("촬영을 찾을 수 없음" if not hits else f"여러 촬영과 일치 ({len(hits)}개) — 더 길게 적으세요")


def result_changes(r: dict, aliases: dict[str, str]) -> dict[tuple[str, str], dict]:
    """result.json → {(품목 키, 'added'|'removed'): {qty, locs, name}}."""
    out = {}
    for side in ("added", "removed"):
        for e in r.get(side) or []:
            iid, name = e.get("item_id") or "", e.get("name") or ""
            # 사용자 품목(user_N)은 id 가 실행마다 다를 수 있어 입력한 이름으로 비교
            k = canon(name, aliases) if iid.startswith("user_") or iid not in aliases.values() else iid
            d = out.setdefault((k, side), {"qty": 0, "locs": [], "name": name or iid})
            d["qty"] += int(e.get("quantity") or 0)
            d["locs"] += list(e.get("locations") or [])
    return out


# ---------------------------------------------------------------- 시행 판정
@dataclass
class Trial:
    trial_id: str
    scenario: str
    split: str
    capture_id: str
    error: str = ""
    latency: float | None = None
    decision: str | None = None
    needs_confirmation: bool = False
    unknown_after: int = 0
    expected: dict = field(default_factory=dict)
    predicted: dict = field(default_factory=dict)
    type_ok: int = 0
    count_ok: int = 0
    loc_total: int = 0
    loc_ok: int = 0
    extra: int = 0

    @property
    def n_expected(self) -> int:
        return len(self.expected)

    @property
    def exact(self) -> bool:
        return not self.error and self.count_ok == self.n_expected and self.extra == 0

    def summary(self, which: str) -> str:
        d = self.expected if which == "expected" else self.predicted
        return ", ".join(f"{'+' if s == 'added' else '-'}{v['name']} {v['qty']}" for (k, s), v in sorted(d.items())) or "변화 없음"


def judge(row: dict, cap_dir: Path, all_ids: list[str], aliases: dict[str, str]) -> Trial:
    t = Trial(trial_id=row.get("trial_id", "").strip(), scenario=(row.get("scenario") or "").strip() or "-",
              split=(row.get("split") or "test").strip().lower() or "test", capture_id=(row.get("capture_id") or "").strip())
    try:
        for side in ("added", "removed"):
            for name, qty, loc in parse_changes(row.get(side, "")):
                d = t.expected.setdefault((canon(name, aliases), side), {"qty": 0, "locs": [], "name": name})
                d["qty"] += qty
                if loc:
                    d["locs"] += [loc] * qty
    except ValueError as e:
        t.error = f"정답 형식 오류: {e}"
        return t
    path, err = find_capture(cap_dir, t.capture_id, all_ids)
    if path is None:
        t.error = err
        return t
    t.capture_id = path.name
    try:
        r = json.loads((path / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        t.error = f"result.json 을 읽을 수 없음 ({type(e).__name__})"
        return t
    t.latency = r.get("latency_sec")
    t.decision = r.get("decision")
    t.needs_confirmation = bool(r.get("needs_confirmation"))
    t.unknown_after = int((r.get("unknown") or {}).get("after") or 0)
    t.predicted = result_changes(r, aliases)
    for key, exp in t.expected.items():
        got = t.predicted.get(key)
        if got is None:
            continue
        t.type_ok += 1
        t.count_ok += int(got["qty"] == exp["qty"])
        if exp["locs"]:
            t.loc_total += len(exp["locs"])
            pool = list(got["locs"])
            for loc in exp["locs"]:
                if loc in pool:
                    pool.remove(loc)
                    t.loc_ok += 1
    t.extra = sum(1 for k in t.predicted if k not in t.expected)
    return t


# ---------------------------------------------------------------- 집계
def percentile(values: list[float], q: float) -> float | None:
    """선형 보간 백분위수 (q: 0~100)."""
    v = sorted(values)
    if not v:
        return None
    pos = (len(v) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def aggregate(trials: list[Trial]) -> dict:
    ok = [t for t in trials if not t.error]
    n_exp = sum(t.n_expected for t in ok)
    lat = [float(t.latency) for t in ok if isinstance(t.latency, (int, float))]
    empty = [t for t in ok if t.n_expected == 0]
    rate = lambda a, b: a / b if b else None
    return {
        "trials": len(trials), "valid": len(ok), "errors": len(trials) - len(ok),
        "expected_items": n_exp,
        "type_acc": rate(sum(t.type_ok for t in ok), n_exp),
        "count_acc": rate(sum(t.count_ok for t in ok), n_exp),
        "exact": rate(sum(t.exact for t in ok), len(ok)),
        "loc_acc": rate(sum(t.loc_ok for t in ok), sum(t.loc_total for t in ok)),
        "loc_total": sum(t.loc_total for t in ok),
        "extra_items": sum(t.extra for t in ok),
        "no_change_trials": len(empty),
        "fp_rate": rate(sum(1 for t in empty if t.predicted), len(empty)),
        "latency_n": len(lat),
        "latency_p95": percentile(lat, 95),
        "latency_mean": sum(lat) / len(lat) if lat else None,
        "latency_within": rate(sum(1 for x in lat if x <= TARGET_LATENCY), len(lat)),
        "needs_conf": rate(sum(t.needs_confirmation for t in ok), len(ok)),
        "unknown_trials": sum(1 for t in ok if t.unknown_after),
        "retry_used": sum(1 for t in ok if t.decision == "retry"),
    }


def pct(x) -> str:
    return "–" if x is None else f"{x * 100:.1f}%"


def verdict(x, target, higher=True) -> str:
    if x is None:
        return "측정 불가"
    return "통과" if (x >= target if higher else x <= target) else "미달"


def report(trials: list[Trial], split: str, truth_path: Path) -> str:
    a = aggregate(trials)
    L = [f"# 현장 검증 집계 — {truth_path.name}", "",
         f"- 대상: {'전체' if split == 'all' else split} 시행 {a['trials']}건 (판정 가능 {a['valid']}건, 오류 {a['errors']}건)",
         f"- 정답 변화 항목 {a['expected_items']}개, 변화 없음 시행 {a['no_change_trials']}건", ""]
    lat_txt = "–" if a["latency_p95"] is None else f"{a['latency_p95']:.2f}초 (평균 {a['latency_mean']:.2f}초, 10초 이내 {pct(a['latency_within'])})"
    L += ["## 평가 결과 기록표 (정의서 5장에 옮길 값)", "",
          "| 지표 | 목표 | 측정값 | 판정 |", "|---|---|---|---|",
          f"| 종류 정확도 | ≥ 90% | {pct(a['type_acc'])} | {verdict(a['type_acc'], TARGET_ACC)} |",
          f"| 개수 일치율 | ≥ 90% | {pct(a['count_acc'])} | {verdict(a['count_acc'], TARGET_ACC)} |",
          f"| 후보 표시 시간 (95번째 백분위수) | ≤ 10초 | {lat_txt} | "
          f"{verdict(a['latency_within'], TARGET_LATENCY_SHARE)} |",
          f"| 오탐률 (변화 없음 시행) | ≤ 5% | {pct(a['fp_rate'])} | {verdict(a['fp_rate'], TARGET_FP, higher=False)} |",
          "", "## 보조 지표", "",
          f"- 시행 완전 일치: {pct(a['exact'])}",
          f"- 칸 정확도: {pct(a['loc_acc'])} (칸을 적은 항목 {a['loc_total']}개)",
          f"- 정답에 없는 변화 항목: {a['extra_items']}개",
          f"- 확인 필요 표시 비율: {pct(a['needs_conf'])}, after 에 Unknown 이 남은 시행: {a['unknown_trials']}건",
          f"- 다시하기(r)로 버린 결과를 정답표에 적은 시행: {a['retry_used']}건 (같은 시행의 다른 촬영 ID 인지 확인)", ""]
    scen = sorted({t.scenario for t in trials})
    if len(scen) > 1:
        L += ["## 시나리오별", "", "| 시나리오 | 시행 | 종류 정확도 | 개수 일치율 | 완전 일치 | 오탐 항목 |", "|---|---|---|---|---|---|"]
        for s in scen:
            b = aggregate([t for t in trials if t.scenario == s])
            L.append(f"| {s} | {b['valid']}/{b['trials']} | {pct(b['type_acc'])} | {pct(b['count_acc'])} | {pct(b['exact'])} | {b['extra_items']} |")
        L.append("")
    wrong = [t for t in trials if t.error or not t.exact]
    if wrong:
        L += ["## 틀린·오류 시행", "", "| 시행 | 시나리오 | 촬영 ID | 정답 | 결과 | 사유 |", "|---|---|---|---|---|---|"]
        for t in wrong:
            why = t.error or ", ".join(x for x in [
                "놓침/다른 품목" if t.type_ok < t.n_expected else "",
                "개수 다름" if t.count_ok < t.type_ok else "",
                f"정답에 없는 변화 {t.extra}" if t.extra else ""] if x)
            L.append(f"| {t.trial_id} | {t.scenario} | {t.capture_id or '–'} | {t.summary('expected')} | "
                     f"{'–' if t.error else t.summary('predicted')} | {why} |")
        L.append("")
    L.append("※ DB 원장 정합성(확인 전 재고 불변, 재전송 중복 0건)은 tools/show_vision_ledger.py 로 따로 확인합니다.")
    return "\n".join(L)


def write_trials_csv(trials: list[Trial], path: Path) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["trial_id", "scenario", "split", "capture_id", "정답", "결과", "종류 맞음", "개수 맞음",
                    "정답 항목 수", "정답에 없는 변화", "완전 일치", "칸 맞음/칸 항목", "latency_sec", "확인 필요", "오류"])
        for t in trials:
            w.writerow([t.trial_id, t.scenario, t.split, t.capture_id, t.summary("expected"),
                        "" if t.error else t.summary("predicted"), t.type_ok, t.count_ok, t.n_expected, t.extra,
                        "" if t.error else ("O" if t.exact else "X"), f"{t.loc_ok}/{t.loc_total}" if t.loc_total else "",
                        "" if t.latency is None else t.latency, "O" if t.needs_confirmation else "", t.error])


def write_template(path: Path) -> None:
    if path.exists():
        sys.exit(f"이미 있는 파일입니다 (덮어쓰지 않음): {path}")
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(TEMPLATE_ROWS)
    print(f"정답표 템플릿: {path}  (엑셀에서 열어 예시 행을 지우고 채운 뒤 'CSV UTF-8' 로 저장)")


def read_truth(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if any((v or "").strip() for v in r.values())]
    missing = [c for c in ("capture_id", "added", "removed") if rows and c not in rows[0]]
    if missing:
        sys.exit(f"정답표에 열이 없습니다: {', '.join(missing)} (필요한 열: {', '.join(COLUMNS)})")
    return rows


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="정답표 CSV 와 result.json 을 대조해 현장 검증 지표 계산 (읽기 전용)")
    p.add_argument("truth", nargs="?", help="정답표 CSV")
    p.add_argument("--template", metavar="CSV", help="빈 정답표(예시 행 포함)를 만들고 끝냄")
    p.add_argument("--split", default="all", help="all(기본) / test / tune")
    p.add_argument("--captures", default=None, help="촬영 폴더 (기본: config.CAPTURE_DIR = captures/)")
    p.add_argument("--out", default=None, help="저장 경로 접두어 → <접두어>.md, <접두어>_trials.csv")
    args = p.parse_args(argv)
    if args.template:
        write_template(Path(args.template))
        return 0
    if not args.truth:
        p.error("정답표 CSV 를 주거나 --template 으로 먼저 만드세요")
    truth = Path(args.truth)
    cap_dir = Path(args.captures) if args.captures else ROOT / "captures"
    if not cap_dir.is_dir():
        sys.exit(f"촬영 폴더가 없습니다: {cap_dir}")
    all_ids = sorted(d.name for d in cap_dir.iterdir() if (d / "result.json").exists())
    aliases = load_aliases()
    rows = read_truth(truth)
    if args.split != "all":
        rows = [r for r in rows if ((r.get("split") or "test").strip().lower() or "test") == args.split]
    if not rows:
        sys.exit("집계할 시행이 없습니다 (정답표가 비었거나 --split 조건에 맞는 행이 없음)")
    trials = [judge(r, cap_dir, all_ids, aliases) for r in rows]
    text = report(trials, args.split, truth)
    print(text)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.with_suffix(".md").write_text(text + "\n", encoding="utf-8")
        write_trials_csv(trials, out.with_name(out.name + "_trials.csv"))
        print(f"\n저장: {out.with_suffix('.md')}, {out.with_name(out.name + '_trials.csv')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
