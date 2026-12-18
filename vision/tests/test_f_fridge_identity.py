"""Current F configuration preserves retry namespaces without changing I/E."""
import uuid
import pytest
from db import pg_client
from db import repository as ledger
from fake_pg import ACC,FRIDGE
from test_db_repository import change
from contextlib import nullcontext
from types import SimpleNamespace

@pytest.mark.parametrize('legacy',['',FRIDGE])
def test_f_config_uses_text_sql_and_separate_photo_namespace(monkeypatch,legacy):
    monkeypatch.delenv('KINI_INVENTORY_IDS',raising=False)
    repo=ledger.Repository(None,log=lambda _:None,account_id=ACC,
        fridge_id='F000001',fridge_wire_id=legacy)
    assert pg_client.identity_problems(ACC,'F000001',legacy)==[]
    assert repo._ids()==(ACC,'F000001')
    assert repo.photo_fridge_id=='F000001'
    assert repo.wire_fridge_id==(legacy or 'F000001')
    if legacy:
        assert ledger.payload_hash(change(),repo.wire_fridge_id)==ledger.payload_hash(change(),uuid.UUID(FRIDGE))

def test_original_uuid_connection_also_uses_inferred_text_parameter(monkeypatch):
    monkeypatch.delenv('KINI_INVENTORY_IDS',raising=False)
    repo=ledger.Repository(None,log=lambda _:None,account_id=ACC,fridge_id=FRIDGE,fridge_wire_id='')
    assert repo._ids()==(ACC,FRIDGE)
    assert repo.photo_fridge_id==FRIDGE

def test_invalid_legacy_namespace_is_not_silently_accepted(monkeypatch):
    monkeypatch.delenv('KINI_INVENTORY_IDS',raising=False)
    assert pg_client.identity_problems(ACC,'F000001','F000002')
    repo=ledger.Repository(None,log=lambda _:None,account_id=ACC,
        fridge_id='F000001',fridge_wire_id='F000002')
    with pytest.raises(ledger.DbError):repo._ids()
    with pytest.raises(ledger.DbError):_ = repo.wire_fridge_id

def test_f_reads_set_only_transaction_local_account_scope(monkeypatch):
    monkeypatch.delenv('KINI_INVENTORY_IDS',raising=False)
    calls=[]
    cursor=SimpleNamespace(execute=lambda sql,params:calls.append((sql,params)),close=lambda:None)
    conn=SimpleNamespace(transaction=lambda:nullcontext(),cursor=lambda **kwargs:cursor)
    clients=SimpleNamespace(get=lambda role:conn)
    repo=ledger.Repository(clients,log=lambda _:None,account_id=ACC,fridge_id='F000001',fridge_wire_id='')
    assert repo._read(lambda _:42)==42
    assert calls==[("select set_config('kini.account_id', %s, true)",(ACC,))]

def test_photo_upload_uses_f_while_retry_hash_keeps_reviewed_legacy(monkeypatch,tmp_path):
    import config
    import supabase_sync as sync
    from test_fridge_photo import FakeStorage,shot,T0
    monkeypatch.delenv('KINI_INVENTORY_IDS',raising=False)
    monkeypatch.setattr(config,'CAPTURE_DIR',tmp_path)
    monkeypatch.setattr(config,'FRIDGE_PHOTO_ENABLED',True)
    monkeypatch.setattr(config,'FRIDGE_PHOTO_BUCKET','fridge-photos')
    repo=ledger.Repository(None,log=lambda _:None,account_id=ACC,fridge_id='F000001',fridge_wire_id=FRIDGE)
    photos=[]
    repo.set_latest_photo=lambda photo:(photos.append(photo) is None,None)
    worker=sync.Worker(repo,lambda _:None,alert=lambda _:None,review=lambda _:None)
    worker._storage=FakeStorage()
    worker._update_fridge_photo(shot('f-capture',T0))
    assert photos[0]['path']=='F000001/f-capture.jpg'
    assert ('fridge-photos','F000001/f-capture.jpg') in worker._storage.objects
    assert repo.wire_fridge_id==FRIDGE
