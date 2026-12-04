"""SCR-NOTICE-01 알림 → SCR-INTAKE-01 기록 흐름 시험 (로컬 저장, 운영 DB 사용 안 함)."""
from datetime import date, datetime, time
import io

import pytest

from modules.meal_record.fridge_activity import DummyFridgeVisionSource, demo_captures
from modules.meal_record.meal_analysis import FakeMealAnalyzer
from modules.meal_record.meal_intake import (IntakeError, SqliteMealRecordStore, confirm_and_save, mark_not_eaten,
                                             recheck, retry_save, run_analysis, set_food_input, set_member_intake,
                                             start_intake, summary)
from modules.meal_record.meal_analysis import HealthProfile
from modules.meal_record.meal_record_service import MealRecordService
from modules.meal_record.meal_reminder_kini_private import LocalAwareReminderStore
from modules.meal_record.meal_reminders import KST, InMemoryReminderStore

H = 'house-1'
DAY = date(2026, 12, 4)
ROWS = [
    {'id': 'dad', 'name': '아빠', 'allergy_status': 'none', 'allergies': [],
     'preferences': {'food': [{'kind': 'health_condition', 'value': '당뇨'}]}},
    {'id': 'son', 'name': '아들', 'allergy_status': 'declared', 'allergies': ['땅콩'], 'preferences': {}},
    {'id': 'gma', 'name': '할머니', 'allergy_status': 'none', 'allergies': [],
     'preferences': {'food': [{'kind': 'health_condition', 'value': '고혈압'}]}},
]
PROFILES = [HealthProfile.from_member(r) for r in ROWS]
NOW = datetime(2026, 12, 4, 13, 5, tzinfo=KST)
CONTEXT = {'household_id': H, 'meal_date': '2026-12-04', 'meal_slot': 'lunch', 'source': 'meal_reminder',
           'reminder_intent_id': 'x:1', 'suggested_mode': 'eating_out'}


@pytest.fixture
def store(tmp_path):
    return SqliteMealRecordStore(tmp_path / 'meals.sqlite3')


def draft_for(*members):
    return start_intake(CONTEXT, members or ['gma'], allowed_member_ids=['dad', 'son', 'gma'])


def ready(draft, analyzer=None):
    draft = set_food_input(draft, '짬뽕 한 그릇')
    draft = run_analysis(draft, PROFILES, analyzer or FakeMealAnalyzer())
    for m in draft.members:
        draft = set_member_intake(draft, m.member_id, 1)
    return draft


# ---------------------------------------------------------------- [1] 문맥

def test_reminder_context_prefills_date_slot_member_and_eating_out_mode():
    draft = draft_for('gma')
    assert (draft.meal_date, draft.meal_slot, draft.mode, draft.source) == (DAY, 'lunch', 'eating_out', 'meal_reminder')


def test_other_household_member_and_bad_context_are_rejected():
    with pytest.raises(IntakeError) as err:
        start_intake(CONTEXT, ['stranger'], allowed_member_ids=['gma'])
    assert err.value.code == 'member_forbidden'
    for bad, code in (({'meal_slot': 'snack'}, 'slot_required'), ({'meal_date': 'yesterday'}, 'date_required'),
                      ({'household_id': ''}, 'household_required')):
        with pytest.raises(IntakeError) as err:
            start_intake({**CONTEXT, **bad}, ['gma'], allowed_member_ids=['gma'])
        assert err.value.code == code
    with pytest.raises(IntakeError):
        start_intake(CONTEXT, [], allowed_member_ids=['gma'])


# ---------------------------------------------------------------- [2]~[5] 입력·분석·섭취량

def test_photo_is_dropped_after_successful_analysis_but_kept_for_retry_after_failure():
    png = b'\x89PNG\r\n\x1a\n' + (0).to_bytes(4, 'big') + b'IEND' + b'\x00' * 4
    draft = set_food_input(draft_for(), '라면', png)
    failing = FakeMealAnalyzer()
    failing.fail_with = 'timeout'
    failed = run_analysis(draft, PROFILES, failing)
    assert failed.analysis.status == 'timeout' and failed._input.has_image        # 사용자가 다시 분석할 수 있게 유지
    done = run_analysis(failed, PROFILES, FakeMealAnalyzer())
    assert done.analysis.status == 'completed' and not done._input.has_image and done.has_photo


def test_analysis_without_input_is_rejected():
    with pytest.raises(IntakeError) as err:
        run_analysis(draft_for(), PROFILES, FakeMealAnalyzer())
    assert err.value.code == 'input_required'


def test_analysis_names_the_menu_and_warns_only_selected_members():
    draft = run_analysis(set_food_input(draft_for('gma'), '짬뽕이랑 땅콩'), PROFILES, FakeMealAnalyzer())
    assert draft.menu_name == '짬뽕, 땅콩'
    assert {w.member_id for w in draft.analysis.warnings} == {'gma'}              # 아들 알레르기는 대상 아님


@pytest.mark.parametrize('args,code', [
    ((0,), 'quantity_range'), ((101,), 'quantity_range'), (('abc',), 'number_invalid'), ((float('nan'),), 'number_invalid'),
    ((True,), 'number_invalid'), ((1.5, 'ratio', 'one_serving'), 'ratio_range'), ((0.5, 'ratio'), 'ratio_basis_required'),
    ((1, 'grams'), 'quantity_type_invalid'), ((0.5, 'ratio', 'whole_dish', -2), 'total_servings_range')])
def test_quantity_validation(args, code):
    with pytest.raises(IntakeError) as err:
        set_member_intake(draft_for(), 'gma', *args)
    assert err.value.code == code and err.value.field.startswith('members.gma')


def test_each_member_keeps_their_own_amount_and_nutrition_is_estimated_not_calculated():
    draft = set_food_input(draft_for('dad', 'gma'), '짬뽕')
    draft = run_analysis(draft, PROFILES, FakeMealAnalyzer())
    draft = set_member_intake(draft, 'dad', 2)
    draft = set_member_intake(draft, 'gma', 0.5, 'ratio', 'one_serving')
    rows = {r['member_id']: r for r in summary(draft)['members']}
    assert rows['dad']['nutrition']['sodium_mg'] == {'status': 'estimated', 'amount': 6000.0,
                                                      'reason': 'ai_estimate_unverified', 'source': 'demo'}
    assert rows['gma']['nutrition']['sodium_mg']['amount'] == 1500.0
    assert rows['gma']['nutrition_display']['sodium_mg'] == '1500.0mg (AI 추정)'
    assert all(v['status'] != 'calculated' for r in rows.values() for v in r['nutrition'].values())


def test_whole_dish_ratio_without_total_servings_keeps_ratio_but_defers_nutrition():
    draft = run_analysis(set_food_input(draft_for(), '짬뽕'), PROFILES, FakeMealAnalyzer())
    draft = set_member_intake(draft, 'gma', 0.25, 'ratio', 'whole_dish')
    row = summary(draft)['members'][0]
    assert row['quantity'] == 0.25 and {v['reason'] for v in row['nutrition'].values()} == {'ratio_basis_unknown'}
    draft = set_member_intake(draft, 'gma', 0.25, 'ratio', 'whole_dish', 4)
    assert summary(draft)['members'][0]['nutrition']['sodium_mg']['amount'] == 3000.0


# ---------------------------------------------------------------- [6] 최종 확인

def test_save_needs_explicit_confirmation_and_complete_members(store):
    draft = set_food_input(draft_for('dad', 'gma'), '짬뽕')
    with pytest.raises(IntakeError) as err:
        confirm_and_save(ready(draft), store, confirmed=False, now=NOW)
    assert err.value.code == 'confirm_required'
    partial = set_member_intake(draft, 'dad', 1)
    assert [e['field'] for e in summary(partial)['errors']] == ['members.gma']
    with pytest.raises(IntakeError) as err:
        confirm_and_save(partial, store, confirmed=True, now=NOW)
    assert err.value.code == 'member_incomplete'
    assert store.lookup(H, 'anything') is None


def test_unanalyzed_meal_can_still_be_saved_with_pending_nutrition(store):
    draft = set_member_intake(set_food_input(draft_for(), '회사 구내식당 정식'), 'gma', 1)
    saved = confirm_and_save(draft, store, confirmed=True, now=NOW)
    assert saved.save_state == 'saved'
    item = saved.saved_rows[0]['items'][0]
    assert item['name'] == '회사 구내식당 정식' and item['entry']['mode'] == 'eating_out' and item['quantity_type'] == 'servings'
    assert {v['reason'] for v in item['nutrition'].values()} == {'not_analyzed'}


def test_not_eaten_is_saved_as_skipped_only_after_confirmation(store):
    draft = mark_not_eaten(draft_for('gma', 'dad'), 'gma')
    draft = ready(set_food_input(draft, '짬뽕'))   # ready()가 모두 1인분으로 덮으므로 다시 먹지 않음 지정
    draft = mark_not_eaten(draft, 'gma')
    assert store.meal_status(H, 'gma', DAY, 'lunch') is None
    saved = confirm_and_save(draft, store, confirmed=True, now=NOW)
    assert store.meal_status(H, 'gma', DAY, 'lunch') == 'skipped'
    assert store.meal_status(H, 'dad', DAY, 'lunch') == 'recorded'
    assert {r['member_id']: r['status'] for r in saved.saved_rows} == {'gma': 'skipped', 'dad': 'confirmed'}


def test_only_not_eaten_needs_no_menu(store):
    draft = mark_not_eaten(draft_for('gma'), 'gma')
    assert summary(draft)['errors'] == []
    assert confirm_and_save(draft, store, confirmed=True, now=NOW).save_state == 'saved'


# ---------------------------------------------------------------- [7] 저장 결과·재시도

def test_lost_response_after_commit_is_checking_then_recheck_finds_saved(store):
    draft = ready(draft_for())
    store.fail_next = 'unknown_after_commit'
    checking = confirm_and_save(draft, store, confirmed=True, now=NOW)
    assert checking.save_state == 'checking' and checking.request_key
    with pytest.raises(IntakeError):
        confirm_and_save(checking, store, confirmed=True, now=NOW)           # 확인 중에는 새 저장 차단
    with pytest.raises(IntakeError):
        retry_save(checking, store, now=NOW)                                  # 결과 불명은 재시도 불가
    done = recheck(checking, store)
    assert done.save_state == 'saved' and done.saved_rows[0]['member_id'] == 'gma'


def test_definitely_unsaved_can_retry_with_same_request_key(store):
    draft = ready(draft_for())
    store.fail_next = 'unknown_before_commit'
    checking = confirm_and_save(draft, store, confirmed=True, now=NOW)
    unsaved = recheck(checking, store)
    assert unsaved.save_state == 'unsaved'
    saved = retry_save(unsaved, store, now=NOW)
    assert saved.save_state == 'saved' and saved.request_key == checking.request_key
    again = confirm_and_save(saved, store, confirmed=True, now=NOW)
    assert again is saved                                                     # 반복 저장은 그대로


def test_same_request_twice_does_not_duplicate(store):
    draft = ready(draft_for())
    first = confirm_and_save(draft, store, confirmed=True, now=NOW)
    from modules.meal_record.meal_intake import payload_hash, save_rows
    rows = save_rows(first)
    again = store.save(H, DAY, 'lunch', first.request_key, payload_hash(first, rows), rows, NOW)
    assert len(again) == 1 and again == list(first.saved_rows)


def test_meal_already_recorded_elsewhere_is_not_overwritten(store):
    confirm_and_save(ready(draft_for()), store, confirmed=True, now=NOW)
    second = confirm_and_save(ready(draft_for()), store, confirmed=True, now=NOW)
    assert second.save_state == 'unsaved' and '이미 기록된 식사' in second.save_message
    assert len(store.lookup(H, second.request_key) or []) == 0


def test_rejected_save_is_unsaved_and_saved_draft_is_locked(store):
    draft = ready(draft_for())
    store.fail_next = 'reject'
    assert confirm_and_save(draft, store, confirmed=True, now=NOW).save_state == 'unsaved'
    saved = confirm_and_save(draft, store, confirmed=True, now=NOW)
    with pytest.raises(IntakeError) as err:
        set_food_input(saved, '다른 음식')
    assert err.value.code == 'locked'
    assert summary(saved)['next']['nutrition']['screen'] == 'SCR-NUTRITION-01'


# ---------------------------------------------------------------- 서비스: 알림 → 기록

def make_service(tmp_path, captures=None, unavailable=False):
    base = InMemoryReminderStore()
    for row in ROWS:
        base.add_member(H, row['id'])
    meals = SqliteMealRecordStore(tmp_path / 'svc.sqlite3')
    fridge = DummyFridgeVisionSource({H: demo_captures(DAY) if captures is None else captures})
    fridge.unavailable = unavailable
    service = MealRecordService(LocalAwareReminderStore(base, meals), fridge, meals, FakeMealAnalyzer(), lambda _h: ROWS)
    return service, base, meals


def notices_by(result):
    return {(n['member_id'], n['meal_slot']): n for n in result['notices']}


def test_unchanged_fridge_asks_for_text_or_photo(tmp_path):
    service, _, _ = make_service(tmp_path)
    result = service.evaluate(H, now=NOW, cooking_state='idle')
    lunch = notices_by(result)[('gma', 'lunch')]
    assert lunch['fridge']['status'] == 'unchanged' and lunch['suggested_mode'] == 'eating_out'
    assert lunch['input_options'] == ['text', 'photo'] and '글이나 사진' in lunch['body']
    assert lunch['member_name'] == '할머니' and lunch['channels'] == {'role_web': True, 'voice': True}
    assert lunch['action_labels']['decline'] == '이 식사 알림 그만'


def test_changed_fridge_suggests_home_meal(tmp_path):
    service, _, _ = make_service(tmp_path)
    evening = datetime(2026, 12, 4, 19, 0, tzinfo=KST)
    dinner = notices_by(service.evaluate(H, now=evening, cooking_state='idle'))[('dad', 'dinner')]
    assert dinner['fridge']['status'] == 'changed' and dinner['suggested_mode'] == 'home' and '두부' in dinner['body']


def test_vision_failure_keeps_generic_reminder(tmp_path):
    service, _, _ = make_service(tmp_path, unavailable=True)
    lunch = notices_by(service.evaluate(H, now=NOW, cooking_state='idle'))[('gma', 'lunch')]
    assert lunch['fridge']['status'] == 'unknown' and lunch['suggested_mode'] is None


def test_cooking_blocks_voice_but_keeps_web_notice(tmp_path):
    service, _, _ = make_service(tmp_path)
    lunch = notices_by(service.evaluate(H, now=NOW, cooking_state='paused'))[('gma', 'lunch')]
    assert lunch['channels'] == {'role_web': True, 'voice': False}
    assert lunch['voice_suppressed_reason'] == 'cooking_paused'


def test_record_from_notice_then_save_closes_the_reminder(tmp_path):
    service, base, meals = make_service(tmp_path)
    service.evaluate(H, now=NOW, cooking_state='idle')
    opened = service.respond(H, 'gma', DAY, 'lunch', 'record', attempt=1, now=NOW)
    view = opened['draft']
    assert opened['accepted'] and view['mode'] == 'eating_out' and view['fridge']['status'] == 'unchanged'
    draft_id = view['draft_id']
    service.set_input(draft_id, '짬뽕')
    view = service.analyze(draft_id)
    assert any(w['level'] == 'warning' and w['nutrient'] == 'sodium_mg' for w in view['analysis']['warnings'])
    service.set_member(draft_id, 'gma', 1)
    assert service.save(draft_id, confirmed=True, now=NOW)['save_state'] == 'saved'
    assert ('gma', 'lunch') not in {(n['member_id'], n['meal_slot']) for n in service.active_notices(H, now=NOW)}
    from modules.meal_record.meal_reminders import MealKey
    reminder = base.get_reminder(MealKey(H, 'gma', DAY, 'lunch'))
    assert (reminder.status, reminder.resolution) == ('resolved', 'recorded')      # 알림함 조회 때 닫힘(FR-115)
    decision = next(d for d in service.evaluate(H, now=NOW, cooking_state='idle')['decisions']
                    if d['member_id'] == 'gma' and d['meal_slot'] == 'lunch')
    assert decision['intent'] is None and decision['outcome'] == 'none'


def test_not_eaten_from_notice_saves_skip_once(tmp_path):
    service, _, meals = make_service(tmp_path)
    service.evaluate(H, now=NOW, cooking_state='idle')
    first = service.respond(H, 'dad', DAY, 'lunch', 'not_eaten', attempt=1, now=NOW)
    assert first['skip_saved'] is True and meals.meal_status(H, 'dad', DAY, 'lunch') == 'skipped'
    second = service.respond(H, 'dad', DAY, 'lunch', 'not_eaten', attempt=1, now=NOW)
    assert (second['accepted'], second['reason']) == (False, 'already_completed')


def test_later_and_decline_do_not_create_records(tmp_path):
    service, _, meals = make_service(tmp_path)
    service.evaluate(H, now=NOW, cooking_state='idle')
    later = service.respond(H, 'gma', DAY, 'lunch', 'later', attempt=1, now=NOW)
    assert later['next_evaluation_at'] == '2026-12-04T13:35:00+09:00'
    service.respond(H, 'son', DAY, 'lunch', 'decline', attempt=1, now=NOW)
    assert meals.meal_status(H, 'gma', DAY, 'lunch') is None and meals.meal_status(H, 'son', DAY, 'lunch') is None


def test_expired_draft_is_reported_in_korean(tmp_path):
    service, _, _ = make_service(tmp_path)
    with pytest.raises(IntakeError) as err:
        service.view('nope')
    assert '다시 열어' in err.value.message


# ---------------------------------------------------------------- 시연 서버(Flask 시험 클라이언트)

def test_demo_web_flow_with_photo_upload(tmp_path, monkeypatch):
    pytest.importorskip('flask')
    from modules.meal_record import demo_web
    monkeypatch.setenv('KINI_MEAL_ANALYZER', 'demo')               # 네트워크 없이
    service, household = demo_web.build_service(None, tmp_path, None)
    client = demo_web.create_app(service, household).test_client()
    assert client.get('/').status_code == 200
    state = client.get('/api/state').get_json()
    assert state['analyzer'] == 'demo' and {m['name'] for m in state['members']} == {'아빠', '엄마', '아들', '할머니'}
    now = datetime.now(KST).replace(hour=13, minute=5).isoformat()
    result = client.post('/api/evaluate', json={'now': now, 'cooking_state': 'idle'}).get_json()
    lunch = next(n for n in result['notices'] if n['member_id'] == 'demo-son' and n['meal_slot'] == 'lunch')
    opened = client.post('/api/notices/respond', json={'now': now, 'member_id': 'demo-son', 'meal_date': lunch['meal_date'],
                                                       'meal_slot': 'lunch', 'action': 'record', 'attempt': 1}).get_json()
    draft_id = opened['draft']['draft_id']
    png = b'\x89PNG\r\n\x1a\n' + (0).to_bytes(4, 'big') + b'IEND' + b'\x00' * 4
    view = client.post(f'/api/intake/{draft_id}/input', data={'text': '땅콩 샐러드', 'photo': (io.BytesIO(png), 'a.png')},
                       content_type='multipart/form-data').get_json()
    assert view['has_photo'] is True
    view = client.post(f'/api/intake/{draft_id}/analyze').get_json()
    assert view['analysis']['warnings'][0]['level'] == 'danger'
    bad = client.post(f'/api/intake/{draft_id}/member', json={'member_id': 'demo-son', 'quantity': -1})
    assert bad.status_code == 400 and '0보다 크고' in bad.get_json()['error']['message']
    client.post(f'/api/intake/{draft_id}/member', json={'member_id': 'demo-son', 'quantity': 1})
    unconfirmed = client.post(f'/api/intake/{draft_id}/save', json={'now': now})
    assert unconfirmed.status_code == 400
    saved = client.post(f'/api/intake/{draft_id}/save', json={'now': now, 'confirmed': True}).get_json()
    assert saved['save_state'] == 'saved'
    missing = client.post('/api/notices/respond', json={'now': now})
    assert missing.status_code == 400 and missing.get_json()['error']['message'] == '입력값을 확인해 주세요.'
    huge = client.post(f'/api/intake/{draft_id}/input', data={'photo': (io.BytesIO(b'0' * (7 * 1024 * 1024)), 'b.png')},
                       content_type='multipart/form-data')
    assert huge.status_code == 413


# ---------------------------------------------------------------- 바로 분석(직접 시험) 화면·접속 키

def demo_client(tmp_path, monkeypatch, key=None):
    pytest.importorskip('flask')
    from modules.meal_record import demo_web
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('KINI_MEAL_ANALYZER', 'demo')
    service, household = demo_web.build_service(None, tmp_path, None)
    return demo_web.create_app(service, household, key).test_client(), service


def test_try_page_analyzes_text_and_photo_without_saving(tmp_path, monkeypatch):
    client, service = demo_client(tmp_path, monkeypatch)
    assert client.get('/try').status_code == 200
    png = b'\x89PNG\r\n\x1a\n' + (0).to_bytes(4, 'big') + b'IEND' + b'\x00' * 4
    result = client.post('/api/try/analyze', data={'text': '짬뽕이랑 땅콩', 'member_ids': 'demo-son,demo-grandma',
                                                   'photo': (io.BytesIO(png), 'meal.jpg')},
                         content_type='multipart/form-data').get_json()
    assert result['status'] == 'completed' and [m['name'] for m in result['members']] == ['아들', '할머니']
    assert result['warnings'][0]['level'] == 'danger'
    assert result['sent_to_ai']['has_photo'] is True and '할머니' not in str(result['sent_to_ai'])
    assert service.meals.lookup(service_household(service), 'x') is None
    assert service.active_notices('local-demo-household', now=NOW) == []          # 알림·기록 상태 변화 없음


def service_household(_service):
    return 'local-demo-household'


def test_try_analyze_validates_input_and_members(tmp_path, monkeypatch):
    client, _ = demo_client(tmp_path, monkeypatch)
    empty = client.post('/api/try/analyze', data={'text': ' ', 'member_ids': ''})
    assert empty.status_code == 400 and '글로 쓰거나 사진' in empty.get_json()['error']['message']
    stranger = client.post('/api/try/analyze', data={'text': '밥', 'member_ids': 'someone-else'})
    assert stranger.status_code == 400 and stranger.get_json()['error']['code'] == 'member_forbidden'


def test_lan_mode_requires_access_key_then_uses_cookie(tmp_path, monkeypatch):
    client, _ = demo_client(tmp_path, monkeypatch, key='secret-key-123')
    assert client.get('/try').status_code == 403
    assert client.get('/api/state').status_code == 403
    assert client.get('/api/state?key=wrong').status_code == 403
    assert client.get('/try?key=secret-key-123').status_code == 200
    assert client.get('/api/state').status_code == 200                              # 쿠키로 이어서 사용


# ---------------------------------------------------------------- 간편 기록: 입력 → 분석 → 저장 (한 화면)

def test_quick_record_analyzes_then_saves_only_after_confirm(tmp_path, monkeypatch):
    client, service = demo_client(tmp_path, monkeypatch)
    page = client.get('/')
    assert page.status_code == 200 and '저장하기' in page.get_data(as_text=True)
    assert client.get('/flow').status_code == 200
    png = b'\x89PNG\r\n\x1a\n' + (0).to_bytes(4, 'big') + b'IEND' + b'\x00' * 4
    view = client.post('/api/quick/analyze', data={'text': '짬뽕', 'member_ids': 'demo-dad,demo-grandma',
                                                   'meal_date': '2026-12-04', 'meal_slot': 'lunch',
                                                   'photo': (io.BytesIO(png), 'meal.jpg')},
                       content_type='multipart/form-data').get_json()
    assert view['analysis']['status'] == 'completed' and view['menu_name'] == '짬뽕' and view['errors'] == []
    assert [(m['member_name'], m['state'], m['quantity']) for m in view['members']] == [('아빠', 'ate', 1), ('할머니', 'ate', 1)]
    assert {w['member_name'] for w in view['analysis']['warnings'] if w['level'] == 'warning'} == {'아빠', '할머니'}
    assert client.get('/api/records/recent?now=2026-12-04T13:00:00%2B09:00').get_json()['records'] == []   # 아직 저장 전
    draft_id = view['draft_id']
    client.post(f'/api/intake/{draft_id}/member', json={'member_id': 'demo-dad', 'quantity': 1.5})
    client.post(f'/api/intake/{draft_id}/member', json={'member_id': 'demo-grandma', 'not_eaten': True})
    assert client.post(f'/api/intake/{draft_id}/save', json={}).status_code == 400              # 확인 없이 저장 안 됨
    saved = client.post(f'/api/intake/{draft_id}/save', json={'confirmed': True}).get_json()
    assert saved['save_state'] == 'saved'
    records = client.get('/api/records/recent?now=2026-12-04T20:00:00%2B09:00').get_json()['records']
    by_name = {r['member_name']: r for r in records}
    assert by_name['아빠']['menu'] == '짬뽕' and by_name['아빠']['quantity'] == 1.5
    assert by_name['아빠']['energy_kcal_estimate'] > 0 and by_name['할머니']['status'] == 'skipped'
    again = client.post('/api/quick/analyze', data={'text': '라면', 'member_ids': 'demo-dad', 'meal_date': '2026-12-04',
                                                    'meal_slot': 'lunch'}).get_json()
    second = client.post(f'/api/intake/{again["draft_id"]}/save', json={'confirmed': True}).get_json()
    assert second['save_state'] == 'unsaved'                    # 같은 끼니 중복 저장은 막고 이유를 보여 준다


def test_quick_record_failed_analysis_still_saves_with_menu(tmp_path, monkeypatch):
    client, service = demo_client(tmp_path, monkeypatch)
    service.analyzer.fail_with = 'timeout'
    view = client.post('/api/quick/analyze', data={'text': '엄마표 잡채', 'member_ids': 'demo-mom',
                                                   'meal_date': '2026-12-04', 'meal_slot': 'dinner'}).get_json()
    assert view['analysis']['status'] != 'completed' and view['analysis']['error_message']
    assert view['menu_name'] == '엄마표 잡채'                      # 입력한 글을 메뉴 이름으로 둔다
    saved = client.post(f'/api/intake/{view["draft_id"]}/save', json={'confirmed': True}).get_json()
    assert saved['save_state'] == 'saved'
    record = client.get('/api/records/recent?now=2026-12-04T20:00:00%2B09:00').get_json()['records'][0]
    assert record['menu'] == '엄마표 잡채' and record['energy_kcal_estimate'] is None    # 영양은 반영 대기


def test_quick_record_rejects_bad_input_and_keeps_no_draft(tmp_path, monkeypatch):
    client, service = demo_client(tmp_path, monkeypatch)
    base = {'member_ids': 'demo-dad', 'meal_date': '2026-12-04', 'meal_slot': 'lunch'}
    empty = client.post('/api/quick/analyze', data={**base, 'text': ' '})
    assert empty.status_code == 400 and empty.get_json()['error']['field'] == 'food_input'
    slot = client.post('/api/quick/analyze', data={**base, 'text': '밥', 'meal_slot': 'snack'})
    assert slot.status_code == 400 and slot.get_json()['error']['code'] == 'slot_required'
    nobody = client.post('/api/quick/analyze', data={**base, 'text': '밥', 'member_ids': ''})
    assert nobody.status_code == 400 and nobody.get_json()['error']['code'] == 'member_required'
    assert service._drafts == {}                                    # 실패한 초안은 남기지 않는다
    view = client.post('/api/quick/analyze', data={**base, 'text': '밥'}).get_json()
    assert client.post(f'/api/intake/{view["draft_id"]}/discard').get_json() == {'discarded': True}
    assert service._drafts == {}
