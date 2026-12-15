"""OCR 이름 짓기 보정 + 시연용 '칸당 1개' (2026-12-10 실제 촬영 capture-20261210-123639-312 의 글자 조각 그대로).

  python -m pytest tests/test_ocr_cell.py -q
"""
import pytest

import config
import recognition as vision
from ocr_names import Fragment, compose_text_name

RULE = dict(min_sim=config.OCR_FUZZY_MIN, min_conf=config.OCR_MIN_CONF, exclude_words=config.OCR_EXCLUDE_WORDS,
            min_chars=config.OCR_MIN_CHARS, max_len=config.OCR_NAME_MAX_LEN, fallback_min=config.OCR_FALLBACK_MIN_CONF,
            title_ratio=config.OCR_TITLE_SIZE_RATIO)

SOYMILK = [Fragment("enuea", 0.20, (216, 505, 282, 529)), Fragment("연세", 1.00, (226, 553, 335, 620)),
           Fragment("두유", 1.00, (227, 606, 332, 678)), Fragment("순수두유", 0.85, (211, 694, 334, 742)),
           Fragment("US)", 0.14, (304, 817, 349, 836)), Fragment("44326375", 0.15, (259, 857, 360, 886))]
PROTEIN = [Fragment("84", 0.01, (700, 1232, 757, 1256)), Fragment("더단백", 1.00, (696, 1267, 878, 1356)),
           Fragment("E크", 0.24, (703, 1354, 799, 1382)), Fragment("우유 단력점", 0.34, (701, 1423, 797, 1452)),
           Fragment("ige", 0.93, (811, 1416, 859, 1447)), Fragment("20)g", 0.58, (696, 1450, 802, 1510)),
           Fragment("4007", 0.35, (808, 1470, 863, 1499))]


def name(frags):
    return compose_text_name(frags, config.FOOD_WORDS, config.BRAND_WORDS, **RULE)


def test_two_line_logo_joins_into_product_name():
    n, conf, hits = name(SOYMILK)
    assert n == "연세두유" and conf >= 0.99 and "두유" in [h.text for h in hits]


def test_small_ingredient_line_does_not_name_the_product():
    n, conf, _ = name(PROTEIN)
    assert n == "더단백" and conf >= config.LABEL_MIN_CONF                 # '우유'(성분 문구) 아님, 잡글자 'ige' 안 붙음


def test_big_food_word_still_wins_and_brand_style_kept():
    assert name([Fragment("우유", 0.99, (0, 0, 100, 80)), Fragment("ige", 0.93, (0, 90, 30, 110))])[0] == "우유"
    tuna = [Fragment("동원", 0.99, (0, 0, 60, 40)), Fragment("고추참치", 0.99, (0, 50, 160, 100))]
    assert name(tuna)[0] == "동원 고추참치"                    # 같은 크기로 붙은 사전 브랜드는 띄어 씀
    small_brand = [Fragment("동원", 0.99, (0, 0, 40, 20)), Fragment("고추참치", 0.99, (0, 30, 160, 80))]
    assert name(small_brand)[0] == "고추참치"                  # 작은 브랜드 글씨는 이름에 안 넣음 (가장 큰 글자만)


def test_only_largest_text_names_the_product():
    """12/10 14:58 실측: '100%' 를 'IOOs'(0.80)로 잘못 읽어 '더단백 IOOs' 0.40 → Unknown 이 됐음."""
    frags = [Fragment("더단백", 1.00, (196, 1267, 378, 1356)), Fragment("IOOs", 0.80, (205, 1395, 300, 1450)),
             Fragment("20g", 0.92, (205, 1450, 300, 1510)), Fragment("드링크 커피", 0.95, (205, 1360, 330, 1390))]
    n, conf, _ = name(frags)
    assert n == "더단백" and conf >= config.LABEL_MIN_CONF
    assert name([Fragment("유동", 0.9, (0, 0, 40, 20)), Fragment("번데기", 0.9, (0, 30, 140, 80))])[0] == "번데기"
    assert name([Fragment("이모기도", 0.81, (0, 0, 100, 40))])[1] < config.LABEL_MIN_CONF   # 사전에 없는 글씨는 여전히 높은 신뢰도 필요


def test_package_item_keeps_food_word_for_db_mapping(monkeypatch):
    monkeypatch.setattr(config, "ITEMS", dict(config.ITEMS))
    monkeypatch.setattr(vision, "ITEM_IDS", list(vision.ITEM_IDS))
    monkeypatch.setattr(vision, "_build_models", lambda: None)
    k = vision.register_package_item("연세두유")
    assert config.ITEMS[k]["food"] == "두유"
    from db.ingredient_map import candidate_names
    assert candidate_names(k) == ["연세두유", "두유"]


# ---------------------------------------------------------------- 칸당 1개
@pytest.fixture
def comparer(monkeypatch):
    monkeypatch.setattr(config, "ONE_ITEM_PER_CELL", True)
    return vision.YoloComparer.__new__(vision.YoloComparer)


SHAPE = (1920, 1080, 3)
MILK = vision.ITEM_IDS.index("milk")


def test_split_halves_of_one_pack_become_one_box(comparer):
    top = [MILK, 1.0, [175, 495, 392, 680], "ocr 우유"]
    bottom = [MILK, 1.0, [175, 680, 392, 898], "ocr 우유"]
    (b,) = comparer._one_per_cell([top, bottom], SHAPE)
    assert b[0] == MILK and b[2] == [175, 495, 392, 898]


def test_one_box_per_cell_prefers_text_label_over_unknown_and_keeps_other_cells(comparer):
    egg = vision.ITEM_IDS.index("egg")
    boxes = [[vision.UNKNOWN, 0.9, [600, 600, 1000, 900], "unknown"],        # R,2
             [MILK, 0.8, [650, 650, 900, 900], "ocr 우유"],                     # R,2 (글씨)
             [egg, 0.7, [100, 1200, 400, 1500]],                              # L,1
             [vision.UNKNOWN, 0.6, [600, 1200, 1000, 1600], "unknown"]]        # R,1
    out = comparer._one_per_cell(boxes, SHAPE)
    by = {vision.location_of(b[2], SHAPE): vision.box_name(b) for b in out}
    assert by == {"R,2": "우유", "L,1": "계란" if config.ITEMS["egg"]["name"] == "계란" else config.ITEMS["egg"]["name"],
                  "R,1": "Unknown"}


def test_off_keeps_every_box(comparer, monkeypatch):
    monkeypatch.setattr(config, "ONE_ITEM_PER_CELL", False)
    boxes = [[MILK, 1.0, [175, 495, 392, 680]], [MILK, 1.0, [175, 680, 392, 898]]]
    assert len(comparer._one_per_cell(boxes, SHAPE)) == 2


def test_box_spilling_out_of_its_cell_loses_to_box_that_fits(comparer):
    """12/10 실측: 위 칸 전체 상자(연세두유 글씨)가 오른쪽 칸의 통(Unknown)을 밀어내면 안 됨."""
    giant = [MILK, 1.0, [0, 0, 1080, 908], "ocr 우유"]
    carton = [MILK, 1.0, [150, 483, 373, 896], "ocr 우유"]
    tin = [vision.UNKNOWN, 0.65, [578, 676, 1009, 905], "unknown"]
    out = comparer._one_per_cell([giant, carton, tin], SHAPE)
    assert sorted((vision.location_of(b[2], SHAPE), vision.box_name(b), b[2]) for b in out) == sorted([
        (vision.location_of(carton[2], SHAPE), "우유", carton[2]),
        (vision.location_of(tin[2], SHAPE), "Unknown", tin[2])])
