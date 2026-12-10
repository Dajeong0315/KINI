"""문 닫힘 배경 비교 (closed_scene.py) — 합성 화면으로 학습·판정 순서 시험. 실제 state 폴더는 쓰지 않음."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
import closed_scene  # noqa: E402

H, W = 640, 360


def interior(shift=0):
    """무늬 없는 흰 내부 + 선반 (빈 냉장고 흉내). shift = 전체 밝기 변화 (자동 노출)."""
    f = np.full((H, W, 3), (205, 190, 185), np.int16)
    f[:, :, 0] += np.linspace(0, 20, W, dtype=np.int16)[None, :]
    f[300:340] = (230, 225, 220)                                  # 선반
    return np.clip(f + shift, 0, 255).astype(np.uint8)


def room(seed=0):
    """문을 열면 보이는 방 (색·무늬가 다름)."""
    rng = np.random.default_rng(seed)
    f = np.zeros((H, W, 3), np.uint8)
    for _ in range(12):
        x, y = rng.integers(0, W - 60), rng.integers(0, H - 60)
        f[y:y + rng.integers(40, 300), x:x + rng.integers(40, 200)] = rng.integers(0, 255, 3)
    return f


def with_item(f, color=(30, 120, 240), box=(40, 360, 160, 470)):
    out = f.copy()
    x1, y1, x2, y2 = box
    out[y1:y2, x1:x2] = color                                     # 귤 같은 물건
    return out


SETTLE = int(config.CLOSED_SETTLE_SECONDS / 0.1) + 5      # 0.1초 간격 프레임으로 정착 시간을 넘기는 개수


@pytest.fixture()
def ref(tmp_path):
    return closed_scene.learn([interior() for _ in range(5)], out_dir=tmp_path, meta={"rotation": 90})


def run(door, frames_with_dt, t0=0.0):
    t, events = t0, []
    for frame, dt in frames_with_dt:
        t += dt
        ev = door.update(frame, t)
        if ev is not None:
            events.append(ev.kind)
    return t, events


def test_learn_saves_and_loads(tmp_path, ref):
    loaded = closed_scene.load(tmp_path)
    assert loaded is not None and loaded.size == (W, H) and loaded.meta["rotation"] == 90
    assert loaded.meta["self_match"] == 1.0 and loaded.image.shape == (H, W, 3)
    assert closed_scene.load(tmp_path / "없음") is None


def test_match_scores(ref):
    c = closed_scene.cells
    assert ref.match(c(interior())) == 1.0
    assert ref.match(c(interior(shift=-18))) == 1.0                # 자동 노출로 어두워져도 닫힘
    assert ref.match(c(with_item(interior()))) >= config.CLOSED_MATCH_RATIO     # 식재료가 있어도 닫힘
    assert max(ref.match(c(room(s))) for s in range(5)) < config.CLOSED_OPEN_RATIO


def test_closed_at_start_is_baseline_then_open_close_is_capture(ref):
    door = closed_scene.ClosedSceneDoor(ref)
    t, ev = run(door, [(interior(), 0.1)] * SETTLE)                  # 닫힌 채 시작 → 기준 화면 1번 (촬영 아님)
    assert ev == ["baseline"] and door.state == "closed"
    t, ev = run(door, [(room(i), 0.1) for i in range(6)], t)     # 문 열림 (방이 보임)
    assert ev == [] and door.state == "open"
    t, ev = run(door, [(with_item(interior()), 0.1)] * SETTLE, t)     # 귤을 넣고 닫음 → 정착 시간 멈춤 후 촬영 1번
    assert ev == ["capture"] and door.state == "closed"
    t, ev = run(door, [(with_item(interior()), 0.1)] * (2 * SETTLE), t)     # 닫힌 채로는 다시 찍지 않음
    assert ev == []


def test_open_at_start_first_close_is_baseline(ref):
    door = closed_scene.ClosedSceneDoor(ref)
    t, ev = run(door, [(room(i), 0.1) for i in range(5)])
    assert ev == [] and door.state == "open"
    t, ev = run(door, [(interior(), 0.1)] * SETTLE, t)
    assert ev == ["baseline"]


def test_no_capture_while_scene_still_moving(ref):
    """문이 닫히는 중(화면이 계속 바뀜)에는 찍지 않고, 멈춘 뒤 CLOSED_SETTLE_SECONDS 가 지나야 찍음."""
    door = closed_scene.ClosedSceneDoor(ref)
    t, _ = run(door, [(interior(), 0.1)] * SETTLE)
    t, _ = run(door, [(room(i), 0.1) for i in range(6)], t)
    moving = [(with_item(interior(), box=(40 + 20 * i, 360, 160 + 20 * i, 470)), 0.1) for i in range(8)]
    t, ev = run(door, moving, t)
    assert ev == []
    t, ev = run(door, [(with_item(interior(), box=(200, 360, 320, 470)), 0.1)] * SETTLE, t)
    assert ev == ["capture"]


def test_last_closed_scene_keeps_full_fridge_recognized(ref):
    """식재료가 많이 쌓여 빈 냉장고 배경과는 덜 맞아도, 마지막 확정 화면과 맞으면 닫힘."""
    full = interior()
    full[0:420, :] = (40, 140, 200)                              # 화면의 2/3 를 가림
    door = closed_scene.ClosedSceneDoor(ref)
    assert ref.match(closed_scene.cells(full)) < config.CLOSED_MATCH_RATIO
    door.set_last_closed(full)
    assert ref.match(closed_scene.cells(full), door._last_closed) == 1.0


def test_capture_waits_full_settle_time(ref):
    """닫힘이 CLOSED_SETTLE_SECONDS(3초) 이어지기 전에는 찍지 않음."""
    door = closed_scene.ClosedSceneDoor(ref)
    t, _ = run(door, [(interior(), 0.1)] * SETTLE)
    t, _ = run(door, [(room(i), 0.1) for i in range(6)], t)
    short = int(config.CLOSED_SETTLE_SECONDS / 0.1) - 3
    t, ev = run(door, [(with_item(interior()), 0.1)] * short, t)
    assert ev == [] and door.state == "closing"
    t, ev = run(door, [(with_item(interior()), 0.1)] * 6, t)
    assert ev == ["capture"]


def test_shelf_band_found_and_used(ref):
    """가운데 선반 블록(가로 띠)을 자동으로 찾고, 식재료가 많아도 선반 일치율은 그대로 → 닫힘."""
    assert ref.band_y is not None and 280 <= ref.band_y[0] <= 320 and 320 <= ref.band_y[1] <= 360
    crowded = interior()
    crowded[40:290] = (40, 140, 200)                             # 위층 전체를 식재료가 채움 (선반은 보임)
    crowded[360:600, 20:200] = (30, 120, 240)
    assert ref.match(closed_scene.cells(crowded)) < config.CLOSED_BAND_MATCH_RATIO
    assert ref.band_match(crowded) == 1.0
    assert ref.band_match(room(1)) == 0.0


def test_shelf_band_followed_when_door_closes_slightly_differently(ref):
    """문이 조금 다른 각도로 닫혀 선반 띠가 몇 픽셀 움직여도 다시 찾아 비교."""
    shifted = np.roll(interior(), 10, axis=0)
    assert ref.locate_band(shifted) is not None and ref.band_match(shifted) >= config.CLOSED_BAND_MATCH_RATIO


def test_shelf_band_covered_means_not_closed(ref):
    """선반 띠가 다른 색으로 덮이면(문이 덜 닫혀 다른 곳을 보는 경우 등) 닫힘으로 보지 않음."""
    covered = interior()
    covered[300:340, 0:250] = (60, 60, 60)
    assert ref.band_match(covered) < config.CLOSED_BAND_MATCH_RATIO


def test_load_without_band_data_uses_saved_image(tmp_path, ref):
    """선반 기능 전에 학습한 기준 파일 → 저장된 빈 냉장고 화면으로 선반을 계산해 계속 쓸 수 있음."""
    d = np.load(tmp_path / "closed_scene.npz")
    np.savez(tmp_path / "closed_scene.npz", mean=d["mean"], tol=d["tol"])
    old = closed_scene.load(tmp_path)
    assert old is not None and old.band_y == ref.band_y and old.band_match(interior()) == 1.0
