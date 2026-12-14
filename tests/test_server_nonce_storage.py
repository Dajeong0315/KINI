"""Storage opt-in cannot alter wire nonces, proof hashes, or Vision requests."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import re
from uuid import UUID, uuid4, uuid5

import pytest

from app.services.private_nonces import nonce_storage, nonce_uuid, runtime_key, server_key, server_nonce


def test_inline_database_nonce_check_has_exact_128_bit_padding_without_worker_helpers():
    # Enumerate all possible final base64url chars: only zero padding bits pass.
    alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
    for suffix in alphabet:
        value = 'N' + 'A' * 21 + suffix
        accepted = bool(re.fullmatch(r'N[A-Za-z0-9_-]{21}[AQgw]', value))
        try:
            decoded = nonce_uuid(value)
        except ValueError:
            assert not accepted
        else:
            assert accepted and nonce_storage(decoded) == value


def test_default_predeploy_and_lossless_server_storage(monkeypatch):
    monkeypatch.delenv('KINI_SERVER_NONCES', raising=False)
    for identifier in (UUID(int=0), UUID(int=(1 << 128) - 1), uuid4()):
        original = str(identifier)
        assert server_nonce(identifier) == original
        monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
        stored = server_nonce(identifier)
        assert len(stored) == 23 and runtime_key(stored) == original
        assert uuid5(UUID(runtime_key(stored)), 'member') == uuid5(identifier, 'member')
        monkeypatch.delenv('KINI_SERVER_NONCES')
    monkeypatch.setenv('KINI_SERVER_NONCES', 'typo')
    with pytest.raises(ValueError):
        server_nonce(uuid4())


def test_mixed_save_namespaces_and_invalid_bit_padding(monkeypatch):
    monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
    for literal in (None, 'SR000001', 'CS000001', 'recipe:upstream'):
        assert server_key(literal) == literal
    with pytest.raises(ValueError):
        runtime_key('N' + '_' * 21 + '-')


def test_cooking_metadata_roundtrip_preserves_frozen_plan_and_confirmation_hash(monkeypatch):
    from app.services.cooking_storage import PLAN, CONFIRMATION, encode_ingredients, decode_ingredients
    from app.services.pre_cooking_substitutions import fingerprint
    monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
    line, request, meal = map(str, (uuid4(), uuid4(), uuid4()))
    frozen = {'ingredients_hash': '1' * 64, 'wire_id': line, 'request_id': request}
    confirmed = {'request_key': request, 'meal_request_key': meal, 'payload_hash': 'a' * 64,
                 'usage': [{'ingredient_id': 'bean', 'name': '콩', 'quantity_g': 30}], 'portions': []}
    original = [{'id': line, 'ingredient_id': 'bean', 'name': '콩', 'quantity_g': 30,
                 'quantity': 30, 'unit': 'g', PLAN: frozen, CONFIRMATION: confirmed}]
    before = deepcopy(original)
    materials, review = encode_ingredients(original, session_id='CS000001', short_ids=True)
    assert original == before and review['plan'] == frozen
    assert review['line_keys'] == {'L001': nonce_storage(line)}
    assert review['confirmation']['request_key'] == nonce_storage(request)
    assert review['confirmation']['meal_request_key'] == nonce_storage(meal)
    restored = decode_ingredients(materials, review)
    assert restored == before and fingerprint(restored) == fingerprint(before)
    assert encode_ingredients(restored, session_id='CS000001', previous_ingredients=materials,
                              previous_review=review, short_ids=True) == (materials, review)
    # Different spellings of one wire nonce must not create two material lines.
    with pytest.raises(ValueError):
        decode_ingredients(materials, {**review, 'line_keys': {'L001': line, 'L002': nonce_storage(line)}})


def test_tombstone_blocks_both_spellings_without_duplicate_or_other_settings_changes(monkeypatch):
    from app.services.private_deletion import STATE, storage_settings, assert_not_deleted, DeletionError
    monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
    key = str(uuid4())
    source = {STATE: {'requests': [key, key.upper(), nonce_storage(key), 'SR000001'], 'cooking': ['CS000001']},
              'unrelated': {'opaque': key}}
    stored = storage_settings(deepcopy(source))
    assert stored[STATE]['requests'] == [nonce_storage(key), 'SR000001']
    assert stored['unrelated'] == source['unrelated']
    for alias in (key, nonce_storage(key)):
        with pytest.raises(DeletionError):
            assert_not_deleted(None, alias, account_settings=stored)
    assert_not_deleted(None, str(uuid4()), account_settings=stored)


def test_conversation_alias_lookup_keeps_account_parent_scope_and_wire_echo(monkeypatch):
    from app.services.recommendation_conversations import Conversations, nonce
    monkeypatch.setenv('KINI_CONVERSATION_IDS', 'short_v1')
    monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
    session, turn = map(str, (uuid4(), uuid4()))
    calls = []
    class DB:
        def execute(self, query, args):
            calls.append((query, args))
            row = ({'id': 'CV000001', 'request_key': nonce_storage(session)}
                   if 'conversation_sessions' in query else {'id': 'CT000001', 'request_key': nonce_storage(turn)})
            return type('Cursor', (), {'fetchone': lambda self: row})()
    repo = type('Repo', (), {'db': DB(), 'account_id': 'H000001'})()
    service = Conversations(repo, None)
    assert nonce(service.session(session)) == session
    assert nonce(service.lookup_turn('CV000001', turn)) == turn
    assert calls[0][1] == ('H000001', nonce_storage(session))
    assert calls[1][1] == ('H000001', 'CV000001', nonce_storage(turn))
    assert all('account_id=?' in query for query, _ in calls)


def test_reminder_claim_stores_n23_but_wire_result_and_expiry_are_unchanged(monkeypatch):
    from app.services import meal_reminder_voice as voice
    from modules.meal_record.meal_reminders import KST, MealKey, ReminderState
    monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
    now = datetime(2026, 12, 14, 13, tzinfo=KST)
    key = MealKey('H000001', 'M000001', now.date(), 'lunch')
    data = {'member_id': key.member_id, 'meal_date': str(now.date()), 'meal_slot': key.meal_slot, 'attempt': 1}
    captured = {}
    class DB:
        def execute(self, query, args):
            if query.startswith('SELECT'):
                return type('Cursor', (), {'fetchone': lambda self: {'details': {'voice_delivery': captured['stored']}}})()
            if "voice_delivery,status" in query:
                assert args[4] == captured['stored']['claim_id']
            else:
                captured['stored'] = json.loads(args[0])
            return type('Cursor', (), {'rowcount': 1})()
    repo = type('Repo', (), {'db': DB(), 'account_id': key.household_id})()
    monkeypatch.setattr(voice, 'eligible', lambda *args: key)
    monkeypatch.setattr(voice.ReminderStore, 'get_reminder', lambda *args: ReminderState(key, 'notified', 1, 1, now))
    result = voice.claim(repo, {'draft': 'hold'}, data, now=now)
    assert nonce_uuid(captured['stored']['claim_id']) == result['claim_id']
    posted = {**data, 'claim_id': result['claim_id']}
    assert voice.verify(repo, {}, posted, now=now)[1] == result
    assert voice.delivery_result(repo, {**posted, 'status': 'played'})
    with pytest.raises(ValueError):
        voice.verify(repo, {}, posted, now=now + timedelta(seconds=90))
