from datetime import datetime, timezone
import json
from uuid import UUID, uuid4

import pytest

from app.services.private_nonces import inventory_nonce, nonce_storage


def test_inventory_nonce_flag_is_independent_and_preserves_original_rpc_uuid(monkeypatch):
    original = str(uuid4())
    monkeypatch.setenv('KINI_SERVER_NONCES', 'n23_v1')
    monkeypatch.delenv('KINI_INVENTORY_NONCES', raising=False)
    assert inventory_nonce(original) == original
    monkeypatch.setenv('KINI_INVENTORY_NONCES', 'n23_v1')
    assert inventory_nonce(original) == nonce_storage(original)
    monkeypatch.setenv('KINI_INVENTORY_NONCES', 'typo')
    with pytest.raises(ValueError):
        inventory_nonce(original)


def test_latest_photo_n23_capture_uses_unchanged_wire_object_path(monkeypatch):
    from app.services import fridge_photos as photos
    original = str(uuid4())
    photo = {'bucket': 'fridge-photos', 'path': 'F000001/' + original + '.jpg',
             'capture_id': nonce_storage(original), 'captured_at': datetime.now(timezone.utc).isoformat()}
    calls = []
    class DB:
        def execute(self, query, args):
            assert args == ('H000001',)
            return type('Cursor', (), {'fetchall': lambda self: [{'id': 'F000001', 'latest_photo': json.dumps(photo)}]})()
    repo = type('Repo', (), {'db': DB(), 'account_id': 'H000001'})()
    monkeypatch.setattr(photos, 'short_inventory', lambda: False)
    monkeypatch.setattr(photos, 'sign_photo', lambda path: calls.append(path) or 'signed-fixture')
    assert photos.latest_photos(repo)['photos'][0]['url'] == 'signed-fixture'
    assert calls == [photo['path']]


def test_inventory_is_absent_from_default_server_review():
    from scripts.database.build_server_nonce_review import build
    args = ('-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture', {'kini_private.fixture()': 'a'*32}, '-- server')
    assert 'kini.inventory_nonce_reviewed' not in build(*args)
    combined = build(*args, inventory_source='-- inventory')
    assert combined.index('-- server') < combined.index("kini.inventory_nonce_reviewed='true'") < combined.index('-- inventory')
    assert combined.index('LOCK TABLE') < combined.index('server_nonce_source_drift')


def test_restoration_offer_decodes_line_nonce_and_keeps_uuid_rpc_request(monkeypatch):
    from app.services import private_deletion as deletion
    from app.services import lg_kini_cooking as cooking
    original = str(uuid4())
    settings = {deletion.STATE: {'restore_offers': {'CS000001': {'status': 'pending'}}}}
    calls = []
    class Cursor:
        def __init__(self, rows): self.rows = rows
        def fetchall(self): return self.rows
        def fetchone(self): return next(iter(self.rows), None)
    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, query, args):
            calls.append((query, args))
            if "event_type IN ('cooking','stock_out')" in query:
                return Cursor([{'id': 'E000001', 'items': [{'id': nonce_storage(original),
                    'inventory_item_id': 'I000001', 'delta': -2, 'unit': 'g'}]}])
            if 'original_item_id' in query:
                assert args == ('H000001', 'E000001', nonce_storage(original))
                return Cursor([])
            if 'SELECT quantity,unit' in query:
                return Cursor([{'quantity': 5, 'unit': 'g'}])
            if 'apply_inventory_event' in query:
                assert "'manual',?::text" in query
                UUID(args[1])
                assert args[3] == 'CS000001'
                assert json.loads(args[4])[0]['original_item_id'] == original
                return Cursor([{'id': 'E000002'}])
            raise AssertionError(query)
    repo = type('Repo', (), {'db': DB(), 'account_id': 'H000001'})()
    monkeypatch.setenv('KINI_PRIVATE_CANONICAL_IDS', 'short_v1')
    monkeypatch.setattr(deletion, 'settings', lambda repo: settings)
    monkeypatch.setattr(deletion, 'linked_meals', lambda *args: False)
    monkeypatch.setattr(deletion, 'lock_account', lambda *args: None)
    monkeypatch.setattr(deletion, 'save_settings', lambda *args: None)
    monkeypatch.setattr(cooking, 'canonical_cooking_reference', lambda repo, value: value)
    offer = deletion.restoration_offers(repo)[0]
    assert offer['items'][0]['item_id'] == original
    result = deletion.respond_restoration(repo, 'CS000001', {'action': 'restore', 'confirmed': True,
                'items': [{'event_id': 'E000001', 'item_id': original}]})
    assert result['status'] == 'restored'
