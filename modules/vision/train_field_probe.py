"""현장(실제 냉장고) crop 으로 전이학습 방식 비교 — 학습 없음 vs 분류층 학습 vs 공개 데이터 가중치로 시작.

  python train_field_probe.py                 # runs/field_crops/crops.csv (label 채운 것) 필요
  python train_field_probe.py --seeds 20

비교 방식 (백본은 모두 고정, CPU)
  Z  제로샷        CLIP ViT-B/16 글자 검색어와 비교 (학습 없음)
  P  기억(현재)    DINOv2-small / CLIP B/16 특징으로 품목별 등록 사진과 최근접 비교 (현재 갤러리 방식, 학습 없음)
  A  선형 프로브   CLIP B/16 / DINOv2-small 특징 + Linear 분류층만 학습
  B  공개→현장     CLIP B/16 + 공개 데이터(Kaggle 20종)로 학습한 MLP 중간층을 초기값으로, 새 출력층 붙여 전체 미세조정
  B0 처음부터      B 와 같은 구조를 무작위 초기값으로 학습 (B 와 비교해 '사전 학습 가중치' 효과를 봄)

평가: 촬영 회차(세션) 단위 교차검증 — 한 회차를 시험용으로 빼고 나머지 회차로만 학습.
      같은 물체의 거의 같은 사진이 학습·시험에 섞이지 않게 하기 위함.
      K-shot: 품목마다 학습용 crop 을 K장(1·3·5·전부)만 뽑아 학습. 무작위 추출을 seed 수만큼 반복해 평균.
결과: runs/field_probe/results.csv (방식×K×seed×회차), runs/field_probe/summary.csv, runs/field_probe/summary.md
"""
from __future__ import annotations

import argparse
import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn.functional as F

BASE_DIR = Path(__file__).resolve().parent
CROPS = BASE_DIR / "runs" / "field_crops"
OUT = BASE_DIR / "runs" / "field_probe"
WEIGHTS = BASE_DIR / "weights"
SCALE = 10.0

# 세션: 촬영 시각으로 나눔 (같은 날 2시간 이상 떨어지면 다른 회차)
SESSIONS = [("S1_1210오전", "20261210-000000", "20261210-140000"),
            ("S2_1210오후", "20261210-140000", "20261211-000000"),
            ("S3_1211오전", "20261211-000000", "20261212-000000")]

# 제로샷 검색어 (메인에서 쓰는 수준의 일반 이름)
TEXT = {"mandarin": "a mandarin orange", "kimchi_box": "a kimchi container",
        "chiikawa_tin": "a snack tin box", "protein_drink": "a protein drink carton",
        "soymilk": "a soy milk carton"}
KO = {"mandarin": "귤", "kimchi_box": "김치통", "chiikawa_tin": "치이카와 틴",
      "protein_drink": "더단백", "soymilk": "연세두유"}
N_AUG = 8


# ---------------------------------------------------------------------------
# 사진 → 정사각형 → 증강
# ---------------------------------------------------------------------------
def square(img, fill=128):
    h, w = img.shape[:2]
    s = max(h, w)
    out = np.full((s, s, 3), fill, np.uint8)
    out[(s - h) // 2:(s - h) // 2 + h, (s - w) // 2:(s - w) // 2 + w] = img
    return out


def augment(img, k, rng):
    """k=0 은 원본. 나머지는 좌우반전·밝기·색온도·회전·확대 조합 (현장 조명·각도 변화를 흉내)."""
    if k == 0:
        return img
    x = img.astype(np.float32)
    if rng.random() < 0.5:
        x = x[:, ::-1]
    x = x * rng.uniform(0.75, 1.25)                              # 밝기
    t = rng.uniform(-20, 20)                                     # 색온도 (파랑 ↔ 노랑)
    x[..., 0] -= t
    x[..., 2] += t
    x = np.clip(x, 0, 255).astype(np.uint8)
    h, w = x.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), rng.uniform(-10, 10), rng.uniform(0.85, 1.1))
    return cv2.warpAffine(np.ascontiguousarray(x), m, (w, h), borderValue=(128, 128, 128))


# ---------------------------------------------------------------------------
# 특징 추출 (캐시)
# ---------------------------------------------------------------------------
def load_clip():
    import clip
    model, pre = clip.load("ViT-B/16", device="cpu", download_root=str(WEIGHTS / "clip"))
    return model.eval(), pre


def load_dino():
    from transformers import AutoModel
    m = AutoModel.from_pretrained(str(WEIGHTS / "dinov2-small")).eval()
    mean = np.array([0.485, 0.456, 0.406], np.float32)
    std = np.array([0.229, 0.224, 0.225], np.float32)

    def enc(imgs):
        x = np.stack([cv2.resize(cv2.cvtColor(i, cv2.COLOR_BGR2RGB), (224, 224)) for i in imgs])
        x = (x.astype(np.float32) / 255 - mean) / std
        with torch.no_grad():
            return m(pixel_values=torch.from_numpy(x).permute(0, 3, 1, 2)).pooler_output.float()
    return enc


@torch.no_grad()
def extract(rows):
    """(clip 특징 [N, 1+N_AUG, 512], dino 특징 [N, 1+N_AUG, 384], 글자 특징 [C, 512])"""
    cache = OUT / "feats.pt"
    ids = [r["crop_id"] for r in rows]
    if cache.exists():
        d = torch.load(cache)
        if d["ids"] == ids:
            return d["clip"], d["dino"], d["text"]
    from PIL import Image
    import clip as clip_pkg
    cm, pre = load_clip()
    dino = load_dino()
    C, D = [], []
    for n, r in enumerate(rows):
        img = square(cv2.imread(str(CROPS / "crops" / f"{r['crop_id']}.jpg")))
        rng = np.random.default_rng(int(r["crop_id"]))
        views = [augment(img, k, rng) for k in range(1 + N_AUG)]
        x = torch.stack([pre(Image.fromarray(cv2.cvtColor(v, cv2.COLOR_BGR2RGB))) for v in views])
        C.append(cm.encode_image(x).float())
        D.append(dino(views))
        if n % 10 == 0:
            print(f"  특징 {n}/{len(rows)}", flush=True)
    tok = clip_pkg.tokenize([f"a photo of {TEXT[c]}" for c in TEXT])
    text = cm.encode_text(tok).float()
    out = (torch.stack(C), torch.stack(D), text)
    torch.save({"ids": ids, "clip": out[0], "dino": out[1], "text": out[2]}, cache)
    return out


# ---------------------------------------------------------------------------
# 방식
# ---------------------------------------------------------------------------
def prep(x):
    return F.normalize(x, dim=-1) * SCALE


def kaggle_hidden():
    ck = torch.load(BASE_DIR / "models" / "clip_probe.pt", map_location="cpu", weights_only=False)
    return ck["heads"]["clip_b16"]


def mlp(d, n_cls, init=None):
    head = torch.nn.Sequential(torch.nn.Dropout(0.2), torch.nn.Linear(d, 1024), torch.nn.GELU(),
                               torch.nn.Dropout(0.5), torch.nn.Linear(1024, n_cls))
    if init is not None:
        head[1].weight.data.copy_(init["1.weight"])
        head[1].bias.data.copy_(init["1.bias"])
    return head


def fit(head, X, Y, steps=300, lr=1e-3, wd=1e-2, seed=0):
    torch.manual_seed(seed)
    opt = torch.optim.AdamW(head.parameters(), lr, weight_decay=wd)
    sch = torch.optim.lr_scheduler.CosineAnnealingLR(opt, steps)
    head.train()
    for _ in range(steps):
        opt.zero_grad()
        F.cross_entropy(head(X), Y, label_smoothing=0.1).backward()
        opt.step()
        sch.step()
    head.eval()
    return head


def run(method, tr_feats, tr_y, te_feats, n_cls, text, seed, kag):
    """tr_feats: [n, V, d] (원본+증강), te_feats: [m, d] (원본만). 돌려주는 값: 예측 확률 [m, C]."""
    X = prep(tr_feats.reshape(-1, tr_feats.shape[-1]))
    Y = tr_y.repeat_interleave(tr_feats.shape[1])
    T = prep(te_feats)
    if method == "Z_zeroshot_clip":
        return (F.normalize(te_feats, dim=-1) @ F.normalize(text, dim=-1).T * 100).softmax(1)
    if method.startswith("P_"):
        S = F.normalize(te_feats, dim=-1) @ F.normalize(tr_feats.reshape(-1, tr_feats.shape[-1]), dim=-1).T
        sc = torch.full((len(T), n_cls), -1.0)
        for c in range(n_cls):
            m = Y == c
            if m.any():
                sc[:, c] = S[:, m].topk(min(3, int(m.sum())), dim=1).values.mean(1)
        return (sc * 50).softmax(1)
    if method.startswith("A_"):
        head = fit(torch.nn.Linear(X.shape[1], n_cls), X, Y, lr=1e-2, wd=1e-3, seed=seed)
    elif method == "B_kaggle_init":
        head = fit(mlp(X.shape[1], n_cls, kag), X, Y, seed=seed)
    elif method == "B0_random_init":
        torch.manual_seed(seed)
        head = fit(mlp(X.shape[1], n_cls), X, Y, seed=seed)
    with torch.no_grad():
        return head(T).softmax(1)


METHODS = {  # 방식 → 쓰는 특징
    "Z_zeroshot_clip": "clip", "P_memory_dino": "dino", "P_memory_clip": "clip",
    "A_linear_clip": "clip", "A_linear_dino": "dino", "B_kaggle_init": "clip", "B0_random_init": "clip",
}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--seeds", type=int, default=10)
    p.add_argument("--shots", default="1,3,5,0", help="품목당 학습 crop 수 (0 = 전부)")
    a = p.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    rows = [r for r in csv.DictReader(open(CROPS / "crops.csv", encoding="utf-8-sig"))
            if r["label"] and not r["label"].startswith("_")]
    classes = list(TEXT)
    y = torch.tensor([classes.index(r["label"]) for r in rows])
    sess = np.array([next(n for n, s, e in SESSIONS if s <= r["capture_id"][8:] < e) for r in rows])
    clipf, dinof, text = extract(rows)
    feats = {"clip": clipf, "dino": dinof}
    kag = kaggle_hidden()
    print(f"crop {len(rows)}개, 품목 {len(classes)}종, 회차 {sorted(set(sess))}")

    res = []
    for K in [int(k) for k in a.shots.split(",")]:
        for seed in range(a.seeds if K else 1):
            rng = np.random.default_rng(seed)
            for name, _, _ in SESSIONS:
                te = np.where(sess == name)[0]
                tr_all = np.where(sess != name)[0]
                tr = []
                for c in range(len(classes)):
                    idx = tr_all[y[tr_all].numpy() == c]
                    tr += list(idx if K == 0 or len(idx) <= K else rng.choice(idx, K, replace=False))
                tr = np.array(sorted(tr))
                for m, f in METHODS.items():
                    prob = run(m, feats[f][tr], y[tr], feats[f][te, 0], len(classes), text, seed, kag)
                    conf, pred = prob.max(1)
                    for i, j in enumerate(te):
                        res.append({"method": m, "K": K or "all", "seed": seed, "test_session": name,
                                    "crop_id": rows[j]["crop_id"], "label": classes[int(y[j])],
                                    "pred": classes[int(pred[i])], "conf": round(float(conf[i]), 3),
                                    "correct": int(pred[i] == y[j])})
        print(f"K={K or 'all'} 완료", flush=True)

    with open(OUT / "results.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(res[0]))
        w.writeheader()
        w.writerows(res)

    # 요약: 방식×K 별 정확도 (seed 평균 ± 표준편차), 품목 평균 정확도, 확신 오답(conf≥0.5 인데 틀림) 비율
    g = defaultdict(lambda: defaultdict(list))
    for r in res:
        g[(r["method"], str(r["K"]))][r["seed"]].append(r)
    summ = []
    for (m, K), by_seed in g.items():
        accs, macs, cws = [], [], []
        for rs in by_seed.values():
            accs.append(sum(r["correct"] for r in rs) / len(rs))
            per = defaultdict(list)
            for r in rs:
                per[r["label"]].append(r["correct"])
            macs.append(statistics.mean(statistics.mean(v) for v in per.values()))
            cws.append(sum(1 for r in rs if not r["correct"] and r["conf"] >= 0.5) / len(rs))
        summ.append({"method": m, "K": K, "acc": round(statistics.mean(accs), 4),
                     "acc_sd": round(statistics.pstdev(accs), 4), "macro_acc": round(statistics.mean(macs), 4),
                     "confident_wrong": round(statistics.mean(cws), 4), "n_test": len(next(iter(by_seed.values()))),
                     "n_seeds": len(by_seed)})
    order = {k: i for i, k in enumerate(METHODS)}
    summ.sort(key=lambda s: (order[s["method"]], {"1": 0, "3": 1, "5": 2, "all": 3}[s["K"]]))
    with open(OUT / "summary.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(summ[0]))
        w.writeheader()
        w.writerows(summ)

    # 표 (방식 × K)
    Ks = ["1", "3", "5", "all"]
    lines = ["| 방식 | " + " | ".join(f"K={k}" for k in Ks) + " |", "|---|" + "---|" * len(Ks)]
    for m in METHODS:
        cells = []
        for k in Ks:
            s = next((s for s in summ if s["method"] == m and s["K"] == k), None)
            cells.append(f"{s['acc']:.3f} ±{s['acc_sd']:.3f}" if s else "-")
        lines.append(f"| {m} | " + " | ".join(cells) + " |")
    n_tr = {name: int((sess != name).sum()) for name, _, _ in SESSIONS}
    lines += ["", f"crop {len(rows)}개, 품목 {len(classes)}종 ({', '.join(KO[c] for c in classes)}), "
                  f"회차별 시험 crop {dict((n, int((sess == n).sum())) for n, _, _ in SESSIONS)}, 학습 후보 {n_tr}",
              f"정확도 = 회차 3개를 하나씩 시험용으로 뺀 교차검증의 전체 crop 정확도, seed {a.seeds}회 평균 ± 표준편차"]
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
