"""supabase_sync(InventorySync)·점검 도구 시험 — 가짜 연결로 (실제 LG_KINI 에 접속하지 않음).

  python -m pytest tests/test_supabase_sync.py -q

후보 단계는 DB 에 쓰지 않음 → 반영(confirm) 때만 원장에 한 번, 거절은 쓰지 않음, 연결 실패 → 대기열 → 재전송,
예전 형식(stock_event 시절) 대기열 → legacy 파일, 확인 필요·재료 목록에 없음 알림과 확인 파일,
시작 재고는 비교만, 설정 누락 시 연동 끔, 점검 도구가 DB 를 바꾸지 않는지.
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
        from recognition import location_of
    except ImportError:               # cv2 등이 없는 환경
        pytest.skip("vision 모듈을 불러올 수 없음")
    shape = (540, 960, 3)
    assert location_of([0, 0, 100, 100], shape) == "L,2"        # 왼쪽 위 = 2 (위 칸 = 2층)
    assert location_of([380, 400, 470, 500], shape) == "L,1"    # 가운데보다 조금 왼쪽 아래 (아래 칸 = 1층)
    assert location_of([490, 400, 590, 500], shape) == "R,1"    # 가운데보다 조금 오른쪽 아래 (C 없음)
    assert location_of([887, 0, 960, 100], shape) == "R,2"


# ---------------------------------------------------------------------------
# 1. InventorySync
# ---------------------------------------------------------------------------
@pytest.fixture
def sync(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_OLD_QUEUE_FILE", tmp_path / "old_queue.jsonl")
    monkeypatch.setattr(config, "SUPABASE_CONFIRM_MODE", "local")
    monkeypatch.setattr(config, "DB_PASSWORD", PASSWORD)
    logs = []
    repo, db, _ = make_repo(db=FakeDB(lots=[("ingredient:chicken", 1, "개", None),
                                            ("ingredient:broccoli", 1, "개", None)]), logs=logs)
    s = ss.InventorySync(log=logs.append, repo=repo, outbox=tmp_path / "state" / "db_outbox.jsonl")
    s.fake_db, s.logs = db, logs
    yield s
    s.close()
    assert not any(PASSWORD in m for m in logs)
    if s.review_file.exists():
        assert PASSWORD not in s.review_file.read_text(encoding="utf-8")


def _review(sync):
    if not sync.review_file.exists():
        return []
    return [json.loads(x) for x in sync.review_file.read_text(encoding="utf-8").splitlines()]


def test_record_writes_nothing_then_confirm_applies_once(sync):
    db = sync.fake_db
    r = result("c1", added=[("milk", 1, ["L,1"])], removed=[("broccoli", 1)])
    sync.record(r).result()
    assert db.events == [] and len(db.items) == 2                             # 후보 단계: DB 에 쓰지 않음
    assert not any(c[2] in R.WRITE_SQL for c in db.calls)
    sync.decide(r, "confirm").result()
    assert db.qty() == {"ingredient:milk": 1, "ingredient:chicken": 1}
    assert [(e["event_type"], e["source"], e["status"]) for e in db.events] == \
        [("stock_in", "vision", "applied"), ("stock_out", "vision", "applied")]
    sync.decide(r, "confirm").result()                                        # 재전송 → 두 번 반영 안 함
    assert db.qty()["ingredient:milk"] == 1 and sync.outbox_count() == 0 and len(db.events) == 2
    assert len(db.items) == 3                                                 # 새 빈 lot 도 만들지 않음


def test_reject_never_touches_db(sync):
    db = sync.fake_db
    r = result("c1", added=[("tofu", 2)], removed=[("chicken", 1)])
    sync.record(r).result()
    sync.decide(r, "reject").result()
    assert db.events == [] and db.qty() == {"ingredient:chicken": 1, "ingredient:broccoli": 1}
    assert not any(c[2] in R.WRITE_SQL for c in db.calls) and any("거절" in m for m in sync.logs)


def test_offline_queues_and_resends_in_order(sync):
    db = sync.fake_db
    db.down = True
    r = result("c1", added=[("apple", 2, ["L,1", "L,1"])])
    assert sync.record(r).result() == 1
    assert sync.decide(r, "confirm").result() == 2                            # 시연 루프는 멈추지 않고 대기열에 쌓임
    assert sync.outbox_count() == 2 and any("DB 저장 대기 중 2건" in m for m in sync.logs)
    lines = sync.outbox.read_text(encoding="utf-8")
    assert PASSWORD not in lines and all(json.loads(x)["v"] == ss.JOB_VERSION == 3 for x in lines.splitlines())
    db.down = False
    assert sync.flush() == 0                                                  # 다시 연결 → 순서대로 전송
    assert db.qty()["ingredient:apple"] == 2 and not sync.outbox.exists() and len(db.events) == 1


def test_next_capture_sends_queued_first(sync):
    db = sync.fake_db
    r1, r2 = result("c1", added=[("egg", 1)]), result("c2", added=[("milk", 1)])
    db.down = True
    sync.record(r1).result()
    sync.decide(r1, "confirm").result()
    db.down = False
    sync.record(r2).result()                                                  # 다음 촬영 때 예전 것부터
    sync.decide(r2, "confirm").result()
    assert [e["items"][0]["capture_id"] for e in db.events] == ["c1", "c2"] and sync.outbox_count() == 0


def test_mismatch_alert_and_review_without_writing(sync):
    r = result("c1", removed=[("chicken", 3)])
    sync.record(r).result()
    sync.decide(r, "confirm").result()
    alerts = sync.pop_alerts()
    assert len(alerts) == 1 and alerts[0]["type"] == "mismatch" and alerts[0]["ingredient_id"] == "ingredient:chicken"
    assert alerts[0]["needs_confirmation"] and alerts[0]["delta_qty"] == -3 and "뺄 수 없음" in alerts[0]["reason"]
    assert sync.fake_db.qty()["ingredient:chicken"] == 1 and sync.fake_db.events == []
    assert sync.outbox_count() == 0 and sync.pop_alerts() == []               # 확인 필요는 재전송 대상이 아님
    (row,) = _review(sync)
    assert (row["capture_id"], row["ingredient_id"], row["delta_qty"], row["kind"], row["unit"]) == \
        ("c1", "ingredient:chicken", -3, "mismatch", "개")
    assert row["fridge_id"] == FRIDGE and set(row) <= {"v", "at", "fridge_id", "unit", "capture_id", "action",
                                                        "ingredient_id", "delta_qty", "loc_x", "loc_y", "kind",
                                                        "reason", "request_key"}


def test_conflicting_resend_is_alerted_not_applied(sync):
    sync.decide(result("c1", added=[("egg", 1)]), "confirm").result()
    sync.decide(result("c1", added=[("egg", 2)]), "confirm").result()         # 같은 촬영, 다른 개수
    alerts = sync.pop_alerts()
    assert [a["type"] for a in alerts] == ["conflict"] and sync.fake_db.qty()["ingredient:egg"] == 1


def test_unmapped_alert_once_and_not_stored(sync):
    r = result("c1", added=[("pkg_abc", 1, ["R,1"], "비비고 왕교자"), ("apple", 1)])
    sync.record(r).result()
    sync.decide(r, "confirm").result()
    alerts = sync.pop_alerts()
    assert [a["type"] for a in alerts] == ["unmapped"]
    assert alerts[0]["items"] == [{"item_id": "pkg_abc", "name": "비비고 왕교자", "quantity": 1, "reason": "재료 목록에 없음"}]
    assert [e["items"][0]["ingredient_id"] for e in sync.fake_db.events] == ["ingredient:apple"]


def test_ipad_mode_only_leaves_review_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_CONFIRM_MODE", "ipad")
    monkeypatch.setattr(config, "SUPABASE_OLD_QUEUE_FILE", tmp_path / "old.jsonl")
    repo, db, _ = make_repo()
    s = ss.InventorySync(log=lambda m: None, repo=repo, outbox=tmp_path / "db_outbox.jsonl")
    r = result("c1", added=[("milk", 1)])
    s.record(r).result()
    assert s.decide(r, "confirm") is None and db.events == [] and db.items == []
    (row,) = _review(s)
    assert row["ingredient_id"] == "ingredient:milk" and "iPad" in row["reason"]
    s.close()


@pytest.mark.parametrize("kind", ["permission", "missing_schema", "config"])
def test_config_or_permission_error_keeps_queue(sync, kind):
    """권한·설정·스키마 문제는 작업을 버리지 않고 대기열에 둠 (고친 뒤 flush)."""
    real = sync.repo._ids

    def broken():
        raise R.DbError(kind, "시험용 오류")
    sync.repo._ids = broken
    sync.decide(result("c1", added=[("apple", 1)]), "confirm").result()
    assert sync.outbox_count() == 1 and any("설정·DB 를 고친 뒤" in m for m in sync.logs)
    sync.repo._ids = real
    assert sync.flush() == 0 and [e["items"][0]["capture_id"] for e in sync.fake_db.events] == ["c1"]


def test_invalid_data_job_is_skipped_not_queued(sync):
    sync.fake_db.ingredients.append({"id": "ingredient:zz", "name": "가짜", "details": {"대표코드": "zz"}, "category": ""})
    sync.record(result("c1", added=[("zz", 1)])).result()        # 매핑은 됐지만 반영 직전에 재료가 사라진 경우
    sync.fake_db.ingredients.pop()
    sync.decide(result("c1", added=[("zz", 1)]), "confirm").result()     # 캐시된 매핑 → 재료 없음 → 건너뜀
    assert sync.outbox_count() == 0 and sync.fake_db.events == [] and len(sync.fake_db.items) == 2
    assert any("작업 건너뜀" in m and "public.ingredients 에 없음" in m for m in sync.logs)


def test_baseline_only_compares_and_never_writes(sync):
    db = sync.fake_db                                     # DB: 닭고기 1, 브로콜리 1 ('개')
    sync.need_baseline = True
    before = {k: 0 for k in config.ITEMS} | {"orange": 3, "broccoli": 1, "banana": 1}
    sync.record(result("cap-1", removed=[("orange", 1, ["R,1"])], before=before)).result()
    assert db.events == [] and len(db.items) == 2
    msg = next(m for m in sync.logs if "시작 재고가 카메라" in m)
    assert "ingredient:orange DB 0 / 카메라 3" in msg and "ingredient:chicken DB 1 / 카메라 0" in msg
    assert "broccoli" not in msg and "자동으로 맞추지 않음" in msg


def test_legacy_outbox_jobs_are_moved_not_sent(tmp_path, monkeypatch):
    outbox = tmp_path / "state" / "db_outbox.jsonl"
    outbox.parent.mkdir()
    old_job = {"type": "capture", "result": result("old1", added=[("egg", 1)]), "decision": None}
    v2_job = {"v": 2, "fridge_id": FRIDGE, "type": "capture",            # stock_event 시절 작업
              "result": result("v2", added=[("egg", 1)]), "decision": "confirm"}
    new_job = {"v": ss.JOB_VERSION, "fridge_id": FRIDGE, "type": "capture",
               "result": result("new1", added=[("egg", 1)]), "decision": "confirm"}
    outbox.write_text("".join(json.dumps(j, ensure_ascii=False) + "\n" for j in (old_job, v2_job, new_job)),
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
    assert [e["items"][0]["capture_id"] for e in db.events] == ["new1"]       # 예전 작업은 보내지 않음
    s.close()


def test_jobs_for_other_fridge_go_to_legacy(tmp_path):
    outbox = tmp_path / "db_outbox.jsonl"
    job = {"v": ss.JOB_VERSION, "fridge_id": OTHER_FRIDGE, "type": "capture",
           "result": result("x1", added=[("egg", 1)]), "decision": "confirm"}
    outbox.write_text(json.dumps(job) + "\n", encoding="utf-8")
    repo, db, _ = make_repo()
    s = ss.InventorySync(log=lambda m: None, repo=repo, outbox=outbox)
    assert s.flush() == 0 and db.events == []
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
        assert "재고 원장" in logs[0]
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


def test_photo_upload_failure_does_not_block_ledger(sync, monkeypatch):
    monkeypatch.setattr(config, "UPLOAD_PHOTOS", True)
    monkeypatch.setattr(config, "SUPABASE_URL", "")
    r = result("c1", added=[("apple", 1)])
    sync.record(r).result()
    sync.decide(r, "confirm").result()
    assert len(sync.fake_db.events) == 1 and any("사진 업로드 실패" in m for m in sync.logs)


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
    db = FakeDB(lots=[("ingredient:apple", 2, "개", None)])
    ok = cs.read_checks(FakeConn(db, read_only=True))
    rows = {r[0]: r for r in cs.ROWS}
    assert ok is True, cs.ROWS
    assert rows["가구·냉장고 ID → kini_private.fridges"][1] == "정상"
    assert rows["함수 kini_private.apply_inventory_event"][1] == "정상"
    assert rows["inventory_events.source 에 'vision' 허용"][1] == "정상"
    assert "잔량 있는 lot 1행" in rows["kini_private.inventory_items 조회"][2]
    assert "apple→ingredient:apple" in rows["재료 ID 매핑 성공"][2] and "milk→ingredient:milk" in rows["재료 ID 매핑 성공"][2]
    assert "lemon" in rows["재료 ID 매핑 실패 (DB 에 쓰지 않음)"][2]
    sent = db.sqls()
    assert all(s.lstrip().lower().startswith(("select", "show")) for s in sent)
    assert not any("apply_inventory_event(" in s for s in sent)
    assert db.events == [] and len(db.items) == 1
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
