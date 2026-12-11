"""현장(실제 냉장고) 촬영에서 물체 crop 을 잘라 전이학습 실험용 데이터셋 후보를 만든다.

  python tools/build_field_crops.py                       # 기본: 2026-12-10 이후 촬영
  python tools/build_field_crops.py --since 20261210-104000 --out runs/field_crops

- captures/<촬영 ID>/before.jpg · after.jpg 에서 YOLOE(학습 없음, 메인과 같은 검색어 NPZ)로 상자를 찾는다.
- 같은 촬영의 before 는 바로 앞 촬영의 after 와 거의 같으므로 첫 촬영만 before 도 쓴다.
- 결과: <out>/crops/<번호>.jpg, <out>/crops.csv (번호·촬영·면·상자·점수·검색어, label 칸은 비움),
        <out>/sheet_*.jpg (번호를 적은 모아보기 — 사람이 보고 label 을 채움)
- 사진·DB·갤러리를 바꾸지 않는다 (읽기 전용). runs/ 는 git 에 올리지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--since", default="20261210-104000", help="이 시각 이후 촬영만 (YYYYMMDD-HHMMSS)")
    p.add_argument("--out", default=str(ROOT / "runs" / "field_crops"))
    p.add_argument("--conf", type=float, default=0.15)
    p.add_argument("--max-area", type=float, default=0.25, help="화면 넓이 대비 이보다 큰 상자는 버림 (선반·벽)")
    p.add_argument("--min-side", type=int, default=40)
    p.add_argument("--exclude", nargs="*", default=["20261210-122042-588"],
                   help="문이 열려 냉장고 밖이 찍힌 촬영 등 제외할 촬영 ID 끝부분")
    a = p.parse_args()

    import ultralytics
    model_path = ROOT / "models" / "yoloe-v8m-seg.pt"
    cache = ROOT / "models" / "prompts_yoloe-v8m-seg.npz"
    model = ultralytics.YOLOE(str(model_path))
    model.load_prompt_embeddings(cache)
    names = np.load(cache)["names"].tolist()

    out = Path(a.out)
    (out / "crops").mkdir(parents=True, exist_ok=True)
    caps = sorted(d for d in (ROOT / "captures").glob("capture-*")
                  if d.name[8:] >= a.since and not any(d.name.endswith(x) for x in a.exclude))
    rows, n = [], 0
    for i, d in enumerate(caps):
        sides = ["before", "after"] if i == 0 else ["after"]
        for side in sides:
            f = d / f"{side}.jpg"
            if not f.exists():
                continue
            img = cv2.imread(str(f))
            H, W = img.shape[:2]
            r = model.predict(img, conf=a.conf, agnostic_nms=True, verbose=False)[0]
            boxes = []
            for xyxy, cf, cl in zip(r.boxes.xyxy.tolist(), r.boxes.conf.tolist(), r.boxes.cls.tolist()):
                w, h = xyxy[2] - xyxy[0], xyxy[3] - xyxy[1]
                if w * h > a.max_area * W * H or min(w, h) < a.min_side:
                    continue
                if any(iou(xyxy, b[0]) > 0.5 for b in boxes):
                    continue
                boxes.append((xyxy, cf, names[int(cl)]))
            for xyxy, cf, prompt in boxes:
                x1, y1, x2, y2 = xyxy
                pw, ph = (x2 - x1) * 0.1, (y2 - y1) * 0.1
                c = img[max(0, int(y1 - ph)):min(H, int(y2 + ph)), max(0, int(x1 - pw)):min(W, int(x2 + pw))]
                cid = f"{n:04d}"
                cv2.imwrite(str(out / "crops" / f"{cid}.jpg"), c)
                rows.append({"crop_id": cid, "capture_id": d.name, "side": side,
                             "x1": round(x1), "y1": round(y1), "x2": round(x2), "y2": round(y2),
                             "conf": round(cf, 3), "prompt": prompt, "label": ""})
                n += 1
        print(f"{d.name}: 누적 crop {n}")

    with open(out / "crops.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    # 모아보기 (한 장에 60개)
    T = 128
    for s in range(0, len(rows), 60):
        tiles = []
        for r in rows[s:s + 60]:
            im = cv2.imread(str(out / "crops" / f"{r['crop_id']}.jpg"))
            h, w = im.shape[:2]
            k = T / max(h, w)
            im = cv2.resize(im, (max(1, int(w * k)), max(1, int(h * k))))
            t = np.full((T + 16, T, 3), 255, np.uint8)
            t[16:16 + im.shape[0], :im.shape[1]] = im
            cv2.putText(t, r["crop_id"], (2, 12), 0, 0.4, (0, 0, 255), 1)
            tiles.append(t)
        while len(tiles) % 10:
            tiles.append(np.full_like(tiles[0], 255))
        sheet = np.vstack([np.hstack(tiles[i:i + 10]) for i in range(0, len(tiles), 10)])
        cv2.imwrite(str(out / f"sheet_{s // 60:02d}.jpg"), sheet)
    print(f"crop {n}개 → {out}")


if __name__ == "__main__":
    main()
