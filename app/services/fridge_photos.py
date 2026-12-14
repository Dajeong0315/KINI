"""Account-scoped private Storage links. Never return credentials or raw errors."""
from datetime import datetime
import os
import re
from urllib.parse import urlsplit

import requests

from .lg_kini_repository import obj
from .private_ids import fridge_id as parse_fridge_id
from .private_nonces import runtime_key
from modules.vision.db.storage_sql import short_inventory

TTL = 120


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


def sign_photo(path):
    base = os.getenv('SUPABASE_URL', '').rstrip('/')
    key = os.getenv('SUPABASE_SECRET_KEY', '')
    parsed = urlsplit(base)
    if (parsed.scheme != 'https' or not parsed.hostname or
            not parsed.hostname.endswith('.supabase.co') or parsed.netloc != parsed.hostname or
            parsed.path or parsed.query or parsed.fragment or not key):
        raise PhotoUnavailable()
    try:
        headers = {'apikey': key}
        if not key.startswith('sb_secret_'):
            headers['Authorization'] = f'Bearer {key}'
        response = requests.post(
            f'{base}/storage/v1/object/sign/fridge-photos/{path}',
            headers=headers,
            json={'expiresIn': TTL}, timeout=(3, 5), allow_redirects=False)
        if response.status_code != 200:
            raise PhotoUnavailable()
        signed = response.json()['signedURL']
        # Storage returns a relative URL; reject external or unexpected targets.
        expected = f'/object/sign/fridge-photos/{path}?'
        if not isinstance(signed, str) or not signed.startswith(expected) or any(c in signed for c in ('#', '\\', '\r', '\n')):
            raise PhotoUnavailable()
        return f'{base}/storage/v1{signed}'
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise PhotoUnavailable() from None
