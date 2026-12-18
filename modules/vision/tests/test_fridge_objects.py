"""냉장고 디스플레이용 객체 crop 목록 (kini_private.fridges.latest_objects, 사진은 latest_photo 처럼 Storage 경로) — 가짜 DB·가짜 Storage.

  python -m pytest tests/test_fridge_objects.py -q

실제 LG_KINI·Storage 에 접속하지 않음. 촬영 폴더는 tmp_path.
"""
import os

import cv2
import numpy as np
import pytest

import config
import supabase_sync as ss
from db import repository as R
from fake_pg import ACC, FRIDGE, OTHER_FRIDGE, FakeDB, make_repo, result
from test_fridge_photo import FakeStorage

T0 = 1_797_000_000


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(config, "FRIDGE_PHOTO_ENABLED", False)        # 이 파일은 객체 목록만 봄
    monkeypatch.setattr(config, "FRIDGE_OBJECTS_ENABLED", True)
    monkeypatch.setattr(config, "FRIDGE_PHOTO_BUCKET", "fridge-photos")
    logs = []
    repo, db, _ = make_repo(db=FakeDB(), logs=logs)
    worker = ss.Worker(repo, logs.append, alert=lambda a: None, review=lambda r: None)
    worker._storage = FakeStorage()
    return worker, db, logs


def shot(cid, t, w=400, h=800):
    d = config.CAPTURE_DIR / cid
    d.mkdir(parents=True, exist_ok=True)
    f = d / "after.jpg"
    cv2.imwrite(str(f), np.full((h, w, 3), 128, np.uint8))
    os.utime(f, (t, t))
    return cid


def boxes(*specs):
    """(side, item_id, name, change, box[, is_new, track_id]) → result["boxes"] 항목."""
    out = []
    for s, i, n, c, b, *rest in specs:
        e = {"side": s, "item_id": i, "name": n, "change": c, "box": list(b), "conf": 0.5}
        if rest:
            e["is_new"], e["track_id"] = rest[0], rest[1]
        out.append(e)
    return out


def res(cid, bx):
    return {**result(cid), "boxes": bx}


def test_unknown_and_known_after_boxes_are_cropped_like_latest_photo(env):
    worker, db, logs = env
    cid = shot("cap-1", T0)
    worker._update_fridge_objects(cid, res(cid, boxes(
        ("after", "milk", "우유", "kept", (10, 10, 110, 210)),
        ("after", None, "Unknown", "added", (200, 300, 300, 500)),
        ("before", "egg", "계란", "removed", (50, 50, 90, 90)),          # 꺼낸 물체는 냉장고 안에 없으므로 제외
    )))
    data = db.objects[(ACC, FRIDGE)]
    assert set(data) == {"bucket", "capture_id", "captured_at", "count", "unknown_count", "new_unknown_count", "objects"}
    assert data["bucket"] == "fridge-photos" and data["capture_id"] == cid and data["captured_at"].endswith("+00:00")
    assert data["count"] == 2 and data["unknown_count"] == 1
    first, second = data["objects"]
    assert first["unknown"] is True and first["item_id"] is None and first["name"] is None   # Unknown 먼저
    assert first["ingredient_id"] is None and first["change"] == "added" and first["object_id"] == f"{cid}#1"
    assert second["unknown"] is False and second["item_id"] == "milk" and second["name"] == "우유"
    assert first["bucket"] == "fridge-photos" and first["path"] == f"{FRIDGE}/{cid}/obj_1.jpg"   # latest_photo 와 같은 형식
    assert second["path"] == f"{FRIDGE}/{cid}/obj_0.jpg"
    assert not {"box", "image", "image_size"} & set(first)                                   # 좌표·base64 없음
    store = worker._storage.objects
    assert set(store) == {("fridge-photos", o["path"]) for o in data["objects"]}
    img = cv2.imdecode(np.frombuffer(store[("fridge-photos", first["path"])], np.uint8), cv2.IMREAD_COLOR)
    assert img is not None and img.shape[0] > 200 and img.shape[1] > 100                    # 여백 포함 crop
    assert db.events == [] and db.items == []                                                 # 재고 원장에는 쓰지 않음
    assert (ACC, OTHER_FRIDGE) not in db.objects


def test_big_crop_is_shrunk(env):
    worker, db, _ = env
    cid = shot("big", T0, w=1080, h=1920)
    worker._update_fridge_objects(cid, res(cid, boxes(("after", None, "U", "added", (0, 0, 1080, 1920)))))
    raw = worker._storage.objects[("fridge-photos", f"{FRIDGE}/{cid}/obj_0.jpg")]
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    assert max(img.shape[:2]) == config.FRIDGE_OBJECTS_MAX_SIDE


def test_new_capture_replaces_list_and_removes_previous_crops(env):
    worker, db, _ = env
    worker._update_fridge_objects("a", res(shot("a", T0), boxes(("after", None, "Unknown", "added", (0, 0, 50, 50)))))
    worker._update_fridge_objects("b", res(shot("b", T0 + 60), boxes(("after", "milk", "우유", "kept", (0, 0, 50, 50)))))
    assert db.objects[(ACC, FRIDGE)]["capture_id"] == "b"
    assert set(worker._storage.objects) == {("fridge-photos", f"{FRIDGE}/b/obj_0.jpg")}


def test_late_older_capture_does_not_overwrite(env):
    worker, db, _ = env
    worker._update_fridge_objects("new", res(shot("new", T0 + 60), boxes(("after", None, "U", "added", (0, 0, 50, 50)))))
    worker._update_fridge_objects("old", res(shot("old", T0), boxes(("after", None, "U", "added", (0, 0, 50, 50)))))
    assert db.objects[(ACC, FRIDGE)]["capture_id"] == "new"
    assert set(worker._storage.objects) == {("fridge-photos", f"{FRIDGE}/new/obj_0.jpg")}   # 늦게 온 촬영 사진은 지움


def test_empty_fridge_writes_empty_list(env):
    worker, db, _ = env
    worker._update_fridge_objects("e", res(shot("e", T0), []))
    assert db.objects[(ACC, FRIDGE)]["objects"] == [] and db.objects[(ACC, FRIDGE)]["count"] == 0


def test_missing_column_turns_feature_off_once(env):
    worker, db, logs = env
    db.objects_column = False
    b = boxes(("after", None, "U", "added", (0, 0, 50, 50)))
    worker._update_fridge_objects("a", res(shot("a", T0), b))
    worker._update_fridge_objects("b", res(shot("b", T0 + 60), b))
    assert sum("latest_objects 컬럼 없음" in m for m in logs) == 1
    assert worker._storage.objects == {}                                              # 올린 사진도 정리
    assert db.items == [] and db.events == []


def test_upload_failure_skips_db_and_disabled_setting_does_nothing(env, monkeypatch):
    worker, db, logs = env
    worker._storage.fail_upload = True
    b = boxes(("after", None, "U", "added", (0, 0, 50, 50)))
    worker._update_fridge_objects("a", res(shot("a", T0), b))
    assert db.objects == {} and any("객체 사진 업로드 실패" in m for m in logs)
    monkeypatch.setattr(config, "FRIDGE_OBJECTS_ENABLED", False)
    worker._storage.fail_upload = False
    worker._storage.calls.clear()
    worker._update_fridge_objects("b", res(shot("b", T0 + 60), b))
    assert worker._storage.calls == [] and db.objects == {}


def test_needs_name_only_for_unknown_entering_first_time(env):
    worker, db, _ = env
    cid = shot("n1", T0)
    worker._update_fridge_objects(cid, res(cid, boxes(
        ("after", None, "Unknown", "added", (0, 0, 50, 50), True, 7),          # 처음 들어온 Unknown → 팝업
        ("after", None, "Unknown", "added", (100, 0, 150, 50), False, 3),      # 다른 칸에서 옮겨 온 Unknown → 팝업 없음
        ("after", None, "Unknown", "kept", (200, 0, 250, 50), False, 4),       # 그대로
        ("after", "milk", "우유", "added", (300, 0, 350, 50), True, 8),          # 이름 있는 새 물체
    )))
    data = db.objects[(ACC, FRIDGE)]
    by_track = {o["track_id"]: o for o in data["objects"]}
    assert by_track[7]["needs_name"] is True and by_track[7]["is_new"] is True
    assert by_track[3]["needs_name"] is False and by_track[4]["needs_name"] is False
    assert by_track[8]["is_new"] is True and by_track[8]["needs_name"] is False
    assert data["new_unknown_count"] == 1 and data["unknown_count"] == 3


def test_old_results_without_is_new_fall_back_to_change(env):
    worker, db, _ = env
    worker._update_fridge_objects("o", res(shot("o", T0), boxes(("after", None, "U", "added", (0, 0, 50, 50)),
                                                               ("after", None, "U", "kept", (100, 0, 150, 50)))))
    flags = sorted((o["change"], o["needs_name"], o["track_id"]) for o in db.objects[(ACC, FRIDGE)]["objects"])
    assert flags == [("added", True, None), ("kept", False, None)]


def test_rejected_capture_does_not_change_objects(env):
    worker, db, _ = env
    shot("c0", T0)
    worker.run({"type": "capture", "decision": None, "decided": "reject",
                "result": res("c0", boxes(("after", None, "U", "added", (0, 0, 50, 50))))})
    assert db.objects == {}


def test_record_job_writes_objects_but_not_inventory(env):
    worker, db, _ = env
    shot("c1", T0)
    worker.run({"type": "capture", "decision": None,
                "result": res("c1", boxes(("after", None, "U", "added", (0, 0, 50, 50))))})
    assert db.objects[(ACC, FRIDGE)]["unknown_count"] == 1
    assert db.events == [] and db.items == []


def test_set_latest_objects_rules(env):
    worker, db, _ = env
    repo = worker.repo
    with pytest.raises(R.DbError) as e:
        repo.set_latest_objects({"capture_id": "c", "captured_at": "2026-12-10T00:00:00+00:00", "objects": []})  # bucket 빠짐
    assert e.value.kind == "invalid"
    assert R.SQL_SET_OBJECTS in R.WRITE_SQL and R.SQL_SET_OBJECTS not in R.READER_SQL
    other, _, _ = make_repo(db=db, account_id=ACC, fridge_id="ed825bff-0000-4000-8000-000000000004")
    with pytest.raises(R.DbError) as e:
        other.set_latest_objects({"bucket": "b", "capture_id": "d", "captured_at": "2026-12-11T00:00:00+00:00",
                                  "objects": []})
    assert e.value.kind == "missing_item"
