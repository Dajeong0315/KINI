"""Explicit current-PostgreSQL import boundary, never a public runtime route.

Legacy local data_releases/cloud-plan schemas remain independent. Callers own
source validation/rights review; a new release always starts in staging.
"""
import json
import re

from .catalog_identities import release_id as validate_release_id


def _postgres(db):
    if not getattr(db, 'is_postgres', False) or not hasattr(db, '_connection'):
        raise ValueError('current_catalog_postgres_required')


def create_release(db, *, source_code, source_revision, import_reference):
    """Use the installed RL default, not uuid4 or an offline max+1 guess."""
    _postgres(db)
    if any(not isinstance(v, str) or not v.strip() for v in (source_code, source_revision, import_reference)):
        raise ValueError('catalog_release_source_required')
    # A nested psycopg transaction is a savepoint, never an early caller commit.
    with db._connection.transaction():
        row = db.execute("""INSERT INTO sources.releases(source_code,source_revision,status,import_reference)
            VALUES (?,?,'staging',?) RETURNING id""", (source_code, source_revision, import_reference)).fetchone()
        identifier = str(row['id'])
        if not re.fullmatch(r'RL[0-9]{6}', identifier):
            raise ValueError('catalog_short_id_contract_required')
    return identifier


def add_evidence(db, *, release_id, external_id, field_name, evidence):
    """Append an EV row without rewriting source payloads or their hashes."""
    _postgres(db)
    release = validate_release_id(release_id)
    if not isinstance(evidence, dict) or any(not isinstance(v, str) or not v.strip() for v in (external_id, field_name)):
        raise ValueError('catalog_evidence_required')
    payload = json.dumps(evidence, ensure_ascii=False, allow_nan=False)
    with db._connection.transaction():
        row = db.execute("""INSERT INTO sources.evidence(release_id,external_id,field_name,evidence)
            VALUES (?,?,?,?::jsonb) RETURNING id""", (release, external_id, field_name, payload)).fetchone()
        identifier = str(row['id'])
        if not re.fullmatch(r'EV[0-9]{6}', identifier):
            raise ValueError('catalog_short_id_contract_required')
    return identifier
