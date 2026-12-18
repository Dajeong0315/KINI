-- Same backend and household scope; storage moved out of ingredients/conditions.
-- Apply with compact_v2_contract.sql in the reviewed cutover transaction.
GRANT INSERT (review), UPDATE (review) ON kini_private.cooking_sessions TO kini_app;
GRANT INSERT (warnings), UPDATE (warnings) ON kini_private.recommendations TO kini_app;

CREATE POLICY compact_v2_execution_read ON kini_private.operation_logs
FOR SELECT TO kini_app USING (
 account_id = nullif(current_setting('kini.account_id',true),'')
 AND ((category='workflow' AND event_name='external_meal_saved')
   OR (category='ai' AND event_name='recommendation_execution')
   OR (category='migration' AND event_name='recommendation_execution_migrated'))
);
CREATE POLICY compact_v2_execution_insert ON kini_private.operation_logs
FOR INSERT TO kini_app WITH CHECK (
 account_id = nullif(current_setting('kini.account_id',true),'') AND member_id IS NULL
 AND ((category='workflow' AND event_name='external_meal_saved'
       AND dedupe_key='external-request:' || correlation_id::text
       AND EXISTS (SELECT 1 FROM kini_private.external_meals e
                   WHERE e.account_id=operation_logs.account_id
                     AND e.id::text=operation_logs.details->>'record_id'
                     AND e.payload_hash=operation_logs.details->>'payload_hash'))
   OR (category='ai' AND event_name='recommendation_execution'
       AND dedupe_key='recommendation_execution:' || (details->>'recommendation_id')
       AND EXISTS (SELECT 1 FROM kini_private.recommendations r
                   WHERE r.account_id=operation_logs.account_id
                     AND r.id::text=operation_logs.details->>'recommendation_id')))
);

-- CHECK/trigger helpers are backend-only, matching their private schema.
DO $helpers$
DECLARE f record;
BEGIN
 FOR f IN SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          WHERE n.nspname='kini_private' AND p.proname LIKE 'compact\_%' ESCAPE '\'
 LOOP
  EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC',f.oid::regprocedure);
  EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO kini_app',f.oid::regprocedure);
 END LOOP;
END $helpers$;
