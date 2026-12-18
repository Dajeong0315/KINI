"""Actual inventory HTTP boundaries for compact I/E and legacy UUID identities.

Fast cases use the shared SQLite contract fixture (not a PostgreSQL guard test).
The optional journal case uses only the existing owned disposable PG fixture.
"""
import json
import os
from uuid import UUID, uuid4

import pytest
from tests.test_lg_kini_contract import db, http, ACCOUNT, OTHER
from tests.test_inventory_ie_compatibility_postgres import ie_pg, actor


CAPACITY = {'amount': 250.0, 'unit': 'g', 'per_unit': '팩',
            'source': 'package_label', 'confirmed': True}


def lot(db, identifier, *, account=ACCOUNT, quantity=125.5, unit='g'):
    db.execute('''INSERT INTO kini_private.inventory_items
        (id,account_id,ingredient_id,name,quantity,unit,weight_info,received_at)
        VALUES (?,?,?,?,?,?,?,?)''', (identifier, account, 'ingredient:bean', '콩',
        quantity, unit, json.dumps({'status': 'unknown', 'note': 'preserve'}),
        '2026-12-01T00:00:00+09:00'))


def snapshot(db):
    # Requests roll back on rejection; seed rows must already be committed.
    db.connection.commit()
    return {name: [tuple(row) for row in db.execute(f'SELECT * FROM kini_private.{name} ORDER BY id')]
            for name in ('accounts', 'inventory_items', 'inventory_events')}


@pytest.mark.parametrize('registered', [True, False])
def test_rename_selected_lot_keeps_photo_and_storage(http, db, monkeypatch, registered):
    from app.services import fridge_photos as photos
    from app.services.private_nonces import inventory_nonce
    client, headers = http
    old, sibling = 'I000001', 'I000002'
    for field in ('fridge_id', 'loc_x', 'loc_y'):
        db.execute(f'ALTER TABLE kini_private.inventory_items ADD COLUMN {field} TEXT')
    db.execute('CREATE TABLE kini_private.fridges(id TEXT, account_id TEXT, latest_objects TEXT, pending_objects TEXT)')
    lot(db, old)
    lot(db, sibling)
    lot(db, 'I000003', account=OTHER)
    db.execute("UPDATE kini_private.inventory_items SET fridge_id='F000001',loc_x='L',loc_y='2' WHERE id=?", (old,))
    db.execute('UPDATE kini_private.accounts SET settings=? WHERE id=?',
               (json.dumps({'inventory_storage_classes': {old:'long_term'}}), ACCOUNT))
    key = str(uuid4())
    path = f'F000001/pending/{key}/{uuid4().hex}.jpg' if registered else 'F000001/c1/obj_1.jpg'
    pending = {key:dict(state='registered', inventory_item_id=old, path=path)} if registered else {}
    frame = dict(capture_id='c1', bucket='fridge-photos', objects=[] if registered else [
        dict(name='콩', ingredient_id='ingredient:bean', loc='L,2', unknown=False, change='added', path=path)])
    db.execute('INSERT INTO kini_private.fridges VALUES (?,?,?,?)',
               ('F000001', ACCOUNT, json.dumps(frame), json.dumps(pending)))
    if not registered:
        db.execute("INSERT INTO kini_private.inventory_events(account_id,source,event_type,status,items) "
                   "VALUES (?,'vision','stock_in','applied',?)",
                   (ACCOUNT, json.dumps([{'inventory_item_id':old,'capture_id':'c1'}])))
    monkeypatch.setattr(photos, 'shared_queue', lambda repo: True)
    monkeypatch.setattr(photos, 'sign_crops', lambda paths: {p:'signed:'+p for p in paths})
    before = snapshot(db)
    url = '/api/data/inventory/items/'
    body = {'name':'  콩 (화장품)  ', 'quantity':125.5, 'client_event_id':str(uuid4())}
    for name in (' ', None, 'UNKNOWN', 'x'*151, '악성\x00입력', 1):
        assert client.patch(url+old, headers=headers, json={**body, 'name':name}).status_code == 400
    assert client.patch(url+'I000003', headers=headers, json=body).status_code == 403
    assert snapshot(db) == before
    execute = db.execute
    def journal(sql, params=()):
        if 'apply_inventory_event(' not in sql:
            return execute(sql, params)
        owner, nonce, digest, _, source, _, balance, delta, reason, _, target, _, after, _, _ = params
        assert (source, balance, delta, reason) == (old, 125.5, -125.5, 'inventory_name_correction')
        execute('UPDATE kini_private.inventory_items SET quantity=0 WHERE id=?', (source,))
        execute('UPDATE kini_private.inventory_items SET quantity=? WHERE id=?', (float(after), target))
        execute("INSERT INTO kini_private.inventory_events(account_id,request_key,payload_hash,event_type,status,items) "
                "VALUES (?,?,?,'adjust','applied',?)", (owner, inventory_nonce(nonce), digest,
                json.dumps([{'inventory_item_id':source}, {'inventory_item_id':target}])))
    monkeypatch.setattr(db, 'execute', journal)
    saved = client.patch(url+old, headers=headers, json=body)
    assert saved.status_code == 200, saved.json
    new = saved.json['inventory_item_id']
    assert client.patch(url+old, headers=headers, json=body).json == saved.json
    assert client.patch(url+old, headers=headers, json={**body, 'name':'다른 음식'}).status_code == 409
    rows = {r['id']:r for r in client.get('/api/data/inventory',headers=headers).json['items']}
    assert old not in rows and rows[sibling]['name'] == '콩'
    assert rows[new]['name'] == '콩 (화장품)' and not rows[new]['has_nutrition'] and rows[new]['ingredient_id'] is None
    assert rows[new]['storage_class_override'] == 'long_term' and rows[new]['received_at'] == rows[sibling]['received_at']
    images = client.get(f'/api/fridges/inventory-photos?items={new},{old},{sibling}',headers=headers)
    assert images.json['photos'] == {new:'signed:'+path}


@pytest.mark.parametrize('identifier', ['I000001', str(uuid4())], ids=['compact', 'uuid'])
def test_lot_list_storage_capacity_preview_preserve_quantity(http, db, identifier):
    client, headers = http
    lot(db, identifier)
    lot(db, 'I000002', account=OTHER)
    path = '/api/data/inventory/items/' + identifier
    listed = client.get('/api/data/inventory', headers=headers)
    assert listed.status_code == 200
    item, = listed.json['items']
    assert (item['id'], item['quantity'], item['unit']) == (identifier, 125.5, 'g')
    result = client.put(path + '/storage-class', headers=headers, json={'storage_class': 'long_term'})
    assert result.status_code == 200
    settings = json.loads(db.execute('SELECT settings FROM kini_private.accounts WHERE id=?', (ACCOUNT,)).fetchone()[0])
    assert settings['inventory_storage_classes'] == {identifier: 'long_term'}
    result = client.put(path + '/capacity', headers=headers, json={'package_capacity': CAPACITY})
    assert result.status_code == 200 and result.json['inventory_item_id'] == identifier
    assert result.json['stock_quantity_unchanged'] is True
    before = snapshot(db)
    preview = client.post('/api/inventory/usage-preview', headers=headers,
                          json={'inventory_item_id': identifier, 'quantity': 25.5, 'unit': 'g'})
    assert preview.status_code == 200 and preview.json['inventory_item_id'] == identifier
    assert preview.json['conversion']['quantity'] == 25.5
    assert preview.json['nutrition_per_usage']['energy_kcal'] == 25.5
    assert snapshot(db) == before  # Preview never consumes or records stock.
    row = db.execute('SELECT quantity,unit,weight_info FROM kini_private.inventory_items WHERE id=?', (identifier,)).fetchone()
    assert tuple(row)[:2] == (125.5, 'g')
    assert json.loads(row['weight_info']) == {'status': 'unknown', 'note': 'preserve', 'package_capacity': CAPACITY}


def test_lot_weight_overrides_default_without_changing_quantity(http, db):
    client, headers = http
    lot(db, 'I000001', quantity=.6, unit='팩')
    db.execute("UPDATE kini_private.inventory_items SET name='두부' WHERE id='I000001'")
    lot(db, 'I000002', quantity=1, unit='개')
    db.connection.commit()
    path = '/api/data/inventory/items/I000001'
    first, second = client.get('/api/data/inventory', headers=headers).json['items']
    assert first['quantity_g'] == 180 and first['grams_per_unit'] == 300 and second['quantity_g'] is None
    result = client.put(path + '/capacity', headers=headers, json={'package_capacity':CAPACITY})
    assert result.status_code == 200 and result.json['stock_quantity_unchanged']
    first, second = client.get('/api/data/inventory', headers=headers).json['items']
    assert first['quantity'] == .6 and first['quantity_g'] == 150 and second['quantity_g'] is None
    before = snapshot(db)
    for bad in [{'per_unit':'개'}, {'unit':'ml'}, {'amount':-5}, {'amount':True}, {'confirmed':False}]:
        result = client.patch(path, headers=headers, json={'quantity':.5,'unit':'팩','package_capacity':{**CAPACITY,**bad}})
        assert result.status_code in (400, 422)
    assert snapshot(db) == before


def item_request(client, headers, identifier, action):
    path = '/api/data/inventory/items/' + identifier
    if action == 'patch':
        return client.patch(path, headers=headers, json={'quantity': 25.5, 'unit': 'g'})
    if action == 'delete':
        return client.delete(path, headers=headers)
    if action == 'storage-class':
        return client.put(path + '/storage-class', headers=headers, json={'storage_class': 'regular'})
    if action == 'capacity':
        return client.put(path + '/capacity', headers=headers, json={'package_capacity': CAPACITY})
    return client.post('/api/inventory/usage-preview', headers=headers,
                       json={'inventory_item_id': identifier, 'quantity': 2.0, 'unit': 'g'})


@pytest.mark.parametrize('action', ['patch', 'delete', 'storage-class', 'capacity', 'usage-preview'])
@pytest.mark.parametrize('identifier,expected', [('E000001', 400), ('I1', 400),
    ('I000001x', 400), ('RC000001', 400), ('I000002', 403)])
def test_item_routes_reject_wrong_namespace_malformed_and_foreign_without_writes(http, db, action, identifier, expected):
    client, headers = http
    lot(db, 'I000001')
    lot(db, 'I000002', account=OTHER)
    before = snapshot(db)
    assert item_request(client, headers, identifier, action).status_code == expected
    assert snapshot(db) == before


@pytest.mark.parametrize('identifier', ['E000001', str(uuid4())], ids=['compact', 'uuid'])
def test_event_confirmation_and_rejection_keep_nonce_and_quantity_contract(http, db, identifier):
    client, headers = http
    lot(db, 'I000001')
    # This fixture's UUID DEFAULT is replaced only to model the actual E default.
    db.connection.create_function('gen_random_uuid', 0, lambda: identifier)
    nonce = str(uuid4())
    body = {'source': 'manual', 'action': 'stock_out', 'client_event_id': nonce,
            'detected_label': '콩', 'ingredient_id': 'ingredient:bean',
            'inventory_item_id': 'I000001', 'quantity': 25.5, 'unit': 'g'}
    response = client.post('/api/data/inventory/events', headers=headers, json=body)
    assert response.status_code == 201 and response.json['event_id'] == identifier
    assert client.post('/api/data/inventory/events', headers=headers, json=body).json['event_id'] == identifier
    confirmation = {key: body[key] for key in ('ingredient_id', 'inventory_item_id', 'quantity', 'unit')}
    route = '/api/data/inventory/events/' + identifier
    before = snapshot(db)
    changed = client.post(route + '/confirm', headers=headers, json={**confirmation, 'quantity': 25.0})
    assert changed.status_code == 400 and snapshot(db) == before
    for _ in range(2):
        result = client.post(route + '/confirm', headers=headers, json=confirmation)
        assert result.status_code == 200 and result.json['event_id'] == identifier
    assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=?', ('I000001',)).fetchone()[0] == 100
    row = db.execute('SELECT request_key,items FROM kini_private.inventory_events WHERE id=?', (identifier,)).fetchone()
    assert row['request_key'] == nonce
    line, = json.loads(row['items'])
    UUID(line['id'])
    assert (line['inventory_item_id'], line['before'], line['after'], line['delta']) == ('I000001', 125.5, 100, -25.5)
    before = snapshot(db)
    assert client.post(route + '/reject', headers=headers, json={}).status_code == 400
    assert snapshot(db) == before
    rejected = 'E000002' if identifier.startswith('E') else str(uuid4())
    db.connection.create_function('gen_random_uuid', 0, lambda: rejected)
    draft = client.post('/api/data/inventory/events', headers=headers, json={**body, 'client_event_id': str(uuid4())})
    assert draft.status_code == 201
    result = client.post('/api/data/inventory/events/' + rejected + '/reject', headers=headers, json={})
    assert result.status_code == 200 and result.json == {'event_id': rejected, 'status': 'rejected'}
    assert db.execute('SELECT quantity FROM kini_private.inventory_items WHERE id=?', ('I000001',)).fetchone()[0] == 100


@pytest.mark.parametrize('action', ['confirm', 'reject'])
@pytest.mark.parametrize('identifier,expected', [('I000001', 400), ('E1', 400),
    ('E000001x', 400), ('RC000001', 400), ('E000002', 403)])
def test_event_routes_reject_wrong_namespace_malformed_and_foreign_without_writes(http, db, action, identifier, expected):
    client, headers = http
    lot(db, 'I000001')
    db.execute('''INSERT INTO kini_private.inventory_events
        (id,account_id,request_key,event_type,status,items) VALUES (?,?,?,'stock_out','pending','[]')''',
        ('E000002', OTHER, str(uuid4())))
    before = snapshot(db)
    response = client.post(f'/api/data/inventory/events/{identifier}/{action}', headers=headers,
        json={'ingredient_id': 'ingredient:bean', 'inventory_item_id': 'I000001', 'quantity': 1.0, 'unit': 'g'})
    assert response.status_code == expected and snapshot(db) == before


@pytest.mark.parametrize('nonce', ['I000001', 'E000001', 'not-a-uuid'])
def test_inventory_ids_never_replace_request_nonces(http, db, nonce):
    client, headers = http
    lot(db, 'I000001')
    before = snapshot(db)
    bodies = [('/api/data/inventory/events', {'source': 'manual', 'action': 'stock_out',
        'client_event_id': nonce, 'detected_label': '콩', 'ingredient_id': 'ingredient:bean',
        'inventory_item_id': 'I000001', 'quantity_g': 1}),
        ('/api/data/inventory/stock-in', {'client_event_id': nonce, 'ingredient_id': 'ingredient:bean', 'quantity_g': 1})]
    for path, body in bodies:
        assert client.post(path, headers=headers, json=body).status_code == 400
    assert client.patch('/api/data/inventory/items/I000001', headers=headers,
        json={'quantity': 25.5, 'unit': 'g', 'client_event_id': nonce}).status_code == 400
    assert snapshot(db) == before


@pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS') != '1', reason='owned disposable PG opt-in')
def test_postgres_inventory_rename_preserves_original_and_relinks_ingredient(ie_pg, actor):
    from decimal import Decimal
    from app.services.lg_kini_cooking import receive_inventory, update_inventory_quantity
    repo, _, ingredient, fridge = actor
    lot_id = receive_inventory(repo, str(uuid4()), ingredient, Decimal('250'), None)['inventory_item_id']
    nonce = str(uuid4())
    def rename(name):
        return update_inventory_quantity(repo, lot_id, Decimal('250'), request_id=nonce, name=name)
    custom = rename('우리집 간식')
    assert custom != lot_id and rename('우리집 간식') == custom
    assert rename('다른 간식') is None
    restored = update_inventory_quantity(repo, custom, Decimal('2'), unit='개', request_id=str(uuid4()), name=ingredient)
    rows = {row['id']: row for row in repo.db.execute(
        'SELECT * FROM kini_private.inventory_items WHERE account_id=?', (repo.account_id,))}
    assert len(rows) == 3
    assert rows[lot_id]['name'] == ingredient and rows[lot_id]['quantity'] == 0
    assert rows[custom]['name'] == '우리집 간식' and rows[custom]['ingredient_id'] is None
    assert rows[custom]['quantity'] == 0
    assert rows[restored]['ingredient_id'] == ingredient and rows[restored]['quantity'] == 2
    assert rows[restored]['unit'] == '개' and str(rows[restored]['fridge_id']) == fridge
    assert rows[restored]['received_at'] == rows[lot_id]['received_at']


@pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS') != '1', reason='owned disposable PG opt-in')
@pytest.mark.parametrize('legacy', [False, True], ids=['compact', 'uuid'])
def test_real_postgres_http_patch_delete_journal_and_replay(ie_pg, actor, monkeypatch, legacy):
    import psycopg
    from flask import Flask
    from decimal import Decimal
    from app.services import lg_kini_api as module
    from app.services.lg_kini_cooking import receive_inventory
    dsn, connect = ie_pg
    repo, _, ingredient, _ = actor
    if legacy:
        # Same text schema accepts historical UUID rows and journal defaults.
        with psycopg.connect(dsn) as admin:
            for table in ('inventory_items', 'inventory_events'):
                admin.execute(f'ALTER TABLE kini_private.{table} ALTER COLUMN id SET DEFAULT gen_random_uuid()::text')
    try:
        received = receive_inventory(repo, str(uuid4()), ingredient, Decimal('125.5'), None)
        identifier = received['inventory_item_id']
        assert (identifier.startswith('I')) is not legacy
        monkeypatch.setenv('KINI_DB_CONTRACT', 'lg_kini_v2')
        monkeypatch.setenv('KINI_SESSION_SECRET', 'isolated-http-contract-at-least-32-characters')
        monkeypatch.setattr(module, 'open_db', connect)
        app = Flask(__name__); app.testing = True; app.register_blueprint(module.api)
        client = app.test_client()
        headers = {'Authorization': 'Bearer ' + module.signer().dumps({'account_id': repo.account_id, 'auth_version': 1})}
        path = '/api/data/inventory/items/' + identifier
        nonce = str(uuid4())
        body = {'quantity': 25.5, 'unit': 'g', 'client_event_id': nonce}
        for _ in range(2):
            response = client.patch(path, headers=headers, json=body)
            assert response.status_code == 200 and response.json['inventory_item_id'] == identifier
        assert client.patch(path, headers=headers, json={**body, 'quantity': 25.0}).status_code == 409
        with psycopg.connect(dsn) as admin:
            assert admin.execute('SELECT quantity,unit FROM kini_private.inventory_items WHERE id=%s', (identifier,)).fetchone() == (Decimal('25.5'), 'g')
            assert admin.execute('SELECT count(*) FROM kini_private.inventory_events WHERE account_id=%s AND request_key=%s', (repo.account_id, nonce)).fetchone()[0] == 1
        assert client.delete(path, headers=headers).status_code == 200
        assert client.delete(path, headers=headers).status_code == 200
        with psycopg.connect(dsn) as admin:
            assert admin.execute('SELECT quantity,unit FROM kini_private.inventory_items WHERE id=%s', (identifier,)).fetchone() == (0, 'g')
            rows = admin.execute('SELECT id,items,request_key FROM kini_private.inventory_events WHERE account_id=%s', (repo.account_id,)).fetchall()
            assert len(rows) == 3  # receipt, one correction, one zeroing; no replay deduction.
            for event, lines, request in rows:
                UUID(str(request)); UUID(lines[0]['id'])
                assert lines[0]['inventory_item_id'] == identifier
                assert (event.startswith('E')) is not legacy
    finally:
        if legacy:
            with psycopg.connect(dsn) as admin:
                for table, prefix in [('inventory_items', 'I'), ('inventory_events', 'E')]:
                    admin.execute(f"ALTER TABLE kini_private.{table} ALTER COLUMN id SET DEFAULT kini_private.next_short_id('{prefix}')")

@pytest.mark.parametrize('unit,balance,amount,remaining', [('kg', 1.25, .25, 1.0), ('개', 3.5, 1.25, 2.25)])
def test_short_event_original_unit_confirmation_never_invents_grams(http, db, unit, balance, amount, remaining):
    client, headers = http
    lot(db, 'I000001', quantity=balance, unit=unit)
    db.connection.create_function('gen_random_uuid', 0, lambda: 'E000001')
    body = {'source': 'manual', 'action': 'stock_out', 'client_event_id': str(uuid4()),
        'detected_label': '콩', 'ingredient_id': 'ingredient:bean',
        'inventory_item_id': 'I000001', 'quantity': amount, 'unit': unit}
    assert client.post('/api/data/inventory/events', headers=headers, json=body).status_code == 201
    confirmation = {key: body[key] for key in ('ingredient_id', 'inventory_item_id', 'quantity', 'unit')}
    assert client.post('/api/data/inventory/events/E000001/confirm', headers=headers, json=confirmation).status_code == 200
    row = db.execute('SELECT quantity,unit,weight_info FROM kini_private.inventory_items WHERE id=?', ('I000001',)).fetchone()
    assert tuple(row)[:2] == (remaining, unit)
    line, = json.loads(db.execute('SELECT items FROM kini_private.inventory_events WHERE id=?', ('E000001',)).fetchone()[0])
    assert line['quantity'] == amount and line['delta'] == -amount and line['unit'] == unit
    assert 'quantity_g' not in line
    assert json.loads(row['weight_info']) == {'status': 'unknown', 'note': 'preserve'}


@pytest.mark.parametrize('measured', [False, True])
def test_manual_grams_keep_pack_balance_and_legacy_measured_weight(http, db, measured):
    client, headers = http
    lot(db, 'I000001', quantity=1, unit='팩')
    info = {'status':'measured','grams':250} if measured else {'status':'unknown','package_capacity':CAPACITY}
    db.execute('UPDATE kini_private.inventory_items SET weight_info=? WHERE id=?', (json.dumps(info), 'I000001'))
    db.connection.create_function('gen_random_uuid', 0, lambda: 'E000001')
    item = {'ingredient_id':'ingredient:bean','inventory_item_id':'I000001','quantity_g':100}
    body = {**item, 'source':'manual','action':'stock_out','client_event_id':str(uuid4()),'detected_label':'콩'}
    assert client.post('/api/data/inventory/events', headers=headers, json=body).status_code == 201
    for _ in range(2):
        assert client.post('/api/data/inventory/events/E000001/confirm',headers=headers,json=item).status_code == 200
    row, = client.get('/api/data/inventory', headers=headers).json['items']
    assert (row['quantity'],row['unit'],row['quantity_g']) == (.6, '팩', 150)


@pytest.mark.parametrize('quantity', [0, -1, True, 1000001])
def test_short_lot_patch_invalid_quantities_still_fail_without_mutation(http, db, quantity):
    client, headers = http
    lot(db, 'I000001')
    before = snapshot(db)
    result = client.patch('/api/data/inventory/items/I000001', headers=headers,
                          json={'quantity': quantity, 'unit': 'g'})
    assert result.status_code == 400 and snapshot(db) == before
