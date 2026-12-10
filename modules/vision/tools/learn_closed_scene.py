"""문 닫힘 배경 학습 — 문을 닫은 빈 냉장고에서 실행 (카메라는 문에 달린 그대로).

    cd modules/vision
    python tools/learn_closed_scene.py              # 카메라 0번, 3초, 회전은 state/camera_rotation.txt
    python tools/learn_closed_scene.py --seconds 5 --source 1 --rotate 90

결과: state/closed_scene.npz (칸별 평균 색·허용 오차), closed_scene.jpg (빈 냉장고 화면 = 첫 촬영의 before),
      closed_scene.json (학습 정보). 이 파일이 있으면 main.py 시험 모드가 문 닫힘을 자동으로 판단해 촬영합니다.
냉장고 내부(선반·조명·카메라 각도)를 바꾸면 다시 학습하세요. DB·재고에는 아무것도 쓰지 않습니다.
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import closed_scene  # noqa: E402
from main import initial_rotation, log, open_source, rotate  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description="문 닫힘 배경 학습 (문을 닫은 빈 냉장고에서)")
    p.add_argument("--source", default=config.DEFAULT_SOURCE)
    p.add_argument("--seconds", type=float, default=3.0, help="프레임을 모으는 시간 (초)")
    p.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=None)
    args = p.parse_args()
    if not args.source.isdigit():
        sys.exit("카메라 번호로만 학습합니다 (--source 0)")
    cap, _, _, warmup, _ = open_source(args.source)
    rotation = initial_rotation(args.rotate)
    for _ in range(warmup):                       # 자동 노출이 안정될 때까지 버림
        cap.read()
    frames, t0 = [], time.monotonic()
    while time.monotonic() - t0 < args.seconds:
        ok, f = cap.read()
        if ok and f is not None:
            frames.append(rotate(f, rotation))
    cap.release()
    try:
        ref = closed_scene.learn(frames, meta={"source": args.source, "rotation": rotation})
    except ValueError as e:
        sys.exit(f"학습 실패: {e}")
    log(f"문 닫힘 배경 학습 완료: 프레임 {len(frames)}장, 화면 {ref.size[0]}x{ref.size[1]}, 회전 {rotation}도, "
        f"격자 {config.CLOSED_GRID[0]}x{config.CLOSED_GRID[1]}, 학습 화면 자체 일치율(최소) {ref.meta['self_match']:.2f}")
    log(f"가운데 선반 블록(고정 구조): y {ref.band_y[0]}~{ref.band_y[1]} (화면 높이의 {ref.band_y[0] / ref.size[1]:.3f}~"
        f"{ref.band_y[1] / ref.size[1]:.3f}), 학습 화면 선반 일치율(최소) {ref.meta['band_self_match']:.2f}")
    log(f"저장: {config.CLOSED_SCENE_DIR / 'closed_scene.npz'} · closed_scene.jpg (빈 냉장고 화면)")
    if ref.meta["self_match"] < 0.95:
        log("주의: 학습 중에도 화면이 흔들렸습니다. 문이 완전히 닫혔는지·조명이 깜빡이지 않는지 확인 후 다시 학습하세요.")


if __name__ == "__main__":
    main()
