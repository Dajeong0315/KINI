"""tools/eval_field.py — 정답표 해석·판정·집계 (모델·카메라 없이)."""
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import eval_field as ef  # noqa: E402

ITEMS = {"cheese": {"name": "치즈"}, "orange": {"name": "오렌지"}, "ham": {"name": "햄·소시지"},
         "milk": {"name": "우유"}}
AL = ef.build_aliases(ITEMS)


def cap(root: Path, cid: str, added=(), removed=(), latency=5.0, **extra):
    d = root / cid
    d.mkdir(parents=True)
    ent = lambda x: {"item_id": x[0], "name": x[1], "quantity": x[2], "locations": list(x[3]) if len(x) > 3 else []}
    r = {"capture_id": cid, "added": [ent(x) for x in added], "removed": [ent(x) for x in removed],
         "latency_sec": latency, "needs_confirmation": False, "unknown": {"before": 0, "after": 0}, **extra}
    (d / "result.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")


def test_parse_changes_names_counts_and_slots():
    assert ef.parse_changes("치즈 1 @R,1, 오렌지 2") == [("치즈", 1, "R,1"), ("오렌지", 2, None)]
    assert ef.parse_changes("cheese x3; 우유") == [("cheese", 3, None), ("우유", 1, None)]
    assert ef.parse_changes("치즈 @R1, 우유 2 @l-2") == [("치즈", 1, "R,1"), ("우유", 2, "L,2")]
    assert ef.parse_changes("") == [] and ef.parse_changes("없음") == []


def test_aliases_cover_korean_id_and_name_parts():
    assert ef.canon("치즈", AL) == "cheese" and ef.canon("Cheese", AL) == "cheese"
    assert ef.canon("햄", AL) == "ham" and ef.canon("소시지", AL) == "ham"
    assert ef.canon("감자", AL) == "감자"          # 목록에 없는 이름은 그대로


def test_judge_type_count_slot_and_extra(tmp_path):
    cap(tmp_path, "capture-20261210-100000-001", added=[("cheese", "치즈", 1, ["R,1"]), ("orange", "오렌지", 1)],
        removed=[("milk", "우유", 1)])
    ids = [p.name for p in tmp_path.iterdir()]
    t = ef.judge({"trial_id": "1", "capture_id": "100000-001", "added": "치즈 1 @R,1, 오렌지 2", "removed": ""},
                 tmp_path, ids, AL)
    assert not t.error
    assert (t.n_expected, t.type_ok, t.count_ok) == (2, 2, 1)     # 오렌지 개수 틀림
    assert (t.loc_ok, t.loc_total) == (1, 1)
    assert t.extra == 1                                           # 정답에 없는 우유 꺼냄
    assert not t.exact


def test_user_labeled_item_matched_by_name(tmp_path):
    cap(tmp_path, "capture-a", added=[("user_3", "감자", 1)])
    t = ef.judge({"capture_id": "capture-a", "added": "감자 1", "removed": ""}, tmp_path, ["capture-a"], AL)
    assert t.exact


def test_missing_and_ambiguous_capture(tmp_path):
    cap(tmp_path, "capture-20261210-100000-001")
    cap(tmp_path, "capture-20261210-100000-002")
    ids = sorted(p.name for p in tmp_path.iterdir())
    assert "여러 촬영" in ef.judge({"capture_id": "100000", "added": "", "removed": ""}, tmp_path, ids, AL).error
    assert "찾을 수 없음" in ef.judge({"capture_id": "999", "added": "", "removed": ""}, tmp_path, ids, AL).error
    assert "형식" in ef.judge({"capture_id": "100000-001", "added": "@@", "removed": ""}, tmp_path, ids, AL).error


def test_aggregate_rates_fp_and_latency(tmp_path):
    cap(tmp_path, "c1", added=[("cheese", "치즈", 1)], latency=4.0)
    cap(tmp_path, "c2", removed=[("cheese", "치즈", 1)], latency=12.0)
    cap(tmp_path, "c3", latency=1.0)                                   # 변화 없음 정답, 결과도 없음
    cap(tmp_path, "c4", added=[("orange", "오렌지", 1)], latency=2.0)  # 변화 없음인데 오탐
    ids = ["c1", "c2", "c3", "c4"]
    rows = [{"capture_id": "c1", "added": "치즈", "removed": ""},
            {"capture_id": "c2", "added": "", "removed": "오렌지"},
            {"capture_id": "c3", "added": "", "removed": ""},
            {"capture_id": "c4", "added": "", "removed": ""}]
    a = ef.aggregate([ef.judge(r, tmp_path, ids, AL) for r in rows])
    assert a["type_acc"] == 0.5 and a["count_acc"] == 0.5
    assert a["no_change_trials"] == 2 and a["fp_rate"] == 0.5
    assert a["latency_within"] == 0.75
    assert abs(a["latency_p95"] - ef.percentile([1, 2, 4, 12], 95)) < 1e-9


def test_cli_template_report_and_outputs(tmp_path, capsys):
    capdir = tmp_path / "captures"
    cap(capdir, "capture-x", added=[("cheese", "치즈", 1)])
    truth = tmp_path / "truth.csv"
    ef.main(["--template", str(truth)])
    with truth.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(ef.COLUMNS)
        w.writerow(["1", "S1", "test", "capture-x", "치즈 1", "", ""])
        w.writerow(["2", "S1", "tune", "capture-x", "오렌지 1", "", ""])
    assert ef.main([str(truth), "--captures", str(capdir), "--split", "test", "--out", str(tmp_path / "r" / "eval")]) == 0
    out = capsys.readouterr().out
    assert "| 종류 정확도 | ≥ 90% | 100.0% | 통과 |" in out
    assert (tmp_path / "r" / "eval.md").exists() and (tmp_path / "r" / "eval_trials.csv").exists()
