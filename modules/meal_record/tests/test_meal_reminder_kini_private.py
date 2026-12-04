"""kini_private(v2) 실제 스키마·검증 트리거를 올린 격리 PostgreSQL에서 미기록 식사 감지를 검증한다.

격리 DB 준비: KINI_REMINDER_TEST_ADMIN_URL(일회용 DB를 만들 수 있는 관리자 주소)이 있으면 그것을,
없으면 로컬 내장 PostgreSQL(pgserver 패키지)을 쓴다. 둘 다 없으면 건너뛴다. 운영 DB에는 접속하지 않는다.
"""
from datetime import date, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import threading
from uuid import UUID, uuid4

import pytest

psycopg = pytest.importorskip('psycopg')
from psycopg import sql  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from modules.meal_record import meal_reminder_kini_private as kp  # noqa: E402
from modules.meal_record.meal_reminders import KST, MealKey, ReminderStoreError, evaluate_household, respond  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]          # 저장소 루트 (modules/meal_record/tests → 루트)
SCHEMA_FILES = [ROOT / 'app/db/private_v2/schema.sql', ROOT / 'app/db/private_v2/validation.sql']
DAY = date(2026, 12, 3)
ACCOUNT = UUID('00000000-0000-4000-8000-0000000a0001')
OTHER = UUID('00000000-0000-4000-8000-0000000a0002')
MOM, SON, DAD = (UUID(f'00000000-0000-4000-8000-0000000b000{i}') for i in (1, 2, 3))
STRANGER = UUID('00000000-0000-4000-8000-0000000b0009')     # 다른 가구 구성원


def at(hour, minute=0, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST)


@pytest.fixture(scope='module')
def admin_url(tmp_path_factory):
    if not all(p.exists() for p in SCHEMA_FILES):
        pytest.skip('app/db/private_v2 schema files are required')
    url = os.getenv('KINI_REMINDER_TEST_ADMIN_URL')
    if url:
        yield url
        return
    pgserver = pytest.importorskip('pgserver', reason='KINI_REMINDER_TEST_ADMIN_URL or pgserver required')
    server = pgserver.get_server(tmp_path_factory.mktemp('pg'), cleanup_mode='stop')
    yield server.get_uri()


def _meal_item():
    nutrition = {k: {'status': 'pending', 'amount': None, 'unit': 'kcal' if k == 'energy_kcal' else 'mg' if k == 'sodium_mg' else 'g',
                     'reason': 'source_missing'} for k in ('energy_kcal', 'protein_g', 'carbohydrate_g', 'fat_g', 'sodium_mg', 'sugar_g')}
    return [{'id': str(uuid4()), 'name': 'synthetic dish', 'quantity': 1, 'quantity_type': 'servings', 'nutrition': nutrition}]


def add_meal(db, account, member, day, slot, status):
    items = _meal_item() if status != 'skipped' else []
    draft = status == 'draft'
    db.execute('''INSERT INTO kini_private.meals(account_id,member_id,meal_date,meal_slot,status,items,
                  save_request_key,payload_hash,confirmed_at)
                  VALUES(%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN NULL ELSE now() END)''',
               (account, member, day, slot, status, Jsonb(items),
                None if draft else uuid4(),
                None if draft else hashlib.sha256(json.dumps(items).encode()).hexdigest(), draft))


@pytest.fixture(scope='module')
def database_url(admin_url):
    name = 'kini_reminder_test_' + uuid4().hex[:10]
    with psycopg.connect(admin_url, autocommit=True) as admin:
        for role in ('kini_migrator', 'reminder_no_policy_reader'):
            if not admin.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (role,)).fetchone():
                admin.execute(sql.SQL('CREATE ROLE {}').format(sql.Identifier(role)))
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        admin.execute(sql.SQL('GRANT CREATE ON DATABASE {} TO kini_migrator').format(sql.Identifier(name)))
    url = psycopg.conninfo.make_conninfo(admin_url, dbname=name)
    with psycopg.connect(url) as db:
        for path in SCHEMA_FILES:
            db.execute(path.read_text(encoding='utf-8'))
        # 운영과 같게 8개 테이블 강제 RLS (scripts/build_private_eight_cutover.py와 동일한 처리)
        for (table,) in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='kini_private'").fetchall():
            db.execute(sql.SQL('ALTER TABLE kini_private.{} ENABLE ROW LEVEL SECURITY').format(sql.Identifier(table)))
            db.execute(sql.SQL('ALTER TABLE kini_private.{} FORCE ROW LEVEL SECURITY').format(sql.Identifier(table)))
    with psycopg.connect(url) as db:
        for account in (ACCOUNT, OTHER):
            db.execute('''INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name)
                          VALUES(%s,%s,%s,'synthetic household')''', (account, f'synthetic_{account.hex[-4:]}', 'x' * 32))
        settings = {MOM: {}, SON: {'lunch': {'enabled': True, 'time': '12:30:00'}},
                    DAD: {'dinner': {'enabled': False, 'time': '18:00:00'}}}
        for member, reminder in settings.items():
            db.execute('''INSERT INTO kini_private.members(id,account_id,name,age,reminder_settings)
                          VALUES(%s,%s,%s,40,%s)''', (member, ACCOUNT, f'synthetic {member.hex[-1]}', Jsonb(reminder)))
        db.execute("INSERT INTO kini_private.members(id,account_id,name,age) VALUES(%s,%s,'synthetic other',40)", (STRANGER, OTHER))
        for member in (MOM, SON, DAD):
            add_meal(db, ACCOUNT, member, DAY, 'breakfast', 'confirmed')
        add_meal(db, ACCOUNT, MOM, date(2026, 12, 2), 'lunch', 'confirmed')   # 다른 날짜 점심
        add_meal(db, ACCOUNT, MOM, DAY, 'dinner', 'skipped')                  # 같은 날 다른 끼니 '먹지 않음'
        add_meal(db, ACCOUNT, DAD, DAY, 'lunch', 'draft')                     # 작성 중 기록
        add_meal(db, OTHER, STRANGER, DAY, 'lunch', 'confirmed')              # 다른 가구 기록
        db.execute(sql.SQL('GRANT USAGE ON SCHEMA kini_private TO reminder_no_policy_reader'))
        db.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA kini_private TO reminder_no_policy_reader'))
    yield url
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


@pytest.fixture
def source(database_url):
    return kp.KiniPrivateMealSource(lambda: psycopg.connect(database_url))


@pytest.fixture
def store(source, tmp_path):
    return kp.CombinedReminderStore(source, kp.SqliteReminderStateStore(str(tmp_path / 'state.sqlite3')))


def slot(evaluation, member, meal_slot):
    return next(d for d in evaluation.decisions if d.key.member_id == str(member) and d.key.meal_slot == meal_slot)


def test_reads_members_settings_and_exact_meal_status(source):
    assert source.members(ACCOUNT) == [str(MOM), str(SON), str(DAD)]
    assert source.meal_times(ACCOUNT, SON) == {'lunch': {'enabled': True, 'time': '12:30:00'}}
    status = lambda m, d, s: source.meal_status(MealKey(str(ACCOUNT), str(m), d, s))
    assert status(MOM, DAY, 'breakfast') == 'recorded'
    assert status(MOM, DAY, 'lunch') == 'unrecorded'                 # 전날 점심 기록으로 완료 처리하지 않음
    assert status(MOM, DAY, 'dinner') == 'skipped'
    assert status(DAD, DAY, 'lunch') == 'unrecorded'                 # draft 기본 해석(결정 전)
    with pytest.raises(ReminderStoreError):
        status(STRANGER, DAY, 'lunch')                               # 다른 가구 구성원은 이 계정으로 조회 불가


def test_evaluates_real_schema_without_recommendation_or_cooking_rows(store, database_url):
    with psycopg.connect(database_url) as db:
        assert db.execute('SELECT count(*) FROM kini_private.recommendations').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0] == 0
    result = evaluate_household(store, ACCOUNT, now=at(13), cooking_state='idle')
    assert slot(result, MOM, 'lunch').outcome == 'notify'
    assert slot(result, SON, 'lunch').reason == 'not_due_yet'        # 12:30 설정 -> 13:30부터
    assert slot(result, DAD, 'lunch').outcome == 'notify'
    late = evaluate_household(store, ACCOUNT, now=at(19), cooking_state='paused')
    assert slot(late, MOM, 'dinner').reason == 'skipped'
    assert slot(late, DAD, 'dinner').reason == 'reminder_disabled'
    assert slot(late, MOM, 'lunch').reason == 'already_notified'
    assert [(i.key.member_id, i.key.meal_slot, i.voice) for i in late.intents] == [
        (str(SON), 'lunch', False), (str(SON), 'dinner', False)]       # 조리 일시정지 -> 음성 차단


def test_flow_with_local_state_and_record_saved_elsewhere(store, database_url):
    evaluate_household(store, ACCOUNT, now=at(13), cooking_state='idle')
    mom_lunch = MealKey(str(ACCOUNT), str(MOM), DAY, 'lunch')
    assert respond(store, mom_lunch, 'later', attempt=1, now=at(13, 5)).accepted
    assert slot(evaluate_household(store, ACCOUNT, now=at(13, 20), cooking_state='idle'), MOM, 'lunch').reason == 'snoozed_until'
    with psycopg.connect(database_url) as db:                         # 다른 화면에서 점심 기록 완료
        add_meal(db, ACCOUNT, MOM, DAY, 'lunch', 'confirmed')
    try:
        decision = slot(evaluate_household(store, ACCOUNT, now=at(13, 35), cooking_state='idle'), MOM, 'lunch')
        assert (decision.outcome, decision.reason) == ('close', 'recorded')
    finally:
        with psycopg.connect(database_url) as db:
            db.execute("DELETE FROM kini_private.meals WHERE member_id=%s AND meal_date=%s AND meal_slot='lunch'", (MOM, DAY))


def test_repeated_and_concurrent_runs_share_one_state_file(source, tmp_path):
    path = str(tmp_path / 'shared.sqlite3')
    results = []

    def run():
        store = kp.CombinedReminderStore(source, kp.SqliteReminderStateStore(path))
        results.append(evaluate_household(store, ACCOUNT, now=at(13), cooking_state='idle'))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads: t.start()
    for t in threads: t.join()
    run()
    intents = [i.intent_id for r in results for i in r.intents]
    assert sorted(intents) == sorted(set(intents)) and len(intents) == 2      # 엄마·아빠 점심 각 1건


def test_source_never_writes(source, database_url):
    with psycopg.connect(database_url) as db:
        before = db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]
    with pytest.raises(ReminderStoreError):
        source._query('INSERT INTO {schema}.operation_logs(category,event_name,status) VALUES (%s,%s,%s)',
                      ('reminder', 'probe', 'success'))                         # 읽기 전용 트랜잭션이 거부
    with psycopg.connect(database_url) as db:
        assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0] == before
        assert db.execute('SELECT count(*) FROM kini_private.operation_logs').fetchone()[0] == 0


def test_rls_hidden_rows_hold_instead_of_unrecorded(database_url, tmp_path):
    hidden = kp.KiniPrivateMealSource(lambda: psycopg.connect(database_url, options='-c role=reminder_no_policy_reader'))
    store = kp.CombinedReminderStore(hidden, kp.SqliteReminderStateStore(str(tmp_path / 's.sqlite3')))
    assert hidden.members(ACCOUNT) == []                                     # 정책 없는 역할에는 RLS로 0행
    with pytest.raises(ReminderStoreError):
        hidden.meal_status(MealKey(str(ACCOUNT), str(MOM), DAY, 'lunch'))
    assert not evaluate_household(store, ACCOUNT, now=at(13), cooking_state='idle').intents


def test_connection_failure_holds():
    broken = kp.KiniPrivateMealSource(lambda: psycopg.connect('postgresql://invalid@127.0.0.1:1/none', connect_timeout=2))
    with pytest.raises(ReminderStoreError) as error:
        broken.members(ACCOUNT)
    assert 'invalid' not in str(error.value)                                  # 접속 정보 비노출


@pytest.mark.parametrize('dsn, message', [
    ('https://example.supabase.co', '웹 주소'),                    # 프로젝트 웹 주소를 넣은 경우
    ('postgresql://user:pa@ss@host:5432/db?x=%', '형식'),          # 해석할 수 없는 접속 문자열
])
def test_cli_rejects_wrong_connection_string(monkeypatch, dsn, message):
    monkeypatch.setenv(kp.DSN_ENV, dsn)
    with pytest.raises(SystemExit) as stop:
        kp.main(['accounts'])
    assert message in str(stop.value.code) and 'pa@ss' not in str(stop.value.code)


def test_cli_reads_only_dsn_line_from_dotenv(monkeypatch, tmp_path):
    monkeypatch.delenv(kp.DSN_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / '.env').write_text('SUPABASE_URL=https://example.supabase.co\nSUPABASE_SECRET_KEY=sb_secret_x\n', encoding='utf-8')
    with pytest.raises(SystemExit) as stop:
        kp.main(['accounts'])
    assert 'REST' in str(stop.value.code) and 'sb_secret' not in str(stop.value.code)   # API 키는 쓰지 않음
    (tmp_path / '.env').write_text(f'{kp.DSN_ENV}=https://example.supabase.co\n', encoding='utf-8')
    with pytest.raises(SystemExit) as stop:
        kp.main(['accounts'])
    assert '웹 주소' in str(stop.value.code)                                          # .env 값도 같은 검사


def test_cli_connection_failure_message(capsys):
    broken = lambda: psycopg.connect('postgresql://invalid:secret@127.0.0.1:1/none', connect_timeout=2)
    assert kp.main(['members', '--account', str(ACCOUNT)], connect=broken) == 2
    err = capsys.readouterr().err
    assert '접속에 실패' in err and 'secret' not in err


@pytest.mark.skipif(os.getenv('KINI_PRIVATE_LIVE_TEST') != '1', reason='운영 DB 읽기 확인은 KINI_PRIVATE_LIVE_TEST=1일 때만')
def test_live_kini_private_read_only(tmp_path):
    """운영 kini_private을 읽기 전용으로만 조회한다. 접속 주소는 환경변수 또는 현재 폴더 .env."""
    dsn = os.getenv(kp.DSN_ENV) or kp._dsn_from_dotenv()
    if not dsn:
        pytest.skip(f'{kp.DSN_ENV} is not configured')
    connect = lambda: psycopg.connect(dsn, connect_timeout=10)

    def counts():
        with connect() as db:
            db.read_only = True
            return db.execute('''SELECT (SELECT count(*) FROM kini_private.meals),
                                        (SELECT count(*) FROM kini_private.operation_logs)''').fetchone()

    before = counts()
    source = kp.KiniPrivateMealSource(connect)
    accounts = source.accounts()
    assert accounts, 'no readable account'
    store = kp.CombinedReminderStore(source, kp.SqliteReminderStateStore(str(tmp_path / 'live.sqlite3')))
    for account, _ in accounts:
        first = evaluate_household(store, account, now=at(13), cooking_state='idle')
        assert first.hold_reason is None and all(d.outcome != 'hold' for d in first.decisions)
        again = evaluate_household(store, account, now=at(13, 10), cooking_state='idle')
        assert not again.intents                                       # 반복 실행 중복 없음
    assert counts() == before                                          # 운영 DB 무변경


def test_cli_evaluate_respond_and_list(database_url, tmp_path):
    state = str(tmp_path / 'cli.sqlite3')
    connect = lambda: psycopg.connect(database_url)

    def cli(*args):
        out = io.StringIO()
        assert kp.main([*args, '--account', str(ACCOUNT), '--state-db', state], connect=connect, out=out) == 0
        return json.loads(out.getvalue())

    out = io.StringIO()
    assert kp.main(['accounts'], connect=connect, out=out) == 0
    assert [a['account_id'] for a in json.loads(out.getvalue())] == [str(ACCOUNT), str(OTHER)]
    assert [m['member_id'] for m in cli('members')] == [str(MOM), str(SON), str(DAD)]
    evaluated = cli('evaluate', '--now', '2026-12-03T13:00', '--cooking-state', 'paused')
    notified = [d['intent'] for d in evaluated['decisions'] if d['intent']]
    assert {(i['member_id'], i['meal_slot']) for i in notified} == {(str(MOM), 'lunch'), (str(DAD), 'lunch')}
    assert all(i['channels'] == {'role_web': True, 'voice': False} for i in notified)
    answer = cli('respond', '--now', '2026-12-03T13:05', '--member', str(MOM), '--slot', 'lunch',
                 '--action', 'not_eaten', '--attempt', '1')
    assert answer['accepted'] and answer['skip_request']['status'] == 'skipped'
    assert [i['member_id'] for i in cli('list', '--now', '2026-12-03T13:06')] == [str(DAD)]


# ---------------------------------------------------------------- 먹은 음식 기록 저장 (kini_private.meals 쓰기, 격리 DB)

from modules.meal_record.meal_analysis import FakeMealAnalyzer, HealthProfile  # noqa: E402
from modules.meal_record.meal_intake import (MealSaveRejected, MealSaveUnknown, confirm_and_save,  # noqa: E402
                                             mark_not_eaten, payload_hash, recheck, run_analysis, save_rows,
                                             set_food_input, set_member_intake, start_intake)

WRITE_DAY = date(2026, 12, 5)        # 위 감지 시험 데이터(12-03)와 겹치지 않게


@pytest.fixture
def meal_store(database_url):
    return kp.KiniPrivateMealRecordStore(lambda: psycopg.connect(database_url))


def intake(members, slot='lunch', day=WRITE_DAY):
    ids = [str(m) for m in members]
    draft = start_intake({'household_id': str(ACCOUNT), 'meal_date': day.isoformat(), 'meal_slot': slot,
                          'suggested_mode': 'eating_out'}, ids, allowed_member_ids=[str(m) for m in (MOM, SON, DAD)])
    draft = set_food_input(draft, '짬뽕 한 그릇')
    profiles = [HealthProfile.from_member({'id': i, 'name': 'x', 'allergy_status': 'none', 'allergies': [],
                                           'preferences': {'food': [{'kind': 'health_condition', 'value': '고혈압'}]}})
                for i in ids]
    return run_analysis(draft, profiles, FakeMealAnalyzer())


def meal_rows(database_url, member, day, slot):
    with psycopg.connect(database_url) as db:
        return db.execute('''SELECT status, items, revision, save_request_key FROM kini_private.meals
                             WHERE account_id=%s AND member_id=%s AND meal_date=%s AND meal_slot=%s''',
                          (ACCOUNT, member, day, slot)).fetchall()


def test_confirmed_intake_passes_real_schema_triggers_and_replays(meal_store, source, database_url):
    draft = set_member_intake(intake([MOM]), str(MOM), 1)
    saved = confirm_and_save(draft, meal_store, confirmed=True, now=at(13, day=WRITE_DAY))
    assert saved.save_state == 'saved'
    [(status, items, revision, key)] = meal_rows(database_url, MOM, WRITE_DAY, 'lunch')
    assert (status, revision, str(key)) == ('confirmed', 1, saved.request_key)
    item = items[0]
    assert item['quantity_type'] == 'servings' and len(item['nutrition']) == 6
    assert item['nutrition']['sodium_mg'] == {'status': 'pending', 'amount': None, 'unit': 'mg',
                                              'reason': 'ai_estimate_unverified',
                                              'estimate': {'amount': 3000.0, 'source': 'demo'}}
    assert item['extra_nutrition']['fiber_g']['estimate']['amount'] == 5.0
    assert source.meal_status(MealKey(ACCOUNT, MOM, WRITE_DAY, 'lunch')) == 'recorded'
    rows = save_rows(saved)                                          # 같은 요청 재전송 → 기존 행
    assert meal_store.save(str(ACCOUNT), WRITE_DAY, 'lunch', saved.request_key, payload_hash(saved, rows), rows,
                           at(13, day=WRITE_DAY))[0]['items'] == items
    with pytest.raises(MealSaveRejected):                            # 같은 키·다른 내용
        meal_store.save(str(ACCOUNT), WRITE_DAY, 'lunch', saved.request_key, '0' * 64, rows, at(13, day=WRITE_DAY))
    assert len(meal_rows(database_url, MOM, WRITE_DAY, 'lunch')) == 1


def test_whole_dish_ratio_and_not_eaten_are_stored_in_db_format(meal_store, database_url):
    draft = set_member_intake(intake([SON, DAD], slot='dinner'), str(SON), 0.25, 'ratio', 'whole_dish', 4)
    draft = mark_not_eaten(draft, str(DAD))
    assert confirm_and_save(draft, meal_store, confirmed=True, now=at(19, day=WRITE_DAY)).save_state == 'saved'
    [(status, items, _, _)] = meal_rows(database_url, SON, WRITE_DAY, 'dinner')
    assert (status, items[0]['quantity_type'], items[0]['quantity']) == ('confirmed', 'whole_recipe_ratio', 0.25)
    assert items[0]['entry']['total_servings'] == 4.0
    assert [(r[0], r[1]) for r in meal_rows(database_url, DAD, WRITE_DAY, 'dinner')] == [('skipped', [])]


def test_draft_row_is_confirmed_with_new_revision_but_confirmed_row_is_not_overwritten(meal_store, database_url):
    with psycopg.connect(database_url) as db:
        add_meal(db, ACCOUNT, DAD, WRITE_DAY, 'breakfast', 'draft')
    saved = confirm_and_save(set_member_intake(intake([DAD], 'breakfast'), str(DAD), 1), meal_store, confirmed=True,
                             now=at(9, day=WRITE_DAY))
    [(status, _, revision, _)] = meal_rows(database_url, DAD, WRITE_DAY, 'breakfast')
    assert (saved.save_state, status, revision) == ('saved', 'confirmed', 2)
    again = confirm_and_save(set_member_intake(intake([DAD], 'breakfast'), str(DAD), 2), meal_store, confirmed=True,
                             now=at(9, day=WRITE_DAY))
    assert again.save_state == 'unsaved' and '이미 기록된 식사' in again.save_message
    assert meal_rows(database_url, DAD, WRITE_DAY, 'breakfast')[0][2] == 2


def test_other_household_member_is_rejected_by_database(meal_store, database_url):
    rows = [{'member_id': str(STRANGER), 'status': 'skipped', 'items': []}]
    with pytest.raises(MealSaveRejected):
        meal_store.save(str(ACCOUNT), WRITE_DAY, 'lunch', str(uuid4()), '1' * 64, rows, at(13, day=WRITE_DAY))
    with psycopg.connect(database_url) as db:
        assert db.execute('SELECT count(*) FROM kini_private.meals WHERE member_id=%s AND meal_date=%s',
                          (STRANGER, WRITE_DAY)).fetchone()[0] == 0


def test_lost_connection_is_unknown_and_recheck_reads_the_database(meal_store, database_url):
    broken = kp.KiniPrivateMealRecordStore(lambda: psycopg.connect('host=127.0.0.1 port=1 dbname=x connect_timeout=1'))
    draft = set_member_intake(intake([SON], 'breakfast'), str(SON), 1)
    checking = confirm_and_save(draft, broken, confirmed=True, now=at(9, day=WRITE_DAY))
    assert checking.save_state == 'checking'
    assert recheck(checking, broken).save_state == 'checking'        # 조회도 실패하면 확인 중 유지
    assert recheck(checking, meal_store).save_state == 'unsaved'     # DB에 없음이 확인되면 미저장
    assert meal_store.lookup(str(ACCOUNT), str(uuid4())) is None
