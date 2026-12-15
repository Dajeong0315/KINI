"""포장 식품 OCR → 대표 이름(object name).

포장에 적힌 글자를 읽어, 가장 크게 쓰인 글자 조각(보통 브랜드·제품명)으로 이름을 만듭니다.
  예: [("비비고", 큰 글자), ("왕교자", 큰 글자), ("1.05kg", 작은 글자)] → "비비고 왕교자"

구성
  OcrEngine        : 글자 읽기 인터페이스. read(RGB 사진) → [Fragment, ...]  (다른 엔진으로 바꿀 때 이것만 새로 구현)
  EasyOcrEngine    : 기본 엔진 (EasyOCR, 한국어+영어, GPU 없으면 CPU)
  make_name()      : 글자 조각 → 대표 이름 (모델 없이 단위 테스트 가능)
  match_known_item(): 글자 안에 기존 품목 단어('milk', '우유' …)가 있으면 그 품목 id
  crop_for_ocr()   : 상자 영역을 잘라 확대 (numpy 슬라이싱 + PIL, OpenCV 안 씀)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

UNKNOWN_PACKAGE = "unknown_package"


@dataclass
class Fragment:
    """OCR 이 읽은 글자 조각 하나. box 는 잘라낸 사진 안의 (x1, y1, x2, y2)."""
    text: str
    conf: float
    box: tuple[float, float, float, float]

    @property
    def height(self) -> float:
        return self.box[3] - self.box[1]


class OcrEngine(Protocol):
    def read(self, rgb: np.ndarray) -> list[Fragment]: ...


class EasyOcrEngine:
    """EasyOCR (['ko', 'en']). 모델은 처음 한 번만 불러옴. 첫 실행 때 약 100MB 를 weights/easyocr 에 내려받음."""

    def __init__(self, langs=("ko", "en"), model_dir: Path | None = None, gpu: bool | None = None) -> None:
        import easyocr
        import torch

        if gpu is None:
            gpu = torch.cuda.is_available()
        kw = {}
        if model_dir is not None:
            Path(model_dir).mkdir(parents=True, exist_ok=True)
            kw = {"model_storage_directory": str(model_dir), "user_network_directory": str(model_dir)}
        import warnings
        with warnings.catch_warnings():          # CPU 양자화 관련 torch 경고 (동작에는 영향 없음)
            warnings.simplefilter("ignore")
            self.reader = easyocr.Reader(list(langs), gpu=gpu, verbose=False, **kw)

    def read(self, rgb: np.ndarray) -> list[Fragment]:
        out = []
        for pts, text, conf in self.reader.readtext(rgb):
            xs, ys = [float(p[0]) for p in pts], [float(p[1]) for p in pts]   # numpy 정수 → float (JSON 기록용)
            out.append(Fragment(str(text), float(conf), (min(xs), min(ys), max(xs), max(ys))))
        return out


# ---------------------------------------------------------------------------
# 글자 조각 → 대표 이름
# ---------------------------------------------------------------------------
_HAS_LETTER = re.compile(r"[A-Za-z가-힣]")
# 숫자 + 단위 (1.05kg, 500 ml, 250kcal, 15%) 또는 단위만 있는 조각
_UNIT = re.compile(r"\d[\d.,]*\s*(kg|mg|g|ml|l|kcal|cal|%)(?![a-z])", re.I)
_UNIT_ONLY = re.compile(r"^\s*(kg|mg|g|ml|l|kcal|cal|%)\s*$", re.I)


def clean_text(text: str) -> str:
    """숫자가 섞인 낱말(1.05kg, 120g, t3ra 같은 잘못 읽은 글자)과 앞뒤 기호를 뺀 글자."""
    words = [w.strip("()[]{}<>.,:;'\"`~!@#$^&*_-+=|\\/?") for w in text.split()]
    return " ".join(w for w in words if w and not re.search(r"\d", w))


def drop_reason(f: Fragment, min_conf: float, exclude_words, min_chars: int = 2) -> str | None:
    """이 조각을 버리는 이유 (쓰면 None)."""
    t = f.text.strip()
    if f.conf < min_conf:
        return "low_conf"
    if not _HAS_LETTER.search(t):
        return "no_letters"            # 숫자·기호만
    if _UNIT.search(t) or _UNIT_ONLY.match(t):
        return "unit"                  # 용량·영양 표기
    if any(w and w.lower() in t.lower() for w in exclude_words):
        return "excluded_word"         # 원재료, 보관, 유통기한 …
    c = clean_text(t)
    if not _HAS_LETTER.search(c):
        return "no_letters"            # 숫자 섞인 낱말만 있음 (t3ra, 1.05ka …)
    if len(re.sub(r"\s+", "", c)) < min_chars:
        return "too_short"
    return None


def make_name(fragments, min_conf: float = 0.4, exclude_words=(), max_parts: int = 2,
              max_len: int = 20, min_chars: int = 2, min_height_ratio: float = 0.0) -> str | None:
    """대표 이름. 만들 수 없으면 None.
    1) 신뢰도 낮음·숫자만·용량/영양·안내 문구·너무 짧은 조각을 버림
    2) 남은 조각을 글자 높이가 큰 순으로 max_parts 개 고름 (포장에서 가장 크게 쓰인 글자)
    3) 고른 조각을 읽는 순서(위→아래, 왼쪽→오른쪽)로 이어 붙이고 max_len 자로 자름
    min_height_ratio: 가장 큰 글자보다 이 비율 이상 작은 조각은 이름에 붙이지 않음 ('더단백' + 작은 잡글자 'ige' → '더단백')"""
    kept, seen = [], set()
    for f in fragments:
        if drop_reason(f, min_conf, exclude_words, min_chars):
            continue
        key = re.sub(r"\s+", "", clean_text(f.text)).lower()
        if key in seen:
            continue
        seen.add(key)
        kept.append(f)
    if not kept:
        return None
    tallest = max(f.height for f in kept)
    kept = [f for f in kept if f.height >= min_height_ratio * tallest]
    top = sorted(kept, key=lambda f: -f.height)[:max_parts]
    # 같은 줄(세로로 겹침)이면 왼쪽부터, 아니면 위부터
    line_h = max(f.height for f in top)
    top.sort(key=lambda f: (round(f.box[1] / max(line_h, 1e-6)), f.box[0]))
    name = " ".join(clean_text(f.text) for f in top)
    return name[:max_len].strip() or None


def match_known_item(fragments, keywords: dict[str, list[str]], min_conf: float = 0.4,
                     exclude_words=(), min_chars: int = 2) -> str | None:
    """포장 글자에 기존 품목 단어가 있으면 그 item_id (예: 'Dairy PRIDE milk' → 'milk').
    큰 글자 조각부터 보고, 한 조각에 여러 품목 단어가 있으면 마지막 단어(중심 명사: 'Strawberry Yogurt' → yogurt)."""
    kept = [f for f in fragments if not drop_reason(f, min_conf, exclude_words, min_chars)]
    for f in sorted(kept, key=lambda f: -f.height):
        t = f.text.lower()
        best, best_pos = None, -1
        for item_id, words in keywords.items():
            for w in words:
                w = w.lower()
                if re.fullmatch(r"[a-z ]+", w):            # 영어: 단어 경계 (water ≠ watermelon)
                    m = None
                    for m in re.finditer(rf"\b{re.escape(w)}\b", t):
                        pass
                    pos = m.start() if m else -1
                else:                                      # 한국어: 부분 문자열
                    pos = t.rfind(w)
                if pos > best_pos:
                    best, best_pos = item_id, pos
        if best is not None:
            return best
    return None


# ---------------------------------------------------------------------------
# 글씨 우선 이름: 식품·브랜드 사전으로 OCR 오인식 보정 (자모 단위 비교)
# ---------------------------------------------------------------------------
_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
_PRICE = re.compile(r"^[\s₩\\]*\d{1,3}(,\d{3})+\s*(원)?\s*$|^\s*\d{1,3},\d{0,2}\s*$")   # 가격 또는 잘린 가격 ('8,')


def jamo(text: str) -> str:
    """한글을 자모로 풀어 씀 ('골뱅이' → 'ㄱㅗㄹㅂㅐㅇㅇㅣ'). 한 글자만 잘못 읽어도 대부분이 같게 비교됨."""
    out = []
    for ch in text:
        code = ord(ch) - 0xAC00
        if 0 <= code < 11172:
            out += [_CHO[code // 588], _JUNG[(code % 588) // 28]]
            if code % 28:
                out.append(_JONG[code % 28])
        else:
            out.append(ch.lower())
    return "".join(out)


def _squash(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", text).lower()


def similarity(text: str, word: str) -> float:
    """text 안에 word 가 (오인식 포함) 들어 있는 정도 0~1. 그대로 있으면 1.
    한글 3글자 이상 단어만 비슷한 글자를 인정 (2글자는 그대로 있어야 함: 오인식 보정이 위험)."""
    t, w = _squash(text), _squash(word)
    if not t or not w:
        return 0.0
    if w in t:
        return 1.0
    hangul = bool(re.search(r"[가-힣]", w))
    # 짧은 단어는 그대로 있어야 함 (실측: 'Kcon'(kcal 오인식) ↔ 'corn' 0.86 오매칭)
    if (hangul and len(w) < 3) or (not hangul and len(w) < 6):
        return 0.0
    import difflib
    jw, best = jamo(w), 0.0
    for size in (len(w) - 1, len(w), len(w) + 1):
        for i in range(0, max(1, len(t) - size + 1)):
            best = max(best, difflib.SequenceMatcher(None, jamo(t[i:i + size]), jw).ratio())
    return best


def is_price(text: str) -> bool:
    """'8,700' · '19,800원' 같은 가격 표시 (가격표 판별용)."""
    return bool(_PRICE.match(text))


def find_word(fragments, lexicon: dict[str, list[str]], min_sim: float, min_conf: float = 0.2):
    """글자 조각들에서 사전 단어 찾기 → (대표 단어, 유사도, 그 단어가 나온 조각 목록) 또는 None.
    여러 단어가 맞으면 더 긴 단어 우선 ('고추참치' > '참치'), 같은 길이면 유사도·글자 크기 순.
    조각 목록은 '같은 표기'로 나온 것 중 가장 많은 묶음 (한글 '번데기' 3번 + 영문 'silkworm' 1번 → 번데기 3개)."""
    best = None
    for canon, aliases in lexicon.items():
        by_alias, sim = {}, 0.0
        for f in fragments:
            if f.conf < min_conf:
                continue
            scores = [(similarity(f.text, a), a) for a in aliases]
            s, a = max(scores)
            if s >= min_sim:
                by_alias.setdefault(a, []).append(f)
                sim = max(sim, s)
        if by_alias:
            hits = max(by_alias.values(), key=len)
            key = (len(_squash(canon)), sim, max(h.height for h in hits))
            if best is None or key > best[0]:
                best = (key, canon, sim, hits)
    return None if best is None else (best[1], best[2], best[3])


def repeat_fragments(fragments, canon: str, lexicon: dict[str, list[str]], min_sim: float, min_conf: float = 0.2):
    """한 상자 안에서 이 식품 이름이 쓰인 조각들 (개수 세기용).
    - 이름에 들어 있는 짧은 식품 단어도 포함 ('고추참치' 상자의 '{참치' = 앞 글자가 가려진 고추참치)
    - 한글 표기와 영문 표기는 따로 모아 더 많은 쪽 (한 캔에 '번데기'·'silkworm' 이 같이 있어도 1개)"""
    words = [a for c, al in lexicon.items() if _squash(c) in _squash(canon) for a in al]
    groups = {"ko": [], "en": []}
    for f in fragments:
        if f.conf < min_conf:
            continue
        s, a = max((similarity(f.text, w), w) for w in words)
        if s >= min_sim:
            groups["ko" if re.search(r"[가-힣]", a) else "en"].append(f)
    return max(groups.values(), key=len)


def _title_fragments(cands, size_ratio: float, line_gap: float = 0.8) -> list:
    """가장 큰 글자 조각 + 그와 붙어 있는 같은 크기 조각들 (두 줄 로고 '연세' / '두유', 같은 줄 '서울 우유').
    작은 글씨(가장 큰 글씨의 size_ratio 배 미만)는 넣지 않음. 같은 글씨가 또 나오면(쌓인 캔) 넣지 않음."""
    top = max(cands, key=lambda f: f.height)
    title, seen = [top], {_squash(top.text)}
    grown = True
    while grown:
        grown = False
        for c in cands:
            if any(c is t for t in title) or c.height < size_ratio * top.height or _squash(c.text) in seen:
                continue
            if any(_adjacent(c, t, line_gap, 1.0 / size_ratio) for t in title):
                title.append(c)
                seen.add(_squash(c.text))
                grown = True
    return title


def _title_text(parts: list) -> str:
    """읽는 순서로 이어 붙임: 같은 줄은 띄어 쓰고, 한글 위아래 줄은 붙여 씀 ('연세' / '두유' → '연세두유',
    'Custard' / 'Cake' → 'Custard Cake')."""
    lines: list[list] = []
    for p in sorted(parts, key=lambda q: (q[0].box[1] + q[0].box[3]) / 2):
        f = p[0]
        line = next((ln for ln in lines
                     if min(f.box[3], ln[0][0].box[3]) - max(f.box[1], ln[0][0].box[1]) >= 0.5 * min(f.height, ln[0][0].height)),
                    None)
        (line.append(p) if line is not None else lines.append([p]))
    out = ""
    for ln in lines:
        text = " ".join(t for _, t in sorted(ln, key=lambda q: q[0].box[0]))
        glue = "" if re.search(r"[가-힣]$", out) and re.match(r"[가-힣]", text) else " "   # 한글 두 줄 로고만 붙여 씀
        out = text if not out else out + glue + text
    return out


def compose_text_name(fragments, foods: dict, brands: dict, *, min_sim: float = 0.75, min_conf: float = 0.4,
                      exclude_words=(), max_len: int = 20, min_chars: int = 2, fallback_min: float = 0.85,
                      title_ratio: float = 0.75):
    """객체에 쓰인 글자 → (이름, 신뢰도, 이름에 쓴 조각들). 상품명은 보통 가장 크게 쓰므로 **가장 큰 글자만** 읽음.
    1) 이름 후보 조각: 버릴 이유가 없는 조각(숫자·단위·안내 문구·낮은 신뢰도 제외) + 식품 사전 단어와 맞는 조각(오인식 보정용)
    2) 그중 가장 큰 조각 + 붙어 있는 같은 크기(title_ratio 배 이상) 조각 = 이름 ('연세' / '두유' → '연세두유')
       그보다 작은 글씨(성분 문구 '우유 단백질', '100%' 오인식 'IOOs', 작은 브랜드 '동원')는 이름에 넣지 않음
    3) 이름 조각이 식품 사전 단어를 잘못 읽은 것이면 사전 표기로 고침 ('고주참지' → '고추참치')
    4) 신뢰도 = 이름 조각들 중 가장 낮은 값. 사전 단어 조각은 사전 일치도, 그 밖의 조각은 OCR 신뢰도
       (사전에 없는 글씨는 오인식이 그대로 이름이 되므로 fallback_min 미만이면 절반 → Unknown + 입력 힌트)
    5) 이름이 브랜드뿐이면 ('DONG WON', '백설') 신뢰도 0 (Unknown + 입력 힌트로만 씀)
    6) 이름을 못 만들면 (None, 0, [])"""
    cands = [f for f in fragments
             if not drop_reason(f, min_conf, exclude_words, min_chars) or (f.conf >= 0.2 and find_word([f], foods, min_sim))]
    if not cands:
        return None, 0.0, []
    title = _title_fragments(cands, title_ratio)
    brand_alias = [a for al in brands.values() for a in al]
    parts, confs, brand_only = [], [], True
    for f in title:
        text = re.sub(r"\s+", " ", clean_text(f.text)).strip() or f.text.strip()
        fw = find_word([f], foods, min_sim)
        is_brand = not fw and any(similarity(text, a) >= min_sim for a in brand_alias)
        brand_only = brand_only and is_brand
        if is_brand:
            text += " "                                         # 사전 브랜드는 띄어 씀 ('동원' / '고추참치' → '동원 고추참치')
        if fw:
            canon, sim, _ = fw
            if sim < 0.999 and len(_squash(text)) <= len(_squash(canon)) + 1:
                text = canon                                    # 사전 단어 오인식 보정
            confs.append(max(sim, f.conf) if sim >= 0.999 else sim)
        else:
            confs.append(f.conf if f.conf >= fallback_min else f.conf * 0.5)
        if text:
            parts.append((f, text))
    if not parts:
        return None, 0.0, []
    name = re.sub(r"\s+", " ", _title_text(parts)).strip()[:max_len].strip()
    if brand_only:
        return name, 0.0, []
    return name, round(min(confs), 3), [f for f, _ in parts]


def _adjacent(a: Fragment, b: Fragment, line_gap: float, max_h_ratio: float) -> bool:
    """두 조각이 한 글씨 덩어리인지: 비슷한 크기이고, 위아래 줄(가로로 겹치고 줄 간격이 좁음)이거나
    같은 줄(세로로 겹치고 낱말 간격이 좁음)."""
    ha, hb = a.height, b.height
    if min(ha, hb) <= 0 or max(ha, hb) / min(ha, hb) > max_h_ratio:
        return False
    h = max(ha, hb)
    (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) = a.box, b.box
    xov = min(ax2, bx2) - max(ax1, bx1)                 # 음수 = 가로 간격
    yov = min(ay2, by2) - max(ay1, by1)                 # 음수 = 세로 간격
    narrow = max(1e-6, min(ax2 - ax1, bx2 - bx1))
    if xov >= 0.3 * narrow and -yov <= line_gap * h:    # 위아래 줄 ('Custard' / 'Cake')
        return True
    return yov >= 0.5 * min(ha, hb) and -xov <= line_gap * h   # 같은 줄 ('비비고 왕교자')


def text_blocks(fragments, min_conf: float = 0.4, line_gap: float = 0.8, max_h_ratio: float = 2.0) -> list[list[Fragment]]:
    """가까이 붙은 글자 조각끼리 묶은 덩어리 목록 (포장 제목이 두 줄로 쓰인 'Custard' / 'Cake' 같은 것).
    - 신뢰도 낮은 조각·글자 없는 조각은 다른 조각을 잇지 않도록 혼자 둠
    - 같은 글씨가 반복된 조각('번데기' 캔 여러 개)은 서로 다른 물건일 수 있어 한 덩어리에 넣지 않음"""
    n = len(fragments)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    good = [f.conf >= min_conf and bool(_HAS_LETTER.search(f.text)) for f in fragments]
    keys = [_squash(f.text) for f in fragments]
    members = {i: {keys[i]} for i in range(n)}
    for i in range(n):
        for j in range(i + 1, n):
            if not (good[i] and good[j]) or not _adjacent(fragments[i], fragments[j], line_gap, max_h_ratio):
                continue
            ri, rj = find(i), find(j)
            if ri == rj or members[ri] & members[rj]:  # 같은 글씨가 이미 들어 있으면 묶지 않음
                continue
            parent[rj] = ri
            members[ri] |= members.pop(rj)
    groups: dict[int, list[Fragment]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(fragments[i])
    return list(groups.values())


def crop_for_ocr(frame_bgr: np.ndarray, xyxy, scale: float = 2.0, pad: float = 0.05) -> np.ndarray:
    """상자 영역을 잘라(약간 여유) scale 배 확대한 RGB 사진. numpy 슬라이싱 + PIL."""
    from PIL import Image

    h, w = frame_bgr.shape[:2]
    x1, y1, x2, y2 = xyxy
    px, py = pad * (x2 - x1), pad * (y2 - y1)
    x1, y1 = max(0, int(x1 - px)), max(0, int(y1 - py))
    x2, y2 = min(w, int(x2 + px)), min(h, int(y2 + py))
    rgb = np.ascontiguousarray(frame_bgr[y1:y2, x1:x2, ::-1])
    if rgb.size == 0:
        return rgb
    img = Image.fromarray(rgb)
    if scale != 1.0:
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)
    return np.asarray(img)


def thumb(rgb: np.ndarray, size: int = 24) -> np.ndarray:
    """같은 포장인지 빠르게 비교하기 위한 작은 흑백 사진 (OCR 결과 재사용용)."""
    from PIL import Image

    if rgb.size == 0:
        return np.zeros((size, size), np.float32)
    return np.asarray(Image.fromarray(rgb).convert("L").resize((size, size), Image.BILINEAR), np.float32)


def same_look(a: np.ndarray, b: np.ndarray, min_corr: float = 0.8, flat_std: float = 4.0, flat_diff: float = 10.0) -> bool:
    """thumb() 두 장이 같은 포장으로 보이는지. 무늬가 있으면 상관계수(밝기 변화에 강함), 단색이면 평균 밝기 차이."""
    if a.std() < flat_std and b.std() < flat_std:
        return abs(float(a.mean()) - float(b.mean())) < flat_diff
    if a.std() < flat_std or b.std() < flat_std:
        return False
    za, zb = (a - a.mean()) / a.std(), (b - b.mean()) / b.std()
    return float(np.mean(za * zb)) >= min_corr
