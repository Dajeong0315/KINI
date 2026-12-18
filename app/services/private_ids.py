"""Validate reviewed short private IDs and existing UUID identities."""
import re
import os
from uuid import UUID, uuid4

SHORT_ID = re.compile(r'(?:H|M|ME|SR|MS|RC|EM|CS|CM|CA|OL)[0-9]{6}')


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


def inventory_item_id(value):
    """Current compact lot IDs are I+6 digits; UUID lots remain compatible."""
    text = str(value)
    return text if re.fullmatch(r'I[0-9]{6}', text) else uuid_id(value)


def inventory_event_id(value):
    """Journal identities differ from their immutable UUID request/line IDs."""
    text = str(value)
    return text if re.fullmatch(r'E[0-9]{6}', text) else uuid_id(value)


def fridge_id(value):
    """Canonical F IDs and original UUID fridges share only this boundary."""
    text = str(value)
    return text if re.fullmatch(r'F[0-9]{6}', text) else uuid_id(value)


def recommendation_id(value):
    text = str(value)
    return text if re.fullmatch(r'RC[0-9]{6}', text) else uuid_id(value)


def cooking_id(value):
    text = str(value)
    return text if re.fullmatch(r'CS[0-9]{6}', text) else uuid_id(value)


def canonical_private_storage():
    """Opt in only after the separately reviewed identity DDL has committed."""
    return os.getenv('KINI_PRIVATE_CANONICAL_IDS') == 'short_v1'


def new_resource_id(db, prefix):
    if prefix not in {'CS', 'CM', 'CA', 'OL'}:
        raise ValueError('지원하는 ID 종류를 확인해 주세요.')
    if not canonical_private_storage():
        return str(uuid4())
    return db.execute('SELECT kini_private.next_resource_id(?) AS id', (prefix,)).fetchone()['id']
