"""Lossless opaque storage for 128-bit request nonces, never sequential IDs."""
import base64
import os
import re
from uuid import UUID

_UUID_TEXT = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
_N23 = re.compile(r'N[A-Za-z0-9_-]{22}')


def nonce_uuid(value):
    text = str(value)
    if re.fullmatch(r'N[A-Za-z0-9_-]{22}', text):
        raw = base64.urlsafe_b64decode(text[1:] + '==')
        result = UUID(bytes=raw)
        if nonce_storage(result) != text:
            raise ValueError('요청 식별자의 정규 형식을 확인해 주세요.')
        return str(result)
    return str(UUID(text))


def nonce_storage(value):
    identifier = UUID(nonce_uuid(value)) if str(value).startswith('N') else UUID(str(value))
    return 'N' + base64.urlsafe_b64encode(identifier.bytes).decode('ascii').rstrip('=')


def server_nonce_storage():
    """Server-owned columns only; never changes the Vision request-key contract."""
    value = os.getenv('KINI_SERVER_NONCES', 'legacy_uuid')
    if value not in ('', 'legacy_uuid', 'n23_v1'):
        raise ValueError('서버 요청 식별자 저장 버전을 확인해 주세요.')
    return value == 'n23_v1'


def server_nonce(value):
    """Encode a SQL parameter only after hashing/uuid5 used the original UUID."""
    original = nonce_uuid(value)
    return nonce_storage(original) if server_nonce_storage() else original


def runtime_key(value):
    """Mixed save/tombstone namespaces retain SR and other existing literals."""
    if value is None:
        return None
    text = str(value)
    return nonce_uuid(text) if _N23.fullmatch(text) or _UUID_TEXT.fullmatch(text) else text


def server_key(value):
    """Only declared nonce-shaped values change; this is not a JSON walker."""
    if value is None:
        return None
    text = str(value)
    return server_nonce(text) if _N23.fullmatch(text) or _UUID_TEXT.fullmatch(text) else text


def inventory_nonce_storage():
    """Independent rollout: the actual Vision PC must support text request keys."""
    value = os.getenv('KINI_INVENTORY_NONCES', 'legacy_uuid')
    if value not in ('', 'legacy_uuid', 'n23_v1'):
        raise ValueError('재고 요청 식별자 저장 버전을 확인해 주세요.')
    return value == 'n23_v1'


def inventory_nonce(value):
    original = nonce_uuid(value)
    return nonce_storage(original) if inventory_nonce_storage() else original
