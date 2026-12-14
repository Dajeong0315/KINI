-- DEC-SERVER-NONCE-DRAFT-1214. Caller owns one transaction; no startup execution.
-- Install only after private canonical IDs and CV/CT. Inventory/Vision nonces stay UUID.
-- A reviewed wrapper must first encrypt the twelve non-conversation preimages.
DO $preflight$
BEGIN
 IF current_user<>'postgres' OR current_setting('kini.server_nonce_reviewed',true) IS DISTINCT FROM 'true'
    OR current_setting('kini.server_nonce_backup_verified',true) IS DISTINCT FROM 'true'
 THEN RAISE EXCEPTION 'server_nonce_review_and_backup_required'; END IF;
 IF to_regprocedure('kini_private.private_nonce_storage(uuid)') IS NULL
    OR to_regprocedure('kini_private.private_nonce_uuid(text)') IS NULL
 THEN RAISE EXCEPTION 'private_nonce_codec_required'; END IF;
 IF EXISTS(SELECT 1 FROM (VALUES ('recommendations','request_key'),('conversation_sessions','request_key'),
    ('conversation_turns','request_key'),('operation_logs','correlation_id')) q(t,c)
 LEFT JOIN pg_attribute a ON a.attrelid=to_regclass('kini_private.'||q.t) AND a.attname=q.c AND NOT a.attisdropped
 WHERE a.atttypid IS DISTINCT FROM 'uuid'::regtype) THEN RAISE EXCEPTION 'expected_original_server_nonce_uuid_columns'; END IF;
 IF (SELECT atttypid FROM pg_attribute WHERE attrelid='kini_private.cooking_sessions'::regclass AND attname='request_key')<>'text'::regtype
 THEN RAISE EXCEPTION 'canonical_cooking_nonce_required'; END IF;
END $preflight$;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
SET LOCAL search_path=pg_catalog,kini_private;
SELECT pg_advisory_xact_lock(hashtextextended('kini:server-nonce-n23-v1',0));
LOCK TABLE kini_private.accounts,kini_private.members,kini_private.fridges,kini_private.inventory_items,
 kini_private.inventory_events,kini_private.meals,kini_private.recommendations,kini_private.cooking_sessions,
 kini_private.external_meals,kini_private.external_meal_members,kini_private.operation_logs,
 kini_private.ai_preference_analysis,kini_private.conversation_sessions,kini_private.conversation_turns,
 kini_private.conversation_messages IN ACCESS EXCLUSIVE MODE;

CREATE FUNCTION kini_private.server_nonce_key(value text) RETURNS text
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path=pg_catalog AS $key$
BEGIN
 IF value ~ '^N[A-Za-z0-9_-]{22}$' THEN
  PERFORM kini_private.private_nonce_uuid(value); RETURN value;
 ELSIF value ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
  RETURN kini_private.private_nonce_storage(value::uuid);
 END IF;
 RETURN value;
END $key$;
REVOKE ALL ON FUNCTION kini_private.server_nonce_key(text) FROM PUBLIC,anon,authenticated,service_role,kini_voice_retention;
GRANT EXECUTE ON FUNCTION kini_private.server_nonce_key(text) TO kini_app;

-- These are explicitly classified metadata paths. Never walk frozen/source JSON.
CREATE FUNCTION pg_temp.server_nonce_expected(t text, v jsonb) RETURNS jsonb
LANGUAGE plpgsql SET search_path=pg_catalog AS $expected$
DECLARE x jsonb; k text; r jsonb;
BEGIN
 IF t IN ('recommendations','conversation_sessions','conversation_turns') THEN
  RETURN jsonb_set(v,'{request_key}',to_jsonb(kini_private.server_nonce_key(v->>'request_key')));
 ELSIF t='meals' THEN
  IF v->>'save_request_key' IS NOT NULL THEN v:=jsonb_set(v,'{save_request_key}',to_jsonb(kini_private.server_nonce_key(v->>'save_request_key'))); END IF;
 ELSIF t='operation_logs' THEN
  IF v->>'correlation_id' IS NOT NULL THEN v:=jsonb_set(v,'{correlation_id}',to_jsonb(kini_private.server_nonce_key(v->>'correlation_id'))); END IF;
  IF v#>>'{details,voice_delivery,claim_id}' IS NOT NULL THEN
   v:=jsonb_set(v,'{details,voice_delivery,claim_id}',to_jsonb(kini_private.server_nonce_key(v#>>'{details,voice_delivery,claim_id}')));
  END IF;
  IF v#>>'{details,previous_request_key}' IS NOT NULL THEN
   v:=jsonb_set(v,'{details,previous_request_key}',to_jsonb(kini_private.server_nonce_key(v#>>'{details,previous_request_key}')));
  END IF;
  -- Historical UUID identity metadata, not a current RC foreign key. Preserve bits,
  -- never rematch a recommendation or rewrite its raw/provenance payload.
  IF v#>>'{details,original_recommendation_id}' IS NOT NULL THEN
   v:=jsonb_set(v,'{details,original_recommendation_id}',to_jsonb(kini_private.server_nonce_key(v#>>'{details,original_recommendation_id}')));
  END IF;
  IF v->>'event_name'='external_meal_saved' AND v->>'dedupe_key' LIKE 'external-request:%' THEN
   v:=jsonb_set(v,'{dedupe_key}',to_jsonb('external-request:'||kini_private.server_nonce_key(substring(v->>'dedupe_key',18))));
  END IF;
 ELSIF t='accounts' THEN
  x:=v#>'{settings,private_deletion_v1,requests}';
  IF x IS NOT NULL THEN
   IF jsonb_typeof(x)<>'array' OR EXISTS(SELECT 1 FROM jsonb_array_elements(x) e WHERE jsonb_typeof(e)<>'string') THEN RAISE EXCEPTION 'invalid_deletion_nonce_list'; END IF;
   SELECT coalesce(jsonb_agg(to_jsonb(key) ORDER BY first_position),'[]') INTO r FROM
    (SELECT kini_private.server_nonce_key(e#>>'{}') key,min(n) first_position FROM jsonb_array_elements(x) WITH ORDINALITY a(e,n) GROUP BY 1) q;
   v:=jsonb_set(v,'{settings,private_deletion_v1,requests}',r);
  END IF;
 ELSIF t='cooking_sessions' THEN
  IF v#>'{review,line_keys}' IS NOT NULL THEN
   SELECT coalesce(jsonb_object_agg(key,to_jsonb(kini_private.server_nonce_key(value#>>'{}'))),'{}') INTO x FROM jsonb_each(v#>'{review,line_keys}');
   v:=jsonb_set(v,'{review,line_keys}',x);
  END IF;
  FOREACH k IN ARRAY ARRAY['request_key','meal_request_key'] LOOP
   IF v#>>ARRAY['review','confirmation',k] IS NOT NULL THEN
    v:=jsonb_set(v,ARRAY['review','confirmation',k],to_jsonb(kini_private.server_nonce_key(v#>>ARRAY['review','confirmation',k])));
   END IF;
  END LOOP;
 END IF;
 RETURN v;
END $expected$;

CREATE TEMP TABLE server_nonce_business_before(table_name text,row_data jsonb) ON COMMIT DROP;
-- No conversation body or conditions copy, including TEMP or encrypted backups.
CREATE TEMP TABLE server_nonce_voice_before(table_name text,id text,account_id text,request_key text,content_hash text) ON COMMIT DROP;
CREATE TEMP TABLE server_nonce_sequence_before(name regclass PRIMARY KEY,last_value bigint,is_called boolean) ON COMMIT DROP;
CREATE TEMP TABLE server_nonce_function_before ON COMMIT DROP AS
 SELECT p.oid,md5(pg_get_functiondef(p.oid)) digest FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
 WHERE n.nspname='kini_private' AND p.prokind='f' AND p.proname<>'compact_cooking_review_valid';
CREATE TEMP TABLE server_nonce_views_before ON COMMIT DROP AS
 SELECT c.oid,pg_get_viewdef(c.oid,true) definition FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' AND c.relkind='v';
CREATE TEMP TABLE server_nonce_rls_before ON COMMIT DROP AS
 SELECT c.oid,c.relrowsecurity,c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' AND c.relkind='r';
DO $capture$ DECLARE t text; s record; BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','fridges','inventory_items','inventory_events','meals','recommendations',
  'cooking_sessions','external_meals','external_meal_members','operation_logs','ai_preference_analysis'] LOOP
  EXECUTE format('INSERT INTO server_nonce_business_before SELECT %L,to_jsonb(x) FROM kini_private.%I x',t,t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['conversation_sessions','conversation_turns','conversation_messages'] LOOP
  EXECUTE format('INSERT INTO server_nonce_voice_before SELECT %L,id::text,account_id::text,%s,md5((to_jsonb(x)-%L)::text) FROM kini_private.%I x',
    t,CASE WHEN t='conversation_messages' THEN 'NULL::text' ELSE 'request_key::text' END,
    CASE WHEN t='conversation_messages' THEN '__no_such_column__' ELSE 'request_key' END,t);
 END LOOP;
 FOR s IN SELECT c.oid::regclass name FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' AND c.relkind='S' LOOP
  EXECUTE format('INSERT INTO server_nonce_sequence_before SELECT %L::regclass,last_value,is_called FROM %s',s.name::text,s.name);
 END LOOP;
END $capture$;

-- Only the seven touched tables' trigger states and policies are temporarily suspended.
-- Inventory/fridge/Vision trigger definitions and states are not touched.
CREATE TEMP TABLE server_nonce_triggers ON COMMIT DROP AS
 SELECT tgrelid::regclass relation,tgname,tgenabled FROM pg_trigger
 WHERE NOT tgisinternal AND tgrelid IN ('kini_private.accounts'::regclass,'kini_private.meals'::regclass,
 'kini_private.recommendations'::regclass,'kini_private.cooking_sessions'::regclass,'kini_private.operation_logs'::regclass,
 'kini_private.conversation_sessions'::regclass,'kini_private.conversation_turns'::regclass);
CREATE TEMP TABLE server_nonce_policies ON COMMIT DROP AS
 SELECT p.polrelid::regclass relation,p.polname,p.polpermissive,p.polcmd,
  (SELECT string_agg(CASE WHEN r=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r)) END,',' ORDER BY r) FROM unnest(p.polroles) r) roles,
  pg_get_expr(p.polqual,p.polrelid) qual,pg_get_expr(p.polwithcheck,p.polrelid) check_expr
 FROM pg_policy p WHERE p.polrelid IN ('kini_private.recommendations'::regclass,
 'kini_private.operation_logs'::regclass,'kini_private.conversation_sessions'::regclass,'kini_private.conversation_turns'::regclass);
DO $suspend$ DECLARE r record; BEGIN
 FOR r IN SELECT * FROM server_nonce_triggers LOOP EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I',r.relation,r.tgname); END LOOP;
 FOR r IN SELECT * FROM server_nonce_policies LOOP EXECUTE format('DROP POLICY %I ON %s',r.polname,r.relation); END LOOP;
END $suspend$;
ALTER TABLE kini_private.recommendations ALTER COLUMN request_key DROP DEFAULT;
ALTER TABLE kini_private.operation_logs ALTER COLUMN correlation_id DROP DEFAULT;
ALTER TABLE kini_private.recommendations ALTER COLUMN request_key TYPE text COLLATE "C" USING kini_private.server_nonce_key(request_key::text);
ALTER TABLE kini_private.conversation_sessions ALTER COLUMN request_key TYPE text COLLATE "C" USING kini_private.server_nonce_key(request_key::text);
ALTER TABLE kini_private.conversation_turns ALTER COLUMN request_key TYPE text COLLATE "C" USING kini_private.server_nonce_key(request_key::text);
ALTER TABLE kini_private.operation_logs ALTER COLUMN correlation_id TYPE text COLLATE "C" USING kini_private.server_nonce_key(correlation_id::text);
ALTER TABLE kini_private.recommendations ALTER COLUMN request_key SET DEFAULT kini_private.private_nonce_storage(gen_random_uuid());
ALTER TABLE kini_private.operation_logs ALTER COLUMN correlation_id SET DEFAULT kini_private.private_nonce_storage(gen_random_uuid());
-- The 16-byte base64url encoding has four zero padding bits in its final char.
-- Inline canonical checks avoid granting codec EXECUTE to the retention worker
-- when a proposal DELETE performs confirmed_turn_id ON DELETE SET NULL.
ALTER TABLE kini_private.recommendations ADD CONSTRAINT recommendations_nonce_format CHECK(request_key ~ '^N[A-Za-z0-9_-]{21}[AQgw]$');
ALTER TABLE kini_private.conversation_sessions ADD CONSTRAINT conversation_sessions_nonce_format CHECK(request_key ~ '^N[A-Za-z0-9_-]{21}[AQgw]$');
ALTER TABLE kini_private.conversation_turns ADD CONSTRAINT conversation_turns_nonce_format CHECK(request_key ~ '^N[A-Za-z0-9_-]{21}[AQgw]$');
ALTER TABLE kini_private.operation_logs ADD CONSTRAINT operation_logs_nonce_format CHECK(correlation_id IS NULL OR correlation_id ~ '^N[A-Za-z0-9_-]{21}[AQgw]$');

UPDATE kini_private.meals n SET save_request_key=x.v->>'save_request_key'
 FROM (SELECT row_data b,pg_temp.server_nonce_expected(table_name,row_data) v FROM server_nonce_business_before WHERE table_name='meals') x
 WHERE n.id::text=x.b->>'id' AND to_jsonb(n) IS DISTINCT FROM x.v;
UPDATE kini_private.accounts n SET settings=x.v->'settings'
 FROM (SELECT row_data b,pg_temp.server_nonce_expected(table_name,row_data) v FROM server_nonce_business_before WHERE table_name='accounts') x
 WHERE n.id::text=x.b->>'id' AND to_jsonb(n) IS DISTINCT FROM x.v;
UPDATE kini_private.cooking_sessions n SET review=x.v->'review'
 FROM (SELECT row_data b,pg_temp.server_nonce_expected(table_name,row_data) v FROM server_nonce_business_before WHERE table_name='cooking_sessions') x
 WHERE n.id::text=x.b->>'id' AND to_jsonb(n) IS DISTINCT FROM x.v;
UPDATE kini_private.operation_logs n SET details=x.v->'details',dedupe_key=x.v->>'dedupe_key'
 FROM (SELECT row_data b,pg_temp.server_nonce_expected(table_name,row_data) v FROM server_nonce_business_before WHERE table_name='operation_logs') x
 WHERE n.id::text=x.b->>'id' AND to_jsonb(n) IS DISTINCT FROM x.v;

-- Exactly two UUID line-key casts change; frozen plan/hash checks stay verbatim.
DO $patch$ DECLARE src text; old text; count_anchor integer; BEGIN
 SELECT pg_get_functiondef('kini_private.compact_cooking_review_valid(jsonb,text[],text)'::regprocedure) INTO src;
 old:='(e.value#>>''{}'')::uuid';
 count_anchor:=(length(src)-length(replace(src,old,'')))/length(old);
 IF count_anchor<>1 OR (length(src)-length(replace(src,'(value#>>''{}'')::uuid','')))/length('(value#>>''{}'')::uuid')<>1
 THEN RAISE EXCEPTION 'unreviewed_line_nonce_validator'; END IF;
 src:=replace(src,old,'kini_private.private_nonce_uuid(e.value#>>''{}'')');
 src:=replace(src,'(value#>>''{}'')::uuid','kini_private.private_nonce_uuid(value#>>''{}'')');
 EXECUTE src;
END $patch$;
DO $restore$ DECLARE r record; cmd text; BEGIN
 FOR r IN SELECT * FROM server_nonce_policies LOOP
  cmd:=format('CREATE POLICY %I ON %s AS %s FOR %s TO %s',r.polname,r.relation,
    CASE WHEN r.polpermissive THEN 'PERMISSIVE' ELSE 'RESTRICTIVE' END,
    CASE r.polcmd WHEN '*' THEN 'ALL' WHEN 'r' THEN 'SELECT' WHEN 'a' THEN 'INSERT' WHEN 'w' THEN 'UPDATE' WHEN 'd' THEN 'DELETE' END,r.roles);
  IF r.qual IS NOT NULL THEN cmd:=cmd||' USING ('||r.qual||')'; END IF;
  IF r.check_expr IS NOT NULL THEN cmd:=cmd||' WITH CHECK ('||r.check_expr||')'; END IF;
  EXECUTE cmd;
 END LOOP;
 FOR r IN SELECT * FROM server_nonce_triggers LOOP
  EXECUTE format('ALTER TABLE %s %s TRIGGER %I',r.relation,
   CASE r.tgenabled WHEN 'O' THEN 'ENABLE' WHEN 'D' THEN 'DISABLE' WHEN 'R' THEN 'ENABLE REPLICA' WHEN 'A' THEN 'ENABLE ALWAYS' END,r.tgname);
 END LOOP;
END $restore$;
DO $verify$ DECLARE t text; r record; mismatch boolean; BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','fridges','inventory_items','inventory_events','meals','recommendations',
  'cooking_sessions','external_meals','external_meal_members','operation_logs','ai_preference_analysis'] LOOP
  EXECUTE format('SELECT EXISTS((SELECT pg_temp.server_nonce_expected(table_name,row_data) FROM server_nonce_business_before WHERE table_name=%L EXCEPT ALL SELECT to_jsonb(n) FROM kini_private.%I n) UNION ALL (SELECT to_jsonb(n) FROM kini_private.%I n EXCEPT ALL SELECT pg_temp.server_nonce_expected(table_name,row_data) FROM server_nonce_business_before WHERE table_name=%L))',t,t,t,t) INTO mismatch;
  IF mismatch THEN RAISE EXCEPTION 'server_nonce_business_preservation_%',t; END IF;
 END LOOP;
 FOREACH t IN ARRAY ARRAY['conversation_sessions','conversation_turns','conversation_messages'] LOOP
  EXECUTE format('SELECT EXISTS(SELECT 1 FROM (SELECT * FROM server_nonce_voice_before WHERE table_name=%L) b FULL JOIN kini_private.%I n ON n.id::text=b.id AND n.account_id::text=b.account_id WHERE b.id IS NULL OR n.id IS NULL OR b.content_hash<>md5((to_jsonb(n)-%L)::text) %s)',t,t,
   CASE WHEN t='conversation_messages' THEN '__no_such_column__' ELSE 'request_key' END,
   CASE WHEN t='conversation_messages' THEN '' ELSE 'OR n.request_key<>kini_private.server_nonce_key(b.request_key)' END) INTO mismatch;
  IF mismatch THEN RAISE EXCEPTION 'server_nonce_conversation_preservation_%',t; END IF;
 END LOOP;
 FOR r IN SELECT * FROM server_nonce_sequence_before LOOP
  EXECUTE format('SELECT last_value<>$1 OR is_called<>$2 FROM %s',r.name) INTO mismatch USING r.last_value,r.is_called;
  IF mismatch THEN RAISE EXCEPTION 'unrelated_sequence_changed'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM server_nonce_function_before b JOIN pg_proc p ON p.oid=b.oid WHERE b.digest<>md5(pg_get_functiondef(p.oid)))
 OR EXISTS(SELECT 1 FROM server_nonce_views_before b WHERE b.definition<>pg_get_viewdef(b.oid,true))
 OR EXISTS(SELECT 1 FROM server_nonce_rls_before b JOIN pg_class c ON c.oid=b.oid WHERE (b.relrowsecurity,b.relforcerowsecurity) IS DISTINCT FROM (c.relrowsecurity,c.relforcerowsecurity))
 THEN RAISE EXCEPTION 'unrelated_contract_changed'; END IF;
 IF EXISTS(SELECT 1 FROM kini_private.cooking_sessions WHERE NOT kini_private.compact_cooking_review_valid(review,ARRAY(SELECT x->>'id' FROM jsonb_array_elements(ingredients) x),account_id::text))
 THEN RAISE EXCEPTION 'cooking_nonce_validator_rejected'; END IF;
 IF EXISTS(SELECT 1 FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace WHERE n.nspname='kini_private' AND NOT c.convalidated)
 THEN RAISE EXCEPTION 'unvalidated_private_constraint'; END IF;
END $verify$;
