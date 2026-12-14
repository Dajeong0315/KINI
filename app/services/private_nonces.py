"""Lossless opaque storage for 128-bit request nonces, never sequential IDs."""
import base64
import re
from uuid import UUID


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
