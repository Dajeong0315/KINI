"""문 닫힘 판단 — 학습한 '문 닫힘 배경'(문을 닫았을 때 문에 달린 카메라가 보는 냉장고 내부)과 같은 장면인지 비교.

카메라가 문에 달려 내부를 보므로
  문 닫힘 = 화면이 학습한 내부 배경과 같은 자리·같은 색 (식재료가 놓인 칸만 다름)
  문 열림 = 카메라가 문과 함께 돌아가 방(바깥)을 봄 → 대부분의 칸이 배경과 다름
2026-12-08 에는 ORB/AKAZE 특징점 정합으로 정했지만, 실제 시연 냉장고 내부(흰 스티로폼·LED)는 무늬가 거의 없어
특징점이 ORB 29개·SIFT 4개뿐이라(2026-12-10 실측) 정합이 불가능 → 같은 원칙(닫힘 장면과 같은지)을
'격자 칸별 색(Lab) 비교'로 판단합니다.

  전체 일치율 = 칸 색이 학습 배경(칸별 평균 ± 허용 오차) 안에 드는 칸의 비율
           비교 기준은 ① 학습한 빈 냉장고 배경 ② 마지막으로 확정(y)한 문 닫힘 화면 중 더 잘 맞는 쪽
  선반 일치율 (고정 구조, 12/10~) = 가운데 층을 나누는 스티로폼 선반 블록(가로 띠)을 찾아 그 안의 색을 비교
           식재료는 선반 위·아래에 놓이므로 이 띠는 거의 가려지지 않음 → 식재료 양과 관계없이 엄격하게(0.9) 볼 수 있음
           학습 때 블록의 위·아래 가로 가장자리(밝기가 크게 바뀌는 줄)를 자동으로 찾아 저장하고, 매 프레임 그 근처
           (±CLOSED_BAND_SEARCH)에서 두 가장자리를 다시 찾음 — 문이 닫히는 각도가 조금씩 달라 띠가 몇 픽셀 움직여도 따라감
  닫힘 판정 = 선반 일치율 ≥ CLOSED_BAND_MATCH_RATIO + 전체 일치율 ≥ CLOSED_MATCH_RATIO + 화면이 멈춤
  열림 판정 = 일치율 < CLOSED_OPEN_RATIO 가 CLOSED_OPEN_SECONDS 이상
  촬영     = 열림 → 닫힘 판정이 CLOSED_SETTLE_SECONDS 이어지면 1번 (닫힌 채 켜졌을 때는 촬영하지 않음)

학습: python tools/learn_closed_scene.py (문을 닫은 빈 냉장고에서 몇 초간 프레임을 모아 칸별 평균·흔들림 저장)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

import config


def cells(frame: np.ndarray) -> np.ndarray:
    """프레임 → 격자 칸별 평균 색 (CLOSED_GRID[1] × CLOSED_GRID[0] × 3, Lab, float32)."""
    gw, gh = config.CLOSED_GRID
    small = cv2.resize(frame, (gw, gh), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)


def cell_distance(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """칸별 색 거리. 화면 전체 밝기·색 차이(자동 노출·자동 화이트밸런스)는 일정 범위까지 빼고 봄.
    전체 차이는 중앙값으로 잡아 식재료가 놓인 일부 칸에 끌려가지 않게 함."""
    d = a - b
    lim = (config.CLOSED_MAX_EXPOSURE_SHIFT, config.CLOSED_MAX_COLOR_SHIFT, config.CLOSED_MAX_COLOR_SHIFT)
    for ch in range(3):
        d[..., ch] -= float(np.clip(np.median(d[..., ch]), -lim[ch], lim[ch]))
    return np.sqrt((d[..., 0] * config.CLOSED_L_WEIGHT) ** 2 + d[..., 1] ** 2 + d[..., 2] ** 2)


# ---- 고정 구조: 가운데 층을 나누는 선반 블록 (가로 띠) ----
def edge_profile(frame: np.ndarray) -> tuple[np.ndarray, float]:
    """줄별 가로 가장자리 세기 (가로 10~90% 구간의 세로 방향 밝기 변화 중앙값 — 일부가 가려져도 유지). (세기, 축소 배율)."""
    h, w = frame.shape[:2]
    s = config.CLOSED_BAND_WORK_WIDTH / w
    small = cv2.resize(frame, (config.CLOSED_BAND_WORK_WIDTH, max(8, round(h * s))), interpolation=cv2.INTER_AREA)
    g = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32), (5, 5), 0)
    ww = g.shape[1]
    sy = np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))[:, int(ww * 0.1):int(ww * 0.9)]
    return np.median(sy, axis=1), s


def find_band(frame: np.ndarray):
    """학습 화면에서 선반 블록의 위·아래 가장자리 찾기 → ((y1, y2) 원본 좌표, (세기1, 세기2)). 못 찾으면 ValueError.
    config.CLOSED_SHELF_BAND = (위, 아래) 화면 높이 비율로 직접 지정할 수도 있음."""
    prof, s = edge_profile(frame)
    n = len(prof)
    if config.CLOSED_SHELF_BAND:
        ys = [int(r * n) for r in config.CLOSED_SHELF_BAND]
        ys = [max(0, min(n - 1, y)) for y in ys]
    else:
        lo, hi = int(n * 0.2), int(n * 0.8)
        floor = float(np.median(prof[lo:hi])) + 1e-3
        peaks = []
        for i in np.argsort(prof[lo:hi])[::-1]:
            y = lo + int(i)
            if prof[y] < config.CLOSED_BAND_EDGE_PROMINENCE * floor:
                break
            if all(abs(y - p) > n * 0.02 for p in peaks):
                peaks.append(y)
            if len(peaks) == 6:
                break
        pairs = [(a, b) for a in peaks for b in peaks if a < b and n * 0.03 <= b - a <= n * 0.25]
        if not pairs:
            raise ValueError("가운데 선반 블록(가로 띠)의 위·아래 가장자리를 찾지 못했습니다. 문이 닫혔는지·선반이 화면 가운데쯤 "
                             "보이는지 확인하거나 config.CLOSED_SHELF_BAND = (위, 아래) 비율로 지정하세요")
        ys = list(max(pairs, key=lambda ab: min(prof[ab[0]], prof[ab[1]])))
    return (round(ys[0] / s), round(ys[1] / s)), (float(prof[ys[0]]), float(prof[ys[1]]))


def band_cells(frame: np.ndarray, y1: int, y2: int) -> np.ndarray:
    """선반 블록 안쪽(위·아래 가장자리에서 15% 안쪽, 가로 10~90%)의 칸별 평균 색 (Lab)."""
    h, w = frame.shape[:2]
    pad = max(1, int((y2 - y1) * 0.15))
    a, b = max(0, y1 + pad), min(h, y2 - pad)
    if b - a < 2:
        a, b = max(0, y1), min(h, y2 + 1)
    crop = frame[a:b, int(w * 0.1):int(w * 0.9)]
    gw, gh = config.CLOSED_BAND_GRID
    return cv2.cvtColor(cv2.resize(crop, (gw, gh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2LAB).astype(np.float32)


@dataclass
class Reference:
    mean: np.ndarray            # 칸별 평균 색 (학습)
    tol: np.ndarray             # 칸별 허용 오차
    size: tuple                 # 학습한 화면 크기 (w, h)
    image: np.ndarray | None    # 학습 마지막 화면 (빈 냉장고 — 첫 촬영의 before)
    meta: dict
    band_y: tuple = None        # 선반 블록 위·아래 가장자리 y (원본 좌표)
    band_strength: tuple = None # 학습 때 두 가장자리 세기
    band_mean: np.ndarray = None
    band_tol: np.ndarray = None

    def match(self, c: np.ndarray, other: np.ndarray | None = None) -> float:
        """전체 일치율 (0~1). other 를 주면 그 화면(마지막 확정 화면)과의 일치율과 큰 쪽."""
        score = float((cell_distance(c, self.mean) <= self.tol).mean())
        if other is not None:
            score = max(score, float((cell_distance(c, other) <= self.tol).mean()))
        return score

    def band_candidates(self, frame: np.ndarray, prof=None) -> list:
        """지금 화면에서 선반 블록 위·아래 가장자리 후보 쌍 [(y1, y2) 원본 좌표] — 학습 위치에 가까운 순.
        학습 위치 ±CLOSED_BAND_SEARCH 안의 가로 가장자리(학습 세기의 CLOSED_BAND_EDGE_MIN 이상인 극대점) 중
        높이가 학습 때와 비슷한 쌍. 선반 바로 위에 놓인 식재료도 가로 가장자리를 만들므로 후보를 여러 개 둠."""
        prof, s = prof if prof is not None else edge_profile(frame)
        n = len(prof)
        win = max(2, int(config.CLOSED_BAND_SEARCH * n))
        sides = []
        for y, strength in zip(self.band_y, self.band_strength):
            c = int(round(y * s))
            lo, hi = max(1, c - win), min(n - 1, c + win + 1)
            peaks = [i for i in range(lo, hi) if prof[i] >= prof[i - 1] and prof[i] >= prof[i + 1]
                     and prof[i] >= config.CLOSED_BAND_EDGE_MIN * strength]
            peaks.sort(key=lambda i: -prof[i])
            sides.append(peaks[:config.CLOSED_BAND_CANDIDATES])
        learned_h = (self.band_y[1] - self.band_y[0]) * s
        pairs = [(t, b) for t in sides[0] for b in sides[1]
                 if t < b and abs((b - t) - learned_h) <= 0.25 * learned_h]
        c0, c1 = self.band_y[0] * s, self.band_y[1] * s
        pairs.sort(key=lambda tb: abs(tb[0] - c0) + abs(tb[1] - c1))
        return [(round(t / s), round(b / s)) for t, b in pairs]

    def locate_band(self, frame: np.ndarray, prof=None):
        """가장 잘 맞는 선반 블록 위치 (y1, y2) 또는 None."""
        best = self._best_band(frame, None, prof)
        return None if best is None else best[1]

    def _best_band(self, frame, other=None, prof=None):
        best = None
        for ys in self.band_candidates(frame, prof):
            c = band_cells(frame, *ys)
            score = float((cell_distance(c, self.band_mean) <= self.band_tol).mean())
            if other is not None:
                score = max(score, float((cell_distance(c, other) <= self.band_tol).mean()))
            if best is None or score > best[0]:
                best = (score, ys)
                if score >= 1.0:
                    break
        return best

    def band_match(self, frame: np.ndarray, other: np.ndarray | None = None, prof=None) -> float:
        """선반 일치율 (0~1). 가장자리를 못 찾으면 0. other = 마지막 확정 화면의 선반 칸 색."""
        best = self._best_band(frame, other, prof)
        return 0.0 if best is None else best[0]

    def band_of(self, frame: np.ndarray) -> np.ndarray | None:
        ys = self.locate_band(frame)
        return None if ys is None else band_cells(frame, *ys)


def _band_model(frames: list):
    """학습 프레임 → (band_y, band_strength, band_mean, band_tol)."""
    ys, strength = find_band(frames[-1])
    stack = np.stack([band_cells(f, *ys) for f in frames])
    mean = stack.mean(axis=0)
    jitter = np.stack([cell_distance(c, mean) for c in stack]).max(axis=0)
    tol = np.maximum(config.CLOSED_CELL_TOL, config.CLOSED_TOL_JITTER_K * jitter).astype(np.float32)
    return ys, strength, mean, tol


def learn(frames: list, out_dir: Path | None = None, meta: dict | None = None) -> Reference:
    """문을 닫은 냉장고 프레임들 → 기준 저장 (state/closed_scene.npz, closed_scene.jpg)."""
    if len(frames) < 3:
        raise ValueError("프레임이 너무 적습니다 (3장 이상)")
    h, w = frames[0].shape[:2]
    if any(f.shape[:2] != (h, w) for f in frames):
        raise ValueError("프레임 크기가 서로 다릅니다")
    stack = np.stack([cells(f) for f in frames])
    mean = stack.mean(axis=0)
    jitter = np.stack([cell_distance(c, mean) for c in stack]).max(axis=0)
    tol = np.maximum(config.CLOSED_CELL_TOL, config.CLOSED_TOL_JITTER_K * jitter).astype(np.float32)
    meta = {"created_at": datetime.now().isoformat(timespec="seconds"), "frames": len(frames),
            "size": [w, h], "grid": list(config.CLOSED_GRID), **(meta or {})}
    band_y, band_strength, band_mean, band_tol = _band_model(frames)
    meta.update({"band_y": list(band_y), "band_strength": [round(v, 3) for v in band_strength]})
    ref = Reference(mean=mean, tol=tol, size=(w, h), image=frames[-1].copy(), meta=meta,
                    band_y=band_y, band_strength=band_strength, band_mean=band_mean, band_tol=band_tol)
    meta["self_match"] = round(min(ref.match(c) for c in stack), 4)
    meta["band_self_match"] = round(min(ref.band_match(f) for f in frames[:: max(1, len(frames) // 20)]), 4)
    out_dir = Path(out_dir or config.CLOSED_SCENE_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    np.savez(out_dir / "closed_scene.npz", mean=mean, tol=tol, band_mean=band_mean, band_tol=band_tol)
    cv2.imwrite(str(out_dir / "closed_scene.jpg"), ref.image)
    (out_dir / "closed_scene.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return ref


def load(out_dir: Path | None = None) -> Reference | None:
    out_dir = Path(out_dir or config.CLOSED_SCENE_DIR)
    try:
        d = np.load(out_dir / "closed_scene.npz")
        meta = json.loads((out_dir / "closed_scene.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    if list(meta.get("grid", [])) != list(config.CLOSED_GRID):
        return None                      # 격자 설정이 바뀌면 다시 학습
    image = cv2.imread(str(out_dir / "closed_scene.jpg"))
    ref = Reference(mean=d["mean"], tol=d["tol"], size=tuple(meta["size"]), image=image, meta=meta)
    if "band_mean" in d and meta.get("band_y"):
        ref.band_y, ref.band_strength = tuple(meta["band_y"]), tuple(meta["band_strength"])
        ref.band_mean, ref.band_tol = d["band_mean"], d["band_tol"]
    elif image is not None:              # 선반 블록 기능 전에 학습한 기준 → 저장된 빈 냉장고 화면 1장으로 계산
        try:
            ref.band_y, ref.band_strength, ref.band_mean, ref.band_tol = _band_model([image])
        except ValueError:
            return None
        meta["band_y"], meta["band_from"] = list(ref.band_y), "closed_scene.jpg (자동, 다시 학습 권장)"
    else:
        return None
    return ref


@dataclass
class DoorEvent:
    kind: str                   # "baseline" (처음 닫힘 확인 → 기준 화면, 촬영 안 함) | "capture" (열림 → 닫힘 → 촬영)
    frame: np.ndarray
    score: float


class ClosedSceneDoor:
    """프레임마다 update → 처음 닫힘이 확인되면 DoorEvent("baseline") 1번(기준 화면),
    그 뒤 문이 열렸다가 닫혀 화면이 멈출 때마다 DoorEvent("capture") 1번."""

    def __init__(self, ref: Reference) -> None:
        self.ref = ref
        self.state = "starting"          # starting / open / closing / closed
        self.score = 0.0                 # 지금 화면의 전체 배경 일치율
        self.band = 0.0                  # 지금 화면의 선반 블록 일치율 (닫힘 판단의 기준)
        self._last_band = None           # 마지막 확정 문 닫힘 화면의 선반 칸 색
        self.still = 0.0                 # 직전 프레임 대비 바뀐 칸 비율
        self._last_closed = None         # 마지막 확정 문 닫힘 화면의 칸 색
        self._prev = None
        self._open_since = None          # 열림 조건이 시작된 시각
        self._closed_since = None        # 닫힘 조건(일치 + 멈춤)이 시작된 시각
        self._has_closed = False         # 기준 화면(처음 닫힘)을 잡았는지

    def set_last_closed(self, frame: np.ndarray) -> None:
        """확정(y)한 문 닫힘 화면 — 식재료가 들어간 지금의 냉장고 모습도 '닫힘'으로 알아보게."""
        self._last_closed = cells(frame)
        self._last_band = self.ref.band_of(frame)

    def status_text(self) -> str:
        name = {"starting": "확인 중", "open": "열림", "closing": "닫히는 중", "closed": "닫힘"}[self.state]
        return f"문 {name} (선반 일치 {self.band:.2f} · 전체 {self.score:.2f})"

    def update(self, frame: np.ndarray, t: float) -> DoorEvent | None:
        c = cells(frame)
        self.score = self.ref.match(c, self._last_closed)
        self.still = 0.0 if self._prev is None else float((cell_distance(c, self._prev) > config.CLOSED_STILL_DIFF).mean())
        self._prev = c
        self.band = self.ref.band_match(frame, self._last_band) if self.score >= config.CLOSED_MATCH_RATIO else 0.0
        closed_now = (self.band >= config.CLOSED_BAND_MATCH_RATIO and self.score >= config.CLOSED_MATCH_RATIO
                      and self.still <= config.CLOSED_STILL_RATIO)
        open_now = self.score < config.CLOSED_OPEN_RATIO
        # 조건이 이어진 시간 (열림 / 닫힘 따로)
        self._open_since = (self._open_since if self._open_since is not None else t) if open_now else None
        self._closed_since = (self._closed_since if self._closed_since is not None else t) if closed_now else None
        opened = open_now and t - self._open_since >= config.CLOSED_OPEN_SECONDS
        settled = closed_now and t - self._closed_since >= config.CLOSED_SETTLE_SECONDS

        if opened and self.state != "open":
            self.state = "open"
            return None
        if self.state in ("starting", "open", "closing") and settled:
            # 처음 닫힘(닫힌 채 시작 또는 열린 채 시작 후 첫 닫힘) = 기준 화면, 그 뒤 = 촬영
            kind = "capture" if self._has_closed and self.state != "starting" else "baseline"
            self.state, self._has_closed = "closed", True
            return DoorEvent(kind=kind, frame=frame.copy(), score=self.band)
        if self.state == "starting":
            return None
        if self.state in ("open", "closing"):
            self.state = "closing" if self.score >= config.CLOSED_MATCH_RATIO else "open"
        return None
