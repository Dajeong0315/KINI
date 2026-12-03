"""Synthetic stock/profile fixtures; no real inventory or product data is edited."""
import json
from types import SimpleNamespace

from flask import Flask
import pytest

from app.services.recommendation_repository import open_db
from app.services.local_identity import create_account,login
from app.services.unit_conversion import convert_quantity
from app.services.quantity_models import UsagePreviewRequest, CapacityConfirmation
from app.services import quantity_service


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('KINI_DB_BACKEND','sqlite')
    monkeypatch.setenv('KINI_DB_PATH',str(tmp_path/'quantities.sqlite3'))
    db=open_db()
    create_account(db,'quantity-owner','synthetic-password-only',1)
    token=login(db,'quantity-owner','synthetic-password-only',1)
    db.execute("INSERT INTO ingredients(id,name,canonical_name,category,active,source_type) VALUES (50,'브로콜리','브로콜리','vegetable',TRUE,'official_imported')")
    db.execute("INSERT INTO inventory_items(id,household_id,ingredient_id,quantity,unit,quantity_g,data_status) VALUES (50,1,50,1,'개',NULL,'verified')")
    db.commit()
    yield db,token
    db.close()


def capacity(amount=1000.,unit='ml'):
    return {'amount':amount,'unit':unit,'per_unit':'팩','source':'package_label','confirmed':True}


def test_general_reference_keeps_original_and_marks_estimated(setup):
    db,_=setup
    c=convert_quantity(db,.5,'개',50,input_status='USER_ESTIMATED')
    assert c['quantity_g']==74 and c['original_quantity']==.5 and c['original_unit']=='개'
    assert c['quantity_status']=='SYSTEM_ESTIMATED' and c['input_status']=='USER_ESTIMATED'
    assert c['source_reference'].startswith('https://www.fda.gov/') and c['assumptions']
    assert c['source_version']=='fda-raw-vegetables-20261202'
    assert convert_quantity(db,.5,'개',50,preparation_state='cooked')['quantity_g'] is None


def test_confirmed_package_precedes_generic_table_and_does_not_become_density(setup):
    db,_=setup
    c=convert_quantity(db,.5,'팩',50,package_capacity=capacity(),input_status='USER_ESTIMATED')
    assert c['quantity']==500 and c['unit']=='ml' and c['quantity_g'] is None
    assert c['quantity_status']=='USER_ESTIMATED' and c['conversion_source']=='confirmed_package'
    p=capacity(200.,'g');p['per_unit']='개'
    assert convert_quantity(db,.5,'개',50,package_capacity=p)['quantity_g']==100


@pytest.mark.parametrize('value',[True,float('nan'),float('inf'),-1,1000001])
def test_invalid_quantity_never_becomes_a_number(setup,value):
    with pytest.raises(ValueError):convert_quantity(setup[0],value,'g')


def test_unknown_conversion_and_missing_food_mapping_stay_pending(setup):
    db,_=setup
    obj=UsagePreviewRequest(inventory_item_id=50,quantity=.5,unit='팩')
    r=quantity_service.preview(db,1,obj)
    assert r['conversion']['quantity_status']=='UNKNOWN'
    assert r['nutrition_status']=='pending' and r['nutrition_pending_reason']=='quantity_conversion_missing'
    assert all(v is None for v in r['nutrition_per_usage'].values()) and not r['persisted']


def test_saved_capacity_is_stock_specific_and_never_changes_stock(setup):
    db,_=setup
    before=dict(db.execute('SELECT * FROM inventory_items WHERE id=50').fetchone())
    quantity_service.confirm_capacity(db,1,50,CapacityConfirmation(package_capacity=capacity()))
    after=dict(db.execute('SELECT * FROM inventory_items WHERE id=50').fetchone())
    assert all(before[k]==after[k] for k in before if k!='quantity_details_json')
    assert json.loads(after['quantity_details_json'])['package_capacity']['amount']==1000
    preview=quantity_service.preview(db,1,UsagePreviewRequest(inventory_item_id=50,quantity=.5,unit='팩'))
    assert preview['conversion']['quantity']==500 and preview['conversion']['quantity_g'] is None
    with pytest.raises(LookupError):quantity_service.preview(db,2,UsagePreviewRequest(inventory_item_id=50,quantity=.5,unit='팩'))


def test_linked_volume_nutrition_uses_volume_and_missing_nutrients_remain_null(setup,monkeypatch):
    db,_=setup
    class Catalog:
        def ingredient_link(self,*_):return {'food_id':'milk','release_id':'published','expected_name':'synthetic milk'}
        def read(self,*_):return SimpleNamespace(item={'external_id':'milk','release_id':'published','name':'synthetic milk',
            'basis_amount':100.,'basis_unit':'ml','nutrients':{'energy_kcal':60.,'protein_g':3.}})
    monkeypatch.setattr(quantity_service,'RecommendationNutritionProvider',lambda:SimpleNamespace(catalog=Catalog()))
    obj=UsagePreviewRequest(inventory_item_id=50,quantity=.5,unit='팩',package_capacity=capacity(),input_status='USER_ESTIMATED')
    r=quantity_service.preview(db,1,obj)
    assert r['nutrition_per_usage']['energy_kcal']==300 and r['nutrition_per_usage']['protein_g']==15
    assert r['nutrition_per_usage']['sugar_g'] is None and r['nutrition_is_estimated']
    wrong=quantity_service.preview(db,1,obj.model_copy(update={'unit':'g'}))
    assert wrong['nutrition_status']=='pending' and wrong['nutrition_pending_reason']=='nutrition_basis_unit_mismatch'


def test_http_scope_and_explicit_capacity_confirmation(setup):
    from app.services.data_status_api import api
    db,token=setup
    app=Flask(__name__);app.register_blueprint(api);client=app.test_client()
    headers={'Authorization':'Bearer '+token}
    assert client.post('/api/inventory/usage-preview',json={'inventory_item_id':50,'quantity':.5,'unit':'개'}).status_code==401
    r=client.post('/api/inventory/usage-preview',headers=headers,json={'inventory_item_id':50,'quantity':.5,'unit':'개'})
    assert r.status_code==200 and r.json['conversion']['quantity_g']==74
    invalid={**capacity(),'confirmed':False}
    assert client.put('/api/data/inventory/items/50/capacity',headers=headers,json={'package_capacity':invalid}).status_code==400
    assert client.put('/api/data/inventory/items/50/capacity',headers=headers,json={'package_capacity':{**capacity(),'confirmed':1}}).status_code==400
    assert client.put('/api/data/inventory/items/50/capacity',headers=headers,json={'package_capacity':capacity()}).status_code==200
    db.execute("INSERT INTO households VALUES (2,'other')")
    db.execute("INSERT INTO inventory_items(id,household_id,ingredient_id,quantity,unit) VALUES (51,2,50,1,'팩')");db.commit()
    assert client.post('/api/inventory/usage-preview',headers=headers,json={'inventory_item_id':51,'quantity':1.,'unit':'팩'}).status_code==404


def test_revoked_catalog_release_does_not_turn_into_demo_nutrition(setup,monkeypatch):
    from app.services.public_catalog import PublicRecordMissing
    class Revoked:
        def ingredient_link(self,*_):return {'food_id':'revoked','release_id':'old','expected_name':'old'}
        def read(self,*_):raise PublicRecordMissing()
    monkeypatch.setattr(quantity_service,'RecommendationNutritionProvider',lambda:SimpleNamespace(catalog=Revoked()))
    r=quantity_service.preview(setup[0],1,UsagePreviewRequest(inventory_item_id=50,quantity=10.,unit='g'))
    assert r['nutrition_status']=='pending' and r['nutrition_pending_reason']=='reviewed_nutrition_link_missing'
    assert all(v is None for v in r['nutrition_per_usage'].values())


def test_legacy_db_supports_preview_and_returns_pending_for_capacity_without_ddl(setup,monkeypatch):
    import sqlite3
    from app.services import data_status_api
    db,token=setup
    path=db.execute('PRAGMA database_list').fetchone()['file']
    db.execute('ALTER TABLE inventory_items DROP COLUMN quantity_details_json');db.commit()
    before=[dict(r) for r in db.execute('SELECT * FROM inventory_items')]
    def old_db(*args,**kwargs):
        connection=sqlite3.connect(path);connection.row_factory=sqlite3.Row
        return connection
    monkeypatch.setattr(data_status_api,'open_db',old_db)
    app=Flask(__name__);app.register_blueprint(data_status_api.api);client=app.test_client()
    headers={'Authorization':'Bearer '+token}
    stock=client.get('/api/data/inventory',headers=headers)
    assert stock.status_code==200 and all(not i['capacity_storage_available'] for i in stock.json['items'])
    result=client.post('/api/inventory/usage-preview',headers=headers,json={
        'inventory_item_id':50,'quantity':.5,'unit':'팩','package_capacity':capacity()})
    assert result.status_code==200 and result.json['conversion']['quantity']==500
    assert not result.json['capacity_storage_available']
    saved=client.put('/api/data/inventory/items/50/capacity',headers=headers,json={'package_capacity':capacity()})
    assert saved.status_code==409 and saved.json['code']=='quantity_storage_not_ready'
    assert [dict(r) for r in db.execute('SELECT * FROM inventory_items')]==before
    assert 'quantity_details_json' not in {r['name'] for r in db.execute('PRAGMA table_info(inventory_items)')}
