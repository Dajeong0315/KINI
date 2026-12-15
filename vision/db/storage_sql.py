"""Explicit inventory storage boundary; business UUIDs and payloads stay unchanged.

Only qualified table identifiers in executable SQL are routed. Literal JSON,
regclass strings, comments, function bodies and parameter values are untouched.
This module has no Vision/model dependencies and also serves the API adapter.
"""
import os
import re


_TABLES = {'inventory_items': 'inventory_items_wire', 'inventory_events': 'inventory_events_wire'}
_SQL = re.compile(
    r"(?P<literal>'(?:''|\\.|[^'\\])*')"
    r'|(?-i:(?P<dollar>\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$).*?(?P=dollar))'
    r'|(?P<comment>--[^\n]*|/\*.*?\*/)'
    r'|(?P<table>(?<![\w"])(?:kini_private|"kini_private")\s*\.\s*'
    r'(?:inventory_items|inventory_events|"inventory_items"|"inventory_events")(?![\w"]))',
    re.S | re.I,
)


def short_inventory():
    value = os.getenv('KINI_INVENTORY_IDS', 'legacy_uuid')
    if value not in ('', 'legacy_uuid', 'short_v1'):
        raise ValueError('Unsupported inventory storage version')
    return value == 'short_v1'


def storage_sql(query):
    if not short_inventory() or not isinstance(query, str):
        return query

    def replace(match):
        if not match.group('table'):
            return match.group(0)
        name = re.split(r'\s*\.\s*', match.group('table'))[-1].strip('"').lower()
        return 'kini_private.' + _TABLES[name]

    return _SQL.sub(replace, query)


class StorageCursor:
    """Keep raw-cursor callers on the same explicit SQL boundary."""
    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, query, params=None, **kwargs):
        return self._cursor.execute(storage_sql(query), params, **kwargs)

    def executemany(self, query, params_seq, **kwargs):
        return self._cursor.executemany(storage_sql(query), params_seq, **kwargs)

    def __getattr__(self, key):
        return getattr(self._cursor, key)

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, *args):
        return self._cursor.__exit__(*args)

    def __iter__(self):
        return iter(self._cursor)
