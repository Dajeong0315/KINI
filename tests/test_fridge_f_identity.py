"""F storage identities do not widen nonce or other entity namespaces."""
from types import SimpleNamespace
import pytest

from app.services.private_ids import fridge_id, uuid_id, inventory_item_id
from app.services import fridge_photos

UUID='10000000-0000-4000-8000-000000000001'

@pytest.mark.parametrize('value',['F000001',UUID])
def test_fridge_boundary(value):
    assert fridge_id(value)==value

@pytest.mark.parametrize('value',['F1','f000001','FR000001','I000001','F000001/other'])
def test_other_shapes_are_rejected(value):
    with pytest.raises(ValueError):fridge_id(value)

def test_fridge_ids_are_not_request_or_lot_ids():
    for validator in (uuid_id,inventory_item_id):
        with pytest.raises(ValueError):validator('F000001')

@pytest.mark.parametrize('prefix,allowed',[('F000001',True),('F000002',False),(UUID,False)])
def test_signing_requires_the_owned_canonical_photo_prefix(monkeypatch,prefix,allowed):
    class DB:
        def execute(self,sql,params):
            assert 'WHERE account_id=?' in sql and params==('H000001',)
            return self
        def fetchall(self):
            return [{'id':'F000001','latest_photo':{'bucket':'fridge-photos',
                'path':prefix+'/capture.jpg','capture_id':'capture',
                'captured_at':'2026-12-14T03:00:00+00:00'}}]
    monkeypatch.delenv('KINI_INVENTORY_IDS',raising=False)
    signed=[]
    monkeypatch.setattr(fridge_photos,'sign_photo',lambda path:signed.append(path) or 'signed')
    repo=SimpleNamespace(account_id='H000001',db=DB())
    if allowed:
        assert fridge_photos.latest_photos(repo)['photos'][0]['fridge_id']=='F000001'
        assert signed==['F000001/capture.jpg']
    else:
        with pytest.raises(fridge_photos.PhotoUnavailable):fridge_photos.latest_photos(repo)
        assert signed==[]
