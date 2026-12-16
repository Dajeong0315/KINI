-- Optional compact_v2 migration. Also supports an already provisioned column.
-- No change to Vision columns, stock validation or inventory journal grants.
BEGIN;
SET LOCAL lock_timeout = '3s';
DO $$
BEGIN
    IF NOT (SELECT relrowsecurity FROM pg_class WHERE oid='kini_private.fridges'::regclass) THEN
        RAISE EXCEPTION 'fridges must have household row security enabled';
    END IF;
END $$;
ALTER TABLE kini_private.fridges
    ADD COLUMN IF NOT EXISTS pending_objects jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(pending_objects)='object');
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid='kini_private.fridges'::regclass AND attname='pending_objects'
          AND NOT attisdropped AND atttypid='jsonb'::regtype AND attnotnull
    ) THEN
        RAISE EXCEPTION 'Unexpected pending_objects column definition';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid='kini_private.fridges'::regclass AND attnum>0 AND NOT attisdropped
          AND attname<>'pending_objects' AND has_column_privilege('kini_app',attrelid,attnum,'UPDATE')
    ) THEN
        RAISE EXCEPTION 'Review existing fridge update grants before adding a row policy';
    END IF;
END $$;
GRANT SELECT (pending_objects), UPDATE (pending_objects) ON kini_private.fridges TO kini_app;
CREATE POLICY kini_fridge_pending_update ON kini_private.fridges
    FOR UPDATE TO kini_app
    USING (account_id = nullif(current_setting('kini.account_id',true),''))
    WITH CHECK (account_id = nullif(current_setting('kini.account_id',true),''));
COMMIT;
