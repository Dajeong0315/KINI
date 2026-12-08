"""시연 기능 시험: 고내 LED 상시 점등 문 닫힘 판단(motion) + 분석 로그(HTML) — 모델·카메라·DB 없이 합성 사진으로."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from analysis_log import AnalysisLog, classify_boxes  # noqa: E402
from detector import DoorEventDetector, State  # noqa: E402

FPS = 10


def scene(seed, shape=(240, 320), offset=0):
    """고정 카메라 장면 (같은 seed = 같은 장면). offset 은 전체 밝기 변화."""
    rng = np.random.default_rng(seed)
    img = rng.integers(40, 200, size=(shape[0] // 8, shape[1] // 8, 3), dtype=np.uint8)
    img = np.kron(img, np.ones((8, 8, 1), dtype=np.uint8))           # 큰 덩어리 무늬 (블러에도 남음)
    return np.clip(img.astype(int) + offset, 0, 255).astype(np.uint8)


def run(det, frames, t0=0.0):
    events = []
    for i, f in enumerate(frames):
        e = det.update(f, t0 + i / FPS)
        if e:
            events.append(e)
    return events


def hand_moving(n, seed0=100):
    return [scene(seed0 + i) for i in range(n)]                      # 매 프레임 다른 장면 = 큰 움직임


# ---------------------------------------------------------------------------
# 1. 문 닫힘 판단
# ---------------------------------------------------------------------------
def test_motion_mode_captures_after_motion_stops():
    det = DoorEventDetector(mode="motion")
    before, after = scene(1), scene(2)
    frames = [before] * 10 + hand_moving(8) + [after] * int((config.SETTLE_SECONDS + 0.5) * FPS)
    events = run(det, frames)
    assert len(events) == 1 and events[0].kind == "capture"
    assert np.array_equal(events[0].frame, after) and det.state == State.COOLDOWN


def test_motion_mode_ignores_brightness_but_old_mode_waits_for_it():
    """LED 상시 점등이라 밝기 기준이 어긋나 있어도(예: 시작 때 문이 열려 있었음) 움직임이 멈추면 촬영."""
    frames = [scene(1)] * 5 + hand_moving(8) + [scene(2, offset=40)] * int((config.SETTLE_SECONDS + 0.5) * FPS)
    assert [e.kind for e in run(DoorEventDetector(mode="motion"), frames)] == ["capture"]
    old = DoorEventDetector(mode="motion_brightness")
    assert run(old, frames) == [] and old.state == State.ACTIVE             # 예전 방식: 밝기가 돌아올 때까지 대기


def test_motion_mode_ignores_short_flicker():
    det = DoorEventDetector(mode="motion")
    frames = [scene(1)] * 10 + [scene(50)] + [scene(1)] * int((config.SETTLE_SECONDS + 1) * FPS)
    assert int(config.MOTION_MIN_ACTIVE_SECONDS * FPS) >= 1                # 1프레임(0.1초) 깜빡임은 잡음
    assert run(det, frames) == [] and det.state == State.IDLE


def test_motion_mode_no_change_when_scene_same():
    det = DoorEventDetector(mode="motion")
    frames = [scene(1)] * 10 + hand_moving(8) + [scene(1)] * int((config.SETTLE_SECONDS + 0.5) * FPS)
    events = run(det, frames)
    assert [e.kind for e in events] == ["no_change"]                       # 문만 열었다 닫음 → 분석 생략


def test_motion_resuming_during_settling_restarts_wait():
    det = DoorEventDetector(mode="motion")
    half = int(config.SETTLE_SECONDS * FPS / 2)
    frames = [scene(1)] * 5 + hand_moving(6) + [scene(2)] * half + hand_moving(6, 300) + [scene(3)] * half
    assert run(det, frames) == [] and det.state == State.SETTLING            # 아직 충분히 멈추지 않음


def test_default_mode_and_invalid_mode():
    assert config.DOOR_DETECT_MODE == "motion" and DoorEventDetector().mode == "motion"
    with pytest.raises(ValueError):
        DoorEventDetector(mode="led")


# ---------------------------------------------------------------------------
# 2. 분석 로그
# ---------------------------------------------------------------------------
ITEM_IDS = ["milk", "orange", "egg"]
BOXES = {"before": [[1, 0.81, (10, 10, 60, 60)], [2, 0.77, (200, 20, 260, 80)]],
         "after": [[1, 0.84, (12, 11, 61, 59)], [0, 0.91, (100, 120, 160, 200)], [-1, 0.55, (250, 150, 300, 220)]]}


def test_classify_boxes():
    got = {(b["cls"], b["status"]) for b in classify_boxes(BOXES["before"], BOXES["after"])}
    assert got == {(1, "kept"), (0, "added"), (-1, "unknown"), (2, "removed")}


def test_analysis_log_writes_one_html_with_boxes_and_korean_labels(tmp_path):
    logs = []
    alog = AnalysisLog(run_info={"입력": "카메라 0", "문 닫힘 판단": "motion"}, log=logs.append,
                       directory=tmp_path, item_ids=ITEM_IDS)
    result = {"capture_id": "capture-1", "source": "yolo:test", "latency_sec": 1.2, "needs_confirmation": True,
              "confirmation_reasons": ["<script>x</script>"], "note": "YOLO 인식",
              "added": [{"item_id": "milk", "name": "우유", "quantity": 1, "locations": ["L,2"]}],
              "removed": [{"item_id": "egg", "name": "달걀", "quantity": 1, "locations": ["R,1"]}],
              "unknown": {"before": 0, "after": 1}}
    alog.add_capture(result, scene(1), scene(2), boxes=BOXES, slot_of=lambda xyxy, shape: "L,1")
    alog.add_capture({**result, "capture_id": "capture-2"}, scene(2), scene(3), boxes=None)     # MOCK·OpenAI: 상자 없음
    alog.note("문 닫힘 감지 → 변화 없음 <b>")
    files = list(tmp_path.glob("analysis_*.html"))
    assert files == [alog.path] and alog.count == 2 and any(str(alog.path) in m for m in logs)
    page = alog.path.read_text(encoding="utf-8")
    assert page.count("data:image/jpeg;base64,") == 3                     # after 2장 + before 1장(접힘)
    assert "+ 우유(milk) 0.91" in page and "꺼냄 달걀(egg) 0.77" in page and "Unknown 0.55" in page
    assert "오렌지(orange) 0.84" in page and 'stroke-dasharray="8 5"' in page
    assert "+ 우유 1 (L,2) / − 달걀 1 (R,1) / + Unknown 1" in page
    assert "<script>x</script>" not in page and "&lt;script&gt;" in page and "변화 없음 &lt;b&gt;" in page
    assert "카메라 0" in page and "capture-2" in page


def test_analysis_log_survives_bad_frame(tmp_path):
    logs = []
    alog = AnalysisLog(log=logs.append, directory=tmp_path, item_ids=ITEM_IDS)
    alog.add_capture({"capture_id": "bad"}, None, None, boxes=BOXES)
    assert alog.count == 0 and any("분석 로그 항목을 만들지 못함" in m for m in logs)
