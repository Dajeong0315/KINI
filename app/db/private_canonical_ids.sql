-- TBL-ID-PRIVATE-1214 / NFR-012, NFR-032. REVIEW ONLY, caller owns one transaction.
-- Dependencies in the SAME transaction: reviewed encrypted full backup + staged
-- cooking codec rows + cooking_short_line_ids.sql. Never app startup.
-- Caller locks all 15 physical private tables before its first RR business
-- snapshot or backup. Use the reviewed builder, not this fragment in isolation.
-- Set kini.private_ids_reviewed=true only after isolated review. Default fails closed.
DO $gate$ BEGIN
 IF current_user<>'postgres' OR current_setting('kini.private_ids_reviewed',true) IS DISTINCT FROM 'true'
    OR current_setting('kini.private_ids_backup_verified',true) IS DISTINCT FROM 'true'
 THEN RAISE EXCEPTION 'private_identity_review_and_full_backup_required'; END IF;
 IF to_regclass('pg_temp.private_cooking_stage') IS NULL THEN RAISE EXCEPTION 'reviewed_lossless_cooking_stage_required'; END IF;
 IF EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid='kini_private.cooking_sessions'::regclass AND attname='request_key' AND NOT attisdropped)
 THEN RAISE EXCEPTION 'private_identity_migration_already_applied'; END IF;
END $gate$;
SET LOCAL search_path=pg_catalog,kini_private;
SET LOCAL lock_timeout='5s';
LOCK TABLE kini_private.cooking_sessions,kini_private.inventory_events,kini_private.meals,
 kini_private.recommendations,kini_private.conversation_messages,kini_private.ai_preference_analysis,
 kini_private.operation_logs IN SHARE ROW EXCLUSIVE MODE;
SELECT pg_advisory_xact_lock(hashtextextended('kini:private-canonical-v1',0));
CREATE TEMP TABLE private_identity_before(table_name text,body jsonb) ON COMMIT DROP;
-- Conversation originals are never copied into a new backup, even a TEMP JSON
-- preimage. Preserve only identity and a one-way digest for the transaction.
CREATE TEMP TABLE private_voice_before(table_name text,account_id text,old_id text,content_sha256 text) ON COMMIT DROP;
CREATE TEMP TABLE private_identity_sequences(sequence_name text PRIMARY KEY,last_value bigint,is_called boolean) ON COMMIT DROP;
CREATE TEMP TABLE private_identity_rls ON COMMIT DROP AS SELECT c.oid,c.relrowsecurity,c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' AND c.relkind='r';
DO $sequence_before$ DECLARE s record; BEGIN
 FOR s IN SELECT c.oid::regclass sequence_name FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private' AND c.relkind='S' LOOP
 EXECUTE format('INSERT INTO private_identity_sequences SELECT %L,last_value,is_called FROM %s',s.sequence_name::text,s.sequence_name); END LOOP;
END $sequence_before$;
DO $capture$ DECLARE t record; BEGIN
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private' AND c.relkind='r' LOOP
 IF t.relname IN ('conversation_sessions','conversation_turns','conversation_messages') THEN
 EXECUTE format('INSERT INTO private_voice_before SELECT %L,account_id,id::text,encode(sha256(convert_to((to_jsonb(x)%s)::text,''UTF8'')),''hex'') FROM kini_private.%I x',t.relname,CASE WHEN t.relname='conversation_messages' THEN ' - ''id''' ELSE '' END,t.relname);
 ELSE
 IF t.relname NOT IN ('accounts','members','fridges','inventory_items','inventory_events','meals','recommendations','cooking_sessions','external_meals','external_meal_members','operation_logs','ai_preference_analysis') THEN RAISE EXCEPTION 'unreviewed_private_table'; END IF;
 EXECUTE format('INSERT INTO private_identity_before SELECT %L,to_jsonb(x) FROM kini_private.%I x',t.relname,t.relname);
 END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM kini_private.cooking_sessions c FULL JOIN pg_temp.private_cooking_stage s
 ON c.id::text=s.before_row->>'id'
 WHERE c.id IS NULL OR s.before_row IS NULL OR to_jsonb(c) IS DISTINCT FROM
 to_jsonb(jsonb_populate_record(NULL::kini_private.cooking_sessions,s.before_row)))
 THEN RAISE EXCEPTION 'cooking_stage_concurrent_change'; END IF;
END $capture$;
CREATE TEMP TABLE private_identity_map(kind text,account_id text,old_id text,new_id text,
 PRIMARY KEY(kind,account_id,old_id),UNIQUE(kind,new_id)) ON COMMIT DROP;
INSERT INTO private_identity_map SELECT 'CS',account_id,id::text,'CS'||lpad(row_number() OVER(ORDER BY id)::text,6,'0') FROM kini_private.cooking_sessions;
INSERT INTO private_identity_map SELECT 'CM',account_id,id::text,'CM'||lpad(row_number() OVER(ORDER BY id)::text,6,'0') FROM kini_private.conversation_messages;
INSERT INTO private_identity_map SELECT 'OL',account_id,id::text,'OL'||lpad(row_number() OVER(ORDER BY id)::text,6,'0') FROM kini_private.operation_logs;
INSERT INTO private_identity_map SELECT 'CA',account_id,old_id,'CA'||lpad(row_number() OVER(ORDER BY account_id,old_id)::text,6,'0') FROM
 (SELECT DISTINCT r.account_id,x->>'id' old_id FROM kini_private.recommendations r CROSS JOIN LATERAL jsonb_array_elements(r.candidates) x) q;
DO $map_check$ BEGIN
 IF EXISTS(SELECT 1 FROM private_identity_map WHERE old_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR length(new_id)<>8)
 THEN RAISE EXCEPTION 'unexpected_identity_shape_or_capacity'; END IF;
END $map_check$;
-- Request nonce bytes remain exactly the original UUID; storage is canonical N+22 base64url.
CREATE FUNCTION kini_private.private_nonce_storage(value uuid) RETURNS text LANGUAGE sql IMMUTABLE STRICT
 SET search_path=pg_catalog AS $$SELECT 'N'||translate(rtrim(encode(uuid_send(value),'base64'),'='),'+/','-_')$$;
CREATE FUNCTION kini_private.private_nonce_uuid(value text) RETURNS uuid LANGUAGE plpgsql IMMUTABLE STRICT
 SET search_path=pg_catalog,kini_private AS $nonce$
DECLARE result uuid;
BEGIN
 IF value !~ '^N[A-Za-z0-9_-]{22}$' THEN RAISE EXCEPTION 'invalid_nonce_storage'; END IF;
 result:=encode(decode(translate(substring(value,2),'-_','+/')||'==','base64'),'hex')::uuid;
 IF kini_private.private_nonce_storage(result)<>value THEN RAISE EXCEPTION 'noncanonical_nonce_storage'; END IF;
 RETURN result;
END $nonce$;
CREATE FUNCTION kini_private.next_resource_id(prefix text) RETURNS text LANGUAGE plpgsql
 SET search_path=pg_catalog,kini_private AS $allocator$
DECLARE n bigint;
BEGIN
 IF prefix NOT IN ('CS','CM','CA','OL') THEN RAISE EXCEPTION 'unsupported_resource_prefix'; END IF;
 n:=nextval(('kini_private.short_'||lower(prefix)||'_id')::regclass);
 IF n>999999 THEN RAISE EXCEPTION 'resource_id_capacity_exhausted'; END IF;
 RETURN prefix||lpad(n::text,6,'0');
END $allocator$;
CREATE SEQUENCE kini_private.short_cs_id; CREATE SEQUENCE kini_private.short_cm_id;
CREATE SEQUENCE kini_private.short_ca_id; CREATE SEQUENCE kini_private.short_ol_id;
DO $sequence$ DECLARE p text; n bigint; BEGIN
 FOREACH p IN ARRAY ARRAY['CS','CM','CA','OL'] LOOP
 SELECT count(*) INTO n FROM private_identity_map WHERE kind=p;
 PERFORM setval(('kini_private.short_'||lower(p)||'_id')::regclass,greatest(1,n),n>0);
 END LOOP;
END $sequence$;
CREATE TEMP TABLE private_identity_fks ON COMMIT DROP AS SELECT conrelid::regclass table_name,conname,pg_get_constraintdef(oid,true) definition
 FROM pg_constraint WHERE contype='f' AND confrelid IN ('kini_private.cooking_sessions'::regclass,'kini_private.conversation_messages'::regclass,'kini_private.operation_logs'::regclass);
CREATE TEMP TABLE private_identity_triggers ON COMMIT DROP AS SELECT t.tgrelid::regclass table_name,t.tgname,t.tgenabled
 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private' AND c.relname IN ('cooking_sessions','inventory_events','meals','recommendations','conversation_messages','operation_logs','ai_preference_analysis') AND NOT t.tgisinternal;
DO $disable$ DECLARE r record; BEGIN
 FOR r IN SELECT * FROM private_identity_triggers LOOP
 IF r.tgenabled<>'O' THEN RAISE EXCEPTION 'unexpected_disabled_trigger'; END IF;
 EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I',r.table_name,r.tgname); END LOOP;
 FOR r IN SELECT * FROM private_identity_fks LOOP EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I',r.table_name,r.conname); END LOOP;
END $disable$;
ALTER TABLE kini_private.cooking_sessions ADD COLUMN request_key text;
UPDATE kini_private.cooking_sessions SET request_key=kini_private.private_nonce_storage(id);
ALTER TABLE kini_private.cooking_sessions ALTER COLUMN id DROP DEFAULT,ALTER COLUMN id TYPE text USING id::text;
ALTER TABLE kini_private.inventory_events ALTER COLUMN cooking_session_id TYPE text USING cooking_session_id::text;
ALTER TABLE kini_private.conversation_messages ALTER COLUMN id DROP DEFAULT,ALTER COLUMN id TYPE text USING id::text;
ALTER TABLE kini_private.operation_logs ALTER COLUMN id DROP DEFAULT,ALTER COLUMN id TYPE text USING id::text;
ALTER TABLE kini_private.recommendations ALTER COLUMN selected_candidate_id TYPE text USING selected_candidate_id::text;
-- No unclassified new FK can silently escape the migration's explicit type boundary.
DO $fk_boundary$ BEGIN
 IF EXISTS(SELECT 1 FROM private_identity_fks WHERE table_name::text NOT IN ('inventory_events','kini_private.inventory_events'))
 THEN RAISE EXCEPTION 'unreviewed_external_identity_fk'; END IF;
END $fk_boundary$;
UPDATE kini_private.cooking_sessions c SET id=m.new_id FROM private_identity_map m WHERE m.kind='CS' AND c.account_id=m.account_id AND c.id=m.old_id;
UPDATE kini_private.inventory_events e SET cooking_session_id=m.new_id FROM private_identity_map m WHERE m.kind='CS' AND e.account_id=m.account_id AND e.cooking_session_id=m.old_id;
UPDATE kini_private.conversation_messages c SET id=m.new_id FROM private_identity_map m WHERE m.kind='CM' AND c.account_id=m.account_id AND c.id=m.old_id;
UPDATE kini_private.operation_logs o SET id=m.new_id FROM private_identity_map m WHERE m.kind='OL' AND o.account_id=m.account_id AND o.id=m.old_id;
UPDATE kini_private.recommendations r SET candidates=(SELECT jsonb_agg(jsonb_set(x,'{id}',to_jsonb(m.new_id)) ORDER BY ord)
 FROM jsonb_array_elements(r.candidates) WITH ORDINALITY a(x,ord) JOIN private_identity_map m ON m.kind='CA' AND m.account_id=r.account_id AND m.old_id=x->>'id')
 WHERE jsonb_array_length(r.candidates)>0;
UPDATE kini_private.recommendations r SET selected_candidate_id=m.new_id FROM private_identity_map m WHERE m.kind='CA' AND m.account_id=r.account_id AND r.selected_candidate_id=m.old_id;
CREATE FUNCTION pg_temp.private_references(value jsonb,account text) RETURNS jsonb LANGUAGE plpgsql AS $refs$
DECLARE k text; v jsonb; result jsonb; prefix text; replacement text;
BEGIN
 IF jsonb_typeof(value)='array' THEN SELECT coalesce(jsonb_agg(pg_temp.private_references(x,account) ORDER BY ord),'[]'::jsonb) INTO result FROM jsonb_array_elements(value) WITH ORDINALITY a(x,ord); RETURN result; END IF;
 IF jsonb_typeof(value)<>'object' THEN RETURN value; END IF;
 result:='{}';
 FOR k,v IN SELECT * FROM jsonb_each(value) LOOP
 -- Frozen proof payloads and immutable nonce/hash/correlation strings never recurse.
 IF k IN ('plan','line_keys','source_payload','raw_payload','original_payload') THEN result:=result||jsonb_build_object(k,v); CONTINUE; END IF;
 prefix:=CASE WHEN k='cooking_session_id' THEN 'CS' WHEN k IN ('candidate_id','selected_candidate_id') THEN 'CA'
 WHEN k IN ('source_audit_id','operation_log_id') THEN 'OL'
 WHEN k='source_id' AND value->>'source_type'='conversation_message' THEN 'CM' ELSE NULL END;
 replacement:=NULL;
 IF prefix IS NOT NULL AND jsonb_typeof(v)='string' THEN SELECT new_id INTO replacement FROM private_identity_map WHERE kind=prefix AND account_id=account AND old_id=v#>>'{}'; END IF;
 result:=result||jsonb_build_object(k,CASE WHEN replacement IS NOT NULL THEN to_jsonb(replacement) ELSE pg_temp.private_references(v,account) END);
 END LOOP;
 RETURN result;
END $refs$;
UPDATE kini_private.meals SET items=pg_temp.private_references(items,account_id) WHERE items IS DISTINCT FROM pg_temp.private_references(items,account_id);
UPDATE kini_private.operation_logs SET details=pg_temp.private_references(details,account_id) WHERE details IS DISTINCT FROM pg_temp.private_references(details,account_id);
UPDATE kini_private.ai_preference_analysis SET analysis=pg_temp.private_references(analysis,account_id) WHERE analysis IS DISTINCT FROM pg_temp.private_references(analysis,account_id);
UPDATE kini_private.cooking_sessions c SET ingredients=s.ingredients,review=s.review,revision=c.revision+1,updated_at=clock_timestamp()
 FROM pg_temp.private_cooking_stage s JOIN private_identity_map m ON m.kind='CS' AND m.old_id=s.before_row->>'id'
 WHERE c.id=m.new_id AND c.account_id=m.account_id AND (c.ingredients,c.review) IS DISTINCT FROM (s.ingredients,s.review);
ALTER TABLE kini_private.cooking_sessions ALTER COLUMN request_key SET NOT NULL,
 ADD CONSTRAINT cooking_session_nonce_key UNIQUE(account_id,request_key),
 ADD CONSTRAINT cooking_session_nonce_format CHECK(kini_private.private_nonce_storage(kini_private.private_nonce_uuid(request_key))=request_key),
 ADD CONSTRAINT cooking_session_short_id CHECK(id ~ '^CS[0-9]{6}$'),ALTER COLUMN id SET DEFAULT kini_private.next_resource_id('CS');
ALTER TABLE kini_private.conversation_messages ADD CONSTRAINT conversation_message_short_id CHECK(id ~ '^CM[0-9]{6}$'),ALTER COLUMN id SET DEFAULT kini_private.next_resource_id('CM');
ALTER TABLE kini_private.operation_logs ADD CONSTRAINT operation_log_short_id CHECK(id ~ '^OL[0-9]{6}$'),ALTER COLUMN id SET DEFAULT kini_private.next_resource_id('OL');
-- Narrow validator anchors preserve the complete current function body and ACL.
DO $validators$ DECLARE src text; old text; new text; n integer; BEGIN
 src:=pg_get_functiondef('kini_private.compact_candidate_valid(jsonb,jsonb)'::regprocedure);
 old:='PERFORM (v->>''id'')::uuid;'; new:='IF coalesce(v->>''id'','''') !~ ''^CA[0-9]{6}$'' THEN RETURN false; END IF;';
 IF (length(src)-length(replace(src,old,'')))/length(old)<>1 THEN RAISE EXCEPTION 'candidate_validator_anchor_changed'; END IF; EXECUTE replace(src,old,new);
 src:=pg_get_functiondef('kini_private.validate_private_row()'::regprocedure);
 IF strpos(src,$Rguard$NEW.recipe_ref->>'id' ~ '^R[0-9]{6}$'$Rguard$)=0 THEN RAISE EXCEPTION 'canonical_R_catalog_guard_required'; END IF;
 old:='PERFORM (v->>''id'')::uuid;';
 -- Only the recommendation branch gets CA. Inventory journal line UUIDs stay untouched.
 n:=strpos(src,'ELSIF TG_TABLE_NAME=''cooking_sessions''');
 IF n=0 OR (length(substring(src,1,n))-length(replace(substring(src,1,n),old,'')))/length(old)<>1 THEN RAISE EXCEPTION 'private_candidate_guard_anchor_changed'; END IF;
 src:=replace(substring(src,1,n),old,'PERFORM assert_json(coalesce(v->>''id'','''') ~ ''^CA[0-9]{6}$'',''invalid_candidate_identity'');')||substring(src,n+1);
 old:='id=(v->>''cooking_session_id'')::uuid'; IF (length(src)-length(replace(src,old,'')))/length(old)<>1 THEN RAISE EXCEPTION 'meal_cooking_reference_anchor_changed'; END IF;
 EXECUTE replace(src,old,'id=(v->>''cooking_session_id'')');
 src:=pg_get_functiondef('kini_private.member_ai_preference_valid(jsonb)'::regprocedure);
 old:='ref->>''source_id'' ~ ''^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$''';
 IF (length(src)-length(replace(src,old,'')))/length(old)<>1 THEN RAISE EXCEPTION 'message_evidence_validator_anchor_changed'; END IF;
 EXECUTE replace(src,old,'ref->>''source_id'' ~ ''^CM[0-9]{6}$''');
END $validators$;
-- The existing UUID overload remains callable for direct legacy clients. Its
-- nonce is resolved within the same account; payload_hash/request UUID unchanged.
DO $inventory_cooking_signature$ DECLARE src text; BEGIN
 src:=pg_get_functiondef('kini_private.apply_inventory_event(text,uuid,text,text,text,uuid,jsonb)'::regprocedure);
 IF strpos(src,'p_cooking uuid')=0 THEN RAISE EXCEPTION 'inventory_cooking_signature_changed'; END IF;
 EXECUTE replace(src,'p_cooking uuid','p_cooking text');
END $inventory_cooking_signature$;
CREATE OR REPLACE FUNCTION kini_private.apply_inventory_event(p_account text,p_request uuid,p_hash text,p_type text,p_source text,p_cooking uuid,p_items jsonb)
RETURNS text LANGUAGE plpgsql SET search_path=pg_catalog,kini_private AS $legacy_event$
DECLARE canonical text; prior kini_private.inventory_events%ROWTYPE;
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended(p_account::text,81202));
 -- An already-applied exact request remains replayable even if a later privacy
 -- deletion removed the cooking row. This is the original function's early path.
 SELECT * INTO prior FROM kini_private.inventory_events WHERE account_id=p_account AND request_key=p_request;
 IF FOUND THEN
 IF prior.payload_hash<>p_hash THEN RAISE EXCEPTION 'request_key_payload_mismatch' USING ERRCODE='22023'; END IF;
 IF prior.status<>'applied' THEN RAISE EXCEPTION 'request_already_pending_or_rejected' USING ERRCODE='22023'; END IF;
 RETURN prior.id;
 END IF;
 IF p_cooking IS NOT NULL THEN
 SELECT id INTO canonical FROM kini_private.cooking_sessions WHERE account_id=p_account AND request_key='N'||translate(rtrim(encode(uuid_send(p_cooking),'base64'),'='),'+/','-_');
 IF NOT FOUND THEN RAISE EXCEPTION 'cooking_account_mismatch' USING ERRCODE='42501'; END IF;
 END IF;
 RETURN kini_private.apply_inventory_event(p_account,p_request,p_hash,p_type,p_source,canonical,p_items);
END $legacy_event$;
DO $restore$ DECLARE r record; role_name text; BEGIN
 FOR r IN SELECT * FROM private_identity_fks LOOP EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I %s',r.table_name,r.conname,r.definition); END LOOP;
 FOR r IN SELECT * FROM private_identity_triggers LOOP EXECUTE format('ALTER TABLE %s ENABLE TRIGGER %I',r.table_name,r.tgname); END LOOP;
 REVOKE ALL ON FUNCTION kini_private.private_nonce_storage(uuid),kini_private.private_nonce_uuid(text),kini_private.next_resource_id(text),kini_private.apply_inventory_event(text,uuid,text,text,text,text,jsonb) FROM PUBLIC;
 REVOKE ALL ON SEQUENCE kini_private.short_cs_id,kini_private.short_cm_id,kini_private.short_ca_id,kini_private.short_ol_id FROM PUBLIC;
 FOREACH role_name IN ARRAY ARRAY['anon','authenticated','service_role','kini_voice_retention','kini_voice_retention_worker'] LOOP
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
 EXECUTE format('REVOKE ALL ON FUNCTION kini_private.private_nonce_storage(uuid),kini_private.private_nonce_uuid(text),kini_private.next_resource_id(text),kini_private.apply_inventory_event(text,uuid,text,text,text,text,jsonb) FROM %I',role_name);
 EXECUTE format('REVOKE ALL ON SEQUENCE kini_private.short_cs_id,kini_private.short_cm_id,kini_private.short_ca_id,kini_private.short_ol_id FROM %I',role_name);
 END IF; END LOOP;
 -- Existing direct Vision callers keep exactly the old function's effective
 -- EXECUTE principals on its new text-cooking overload; do not assume app-only.
 FOR r IN SELECT a.grantee,a.is_grantable FROM pg_proc p CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
 WHERE p.oid='kini_private.apply_inventory_event(text,uuid,text,text,text,uuid,jsonb)'::regprocedure AND a.privilege_type='EXECUTE' LOOP
 role_name:=CASE WHEN r.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(r.grantee) END;
 EXECUTE 'GRANT EXECUTE ON FUNCTION kini_private.apply_inventory_event(text,uuid,text,text,text,text,jsonb) TO '||CASE WHEN r.grantee=0 THEN 'PUBLIC' ELSE quote_ident(role_name) END||CASE WHEN r.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END;
 END LOOP;
 FOREACH role_name IN ARRAY ARRAY['kini_app','kini_voice_runtime'] LOOP
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
 EXECUTE format('GRANT EXECUTE ON FUNCTION kini_private.private_nonce_storage(uuid),kini_private.private_nonce_uuid(text),kini_private.next_resource_id(text),kini_private.apply_inventory_event(text,uuid,text,text,text,text,jsonb) TO %I',role_name);
 EXECUTE format('GRANT EXECUTE ON FUNCTION kini_private.lock_cooking_catalog_reference(text) TO %I',role_name);
 EXECUTE format('GRANT USAGE ON SEQUENCE kini_private.short_cs_id,kini_private.short_cm_id,kini_private.short_ca_id,kini_private.short_ol_id TO %I',role_name);
 EXECUTE format('GRANT SELECT(request_key),INSERT(request_key) ON kini_private.cooking_sessions TO %I',role_name);
 END IF; END LOOP;
END $restore$;
CREATE FUNCTION kini_private.guard_canonical_private_identity() RETURNS trigger LANGUAGE plpgsql
 SET search_path=pg_catalog AS $immutable$
BEGIN
 IF NEW.id IS DISTINCT FROM OLD.id OR NEW.account_id IS DISTINCT FROM OLD.account_id THEN RAISE EXCEPTION 'canonical_identity_is_immutable'; END IF;
 IF TG_TABLE_NAME='cooking_sessions' AND to_jsonb(NEW)->'request_key' IS DISTINCT FROM to_jsonb(OLD)->'request_key' THEN RAISE EXCEPTION 'cooking_nonce_is_immutable'; END IF;
 RETURN NEW;
END $immutable$;
REVOKE ALL ON FUNCTION kini_private.guard_canonical_private_identity() FROM PUBLIC;
DO $trigger_acl$ DECLARE role_name text; BEGIN
 FOREACH role_name IN ARRAY ARRAY['anon','authenticated','service_role','kini_app','kini_voice_runtime','kini_voice_retention','kini_voice_retention_worker'] LOOP
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN EXECUTE format('REVOKE ALL ON FUNCTION kini_private.guard_canonical_private_identity() FROM %I',role_name); END IF;
 END LOOP;
END $trigger_acl$;
CREATE TRIGGER canonical_private_identity_guard BEFORE UPDATE ON kini_private.cooking_sessions FOR EACH ROW EXECUTE FUNCTION kini_private.guard_canonical_private_identity();
CREATE TRIGGER canonical_private_identity_guard BEFORE UPDATE ON kini_private.conversation_messages FOR EACH ROW EXECUTE FUNCTION kini_private.guard_canonical_private_identity();
CREATE TRIGGER canonical_private_identity_guard BEFORE UPDATE ON kini_private.operation_logs FOR EACH ROW EXECUTE FUNCTION kini_private.guard_canonical_private_identity();
-- Caller must run semantic/non-ID/nonce/plan/meal inventory proofs before COMMIT.
-- This fragment intentionally has no COMMIT, no production connection, no alias table.
