"""Account-scoped fridge images. Never return credentials or raw errors."""
import base64
import binascii
from datetime import datetime
import json
import logging
import os
import re
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import requests

from .lg_kini_repository import obj
from .private_ids import fridge_id as parse_fridge_id, inventory_item_id
from .private_nonces import runtime_key, nonce_storage
from vision.db.storage_sql import short_inventory

TTL = 120
JPEG_PREFIX = 'data:image/jpeg;base64,'
MAX_CROP_BYTES = 1024 * 1024


class PhotoUnavailable(Exception):
    pass


def latest_photos(repo):
    # Ownership is established by the database, never by a client-supplied path.
    fields = 'wire_id AS id,latest_photo' if short_inventory() else 'id,latest_photo'
    rows = repo.db.execute(
        'SELECT ' + fields + ' FROM kini_private.fridges WHERE account_id=? ORDER BY id',
        (repo.account_id,)).fetchall()
    photos = []
    for row in rows:
        if row['latest_photo'] is None:
            continue
        try:
            photo = obj(row['latest_photo'])
            fridge_id = parse_fridge_id(row['id'])
            capture = runtime_key(photo['capture_id'])
            if not isinstance(capture, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', capture):
                raise ValueError()
            if photo['bucket'] != 'fridge-photos' or photo['path'] != f'{fridge_id}/{capture}.jpg':
                raise ValueError()
            captured = datetime.fromisoformat(photo['captured_at'].replace('Z', '+00:00'))
            if captured.tzinfo is None:
                raise ValueError()
            photos.append({'fridge_id': fridge_id, 'captured_at': captured.isoformat(),
                           'url': sign_photo(photo['path']), 'expires_in': TTL})
        except (ValueError, KeyError, TypeError, AttributeError):
            raise PhotoUnavailable() from None
    return {'photos': photos}


def shared_queue(repo):
    """Allow a rolling upgrade without writing to the schema at runtime."""
    if not hasattr(repo, '_has_fridge_queue'):
        repo._has_fridge_queue = bool(repo.db.execute("""
            SELECT 1 FROM pg_attribute
            WHERE attrelid='kini_private.fridges'::regclass AND attname='pending_objects'
              AND NOT attisdropped AND has_column_privilege(attrelid,attnum,'SELECT')
              AND has_column_privilege(attrelid,attnum,'UPDATE')
        """).fetchone()) if getattr(repo.db, 'is_postgres', False) else False
    return repo._has_fridge_queue


def frame_unknowns(account, fridge, frame):
    """Generate a stable request key for each object awaiting review."""
    capture = frame.get('capture_id')
    if not isinstance(capture, str) or not capture or not isinstance(frame.get('objects'), list):
        return
    for item in frame['objects']:
        if not isinstance(item, dict):
            continue
        if item.get('unknown') is not True and str(item.get('name')).strip().casefold() != 'unknown':
            continue
        if item.get('change') in ('stock_out', 'removed', 'out'):
            continue
        path = item.get('path')
        oid = item.get('object_id')
        if oid is None or oid == '':
            oid = path
        if type(oid) not in (str, int) or oid == '':
            continue
        identity = json.dumps(['kini-vision', account, fridge, capture, str(oid)], ensure_ascii=False)
        yield str(uuid5(NAMESPACE_URL, identity)), {
            'fridge_id': fridge, 'bucket': item.get('bucket', frame.get('bucket')), 'path': path,
            'needs_name': item.get('needs_name') is True,
            'capture': capture, 'image': item.get('image'), 'captured_at': frame.get('captured_at')}


def unknown_objects(repo):
    """Merge recent detections with the household's explicitly deferred photos."""
    extra = ',pending_objects' if shared_queue(repo) else ''
    rows = repo.db.execute(
        'SELECT id,latest_objects' + extra + ' FROM kini_private.fridges WHERE account_id=? ORDER BY id',
        (repo.account_id,)).fetchall()
    pending = {}
    for row in rows:
        fridge = parse_fridge_id(row['id'])
        saved = obj(row['pending_objects']) if extra else {}
        for key, entry in saved.items():
            if not isinstance(entry, dict) or entry.get('state') != 'pending':
                continue
            if not valid_copy(fridge, key, entry.get('path')):
                continue
            pending[key] = {**entry, 'fridge_id': fridge, 'deferred': True}
        for key, item in frame_unknowns(repo.account_id, fridge, obj(row['latest_objects'])):
            if key not in saved:
                pending[key] = item
    if pending:
        # Both UUID and compact N23 journals exist during the inventory migration.
        keys = [value for key in pending for value in (key, nonce_storage(key))]
        for event in repo.db.execute(
                "SELECT request_key FROM kini_private.inventory_events WHERE account_id=? AND status='applied' "
                "AND CAST(request_key AS TEXT) IN (" + ','.join('?' for _ in keys) + ')',
                (repo.account_id, *keys)):
            pending.pop(runtime_key(event['request_key']), None)
    return pending


def crop_path(fridge, capture, bucket, path):
    if bucket != 'fridge-photos' or not isinstance(capture, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', capture):
        raise PhotoUnavailable()
    prefix = f'{fridge}/{capture}/'
    if not isinstance(path, str) or not re.fullmatch(re.escape(prefix) + r'obj_[0-9]+\.jpg', path):
        raise PhotoUnavailable()
    return path


def transfer_registered_crop(repo, fridge, old_id, new_id):
    """Move only the explicit photo link, within the inventory correction transaction."""
    if not shared_queue(repo):
        return
    row = repo.db.execute('SELECT pending_objects FROM kini_private.fridges WHERE account_id=? AND id=? FOR UPDATE',
                          (repo.account_id, fridge)).fetchone()
    if not row:
        return
    saved = obj(row['pending_objects'])
    changed = False
    for entry in saved.values():
        if isinstance(entry, dict) and entry.get('state') == 'registered' and entry.get('inventory_item_id') == old_id:
            entry['inventory_item_id'] = new_id
            changed = True
    if changed:
        repo.db.execute('UPDATE kini_private.fridges SET pending_objects=?::jsonb WHERE account_id=? AND id=?',
                        (json.dumps(saved), repo.account_id, fridge))


def registered_crops(lots, frames):
    """Only an explicit lot link can replace the image of a manually registered item."""
    owners = {str(lot['id']): str(lot['fridge_id']) for lot in lots}
    matches = {}
    for row in frames:
        fridge = parse_fridge_id(row['id'])
        if fridge not in owners.values():
            continue
        saved = obj(row['pending_objects'])
        for key, entry in saved.items():
            if not isinstance(entry, dict) or entry.get('state') != 'registered':
                continue
            lot = entry.get('inventory_item_id')
            if isinstance(lot, str) and owners.get(lot) == fridge and valid_copy(fridge, key, entry.get('path')):
                matches[lot] = entry['path']
    return matches


def vision_receipts(repo, ids):
    """Only a Vision stock-in line links a lot to its original capture."""
    if not ids:
        return {}
    # Filter the journal in one query for the visible lots, then check exact JSON keys.
    events = repo.db.execute(
        "SELECT items FROM kini_private.inventory_events WHERE account_id=? AND source='vision' "
        "AND status='applied' AND event_type='stock_in' AND ("
        + ' OR '.join('CAST(items AS TEXT) LIKE ?' for _ in ids) + ')',
        (repo.account_id, *(f'%"{lot}"%' for lot in ids)))
    receipts = {}
    for event in events:
        for line in obj(event['items'], list):
            if not isinstance(line, dict) or not isinstance(line.get('capture_id'), str):
                continue
            lot = line.get('inventory_item_id')
            if isinstance(lot, str) and lot in ids:
                receipts.setdefault(lot, set()).add(runtime_key(line['capture_id']))
    return receipts


def inventory_photos(repo, ids):
    """Never share a new photo with an older lot in the same fridge slot."""
    lots = repo.db.execute(
        'SELECT id,fridge_id,ingredient_id,name,loc_x,loc_y,weight_info FROM kini_private.inventory_items '
        'WHERE account_id=? AND quantity>0 AND id IN (' + ','.join('?' for _ in ids) + ')',
        (repo.account_id, *ids)).fetchall()
    if not lots:
        return {}
    shared = shared_queue(repo)
    extra = ',pending_objects' if shared else ''
    frames = repo.db.execute(
        'SELECT id,latest_objects' + extra + ' FROM kini_private.fridges WHERE account_id=?',
        (repo.account_id,)).fetchall()
    crops = {}
    for row in frames:
        fridge = parse_fridge_id(row['id'])
        frame = obj(row['latest_objects'])
        if not isinstance(frame.get('objects'), list):
            continue
        for item in frame['objects']:
            if (not isinstance(item, dict) or item.get('unknown') is not False
                    or item.get('change') not in ('added', 'kept')
                    or not isinstance(item.get('loc'), str)):
                continue
            ingredient = item.get('ingredient_id')
            name = item.get('name')
            if not isinstance(name, str) or not name.strip() or name.strip().casefold() == 'unknown':
                continue
            if ingredient is not None and not isinstance(ingredient, str):
                continue
            try:
                path = crop_path(fridge, frame.get('capture_id'), item.get('bucket', frame.get('bucket')), item.get('path'))
            except PhotoUnavailable:
                continue
            key = (fridge, item['loc'], ingredient, None if ingredient else name.strip())
            crops.setdefault(key, set()).add((runtime_key(frame['capture_id']), path))
    matches = registered_crops(lots, frames) if shared else {}
    # A corrected label may no longer match the name detected in the original frame.
    sources = {}
    for lot in lots:
        original = obj(lot['weight_info']).get('photo_source_id')
        if original:
            sources[str(lot['id'])] = inventory_item_id(original)
    originals = {}
    if sources:
        originals = {str(row['id']): row for row in repo.db.execute(
            'SELECT id,fridge_id,ingredient_id,name,loc_x,loc_y FROM kini_private.inventory_items '
            'WHERE account_id=? AND quantity=0 AND id IN (' + ','.join('?' for _ in sources) + ')',
            (repo.account_id, *sources.values()))}
    candidates = {}
    for lot in lots:
        lot_id = str(lot['id'])
        if lot_id in matches or lot['loc_x'] is None or lot['loc_y'] is None:
            continue
        if lot_id in sources:
            source = originals.get(sources[lot_id])
            if not source or any(source[k] != lot[k] for k in ('fridge_id','loc_x','loc_y')):
                continue
            lot = source
        slot = f"{lot['loc_x']},{lot['loc_y']}"
        key = (lot['fridge_id'], slot, lot['ingredient_id'], None if lot['ingredient_id'] else lot['name'])
        if len(crops.get(key, ())) == 1:
            candidates[lot_id] = next(iter(crops[key]))
    receipts = vision_receipts(repo, {sources.get(key, key) for key in candidates})
    for lot_id, (capture, path) in candidates.items():
        if receipts.get(sources.get(lot_id, lot_id)) == {capture}:
            matches[lot_id] = path
    if not matches:
        return {}
    signed = sign_crops(sorted(set(matches.values())))
    return {lot: signed[path] for lot, path in matches.items() if path in signed}


def object_photo(item):
    if item.get('deferred'):
        return sign_photo(item['path'])
    # Vision also writes the crop directly, without a Storage bucket or path.
    image = item.get('image')
    if (isinstance(image, str) and image.startswith(JPEG_PREFIX) and
            len(image) <= len(JPEG_PREFIX) + 4 * ((MAX_CROP_BYTES + 2) // 3)):
        try:
            raw = base64.b64decode(image[len(JPEG_PREFIX):], validate=True)
        except (binascii.Error, ValueError):
            raw = b''
        if len(raw) <= MAX_CROP_BYTES and raw.startswith(b'\xff\xd8\xff') and raw.endswith(b'\xff\xd9'):
            return image
    return sign_photo(crop_path(item['fridge_id'], item['capture'], item['bucket'], item['path']))


def storage_config():
    base = os.getenv('SUPABASE_URL', '').rstrip('/')
    key = os.getenv('SUPABASE_SECRET_KEY', '')
    parsed = urlsplit(base)
    if (parsed.scheme != 'https' or not parsed.hostname or
            not parsed.hostname.endswith('.supabase.co') or parsed.netloc != parsed.hostname or
            parsed.path or parsed.query or parsed.fragment or not key):
        raise PhotoUnavailable()
    headers = {'apikey': key}
    if not key.startswith('sb_secret_'):
        headers['Authorization'] = f'Bearer {key}'
    return base, headers


def signed_url(base, path, signed):
    expected = f'/object/sign/fridge-photos/{path}?'
    if not isinstance(signed, str) or not signed.startswith(expected) or any(c in signed for c in ('#', '\\', '\r', '\n')):
        raise PhotoUnavailable()
    return f'{base}/storage/v1{signed}'


def sign_crops(paths):
    """One Storage request per visible page, skipping individual missing files."""
    base, headers = storage_config()
    try:
        response = requests.post(f'{base}/storage/v1/object/sign/fridge-photos', headers=headers,
                                 json={'paths': paths, 'expiresIn': TTL}, timeout=(2, 3), allow_redirects=False)
        if response.status_code != 200:
            raise PhotoUnavailable()
        entries = response.json()
        if not isinstance(entries, list):
            raise PhotoUnavailable()
    except (requests.RequestException, ValueError):
        raise PhotoUnavailable() from None
    urls = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get('error') or entry.get('path') not in paths:
            continue
        path = entry['path']
        try:
            urls[path] = signed_url(base, path, entry.get('signedURL'))
        except PhotoUnavailable:
            continue
    return urls


def sign_photo(path):
    base, headers = storage_config()
    try:
        response = requests.post(
            f'{base}/storage/v1/object/sign/fridge-photos/{path}',
            headers=headers,
            json={'expiresIn': TTL}, timeout=(3, 5), allow_redirects=False)
        if response.status_code != 200:
            raise PhotoUnavailable()
        signed = response.json()['signedURL']
        # Storage returns a relative URL; reject external or unexpected targets.
        return signed_url(base, path, signed)
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise PhotoUnavailable() from None


def valid_copy(fridge, key, path):
    try:
        return (str(UUID(key)) == key and isinstance(path, str) and
                bool(re.fullmatch(re.escape(f'{fridge}/pending/{key}/') + r'[a-f0-9]{32}\.jpg', path)))
    except (TypeError, ValueError, AttributeError):
        return False


def copy_crop(item, key):
    """Copy only a verified current crop. The Vision producer may replace it next frame."""
    url = object_photo(item)
    base, headers = storage_config()
    path = f"{item['fridge_id']}/pending/{key}/{uuid4().hex}.jpg"
    try:
        if url.startswith(JPEG_PREFIX):
            raw = base64.b64decode(url[len(JPEG_PREFIX):], validate=True)
        else:
            with requests.get(url, stream=True, timeout=(2, 4), allow_redirects=False) as response:
                if response.status_code != 200:
                    raise PhotoUnavailable()
                raw = response.raw.read(MAX_CROP_BYTES + 1)
        if len(raw) > MAX_CROP_BYTES or not raw.startswith(b'\xff\xd8\xff') or not raw.endswith(b'\xff\xd9'):
            raise PhotoUnavailable()
        result = requests.post(f'{base}/storage/v1/object/fridge-photos/{path}',
                               headers={**headers, 'Content-Type': 'image/jpeg'}, data=raw,
                               timeout=(2, 4), allow_redirects=False)
        if result.status_code not in (200, 201):
            raise PhotoUnavailable()
        return path
    except (requests.RequestException, OSError, ValueError):
        raise PhotoUnavailable() from None


def remove_copy(fridge, key, path):
    # Never remove the original Vision object, even if the stored metadata is corrupt.
    if not valid_copy(fridge, key, path):
        return
    try:
        base, headers = storage_config()
        result = requests.delete(f'{base}/storage/v1/object/fridge-photos', headers=headers,
                                 json={'prefixes': [path]}, timeout=(2, 3), allow_redirects=False)
        if result.status_code not in (200, 204, 404):
            raise PhotoUnavailable()
    except (requests.RequestException, PhotoUnavailable):
        logging.getLogger(__name__).warning('Deferred fridge photo cleanup failed')


def change_queue(repo, key, item, action, path=None, *, lot_id=None):
    """Caller holds the account lock. Forget stale dismissals on the next edit."""
    fridge = item['fridge_id']
    row = repo.db.execute('SELECT pending_objects,latest_objects FROM kini_private.fridges '
                          'WHERE account_id=? AND id=? FOR UPDATE', (repo.account_id, fridge)).fetchone()
    if not row:
        raise PermissionError()
    current = obj(row['latest_objects']).get('capture_id')
    saved = {k: v for k, v in obj(row['pending_objects']).items()
             if isinstance(v, dict) and (v.get('state') in ('pending', 'registered') or v.get('capture') == current)}
    saved.pop(key, None)
    expired = []
    if action == 'defer':
        saved[key] = {'state': 'pending', 'path': path, 'capture': item['capture'],
                      'captured_at': item.get('captured_at')}
    elif action == 'registered':
        if not lot_id or not valid_copy(fridge, key, path):
            raise ValueError()
        # Retire only our own copies, after commit, when another registration finds an empty lot.
        prior = {k: v for k, v in saved.items() if v.get('state') == 'registered'}
        if prior:
            active = {str(r['id']) for r in repo.db.execute(
                'SELECT id FROM kini_private.inventory_items WHERE account_id=? AND fridge_id=? AND quantity>0',
                (repo.account_id, fridge))}
            for old_key, entry in prior.items():
                if entry.get('inventory_item_id') not in active:
                    saved.pop(old_key)
                    expired.append((fridge, old_key, entry.get('path')))
        saved[key] = {'state': 'registered', 'inventory_item_id': lot_id, 'path': path,
                      'capture': item['capture'], 'captured_at': item.get('captured_at')}
    elif action == 'dismiss' and current == item['capture']:
        saved[key] = {'state': 'dismissed', 'capture': current}
    result = repo.db.execute('UPDATE kini_private.fridges SET pending_objects=?::jsonb '
                             'WHERE account_id=? AND id=? RETURNING id',
                             (json.dumps(saved), repo.account_id, fridge)).fetchone()
    if not result:
        raise PermissionError()
    return expired


def register_object(repo, key, item, ingredient_id, quantity, unit, *, custom_name=None, package_capacity=None):
    from .lg_kini_cooking import receive_inventory
    # Copy before locking stock. Deferred photos already have a durable private copy.
    uploaded = None
    if not item.get('deferred') and shared_queue(repo):
        try:
            uploaded = copy_crop(item, key)
        except PhotoUnavailable:
            logging.getLogger(__name__).warning('Inventory photo copy unavailable')
    try:
        result = receive_inventory(repo, key, ingredient_id, quantity, None, unit=unit,
                                   source_fridge_id=item['fridge_id'], photo_path=uploaded, custom_name=custom_name,
                                   **({'package_capacity': package_capacity} if package_capacity else {}))
        if result and result.pop('used_upload', False):
            uploaded = None
        return result
    finally:
        if uploaded:
            remove_copy(item['fridge_id'], key, uploaded)


def review_object(repo, key, action):
    from .lg_kini_cooking import lock_account
    item = unknown_objects(repo).get(key)
    if not item:
        return False
    # No database locks during network I/O. Recheck after taking the stock lock.
    path = copy_crop(item, key) if action == 'defer' and not item.get('deferred') else None
    try:
        with repo.db:
            lock_account(repo)
            current = unknown_objects(repo).get(key)
            if not current:
                return False
            if action == 'defer' and current.get('deferred'):
                return True
            change_queue(repo, key, current, action, path)
        path = None
        if current.get('deferred'):
            remove_copy(current['fridge_id'], key, current['path'])
        return True
    finally:
        if path:
            remove_copy(item['fridge_id'], key, path)
