-- Reverse only privileges absent in the reviewed baseline; never restore rows.
-- Review later dependent changes before using this rollback.
BEGIN;
REVOKE UPDATE (household_name) ON kini_private.accounts FROM kini_app;
REVOKE SELECT (updated_at) ON kini_private.accounts FROM kini_app;
REVOKE UPDATE (participant_ids,conditions,candidates,status,completed_at) ON kini_private.recommendations FROM kini_app;
REVOKE UPDATE (recommendation_id) ON kini_private.cooking_sessions FROM kini_app;
DO $rollback$
DECLARE t text; policy_name text; entry record;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','meals','recommendations','cooking_sessions',
                         'inventory_items','inventory_events','operation_logs','fridges',
                         'external_meals','external_meal_members'] LOOP
  FOREACH policy_name IN ARRAY ARRAY['kini_app_write_delete_v1','kini_app_write_delete_guard_v1'] LOOP
   SELECT p.oid,obj_description(p.oid,'pg_policy') AS marker INTO entry
      FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='kini_private' AND c.relname=t AND p.polname=policy_name;
   IF FOUND AND entry.marker='KINI_WRITE_ACCESS_V1' THEN
    EXECUTE format('DROP POLICY %I ON kini_private.%I',policy_name,t);
   END IF;
  END LOOP;
  EXECUTE format('REVOKE DELETE ON kini_private.%I FROM kini_app',t);
 END LOOP;
END $rollback$;
COMMIT;
