-- The existing household policies and table-level app grants cover these optional snapshots.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

ALTER TABLE kini_private.external_meals
    ADD COLUMN IF NOT EXISTS food_reference jsonb CHECK (jsonb_typeof(food_reference) = 'object');
ALTER TABLE kini_private.external_meal_members
    ADD COLUMN IF NOT EXISTS intake jsonb CHECK (jsonb_typeof(intake) = 'object');

COMMIT;
