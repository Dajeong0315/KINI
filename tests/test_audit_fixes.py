"""Audit regressions: feature errors and request-local compact reminder settings."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.b_runtime import failure, operation_failure
from app.services.lg_kini_reminders import EvaluationStore
from modules.meal_record.meal_reminders import KST


@pytest.mark.parametrize('code', ['worker_failed', 'dependency_unavailable', 'deadline_exceeded'])
def test_reminder_dispatcher_errors_keep_code_and_describe_reminders(code):
    value = failure(code)
    result = operation_failure(value, '/api/meal-reminders')
    assert result['ai_error_code'] == code
    assert '식사 알림' in result['message'] and '추천' not in result['message']
    assert result['error'] == result['message']
    assert operation_failure(value, '/api/recommendations') is value
    assert operation_failure({'error': 'existing'}, '/api/meal-reminders') == {'error': 'existing'}


@pytest.mark.parametrize('storage_version', ['compact_v1', 'compact_v2'])
def test_compact_reminder_evaluation_reads_settings_once_for_all_profiles(monkeypatch, storage_version):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', storage_version)
    day = datetime(2026, 12, 11, 12, tzinfo=KST).date()
    calls = []
    rows = [dict(owner_id=mid, meal_slot=slot, account_settings={'household_meals': [
        {'meal_type': 'breakfast', 'enabled': False, 'meal_time': None},
        {'meal_type': 'lunch', 'enabled': True, 'meal_time': '12:30'}]})
        for mid in ['M000001', 'M000002'] for slot in ['breakfast', 'lunch', 'dinner']]
    def execute(sql, params):
        calls.append((sql, params))
        return rows
    store = EvaluationStore(SimpleNamespace(account_id='H000001', db=SimpleNamespace(execute=execute)),
                            draft_policy='hold', meal_date=day)
    assert set(store.members('H000001')) == {'M000001', 'M000002'}
    for mid in ['M000001', 'M000002']:
        assert store.meal_times('H000001', mid) == {
            'breakfast': {'enabled': False, 'time': None}, 'lunch': {'enabled': True, 'time': '12:30'}}
    assert len(calls) == 1
    with pytest.raises(PermissionError):
        store.meal_times('H000002', 'M000001')
