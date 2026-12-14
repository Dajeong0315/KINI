-- DRAFT: FR ONLY. Never execute on production; no I/E migration or wire views.
-- Caller owns BEGIN/ROLLBACK and an independently protected full backup.
-- Intentionally gated to a marked disposable database pending DBA/PC review.
SET LOCAL search_path=pg_catalog,kini_private,public,sources;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
LOCK TABLE kini_private.fridges,kini_private.inventory_items,kini_private.inventory_events IN ACCESS EXCLUSIVE MODE;
DO $gate$ BEGIN
 IF current_user<>'postgres' OR (SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=current_database()) IS DISTINCT FROM 'codex-owned:fridge-id-draft' THEN
 RAISE EXCEPTION 'fridge_draft_disposable_database_required'; END IF;
 IF to_regclass('pg_temp.fridge_cutover_state') IS NOT NULL THEN RAISE EXCEPTION 'new_rehearsal_session_required'; END IF;
END $gate$;
CREATE TEMP TABLE fridge_cutover_receipt AS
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
DO $review$
DECLARE expected jsonb; actual jsonb; r record;
BEGIN
 expected:=nullif(current_setting('kini.fridge_reviewed_source',true),'')::jsonb;
 SELECT reviewed_source INTO actual FROM fridge_cutover_receipt;
 IF expected IS NULL OR expected IS DISTINCT FROM actual THEN RAISE EXCEPTION 'fresh_fridge_review_receipt_required'; END IF;
 IF (SELECT atttypid FROM pg_attribute WHERE attrelid='kini_private.fridges'::regclass AND attname='id')<>'uuid'::regtype
 OR (SELECT atttypid FROM pg_attribute WHERE attrelid='kini_private.inventory_items'::regclass AND attname='fridge_id')<>'uuid'::regtype
 OR EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid='kini_private.fridges'::regclass AND attname='wire_id' AND NOT attisdropped)
 THEN RAISE EXCEPTION 'original_uuid_fridge_schema_required'; END IF;
 -- Exactly the reviewed two-column account+fridge FK, no guessed dependency.
 IF (SELECT count(*) FROM pg_constraint WHERE contype='f' AND confrelid='kini_private.fridges'::regclass)<>1
 OR NOT EXISTS(SELECT 1 FROM pg_constraint c WHERE c.contype='f' AND c.confrelid='kini_private.fridges'::regclass AND c.conrelid='kini_private.inventory_items'::regclass AND c.convalidated
 AND (SELECT array_agg(attname::text ORDER BY ord) FROM unnest(c.conkey) WITH ORDINALITY k(n,ord) JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.n)=ARRAY['account_id','fridge_id']
 AND (SELECT array_agg(attname::text ORDER BY ord) FROM unnest(c.confkey) WITH ORDINALITY k(n,ord) JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.n)=ARRAY['account_id','id'])
 THEN RAISE EXCEPTION 'review_fridge_fk_dependencies_required'; END IF;
 IF EXISTS(SELECT 1 FROM pg_depend d JOIN pg_rewrite w ON w.oid=d.objid WHERE d.refobjid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.current_stock'::regclass) AND w.ev_class NOT IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass,'kini_private.current_stock'::regclass))
 THEN RAISE EXCEPTION 'unexpected_fridge_view_dependency'; END IF;
 IF (SELECT relowner FROM pg_class WHERE oid='kini_private.current_stock'::regclass)<>(SELECT oid FROM pg_roles WHERE rolname=current_user) THEN RAISE EXCEPTION 'review_stock_view_owner_required'; END IF;
 IF (SELECT count(*) FROM kini_private.fridges)>999999 THEN RAISE EXCEPTION 'fridge_id_capacity_exceeded'; END IF;
END $review$;
-- Session-local proof state, not a service table or replacement source of truth.
CREATE TEMP TABLE fridge_cutover_state AS SELECT
 (SELECT reviewed_source FROM fridge_cutover_receipt) AS before_receipt,
 (SELECT coalesce(jsonb_agg(to_jsonb(f) ORDER BY id),'[]') FROM kini_private.fridges f) AS original_fridges,
 pg_get_viewdef('kini_private.current_stock'::regclass,true) AS view_definition,
 (SELECT relacl FROM pg_class WHERE oid='kini_private.current_stock'::regclass) AS view_acl,
 (SELECT reloptions FROM pg_class WHERE oid='kini_private.current_stock'::regclass) AS view_options,
 obj_description('kini_private.current_stock'::regclass,'pg_class') AS view_comment,
 (SELECT jsonb_agg(jsonb_build_object('name',attname,'acl',attacl::text,'comment',col_description(attrelid,attnum))) FROM pg_attribute WHERE attrelid='kini_private.current_stock'::regclass AND attnum>0 AND NOT attisdropped) AS view_columns,
 (SELECT conname FROM pg_constraint WHERE contype='f' AND confrelid='kini_private.fridges'::regclass) AS fk_name,
 (SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE contype='f' AND confrelid='kini_private.fridges'::regclass) AS fk_definition,
 (SELECT pg_get_expr(adbin,adrelid) FROM pg_attrdef d JOIN pg_attribute a ON a.attrelid=d.adrelid AND a.attnum=d.adnum WHERE a.attrelid='kini_private.fridges'::regclass AND a.attname='id') AS id_default;
CREATE TEMP TABLE fridge_cutover_triggers AS SELECT tgrelid::regclass::text AS relation,tgname,tgenabled FROM pg_trigger WHERE tgrelid IN ('kini_private.fridges'::regclass,'kini_private.inventory_items'::regclass) AND NOT tgisinternal;
CREATE FUNCTION pg_temp.restore_fridge_stock(fr_mode boolean) RETURNS void LANGUAGE plpgsql AS $view$
DECLARE s record; a record; r record; role_name text; options text[];
BEGIN
 SELECT * INTO STRICT s FROM fridge_cutover_state;
 options:=s.view_options;
 IF fr_mode THEN options:=array_remove(array_remove(coalesce(options,ARRAY[]::text[]),'security_invoker=false'),'security_invoker=true')||ARRAY['security_invoker=true']; END IF;
 EXECUTE 'CREATE VIEW kini_private.current_stock'||CASE WHEN cardinality(options)>0 THEN ' WITH ('||array_to_string(options,',')||')' ELSE '' END||' AS '||s.view_definition;
 EXECUTE format('COMMENT ON VIEW kini_private.current_stock IS %L',s.view_comment);
 FOR a IN SELECT * FROM aclexplode(s.view_acl) LOOP
  role_name:=CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
  EXECUTE format('GRANT %s ON kini_private.current_stock TO %s%s',a.privilege_type,role_name,CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
 END LOOP;
 FOR r IN SELECT * FROM jsonb_array_elements(s.view_columns) LOOP
  EXECUTE format('COMMENT ON COLUMN kini_private.current_stock.%I IS %L',r.value->>'name',r.value->>'comment');
  FOR a IN SELECT * FROM aclexplode((r.value->>'acl')::aclitem[]) LOOP
   role_name:=CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
   EXECUTE format('GRANT %s (%I) ON kini_private.current_stock TO %s%s',a.privilege_type,r.value->>'name',role_name,CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
  END LOOP;
 END LOOP;
END $view$;
CREATE SEQUENCE kini_private.short_fridge_id MINVALUE 1 MAXVALUE 999999;
CREATE FUNCTION kini_private.next_fridge_id() RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $id$
DECLARE n bigint; BEGIN n:=nextval('kini_private.short_fridge_id'::regclass); RETURN 'FR'||lpad(n::text,6,'0'); END $id$;
REVOKE ALL ON FUNCTION kini_private.next_fridge_id() FROM PUBLIC;
CREATE FUNCTION kini_private.guard_fridge_identity() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $identity$
BEGIN
 IF (NEW.id,NEW.wire_id,NEW.account_id) IS DISTINCT FROM (OLD.id,OLD.wire_id,OLD.account_id) THEN RAISE EXCEPTION 'fridge_identity_is_immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $identity$;
REVOKE ALL ON FUNCTION kini_private.guard_fridge_identity() FROM PUBLIC;
DO $change$
DECLARE s record; r record; a record; role_name text;
BEGIN
 SELECT * INTO STRICT s FROM fridge_cutover_state;
 EXECUTE format('ALTER TABLE kini_private.inventory_items DROP CONSTRAINT %I',s.fk_name);
 DROP VIEW kini_private.current_stock;
 FOR r IN SELECT * FROM fridge_cutover_triggers LOOP EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I',r.relation,r.tgname); END LOOP;
 ALTER TABLE kini_private.fridges ADD COLUMN wire_id uuid;
 UPDATE kini_private.fridges SET wire_id=id;
 ALTER TABLE kini_private.fridges ALTER COLUMN wire_id SET NOT NULL,ALTER COLUMN wire_id SET DEFAULT gen_random_uuid(),ALTER COLUMN id DROP DEFAULT;
 ALTER TABLE kini_private.fridges ALTER COLUMN id TYPE text USING id::text;
 WITH ids AS (SELECT wire_id,'FR'||lpad(row_number() OVER(ORDER BY wire_id)::text,6,'0') AS new_id FROM kini_private.fridges) UPDATE kini_private.fridges f SET id=ids.new_id FROM ids WHERE f.wire_id=ids.wire_id;
 ALTER TABLE kini_private.fridges ADD CONSTRAINT fridges_wire_id_key UNIQUE(wire_id),ADD CONSTRAINT fridges_short_id_check CHECK(id~'^FR[0-9]{6}$'),ALTER COLUMN id SET DEFAULT kini_private.next_fridge_id();
 PERFORM setval('kini_private.short_fridge_id',greatest(count(*),1),count(*)>0) FROM kini_private.fridges;
 ALTER TABLE kini_private.inventory_items ALTER COLUMN fridge_id TYPE text USING fridge_id::text;
 UPDATE kini_private.inventory_items i SET fridge_id=f.id FROM kini_private.fridges f WHERE i.fridge_id=f.wire_id::text;
 EXECUTE format('ALTER TABLE kini_private.inventory_items ADD CONSTRAINT %I %s',s.fk_name,s.fk_definition);
 FOR r IN SELECT * FROM fridge_cutover_triggers LOOP EXECUTE format('ALTER TABLE %s %s TRIGGER %I',r.relation,CASE r.tgenabled WHEN 'D' THEN 'DISABLE' WHEN 'R' THEN 'ENABLE REPLICA' WHEN 'A' THEN 'ENABLE ALWAYS' ELSE 'ENABLE' END,r.tgname); END LOOP;
 -- The former UUID PK was already visible; copy only its original column ACL.
 FOR a IN SELECT e.* FROM pg_attribute p CROSS JOIN LATERAL aclexplode(p.attacl) e WHERE p.attrelid='kini_private.fridges'::regclass AND p.attname='id' LOOP
  role_name:=CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
  EXECUTE format('GRANT %s (wire_id) ON kini_private.fridges TO %s%s',a.privilege_type,role_name,CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
 END LOOP;
 FOR a IN SELECT DISTINCT e.grantee FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) e WHERE c.oid='kini_private.fridges'::regclass AND e.privilege_type='INSERT' AND e.grantee<>0 LOOP
  EXECUTE format('GRANT EXECUTE ON FUNCTION kini_private.next_fridge_id() TO %I',pg_get_userbyid(a.grantee));
 END LOOP;
END $change$;
CREATE TRIGGER fridge_identity_guard BEFORE UPDATE ON kini_private.fridges FOR EACH ROW EXECUTE FUNCTION kini_private.guard_fridge_identity();
SELECT pg_temp.restore_fridge_stock(true);

-- Store an exact post-state for a no-new-writes inverse proof in this session.
CREATE TEMP TABLE fridge_cutover_after AS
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
