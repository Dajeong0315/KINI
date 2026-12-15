"""128-bit event request-key binding; RPC and capture wire UUIDs stay unchanged."""
import base64
import re
from uuid import UUID

_UUID_TEXT = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def prior_event_key(value, column_type):
    """Bind the observed UUID/text column without casting its indexed key."""
    identifier = UUID(str(value))
    if column_type == 'uuid':
        return identifier
    if column_type == 'text':
        return 'N' + base64.urlsafe_b64encode(identifier.bytes).decode('ascii').rstrip('=')
    raise ValueError('unsupported_event_request_key_type')


def capture_wire(value):
    """Normalize only a typed UUID/N23 capture; natural capture names stay literal."""
    text = str(value)
    if re.fullmatch(r'N[A-Za-z0-9_-]{22}', text):
        identifier = UUID(bytes=base64.urlsafe_b64decode(text[1:] + '=='))
        if prior_event_key(identifier, 'text') == text:
            return str(identifier)
        return text
    return str(UUID(text)) if _UUID_TEXT.fullmatch(text) else text


def capture_forms(value):
    wire = capture_wire(value)
    return (wire, prior_event_key(wire, 'text')) if _UUID_TEXT.fullmatch(wire) else (wire, wire)


def stored_capture(value, column_type):
    if column_type not in {'uuid', 'text'}:
        raise ValueError('unsupported_event_request_key_type')
    wire, compact = capture_forms(value)
    return compact if column_type == 'text' else wire
