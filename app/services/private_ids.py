"""Validate reviewed short private IDs and existing UUID identities."""
import re
import os
from uuid import UUID, uuid4

SHORT_ID = re.compile(r'(?:H|M|ME|SR|MS|RC|EM)[0-9]{6}')


def private_id(value):
    text = str(value)
    if SHORT_ID.fullmatch(text):
        return text
    return str(UUID(text))


def new_private_id(db, prefix):
    if prefix not in {'H', 'M', 'ME', 'SR', 'MS', 'RC', 'EM'}:
        raise ValueError('지원하는 ID 종류를 확인해 주세요.')
    if os.getenv('KINI_PRIVATE_STORAGE_VERSION') not in {'compact_v1', 'compact_v2'}:
        return str(uuid4())
    return db.execute('SELECT kini_private.next_short_id(?) AS id', (prefix,)).fetchone()['id']


def uuid_id(value):
    """UUID-only resources retain strict namespaces after introducing RC/EM IDs."""
    return str(UUID(str(value)))


def recommendation_id(value):
    text = str(value)
    return text if re.fullmatch(r'RC[0-9]{6}', text) else uuid_id(value)
