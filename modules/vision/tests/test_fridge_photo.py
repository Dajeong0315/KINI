"""원격 보기용 '최근 문 닫힘 이후 내부 사진' (kini_private.fridges.latest_photo + Storage) — 가짜 DB·가짜 Storage.

  python -m pytest tests/test_fridge_photo.py -q

실제 LG_KINI·Storage 에 접속하지 않음. 촬영 폴더는 tmp_path.
"""
import os

import pytest

import config
import supabase_sync as ss
from db import repository as R
from fake_pg import ACC, FRIDGE, OTHER_FRIDGE, FakeDB, make_repo, result


class FakeBucket:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def upload(self, path, data, opts):
        if self.store.fail_upload:
            raise ConnectionError("upload failed")
        self.store.objects[(self.name, path)] = data
        self.store.calls.append(("upload", self.name, path))

    def remove(self, paths):
        for p in paths:
            self.store.objects.pop((self.name, p), None)
            self.store.calls.append(("remove", self.name, p))


class FakeStorage:
    def __init__(self):
        self.objects, self.calls, self.fail_upload = {}, [], False

    def from_(self, bucket):
        return FakeBucket(self, bucket)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(config, "FRIDGE_PHOTO_ENABLED", True)
    monkeypatch.setattr(config, "FRIDGE_PHOTO_BUCKET", "fridge-photos")
    logs = []
    repo, db, _ = make_repo(db=FakeDB(), logs=logs)
    worker = ss.Worker(repo, logs.append, alert=lambda a: None, review=lambda r: None)
    worker._storage = FakeStorage()
    return worker, db, logs


def shot(cid, t):
    """촬영 폴더에 after.jpg 를 만들고 촬영 시각(파일 시각)을 t(epoch 초)로."""
    d = config.CAPTURE_DIR / cid
    d.mkdir(parents=True, exist_ok=True)
    f = d / "after.jpg"
    f.write_bytes(b"\xff\xd8jpeg-" + cid.encode())
    os.utime(f, (t, t))
    return cid


T0 = 1_797_000_000           # 2026-12 근처


def test_each_capture_replaces_latest_photo_and_removes_previous(env):
    worker, db, logs = env
    store = worker._storage
    worker._update_fridge_photo(shot("cap-1", T0))
    p1 = db.photos[(ACC, FRIDGE)]
    assert p1["bucket"] == "fridge-photos" and p1["path"] == f"{FRIDGE}/cap-1.jpg" and p1["capture_id"] == "cap-1"
    assert p1["captured_at"].endswith("+00:00")
    worker._update_fridge_photo(shot("cap-2", T0 + 60))
    assert db.photos[(ACC, FRIDGE)]["path"] == f"{FRIDGE}/cap-2.jpg"
    assert set(store.objects) == {("fridge-photos", f"{FRIDGE}/cap-2.jpg")}             # 이전 사진은 지움
    assert (ACC, OTHER_FRIDGE) not in db.photos                                       # 다른 냉장고는 그대로
    assert any("냉장고 최근 사진 갱신" in m for m in logs)


def test_late_older_capture_does_not_overwrite_newer_photo(env):
    worker, db, logs = env
    worker._update_fridge_photo(shot("new", T0 + 60))
    worker._update_fridge_photo(shot("old", T0))                                      # 대기열에서 늦게 온 예전 촬영
    assert db.photos[(ACC, FRIDGE)]["capture_id"] == "new"
    assert set(worker._storage.objects) == {("fridge-photos", f"{FRIDGE}/new.jpg")}  # 방금 올린 예전 사진은 지움


def test_missing_column_turns_feature_off_once_without_touching_inventory(env):
    worker, db, logs = env
    db.photo_column = False                                                           # 마이그레이션 전
    worker._update_fridge_photo(shot("cap-1", T0))
    worker._update_fridge_photo(shot("cap-2", T0 + 60))
    assert sum("latest_photo 컬럼 없음" in m for m in logs) == 1
    assert worker._storage.objects == {}                                              # 올린 사진도 정리
    assert [c[0] for c in worker._storage.calls] == ["upload", "remove"]              # 두 번째는 시도 안 함
    assert db.items == [] and db.events == []


def test_missing_storage_keys_turns_feature_off_without_db_write(env, monkeypatch):
    worker, db, logs = env
    worker._storage = None
    monkeypatch.setattr(config, "SUPABASE_URL", "")
    monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", "")
    worker._update_fridge_photo(shot("cap-1", T0))
    worker._update_fridge_photo(shot("cap-2", T0 + 60))
    assert sum("원격 보기 꺼짐" in m for m in logs) == 1
    assert db.photos == {} and not any(c[2] == R.SQL_SET_PHOTO for c in db.calls)


def test_upload_failure_skips_db_and_disabled_setting_does_nothing(env, monkeypatch):
    worker, db, logs = env
    worker._storage.fail_upload = True
    worker._update_fridge_photo(shot("cap-1", T0))
    assert db.photos == {} and any("업로드 실패" in m for m in logs)
    monkeypatch.setattr(config, "FRIDGE_PHOTO_ENABLED", False)
    worker._storage.fail_upload = False
    worker._update_fridge_photo(shot("cap-2", T0 + 60))
    assert worker._storage.calls == [] and db.photos == {}


def test_record_updates_photo_before_any_confirmation(env, tmp_path):
    worker, db, logs = env
    shot("c1", T0)
    worker.run({"type": "result", "result": result("c1", added=[("milk", 1, ["L,1"])])})   # 인식 직후 (y/n 전)
    assert db.photos[(ACC, FRIDGE)]["capture_id"] == "c1"
    assert db.events == [] and db.items == []                                         # 재고 원장에는 쓰지 않음


def test_set_latest_photo_rules(env):
    worker, db, _ = env
    repo = worker.repo
    with pytest.raises(R.DbError) as e:
        repo.set_latest_photo({"bucket": "b", "path": "p"})                           # 키 빠짐
    assert e.value.kind == "invalid"
    ok, prev = repo.set_latest_photo({"bucket": "b", "path": "p", "capture_id": "c", "captured_at": "2026-12-10T00:00:00+00:00",
                                      "extra": "버림"})
    assert ok and prev is None and set(db.photos[(ACC, FRIDGE)]) == set(R.PHOTO_KEYS)
    assert R.SQL_SET_PHOTO in R.WRITE_SQL and R.SQL_SET_PHOTO not in R.READER_SQL     # 읽기 전용 연결로는 못 씀
    other, _, _ = make_repo(db=db, account_id=ACC, fridge_id="ed825bff-0000-4000-8000-000000000004")
    with pytest.raises(R.DbError) as e:                                               # 남의 냉장고 (이 가구 아님)
        other.set_latest_photo({"bucket": "b", "path": "q", "capture_id": "d", "captured_at": "2026-12-11T00:00:00+00:00"})
    assert e.value.kind == "missing_item"
