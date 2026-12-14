-- Server nonce phase extension. UUID wire RPC/capture/hash inputs are preserved.
-- Caller owns the transaction and encrypted non-conversation backup. Default blocked.
DO $gate$ BEGIN
 IF current_user<>'postgres' OR current_setting('kini.inventory_nonce_reviewed',true) IS DISTINCT FROM 'true'
 OR current_setting('kini.server_nonce_backup_verified',true) IS DISTINCT FROM 'true'
 THEN RAISE EXCEPTION 'inventory_nonce_review_and_backup_required'; END IF;
 IF (SELECT atttypid FROM pg_attribute WHERE attrelid='kini_private.inventory_events'::regclass AND attname='request_key') IS DISTINCT FROM 'uuid'::regtype
 OR to_regprocedure('kini_private.server_nonce_key(text)') IS NULL
 THEN RAISE EXCEPTION 'expected_uuid_inventory_after_server_nonce_phase'; END IF;
 IF (SELECT count(*) FROM pg_proc WHERE pronamespace='kini_private'::regnamespace AND proname='apply_inventory_event')<>3
 OR to_regprocedure('kini_private.apply_inventory_event(text,uuid,text,text,text,text,jsonb)') IS NULL
 OR to_regprocedure('kini_private.apply_inventory_event(text,uuid,text,text,text,uuid,jsonb)') IS NULL
 OR to_regprocedure('kini_private.apply_inventory_event(uuid,uuid,text,text,text,uuid,jsonb)') IS NULL
 THEN RAISE EXCEPTION 'unreviewed_inventory_rpc_overload_set'; END IF;
END $gate$;
SET LOCAL lock_timeout='5s';
SET LOCAL search_path=pg_catalog,kini_private;
LOCK TABLE kini_private.accounts,kini_private.members,kini_private.fridges,kini_private.inventory_items,
 kini_private.inventory_events,kini_private.meals,kini_private.recommendations,kini_private.cooking_sessions,
 kini_private.external_meals,kini_private.external_meal_members,kini_private.operation_logs,
 kini_private.ai_preference_analysis,kini_private.conversation_sessions,kini_private.conversation_turns,
 kini_private.conversation_messages IN ACCESS EXCLUSIVE MODE;

-- These pure helpers read no business tables. No wire payload/hash is reconstructed.
CREATE FUNCTION kini_private.inventory_nonce_key(value text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT SECURITY DEFINER SET search_path=pg_catalog
AS $$SELECT kini_private.server_nonce_key(value)$$;
CREATE FUNCTION kini_private.inventory_nonce_items(value jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $items$
DECLARE line jsonb; k text; result jsonb:='[]'; BEGIN
 IF jsonb_typeof(value)<>'array' THEN RAISE EXCEPTION 'inventory_items_must_be_array'; END IF;
 FOR line IN SELECT x FROM jsonb_array_elements(value) x LOOP
  FOREACH k IN ARRAY ARRAY['id','original_item_id','capture_id','request_key'] LOOP
   IF jsonb_typeof(line->k)='string' THEN line:=jsonb_set(line,ARRAY[k],to_jsonb(kini_private.inventory_nonce_key(line->>k))); END IF;
  END LOOP;
  result:=result||jsonb_build_array(line);
 END LOOP;
 RETURN result;
END $items$;
CREATE FUNCTION kini_private.inventory_nonce_details(value jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $details$
DECLARE k text; BEGIN
 -- Explicit owned metadata only. Source payloads, plans and original migration IDs stay raw.
 FOREACH k IN ARRAY ARRAY['capture_id','request_key','client_event_id','correlation_id'] LOOP
  IF jsonb_typeof(value->k)='string' THEN value:=jsonb_set(value,ARRAY[k],to_jsonb(kini_private.inventory_nonce_key(value->>k))); END IF;
 END LOOP;
 RETURN value;
END $details$;
CREATE FUNCTION kini_private.inventory_nonce_wire(value text) RETURNS text
LANGUAGE plpgsql IMMUTABLE STRICT SECURITY DEFINER SET search_path=pg_catalog AS $wire$
BEGIN
 IF value ~ '^N[A-Za-z0-9_-]{22}$' THEN RETURN kini_private.private_nonce_uuid(value)::text; END IF;
 RETURN value;
END $wire$;
REVOKE ALL ON FUNCTION kini_private.inventory_nonce_key(text),kini_private.inventory_nonce_items(jsonb),
 kini_private.inventory_nonce_details(jsonb),kini_private.inventory_nonce_wire(text)
 FROM PUBLIC,anon,authenticated,service_role,kini_app,kini_voice_retention;
DO $writer_helpers$ DECLARE r text; BEGIN
 FOREACH r IN ARRAY ARRAY['kini_app','kini_voice_runtime','service_role'] LOOP
  IF to_regrole(r) IS NOT NULL AND has_function_privilege(r,'kini_private.apply_inventory_event(text,uuid,text,text,text,text,jsonb)','EXECUTE') THEN
   EXECUTE format('GRANT EXECUTE ON FUNCTION kini_private.inventory_nonce_key(text),kini_private.inventory_nonce_items(jsonb),kini_private.inventory_nonce_details(jsonb),kini_private.inventory_nonce_wire(text) TO %I',r);
  END IF;
 END LOOP;
END $writer_helpers$;
-- Do not guess the PC's login. Inherited existing grants work automatically;
-- an unreviewed direct writer causes a metadata-only, rollback-safe refusal.
DO $known_writers$ DECLARE blocked text; BEGIN
 WITH candidates AS (
  SELECT oid FROM pg_roles WHERE has_function_privilege(oid,'kini_private.apply_inventory_event(text,uuid,text,text,text,text,jsonb)','EXECUTE')
  UNION
  SELECT a.grantee FROM pg_class c CROSS JOIN LATERAL aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a
   WHERE c.oid IN ('kini_private.fridges'::regclass,'kini_private.inventory_events'::regclass,'kini_private.operation_logs'::regclass)
    AND a.privilege_type IN ('INSERT','UPDATE')
  UNION
  SELECT x.grantee FROM pg_attribute a CROSS JOIN LATERAL aclexplode(a.attacl) x
   WHERE a.attrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_events'::regclass,'kini_private.operation_logs'::regclass)
    AND NOT a.attisdropped AND x.privilege_type IN ('INSERT','UPDATE'))
 SELECT string_agg(CASE WHEN c.oid=0 THEN 'PUBLIC' ELSE quote_ident(r.rolname) END,',' ORDER BY c.oid) INTO blocked
 FROM candidates c LEFT JOIN pg_roles r ON r.oid=c.oid
 WHERE c.oid=0 OR NOT has_function_privilege(c.oid,'kini_private.inventory_nonce_key(text)','EXECUTE');
 IF blocked IS NOT NULL THEN RAISE EXCEPTION 'unreviewed_existing_nonce_writer_roles:%',blocked; END IF;
END $known_writers$;

CREATE FUNCTION pg_temp.inventory_nonce_expected(t text,v jsonb) RETURNS jsonb LANGUAGE plpgsql SET search_path=pg_catalog AS $expected$
BEGIN
 IF t='inventory_events' THEN
  RETURN jsonb_set(jsonb_set(v,'{request_key}',to_jsonb(kini_private.inventory_nonce_key(v->>'request_key'))),'{items}',kini_private.inventory_nonce_items(v->'items'));
 ELSIF t='fridges' AND v#>>'{latest_photo,capture_id}' IS NOT NULL THEN
  RETURN jsonb_set(v,'{latest_photo,capture_id}',to_jsonb(kini_private.inventory_nonce_key(v#>>'{latest_photo,capture_id}')));
 ELSIF t='operation_logs' THEN
  v:=jsonb_set(v,'{details}',kini_private.inventory_nonce_details(v->'details'));
  IF v->>'event_name'='inventory_confirmation' AND v->>'dedupe_key' IS NOT NULL THEN v:=jsonb_set(v,'{dedupe_key}',to_jsonb(kini_private.inventory_nonce_key(v->>'dedupe_key'))); END IF;
 END IF;
 RETURN v;
END $expected$;
CREATE TEMP TABLE inventory_nonce_before(t text,v jsonb) ON COMMIT DROP;
CREATE TEMP TABLE inventory_nonce_untouched(t text PRIMARY KEY,rows bigint,digest text) ON COMMIT DROP;
CREATE TEMP TABLE inventory_nonce_sequences(name regclass PRIMARY KEY,last_value bigint,is_called boolean) ON COMMIT DROP;
CREATE TEMP TABLE inventory_nonce_functions ON COMMIT DROP AS
 SELECT p.oid,md5(pg_get_functiondef(p.oid)) digest FROM pg_proc p WHERE p.pronamespace='kini_private'::regnamespace AND p.prokind='f';
CREATE TEMP TABLE inventory_nonce_function_changes(oid oid PRIMARY KEY,definition text) ON COMMIT DROP;
DO $capture$ DECLARE t text; s record; BEGIN
 FOREACH t IN ARRAY ARRAY['fridges','inventory_events','operation_logs'] LOOP
  EXECUTE format('INSERT INTO inventory_nonce_before SELECT %L,to_jsonb(x) FROM kini_private.%I x',t,t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['accounts','members','inventory_items','meals','recommendations','cooking_sessions','external_meals',
  'external_meal_members','ai_preference_analysis','conversation_sessions','conversation_turns','conversation_messages'] LOOP
  EXECUTE format('INSERT INTO inventory_nonce_untouched SELECT %L,count(*),md5(coalesce(string_agg(md5(to_jsonb(x)::text),'''' ORDER BY md5(to_jsonb(x)::text)),'''')) FROM kini_private.%I x',t,t);
 END LOOP;
 FOR s IN SELECT c.oid::regclass name FROM pg_class c WHERE c.relnamespace='kini_private'::regnamespace AND c.relkind='S' LOOP
  EXECUTE format('INSERT INTO inventory_nonce_sequences SELECT %L::regclass,last_value,is_called FROM %s',s.name::text,s.name);
 END LOOP;
END $capture$;
CREATE TEMP TABLE inventory_nonce_triggers ON COMMIT DROP AS SELECT tgrelid::regclass relation,tgname,tgenabled FROM pg_trigger
 WHERE NOT tgisinternal AND tgrelid IN ('kini_private.inventory_events'::regclass,'kini_private.fridges'::regclass,'kini_private.operation_logs'::regclass);
CREATE TEMP TABLE inventory_nonce_policies ON COMMIT DROP AS SELECT polname,polpermissive,polcmd,
 (SELECT string_agg(CASE WHEN r=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(r)) END,',' ORDER BY r) FROM unnest(polroles) r) roles,
 pg_get_expr(polqual,polrelid) qual,pg_get_expr(polwithcheck,polrelid) check_expr FROM pg_policy WHERE polrelid='kini_private.inventory_events'::regclass;
DO $suspend$ DECLARE r record; BEGIN
 FOR r IN SELECT * FROM inventory_nonce_triggers LOOP EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I',r.relation,r.tgname); END LOOP;
 FOR r IN SELECT * FROM inventory_nonce_policies LOOP EXECUTE format('DROP POLICY %I ON kini_private.inventory_events',r.polname); END LOOP;
END $suspend$;
ALTER TABLE kini_private.inventory_events ALTER COLUMN request_key DROP DEFAULT;
ALTER TABLE kini_private.inventory_events ALTER COLUMN request_key TYPE text COLLATE "C" USING kini_private.inventory_nonce_key(request_key::text);
ALTER TABLE kini_private.inventory_events ALTER COLUMN request_key SET DEFAULT kini_private.inventory_nonce_key(gen_random_uuid()::text);
ALTER TABLE kini_private.inventory_events ADD CONSTRAINT inventory_request_nonce_format CHECK(request_key ~ '^N[A-Za-z0-9_-]{22}$' AND kini_private.inventory_nonce_key(request_key)=request_key);
UPDATE kini_private.inventory_events n SET items=kini_private.inventory_nonce_items(n.items);
UPDATE kini_private.fridges n SET latest_photo=pg_temp.inventory_nonce_expected('fridges',to_jsonb(n))->'latest_photo'
 WHERE n.latest_photo IS NOT NULL;
UPDATE kini_private.operation_logs n SET details=x.v->'details',dedupe_key=x.v->>'dedupe_key'
 FROM (SELECT v b,pg_temp.inventory_nonce_expected(t,v) v FROM inventory_nonce_before WHERE t='operation_logs') x
 WHERE n.id::text=x.b->>'id' AND to_jsonb(n) IS DISTINCT FROM x.v;

DO $rpc$ DECLARE f record; src text; anchor text; matches integer; BEGIN
 FOR f IN SELECT p.oid,p.pronargs FROM pg_proc p WHERE p.pronamespace='kini_private'::regnamespace AND p.proname='apply_inventory_event' LOOP
  src:=pg_get_functiondef(f.oid);
  anchor:='request_key=p_request';matches:=(length(src)-length(replace(src,anchor,'')))/length(anchor);
  IF matches<>1 THEN RAISE EXCEPTION 'inventory_rpc_prior_anchor_drift'; END IF;
  src:=replace(src,anchor,'request_key=kini_private.inventory_nonce_key(p_request::text)');
  IF position('VALUES(p_account,p_request,p_hash' IN src)>0 THEN
   IF (length(src)-length(replace(src,'VALUES(p_account,p_request,p_hash','')))/length('VALUES(p_account,p_request,p_hash')<>1
   THEN RAISE EXCEPTION 'inventory_rpc_insert_anchor_drift'; END IF;
   src:=replace(src,'VALUES(p_account,p_request,p_hash','VALUES(p_account,kini_private.inventory_nonce_key(p_request::text),p_hash');
  ELSIF position('RETURN kini_private.apply_inventory_event(p_account,p_request' IN src)=0 THEN
   RAISE EXCEPTION 'inventory_rpc_insert_anchor_drift';
  END IF;
  EXECUTE src;
  INSERT INTO inventory_nonce_function_changes VALUES(f.oid,src);
 END LOOP;
 SELECT pg_get_functiondef('kini_private.validate_private_row()'::regprocedure) INTO src;
 matches:=0;
 FOREACH anchor IN ARRAY ARRAY['   PERFORM (v->>''id'')::uuid;'||chr(10)||'   PERFORM assert_json(NOT ((v->>''id'')=ANY(line_ids))',
  '   PERFORM (v->>''id'')::uuid;'||chr(13)||chr(10)||'   PERFORM assert_json(NOT ((v->>''id'')=ANY(line_ids))'] LOOP
  IF position(anchor IN src)>0 THEN
   matches:=matches+1;src:=replace(src,anchor,replace(anchor,'(v->>''id'')::uuid','kini_private.inventory_nonce_wire(v->>''id'')::uuid'));
  END IF;
 END LOOP;
 IF matches<>1 THEN RAISE EXCEPTION 'inventory_line_validator_anchor_drift'; END IF;
 EXECUTE src;
 INSERT INTO inventory_nonce_function_changes VALUES('kini_private.validate_private_row()'::regprocedure,src);
END $rpc$;
CREATE FUNCTION kini_private.normalize_inventory_nonce_row() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $normalize$
BEGIN
 IF TG_RELID='kini_private.inventory_events'::regclass THEN
  NEW.request_key:=kini_private.inventory_nonce_key(NEW.request_key);NEW.items:=kini_private.inventory_nonce_items(NEW.items);
 ELSIF TG_RELID='kini_private.fridges'::regclass THEN
  IF NEW.latest_photo->>'capture_id' IS NOT NULL THEN NEW.latest_photo:=jsonb_set(NEW.latest_photo,'{capture_id}',to_jsonb(kini_private.inventory_nonce_key(NEW.latest_photo->>'capture_id'))); END IF;
 ELSIF TG_RELID='kini_private.operation_logs'::regclass THEN
  NEW.details:=kini_private.inventory_nonce_details(NEW.details);
  IF NEW.event_name='inventory_confirmation' THEN NEW.dedupe_key:=kini_private.inventory_nonce_key(NEW.dedupe_key); END IF;
 ELSE RAISE EXCEPTION 'inventory_nonce_trigger_relation_mismatch'; END IF;
 RETURN NEW;
END $normalize$;
REVOKE ALL ON FUNCTION kini_private.normalize_inventory_nonce_row() FROM PUBLIC,anon,authenticated,service_role,kini_voice_retention;
GRANT EXECUTE ON FUNCTION kini_private.normalize_inventory_nonce_row() TO kini_app;
CREATE TRIGGER "00_inventory_nonce" BEFORE INSERT OR UPDATE ON kini_private.inventory_events FOR EACH ROW EXECUTE FUNCTION kini_private.normalize_inventory_nonce_row();
CREATE TRIGGER "00_fridge_capture_nonce" BEFORE INSERT OR UPDATE OF latest_photo ON kini_private.fridges FOR EACH ROW EXECUTE FUNCTION kini_private.normalize_inventory_nonce_row();
CREATE TRIGGER "00_inventory_log_nonce" BEFORE INSERT OR UPDATE OF details,dedupe_key ON kini_private.operation_logs FOR EACH ROW EXECUTE FUNCTION kini_private.normalize_inventory_nonce_row();
DO $restore$ DECLARE r record; cmd text; BEGIN
 FOR r IN SELECT * FROM inventory_nonce_policies LOOP
  cmd:=format('CREATE POLICY %I ON kini_private.inventory_events AS %s FOR %s TO %s',r.polname,
   CASE WHEN r.polpermissive THEN 'PERMISSIVE' ELSE 'RESTRICTIVE' END,
   CASE r.polcmd WHEN '*' THEN 'ALL' WHEN 'r' THEN 'SELECT' WHEN 'a' THEN 'INSERT' WHEN 'w' THEN 'UPDATE' WHEN 'd' THEN 'DELETE' END,r.roles);
  IF r.qual IS NOT NULL THEN cmd:=cmd||' USING ('||r.qual||')'; END IF;
  IF r.check_expr IS NOT NULL THEN cmd:=cmd||' WITH CHECK ('||r.check_expr||')'; END IF;EXECUTE cmd;
 END LOOP;
 FOR r IN SELECT * FROM inventory_nonce_triggers LOOP
  EXECUTE format('ALTER TABLE %s %s TRIGGER %I',r.relation,
   CASE r.tgenabled WHEN 'O' THEN 'ENABLE' WHEN 'D' THEN 'DISABLE' WHEN 'R' THEN 'ENABLE REPLICA' WHEN 'A' THEN 'ENABLE ALWAYS' END,r.tgname);
 END LOOP;
END $restore$;
DO $verify$ DECLARE t text; r record; mismatch boolean; n bigint; h text; BEGIN
 FOREACH t IN ARRAY ARRAY['fridges','inventory_events','operation_logs'] LOOP
  EXECUTE format('SELECT EXISTS((SELECT pg_temp.inventory_nonce_expected(t,v) FROM inventory_nonce_before WHERE t=%L EXCEPT ALL SELECT to_jsonb(n) FROM kini_private.%I n) UNION ALL (SELECT to_jsonb(n) FROM kini_private.%I n EXCEPT ALL SELECT pg_temp.inventory_nonce_expected(t,v) FROM inventory_nonce_before WHERE t=%L))',t,t,t,t) INTO mismatch;
  IF mismatch THEN RAISE EXCEPTION 'inventory_nonce_facts_changed_%',t; END IF;
 END LOOP;
 FOR r IN SELECT * FROM inventory_nonce_untouched LOOP
  EXECUTE format('SELECT count(*),md5(coalesce(string_agg(md5(to_jsonb(x)::text),'''' ORDER BY md5(to_jsonb(x)::text)),'''')) FROM kini_private.%I x',r.t) INTO n,h;
  IF (n,h) IS DISTINCT FROM (r.rows,r.digest) THEN RAISE EXCEPTION 'inventory_nonce_unrelated_facts_changed_%',r.t; END IF;
 END LOOP;
 FOR r IN SELECT * FROM inventory_nonce_sequences LOOP
  EXECUTE format('SELECT last_value<>$1 OR is_called<>$2 FROM %s',r.name) INTO mismatch USING r.last_value,r.is_called;
  IF mismatch THEN RAISE EXCEPTION 'inventory_nonce_sequence_changed'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM inventory_nonce_functions b JOIN pg_proc p ON p.oid=b.oid WHERE p.proname NOT IN ('apply_inventory_event','validate_private_row') AND b.digest<>md5(pg_get_functiondef(p.oid)))
 OR EXISTS(SELECT 1 FROM inventory_nonce_function_changes f WHERE f.definition<>pg_get_functiondef(f.oid))
 THEN RAISE EXCEPTION 'inventory_nonce_unrelated_function_changed'; END IF;
END $verify$;
