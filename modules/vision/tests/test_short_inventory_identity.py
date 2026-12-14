"""FR config retains the old UUID for offline work, photos and retry hashes."""
from pathlib import Path
from types import SimpleNamespace
import threading
import uuid
import pytest
import config
import supabase_sync as sync
from db import pg_client
from db import repository as ledger
from fake_pg import ACC,FRIDGE,OTHER_FRIDGE
from test_db_repository import change
from test_fridge_photo import FakeStorage,shot,T0


@pytest.fixture(params=['combined','fridge_only'])
def repo(monkeypatch,request):
    monkeypatch.setenv('KINI_INVENTORY_IDS','short_v1' if request.param=='combined' else 'legacy_uuid')
    monkeypatch.setenv('KINI_FRIDGE_IDS','short_v1')
    def offline(**kwargs):
        pytest.fail('Offline queue identity must not connect to the DB')
    return ledger.Repository(pg_client.Clients(factory=offline),log=lambda _:None,
        account_id=ACC,fridge_id='FR000001',fridge_wire_id=FRIDGE)


def test_fr_config_requires_wire_alias_and_does_not_change_retry_fingerprint(repo):
    assert pg_client.identity_problems(ACC,'FR000001',FRIDGE)==[]
    assert any('SUPABASE_FRIDGE_WIRE_ID' in value for value in pg_client.identity_problems(ACC,'FR000001',''))
    assert repo.wire_fridge_id==FRIDGE
    value=change()
    assert ledger.payload_hash(value,repo.wire_fridge_id)==ledger.payload_hash(value,uuid.UUID(FRIDGE))


def test_resolver_checks_owned_canonical_and_wire_identity(repo,monkeypatch):
    class Cursor:
        def execute(self,query,params):
            assert query==ledger.SQL_RESOLVE_FRIDGE and params==(ACC,'FR000001','FR000001')
        def fetchone(self):return {'id':'FR000001','wire_id':FRIDGE}
    monkeypatch.setattr(repo,'_read',lambda callback:callback(Cursor()))
    assert repo._ids()==(ACC,'FR000001')
    monkeypatch.setattr(Cursor,'fetchone',lambda _: {'id':'FR000001','wire_id':OTHER_FRIDGE})
    with pytest.raises(ledger.DbError,match='config'):
        repo._ids()


def test_existing_offline_queue_is_not_discarded_when_config_becomes_fr(repo):
    queue=object.__new__(sync.InventorySync)
    queue.repo=repo;queue.lock=threading.Lock();queue.outbox=Path('unused');queue.legacy=Path('unused-legacy')
    job={'v':sync.JOB_VERSION,'fridge_id':FRIDGE,'type':'apply','capture_id':'queued'}
    sent=[];saved=[]
    queue._load=lambda _: [job]
    queue._save=lambda values:saved.append(values)
    queue._to_legacy=lambda _:pytest.fail('The same fridge UUID queue must stay eligible')
    queue.worker=SimpleNamespace(run=lambda value:sent.append(value))
    queue.log=lambda _:None
    assert queue._job(type='apply')['fridge_id']==FRIDGE
    assert queue._send([])==0 and sent==[job] and saved==[[]]


def test_photo_upload_keeps_existing_uuid_object_prefix(repo,tmp_path,monkeypatch):
    monkeypatch.setattr(config,'CAPTURE_DIR',tmp_path)
    monkeypatch.setattr(config,'FRIDGE_PHOTO_ENABLED',True)
    monkeypatch.setattr(config,'FRIDGE_PHOTO_BUCKET','fridge-photos')
    stored=[]
    repo.set_latest_photo=lambda value:(stored.append(value) is None,None)
    worker=sync.Worker(repo,lambda _:None,alert=lambda _:None,review=lambda _:None)
    worker._storage=FakeStorage()
    worker._update_fridge_photo(shot('short-fr-photo',T0))
    assert stored[0]['path']==FRIDGE+'/short-fr-photo.jpg'
    assert ('fridge-photos',FRIDGE+'/short-fr-photo.jpg') in worker._storage.objects
