from uuid import UUID, uuid4

import pytest
from test_lg_kini_contract import http, db

from app.services.private_nonces import nonce_storage, nonce_uuid
from app.services.private_ids import cooking_id, new_resource_id, private_id


@pytest.mark.parametrize('value', [UUID(int=0), UUID(int=(1 << 128) - 1), uuid4()])
def test_nonce_codec_preserves_all_128_bits(value):
    stored = nonce_storage(value)
    assert len(stored) == 23 and stored.startswith('N')
    assert nonce_uuid(stored) == str(value)
    assert nonce_storage(stored) == stored


@pytest.mark.parametrize('value', ['N' + '_' * 21 + '-', 'N' + 'A' * 22 + '=', 'N' + 'A' * 21, 'N' + 'A' * 23])
def test_nonce_noncanonical_padding_and_truncated_bits_rejected(value):
    with pytest.raises(ValueError):
        nonce_uuid(value)


def test_code_predeploy_never_calls_missing_short_id_allocator(monkeypatch):
    monkeypatch.delenv('KINI_PRIVATE_CANONICAL_IDS', raising=False)
    class Database:
        def execute(self, *args):
            raise AssertionError('Legacy DB must not receive a new function call')
    for prefix in ('CS', 'CM', 'CA', 'OL'):
        UUID(new_resource_id(Database(), prefix))


def test_cooking_namespace_cannot_accept_another_resource():
    assert cooking_id('CS000001') == 'CS000001'
    for value in ('CM000001', 'RC000001', 'CS1', 'cs000001'):
        with pytest.raises(ValueError):
            cooking_id(value)
    for prefix in ('CS', 'CM', 'CA', 'OL'):
        assert private_id(prefix + '000001') == prefix + '000001'


def test_short_cooking_insert_uses_database_default_and_lossless_nonce(monkeypatch):
    from app.services.cooking_storage import insert_cooking
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS', 'short_v1')
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', 'compact_v2')
    identifier = str(uuid4())
    class Database:
        def execute(self, query, args):
            assert '(request_key,account_id,' in query
            assert query.endswith(' RETURNING id')
            assert nonce_uuid(args[0]) == identifier
            return 'cursor'
    repo = type('Repo', (), {'db': Database(), 'account_id': 'H000001'})()
    assert insert_cooking(repo, identifier, None, {'id': 'recipe:fixture'}, 'fixture', 1,
                          [{'id': str(uuid4()), 'ingredient_id': None, 'name': 'fixture', 'quantity_g': 1}]) == 'cursor'


def test_completed_original_payload_retry_uses_original_CS_nonce(monkeypatch):
    from app.services import lg_kini_cooking as cooking
    from app.services import private_deletion
    original = str(uuid4())
    body = {'confirmed': True, 'eaten_at': '2026-12-14T12:00:00+09:00',
            'items': [{'member_id': 'M000001', 'servings': 1}], 'inventory_event_ids': ['E000001']}
    digest = cooking.digest(body)
    draft = {'id': 'CS000001', 'request_key': nonce_storage(original), 'status': 'completed',
             'nutrition_per_serving': {}, 'ingredients': []}
    class Cursor:
        def fetchall(self):
            return [{'id': 'ME000001', 'payload_hash': digest}]
    class Database:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, query, args):
            assert 'save_request_key=?' in query and args == ('H000001', original)
            return Cursor()
    monkeypatch.setattr(cooking, 'lock_account', lambda repo: None)
    monkeypatch.setattr(cooking, 'session', lambda repo, key: draft)
    monkeypatch.setattr(private_deletion, 'assert_not_deleted', lambda *args, **kwargs: None)
    repo = type('Repo', (), {'db': Database(), 'account_id': 'H000001'})()
    assert cooking.complete(repo, 'CS000001', body)['record_id'] == 'ME000001'
    # Altering the original request stays a rejection, never an automatic approval.
    with pytest.raises(ValueError):
        cooking.complete(repo, 'CS000001', {**body, 'items': [{'member_id': 'M000001', 'servings': 2}]})


@pytest.mark.parametrize('boundary', ['canonical_cooking_reference', 'session'])
@pytest.mark.parametrize('mode', ['legacy_uuid', 'short_v1'])
def test_cooking_runtime_rejects_predeploy_cs_before_uuid_query(monkeypatch, boundary, mode):
    from app.services import lg_kini_cooking as cooking
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS', mode)
    calls = []
    class DB:
        def execute(self, query, args):
            calls.append((query, args))
            return type('Cursor', (), {'fetchone': lambda self: None})()
    repo = type('Repo', (), {'db': DB(), 'account_id': 'H000001'})()
    lookup = getattr(cooking, boundary)
    if mode == 'legacy_uuid':
        with pytest.raises(ValueError): lookup(repo, 'CS000001')
        assert calls == []
    elif boundary == 'canonical_cooking_reference':
        assert lookup(repo, 'CS000001') == 'CS000001'
        assert calls == []
    else:
        with pytest.raises(PermissionError): lookup(repo, 'CS000001')
        assert calls[-1][1] == ('H000001', 'CS000001')
    calls.clear()
    for invalid in ('CM000001', 'RC000001', 'CS1'):
        with pytest.raises(ValueError): lookup(repo, invalid)
    assert calls == []
    original = str(uuid4())
    if boundary == 'canonical_cooking_reference' and mode == 'legacy_uuid':
        assert lookup(repo, original) == original
    else:
        with pytest.raises(PermissionError): lookup(repo, original)
        assert calls[-1][1] == ('H000001', nonce_storage(original) if mode == 'short_v1' else original)


def test_http_predeploy_cs_and_foreign_namespace_are_400(http, monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS', 'legacy_uuid')
    client, headers = http
    for identifier in ('CS000001', 'CM000001', 'RC000001'):
        response = client.get('/api/cooking-sessions/' + identifier, headers=headers)
        assert response.status_code == 400, response.json
