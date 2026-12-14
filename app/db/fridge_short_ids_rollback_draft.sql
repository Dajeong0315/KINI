-- DRAFT, local proof only. Same connection and protected original backup required.
-- Fails closed after any relevant row/schema write; never rewinds sequences.
SET LOCAL search_path=pg_catalog,kini_private,public,sources;
LOCK TABLE kini_private.fridges,kini_private.inventory_items,kini_private.inventory_events IN ACCESS EXCLUSIVE MODE;
DO $gate$ BEGIN
 IF current_user<>'postgres' OR (SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=current_database()) IS DISTINCT FROM 'codex-owned:fridge-id-draft' THEN RAISE EXCEPTION 'fridge_draft_disposable_database_required'; END IF;
 IF to_regclass('pg_temp.fridge_cutover_state') IS NULL OR to_regclass('pg_temp.fridge_cutover_after') IS NULL THEN RAISE EXCEPTION 'original_fridge_proof_session_required'; END IF;
END $gate$;
CREATE TEMP TABLE fridge_rollback_receipt AS
WITH row_sources AS (
 SELECT 'fridges' AS name,to_jsonb(f) AS body FROM kini_private.fridges f
 UNION ALL SELECT 'inventory_items',to_jsonb(i) FROM kini_private.inventory_items i
 UNION ALL SELECT 'inventory_events',to_jsonb(e) FROM kini_private.inventory_events e
), summaries AS (
 SELECT name,jsonb_build_object('rows',count(*),'hash',md5(string_agg(md5(body::text),'' ORDER BY md5(body::text)))) AS value
 FROM row_sources GROUP BY name
), metadata AS (
 SELECT jsonb_build_object(
 'relations',(SELECT jsonb_agg(jsonb_build_object('name',oid::regclass::text,'owner',relowner::regrole::text,'acl',relacl::text,'rls',relrowsecurity,'force_rls',relforcerowsecurity,'options',reloptions) ORDER BY oid) FROM pg_class WHERE oid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass)),
 'policies',(SELECT jsonb_agg(jsonb_build_object('table',polrelid::regclass::text,'name',polname,'roles',polroles,'command',polcmd,'permissive',polpermissive,'using',pg_get_expr(polqual,polrelid),'check',pg_get_expr(polwithcheck,polrelid)) ORDER BY polrelid,polname) FROM pg_policy WHERE polrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass)),
 'columns',(SELECT jsonb_agg(jsonb_build_object('table',a.attrelid::regclass::text,'name',a.attname,'type',a.atttypid::regtype::text,'notnull',a.attnotnull,'default',pg_get_expr(d.adbin,d.adrelid),'acl',a.attacl::text) ORDER BY a.attrelid,a.attnum) FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum WHERE a.attrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass) AND a.attnum>0 AND NOT a.attisdropped),
 'constraints',(SELECT jsonb_agg(jsonb_build_object('table',conrelid::regclass::text,'name',conname,'definition',pg_get_constraintdef(oid),'valid',convalidated) ORDER BY conrelid,conname) FROM pg_constraint WHERE conrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass) OR confrelid='kini_private.fridges'::regclass),
 'functions',(SELECT jsonb_agg(jsonb_build_object('signature',p.oid::regprocedure::text,'hash',md5(pg_get_functiondef(p.oid))) ORDER BY p.oid::regprocedure::text) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='kini_private' AND p.prokind='f'),
 'triggers',(SELECT jsonb_agg(jsonb_build_object('table',tgrelid::regclass::text,'name',tgname,'enabled',tgenabled,'definition',pg_get_triggerdef(oid)) ORDER BY tgrelid,tgname) FROM pg_trigger WHERE tgrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass) AND NOT tgisinternal),
 'stock',(SELECT jsonb_build_object('definition',pg_get_viewdef(oid,true),'acl',relacl::text,'options',reloptions,'owner',relowner::regrole::text) FROM pg_class WHERE oid='kini_private.current_stock'::regclass)
 ) AS value
)
SELECT jsonb_build_object('rows',coalesce((SELECT jsonb_object_agg(name,value) FROM summaries),'{}'::jsonb),'metadata',(SELECT value FROM metadata)) AS reviewed_source;
DO $inverse$
DECLARE s record; r record;
BEGIN
 IF (SELECT reviewed_source FROM fridge_rollback_receipt) IS DISTINCT FROM (SELECT reviewed_source FROM fridge_cutover_after) THEN RAISE EXCEPTION 'fridge_changed_since_cutover'; END IF;
 SELECT * INTO STRICT s FROM fridge_cutover_state;
 EXECUTE format('ALTER TABLE kini_private.inventory_items DROP CONSTRAINT %I',s.fk_name);
 DROP VIEW kini_private.current_stock;
 DROP TRIGGER fridge_identity_guard ON kini_private.fridges;
 FOR r IN SELECT * FROM fridge_cutover_triggers LOOP EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I',r.relation,r.tgname); END LOOP;
 ALTER TABLE kini_private.fridges DROP CONSTRAINT fridges_short_id_check,DROP CONSTRAINT fridges_wire_id_key,ALTER COLUMN id DROP DEFAULT;
 UPDATE kini_private.inventory_items i SET fridge_id=f.wire_id::text FROM kini_private.fridges f WHERE i.fridge_id=f.id;
 UPDATE kini_private.fridges SET id=wire_id::text;
 ALTER TABLE kini_private.fridges ALTER COLUMN id TYPE uuid USING id::uuid;
 ALTER TABLE kini_private.inventory_items ALTER COLUMN fridge_id TYPE uuid USING fridge_id::uuid;
 IF s.id_default IS NOT NULL THEN EXECUTE 'ALTER TABLE kini_private.fridges ALTER COLUMN id SET DEFAULT '||s.id_default; END IF;
 ALTER TABLE kini_private.fridges DROP COLUMN wire_id;
 EXECUTE format('ALTER TABLE kini_private.inventory_items ADD CONSTRAINT %I %s',s.fk_name,s.fk_definition);
 FOR r IN SELECT * FROM fridge_cutover_triggers LOOP EXECUTE format('ALTER TABLE %s %s TRIGGER %I',r.relation,CASE r.tgenabled WHEN 'D' THEN 'DISABLE' WHEN 'R' THEN 'ENABLE REPLICA' WHEN 'A' THEN 'ENABLE ALWAYS' ELSE 'ENABLE' END,r.tgname); END LOOP;
END $inverse$;
DROP FUNCTION kini_private.guard_fridge_identity();
DROP FUNCTION kini_private.next_fridge_id();
DROP SEQUENCE kini_private.short_fridge_id;
SELECT pg_temp.restore_fridge_stock(false);
CREATE TEMP TABLE fridge_restored_receipt AS
WITH row_sources AS (
 SELECT 'fridges' AS name,to_jsonb(f) AS body FROM kini_private.fridges f
 UNION ALL SELECT 'inventory_items',to_jsonb(i) FROM kini_private.inventory_items i
 UNION ALL SELECT 'inventory_events',to_jsonb(e) FROM kini_private.inventory_events e
), summaries AS (
 SELECT name,jsonb_build_object('rows',count(*),'hash',md5(string_agg(md5(body::text),'' ORDER BY md5(body::text)))) AS value
 FROM row_sources GROUP BY name
), metadata AS (
 SELECT jsonb_build_object(
 'relations',(SELECT jsonb_agg(jsonb_build_object('name',oid::regclass::text,'owner',relowner::regrole::text,'acl',relacl::text,'rls',relrowsecurity,'force_rls',relforcerowsecurity,'options',reloptions) ORDER BY oid) FROM pg_class WHERE oid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass)),
 'policies',(SELECT jsonb_agg(jsonb_build_object('table',polrelid::regclass::text,'name',polname,'roles',polroles,'command',polcmd,'permissive',polpermissive,'using',pg_get_expr(polqual,polrelid),'check',pg_get_expr(polwithcheck,polrelid)) ORDER BY polrelid,polname) FROM pg_policy WHERE polrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass)),
 'columns',(SELECT jsonb_agg(jsonb_build_object('table',a.attrelid::regclass::text,'name',a.attname,'type',a.atttypid::regtype::text,'notnull',a.attnotnull,'default',pg_get_expr(d.adbin,d.adrelid),'acl',a.attacl::text) ORDER BY a.attrelid,a.attnum) FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum WHERE a.attrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass) AND a.attnum>0 AND NOT a.attisdropped),
 'constraints',(SELECT jsonb_agg(jsonb_build_object('table',conrelid::regclass::text,'name',conname,'definition',pg_get_constraintdef(oid),'valid',convalidated) ORDER BY conrelid,conname) FROM pg_constraint WHERE conrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass) OR confrelid='kini_private.fridges'::regclass),
 'functions',(SELECT jsonb_agg(jsonb_build_object('signature',p.oid::regprocedure::text,'hash',md5(pg_get_functiondef(p.oid))) ORDER BY p.oid::regprocedure::text) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='kini_private' AND p.prokind='f'),
 'triggers',(SELECT jsonb_agg(jsonb_build_object('table',tgrelid::regclass::text,'name',tgname,'enabled',tgenabled,'definition',pg_get_triggerdef(oid)) ORDER BY tgrelid,tgname) FROM pg_trigger WHERE tgrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass) AND NOT tgisinternal),
 'stock',(SELECT jsonb_build_object('definition',pg_get_viewdef(oid,true),'acl',relacl::text,'options',reloptions,'owner',relowner::regrole::text) FROM pg_class WHERE oid='kini_private.current_stock'::regclass)
 ) AS value
)
SELECT jsonb_build_object('rows',coalesce((SELECT jsonb_object_agg(name,value) FROM summaries),'{}'::jsonb),'metadata',(SELECT value FROM metadata)) AS reviewed_source;
DO $proof$ BEGIN
 IF (SELECT reviewed_source FROM fridge_restored_receipt) IS DISTINCT FROM (SELECT before_receipt FROM fridge_cutover_state) THEN RAISE EXCEPTION 'fridge_inverse_not_exact'; END IF;
END $proof$;
