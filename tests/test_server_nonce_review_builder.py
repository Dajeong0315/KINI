from scripts.database.build_server_nonce_review import DENIED_BACKUP_ROLES, TABLES, build
import pytest


def test_review_requires_real_pins_and_public_key():
    with pytest.raises(ValueError):
        build('private material', {}, '')
    with pytest.raises(ValueError):
        build('-----BEGIN PGP PUBLIC KEY BLOCK-----', {}, '')
    with pytest.raises(ValueError):
        build('-----BEGIN PGP PUBLIC KEY BLOCK-----', {'public.x()': 'a' * 32}, '')


def test_review_backup_scope_and_source_gate_are_explicit():
    result = build('-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture',
                   {'kini_private.fixture()': 'a' * 32}, '-- isolated source')
    assert len(TABLES) == 12 and not any(t.startswith('conversation_') for t in TABLES)
    assert 'VALUES(false)' in result and result.count('BEGIN ISOLATION LEVEL') == 1
    assert result.rstrip().endswith('COMMIT;')
    assert "server_nonce_source_drift" in result
    assert result.index('LOCK TABLE') < result.index('pgp_pub_encrypt') < result.index('-- isolated source')
    assert 'GRANT SELECT(ciphertext,plaintext_sha256)' not in result
    assert 'GRANT USAGE ON SCHEMA kini_server_nonce_backup_20261214' not in result
    assert 'SELECT *' not in result


def test_admin_backup_denies_runtime_worker_and_inherited_column_permissions():
    result = build('-----BEGIN PGP PUBLIC KEY BLOCK-----\nfixture',
                   {'kini_private.fixture()': 'a' * 32}, '-- isolated source')
    assert 'BEGIN ISOLATION LEVEL READ COMMITTED;' in result
    assert "SET LOCAL TIME ZONE 'UTC';" in result
    assert 'SET LOCAL search_path=pg_catalog,kini_private,public,sources,extensions;' in result
    for role in DENIED_BACKUP_ROLES:
        assert "'" + role + "'" in result
    assert 'kini_voice_runtime' in DENIED_BACKUP_ROLES
    assert 'kini_voice_retention_worker' in DENIED_BACKUP_ROLES
    assert "IF to_regrole(r) IS NOT NULL THEN" in result
    assert 'has_schema_privilege' in result and 'has_table_privilege' in result
    assert 'has_any_column_privilege' in result
    assert 'server_nonce_backup_not_admin_only' in result
    assert result.index('LOCK TABLE') < result.index('DO $locked_source$') < result.index('DO $backup_acl$')
    assert result.index('DO $backup_acl$') < result.index('DO $backup$')


def test_public_key_file_cannot_include_private_recovery_material():
    with pytest.raises(ValueError):
        build('-----BEGIN PGP PUBLIC KEY BLOCK-----\n-----BEGIN PGP PRIVATE KEY BLOCK-----',
              {'kini_private.fixture()': 'a' * 32}, '')
