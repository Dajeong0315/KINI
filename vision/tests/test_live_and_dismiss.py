"""시험 모드: 실시간 상자 표시 · 결과 상자 '물체 아님' 취소 · Unknown 기준 0.35 (12/8)."""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
import main  # noqa: E402
import recognition as vision  # noqa: E402
from test_detector_openvocab import FRAME, fake_comparer  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """규칙 시험: 이전 방식 탐지(글씨 우선 끔) + 재인식 예전 방식. 실제 state·logs 파일은 절대 건드리지 않게 임시 폴더로."""
    monkeypatch.setattr(config, "TEXT_FIRST", False)
    monkeypatch.setattr(config, "REID_MODE", "legacy")
    monkeypatch.setattr(config, "REID_STATE_FILE", tmp_path / "tracks.json")
    monkeypatch.setattr(config, "REID_LOG", tmp_path / "reid.jsonl")
    monkeypatch.setattr(config, "DETECTION_LOG", tmp_path / "detections.jsonl")
    monkeypatch.setattr(config, "CAPTURE_DIR", tmp_path / "captures")


class T(list):
    def tolist(self):
        return list(self)


def scripted(comp, per_call):
    """predict 를 부를 때마다 per_call 의 다음 예측 [(검색어, 점수, 상자)] 을 돌려줌 (before, after, before, after ...)."""
    calls = {"n": 0}

    def predict(frame, **kw):
        preds = per_call[calls["n"] % len(per_call)]
        calls["n"] += 1
        boxes = types.SimpleNamespace(cls=T(comp.names.index(p) for p, _, _ in preds),
                                      conf=T(s for _, s, _ in preds), xyxy=T(list(b) for _, _, b in preds))
        return [types.SimpleNamespace(boxes=boxes)]
    comp.model = types.SimpleNamespace(predict=predict)
    return comp


BUTTER = ("butter", 0.8, (100, 100, 200, 200))
MILK = ("milk carton", 0.6, (500, 100, 600, 300))


def frames():
    after = FRAME.copy()
    after[100:300, 500:600] = (20, 200, 240)          # 우유 자리만 바뀜
    return FRAME, after


def test_result_lists_every_box_with_change():
    comp = scripted(fake_comparer([], [[]]), [[BUTTER], [BUTTER, MILK]])
    before, after = frames()
    res = comp.compare(before, after, "cap-1")
    changes = {(b["item_id"], b["side"], b["change"]) for b in res["boxes"]}
    assert changes == {("butter", "after", "kept"), ("milk", "after", "added")}
    assert [(a["item_id"], a["quantity"]) for a in res["added"]] == [("milk", 1)]
    assert res["dismissed_boxes"] == []


def test_dismiss_added_box_drops_the_addition():
    comp = scripted(fake_comparer([], [[]]), [[BUTTER], [BUTTER, MILK]])
    before, after = frames()
    comp.compare(before, after, "cap-2")
    res = comp.dismiss_box("cap-2", MILK[2], before, after)
    assert res["added"] == [] and res["after"]["milk"] == 0
    assert [b["item_id"] for b in res["boxes"]] == ["butter"]
    assert res["dismissed_boxes"] == [[500.0, 100.0, 600.0, 300.0]]
    assert [b[0] for b in comp.last_compare_boxes["after"]] == [vision.ITEM_IDS.index("butter")]


def test_dismiss_kept_box_is_not_counted_as_removed():
    """그대로 있던 가짜 물체를 취소 → before·after 양쪽에서 빠져야 '꺼냄'으로 세지지 않음."""
    comp = scripted(fake_comparer([], [[]]), [[BUTTER], [BUTTER, MILK]])
    before, after = frames()
    comp.compare(before, after, "cap-3")
    res = comp.dismiss_box("cap-3", BUTTER[2], before, after)
    assert res["removed"] == [] and res["before"]["butter"] == 0 and res["after"]["butter"] == 0
    assert [b["item_id"] for b in res["boxes"]] == ["milk"]


def test_dismissed_box_stays_out_when_same_capture_is_analyzed_again():
    """이름표를 붙여 같은 촬영을 다시 분석해도 취소한 상자는 다시 나오지 않음. 다른 촬영에는 영향 없음."""
    comp = scripted(fake_comparer([], [[]]), [[BUTTER], [BUTTER, MILK]])
    before, after = frames()
    comp.compare(before, after, "cap-4")
    comp.dismiss_box("cap-4", MILK[2], before, after)
    again = comp.compare(before, after, "cap-4")
    assert again["added"] == [] and again["dismissed_boxes"] == [[500.0, 100.0, 600.0, 300.0]]
    other = comp.compare(before, after, "cap-5")
    assert other["added"][0]["item_id"] == "milk" and other["dismissed_boxes"] == []


def test_unknown_conf_is_02():
    """범용 검색어('object')로 잡힌 물체: 0.2 이상이면 Unknown (12/10: 0.5 → 0.35 → 0.2)."""
    assert config.YOLO_UNKNOWN_CONF == 0.2 and config.OBJECT_MIN_CONF == 0.2
    comp = fake_comparer([("object", 0.22, (300, 100, 420, 260))], [[]])
    boxes, _, _ = comp._detect(FRAME)
    assert [b[0] for b in boxes] == [vision.UNKNOWN]
    comp = fake_comparer([("object", 0.15, (300, 100, 420, 260))], [[]])
    assert comp._detect(FRAME)[0] == []


def test_new_weak_unknown_counts_as_added():
    """새로 생긴 Unknown 은 0.2 부터 '넣음'으로 보임 (일반 품목의 추가 기준 0.35 와 따로)."""
    weak = ("object", 0.25, (500, 100, 600, 300))
    comp = scripted(fake_comparer([], [[]]), [[BUTTER], [BUTTER, weak]])
    before, after = frames()
    res = comp.compare(before, after, "cap-u")
    assert ("Unknown", "added") in {(b["name"], b["change"]) for b in res["boxes"]}


def test_live_profile_writes_no_detection_log(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DETECTION_LOG", tmp_path / "d.jsonl")
    monkeypatch.setattr(config, "TEXT_FIRST", True)
    comp = fake_comparer([BUTTER], [[]])
    del comp.__dict__["_log"]                     # 진짜 기록 함수 사용
    comp.detect_frame(FRAME, "live")
    assert not (tmp_path / "d.jsonl").exists()
    comp.detect_frame(FRAME, "default")
    rows = (tmp_path / "d.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1 and json.loads(rows[0])["final"][0]["label"] == "butter"


def test_screen_boxes_colors_and_korean_labels():
    butter = vision.ITEM_IDS.index("butter")
    live = main.live_ui_boxes([[butter, 0.8, [1, 2, 3, 4]], [vision.UNKNOWN, 0.4, [5, 6, 7, 8], "unknown"],
                               [butter, 0.9, [1, 2, 3, 4], "user 0.90"]])
    name = config.ITEMS["butter"]["name"]
    assert [b["label"] for b in live] == [f"{name} 0.80", "Unknown 0.40", f"{name} 0.90"]
    assert [b["color"] for b in live] == [(60, 220, 60), (0, 0, 255), (0, 220, 255)]
    res = main.result_ui_boxes([
        {"side": "after", "box": [1, 2, 3, 4], "conf": 0.8, "item_id": "butter", "name": name, "change": "kept"},
        {"side": "after", "box": [1, 2, 3, 4], "conf": 0.4, "item_id": None, "name": "Unknown", "change": "added"},
        {"side": "before", "box": [1, 2, 3, 4], "conf": 0.7, "item_id": "butter", "name": name, "change": "removed"}])
    assert [b["label"] for b in res] == [f"{name} 0.80 · 그대로", "Unknown — 어떤 식재료인가요? (넣음, 0.40)",
                                         f"{name} 0.70 · 꺼냄"]
    assert [b["fill"] for b in res] == [False, True, True]
