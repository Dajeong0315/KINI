-- REVIEW CANDIDATE ONLY. Not in the migration runner. No production activation.
-- Reuse metadata storage; domain notified/resolved maps to success/cancelled.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';
DO $guard$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='kini_app'
                AND NOT rolsuper AND NOT rolbypassrls)
 OR NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='kini_private' AND c.relname='operation_logs' AND c.relrowsecurity)
 THEN RAISE EXCEPTION 'restricted app role and existing RLS required'; END IF;
END;
$guard$;
CREATE POLICY lg_kini_meal_reminders ON kini_private.operation_logs TO kini_app
USING (account_id = nullif(current_setting('kini.account_id',true),'')::uuid
       AND category='reminder' AND event_name='meal_record_reminder')
WITH CHECK (account_id = nullif(current_setting('kini.account_id',true),'')::uuid
       AND category='reminder' AND event_name='meal_record_reminder'
       AND member_id IS NOT NULL);
COMMIT;
