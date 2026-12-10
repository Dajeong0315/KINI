"""재료 목록(public.ingredients)에 없는 사용자 입력 이름 → ingredient_id 없는(NULL) lot 으로 저장 — 가짜 DB 로만 시험.

  python -m pytest tests/test_user_named_items.py -q

규칙 (config.SUPABASE_SAVE_USER_NAMED_ITEMS)
  - 대상: Unknown 상자에 사용자가 직접 입력한 이름(config.ITEMS 의 user 품목, user_*). OCR 포장 이름(pkg_*)은 아님
  - 입고: lot(ingredient_id NULL, name = 입력한 이름) + apply_inventory_event(stock_in). public.ingredients 에 쓰지 않음
  - 출고: 같은 이름·ingredient_id 없는 lot 에서만 뺌. 모자라면 아무것도 쓰지 않고 '확인 필요'
  - 같은 이름이 재료 목록에 있으면 예전처럼 그 재료 ID 로 저장
"""
import pytest

import config
from db import ingredient_map as im
from db import repository as R
from fake_pg import FRIDGE, FakeDB, entry, make_repo


@pytest.fixture(autouse=True)
def user_items(monkeypatch):
    items = dict(config.ITEMS)
    items["user_1"] = {"name": "치이카와 푸딩", "description": "user-labeled item: 치이카와 푸딩", "user": True}
    items["user_2"] = {"name": "우유", "description": "user-labeled item: 우유", "user": True}
    items["user_3"] = {"name": "엄마 반찬", "description": "user-labeled item: 엄마 반찬", "user": True}
    items["pkg_x"] = {"name": "비비고 왕교자", "description": "packaged food read by OCR", "user": True, "package": True}
    monkeypatch.setattr(config, "ITEMS", items)
    monkeypatch.setattr(config, "SUPABASE_SAVE_USER_NAMED_ITEMS", True)


def not_found(k, name=None):
    return im.Mapping(k, None, im.NOT_FOUND, name)


def test_user_named_item_becomes_named_change_but_ocr_package_stays_unmapped():
    rows, _, unmapped = R.changes_from_result(
        "c1", [entry("user_1", 2, ["L,2", "L,2"]), entry("pkg_x", 1)], [entry("user_3", 1)], resolve=not_found)
    assert [(r["action"], r["ingredient_id"], r.get("name"), r["quantity"], r["loc_x"], r["loc_y"]) for r in rows] == \
        [("stock_in", None, "치이카와 푸딩", 2, "L", 2), ("stock_out", None, "엄마 반찬", 1, None, None)]
    assert [u["item_id"] for u in unmapped] == ["pkg_x"]


def test_switch_off_or_ambiguous_name_is_not_saved(monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_SAVE_USER_NAMED_ITEMS", False)
    rows, _, unmapped = R.changes_from_result("c1", [entry("user_1", 1)], [], resolve=not_found)
    assert rows == [] and [u["item_id"] for u in unmapped] == ["user_1"]
    monkeypatch.setattr(config, "SUPABASE_SAVE_USER_NAMED_ITEMS", True)
    ambiguous = lambda k, name=None: im.Mapping(k, None, im.AMBIGUOUS, name)          # noqa: E731
    rows, _, unmapped = R.changes_from_result("c1", [entry("user_1", 1)], [], resolve=ambiguous)
    assert rows == [] and unmapped[0]["reason"] == im.AMBIGUOUS                      # 재료를 잘못 고르지 않음


def test_named_name_is_trimmed_to_db_limit():
    config.ITEMS["user_1"]["name"] = "  아주   긴 " + "가" * 300
    rows, _, _ = R.changes_from_result("c1", [entry("user_1", 1)], [], resolve=not_found)
    assert rows[0]["name"].startswith("아주 긴 가") and len(rows[0]["name"]) == R.NAME_MAX


def test_request_key_and_hash_bind_the_name_and_keep_old_keys():
    a = {"capture_id": "c1", "action": "stock_in", "ingredient_id": None, "name": "치이카와 푸딩", "quantity": 1,
         "loc_x": "L", "loc_y": 2, "expires_on": None}
    b = {**a, "name": "엄마 반찬"}
    assert R.request_key(a) != R.request_key(b) and R.payload_hash(a, FRIDGE) != R.payload_hash(b, FRIDGE)
    mapped = {**a, "ingredient_id": "ingredient:milk", "name": None}
    assert R.payload_hash(mapped, FRIDGE) == R.payload_hash({**mapped, "name": "아무거나"}, FRIDGE)   # 예전 해시 그대로
    with pytest.raises(R.DbError):
        R.request_key({**a, "name": None})


def test_stock_in_writes_null_ingredient_lot_and_never_touches_catalog():
    repo, db, logs = make_repo()
    catalog = [dict(i) for i in db.ingredients]
    res, unmapped = repo.apply_capture("c1", [entry("user_1", 2, ["L,2", "L,2"])], [])
    assert unmapped == [] and len(res) == 1 and res[0]["ok"] and res[0]["name"] == "치이카와 푸딩"
    (lot,) = db.items
    assert (lot["ingredient_id"], lot["name"], lot["quantity"], lot["unit"], lot["loc_x"], lot["loc_y"]) == \
        (None, "치이카와 푸딩", 2, "개", "L", 2)
    (item,) = db.events[0]["items"]
    assert item["ingredient_id"] is None and item["name"] == "치이카와 푸딩" and item["detected_label"] == "user_1"
    assert db.ingredients == catalog                                              # 재료 목록은 그대로
    assert R.SQL_INGREDIENT_NAME not in db.sqls()
    assert any("이름으로 저장" in m and "치이카와 푸딩" in m for m in logs)
    again, _ = repo.apply_capture("c1", [entry("user_1", 2, ["L,2", "L,2"])], [])
    assert again[0]["already"] and len(db.items) == 1 and len(db.events) == 1


def test_stock_out_uses_only_lots_with_same_name_and_no_ingredient():
    db = FakeDB(lots=[("ingredient:milk", 3, "개", None)])
    repo, db, _ = make_repo(db=db)
    repo.apply_capture("c1", [entry("user_1", 2, ["R,1", "R,1"]), entry("user_3", 1)], [])
    res, _ = repo.apply_capture("c2", [], [entry("user_1", 1, ["R,1"])])
    assert res[0]["ok"]
    assert db.qty() == {"ingredient:milk": 3, "name:치이카와 푸딩": 1, "name:엄마 반찬": 1}
    short, _ = repo.apply_capture("c3", [], [entry("user_3", 2)])
    assert short[0]["ok"] is False and short[0]["kind"] == "mismatch" and short[0]["name"] == "엄마 반찬"
    assert db.qty()["name:엄마 반찬"] == 1 and len(db.events) == 3                # 모자라면 아무것도 쓰지 않음


def test_user_name_that_exists_in_catalog_uses_ingredient_id():
    repo, db, _ = make_repo()
    res, _ = repo.apply_capture("c1", [entry("user_2", 1)], [])                   # '우유' 는 재료 목록에 있음
    assert res[0]["ok"] and res[0]["ingredient_id"] == "ingredient:milk" and "name" not in res[0]
    assert db.items[0]["ingredient_id"] == "ingredient:milk"


def test_current_stock_lists_named_lot_by_name():
    repo, db, _ = make_repo()
    repo.apply_capture("c1", [entry("user_1", 1, ["L,1"])], [])
    (row,) = repo.get_current_stock()
    assert row["ingredient_id"] is None and row["ingredient_name"] == "치이카와 푸딩" and row["slot"] == "L1"
    assert repo.count_stock() == {}                                               # '개' 재고 비교는 재료 ID 있는 것만
