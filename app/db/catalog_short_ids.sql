-- REVIEW-ONLY fragment. No automatic migration, transaction, role/ACL/RLS-flag changes.
-- Dependent public/source policies are reparsed exactly under the same locks and
-- transaction; private policies/triggers are never touched.
-- Caller must BEGIN, provide exact reviewed pg_temp maps/preimage evidence and
-- compose private structured-reference updates in the SAME transaction.
-- Default execution is blocked: the approval temp table does not exist.
DO $catalog_review$
BEGIN
 IF current_user <> 'postgres' OR NOT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname=current_user AND rolbypassrls
 ) THEN RAISE EXCEPTION 'catalog_short_ids_reviewed_dba_required'; END IF;
 IF to_regclass('pg_temp.catalog_short_ids_review') IS NULL
    OR to_regclass('pg_temp.catalog_short_id_map') IS NULL
    OR to_regclass('pg_temp.catalog_short_expected_tables') IS NULL THEN
  RAISE EXCEPTION 'catalog_short_ids_review_pending';
 END IF;
 IF (SELECT count(*)<>1 OR bool_and(approved IS TRUE AND private_refs_reviewed IS TRUE
     AND backup_sha256 ~ '^[0-9a-f]{64}$' AND source_sha256 ~ '^[0-9a-f]{64}$') IS NOT TRUE
     FROM pg_temp.catalog_short_ids_review) THEN
  RAISE EXCEPTION 'catalog_short_ids_backup_or_private_contract_pending';
 END IF;
 IF EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map
   WHERE kind IS NULL OR kind NOT IN ('release','evidence','recipe') OR old_id IS NULL OR new_id IS NULL
      OR old_id !~* '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}'
      OR new_id !~ CASE kind WHEN 'release' THEN '^RL[0-9]{6}$'
         WHEN 'evidence' THEN '^EV[0-9]{6}$' ELSE '^R[0-9]{6}$' END)
   OR EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map GROUP BY kind,old_id HAVING count(*)<>1)
   OR EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map GROUP BY kind,new_id HAVING count(*)<>1)
 THEN RAISE EXCEPTION 'catalog_short_ids_non_bijective_or_invalid_map'; END IF;
END $catalog_review$;
CREATE UNIQUE INDEX catalog_short_map_old_idx ON pg_temp.catalog_short_id_map(kind,old_id);
CREATE UNIQUE INDEX catalog_short_map_new_idx ON pg_temp.catalog_short_id_map(kind,new_id);
ANALYZE pg_temp.catalog_short_id_map;

LOCK TABLE sources.releases,sources.active_data_releases,sources.source_records,
 sources.evidence,public.foods,public.recipes,public.recipe_ingredients,
 public.ingredients,public.ingredient_conversions,sources.registry IN ACCESS EXCLUSIVE MODE;
DO $catalog_fresh_preimage$
DECLARE r record; n bigint; digest text; expected_source text;
BEGIN
 IF (SELECT count(*)<>10 OR count(DISTINCT (schema_name,table_name))<>10
    OR bool_and((schema_name,table_name) IN (('sources','registry'),('sources','releases'),
     ('sources','active_data_releases'),('sources','source_records'),('sources','evidence'),
     ('public','foods'),('public','recipes'),('public','recipe_ingredients'),
     ('public','ingredients'),('public','ingredient_conversions'))
     AND row_count>=0 AND row_sha256 ~ '^[0-9a-f]{64}$') IS NOT TRUE
    FROM pg_temp.catalog_short_expected_tables) THEN
  RAISE EXCEPTION 'catalog_short_ids_expected_scope_invalid';
 END IF;
 FOR r IN SELECT * FROM pg_temp.catalog_short_expected_tables LOOP
  EXECUTE format('SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
   encode(sha256(convert_to(to_jsonb(t)::text,''UTF8'')),''hex''),'''' ORDER BY
   encode(sha256(convert_to(to_jsonb(t)::text,''UTF8'')),''hex'')),''''),''UTF8'')),''hex'') FROM %I.%I t',
   r.schema_name,r.table_name) INTO n,digest;
  IF n<>r.row_count OR digest<>r.row_sha256 THEN
   RAISE EXCEPTION 'catalog_short_ids_stale_preimage';
  END IF;
 END LOOP;
 SELECT encode(sha256(convert_to(jsonb_agg(jsonb_build_object('schema',schema_name,'table',table_name,
   'rows',row_count,'sha256',row_sha256) ORDER BY schema_name,table_name)::text,'UTF8')),'hex')
  INTO expected_source FROM pg_temp.catalog_short_expected_tables;
 IF expected_source IS DISTINCT FROM (SELECT source_sha256 FROM pg_temp.catalog_short_ids_review) THEN
  RAISE EXCEPTION 'catalog_short_ids_source_manifest_mismatch';
 END IF;
END $catalog_fresh_preimage$;
-- Preserve actual pre-existing write capabilities, not broad table ACLs whose
-- INSERT is still denied by RLS. No new privilege on a business table is added.
CREATE TEMP TABLE catalog_short_writer_caps ON COMMIT DROP AS
 WITH targets(kind,relation,columns) AS (VALUES
  ('RL','sources.releases'::regclass,ARRAY['source_code','source_revision','status','import_reference']),
  ('EV','sources.evidence'::regclass,ARRAY['release_id','external_id','field_name','evidence']),
  ('R','public.recipes'::regclass,ARRAY['id','name','category']))
 SELECT t.kind,r.oid role_oid,r.rolname,r.rolsuper,
  (NOT c.relrowsecurity OR r.rolsuper OR r.rolbypassrls OR
   (NOT c.relforcerowsecurity AND pg_has_role(r.oid,c.relowner,'USAGE'))) effective_writer,
  EXISTS(SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid AND p.polcmd IN ('a','*')
    AND EXISTS(SELECT 1 FROM unnest(p.polroles) x WHERE x=0 OR pg_has_role(r.oid,x,'USAGE'))) insert_policy
 FROM targets t JOIN pg_class c ON c.oid=t.relation CROSS JOIN pg_roles r
 WHERE has_schema_privilege(r.oid,c.relnamespace,'USAGE') AND
  (has_table_privilege(r.oid,c.oid,'INSERT') OR NOT EXISTS(
   SELECT 1 FROM unnest(t.columns) col WHERE NOT has_column_privilege(r.oid,c.oid,col,'INSERT')));
DO $catalog_writer_review$
BEGIN
 IF EXISTS(SELECT 1 FROM pg_temp.catalog_short_writer_caps WHERE NOT effective_writer AND insert_policy)
 OR EXISTS(SELECT 1 FROM pg_temp.catalog_short_writer_caps WHERE effective_writer AND
  rolname IN ('anon','authenticated','kini_app','kini_voice_retention','kini_voice_runtime','kini_voice_retention_worker')) THEN
  RAISE EXCEPTION 'catalog_short_ids_effective_writer_requires_fresh_review';
 END IF;
END $catalog_writer_review$;

DO $catalog_coverage$
DECLARE source_row record;
BEGIN
 -- Natural recipe keys and already short IDs are never reissued.
 FOR source_row IN SELECT 'release' kind,id::text id FROM sources.releases
  UNION ALL SELECT 'evidence',id::text FROM sources.evidence
  UNION ALL SELECT 'recipe',id FROM public.recipes
   WHERE id ~* '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}'
 LOOP
  IF source_row.id !~ (CASE source_row.kind WHEN 'release' THEN '^RL[0-9]{6}$'
     WHEN 'evidence' THEN '^EV[0-9]{6}$' ELSE '^R[0-9]{6}$' END)
    AND NOT EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map m
       WHERE m.kind=source_row.kind AND m.old_id=source_row.id) THEN
   RAISE EXCEPTION 'catalog_short_ids_incomplete_primary_map';
  END IF;
 END LOOP;
 IF EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map m JOIN sources.releases r ON r.id::text=m.new_id WHERE m.kind='release')
 OR EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map m JOIN sources.evidence r ON r.id::text=m.new_id WHERE m.kind='evidence')
 OR EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map m JOIN public.recipes r ON r.id=m.new_id WHERE m.kind='recipe') THEN
  RAISE EXCEPTION 'catalog_short_ids_target_collision';
 END IF;
 IF EXISTS (SELECT 1 FROM pg_temp.catalog_short_id_map m WHERE
   (m.kind='release' AND NOT EXISTS (SELECT 1 FROM sources.releases r WHERE r.id::text=m.old_id)) OR
   (m.kind='evidence' AND NOT EXISTS (SELECT 1 FROM sources.evidence r WHERE r.id::text=m.old_id))) THEN
  RAISE EXCEPTION 'catalog_short_ids_unknown_primary_map';
 END IF;
 IF EXISTS (SELECT 1 FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
   JOIN pg_namespace n ON n.oid=c.relnamespace
   WHERE n.nspname IN ('public','sources') AND c.relkind IN ('r','p')
   AND a.attname='release_id' AND NOT a.attisdropped
   AND (n.nspname,c.relname) NOT IN (('sources','active_data_releases'),
    ('sources','source_records'),('sources','evidence'),('public','foods'),('public','recipes'))) THEN
  RAISE EXCEPTION 'catalog_short_ids_unreviewed_release_column';
 END IF;
 -- Future service FK additions need explicit review, never an implicit cascade.
 IF EXISTS (SELECT 1 FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
   JOIN pg_namespace n ON n.oid=c.relnamespace WHERE k.contype='f'
   AND k.confrelid IN ('sources.releases'::regclass,'sources.source_records'::regclass,
                      'sources.evidence'::regclass,'public.recipes'::regclass)
   AND n.nspname NOT IN ('sources','public')) THEN
  RAISE EXCEPTION 'catalog_short_ids_unreviewed_external_foreign_key';
 END IF;
END $catalog_coverage$;

CREATE FUNCTION pg_temp.catalog_rewrite_refs(v jsonb,k text DEFAULT '',parent_key text DEFAULT '')
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $rewrite$
DECLARE result jsonb; child record; mapped text; kind_name text; parts text[];
BEGIN
 IF k=ANY(ARRAY['payload_json','source_payload','source_metadata','raw','raw_payload',
               'original_payload','original_ingredient','provenance','plan']) THEN RETURN v; END IF;
 -- Every reviewed old_id contains this UUID pattern. jsonb text retains its
 -- ASCII hex/hyphens, so a subtree without it cannot contain a mapped identity.
 IF v::text !~* '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' THEN RETURN v; END IF;
 IF jsonb_typeof(v)='object' THEN
  result:='{}';
  FOR child IN SELECT key,value FROM jsonb_each(v) LOOP
   result:=result||jsonb_build_object(child.key,pg_temp.catalog_rewrite_refs(child.value,child.key,k));
  END LOOP;
  RETURN result;
 ELSIF jsonb_typeof(v)='array' THEN
  SELECT coalesce(jsonb_agg(pg_temp.catalog_rewrite_refs(value,k,parent_key) ORDER BY ordinality),'[]')
   INTO result FROM jsonb_array_elements(v) WITH ORDINALITY;
  RETURN result;
 ELSIF jsonb_typeof(v)<>'string' THEN RETURN v; END IF;
 kind_name:=CASE WHEN k=ANY(ARRAY['release_id','catalog_release_id','출처릴리스']) THEN 'release'
  WHEN k=ANY(ARRAY['recipe_id','catalog_recipe_id','target_recipe_id','inventory_recipe_key','inventory_recipe_external_id',
                   'dish_reference','excluded_recipe_ids','excluded_catalog_recipe_ids'])
   OR (k='id' AND parent_key=ANY(ARRAY['recipe_ref','variant_ref','recipe','source'])) THEN 'recipe' END;
 IF k='candidate_key' AND left(v#>>'{}',8)='catalog:' THEN
  RETURN to_jsonb('catalog:'||(pg_temp.catalog_rewrite_refs(
   to_jsonb(substring(v#>>'{}' FROM 9)),'recipe_id')#>>'{}'));
 END IF;
 IF kind_name IS NULL THEN RETURN v; END IF;
 SELECT new_id INTO mapped FROM pg_temp.catalog_short_id_map WHERE kind=kind_name AND old_id=v#>>'{}';
 IF mapped IS NULL AND kind_name='recipe' THEN
  -- Retired donor references retain their external identity and remain absent
  -- from the current catalog. An exact recipe map always takes precedence.
  parts:=regexp_match(v#>>'{}','^recipe:([0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}):([A-Za-z0-9_.-]{1,160})$');
  IF parts IS NOT NULL THEN
   SELECT 'recipe:'||new_id||':'||parts[3] INTO mapped
    FROM pg_temp.catalog_short_id_map WHERE kind='release' AND old_id=parts[1];
  END IF;
 END IF;
 RETURN CASE WHEN mapped IS NULL THEN v ELSE to_jsonb(mapped) END;
END $rewrite$;

-- Full row proof is performed relation by relation while all source locks hold.
-- Reuse one TEMP heap created in this transaction. TRUNCATE can reclaim its
-- storage in place; repeated DROP/CREATE may retain deleted files until COMMIT.
CREATE TEMP TABLE catalog_short_ids_expected(schema_name text,table_name text,body jsonb) ON COMMIT DROP;
CREATE UNIQUE INDEX catalog_expected_json_pk ON pg_temp.catalog_short_ids_expected
 (schema_name,table_name,(body->>'id')) WHERE (schema_name,table_name) IN
 (('public','ingredients'),('public','recipes'),('sources','evidence'));
CREATE TEMP TABLE catalog_short_ids_proofs(
 schema_name text,table_name text,row_count bigint NOT NULL,row_sha256 text NOT NULL,
 full_row_proven boolean NOT NULL,PRIMARY KEY(schema_name,table_name)) ON COMMIT DROP;
-- Small immutable paging keys and canonical row digests for the three large
-- JSON relations. No complete source/expected JSON bodies accumulate here.
CREATE TEMP TABLE catalog_short_chunk_keys(
 source_id text PRIMARY KEY,canonical_id text UNIQUE NOT NULL,row_sha256 text NOT NULL,batch_no bigint NOT NULL) ON COMMIT DROP;
CREATE INDEX catalog_chunk_batch ON pg_temp.catalog_short_chunk_keys(batch_no,source_id);
CREATE TEMP TABLE catalog_short_chunk_hashes(canonical_id text PRIMARY KEY,row_sha256 text NOT NULL) ON COMMIT DROP;
CREATE TEMP TABLE catalog_short_ids_foreign_keys ON COMMIT DROP AS
 SELECT k.conrelid,n.nspname schema_name,c.relname table_name,k.conname,
        pg_get_constraintdef(k.oid) definition,k.convalidated
 FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE k.contype='f' AND n.nspname IN ('public','sources') AND k.confrelid IN
 ('sources.releases'::regclass,'sources.source_records'::regclass,'sources.evidence'::regclass,'public.recipes'::regclass);
CREATE TEMP TABLE catalog_short_ids_policies ON COMMIT DROP AS
 SELECT n.nspname schema_name,c.relname table_name,p.polname,p.polpermissive,p.polcmd,p.polroles,
  pg_get_expr(p.polqual,p.polrelid) qual,pg_get_expr(p.polwithcheck,p.polrelid) with_check
 FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname IN ('public','sources');
DO $catalog_policy_dependencies$
DECLARE r record;
BEGIN
 IF EXISTS(SELECT 1 FROM pg_temp.catalog_short_ids_policies WHERE
  coalesce(qual,'') ~* '::[[:space:]]*uuid' OR coalesce(with_check,'') ~* '::[[:space:]]*uuid') THEN
  RAISE EXCEPTION 'catalog_short_ids_policy_uuid_cast_requires_review';
 END IF;
 FOR r IN SELECT * FROM pg_temp.catalog_short_ids_policies LOOP
  EXECUTE format('DROP POLICY %I ON %I.%I',r.polname,r.schema_name,r.table_name);
 END LOOP;
END $catalog_policy_dependencies$;
DO $drop_catalog_fks$
DECLARE r record;
BEGIN
 FOR r IN SELECT * FROM pg_temp.catalog_short_ids_foreign_keys LOOP
  IF NOT r.convalidated THEN RAISE EXCEPTION 'catalog_short_ids_unvalidated_source_fk'; END IF;
  EXECUTE format('ALTER TABLE %I.%I DROP CONSTRAINT %I',r.schema_name,r.table_name,r.conname);
 END LOOP;
END $drop_catalog_fks$;

DO $catalog_relations$
DECLARE r record; differences bigint; n bigint; h text; has_release boolean;
 batch bigint; batch_rows bigint; current_hash text; chunk_bytes bigint;
 id_set text; release_set text; release_changed text;
BEGIN
 FOR r IN SELECT * FROM (VALUES
  (1,'sources','releases','release',NULL),
  (2,'sources','active_data_releases',NULL,NULL),
  (3,'sources','source_records',NULL,NULL),
  (4,'sources','evidence','evidence','evidence'),
  (5,'public','foods',NULL,NULL),
  (6,'public','recipes','recipe','cooking'),
  (7,'public','recipe_ingredients',NULL,NULL),
  (8,'public','ingredients',NULL,'details'),
  (9,'public','ingredient_conversions',NULL,NULL)
 ) v(ord,schema_name,table_name,identity_kind,json_column) ORDER BY ord LOOP
  -- Earlier relation updates must not silently alter a future relation via a
  -- source trigger. Bind this still-unmodified table to the locked initial
  -- source manifest before projecting its exact expected rows.
  EXECUTE format($original$
   SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
    encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex'),'' ORDER BY
    encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex')),''),'UTF8')),'hex') FROM %I.%I t
  $original$,r.schema_name,r.table_name) INTO n,h;
  IF NOT EXISTS(SELECT 1 FROM pg_temp.catalog_short_expected_tables e
   WHERE e.schema_name=r.schema_name AND e.table_name=r.table_name AND e.row_count=n AND e.row_sha256=h)
  THEN RAISE EXCEPTION 'catalog_short_ids_unprocessed_source_changed'; END IF;
  SELECT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=format('%I.%I',r.schema_name,r.table_name)::regclass
   AND attname='release_id' AND NOT attisdropped) INTO has_release;
  IF (r.schema_name,r.table_name) IN (('public','ingredients'),('public','recipes'),('sources','evidence')) THEN
   IF r.schema_name='sources' AND r.table_name='evidence' THEN
    ALTER TABLE sources.evidence ALTER COLUMN id DROP DEFAULT,
     ALTER COLUMN id TYPE text USING id::text,ALTER COLUMN release_id TYPE text USING release_id::text;
   ELSIF has_release THEN
    EXECUTE format('ALTER TABLE %I.%I ALTER COLUMN release_id TYPE text USING release_id::text',r.schema_name,r.table_name);
   END IF;
   -- UUID -> text must preserve the complete original JSON representation.
   EXECUTE format($type_proof$
    SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
     encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex'),'' ORDER BY
     encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex')),''),'UTF8')),'hex') FROM %I.%I t
   $type_proof$,r.schema_name,r.table_name) INTO differences,current_hash;
   IF differences<>n OR current_hash IS DISTINCT FROM h THEN RAISE EXCEPTION 'catalog_short_ids_type_json_changed'; END IF;
   EXECUTE format($keys$
    INSERT INTO pg_temp.catalog_short_chunk_keys
    SELECT t.id,coalesce((SELECT new_id FROM pg_temp.catalog_short_id_map WHERE kind=%L AND old_id=t.id),t.id),
     encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex'),(row_number() OVER(ORDER BY t.id)-1)/128
    FROM %I.%I t
   $keys$,r.identity_kind,r.schema_name,r.table_name);
   ANALYZE pg_temp.catalog_short_chunk_keys;
   IF (SELECT count(*) FROM pg_temp.catalog_short_chunk_keys)<>n THEN RAISE EXCEPTION 'catalog_short_ids_chunk_key_count'; END IF;
   FOR batch IN SELECT DISTINCT batch_no FROM pg_temp.catalog_short_chunk_keys ORDER BY batch_no LOOP
    -- Page by frozen original keys: IDs change during migration, so OFFSET or
    -- paging over the mutable source PK would skip/repeat rows.
    SELECT count(*) INTO batch_rows FROM pg_temp.catalog_short_chunk_keys WHERE batch_no=batch;
    IF batch_rows NOT BETWEEN 1 AND 128 THEN RAISE EXCEPTION 'catalog_short_ids_chunk_key_bound'; END IF;
    EXECUTE format($untouched_chunk$
     SELECT count(*) FROM pg_temp.catalog_short_chunk_keys k LEFT JOIN %I.%I t ON t.id=k.source_id
     WHERE k.batch_no=$1 AND (t.id IS NULL OR encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') IS DISTINCT FROM k.row_sha256)
    $untouched_chunk$,r.schema_name,r.table_name) INTO differences USING batch;
    IF differences<>0 THEN RAISE EXCEPTION 'catalog_short_ids_chunk_source_changed'; END IF;
    EXECUTE format($chunk_expected$
     INSERT INTO pg_temp.catalog_short_ids_expected
     SELECT %L,%L,pg_temp.catalog_rewrite_refs(to_jsonb(t))||jsonb_build_object('id',k.canonical_id)
     FROM %I.%I t JOIN pg_temp.catalog_short_chunk_keys k ON t.id=k.source_id WHERE k.batch_no=$1
    $chunk_expected$,r.schema_name,r.table_name,r.schema_name,r.table_name) USING batch;
    SELECT count(*),coalesce(sum(octet_length(convert_to(body::text,'UTF8'))),0)+2*count(*)+2
     INTO differences,chunk_bytes FROM pg_temp.catalog_short_ids_expected;
    IF differences<>batch_rows OR chunk_bytes>16777216 THEN RAISE EXCEPTION 'catalog_short_ids_chunk_exceeds_reviewed_bound'; END IF;
    ANALYZE pg_temp.catalog_short_ids_expected;
    -- One UPDATE per changed row: writing ID, release and JSON separately
    -- retains intermediate heap/index versions and generates avoidable WAL.
    id_set:=CASE WHEN r.identity_kind IS NOT NULL THEN 'id=k.canonical_id,' ELSE '' END;
    release_set:=CASE WHEN has_release THEN 'release_id=e.body->>''release_id'',' ELSE '' END;
    release_changed:=CASE WHEN has_release THEN ' OR t.release_id IS DISTINCT FROM e.body->>''release_id''' ELSE '' END;
    EXECUTE format($chunk_write$
     UPDATE %I.%I t SET %s %s %I=CASE
      WHEN coalesce(t.%I,'null'::jsonb) IS DISTINCT FROM e.body->%L THEN e.body->%L ELSE t.%I END
     FROM pg_temp.catalog_short_chunk_keys k JOIN pg_temp.catalog_short_ids_expected e ON e.body->>'id'=k.canonical_id
     WHERE k.batch_no=$1 AND t.id=k.source_id
      AND (t.id IS DISTINCT FROM k.canonical_id %s OR coalesce(t.%I,'null'::jsonb) IS DISTINCT FROM e.body->%L)
    $chunk_write$,r.schema_name,r.table_name,id_set,release_set,r.json_column,r.json_column,r.json_column,r.json_column,r.json_column,
     release_changed,r.json_column,r.json_column) USING batch;
    EXECUTE format($chunk_exact$
     SELECT count(*) FROM (
      (SELECT to_jsonb(t) body FROM %I.%I t JOIN pg_temp.catalog_short_ids_expected e ON t.id=e.body->>'id'
       EXCEPT ALL SELECT body FROM pg_temp.catalog_short_ids_expected)
      UNION ALL
      (SELECT body FROM pg_temp.catalog_short_ids_expected EXCEPT ALL
       SELECT to_jsonb(t) body FROM %I.%I t JOIN pg_temp.catalog_short_ids_expected e ON t.id=e.body->>'id')
     ) changed
    $chunk_exact$,r.schema_name,r.table_name,r.schema_name,r.table_name) INTO differences;
    IF differences<>0 THEN RAISE EXCEPTION 'catalog_short_ids_non_identity_fact_changed'; END IF;
    INSERT INTO pg_temp.catalog_short_chunk_hashes
     SELECT body->>'id',encode(sha256(convert_to(body::text,'UTF8')),'hex') FROM pg_temp.catalog_short_ids_expected;
    TRUNCATE pg_temp.catalog_short_ids_expected;
   END LOOP;
   IF (SELECT count(*) FROM pg_temp.catalog_short_chunk_hashes)<>n THEN RAISE EXCEPTION 'catalog_short_ids_incomplete_chunks'; END IF;
   EXECUTE format('SELECT count(*) FROM %I.%I',r.schema_name,r.table_name) INTO differences;
   IF differences<>n THEN RAISE EXCEPTION 'catalog_short_ids_chunk_final_row_count'; END IF;
   SELECT encode(sha256(convert_to(coalesce(string_agg(row_sha256,'' ORDER BY row_sha256),''),'UTF8')),'hex')
    INTO h FROM pg_temp.catalog_short_chunk_hashes;
   TRUNCATE pg_temp.catalog_short_chunk_keys,pg_temp.catalog_short_chunk_hashes;
  ELSE
  -- Do not materialize a second raw preimage. Each original full row projects
  -- directly into this one relation's exact canonical expectation.
  EXECUTE format($expected$
   INSERT INTO pg_temp.catalog_short_ids_expected
   SELECT %L,%L,pg_temp.catalog_rewrite_refs(p.body)||
    CASE WHEN %L IS NOT NULL THEN jsonb_build_object('id',coalesce(
     (SELECT new_id FROM pg_temp.catalog_short_id_map WHERE kind=%L AND old_id=p.body->>'id'),p.body->>'id')) ELSE '{}' END
   FROM (SELECT to_jsonb(t) body FROM %I.%I t) p
  $expected$,r.schema_name,r.table_name,r.identity_kind,r.identity_kind,r.schema_name,r.table_name);
  ANALYZE pg_temp.catalog_short_ids_expected;
  SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
   encode(sha256(convert_to(body::text,'UTF8')),'hex'),'' ORDER BY
   encode(sha256(convert_to(body::text,'UTF8')),'hex')),''),'UTF8')),'hex')
   INTO n,h FROM pg_temp.catalog_short_ids_expected;
  IF r.schema_name='sources' AND r.table_name='releases' THEN
   ALTER TABLE sources.releases ALTER COLUMN id DROP DEFAULT,ALTER COLUMN id TYPE text USING id::text;
  ELSIF has_release THEN
   EXECUTE format('ALTER TABLE %I.%I ALTER COLUMN release_id TYPE text USING release_id::text',r.schema_name,r.table_name);
  END IF;
  IF r.identity_kind IS NOT NULL THEN
   EXECUTE format('UPDATE %I.%I t SET id=m.new_id FROM pg_temp.catalog_short_id_map m WHERE m.kind=%L AND t.id=m.old_id',r.schema_name,r.table_name,r.identity_kind);
  END IF;
  IF has_release THEN
   EXECUTE format('UPDATE %I.%I t SET release_id=m.new_id FROM pg_temp.catalog_short_id_map m WHERE m.kind=''release'' AND t.release_id=m.old_id',r.schema_name,r.table_name);
  END IF;
  IF r.schema_name='public' AND r.table_name='recipe_ingredients' THEN
   UPDATE public.recipe_ingredients t SET recipe_id=m.new_id FROM pg_temp.catalog_short_id_map m WHERE m.kind='recipe' AND t.recipe_id=m.old_id;
  END IF;
  -- Keep the exact bidirectional full-row multiset proof, not a hash substitute.
  EXECUTE format('SELECT count(*) FROM (
   (SELECT to_jsonb(t) body FROM %I.%I t EXCEPT ALL SELECT body FROM pg_temp.catalog_short_ids_expected)
   UNION ALL
   (SELECT body FROM pg_temp.catalog_short_ids_expected EXCEPT ALL SELECT to_jsonb(t) body FROM %I.%I t)
   ) changed',r.schema_name,r.table_name,r.schema_name,r.table_name) INTO differences;
  IF differences<>0 THEN RAISE EXCEPTION 'catalog_short_ids_non_identity_fact_changed'; END IF;
  -- The table and index were created in this transaction and are never shared.
  -- Truncate only the TEMP proof staging, never a source/business relation.
  TRUNCATE pg_temp.catalog_short_ids_expected;
  END IF;
  INSERT INTO pg_temp.catalog_short_ids_proofs VALUES(r.schema_name,r.table_name,n,h,true);
 END LOOP;
END $catalog_relations$;

ALTER TABLE sources.releases ADD CONSTRAINT releases_canonical_id_check CHECK (id ~ '^RL[0-9]{6}$');
ALTER TABLE sources.evidence ADD CONSTRAINT evidence_canonical_id_check CHECK (id ~ '^EV[0-9]{6}$');
ALTER TABLE public.recipes ADD CONSTRAINT recipes_canonical_id_check
 CHECK (id !~* '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}');

DO $restore_catalog_fks$
DECLARE r record;
BEGIN
 FOR r IN SELECT * FROM pg_temp.catalog_short_ids_foreign_keys LOOP
  EXECUTE format('ALTER TABLE %I.%I ADD CONSTRAINT %I %s',r.schema_name,r.table_name,r.conname,r.definition);
 END LOOP;
END $restore_catalog_fks$;
DO $restore_catalog_policies$
DECLARE r record; roles_sql text;
BEGIN
 FOR r IN SELECT * FROM pg_temp.catalog_short_ids_policies LOOP
  SELECT string_agg(CASE WHEN x=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(x)) END,',' ORDER BY x)
   INTO roles_sql FROM unnest(r.polroles) x;
  EXECUTE format('CREATE POLICY %I ON %I.%I AS %s FOR %s TO %s%s%s',r.polname,r.schema_name,r.table_name,
   CASE WHEN r.polpermissive THEN 'PERMISSIVE' ELSE 'RESTRICTIVE' END,
   CASE r.polcmd WHEN 'r' THEN 'SELECT' WHEN 'a' THEN 'INSERT' WHEN 'w' THEN 'UPDATE' WHEN 'd' THEN 'DELETE' ELSE 'ALL' END,
   roles_sql,CASE WHEN r.qual IS NULL THEN '' ELSE ' USING ('||r.qual||')' END,
   CASE WHEN r.with_check IS NULL THEN '' ELSE ' WITH CHECK ('||r.with_check||')' END);
 END LOOP;
 IF EXISTS(
  (SELECT * FROM pg_temp.catalog_short_ids_policies EXCEPT
   SELECT n.nspname,c.relname,p.polname,p.polpermissive,p.polcmd,p.polroles,
    pg_get_expr(p.polqual,p.polrelid),pg_get_expr(p.polwithcheck,p.polrelid)
   FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace
   WHERE n.nspname IN ('public','sources'))
  UNION ALL
  (SELECT n.nspname,c.relname,p.polname,p.polpermissive,p.polcmd,p.polroles,
    pg_get_expr(p.polqual,p.polrelid),pg_get_expr(p.polwithcheck,p.polrelid)
   FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace
   WHERE n.nspname IN ('public','sources') EXCEPT SELECT * FROM pg_temp.catalog_short_ids_policies)
 ) THEN RAISE EXCEPTION 'catalog_short_ids_policy_contract_changed'; END IF;
END $restore_catalog_policies$;

-- Read-only app/retention actors get no allocator access. An existing effective
-- import writer may execute only the namespaces it can already INSERT into.
CREATE SEQUENCE IF NOT EXISTS sources.short_rl_id;
CREATE SEQUENCE IF NOT EXISTS sources.short_ev_id;
CREATE SEQUENCE IF NOT EXISTS sources.short_r_id;
CREATE FUNCTION sources.next_catalog_id(prefix text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $catalog_next$
DECLARE n bigint; actor text; actor_oid oid; relation_id regclass; required_columns text[];
BEGIN
 IF prefix IS NULL OR prefix NOT IN ('RL','EV','R') THEN RAISE EXCEPTION 'catalog_id_prefix_invalid'; END IF;
 -- SECURITY DEFINER changes current_user. The protected PostgreSQL role GUC
 -- retains SET ROLE's invoker; session_user covers direct database logins.
 actor:=coalesce(nullif(current_setting('role',true),'none'),session_user);
 SELECT oid INTO actor_oid FROM pg_roles WHERE rolname=actor;
 relation_id:=CASE prefix WHEN 'RL' THEN 'sources.releases'::regclass
  WHEN 'EV' THEN 'sources.evidence'::regclass ELSE 'public.recipes'::regclass END;
 required_columns:=CASE prefix WHEN 'RL' THEN ARRAY['source_code','source_revision','status','import_reference']
  WHEN 'EV' THEN ARRAY['release_id','external_id','field_name','evidence'] ELSE ARRAY['id','name','category'] END;
 IF NOT EXISTS(SELECT 1 FROM pg_roles r JOIN pg_class c ON c.oid=relation_id WHERE r.oid=actor_oid
   AND has_schema_privilege(r.oid,c.relnamespace,'USAGE')
   AND (has_table_privilege(r.oid,c.oid,'INSERT') OR NOT EXISTS(
    SELECT 1 FROM unnest(required_columns) col WHERE NOT has_column_privilege(r.oid,c.oid,col,'INSERT')))
   AND (NOT c.relrowsecurity OR r.rolsuper OR r.rolbypassrls OR
    (NOT c.relforcerowsecurity AND pg_has_role(r.oid,c.relowner,'USAGE')))) THEN
  RAISE EXCEPTION 'catalog_id_namespace_writer_required' USING ERRCODE='42501';
 END IF;
 n:=nextval(format('sources.short_%s_id',lower(prefix))::regclass);
 IF n<1 OR n>999999 THEN RAISE EXCEPTION 'catalog_id_namespace_exhausted'; END IF;
 RETURN prefix||lpad(n::text,6,'0');
END $catalog_next$;
ALTER FUNCTION sources.next_catalog_id(text) OWNER TO postgres;
REVOKE ALL ON FUNCTION sources.next_catalog_id(text) FROM PUBLIC;
DO $catalog_allocator_acl$
DECLARE r record;
BEGIN
 -- Supabase/database default ACLs must not expose a new SECURITY DEFINER
 -- function or its counters to runtime roles, even indirectly via defaults.
 FOR r IN SELECT DISTINCT a.grantee FROM pg_proc p CROSS JOIN LATERAL
  aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
  WHERE p.oid='sources.next_catalog_id(text)'::regprocedure AND a.grantee<>p.proowner AND a.grantee<>0 LOOP
  EXECUTE format('REVOKE ALL ON FUNCTION sources.next_catalog_id(text) FROM %I',pg_get_userbyid(r.grantee));
 END LOOP;
 FOR r IN SELECT DISTINCT role_oid,rolname FROM pg_temp.catalog_short_writer_caps
  WHERE effective_writer AND NOT rolsuper AND rolname<>'postgres' LOOP
  EXECUTE format('GRANT EXECUTE ON FUNCTION sources.next_catalog_id(text) TO %I',r.rolname);
 END LOOP;
 FOR r IN SELECT DISTINCT c.relname,a.grantee FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  CROSS JOIN LATERAL aclexplode(coalesce(c.relacl,acldefault('S',c.relowner))) a
  WHERE n.nspname='sources' AND c.relname IN ('short_rl_id','short_ev_id','short_r_id')
    AND a.grantee<>c.relowner LOOP
  EXECUTE format('REVOKE ALL ON SEQUENCE sources.%I FROM %s',r.relname,
   CASE WHEN r.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r.grantee)) END);
 END LOOP;
END $catalog_allocator_acl$;
ALTER TABLE sources.releases ALTER COLUMN id SET DEFAULT sources.next_catalog_id('RL');
ALTER TABLE sources.evidence ALTER COLUMN id SET DEFAULT sources.next_catalog_id('EV');
ALTER TABLE public.recipes ALTER COLUMN id SET DEFAULT sources.next_catalog_id('R');
DO $catalog_sequences$
DECLARE p text; maximum bigint; current_value bigint; was_called boolean;
BEGIN
 FOREACH p IN ARRAY ARRAY['RL','EV','R'] LOOP
  IF p='RL' THEN SELECT coalesce(max(substring(id FROM 3)::bigint),0) INTO maximum FROM sources.releases WHERE id ~ '^RL[0-9]{6}$';
  ELSIF p='EV' THEN SELECT coalesce(max(substring(id FROM 3)::bigint),0) INTO maximum FROM sources.evidence WHERE id ~ '^EV[0-9]{6}$';
  ELSE SELECT coalesce(max(substring(id FROM 2)::bigint),0) INTO maximum FROM public.recipes WHERE id ~ '^R[0-9]{6}$'; END IF;
  SELECT greatest(maximum,coalesce(max(substring(new_id FROM length(p)+1)::bigint),0)) INTO maximum FROM pg_temp.catalog_short_id_map
   WHERE kind=CASE p WHEN 'RL' THEN 'release' WHEN 'EV' THEN 'evidence' ELSE 'recipe' END;
  EXECUTE format('SELECT last_value,is_called FROM sources.short_%s_id',lower(p)) INTO current_value,was_called;
  IF maximum>0 AND (maximum>current_value OR maximum=current_value AND NOT was_called) THEN
   PERFORM setval(format('sources.short_%s_id',lower(p))::regclass,maximum,true);
  END IF;
 END LOOP;
END $catalog_sequences$;

DO $catalog_facts_proof$
DECLARE r record; n bigint; h text;
BEGIN
 IF (SELECT count(*)<>9 OR bool_and(full_row_proven AND row_count>=0 AND row_sha256~'^[0-9a-f]{64}$') IS NOT TRUE
     FROM pg_temp.catalog_short_ids_proofs)
 OR EXISTS(
  SELECT 1 FROM pg_temp.catalog_short_expected_tables e FULL JOIN pg_temp.catalog_short_ids_proofs p
   ON p.schema_name=e.schema_name AND p.table_name=e.table_name
  WHERE (e.schema_name,e.table_name) IS DISTINCT FROM ('sources','registry')
   AND (e.schema_name IS NULL OR p.schema_name IS NULL OR e.row_count<>p.row_count))
 OR EXISTS(SELECT 1 FROM pg_temp.catalog_short_ids_expected)
 THEN RAISE EXCEPTION 'catalog_short_ids_incomplete_exact_proof_manifest'; END IF;
 -- Each relation already passed full EXCEPT ALL while its expectation existed.
 -- A final digest detects later cross-relation effects without retaining nine
 -- full JSON copies. Expected counts/hashes survive only as small metadata.
 FOR r IN SELECT * FROM pg_temp.catalog_short_ids_proofs LOOP
  EXECUTE format($digest$
   SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
    encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex'),'' ORDER BY
    encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex')),''),'UTF8')),'hex') FROM %I.%I t
  $digest$,r.schema_name,r.table_name) INTO n,h;
  IF n<>r.row_count OR h IS DISTINCT FROM r.row_sha256 THEN RAISE EXCEPTION 'catalog_short_ids_post_proof_fact_changed'; END IF;
 END LOOP;
END $catalog_facts_proof$;
-- Caller still must validate private canonical refs, immutable approval evidence,
-- active preview 409, completed retry replay and exact catalog rights gates.
