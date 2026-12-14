"""Build a blocked server-only nonce review transaction; never connects to a DB.

Inputs contain a public recovery key and administrator-reviewed function hashes.
The generated SQL writes only ciphertext to a protected administrator namespace.
Conversation bodies/conditions are excluded from all backup representations.
"""
from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path
import re


TABLES = ('accounts', 'members', 'fridges', 'inventory_items', 'inventory_events', 'meals',
          'recommendations', 'cooking_sessions', 'external_meals', 'external_meal_members',
          'operation_logs', 'ai_preference_analysis')
assert len(TABLES) == 12 and not any(t.startswith('conversation_') for t in TABLES)
DENIED_BACKUP_ROLES = ('anon', 'authenticated', 'service_role', 'kini_app',
                       'kini_voice_runtime', 'kini_voice_retention', 'kini_voice_retention_worker')


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def build(public_key, fingerprints, source, *, inventory_source=None):
    if not public_key.startswith('-----BEGIN PGP PUBLIC KEY BLOCK-----') or 'PRIVATE KEY' in public_key:
        raise ValueError('A public PGP recovery key is required')
    if not isinstance(fingerprints, dict) or not fingerprints:
        raise ValueError('Reviewed function fingerprints are required')
    for signature, digest in fingerprints.items():
        if not signature.startswith('kini_private.') or not re.fullmatch('[0-9a-f]{32}', digest):
            raise ValueError('Expected function signatures and MD5 definitions')
    pins = '\n'.join(" IF md5(pg_get_functiondef(to_regprocedure(" + literal(signature) + "))) IS DISTINCT FROM "
                     + literal(digest) + " THEN RAISE EXCEPTION 'server_nonce_source_drift'; END IF;"
                     for signature, digest in sorted(fingerprints.items()))
    pieces = ','.join(literal(t) for t in TABLES)
    lock_tables = ','.join('kini_private.' + t for t in (*TABLES, 'conversation_sessions',
                                                        'conversation_turns', 'conversation_messages'))
    denied_roles = ','.join(literal(role) for role in DENIED_BACKUP_ROLES)
    # Dynamic role existence checks support older fixtures without the optional
    # runtime/worker roles while revoking every actual known actor, including
    # inherited permissions that the effective privilege guard then verifies.
    backup_acl = f"""
REVOKE ALL ON SCHEMA kini_server_nonce_backup_20261214 FROM PUBLIC;
REVOKE ALL ON TABLE kini_server_nonce_backup_20261214.preimage FROM PUBLIC;
DO $backup_acl$ DECLARE r text; BEGIN
 FOREACH r IN ARRAY ARRAY[{denied_roles}] LOOP
  IF to_regrole(r) IS NOT NULL THEN
   EXECUTE format('REVOKE ALL ON SCHEMA kini_server_nonce_backup_20261214 FROM %I',r);
   EXECUTE format('REVOKE ALL ON TABLE kini_server_nonce_backup_20261214.preimage FROM %I',r);
  END IF;
 END LOOP;
 FOREACH r IN ARRAY ARRAY[{denied_roles}] LOOP
  IF to_regrole(r) IS NOT NULL THEN
   IF has_schema_privilege(r,'kini_server_nonce_backup_20261214','USAGE,CREATE')
    OR has_table_privilege(r,'kini_server_nonce_backup_20261214.preimage','SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
    OR has_any_column_privilege(r,'kini_server_nonce_backup_20261214.preimage','SELECT,INSERT,UPDATE,REFERENCES')
   THEN RAISE EXCEPTION 'server_nonce_backup_not_admin_only:%',r; END IF;
  END IF;
 END LOOP;
END $backup_acl$;
"""
    if inventory_source is not None:
        source += "\nSET LOCAL kini.inventory_nonce_reviewed='true';\n" + inventory_source
    return f"""-- REVIEW ONLY: one blocked transaction, no automatic deployment.
BEGIN ISOLATION LEVEL READ COMMITTED;
SET LOCAL search_path=pg_catalog,kini_private,public,sources,extensions;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
CREATE TEMP TABLE server_nonce_review_config(allow_execution boolean) ON COMMIT DROP;
INSERT INTO server_nonce_review_config VALUES(false);
DO $review$ BEGIN
 IF current_user<>'postgres' OR NOT (SELECT allow_execution FROM server_nonce_review_config)
 THEN RAISE EXCEPTION 'server_nonce_operator_review_required'; END IF;
 IF NOT (SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname=current_user)
 THEN RAISE EXCEPTION 'full_business_preimage_requires_reviewed_bypass_admin'; END IF;
END $review$;
LOCK TABLE {lock_tables} IN ACCESS EXCLUSIVE MODE;
DO $locked_source$ BEGIN
{pins}
END $locked_source$;
CREATE SCHEMA kini_server_nonce_backup_20261214 AUTHORIZATION postgres;
CREATE TABLE kini_server_nonce_backup_20261214.preimage(
 slot integer PRIMARY KEY CHECK(slot=1),ciphertext text NOT NULL,plaintext_sha256 text NOT NULL,
 captured_at timestamptz NOT NULL);
{backup_acl}
DO $backup$ DECLARE t text; payload jsonb:='{{}}'; rows jsonb; plain text; BEGIN
 FOREACH t IN ARRAY ARRAY[{pieces}] LOOP
  EXECUTE format('SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY to_jsonb(x)::text),''[]'') FROM kini_private.%I x',t) INTO rows;
  payload:=payload||jsonb_build_object(t,rows);
 END LOOP;
 IF (SELECT count(*) FROM jsonb_object_keys(payload))<>12 OR payload ?| ARRAY['conversation_sessions','conversation_turns','conversation_messages']
 THEN RAISE EXCEPTION 'invalid_nonvoice_backup_scope'; END IF;
 plain:=payload::text;
 INSERT INTO kini_server_nonce_backup_20261214.preimage VALUES(1,
  encode(extensions.pgp_pub_encrypt(plain,extensions.dearmor({literal(public_key)}),'cipher-algo=aes256,compress-algo=1'),'base64'),
  encode(sha256(convert_to(plain,'UTF8')),'hex'),clock_timestamp());
END $backup$;
-- Recovery stays with the postgres administrator; runtime gets no backup grants.
SET LOCAL kini.server_nonce_reviewed='true';
SET LOCAL kini.server_nonce_backup_verified='true';
{source}
COMMIT;
"""


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--function-fingerprints', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--include-inventory', action='store_true',
                        help='Requires the reviewed Vision PC dual capture/request adapter')
    args = parser.parse_args()
    source_path = Path(__file__).resolve().parents[1] / 'app/db/server_nonce_storage.sql'
    source = source_path.read_text(encoding='utf-8-sig')
    inventory_path = source_path.with_name('inventory_nonce_storage.sql')
    output = build(args.public_key.read_text(encoding='utf-8-sig'),
                   json.loads(args.function_fingerprints.read_text(encoding='utf-8-sig')), source,
                   inventory_source=inventory_path.read_text(encoding='utf-8-sig') if args.include_inventory else None)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    target = args.output_dir / 'server-nonce-review.sql'
    target.write_text(output, encoding='utf-8', newline='\n')
    manifest = {'execution_ready': False, 'production_execution': False,
                'inventory_nonce_included': args.include_inventory,
                'backup_tables': TABLES, 'conversation_backup_tables': 0,
                'backup_access': 'postgres_only', 'effective_denial_roles': DENIED_BACKUP_ROLES,
                'transaction_isolation': 'READ COMMITTED',
                'capture_search_path': 'pg_catalog,kini_private,public,sources,extensions',
                'capture_timezone': 'UTC',
                'function_fingerprints_sha256': hashlib.sha256(args.function_fingerprints.read_bytes()).hexdigest(),
                'builder_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                'recovery_public_key_sha256': hashlib.sha256(args.public_key.read_bytes()).hexdigest(),
                'source_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest(),
                'review_sql_sha256': hashlib.sha256(target.read_bytes()).hexdigest()}
    if args.include_inventory:
        manifest['inventory_source_sha256'] = hashlib.sha256(inventory_path.read_bytes()).hexdigest()
    (args.output_dir / 'server-nonce-review.manifest.json').write_text(
        json.dumps(manifest, indent=2), encoding='utf-8', newline='\n')
    print(json.dumps({'execution_ready': False, 'review_sql_sha256': manifest['review_sql_sha256']}))


if __name__ == '__main__':
    main()
