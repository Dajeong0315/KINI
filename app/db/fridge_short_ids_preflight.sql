-- DRAFT ONLY: read-only fresh-source receipt; no runtime schema changes.
-- Review this complete JSON and dependency list before an owned local rehearsal.
SET LOCAL search_path=pg_catalog,kini_private,public,sources;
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
