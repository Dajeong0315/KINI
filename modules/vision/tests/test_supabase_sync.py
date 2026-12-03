"""supabase_sync(InventorySync)·점검 도구 시험 — 가짜 연결로 (실제 LG_KINI 에 접속하지 않음).

  python -m pytest tests/test_supabase_sync.py -q

연결 실패 → 대기열(state/db_outbox.jsonl) → 재전송, 예전 형식 대기열 → legacy 파일, 시작 재고 맞추기(manual),
확인 필요·재료 목록에 없음 알림, 설정 누락 시 연동 끔, 점검 도구가 DB 를 바꾸지 않는지.
"""
import json

import pytest

import config
import supabase_sync as ss
from db import repository as R
from fake_pg import ACC, FRIDGE, OTHER_FRIDGE, FakeConn, FakeDB, make_repo, result

PASSWORD = "Sync_Pw!@#TEST_ONLY"


# ---------------------------------------------------------------------------
# 0. 칸 계산 (2×2)
# ---------------------------------------------------------------------------
def test_location_of_uses_two_columns():
    try:
        from vision import location_of
    except ImportError:               # cv2 등이 없는 환경
        pytest.skip("vision 모듈을 불러올 수 없음")
    shape = (540, 960, 3)
    assert location_of([0, 0, 100, 100], shape) == "L,1"        # 왼쪽 위 = 1 (위 칸)
    assert location_of([380, 400, 470, 500], shape) == "L,2"    # 가운데보다 조금 왼쪽 아래
    assert location_of([490, 400, 590, 500], shape) == "R,2"    # 가운데보다 조금 오른쪽 아래 (C 없음)
    assert location_of([887, 0, 960, 100], shape) == "R,1"


# ---------------------------------------------------------------------------
# 1. InventorySync
# ---------------------------------------------------------------------------
@pytest.fixture
def sync(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_OLD_QUEUE_FILE", tmp_path / "old_queue.jsonl")
    monkeypatch.setattr(config, "SUPABASE_CONFIRM_MODE", "local")
    monkeypatch.setattr(config, "DB_PASSWORD", PASSWORD)
    logs = []
    repo, db, _ = make_repo(db=FakeDB(stock=[("ingredient:chicken", 1, None), ("ingredient:broccoli", 1, None)]),
                            logs=logs)
    s = ss.InventorySync(log=logs.append, repo=repo, outbox=tmp_path / "state" / "db_outbox.jsonl")
    s.fake_db, s.logs = db, logs
    yield s
    s.close()
    assert not any(PASSWORD in m for m in logs)


def test_record_then_confirm_is_idempotent(sync):
    db = sync.fake_db
    r = result("c1", added=[("milk", 1, ["L,1"])], removed=[("broccoli", 1)])
    sync.record(r).result()
    assert len(db.stock_event) == 2 and "ingredient:milk" not in db.qty()
    sync.decide(r, "confirm").result()
    assert db.qty() == {"ingredient:milk": 1, "ingredient:chicken": 1}
    sync.decide(r, "confirm").result()                                        # 재전송 → 두 번 반영 안 함
    assert db.qty()["ingredient:milk"] == 1 and sync.outbox_count() == 0 and len(db.stock_event) == 2


def test_offline_queues_and_resends_in_order(sync):
    db = sync.fake_db
    db.down = True
    r = result("c1", added=[("apple", 2, ["L,1", "L,1"])])
    assert sync.record(r).result() == 1
    assert sync.decide(r, "confirm").result() == 2                            # 시연 루프는 멈추지 않고 대기열에 쌓임
    assert sync.outbox_count() == 2 and any("DB 저장 대기 중 2건" in m for m in sync.logs)
    lines = sync.outbox.read_text(encoding="utf-8")
    assert PASSWORD not in lines and all(json.loads(x)["v"] == ss.JOB_VERSION for x in lines.splitlines())
    db.down = False
    assert sync.flush() == 0                                                  # 다시 연결 → 순서대로 전송
    assert db.qty()["ingredient:apple"] == 2 and not sync.outbox.exists()


def test_next_capture_sends_queued_first(sync):
    db = sync.fake_db
    db.down = True
    sync.record(result("c1", added=[("egg", 1)])).result()
    db.down = False
    sync.record(result("c2", added=[("milk", 1)])).result()                   # 다음 촬영 때 예전 것부터
    assert [e["capture_id"] for e in db.stock_event] == ["c1", "c2"] and sync.outbox_count() == 0


def test_mismatch_alert_keeps_pending(sync):
    r = result("c1", removed=[("chicken", 3)])
    sync.record(r).result()
    sync.decide(r, "confirm").result()
    alerts = sync.pop_alerts()
    assert len(alerts) == 1 and alerts[0]["type"] == "mismatch" and alerts[0]["ingredient_id"] == "ingredient:chicken"
    assert alerts[0]["needs_confirmation"] and "stock mismatch" in alerts[0]["reason"]
    assert sync.fake_db.qty()["ingredient:chicken"] == 1 and sync.fake_db.stock_event[0]["status"] == "pending"
    assert sync.outbox_count() == 0 and sync.pop_alerts() == []               # 확인 필요는 재전송 대상이 아님


def test_unmapped_alert_once_and_not_stored(sync):
    r = result("c1", added=[("pkg_abc", 1, ["R,1"], "비비고 왕교자"), ("apple", 1)])
    sync.record(r).result()
    sync.decide(r, "confirm").result()
    alerts = sync.pop_alerts()
    assert [a["type"] for a in alerts] == ["unmapped"]
    assert alerts[0]["items"] == [{"item_id": "pkg_abc", "name": "비비고 왕교자", "quantity": 1, "reason": "재료 목록에 없음"}]
    assert [e["ingredient_id"] for e in sync.fake_db.stock_event] == ["ingredient:apple"]


def test_ipad_mode_only_records(sync):
    sync.confirm_here = False
    r = result("c1", added=[("milk", 1)])
    sync.record(r).result()
    assert sync.decide(r, "confirm") is None and sync.fake_db.stock_event[0]["status"] == "pending"


@pytest.mark.parametrize("kind", ["permission", "missing_schema", "config"])
def test_config_or_permission_error_keeps_queue(sync, kind):
    """권한·설정·스키마 문제는 작업을 버리지 않고 대기열에 둠 (고친 뒤 flush)."""
    real = sync.repo._ids

    def broken():
        raise R.DbError(kind, "시험용 오류")
    sync.repo._ids = broken
    sync.record(result("c1", added=[("apple", 1)])).result()
    assert sync.outbox_count() == 1 and any("설정·DB 를 고친 뒤" in m for m in sync.logs)
    sync.repo._ids = real
    assert sync.flush() == 0 and [e["capture_id"] for e in sync.fake_db.stock_event] == ["c1"]


def test_invalid_data_job_is_skipped_not_queued(sync):
    sync.fake_db.ingredients.append({"id": "ingredient:zz", "name": "가짜", "details": {"대표코드": "zz"}, "category": ""})
    sync.record(result("c1", added=[("zz", 1)])).result()        # 매핑은 됐지만 INSERT 직전에 재료가 사라진 경우
    sync.fake_db.ingredients.pop()
    sync.fake_db.stock_event.clear()
    sync.record(result("c2", added=[("zz", 1)])).result()        # 캐시된 매핑 → 외래키 위반 → 건너뜀
    assert sync.outbox_count() == 0 and any("작업 건너뜀" in m and "재료 ID 또는 냉장고 ID" in m for m in sync.logs)


def test_baseline_manual_events_match_camera_and_do_not_duplicate(sync):
    db = sync.fake_db                                     # DB: 닭고기 1, 브로콜리 1
    sync.need_baseline = True
    before = {k: 0 for k in config.ITEMS} | {"orange": 3, "milk": 1, "banana": 1}
    r = result("cap-1", removed=[("orange", 1, ["R,1"])], before=before,
               before_locations={"orange": ["R,1", "R,1", "R,2"], "milk": ["L,2"]})
    sync.record(r).result()
    manual = [e for e in db.stock_event if e["source"] == "manual"]
    assert {e["capture_id"] for e in manual} == {"cap-1:baseline"}
    assert all(e["status"] == "confirmed" for e in manual)
    # 카메라가 0개로 본 닭고기·브로콜리 → 0, 오렌지 3(R1 2, R2 1)·우유 1(L2)
    assert db.qty() == {"ingredient:orange": 3, "ingredient:milk": 1}
    assert sorted((s["loc_x"], s["loc_y"]) for s in db.fridge_stock
                  if s["ingredient_id"] == "ingredient:orange" and s["date_out"] is None) == [("R", 1), ("R", 1), ("R", 2)]
    assert any("시작 재고" in m and "banana" in m for m in sync.logs)          # 바나나는 재료 목록에 없음
    vision = [e for e in db.stock_event if e["capture_id"] == "cap-1"]
    assert [(e["ingredient_id"], e["delta_qty"], e["status"]) for e in vision] == [("ingredient:orange", -1, "pending")]
    n = len(db.stock_event)
    sync.worker.run(sync._job(type="baseline", capture_id="cap-1:baseline", before=before, locations={}, names={}))
    assert len(db.stock_event) == n                                           # 다시 보내도 늘지 않음


def test_legacy_outbox_jobs_are_moved_not_sent(tmp_path, monkeypatch):
    outbox = tmp_path / "state" / "db_outbox.jsonl"
    outbox.parent.mkdir()
    old_job = {"type": "capture", "result": result("old1", added=[("egg", 1)]), "decision": None}
    old_baseline = {"type": "baseline", "before": {"egg": 1}, "locations": {}}
    new_job = {"v": ss.JOB_VERSION, "fridge_id": FRIDGE, "type": "capture",
               "result": result("new1", added=[("egg", 1)]), "decision": None}
    outbox.write_text("".join(json.dumps(j, ensure_ascii=False) + "\n" for j in (old_job, new_job, old_baseline)),
                      encoding="utf-8")
    older = tmp_path / "captures" / "supabase_queue.jsonl"
    older.parent.mkdir()
    older.write_text(json.dumps(old_job) + "\n", encoding="utf-8")
    monkeypatch.setattr(config, "SUPABASE_OLD_QUEUE_FILE", older)
    logs = []
    repo, db, _ = make_repo()
    s = ss.InventorySync(log=logs.append, repo=repo, outbox=outbox)
    legacy = outbox.with_name("db_outbox_legacy.jsonl")
    assert legacy.exists() and len(legacy.read_text(encoding="utf-8").splitlines()) == 3 and not older.exists()
    assert s.outbox_count() == 1 and any("예전 형식" in m for m in logs)
    s.flush()
    assert [e["capture_id"] for e in db.stock_event] == ["new1"]               # 예전 작업은 보내지 않음
    s.close()


def test_jobs_for_other_fridge_go_to_legacy(tmp_path):
    outbox = tmp_path / "db_outbox.jsonl"
    job = {"v": ss.JOB_VERSION, "fridge_id": OTHER_FRIDGE, "type": "capture",
           "result": result("x1", added=[("egg", 1)]), "decision": None}
    outbox.write_text(json.dumps(job) + "\n", encoding="utf-8")
    repo, db, _ = make_repo()
    s = ss.InventorySync(log=lambda m: None, repo=repo, outbox=outbox)
    assert s.flush() == 0 and db.stock_event == []
    assert "x1" in outbox.with_name("db_outbox_legacy.jsonl").read_text(encoding="utf-8")
    s.close()


@pytest.mark.parametrize("missing", ["DB_PASSWORD", "SUPABASE_ACCOUNT_ID", "SUPABASE_FRIDGE_ID", "BAD_FRIDGE"])
def test_sync_disabled_with_clear_log_when_settings_missing(monkeypatch, missing):
    vals = {"DB_HOST": "pooler.example.test", "DB_USER": "u", "DB_PASSWORD": PASSWORD,
            "SUPABASE_ACCOUNT_ID": ACC, "SUPABASE_FRIDGE_ID": FRIDGE}
    if missing == "BAD_FRIDGE":
        vals["SUPABASE_FRIDGE_ID"] = "fridge-1"
    else:
        vals[missing] = ""
    for k, v in vals.items():
        monkeypatch.setattr(config, k, v)
    monkeypatch.setattr(config, "VISION_ALLOW_LEGACY_SUPABASE_WRITE", True)
    monkeypatch.setattr(config, "SUPABASE_URL", "")
    monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", "")                     # Data API 키 없이도 동작
    logs = []
    s = ss.InventorySync(log=logs.append)
    assert not s.enabled and s.record(result("c1")) is None and s.outbox_count() == 0 and s.flush() == 0
    assert "DB 연동 끔" in logs[0] and (missing if missing != "BAD_FRIDGE" else "SUPABASE_FRIDGE_ID(uuid 형식 아님)") in logs[0]
    assert PASSWORD not in logs[0]


def test_sync_enabled_without_supabase_keys(monkeypatch, tmp_path):
    for k, v in {"DB_HOST": "pooler.example.test", "DB_USER": "u", "DB_PASSWORD": PASSWORD,
                 "SUPABASE_ACCOUNT_ID": ACC, "SUPABASE_FRIDGE_ID": FRIDGE, "SUPABASE_URL": "", "SUPABASE_SECRET_KEY": "",
                 "SUPABASE_OLD_QUEUE_FILE": tmp_path / "old.jsonl", "VISION_ALLOW_LEGACY_SUPABASE_WRITE": True}.items():
        monkeypatch.setattr(config, k, v)
    logs = []
    s = ss.InventorySync(log=logs.append, outbox=tmp_path / "db_outbox.jsonl")
    try:
        assert s.enabled and "pooler.example.test:5432" in logs[0] and PASSWORD not in " ".join(logs)
    finally:
        s.close()                                                              # 연결을 만들지 않았으므로 접속 없음


def test_settings_alone_never_enable_db_writes(monkeypatch, tmp_path):
    """팀 안전장치: 접속 정보가 모두 있어도 VISION_ALLOW_LEGACY_SUPABASE_WRITE=1 이 아니거나
    KINI 후보 확인 API(KINI_API_URL·KINI_A_API_URL)를 쓰는 중이면 연동하지 않음."""
    for k, v in {"DB_HOST": "pooler.example.test", "DB_USER": "u", "DB_PASSWORD": PASSWORD,
                 "SUPABASE_ACCOUNT_ID": ACC, "SUPABASE_FRIDGE_ID": FRIDGE,
                 "SUPABASE_OLD_QUEUE_FILE": tmp_path / "old.jsonl"}.items():
        monkeypatch.setattr(config, k, v)
    logs = []
    assert not ss.InventorySync(log=logs.append, outbox=tmp_path / "o.jsonl").enabled
    assert "VISION_ALLOW_LEGACY_SUPABASE_WRITE=1" in logs[0]
    monkeypatch.setattr(config, "VISION_ALLOW_LEGACY_SUPABASE_WRITE", True)
    for name in ("KINI_API_URL", "KINI_A_API_URL"):
        monkeypatch.setenv(name, "http://127.0.0.1:5101")
        assert not ss.InventorySync(log=logs.append, outbox=tmp_path / "o.jsonl").enabled
        assert name in logs[-1]
        monkeypatch.delenv(name)
    s = ss.InventorySync(log=logs.append, outbox=tmp_path / "o.jsonl")
    assert s.enabled
    s.close()


def test_photo_upload_failure_does_not_block_events(sync, monkeypatch):
    monkeypatch.setattr(config, "UPLOAD_PHOTOS", True)
    monkeypatch.setattr(config, "SUPABASE_URL", "")
    sync.record(result("c1", added=[("apple", 1)])).result()
    assert len(sync.fake_db.stock_event) == 1 and any("사진 업로드 실패" in m for m in sync.logs)


# ---------------------------------------------------------------------------
# 2. 점검 도구 (tools/check_supabase.py) — 읽기 전용, 쓰기·함수 호출 없음
# ---------------------------------------------------------------------------
def _check_tool():
    import check_supabase as cs
    cs.ROWS.clear()
    return cs


def test_check_tool_reads_only_and_reports_mapping(monkeypatch):
    cs = _check_tool()
    monkeypatch.setattr(config, "SUPABASE_ACCOUNT_ID", ACC)
    monkeypatch.setattr(config, "SUPABASE_FRIDGE_ID", FRIDGE)
    db = FakeDB()
    ok = cs.read_checks(FakeConn(db, read_only=True))
    rows = {r[0]: r for r in cs.ROWS}
    assert ok is True, cs.ROWS
    assert rows["가구·냉장고 ID → kini_private.fridges"][1] == "정상"
    assert rows["함수 kini_private.confirm_stock_event"][1] == "정상"
    assert "apple→ingredient:apple" in rows["재료 ID 매핑 성공"][2] and "milk→ingredient:milk" in rows["재료 ID 매핑 성공"][2]
    assert "lemon" in rows["재료 ID 매핑 실패 (DB 에 쓰지 않음)"][2]
    sent = db.sqls()
    assert all(s.lstrip().lower().startswith(("select", "show")) for s in sent)
    assert not any("confirm_stock_event(" in s or "reject_stock_event(" in s for s in sent)
    assert db.stock_event == [] and db.fridge_stock == []
    cs.ROWS.clear()


def test_check_tool_flags_wrong_ids_and_writable_connection(monkeypatch):
    cs = _check_tool()
    monkeypatch.setattr(config, "SUPABASE_ACCOUNT_ID", ACC)
    monkeypatch.setattr(config, "SUPABASE_FRIDGE_ID", "f5dc893a-0000-4000-8000-00000000ffff")
    assert cs.read_checks(FakeConn(FakeDB(), read_only=True)) is False
    assert any(r[0].startswith("가구·냉장고 ID") and r[1] == "실패" for r in cs.ROWS)
    cs.ROWS.clear()
    assert cs.read_checks(FakeConn(FakeDB(), read_only=False)) is False      # 읽기 전용이 아니면 바로 실패
    cs.ROWS.clear()


def test_check_tool_without_password_does_not_connect(capsys):
    cs = _check_tool()
    assert cs.main() == 1                                                     # conftest 가 접속을 막음 → 접속 시도도 없음
    out = capsys.readouterr().out
    assert "점검 불가" in out and "DB_PASSWORD" in out
