"""시험 화면 도우미 (keyboard_ui): 한글 화면 그리기, Unknown 상자 클릭 판정, 촬영 때 지난 프레임 버리기."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import keyboard_ui  # noqa: E402
import main  # noqa: E402


def test_render_korean_header_and_boxes():
    img = np.zeros((360, 640, 3), np.uint8)
    keyboard_ui._screen_h = 1080
    view, (scale, ox, oy) = keyboard_ui.render(
        img, [(main.KEYS_LINE, (120, 255, 120), 17), ("상태: VISION RUNNING — 화면 고정", (0, 200, 255))],
        footer="Unknown 상자를 클릭하면 이름을 입력할 수 있습니다",
        boxes=[{"box": [10, 10, 600, 350], "color": (0, 0, 255), "fill": True, "label": "Unknown #1 (넣음)"}])
    assert scale == 1.5 and ox == 0 and oy == 72
    assert view.shape == (72 + 540 + 36, 960, 3)     # 글자 띠 + 화면 전체 + 아래 띠 (화면을 가리지 않음)
    assert view[5:60].any()                  # 위쪽 안내 글자가 그려짐
    assert view[oy + 200, 480, 2] > 0         # 상자 안이 반투명 빨강으로 칠해짐


def test_render_portrait_fits_monitor_height():
    keyboard_ui._screen_h = 1080
    img = np.zeros((1920, 1080, 3), np.uint8)            # 90도 돌린 1080p 카메라 (세로로 긺)
    view, (scale, ox, oy) = keyboard_ui.render(img, [("a", (255, 255, 255))] * 3, footer="f")
    assert view.shape[0] <= 1080 - 110 + 1 and view.shape[1] == 960        # 아래가 잘리지 않고 모니터 안에
    assert ox > 0 and int(1080 * scale) + 2 * ox <= 961                       # 가운데 정렬
    assert int(1920 * scale) == view.shape[0] - oy - 36                       # 세로 전체가 들어감


def test_hit_picks_smallest_box_under_click():
    regions = [{"box": [0, 0, 640, 360]}, {"box": [100, 100, 200, 200]}]
    tf = (1.5, 0, 72)
    assert keyboard_ui.hit(regions, 150 * 1.5, 150 * 1.5 + 72, tf) == 1      # 겹치면 작은 상자
    assert keyboard_ui.hit(regions, 10, 80, tf) == 0
    assert keyboard_ui.hit([{"box": [100, 100, 200, 200]}], 10, 80, tf) is None
    assert keyboard_ui.hit([{"box": [100, 100, 200, 200]}], 250 + 150 * 0.5, 72 + 150 * 0.5, (0.5, 250, 72)) == 0


class _FakeCap:
    """버퍼에 지난 프레임 4장이 쌓여 있는 카메라."""

    def __init__(self):
        self.frames = [np.full((2, 2, 3), i, np.uint8) for i in range(1, 7)]
        self.cur = None

    def grab(self):
        self.cur = self.frames.pop(0)
        return True

    def retrieve(self):
        return True, self.cur


def test_fresh_frame_skips_buffered_frames():
    cap = _FakeCap()
    shot = main.fresh_frame(cap, np.zeros((2, 2, 3), np.uint8))
    assert int(shot[0, 0, 0]) == 4           # 쌓여 있던 1~3 을 버리고 그 뒤 프레임


def test_change_text_drops_confirmation_reason():
    r = {"added": [{"name": "양파", "quantity": 1}], "removed": [], "unknown": {"before": 0, "after": 1},
         "needs_confirmation": True, "confirmation_reasons": ["목록에 없는 물체(Unknown) 추가 1개"]}
    assert main.change_text(r) == "+ 양파 1 / + Unknown 1"


def test_rotate_and_initial_rotation(tmp_path, monkeypatch):
    img = np.zeros((360, 640, 3), np.uint8)
    img[0, 0] = 255                                       # 왼쪽 위 점
    r90 = main.rotate(img, 90)
    assert r90.shape == (640, 360, 3) and r90[0, -1].all()  # 시계 방향 90도 → 오른쪽 위
    assert main.rotate(img, 0) is img and main.rotate(img, 180).shape == img.shape
    f = tmp_path / "camera_rotation.txt"
    monkeypatch.setattr(main.config, "CAMERA_ROTATION_FILE", f)
    monkeypatch.setattr(main.config, "CAMERA_ROTATION", 0)
    assert main.initial_rotation(None) == 0
    main.save_rotation(270)
    assert main.initial_rotation(None) == 270 and main.initial_rotation(90) == 90    # --rotate 가 우선
    f.write_text("45", encoding="utf-8")
    assert main.initial_rotation(None) == 0                # 잘못된 값은 무시
