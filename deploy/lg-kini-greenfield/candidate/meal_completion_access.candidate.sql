-- Explicit deployment only. Preserve historical unassigned outside meals.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='15s';
ALTER TABLE kini_private.external_meals ADD COLUMN IF NOT EXISTS meal_slot text
    CHECK (meal_slot IN ('breakfast','lunch','dinner'));
GRANT UPDATE(meal_slot) ON kini_private.external_meals TO kini_app;
CREATE POLICY external_meals_assign_slot ON kini_private.external_meals FOR UPDATE TO kini_app
    USING(account_id=nullif(current_setting('kini.account_id',true),'')::uuid)
    WITH CHECK(account_id=nullif(current_setting('kini.account_id',true),'')::uuid);
CREATE POLICY nutrition_completion_audit ON kini_private.operation_logs TO kini_app
    USING(account_id=nullif(current_setting('kini.account_id',true),'')::uuid
          AND category='nutrition_recalc' AND event_name IN ('nutrition_completed','nutrition_restored'))
    WITH CHECK(account_id=nullif(current_setting('kini.account_id',true),'')::uuid
          AND category='nutrition_recalc' AND event_name IN ('nutrition_completed','nutrition_restored')
          AND member_id IS NOT NULL);
COMMIT;
