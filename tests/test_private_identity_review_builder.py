import gzip
import hashlib
import json
import sys

import pytest

from scripts.catalog.build_catalog_identity_review import (
    CAPTURE_SEARCH_PATH, CAPTURE_TIMEZONE, FRESHNESS_SQL, PROJECT_REF, TABLES,
)
from scripts.database.build_private_identity_review import (
    admin_freshness_guard, function_freshness_checks, main,
)


def admin_metadata(cooking_count=0):
    counts = dict.fromkeys(TABLES, 0)
    counts['kini_private.cooking_sessions'] = cooking_count
    return {'project_ref': PROJECT_REF, 'snapshot_role': 'postgres',
            'capture_search_path': CAPTURE_SEARCH_PATH, 'capture_timezone': CAPTURE_TIMEZONE,
            'visibility': 'full_admin', 'tables': counts,
            'schema_acl_sequence_sha256': 'a' * 64, 'preserved_relations': {}}


def runtime_metadata():
    names = ('validate_private_row', 'member_ai_preference_valid', 'compact_candidate_valid',
             'apply_inventory_event', 'protect_embedded_references', 'next_short_id',
             'compact_cooking_review_valid')
    return {'functions': [{'schema_name': 'kini_private', 'function_name': name,
                           'identity_arguments': '', 'definition': name + ' definition'}
                          for name in names]}


@pytest.mark.parametrize('rows', [[], [{'id': 'a'}], [{'id': 'a'}, {'id': 'a'}]])
def test_partial_or_duplicate_cooking_capture_is_rejected(rows):
    with pytest.raises(ValueError, match='partial, duplicated, or stale'):
        admin_freshness_guard(admin_metadata(2), rows)


def test_app_visible_snapshot_cannot_claim_admin_freshness():
    contract = admin_metadata()
    contract['visibility'] = 'partial'
    with pytest.raises(ValueError):
        admin_freshness_guard(contract, [])
    contract = admin_metadata()
    del contract['tables']['sources.evidence']
    with pytest.raises(ValueError):
        admin_freshness_guard(contract, [])


def test_guard_binds_exact_digest_counts_and_scope_after_catalog_locks():
    result = admin_freshness_guard(admin_metadata(1), [{'id': 'a'}])
    assert result.index('LOCK TABLE') < result.index(FRESHNESS_SQL)
    assert "IF actual IS DISTINCT FROM '" + 'a' * 64 + "'" in result
    assert "IF n<>1 THEN RAISE EXCEPTION 'private_admin_relation_count_drift:kini_private.cooking_sessions'" in result
    assert 'IS DISTINCT FROM ARRAY[' in result
    for table in TABLES:
        assert 'FROM ' + table + ';' in result


@pytest.mark.parametrize('mutation', ['missing', 'duplicate', 'wrong_schema'])
def test_function_evidence_must_cover_exact_private_signatures(mutation):
    metadata = runtime_metadata()
    if mutation == 'missing':
        metadata['functions'].pop()
    elif mutation == 'duplicate':
        metadata['functions'].append(metadata['functions'][0].copy())
    else:
        metadata['functions'][0]['schema_name'] = 'public'
    with pytest.raises(ValueError):
        function_freshness_checks(metadata)


@pytest.mark.parametrize('with_admin', [False, True])
def test_cli_preserves_blocked_default_and_records_admin_binding(tmp_path, monkeypatch, with_admin):
    input_path = tmp_path / 'cooking.gz'
    input_path.write_bytes(gzip.compress(json.dumps({'tables': {'cooking_sessions': []}}).encode()))
    runtime_path = tmp_path / 'functions.json'
    runtime_path.write_text(json.dumps(runtime_metadata()))
    key = tmp_path / 'public.asc'
    key.write_text('-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture public only')
    output = tmp_path / 'output' / 'private.sql'
    arguments = ['builder', '--input', str(input_path), '--metadata', str(runtime_path),
                 '--public-key', str(key), '--output', str(output)]
    if with_admin:
        capture = tmp_path / 'admin.json'
        capture.write_text(json.dumps(admin_metadata()))
        arguments += ['--admin-metadata', str(capture)]
    monkeypatch.setattr(sys, 'argv', arguments)
    main()
    result = output.read_text()
    manifest = json.loads(output.with_suffix('.manifest.json').read_text())
    assert manifest['execution_ready'] is False and manifest['production_connections'] == 0
    assert manifest['admin_freshness_bound'] is with_admin
    assert 'IF NOT false' in result
    assert result.index('IF NOT false') < result.index('BEGIN ISOLATION LEVEL')
    assert 'BEGIN ISOLATION LEVEL READ COMMITTED;' in result
    assert "SET LOCAL TIME ZONE 'UTC';" in result
    if with_admin:
        assert result.index('LOCK TABLE kini_private.accounts') < result.index(FRESHNESS_SQL)
        assert result.index(FRESHNESS_SQL) < result.index('pgp_pub_encrypt')
        assert manifest['admin_metadata_sha256'] == hashlib.sha256(capture.read_bytes()).hexdigest()
        assert manifest['metadata_projection_sha256'] == hashlib.sha256(FRESHNESS_SQL.encode()).hexdigest()
        assert manifest['admin_relation_counts'] == admin_metadata()['tables']
    else:
        assert 'Full administrator schema/ACL/sequence freshness guard binding before production execution' in manifest['pending']
