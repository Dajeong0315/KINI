"""Identifiers used as text by the LG_KINI account, member and meal tables."""

import re
from uuid import UUID


ENTITY_ID_PATTERN = r'[A-Za-z0-9_-]{1,160}'


def entity_id(value):
    """Keep stored IDs case-sensitive and accept UUID rows from older databases."""
    if isinstance(value, UUID):
        return str(value)
    if not isinstance(value, str) or not re.fullmatch(ENTITY_ID_PATTERN, value):
        raise ValueError('ID 형식을 확인해 주세요.')
    return value
