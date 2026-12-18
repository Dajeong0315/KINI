from copy import deepcopy

import pytest

from scripts.catalog.build_catalog_identity_review import (
    CAPTURE_SEARCH_PATH, CAPTURE_TIMEZONE, CATALOG_TABLES, FRESHNESS_SQL, PROJECT_REF,
    TABLES, build, relation_fingerprint_sql,
    validate_metadata,
)


PUBLIC_KEY = '-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture-only public key'


def metadata():
    return {'project_ref': PROJECT_REF, 'snapshot_role': 'postgres',
            'capture_search_path': CAPTURE_SEARCH_PATH, 'capture_timezone': CAPTURE_TIMEZONE,
            'visibility': 'full_admin', 'schema_acl_sequence_sha256': 'a' * 64,
            'tables': dict.fromkeys(TABLES, 0)}


@pytest.mark.parametrize('field,value', [
    ('project_ref', 'other-project'), ('snapshot_role', 'kini_voice_runtime'),
    ('visibility', 'app_RLS_visible'), ('schema_acl_sequence_sha256', 'not-a-sha'),
    ('capture_search_path', 'public'), ('capture_timezone', 'Asia/Seoul'),
])
def test_partial_or_wrong_database_capture_is_rejected(field, value):
    contract = metadata()
    contract[field] = value
    with pytest.raises(ValueError):
        build(PUBLIC_KEY, contract)


def test_exact_relation_scope_rejects_missing_extra_and_invalid_counts():
    for mutation in ('missing', 'extra', 'negative', 'boolean'):
        contract = metadata()
        if mutation == 'missing':
            del contract['tables']['sources.evidence']
        elif mutation == 'extra':
            contract['tables']['auth.users'] = 2
        else:
            contract['tables']['sources.evidence'] = -1 if mutation == 'negative' else True
        with pytest.raises(ValueError):
            validate_metadata(contract)


def test_builder_never_accepts_a_private_recovery_key():
    with pytest.raises(ValueError):
        build(PUBLIC_KEY + '\n-----BEGIN PGP PRIVATE KEY BLOCK-----', metadata())


def test_freshness_and_full_snapshot_guards_precede_backup_and_migration():
    contract = metadata()
    contract['tables']['sources.evidence'] = 123
    original = deepcopy(contract)
    result = build(PUBLIC_KEY, contract)
    assert contract == original
    assert 'IF NOT false' in result
    assert result.index('IF NOT false') < result.index('BEGIN ISOLATION LEVEL')
    assert result.index('LOCK TABLE sources.registry') < result.index(FRESHNESS_SQL)
    assert result.index(FRESHNESS_SQL) < result.index('pgp_pub_encrypt')
    assert "IF n<>123 THEN RAISE EXCEPTION 'catalog_relation_count_drift:sources.evidence'" in result
    assert result.index('pgp_pub_encrypt') < result.index('-- REVIEW-ONLY fragment.')
    assert result.count('BEGIN ISOLATION LEVEL') == 1
    assert result.rstrip().endswith('COMMIT;')


def test_catalog_scope_preserves_voice_and_raw_source_exclusions():
    result = build(PUBLIC_KEY, metadata())
    assert len(TABLES) == 25 and len(CATALOG_TABLES) == 10
    backup = result.split('DO $backup$')[1].split('END $backup$;')[0]
    assert 'catalog_short_expected_tables' in backup
    assert 'conversation' not in backup
    assert "'original_payload','original_ingredient','provenance','plan'" in result
    assert 'private_non_identity_facts_changed' in result
    assert 'catalog_unrelated_private_rows_changed' in result


def test_metadata_projection_binds_privilege_and_sequence_contracts():
    for source in ('pg_namespace', 'pg_class', 'pg_attribute', 'pg_constraint',
                   'pg_index', 'pg_trigger', 'pg_proc', 'pg_policy', 'pg_sequences',
                   'pg_roles', 'pg_auth_members'):
        assert source in FRESHNESS_SQL


@pytest.mark.parametrize('name,fact', [
    ('auth.users', {'row_count': 1, 'row_sha256': 'b' * 64}),
    ('public.recipes', {'row_count': 1, 'row_sha256': 'b' * 64}),
    ('public.x; DROP SCHEMA sources', {'row_count': 1, 'row_sha256': 'b' * 64}),
    ('public.id_migration_map', {'row_count': -1, 'row_sha256': 'b' * 64}),
    ('public.id_migration_map', {'row_count': True, 'row_sha256': 'b' * 64}),
    ('public.id_migration_map', {'row_count': 1, 'row_sha256': 'bad'}),
    ('public.id_migration_map', {'row_count': 1}),
])
def test_preserved_relation_requires_safe_name_and_complete_evidence(name, fact):
    contract = metadata()
    contract['preserved_relations'] = {name: fact}
    with pytest.raises(ValueError):
        build(PUBLIC_KEY, contract)


def test_additional_frozen_relation_is_locked_and_pinned_before_and_after():
    contract = metadata()
    contract['preserved_relations'] = {
        'public.id_migration_map': {'row_count': 456, 'row_sha256': 'b' * 64}}
    result = build(PUBLIC_KEY, contract)
    query = relation_fingerprint_sql('public.id_migration_map')
    assert result.count(query) == 2
    assert result.index('LOCK TABLE public.id_migration_map') < result.index(FRESHNESS_SQL)
    assert result.index('DO $preserved_before$') < result.index('pgp_pub_encrypt')
    assert result.index('-- REVIEW-ONLY fragment.') < result.index('DO $preserved_after$')
    assert 'IF n<>456 OR h IS DISTINCT FROM ' in result
    # Exact roster equality catches both omitted relations and unexpected new ones.
    scope = result.split('DO $scope$')[1].split('END $scope$;')[0]
    assert 'IS DISTINCT FROM ARRAY[' in scope
    assert "'public.id_migration_map'" in scope


def test_existing_allocator_is_refused_before_nontransactional_sequence_changes():
    result = build(PUBLIC_KEY, metadata())
    assert result.index('DO $allocator_absent$') < result.index('pgp_pub_encrypt')
    for sequence in ('short_rl_id', 'short_ev_id', 'short_r_id'):
        assert "to_regclass('sources." + sequence + "') IS NOT NULL" in result
    assert result.index('CREATE TEMP TABLE catalog_registry_before') < result.index('-- REVIEW-ONLY fragment.')
    assert result.index('-- REVIEW-ONLY fragment.') < result.index('DO $registry_preserved$')
    assert "SET LOCAL TIME ZONE 'UTC';" in result
