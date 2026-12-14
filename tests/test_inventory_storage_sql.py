"""The opt-in boundary changes SQL identifiers, never business values."""
import pytest
from modules.vision.db.storage_sql import storage_sql


def test_legacy_inventory_sql_is_exactly_unchanged(monkeypatch):
    monkeypatch.delenv('KINI_INVENTORY_IDS', raising=False)
    query="SELECT * FROM kini_private.inventory_items WHERE id=?"
    assert storage_sql(query)==query


def test_only_qualified_executable_inventory_identifiers_are_routed(monkeypatch):
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1')
    source='''SELECT 'kini_private.inventory_items', $$kini_private.inventory_events$$,
      "id" FROM "kini_private"."inventory_items" i
      JOIN kini_private.inventory_events e ON e.account_id=i.account_id
      -- kini_private.inventory_items
      /* kini_private.inventory_events */
      WHERE e.items @> ? AND to_regclass('kini_private.inventory_events') IS NOT NULL'''
    expected=source.replace('"kini_private"."inventory_items" i','kini_private.inventory_items_wire i').replace(
        'JOIN kini_private.inventory_events e','JOIN kini_private.inventory_events_wire e')
    assert storage_sql(source)==expected
    assert storage_sql('SELECT * FROM inventory_items')=='SELECT * FROM inventory_items'
    assert storage_sql('SELECT * FROM public.inventory_items')=='SELECT * FROM public.inventory_items'
    assert storage_sql('SELECT * FROM kini_private.inventory_items_backup')=='SELECT * FROM kini_private.inventory_items_backup'


def test_unknown_inventory_version_fails_explicitly(monkeypatch):
    monkeypatch.setenv('KINI_INVENTORY_IDS','unexpected')
    with pytest.raises(ValueError,match='storage version'):
        storage_sql('SELECT 1')


def test_numbered_dollar_body_is_unchanged_while_outside_sql_is_routed(monkeypatch):
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1')
    body='$body1$SELECT * FROM kini_private.inventory_items$body1$'
    query='DO '+body+'; SELECT * FROM kini_private.inventory_events'
    assert storage_sql(query)=='DO '+body+'; SELECT * FROM kini_private.inventory_events_wire'


def test_short_fridge_photo_reads_wire_alias_and_preserves_private_object_path(monkeypatch):
    from types import SimpleNamespace
    from app.services import fridge_photos
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1')
    wire='10000000-0000-4000-8000-000000000001'
    photo={'bucket':'fridge-photos','path':wire+'/capture.jpg','capture_id':'capture','captured_at':'2026-12-14T00:00:00+00:00'}
    class DB:
        def execute(self,query,params):
            assert 'wire_id AS id' in query
            return SimpleNamespace(fetchall=lambda:[{'id':wire,'latest_photo':photo}])
    calls=[]
    monkeypatch.setattr(fridge_photos,'sign_photo',lambda path:calls.append(path) or 'signed-test')
    result=fridge_photos.latest_photos(SimpleNamespace(db=DB(),account_id='H000001'))
    assert result['photos'][0]['fridge_id']==wire and calls==[photo['path']]


def test_old_raw_preview_contract_refuses_short_ids_before_connecting(monkeypatch):
    from app.services.lg_kini_preview_api import database,ScopeError
    import psycopg
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1')
    monkeypatch.setattr(psycopg,'connect',lambda *a,**k:pytest.fail('Raw preview must not touch the DB'))
    with pytest.raises(ScopeError,match='lg_kini_v2') as error:
        with database():pytest.fail('Incompatible preview must not run')
    assert error.value.status==503


def test_fr_only_mode_never_routes_canonical_ie_tables(monkeypatch):
    from modules.vision.db.storage_sql import short_fridge,short_inventory
    monkeypatch.setenv('KINI_INVENTORY_IDS','legacy_uuid')
    monkeypatch.setenv('KINI_FRIDGE_IDS','short_v1')
    assert short_fridge() and not short_inventory()
    query='SELECT id FROM kini_private.inventory_items UNION SELECT id FROM kini_private.inventory_events'
    assert storage_sql(query)==query


def test_fr_flag_validates_conflicting_old_combined_mode(monkeypatch):
    from modules.vision.db.storage_sql import short_fridge
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1')
    monkeypatch.delenv('KINI_FRIDGE_IDS',raising=False)
    assert short_fridge()  # Existing combined II/IE/FR installations remain explicit opt-in.
    monkeypatch.setenv('KINI_FRIDGE_IDS','legacy_uuid')
    with pytest.raises(ValueError,match='requires short fridge'):
        short_fridge()
    monkeypatch.setenv('KINI_INVENTORY_IDS','legacy_uuid')
    monkeypatch.setenv('KINI_FRIDGE_IDS','bad')
    with pytest.raises(ValueError,match='fridge storage version'):
        short_fridge()
