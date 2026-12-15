from copy import deepcopy
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from app.services import preference_analysis as pa
from app.services.lg_kini_repository import recipe_key
from app.services.weekly_preferences import score_preferences


ACCOUNT = 'H000001'
MID = 'M000001'
PERSON = {'id': MID, 'preferences': []}
CONSENTS = [{'purpose': 'ai_processing', 'decision': 'granted', 'decided_at': '2026-11-01T00:00:00+09:00'}]
REF = {'source': '10000recipe', 'id': '10000recipe:1', 'release_id': 'synthetic-release', 'version': '7'}
TODAY = date(2026, 12, 3)
NOW = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)


def meal(number, day, *, taste=None, status='confirmed', quantity=1, **extra):
    return {'id': f'ME{number:06}', 'account_id': ACCOUNT, 'member_id': MID,
            'meal_date': day, 'meal_slot': 'dinner', 'status': status, 'revision': 1,
            'confirmed_at': day + 'T10:10:00+00:00', 'created_at': day + 'T10:10:00+00:00',
            'items': [{'recipe_id': REF['id'], 'name': '시험 메뉴', 'quantity': quantity}],
            'feedback': {} if taste is None else {'taste': taste}, **extra}


def build(meals, **kwargs):
    return pa.build_snapshot(ACCOUNT, PERSON, meals, {REF['id']: REF}, CONSENTS,
                             today=kwargs.pop('today', TODAY), now=NOW, **kwargs)


def test_repeat_requires_two_completed_weeks_and_deduplicates_meals():
    first = meal(1, '2026-11-18')
    assert build([first])['analysis']['contextual'] == []
    first['items'] *= 2
    result = build([first, meal(2, '2026-11-25')])
    signal, = result['analysis']['contextual']
    assert signal['context'] == {'situation': 'weekly_repeat'}
    assert signal['support_count'] == 2
    assert {r['source_id'] for r in signal['evidence_refs']} == {'ME000001', 'ME000002'}


@pytest.mark.parametrize('taste,signal', [('good', 'prefer'), ('bad', 'avoid')])
def test_current_personal_evaluation_is_one_fact_and_overrides_recurrence(taste, signal):
    result = build([meal(1, '2026-11-18'), meal(2, '2026-11-25', taste=taste)])
    entry, = result['analysis']['contextual']
    assert entry['signal'] == signal and entry['support_count'] == 1
    assert entry['context']['situation'] == 'meal_taste'
    assert entry['evidence_refs'] == [{'source_type': 'meal_feedback', 'source_id': 'ME000002'}]


def test_later_unrated_meal_does_not_resurrect_previous_positive():
    assert build([meal(1, '2026-11-25', taste='good'), meal(2, '2026-11-26')])['analysis']['contextual'] == []


def test_shared_multi_menu_rating_is_not_given_to_each_menu():
    row = meal(1, '2026-11-25', taste='good')
    row['items'] *= 2
    assert build([row])['analysis']['contextual'] == []


@pytest.mark.parametrize('change', [{'status': 'skipped'}, {'quantity': 0}, {'quantity': True},
                                  {'quantity': float('nan')}, {'quantity': -1}])
def test_only_confirmed_positive_intake_is_evidence(change):
    assert build([meal(1, '2026-11-25', taste='good', **change)])['analysis']['contextual'] == []


@pytest.mark.parametrize('key,value', [('account_id', 'H000002'), ('member_id', 'M000005')])
def test_foreign_sources_are_rejected(key, value):
    with pytest.raises(PermissionError):
        build([meal(1, '2026-11-25', **{key: value})])


def test_future_intake_is_not_used():
    assert build([meal(1, '2026-12-04', taste='good')])['analysis']['contextual'] == []


def test_expiry_is_next_kst_week_not_thirty_days():
    result = build([meal(1, '2026-11-25', taste='good')])
    assert result['analysis']['contextual'][0]['expires_at'] == '2026-12-07T00:00:00+09:00'


def test_declared_profile_tastes_are_long_term_with_member_evidence():
    person = {**PERSON, 'preference_observed_at': '2026-12-01T01:00:00+00:00',
              'preferences': [{'kind': 'like', 'value': '두부'},
                              {'kind': 'dislike', 'value': '베이컨'},
                              {'kind': 'nutrition_goal', 'value': '저염'}]}
    expected = pa.build_snapshot(ACCOUNT, person, [], {}, CONSENTS, today=TODAY, now=NOW)
    signals = expected['analysis']['long_term']
    assert [(s['value'], s['signal']) for s in signals] == [('두부', 'prefer'), ('베이컨', 'avoid')]
    assert all(s['evidence_refs'] == [{'source_type': 'member_profile', 'source_id': MID}]
               and s['context'] == {} for s in signals)
    assert pa.verified_snapshot(ready(expected), expected, now=NOW)
    assert pa.verified_snapshot(ready(expected), expected,
                                now=datetime(2027, 3, 2, tzinfo=timezone.utc)) is None


def test_conflicting_profile_taste_is_not_promoted_to_long_term():
    person = {**PERSON, 'preference_observed_at': '2026-12-01T01:00:00+00:00',
              'preferences': [{'kind': 'like', 'value': '두부'},
                              {'kind': 'dislike', 'value': '두부'}]}
    assert pa.build_snapshot(ACCOUNT, person, [], {}, CONSENTS,
                             today=TODAY, now=NOW)['analysis']['long_term'] == []


def test_canonical_conversation_message_id_can_support_direct_taste():
    valid = ['CM000143', 'abcdef01-1111-4222-8333-000000000000', 'ABCDEF01-1111-4222-8333-000000000000']
    invalid = ['M000143', 'CM00014', 'bad-id', '00000000-1111-4222-000000000000',
               '00000000-1111-4222-8333-00000000000z']

    class Db:
        is_postgres = True

        def execute(self, query, params=()):
            if 'to_regclass' in query:
                return SimpleNamespace(fetchone=lambda: {'relation': 'kini_private.conversation_messages'})
            return SimpleNamespace(fetchall=lambda: [
                {'id': key, 'content': '브로콜리 들어간 요리가 좋아.',
                 'created_at': '2026-12-01T00:00:00+00:00'} for key in valid + invalid])

    facts = pa.conversation_facts(SimpleNamespace(db=Db(), account_id=ACCOUNT), MID,
                                  start=NOW, end=NOW)
    assert [fact['source_id'] for fact in facts] == valid


def test_source_hash_changes_for_edits_deletes_release_and_policy_week():
    source = [meal(1, '2026-11-25', taste='good')]
    before = build(source)['source_hash']
    edited = deepcopy(source); edited[0]['feedback'] = {'taste': 'bad'}
    assert build(edited)['source_hash'] != before
    assert build([])['source_hash'] != before
    assert build(source, today=date(2026, 12, 7))['source_hash'] != before
    ref = {**REF, 'version': '8'}
    assert pa.build_snapshot(ACCOUNT, PERSON, source, {REF['id']: ref}, CONSENTS,
                             today=TODAY, now=NOW)['source_hash'] != before


def ready(expected):
    return {'learning_enabled': True, 'status': 'ready', 'source_hash': expected['source_hash'],
            'analysis': deepcopy(expected['analysis']), 'consents': CONSENTS}


def test_hash_does_not_authorize_tampered_or_expired_signals():
    expected = build([meal(1, '2026-11-25', taste='good')]); row = ready(expected)
    assert pa.verified_snapshot(row, expected, now=NOW)
    row['analysis']['contextual'][0]['signal'] = 'avoid'
    assert pa.verified_snapshot(row, expected, now=NOW) is None
    assert pa.verified_snapshot(ready(expected), expected,
                                 now=datetime(2026, 12, 7, tzinfo=timezone.utc)) is None


def test_latest_withdrawal_overrides_existing_grant():
    assert not pa.processing_granted(CONSENTS + [
        {'purpose': 'ai_processing', 'decision': 'withdrawn', 'decided_at': '2026-11-02T00:00:00+09:00'}])


def test_consent_compares_instants_not_timezone_strings_and_fails_closed():
    grant = {'purpose': 'ai_processing', 'decision': 'granted', 'decided_at': '2026-11-01T00:00:00+09:00'}
    withdrawal = {'purpose': 'ai_processing', 'decision': 'withdrawn', 'decided_at': '2026-10-31T16:00:00Z'}
    assert not pa.processing_granted([grant, withdrawal])
    assert not pa.processing_granted([grant, {**withdrawal, 'decided_at': '2026-10-31T15:00:00Z'}])
    assert not pa.processing_granted([grant, {**withdrawal, 'decided_at': 'invalid'}])
    assert not pa.processing_granted([grant, {**withdrawal, 'decided_at': '2026-11-02T00:00:00'}])


def test_cache_replaces_the_same_fact_without_double_bonus(monkeypatch):
    meals = [meal(1, '2026-11-18'), meal(2, '2026-11-25', taste='good')]
    expected = build(meals); row = ready(expected); key = recipe_key(REF)
    monkeypatch.setattr(pa, 'analysis_rows', lambda *args: {MID: row})
    ratings = {(MID, key): ((date(2026, 11, 25), 'dinner', 'ME000002'), 1)}
    weeks = {(MID, key): {0: {'ME000001'}, 1: {'ME000002'}}}
    actual = pa.cached_current_ratings(SimpleNamespace(account_id=ACCOUNT), [PERSON], meals,
                                       {REF['id']: REF}, ratings, weeks, today=TODAY)
    assert actual == ratings
    state = {'explicit': [], 'ratings': {key: actual[(MID, key)][1]}, 'meals': weeks}
    points, _, _, recurring = score_preferences(state, [PERSON], key, [])
    assert points == 2 and recurring


def test_disabled_member_cannot_supply_learned_or_repeated_facts(monkeypatch):
    row = {'learning_enabled': False, 'status': 'disabled', 'consents': CONSENTS}
    monkeypatch.setattr(pa, 'analysis_rows', lambda *args: {MID: row})
    key = recipe_key(REF); weeks = {(MID, key): {0: {'ME000001'}, 1: {'ME000002'}}}
    ratings = {(MID, key): (('2026-11-25', 'dinner', 'ME000002'), 1)}
    assert pa.cached_current_ratings(SimpleNamespace(account_id=ACCOUNT), [PERSON], [], {},
                                       ratings, weeks, today=TODAY) == {}
    assert weeks == {}


def test_stale_snapshot_recomputes_from_live_facts(monkeypatch):
    old = build([meal(1, '2026-11-25', taste='good')]); row = ready(old)
    monkeypatch.setattr(pa, 'analysis_rows', lambda *args: {MID: row})
    meals = [meal(1, '2026-11-25', taste='bad')]; key = recipe_key(REF)
    ratings = {(MID, key): (('2026-11-25', 'dinner', 'ME000001'), -1)}
    assert pa.cached_current_ratings(SimpleNamespace(account_id=ACCOUNT), [PERSON], meals,
                                       {REF['id']: REF}, ratings, {}, today=TODAY) == ratings
