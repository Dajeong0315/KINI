"""128-bit event request-key binding; RPC and capture UUIDs stay unchanged."""
import base64
from uuid import UUID


def prior_event_key(value, column_type):
    """Bind the observed UUID/text column without casting its indexed key."""
    identifier = UUID(str(value))
    if column_type == 'uuid':
        return identifier
    if column_type == 'text':
        return 'N' + base64.urlsafe_b64encode(identifier.bytes).decode('ascii').rstrip('=')
    raise ValueError('unsupported_event_request_key_type')
