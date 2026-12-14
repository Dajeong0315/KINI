from scripts.build_server_nonce_review import TABLES, build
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
    assert 'GRANT SELECT(ciphertext,plaintext_sha256)' in result
    assert 'SELECT *' not in result
