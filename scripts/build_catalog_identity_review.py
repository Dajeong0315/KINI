"""Build a blocked catalog DBA review transaction; never connects to a database.

Capture FRESHNESS_SQL and exact table counts as postgres AFTER private entity DDL.
Run CAPTURE_SETTINGS_SQL before fingerprint/count capture in its transaction.
Outputs contain a public recovery key and metadata, never a credential or transcript.
"""
from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PROJECT_REF = 'rgmtyjsmojsfqzdzawvu'
PRIVATE_TABLES = ('accounts', 'members', 'fridges', 'inventory_items', 'inventory_events',
                  'meals', 'recommendations', 'cooking_sessions', 'external_meals',
                  'external_meal_members', 'operation_logs', 'ai_preference_analysis',
                  'conversation_sessions', 'conversation_turns', 'conversation_messages')
CATALOG_TABLES = (('sources', 'registry'), ('sources', 'releases'),
                  ('sources', 'active_data_releases'), ('sources', 'source_records'),
                  ('sources', 'evidence'), ('public', 'foods'), ('public', 'recipes'),
                  ('public', 'recipe_ingredients'), ('public', 'ingredients'),
                  ('public', 'ingredient_conversions'))
TABLES = tuple('kini_private.' + t for t in PRIVATE_TABLES) + tuple(s + '.' + t for s, t in CATALOG_TABLES)
CAPTURE_SEARCH_PATH = 'pg_catalog,kini_private,public,sources,extensions'
CAPTURE_TIMEZONE = 'UTC'
CAPTURE_SETTINGS_SQL = 'SET LOCAL search_path=' + CAPTURE_SEARCH_PATH + "; SET LOCAL TIME ZONE 'UTC';"

# One deterministic catalog/ACL/sequence projection, reused unchanged by capture
# and execution. OIDs deliberately bind this exact database, not a reconstructed fixture.
FRESHNESS_SQL = r"""
WITH objects(kind,body) AS (
 SELECT 'schema',jsonb_build_array(nspname,nspowner,nspacl) FROM pg_namespace WHERE nspname IN ('kini_private','public','sources')
 UNION ALL SELECT 'relation',jsonb_build_array(n.nspname,c.relname,c.relkind,c.relowner,c.relacl,c.relrowsecurity,c.relforcerowsecurity,c.reloptions)
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('kini_private','public','sources')
 UNION ALL SELECT 'column',jsonb_build_array(n.nspname,c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated,a.attcollation,a.attacl,pg_get_expr(d.adbin,d.adrelid))
 FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
 WHERE n.nspname IN ('kini_private','public','sources') AND a.attnum>0 AND NOT a.attisdropped
 UNION ALL SELECT 'constraint',jsonb_build_array(n.nspname,c.relname,k.conname,pg_get_constraintdef(k.oid,true),k.convalidated,k.condeferrable,k.condeferred)
 FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('kini_private','public','sources')
 UNION ALL SELECT 'index',jsonb_build_array(n.nspname,c.relname,pg_get_indexdef(i.indexrelid),i.indisvalid,i.indisready)
 FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('kini_private','public','sources')
 UNION ALL SELECT 'trigger',jsonb_build_array(n.nspname,c.relname,t.tgname,pg_get_triggerdef(t.oid,true),t.tgenabled)
 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('kini_private','public','sources')
 UNION ALL SELECT 'function',jsonb_build_array(n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),pg_get_functiondef(p.oid),p.proowner,p.proacl)
 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN ('kini_private','public','sources') AND p.prokind IN ('f','p')
 UNION ALL SELECT 'policy',jsonb_build_array(n.nspname,c.relname,p.polname,p.polcmd,p.polpermissive,p.polroles,pg_get_expr(p.polqual,p.polrelid),pg_get_expr(p.polwithcheck,p.polrelid))
 FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('kini_private','public','sources')
 UNION ALL SELECT 'sequence',to_jsonb(s) FROM pg_sequences s WHERE schemaname IN ('kini_private','public','sources')
 UNION ALL SELECT 'role',jsonb_build_array(oid,rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,rolreplication,rolbypassrls,rolconfig) FROM pg_roles
 UNION ALL SELECT 'membership',to_jsonb(m) FROM pg_auth_members m
)
SELECT encode(sha256(convert_to(coalesce(jsonb_agg(jsonb_build_array(kind,body) ORDER BY kind,body::text),'[]'::jsonb)::text,'UTF8')),'hex') FROM objects
""".strip()


def literal(value):
    return "'" + value.replace("'", "''") + "'"


def validate_metadata(metadata):
    if not isinstance(metadata, dict) or metadata.get('project_ref') != PROJECT_REF:
        raise ValueError('Exact reviewed Supabase project required')
    if metadata.get('snapshot_role') != 'postgres' or metadata.get('visibility') != 'full_admin':
        raise ValueError('Full administrator snapshot required; app-visible snapshots are incomplete')
    if metadata.get('capture_search_path') != CAPTURE_SEARCH_PATH or metadata.get('capture_timezone') != CAPTURE_TIMEZONE:
        raise ValueError('Capture search_path and timezone must match execution deparse/JSON settings')
    digest = metadata.get('schema_acl_sequence_sha256', '')
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('Reviewed schema/ACL/sequence SHA256 required')
    counts = metadata.get('tables')
    if not isinstance(counts, dict) or set(counts) != set(TABLES):
        raise ValueError('Exact fifteen private and ten catalog relation counts required')
    if any(type(n) is not int or n < 0 for n in counts.values()):
        raise ValueError('Relation counts must be nonnegative integers')
    preserved = metadata.get('preserved_relations', {})
    if not isinstance(preserved, dict):
        raise ValueError('Preserved relation map required')
    for table, fact in preserved.items():
        if not isinstance(table, str) or not re.fullmatch(r'(?:kini_private|public|sources)\.[a-z_][a-z0-9_]*', table) or table in TABLES:
            raise ValueError('Preserved relation must be an additional service relation')
        if not isinstance(fact, dict) or set(fact) != {'row_count', 'row_sha256'}:
            raise ValueError('Preserved relation requires exact row count and SHA256')
        if type(fact['row_count']) is not int or fact['row_count'] < 0 or not isinstance(fact['row_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', fact['row_sha256']):
            raise ValueError('Invalid preserved relation count or SHA256')


def relation_fingerprint_sql(table):
    """Return count and deterministic full-row multiset digest; no row contents."""
    if not re.fullmatch(r'(?:kini_private|public|sources)\.[a-z_][a-z0-9_]*', table):
        raise ValueError('Invalid service relation name')
    return "SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(encode(sha256(convert_to(to_jsonb(x)::text,'UTF8')),'hex'),'' ORDER BY encode(sha256(convert_to(to_jsonb(x)::text,'UTF8')),'hex')),''),'UTF8')),'hex') FROM " + table + ' x'


def preserved_checks(metadata, phase):
    checks = ''
    for table, fact in sorted(metadata.get('preserved_relations', {}).items()):
        query = relation_fingerprint_sql(table)
        checks += "DO $preserved_" + phase + "$ DECLARE n bigint; h text; BEGIN SELECT row_count,row_sha256 INTO n,h FROM (" + query + ") q(row_count,row_sha256); IF n<>" + str(fact['row_count']) + ' OR h IS DISTINCT FROM ' + literal(fact['row_sha256']) + " THEN RAISE EXCEPTION 'catalog_preserved_relation_drift:" + table + "'; END IF; END $preserved_" + phase + "$;\n"
    return checks


def build(public_key, metadata):
    validate_metadata(metadata)
    if not isinstance(public_key, str) or not public_key.startswith('-----BEGIN PGP PUBLIC KEY BLOCK-----') or 'PRIVATE KEY' in public_key:
        raise ValueError('Public PGP recovery key required')
    source = (ROOT / 'app/db/catalog_short_ids.sql').read_text(encoding='utf-8-sig')
    if re.search(r'^\s*(BEGIN|COMMIT)\s*;', source, re.M):
        raise ValueError('Catalog fragment must not own a transaction')
    # READ COMMITTED: lock acquisition must precede the snapshot used for backup.
    # The default gate intentionally precedes BEGIN and every business lock.
    gate = "DO $root_review$ BEGIN IF NOT false OR current_user<>'postgres' OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=current_user AND (rolbypassrls OR rolsuper)) THEN RAISE EXCEPTION 'catalog_combined_execution_not_reviewed'; END IF; END $root_review$;\nBEGIN ISOLATION LEVEL READ COMMITTED;\nSET LOCAL standard_conforming_strings=on;\n"
    header = HEADER.replace('__KEY__', literal(public_key))
    header = header.replace('SET LOCAL lock_timeout', "SET LOCAL TIME ZONE 'UTC';\nSET LOCAL lock_timeout", 1)
    marker = 'CREATE TEMP TABLE catalog_untouched_private'
    digest = metadata['schema_acl_sequence_sha256']
    checks = ''.join('LOCK TABLE ' + table + ' IN ACCESS EXCLUSIVE MODE;\n' for table in sorted(metadata.get('preserved_relations', {})))
    checks += "DO $metadata_fresh$ DECLARE observed text; n bigint; BEGIN\n SELECT digest INTO observed FROM (" + FRESHNESS_SQL + ") AS fresh(digest);\n IF observed IS DISTINCT FROM " + literal(digest) + " THEN RAISE EXCEPTION 'catalog_schema_acl_sequence_drift'; END IF;\n"
    for table, count in sorted(metadata['tables'].items()):
        checks += f" SELECT count(*) INTO n FROM {table}; IF n<>{count} THEN RAISE EXCEPTION 'catalog_relation_count_drift:{table}'; END IF;\n"
    checks += "END $metadata_fresh$;\n"
    checks += "DO $private_contract$ BEGIN IF (SELECT atttypid FROM pg_attribute WHERE attrelid='kini_private.cooking_sessions'::regclass AND attname='id' AND NOT attisdropped) IS DISTINCT FROM 'text'::regtype OR (SELECT atttypid FROM pg_attribute WHERE attrelid='kini_private.cooking_sessions'::regclass AND attname='request_key' AND NOT attisdropped) IS DISTINCT FROM 'text'::regtype OR to_regprocedure('kini_private.private_nonce_uuid(text)') IS NULL THEN RAISE EXCEPTION 'catalog_private_entity_stage_required'; END IF; END $private_contract$;\n"
    # Exact physical relation scope is checked in addition to the supplied digest.
    scope = ','.join(literal(t) for t in sorted((*TABLES, *metadata.get('preserved_relations', {}))))
    checks += "DO $scope$ BEGIN IF (SELECT array_agg(n.nspname||'.'||c.relname ORDER BY n.nspname||'.'||c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('kini_private','public','sources') AND c.relkind IN ('r','p')) IS DISTINCT FROM ARRAY[" + scope + "]::text[] THEN RAISE EXCEPTION 'catalog_unreviewed_service_relation'; END IF; END $scope$;\n"
    checks += preserved_checks(metadata, 'before')
    # Existing allocator counters would survive ROLLBACK after setval. This is a
    # one-shot transition, so refuse them before any backup or DDL mutation.
    checks += "DO $allocator_absent$ BEGIN IF to_regclass('sources.short_rl_id') IS NOT NULL OR to_regclass('sources.short_ev_id') IS NOT NULL OR to_regclass('sources.short_r_id') IS NOT NULL OR to_regprocedure('sources.next_catalog_id(text)') IS NOT NULL THEN RAISE EXCEPTION 'catalog_existing_allocator_requires_separate_review'; END IF; END $allocator_absent$;\n"
    checks += 'CREATE TEMP TABLE catalog_registry_before ON COMMIT DROP AS SELECT row_count,row_sha256 FROM (' + relation_fingerprint_sql('sources.registry') + ') q(row_count,row_sha256);\n'
    header = header.replace(marker, checks + marker, 1)
    registry_after = "DO $registry_preserved$ DECLARE n bigint; h text; BEGIN SELECT row_count,row_sha256 INTO n,h FROM (" + relation_fingerprint_sql('sources.registry') + ") q(row_count,row_sha256); IF NOT EXISTS(SELECT 1 FROM catalog_registry_before b WHERE b.row_count=n AND b.row_sha256=h) THEN RAISE EXCEPTION 'catalog_registry_changed'; END IF; END $registry_preserved$;\n"
    return gate + header + source + PRIVATE_REFS + registry_after + preserved_checks(metadata, 'after') + '\nCOMMIT;\n'


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--public-key', type=Path, required=True)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if 'output' not in args.output.resolve().parts or args.output.suffix != '.sql':
        raise ValueError('Review output must be an SQL file in a protected ignored output directory')
    metadata = json.loads(args.metadata.read_text(encoding='utf-8-sig'))
    sql = build(args.public_key.read_text(encoding='utf-8-sig'), metadata)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(sql, encoding='utf-8', newline='\n')
    manifest = {'execution_ready': False, 'production_connections': 0,
                'source_sha256': hashlib.sha256((ROOT / 'app/db/catalog_short_ids.sql').read_bytes()).hexdigest(),
                'sql_sha256': hashlib.sha256(args.output.read_bytes()).hexdigest(),
                'metadata_sha256': hashlib.sha256(args.metadata.read_bytes()).hexdigest(),
                'metadata_projection_sha256': hashlib.sha256(FRESHNESS_SQL.encode()).hexdigest(),
                'schema_acl_sequence_sha256': metadata['schema_acl_sequence_sha256'],
                'capture_search_path': CAPTURE_SEARCH_PATH, 'capture_timezone': CAPTURE_TIMEZONE,
                'catalog_backup_tables': len(CATALOG_TABLES), 'conversation_backup_tables': 0,
                'additional_preserved_relations': metadata.get('preserved_relations', {}),
                'required_stage': 'after private entity DDL, before catalog DDL; re-capture live administrator metadata',
                'pending': ['Exact source and fresh administrator contract review',
                            'Runtime/worker and Vision compatibility',
                            'Explicit operator gate review; no automatic execution']}
    args.output.with_suffix('.manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'execution_ready': False, 'sql_sha256': manifest['sql_sha256']}))


HEADER = r"""
SET LOCAL search_path=pg_catalog,kini_private,public,sources,extensions;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='240s';
LOCK TABLE kini_private.accounts,kini_private.members,kini_private.fridges,kini_private.inventory_items,kini_private.inventory_events,kini_private.meals,kini_private.recommendations,kini_private.cooking_sessions,kini_private.external_meals,kini_private.external_meal_members,kini_private.operation_logs,kini_private.ai_preference_analysis,kini_private.conversation_sessions,kini_private.conversation_turns,kini_private.conversation_messages IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE sources.registry,sources.releases,sources.active_data_releases,sources.source_records,sources.evidence,public.foods,public.recipes,public.recipe_ingredients,public.ingredients,public.ingredient_conversions IN ACCESS EXCLUSIVE MODE;
CREATE TEMP TABLE catalog_untouched_private(table_name text,n bigint,h text) ON COMMIT DROP;
DO $untouched_before$ DECLARE t text;n bigint;h text; BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','fridges','inventory_items','inventory_events','external_meal_members','ai_preference_analysis','conversation_sessions','conversation_turns','conversation_messages'] LOOP
 EXECUTE format('SELECT count(*),md5(coalesce(string_agg(md5(to_jsonb(x)::text),'''' ORDER BY md5(to_jsonb(x)::text)),'''')) FROM kini_private.%I x',t) INTO n,h;
 INSERT INTO catalog_untouched_private VALUES(t,n,h);
 END LOOP;
END $untouched_before$;
CREATE TEMP TABLE catalog_short_ids_review(approved boolean,private_refs_reviewed boolean,backup_sha256 text,source_sha256 text) ON COMMIT DROP;
CREATE TEMP TABLE catalog_short_id_map(kind text,old_id text,new_id text) ON COMMIT DROP;
CREATE TEMP TABLE catalog_short_expected_tables(schema_name text,table_name text,row_count bigint,row_sha256 text) ON COMMIT DROP;
DO $expect$ DECLARE r record;n bigint;h text; BEGIN
 FOR r IN SELECT * FROM (VALUES('sources','registry'),('sources','releases'),('sources','active_data_releases'),('sources','source_records'),('sources','evidence'),('public','foods'),('public','recipes'),('public','recipe_ingredients'),('public','ingredients'),('public','ingredient_conversions')) v(s,t) LOOP
  EXECUTE format('SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
   encode(sha256(convert_to(to_jsonb(x)::text,''UTF8'')),''hex''),'''' ORDER BY
   encode(sha256(convert_to(to_jsonb(x)::text,''UTF8'')),''hex'')),''''),''UTF8'')),''hex'') FROM %I.%I x',
   r.s,r.t) INTO n,h;
  INSERT INTO catalog_short_expected_tables VALUES(r.s,r.t,n,h);
 END LOOP;
END $expect$;
-- Old identifiers come from this locked administrator snapshot, never an
-- app-visible outside count or an offline max+1 guess.
DO $catalog_capacity$ BEGIN
 IF (SELECT count(*) FILTER(WHERE id::text!~'^RL[0-9]{6}$')+coalesce(max(substring(id::text FROM 3)::bigint) FILTER(WHERE id::text~'^RL[0-9]{6}$'),0) FROM sources.releases)>999999
 OR (SELECT count(*) FILTER(WHERE id::text!~'^EV[0-9]{6}$')+coalesce(max(substring(id::text FROM 3)::bigint) FILTER(WHERE id::text~'^EV[0-9]{6}$'),0) FROM sources.evidence)>999999
 THEN RAISE EXCEPTION 'catalog_short_identity_capacity_exhausted'; END IF;
END $catalog_capacity$;
INSERT INTO catalog_short_id_map SELECT 'release',id::text,'RL'||lpad((row_number()OVER(ORDER BY id)+(SELECT coalesce(max(substring(id::text FROM 3)::bigint),0) FROM sources.releases WHERE id::text~'^RL[0-9]{6}$'))::text,6,'0') FROM sources.releases WHERE id::text!~'^RL[0-9]{6}$';
INSERT INTO catalog_short_id_map SELECT 'evidence',id::text,'EV'||lpad((row_number()OVER(ORDER BY id)+(SELECT coalesce(max(substring(id::text FROM 3)::bigint),0) FROM sources.evidence WHERE id::text~'^EV[0-9]{6}$'))::text,6,'0') FROM sources.evidence WHERE id::text!~'^EV[0-9]{6}$';
CREATE FUNCTION pg_temp.catalog_recipe_values(v jsonb,k text DEFAULT '',p text DEFAULT '') RETURNS SETOF text LANGUAGE plpgsql STABLE AS $refs$
DECLARE x record;s text;
BEGIN
 IF k=ANY(ARRAY['payload_json','source_payload','source_metadata','raw','raw_payload','original_payload','original_ingredient','provenance','plan']) THEN RETURN; END IF;
 IF jsonb_typeof(v)='object' THEN FOR x IN SELECT key,value FROM jsonb_each(v) LOOP RETURN QUERY SELECT * FROM pg_temp.catalog_recipe_values(x.value,x.key,k); END LOOP;
 ELSIF jsonb_typeof(v)='array' THEN FOR x IN SELECT value FROM jsonb_array_elements(v) LOOP RETURN QUERY SELECT * FROM pg_temp.catalog_recipe_values(x.value,k,p); END LOOP;
 ELSIF jsonb_typeof(v)='string' THEN
  IF k=ANY(ARRAY['recipe_id','catalog_recipe_id','target_recipe_id','inventory_recipe_key','inventory_recipe_external_id','dish_reference','excluded_recipe_ids','excluded_catalog_recipe_ids']) OR (k='id' AND p=ANY(ARRAY['recipe_ref','variant_ref','recipe','source'])) THEN s:=v#>>'{}';
  ELSIF k='candidate_key' AND left(v#>>'{}',8)='catalog:' THEN s:=substring(v#>>'{}'FROM 9); END IF;
  IF s~*'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' THEN RETURN NEXT s; END IF;
 END IF;
END $refs$;
CREATE TEMP TABLE catalog_recipe_targets(id text PRIMARY KEY) ON COMMIT DROP;
INSERT INTO catalog_recipe_targets SELECT id FROM public.recipes WHERE id~*'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' ON CONFLICT DO NOTHING;
DO $recipe_capacity$ BEGIN
 IF (SELECT count(*) FROM catalog_recipe_targets)+(SELECT coalesce(max(substring(id FROM 2)::bigint),0) FROM public.recipes WHERE id~'^R[0-9]{6}$')>999999
 THEN RAISE EXCEPTION 'catalog_short_identity_capacity_exhausted'; END IF;
END $recipe_capacity$;

INSERT INTO catalog_short_id_map SELECT 'recipe',id,'R'||lpad((row_number()OVER(ORDER BY id)+(SELECT coalesce(max(substring(id FROM 2)::bigint),0) FROM public.recipes WHERE id~'^R[0-9]{6}$'))::text,6,'0') FROM catalog_recipe_targets;
CREATE SCHEMA kini_catalog_identity_backup_20261214 AUTHORIZATION postgres;
REVOKE ALL ON SCHEMA kini_catalog_identity_backup_20261214 FROM PUBLIC,anon,authenticated,service_role,kini_app,kini_voice_runtime,kini_voice_retention,kini_voice_retention_worker;
CREATE TABLE kini_catalog_identity_backup_20261214.chunks(schema_name text,table_name text,chunk_no bigint,row_count bigint,plaintext_sha256 text,ciphertext bytea,PRIMARY KEY(schema_name,table_name,chunk_no));
REVOKE ALL ON kini_catalog_identity_backup_20261214.chunks FROM PUBLIC,anon,authenticated,service_role,kini_app,kini_voice_runtime,kini_voice_retention,kini_voice_retention_worker;
DO $backup$ DECLARE t record;b record;plain text; BEGIN
 FOR t IN SELECT * FROM catalog_short_expected_tables LOOP
  FOR b IN EXECUTE format('SELECT (rn-1)/128 chunk_no,jsonb_agg(body ORDER BY rn) body FROM (SELECT row_number()OVER()rn,to_jsonb(x)body FROM %I.%I x)a GROUP BY (rn-1)/128 ORDER BY 1',t.schema_name,t.table_name) LOOP
   plain:=b.body::text;
   IF octet_length(plain)>16777216 THEN RAISE EXCEPTION 'backup_chunk_requires_smaller_reviewed_batch'; END IF;
   INSERT INTO kini_catalog_identity_backup_20261214.chunks VALUES(t.schema_name,t.table_name,b.chunk_no,jsonb_array_length(b.body),encode(sha256(convert_to(plain,'UTF8')),'hex'),extensions.pgp_pub_encrypt(plain,extensions.dearmor(__KEY__),'cipher-algo=aes256,compress-algo=1'));
  END LOOP;
  IF (SELECT coalesce(sum(row_count),0) FROM kini_catalog_identity_backup_20261214.chunks WHERE schema_name=t.schema_name AND table_name=t.table_name)<>t.row_count THEN RAISE EXCEPTION 'backup_rows_missing'; END IF;
 END LOOP;
END $backup$;
INSERT INTO catalog_short_ids_review SELECT true,true,
 (SELECT encode(sha256(convert_to(jsonb_agg(jsonb_build_object('schema',schema_name,'table',table_name,'chunk',chunk_no,'rows',row_count,'sha256',plaintext_sha256) ORDER BY schema_name,table_name,chunk_no)::text,'UTF8')),'hex') FROM kini_catalog_identity_backup_20261214.chunks),
 (SELECT encode(sha256(convert_to(jsonb_agg(jsonb_build_object('schema',schema_name,'table',table_name,'rows',row_count,'sha256',row_sha256) ORDER BY schema_name,table_name)::text,'UTF8')),'hex') FROM catalog_short_expected_tables);
"""

PRIVATE_REFS = r"""
CREATE TEMP TABLE catalog_private_ref_before(table_name text,body jsonb) ON COMMIT DROP;
DO $private_before$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['meals','cooking_sessions','recommendations','external_meals','operation_logs'] LOOP
 EXECUTE format('INSERT INTO catalog_private_ref_before SELECT %L,to_jsonb(t) FROM kini_private.%I t',t,t);
 END LOOP;
END $private_before$;
DO $private_refs$ DECLARE r record;disabled boolean; BEGIN
 FOR r IN SELECT * FROM (VALUES('meals','items'),('cooking_sessions','recipe_ref'),('recommendations','conditions'),('recommendations','candidates'),('external_meals','food_reference'),('operation_logs','details'))v(t,c) LOOP
  EXECUTE format('SELECT EXISTS(SELECT 1 FROM kini_private.%I WHERE %I IS DISTINCT FROM pg_temp.catalog_rewrite_refs(%I,%L))',r.t,r.c,r.c,r.c) INTO disabled;
  IF disabled THEN
   IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=format('kini_private.%I',r.t)::regclass AND tgname='validate_row' AND tgenabled='O') AND r.t<>'external_meals' THEN RAISE EXCEPTION 'expected_private_guard_not_active'; END IF;
   IF r.t<>'external_meals' THEN EXECUTE format('ALTER TABLE kini_private.%I DISABLE TRIGGER validate_row',r.t); END IF;
   EXECUTE format('UPDATE kini_private.%I SET %I=pg_temp.catalog_rewrite_refs(%I,%L) WHERE %I IS DISTINCT FROM pg_temp.catalog_rewrite_refs(%I,%L)',r.t,r.c,r.c,r.c,r.c,r.c,r.c);
   IF r.t<>'external_meals' THEN EXECUTE format('ALTER TABLE kini_private.%I ENABLE TRIGGER validate_row',r.t); END IF;
  END IF;
 END LOOP;
END $private_refs$;
DO $private_facts$ DECLARE t text;bad boolean; BEGIN
 FOREACH t IN ARRAY ARRAY['meals','cooking_sessions','recommendations','external_meals','operation_logs'] LOOP
 EXECUTE format('SELECT EXISTS(SELECT 1 FROM catalog_private_ref_before b FULL JOIN kini_private.%I n ON b.table_name=%L AND n.id=b.body->>''id'' WHERE b.table_name=%L AND to_jsonb(n) IS DISTINCT FROM pg_temp.catalog_rewrite_refs(b.body))',t,t,t) INTO bad;
 IF bad THEN RAISE EXCEPTION 'private_non_identity_facts_changed'; END IF;
 END LOOP;
END $private_facts$;
DO $untouched_after$ DECLARE t record;n bigint;h text; BEGIN
 FOR t IN SELECT * FROM catalog_untouched_private LOOP
 EXECUTE format('SELECT count(*),md5(coalesce(string_agg(md5(to_jsonb(x)::text),'''' ORDER BY md5(to_jsonb(x)::text)),'''')) FROM kini_private.%I x',t.table_name) INTO n,h;
 IF n<>t.n OR h<>t.h THEN RAISE EXCEPTION 'catalog_unrelated_private_rows_changed'; END IF;
 END LOOP;
END $untouched_after$;

"""

if __name__ == '__main__':
    main()
