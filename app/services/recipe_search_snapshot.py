"""Share the approved public recipe projection with short-lived search workers.

The file is a startup optimization, never a source of candidate IDs. PostgreSQL
still applies all filters, permissions and ordering on every search.
"""
import atexit
from contextlib import closing
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import tempfile
import threading


_SNAPSHOT = '_KINI_PUBLIC_SEARCH_SNAPSHOT'
# A new tuple (including an in-place release correction) invalidates the row.
_VERSION = "tableoid::text || ':' || ctid::text || ':' || xmin::text"


def _publish(release, fields, rows):
    data = json.dumps([release, fields, rows], ensure_ascii=False, separators=(',', ':'),
                      allow_nan=False, default=str).encode()
    with tempfile.NamedTemporaryFile(prefix='kini-public-', suffix='.json', delete=False) as file:
        path = Path(file.name)
        atexit.register(path.unlink, missing_ok=True)
        file.write(data)
    # Pass a single atomic descriptor to spawned workers. Never deserialize
    # executable objects or trust a modified, partial or previous run's file.
    os.environ[_SNAPSHOT] = sha256(data).hexdigest() + ':' + str(path)


def _warm():
    from .postgres_repository import connect_postgres
    from .lg_kini_repository import Repository, RECIPE_RELEASE_SQL, recipe_fields, recipe_cuisine_available
    try:
        with closing(connect_postgres()) as db:
            db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            source = '10000recipe'
            release = Repository._release_row(db.execute(RECIPE_RELEASE_SQL, (source,)).fetchone(), source)
            if not release:
                return
            fields = recipe_fields(False, True, search=True, cuisine=recipe_cuisine_available(db))
            rows = {}
            after = None
            while True:
                clause = ' AND id > ?' if after is not None else ''
                params = (release['release_id'], after) if after is not None else (release['release_id'],)
                batch = list(db.execute(f'''SELECT {_VERSION} AS _version, {fields}
                    FROM public.recipes WHERE release_id=?{clause} ORDER BY id LIMIT 2000''', params))
                for record in batch:
                    row = dict(record)
                    # PostgreSQL numeric is a Decimal, while the recipe parser
                    # accepts only numeric serving counts.
                    if row['servings'] is not None:
                        row['servings'] = float(row['servings'])
                    rows[row['id']] = (row.pop('_version'), row)
                if len(batch) < 2000:
                    break
                after = batch[-1]['id']
        _publish(release, fields, rows)
        logging.getLogger(__name__).info('Public recipe projection ready (%d rows)', len(rows))
    except Exception as exc:
        logging.getLogger(__name__).warning('Using direct recipe search (%s)', type(exc).__name__)


def start():
    os.environ.pop(_SNAPSHOT, None)
    threading.Thread(target=_warm, name='public-recipe-projection', daemon=True).start()


def _verified_time_search(db, rows, filtered, params, minutes):
    """Compare the exact ordered IDs and tuple versions without transferring every ID."""
    matches = []
    expected = sha256()
    for key, (version, row) in rows.items():
        duration = row.get('estimated_cook_time_minutes')
        if duration is None or not 1 <= duration <= minutes:
            continue
        matches.append(row)
        expected.update(f'{len(key)}:{key}:{version}\n'.encode('utf-8'))
    live = db.execute(f"""SELECT encode(sha256(convert_to(COALESCE(
        string_agg(length(id::text)::text || ':' || id::text || ':' || {_VERSION} || chr(10),
                   '' ORDER BY id), ''), 'UTF8')), 'hex') AS digest {filtered}""", params).fetchone()
    return matches if live['digest'] == expected.hexdigest() else None


def search(db, release, fields, filtered, params, *, time_only=None):
    descriptor = os.getenv(_SNAPSHOT)
    if not descriptor:
        return None
    try:
        digest, filename = descriptor.split(':', 1)
        data = Path(filename).read_bytes()
        if sha256(data).hexdigest() != digest:
            return None
        cached_release, projection, rows = json.loads(data)
    except (OSError, ValueError):
        return None
    if cached_release != release or projection != fields:
        return None
    if time_only is not None:
        matches = _verified_time_search(db, rows, filtered, params, time_only)
        if matches is not None:
            return matches
    # Match the exact existing SQL predicate, including time, name, cuisine
    # and required ingredients. Do not persist any of those request values.
    manifest = db.execute(f'''SELECT json_agg(json_build_array(id, {_VERSION}) ORDER BY id) AS versions
                              {filtered}''', params).fetchone()['versions'] or []
    changed = [key for key, version in manifest if key not in rows or rows[key][0] != version]
    if len(changed) > 100:
        return None
    # A few catalog corrections should not require downloading the full
    # release. Reapply every SQL predicate and keep the database's ID order.
    if changed:
        marks = ','.join('?' for _ in changed)
        fresh = db.execute(f'SELECT {fields} {filtered} AND id IN ({marks})', (*params, *changed))
        replacements = {row['id']: dict(row) for row in fresh}
        if len(replacements) != len(changed):
            return None
        for key in changed:
            rows[key] = (None, replacements[key])
    return [rows[key][1] for key, _ in manifest]
