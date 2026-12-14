-- Reviewed maintenance migration candidate. No automatic/runtime DDL.
-- Caller owns one transaction and a protected full backup. Set the exact fresh
-- per-table {rows,hash} JSON in kini.inventory_reviewed_source before executing.
-- Canonical PKs become II/IE/FR. Immutable UUID wire aliases preserve every
-- existing request hash, journal JSON, photo object path and offline queue key.
SET LOCAL search_path=pg_catalog,kini_private,public,sources;
SET LOCAL TimeZone='UTC';
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
LOCK TABLE kini_private.fridges,kini_private.inventory_items,kini_private.inventory_events IN ACCESS EXCLUSIVE MODE;
DO $review$
DECLARE expected jsonb; actual jsonb; t text;
BEGIN
 IF current_user<>'postgres' THEN RAISE EXCEPTION 'reviewed_inventory_admin_required'; END IF;
 expected:=nullif(current_setting('kini.inventory_reviewed_source',true),'')::jsonb;
 IF expected IS NULL THEN RAISE EXCEPTION 'fresh_inventory_source_guard_required'; END IF;
 FOREACH t IN ARRAY ARRAY['fridges','inventory_items','inventory_events'] LOOP
  EXECUTE format('SELECT jsonb_build_object(''rows'',count(*),''hash'',md5(coalesce(string_agg(md5(to_jsonb(x)::text),'''' ORDER BY md5(to_jsonb(x)::text)),''''))) FROM kini_private.%I x',t) INTO actual;
  IF actual IS DISTINCT FROM expected->t THEN RAISE EXCEPTION 'inventory_source_changed_%',t; END IF;
  IF (SELECT atttypid FROM pg_attribute WHERE attrelid=format('kini_private.%I',t)::regclass AND attname='id')<>'uuid'::regtype
    OR EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=format('kini_private.%I',t)::regclass AND attname='wire_id' AND NOT attisdropped)
  THEN RAISE EXCEPTION 'original_inventory_uuid_schema_required'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM pg_constraint WHERE contype='f' AND confrelid IN ('kini_private.inventory_items'::regclass,'kini_private.inventory_events'::regclass))
 THEN RAISE EXCEPTION 'unexpected_structured_inventory_reference'; END IF;
 IF (SELECT count(*) FROM pg_constraint WHERE contype='f' AND confrelid='kini_private.fridges'::regclass)<>1
 THEN RAISE EXCEPTION 'review_fridge_foreign_keys_required'; END IF;
 IF to_regclass('kini_private.inventory_items_wire') IS NOT NULL OR to_regclass('kini_private.inventory_events_wire') IS NOT NULL
 THEN RAISE EXCEPTION 'unused_inventory_wire_view_names_required'; END IF;
END $review$;

CREATE FUNCTION kini_private.next_inventory_id(prefix text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $allocator$
DECLARE n bigint;
BEGIN
 IF prefix IS NULL OR prefix NOT IN ('II','IE','FR') THEN RAISE EXCEPTION 'invalid_inventory_id_prefix'; END IF;
 n:=nextval(format('kini_private.short_%s_id',lower(prefix))::regclass);
 IF n NOT BETWEEN 1 AND 999999 THEN RAISE EXCEPTION 'inventory_id_capacity_exceeded'; END IF;
 RETURN prefix||lpad(n::text,6,'0');
END $allocator$;
REVOKE ALL ON FUNCTION kini_private.next_inventory_id(text) FROM PUBLIC;
CREATE FUNCTION kini_private.guard_inventory_identity() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $identity$
BEGIN
 IF TG_OP='UPDATE' AND (NEW.id,NEW.wire_id,NEW.account_id) IS DISTINCT FROM (OLD.id,OLD.wire_id,OLD.account_id)
 THEN RAISE EXCEPTION 'inventory_identity_is_immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $identity$;
REVOKE ALL ON FUNCTION kini_private.guard_inventory_identity() FROM PUBLIC;

DO $migrate$
DECLARE t text; prefix text; r record; a record; role_name text; view_definition text;
 view_acl aclitem[]; view_columns jsonb; view_options text[]; view_comment text;
 fridge_fk_name text; fridge_fk_definition text;
 source regclass; target text; columns_sql text; definition text; old_definition text; count_apply integer:=0;
BEGIN
 SELECT pg_get_viewdef('kini_private.current_stock'::regclass,true),relacl,reloptions,obj_description(oid,'pg_class')
 INTO view_definition,view_acl,view_options,view_comment
 FROM pg_class WHERE oid='kini_private.current_stock'::regclass;
 SELECT jsonb_agg(jsonb_build_object('name',attname,'acl',attacl::text,'comment',col_description(attrelid,attnum))) INTO view_columns
 FROM pg_attribute WHERE attrelid='kini_private.current_stock'::regclass AND attnum>0 AND NOT attisdropped;
 SELECT conname,pg_get_constraintdef(oid) INTO STRICT fridge_fk_name,fridge_fk_definition
 FROM pg_constraint WHERE contype='f' AND confrelid='kini_private.fridges'::regclass;
 EXECUTE format('ALTER TABLE kini_private.inventory_items DROP CONSTRAINT %I',fridge_fk_name);
 DROP VIEW kini_private.current_stock;
 ALTER TABLE kini_private.inventory_items DISABLE TRIGGER validate_row;
 ALTER TABLE kini_private.inventory_events DISABLE TRIGGER validate_row;
 FOREACH t IN ARRAY ARRAY['fridges','inventory_items','inventory_events'] LOOP
  prefix:=CASE t WHEN 'fridges' THEN 'FR' WHEN 'inventory_items' THEN 'II' ELSE 'IE' END;
  EXECUTE format('CREATE SEQUENCE kini_private.short_%s_id MINVALUE 1 MAXVALUE 999999',lower(prefix));
  EXECUTE format('ALTER TABLE kini_private.%I ADD COLUMN wire_id uuid',t);
  EXECUTE format('UPDATE kini_private.%I SET wire_id=id',t);
  EXECUTE format('ALTER TABLE kini_private.%I ALTER COLUMN wire_id SET NOT NULL, ALTER COLUMN wire_id SET DEFAULT gen_random_uuid(), ALTER COLUMN id DROP DEFAULT',t);
  EXECUTE format('ALTER TABLE kini_private.%I ALTER COLUMN id TYPE text USING id::text',t);
  -- Ordering by the original UUID preserves previous FIFO tie-breaking order.
  EXECUTE format('WITH ids AS (SELECT wire_id,%L||lpad(row_number() OVER(ORDER BY wire_id)::text,6,''0'') AS new_id FROM kini_private.%I) UPDATE kini_private.%I t SET id=ids.new_id FROM ids WHERE t.wire_id=ids.wire_id',prefix,t,t);
  EXECUTE format('ALTER TABLE kini_private.%I ADD CONSTRAINT %I UNIQUE(wire_id), ADD CONSTRAINT %I CHECK(id ~ %L), ALTER COLUMN id SET DEFAULT kini_private.next_inventory_id(%L)',t,t||'_wire_id_key',t||'_short_id_check','^'||prefix||'[0-9]{6}$',prefix);
  EXECUTE format('SELECT setval(%L::regclass,greatest(count(*),1),count(*)>0) FROM kini_private.%I','kini_private.short_'||lower(prefix)||'_id',t);
  EXECUTE format('CREATE TRIGGER inventory_identity_guard BEFORE UPDATE ON kini_private.%I FOR EACH ROW EXECUTE FUNCTION kini_private.guard_inventory_identity()',t);
  -- A wire UUID was already visible as the old PK; copy only its existing ACL.
  FOR a IN SELECT e.* FROM pg_attribute p CROSS JOIN LATERAL aclexplode(p.attacl) e
    WHERE p.attrelid=format('kini_private.%I',t)::regclass AND p.attname='id' LOOP
   role_name:=CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
   EXECUTE format('GRANT %s (wire_id) ON kini_private.%I TO %s%s',a.privilege_type,t,role_name,CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
  END LOOP;
  FOR a IN SELECT e.* FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) e
    WHERE c.oid=format('kini_private.%I',t)::regclass AND e.privilege_type='INSERT' AND e.grantee<>0 LOOP
   EXECUTE format('GRANT EXECUTE ON FUNCTION kini_private.next_inventory_id(text) TO %I',pg_get_userbyid(a.grantee));
  END LOOP;
 END LOOP;
 ALTER TABLE kini_private.inventory_items ALTER COLUMN fridge_id TYPE text USING fridge_id::text;
 UPDATE kini_private.inventory_items i SET fridge_id=f.id FROM kini_private.fridges f WHERE i.fridge_id=f.wire_id::text;
 EXECUTE format('ALTER TABLE kini_private.inventory_items ADD CONSTRAINT %I %s',fridge_fk_name,fridge_fk_definition);

 -- Transform only known inventory lookup expressions in the existing reviewed
 -- guard body. All other guards, including cooking line/plan rules, stay exact.
 SELECT pg_get_functiondef('kini_private.validate_private_row()'::regprocedure) INTO definition;
 old_definition:=definition;
 IF (length(definition)-length(replace(definition,'id=(v->>''inventory_item_id'')::uuid','')))/length('id=(v->>''inventory_item_id'')::uuid')<>1
  OR (length(definition)-length(replace(definition,'id=(v->>''original_event_id'')::uuid','')))/length('id=(v->>''original_event_id'')::uuid')<>2
 THEN RAISE EXCEPTION 'review_inventory_validator_anchors_required'; END IF;
 definition:=replace(definition,'id=(v->>''inventory_item_id'')::uuid','wire_id=(v->>''inventory_item_id'')::uuid');
 definition:=replace(definition,'id=(v->>''original_event_id'')::uuid','wire_id=(v->>''original_event_id'')::uuid');
 IF definition=old_definition
 THEN RAISE EXCEPTION 'review_inventory_validator_anchors_required'; END IF;
 EXECUTE definition;
 SELECT pg_get_functiondef('kini_private.protect_embedded_references()'::regprocedure) INTO definition;
 old_definition:=definition;
 definition:=replace(definition,'x->>''inventory_item_id''=OLD.id::text','x->>''inventory_item_id''=OLD.wire_id::text');
 IF definition=old_definition THEN RAISE EXCEPTION 'review_inventory_delete_guard_anchor_required'; END IF;
 EXECUTE definition;
 FOR r IN SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
  WHERE n.nspname='kini_private' AND p.proname='apply_inventory_event' LOOP
  SELECT pg_get_functiondef(r.oid) INTO definition;
  IF position('RETURN prior.id;' IN definition)=0 OR position('RETURNING id INTO result;' IN definition)=0
  THEN RAISE EXCEPTION 'review_apply_inventory_event_anchors_required'; END IF;
  definition:=replace(replace(definition,'RETURN prior.id;','RETURN prior.wire_id;'),'RETURNING id INTO result;','RETURNING wire_id INTO result;');
  EXECUTE definition; count_apply:=count_apply+1;
 END LOOP;
 IF count_apply=0 THEN RAISE EXCEPTION 'inventory_event_function_required'; END IF;
 ALTER TABLE kini_private.inventory_items ENABLE TRIGGER validate_row;
 ALTER TABLE kini_private.inventory_events ENABLE TRIGGER validate_row;

 view_options:=array_remove(array_remove(coalesce(view_options,ARRAY[]::text[]),'security_invoker=false'),'security_invoker=true')||ARRAY['security_invoker=true'];
 EXECUTE 'CREATE VIEW kini_private.current_stock WITH ('||array_to_string(view_options,',')||') AS '||view_definition;
 EXECUTE format('COMMENT ON VIEW kini_private.current_stock IS %L',view_comment);
 FOR a IN SELECT * FROM aclexplode(view_acl) LOOP
  role_name:=CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
  EXECUTE format('GRANT %s ON kini_private.current_stock TO %s%s',a.privilege_type,role_name,CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
 END LOOP;
 FOR r IN SELECT * FROM jsonb_array_elements(view_columns) LOOP
  EXECUTE format('COMMENT ON COLUMN kini_private.current_stock.%I IS %L',r.value->>'name',r.value->>'comment');
  FOR a IN SELECT * FROM aclexplode((r.value->>'acl')::aclitem[]) LOOP
   role_name:=CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END;
   EXECUTE format('GRANT %s (%I) ON kini_private.current_stock TO %s%s',a.privilege_type,r.value->>'name',role_name,CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
  END LOOP;
 END LOOP;
 FOREACH t IN ARRAY ARRAY['inventory_items','inventory_events'] LOOP
  source:=format('kini_private.%I',t)::regclass; target:=t||'_wire';
  SELECT string_agg(CASE WHEN attname='id' THEN 'wire_id AS id' ELSE quote_ident(attname) END,',' ORDER BY attnum)
   INTO columns_sql FROM pg_attribute WHERE attrelid=source AND attnum>0 AND NOT attisdropped AND attname<>'wire_id';
  EXECUTE format('CREATE VIEW kini_private.%I WITH (security_invoker=true) AS SELECT %s FROM kini_private.%I WHERE account_id::text=nullif(current_setting(''kini.account_id'',true),'''') WITH CASCADED CHECK OPTION',target,columns_sql,t);
  EXECUTE format('COMMENT ON VIEW kini_private.%I IS %L',target,'UUID wire compatibility only. Canonical II/IE IDs remain in the underlying table. Tenant scope and original permissions apply.');
  FOR a IN SELECT e.* FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) e
   WHERE c.oid=source AND e.privilege_type IN ('SELECT','INSERT','UPDATE','DELETE') LOOP
   IF a.grantee=0 THEN RAISE EXCEPTION 'public_inventory_access_not_expected'; END IF;
   EXECUTE format('GRANT %s ON kini_private.%I TO %I%s',a.privilege_type,target,pg_get_userbyid(a.grantee),CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
  END LOOP;
  FOR r IN SELECT attname,attacl FROM pg_attribute WHERE attrelid=source AND attnum>0 AND NOT attisdropped AND attname<>'wire_id' LOOP
   FOR a IN SELECT * FROM aclexplode(r.attacl) LOOP
    IF a.grantee=0 THEN RAISE EXCEPTION 'public_inventory_column_access_not_expected'; END IF;
    EXECUTE format('GRANT %s (%I) ON kini_private.%I TO %I%s',a.privilege_type,r.attname,target,pg_get_userbyid(a.grantee),CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
   END LOOP;
  END LOOP;
 END LOOP;
END $migrate$;
