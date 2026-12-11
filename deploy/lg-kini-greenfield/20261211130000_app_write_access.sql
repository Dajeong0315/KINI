-- KINI_WRITE_ACCESS_V1: existing confirmed write/delete endpoints only.
-- No rows, schema columns, public catalog permissions, or bypass roles change.
BEGIN;
DO $guard$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='kini_app' AND NOT rolsuper AND NOT rolbypassrls) THEN
  RAISE EXCEPTION 'restricted kini_app role required';
 END IF;
 IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='kini_private'
                AND table_name='accounts' AND column_name='id' AND data_type='text') THEN
  RAISE EXCEPTION 'reviewed compact text-ID schema required';
 END IF;
END $guard$;
GRANT UPDATE (household_name) ON kini_private.accounts TO kini_app;
GRANT SELECT (updated_at) ON kini_private.accounts TO kini_app;
GRANT UPDATE (participant_ids,conditions,candidates,status,completed_at)
 ON kini_private.recommendations TO kini_app;
GRANT UPDATE (recommendation_id) ON kini_private.cooking_sessions TO kini_app;
DO $policies$
DECLARE t text; scope_column text; policy_name text; entry record;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','meals','recommendations','cooking_sessions',
                          'inventory_items','inventory_events','operation_logs','fridges',
                          'external_meals','external_meal_members'] LOOP
  IF NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='kini_private' AND c.relname=t AND c.relrowsecurity
        AND c.relowner<>(SELECT oid FROM pg_roles WHERE rolname='kini_app')) THEN
   RAISE EXCEPTION 'non-owner RLS table required: %',t;
  END IF;
  scope_column:=CASE WHEN t='accounts' THEN 'id' ELSE 'account_id' END;
  FOREACH policy_name IN ARRAY ARRAY['kini_app_write_delete_v1','kini_app_write_delete_guard_v1'] LOOP
   SELECT p.oid,obj_description(p.oid,'pg_policy') AS marker INTO entry
      FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='kini_private' AND c.relname=t AND p.polname=policy_name;
   IF FOUND AND entry.marker IS DISTINCT FROM 'KINI_WRITE_ACCESS_V1' THEN
    RAISE EXCEPTION 'unowned policy name already exists: %.%',t,policy_name;
   END IF;
   EXECUTE format('DROP POLICY IF EXISTS %I ON kini_private.%I',policy_name,t);
   EXECUTE format('CREATE POLICY %I ON kini_private.%I AS %s FOR DELETE TO kini_app USING
       (%I::text=(SELECT nullif(current_setting(''kini.account_id'',true),'''')))',
       policy_name,t,CASE WHEN policy_name='kini_app_write_delete_guard_v1' THEN 'RESTRICTIVE' ELSE 'PERMISSIVE' END,scope_column);
   EXECUTE format('COMMENT ON POLICY %I ON kini_private.%I IS %L',policy_name,t,'KINI_WRITE_ACCESS_V1');
  END LOOP;
  EXECUTE format('GRANT DELETE ON kini_private.%I TO kini_app',t);
 END LOOP;
END $policies$;
COMMIT;
