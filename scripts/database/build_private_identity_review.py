"""Build a blocked, data-specific DBA review; never connects to a database.

Input contains private rows: all output belongs in a protected ignored directory.
The public key is only for an encrypted full preimage; no secret is accepted.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.services.cooking_storage import decode_ingredients, encode_ingredients
from scripts.catalog.build_catalog_identity_review import (
    CAPTURE_SEARCH_PATH, CAPTURE_TIMEZONE, CATALOG_TABLES, FRESHNESS_SQL, TABLES,
    preserved_checks, validate_metadata,
)


def literal(value):
    return "'" + value.replace("'", "''") + "'"


def body(path):
    text = path.read_text(encoding='utf-8-sig')
    assert text.count('\nBEGIN;') == 1 and text.count('\nCOMMIT;') == 1
    return text.replace('\nBEGIN;', '\n', 1).replace('\nCOMMIT;', '\n', 1)


def admin_freshness_guard(metadata, cooking_rows):
    """Bind this exact administrator universe after acquiring every service lock."""
    validate_metadata(metadata)
    if not isinstance(cooking_rows, list) or any(not isinstance(row, dict) or not isinstance(row.get('id'), str) for row in cooking_rows):
        raise ValueError('Cooking input must contain identified rows')
    if len(cooking_rows) != metadata['tables']['kini_private.cooking_sessions'] or len({row['id'] for row in cooking_rows}) != len(cooking_rows):
        raise ValueError('Cooking input is partial, duplicated, or stale against administrator count')
    locks = ','.join(sorted([s + '.' + t for s, t in CATALOG_TABLES] + list(metadata.get('preserved_relations', {}))))
    result = 'LOCK TABLE ' + locks + ' IN SHARE ROW EXCLUSIVE MODE;\n'
    result += "DO $admin_fresh$ DECLARE actual text; n bigint; BEGIN\n SELECT digest INTO actual FROM (" + FRESHNESS_SQL + ") AS fresh(digest);\n IF actual IS DISTINCT FROM " + literal(metadata['schema_acl_sequence_sha256']) + " THEN RAISE EXCEPTION 'private_schema_acl_sequence_drift'; END IF;\n"
    for table, count in sorted(metadata['tables'].items()):
        result += f" SELECT count(*) INTO n FROM {table}; IF n<>{count} THEN RAISE EXCEPTION 'private_admin_relation_count_drift:{table}'; END IF;\n"
    result += 'END $admin_fresh$;\n'
    scope = ','.join(literal(t) for t in sorted((*TABLES, *metadata.get('preserved_relations', {}))))
    result += "DO $admin_scope$ BEGIN IF (SELECT array_agg(n.nspname||'.'||c.relname ORDER BY n.nspname||'.'||c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('kini_private','public','sources') AND c.relkind IN ('r','p')) IS DISTINCT FROM ARRAY[" + scope + "]::text[] THEN RAISE EXCEPTION 'private_unreviewed_service_relation'; END IF; END $admin_scope$;\n"
    return result + preserved_checks(metadata, 'before')


def function_freshness_checks(metadata):
    critical = {'validate_private_row', 'member_ai_preference_valid', 'compact_candidate_valid',
                'apply_inventory_event', 'protect_embedded_references', 'next_short_id',
                'compact_cooking_review_valid'}
    functions = metadata.get('functions') if isinstance(metadata, dict) else None
    if not isinstance(functions, list):
        raise ValueError('Runtime function metadata required')
    checks = []
    names = set()
    signatures = set()
    for function in functions:
        if not isinstance(function, dict):
            raise ValueError('Invalid runtime function metadata')
        name = function.get('function_name')
        if name not in critical:
            continue
        if function.get('schema_name') != 'kini_private' or any(not isinstance(function.get(k), str) for k in ('identity_arguments', 'definition')):
            raise ValueError('Critical runtime function must have a private schema and exact definition')
        signature = (name, function['identity_arguments'])
        if signature in signatures:
            raise ValueError('Duplicate critical runtime function signature')
        signatures.add(signature)
        names.add(name)
        identity = ("n.nspname=" + literal(function['schema_name']) + " AND p.proname=" + literal(name)
                    + " AND pg_get_function_identity_arguments(p.oid)=" + literal(function['identity_arguments']))
        expected = hashlib.md5(function['definition'].encode('utf-8')).hexdigest()
        checks.append("IF (SELECT md5(pg_get_functiondef(p.oid)) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE "
                      + identity + ") IS DISTINCT FROM " + literal(expected)
                      + " THEN RAISE EXCEPTION 'reviewed_private_function_changed'; END IF;")
    if names != critical:
        raise ValueError('Incomplete critical runtime function metadata')
    return checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--admin-metadata', type=Path,
                        help='Fresh full-administrator schema/ACL/sequence fingerprint and relation counts')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    assert 'output' in args.output.resolve().parts and args.output.suffix == '.sql'
    data = json.loads(gzip.decompress(args.input.read_bytes()))
    rows = data['tables']['cooking_sessions']
    admin_metadata = None
    admin_guard = ''
    if args.admin_metadata is not None:
        admin_metadata = json.loads(args.admin_metadata.read_text(encoding='utf-8-sig'))
        admin_guard = admin_freshness_guard(admin_metadata, rows)
    key = args.public_key.read_text(encoding='ascii')
    assert key.startswith('-----BEGIN PGP PUBLIC KEY BLOCK-----') and 'PRIVATE KEY' not in key
    stage = ['CREATE TEMP TABLE private_cooking_stage(before_row jsonb,ingredients jsonb,review jsonb) ON COMMIT DROP;']
    for row in rows:
        decoded = decode_ingredients(row['ingredients'], row.get('review'))
        materials, review = encode_ingredients(decoded, session_id=row['id'], previous_ingredients=row['ingredients'], previous_review=row.get('review'), short_ids=True)
        assert decode_ingredients(materials, review) == decoded, 'Cooking semantics changed'
        assert review.get('plan') == (row.get('review') or {}).get('plan'), 'Frozen plan changed'
        wire = review.get('line_keys', {})
        assert len(materials) == len(row['ingredients'])
        assert {line['id'] for line in row['ingredients']} == {wire.get(line['id'], line['id']) for line in materials}, 'Stable material identities changed'
        def references(value):
            if isinstance(value, dict):
                if 'line_id' in value:
                    yield value['line_id']
                for child in value.values():
                    yield from references(child)
            elif isinstance(value, list):
                for child in value:
                    yield from references(child)
        before_refs = list(references((row.get('review') or {}).get('confirmation', {})))
        after_refs = list(references(review.get('confirmation', {})))
        assert before_refs == [wire.get(identifier, identifier) for identifier in after_refs], 'Confirmed line allocation identity changed'
        values = [literal(json.dumps(v, ensure_ascii=False, allow_nan=False)) + '::jsonb' for v in (row, materials, review)]
        stage.append('INSERT INTO private_cooking_stage VALUES (' + ','.join(values) + ');')
    backup = """
CREATE SCHEMA kini_private_id_backup_20261214 AUTHORIZATION postgres;
REVOKE ALL ON SCHEMA kini_private_id_backup_20261214 FROM PUBLIC;
CREATE TABLE kini_private_id_backup_20261214.preimage(slot integer PRIMARY KEY CHECK(slot=1),ciphertext text NOT NULL,plaintext_sha256 text NOT NULL,created_at timestamptz NOT NULL DEFAULT clock_timestamp());
REVOKE ALL ON kini_private_id_backup_20261214.preimage FROM PUBLIC;
DO $backup_acl$ DECLARE r text; BEGIN
 FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role','kini_app','kini_voice_runtime','kini_voice_retention','kini_voice_retention_worker'] LOOP
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=r) THEN
 EXECUTE format('REVOKE ALL ON SCHEMA kini_private_id_backup_20261214 FROM %I',r);
 EXECUTE format('REVOKE ALL ON kini_private_id_backup_20261214.preimage FROM %I',r);
 END IF; END LOOP;
END $backup_acl$;
DO $backup$ DECLARE t record; payload jsonb:='{}'; rows jsonb; plain text;
BEGIN
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private' AND c.relkind='r' AND c.relname=ANY(ARRAY[
 'accounts','members','fridges','inventory_items','inventory_events','meals','recommendations',
 'cooking_sessions','external_meals','external_meal_members','operation_logs','ai_preference_analysis']) ORDER BY c.relname LOOP
 EXECUTE format('SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY to_jsonb(x)::text),''[]''::jsonb) FROM kini_private.%I x',t.relname) INTO rows;
 payload:=payload||jsonb_build_object(t.relname,rows); END LOOP;
 IF (SELECT count(*) FROM jsonb_object_keys(payload))<>12 OR payload ?| ARRAY['conversation_sessions','conversation_turns','conversation_messages']
 THEN RAISE EXCEPTION 'nonvoice_backup_scope_mismatch'; END IF;
 plain:=payload::text;
 INSERT INTO kini_private_id_backup_20261214.preimage VALUES(1,encode(extensions.pgp_pub_encrypt(plain,extensions.dearmor(__PUBLIC_KEY__),'cipher-algo=aes256,compress-algo=1'),'base64'),encode(sha256(convert_to(plain,'UTF8')),'hex'),clock_timestamp());
END $backup$;
SET LOCAL kini.private_ids_backup_verified='true';
""".replace('__PUBLIC_KEY__', literal(key))
    guard = """-- Pure administrator review gate precedes the business transaction.
-- It reads no business rows and takes no business lock when left blocked.
DO $review$ BEGIN IF NOT false OR current_user<>'postgres' THEN RAISE EXCEPTION 'private_identity_execution_not_reviewed'; END IF; END $review$;
BEGIN ISOLATION LEVEL READ COMMITTED;
SET LOCAL standard_conforming_strings=on;
SET LOCAL search_path=pg_catalog,kini_private,public,sources,extensions;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL lock_timeout='5s';
LOCK TABLE kini_private.accounts,kini_private.members,kini_private.fridges,kini_private.inventory_items,kini_private.inventory_events,kini_private.meals,kini_private.recommendations,kini_private.cooking_sessions,kini_private.external_meals,kini_private.external_meal_members,kini_private.operation_logs,kini_private.ai_preference_analysis,kini_private.conversation_sessions,kini_private.conversation_turns,kini_private.conversation_messages IN SHARE ROW EXCLUSIVE MODE;
SET LOCAL kini.private_ids_reviewed='true';
"""
    guard += admin_guard
    metadata = json.loads(args.metadata.read_text(encoding='utf-8'))
    checks_before = function_freshness_checks(metadata)
    guard += '\nDO $source_fingerprint$ BEGIN ' + ''.join(checks_before) + ' END $source_fingerprint$;\n'
    checks = (ROOT / 'app/db/private_canonical_ids_verify.sql').read_text(encoding='utf-8')
    contract = ROOT / 'app/db/cooking_short_line_ids.sql'
    migration = ROOT / 'app/db/private_canonical_ids.sql'
    after_preserved = preserved_checks(admin_metadata, 'after') if admin_metadata is not None else ''
    text = '\n\n'.join([guard, backup, *stage, body(contract), migration.read_text(encoding='utf-8'), checks, after_preserved, 'COMMIT;'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding='utf-8', newline='\n')
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    manifest = {'execution_ready': False, 'production_connections': 0, 'sql_sha256': sha(args.output), 'cooking_rows_observed': len(rows), 'input_sha256': sha(args.input), 'metadata_sha256': sha(args.metadata), 'critical_function_fingerprints': len(checks_before), 'source_sha256': {str(p.relative_to(ROOT)): sha(p) for p in (contract, migration, ROOT/'app/db/private_canonical_ids_verify.sql')}, 'original_nonce_hash_frozen_plan_preserved': True, 'new_business_alias_tables': 0, 'backup': 'admin-only encrypted exact nonvoice12 preimage; conversation3 excluded; ciphertext never emitted', 'voice_preservation': 'transaction rollback plus TEMP account/id and content hashes only; no transcript copy', 'pending': ['Root review of exact source and input hashes', 'Full administrator schema/ACL/sequence freshness guard binding before production execution', 'Explicit KINI_PRIVATE_CANONICAL_IDS=short_v1 only after reviewed DDL']}
    manifest['source_sha256'].update({str(p.relative_to(ROOT)): sha(p) for p in
                                     (Path(__file__).resolve(), ROOT/'scripts/catalog/build_catalog_identity_review.py')})
    manifest['admin_freshness_bound'] = admin_metadata is not None
    if admin_metadata is not None:
        manifest.update({'admin_metadata_sha256': sha(args.admin_metadata),
                         'metadata_projection_sha256': hashlib.sha256(FRESHNESS_SQL.encode()).hexdigest(),
                         'schema_acl_sequence_sha256': admin_metadata['schema_acl_sequence_sha256'],
                         'capture_search_path': CAPTURE_SEARCH_PATH, 'capture_timezone': CAPTURE_TIMEZONE,
                         'admin_relation_counts': admin_metadata['tables'],
                         'additional_preserved_relations': admin_metadata.get('preserved_relations', {})})
        manifest['pending'].remove('Full administrator schema/ACL/sequence freshness guard binding before production execution')
    args.output.with_suffix('.manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'execution_ready': False, 'sql_sha256': manifest['sql_sha256'], 'cooking_rows': len(rows)}))


if __name__ == '__main__':
    main()
