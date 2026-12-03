-- Runtime access for the UUID-based LG_KINI account, stock, and report adapter.
-- Apply only to the LG_KINI structure. This SQL does not modify any rows.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

GRANT USAGE ON SCHEMA kini_private, public, sources TO kini_app;
GRANT SELECT (id, login_name, password_hash, household_name, active, auth_version)
    ON kini_private.accounts TO kini_app;
GRANT SELECT, INSERT, UPDATE ON kini_private.members TO kini_app;
GRANT SELECT ON kini_private.fridges, kini_private.meals TO kini_app;
GRANT SELECT, INSERT ON kini_private.inventory_items, kini_private.inventory_events TO kini_app;
GRANT UPDATE (quantity, weight_info) ON kini_private.inventory_items TO kini_app;
GRANT SELECT, INSERT ON kini_private.operation_logs TO kini_app;
GRANT UPDATE (status, details) ON kini_private.operation_logs TO kini_app;
GRANT SELECT ON public.ingredients, public.recipes, public.foods, public.recipe_ingredients,
    public.ingredient_conversions, sources.active_data_releases TO kini_app;

GRANT EXECUTE ON FUNCTION
    kini_private.apply_inventory_event(uuid, uuid, text, text, text, uuid, jsonb),
    kini_private.assert_json(boolean, text),
    kini_private.json_shape(jsonb, text),
    kini_private.finite_nonnegative(numeric)
    TO kini_app;

CREATE POLICY lg_kini_account_lookup ON kini_private.accounts FOR SELECT TO kini_app
USING (
    id = nullif(current_setting('kini.account_id', true), '')::uuid
    OR lower(login_name) = nullif(current_setting('kini.login_name', true), '')
);

DO $policies$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['fridges','meals','inventory_events','inventory_items','members'] LOOP
        EXECUTE format(
            'CREATE POLICY lg_kini_household_read ON kini_private.%I FOR SELECT TO kini_app
             USING (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)',
            relation
        );
    END LOOP;
    FOREACH relation IN ARRAY ARRAY['inventory_events','inventory_items','members'] LOOP
        EXECUTE format(
            'CREATE POLICY lg_kini_household_insert ON kini_private.%I FOR INSERT TO kini_app
             WITH CHECK (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)',
            relation
        );
    END LOOP;
    FOREACH relation IN ARRAY ARRAY['inventory_items','members'] LOOP
        EXECUTE format(
            'CREATE POLICY lg_kini_household_update ON kini_private.%I FOR UPDATE TO kini_app
             USING (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)
             WITH CHECK (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)',
            relation
        );
    END LOOP;
    FOREACH relation IN ARRAY ARRAY['ingredients','recipes','foods','recipe_ingredients','ingredient_conversions'] LOOP
        EXECUTE format(
            'CREATE POLICY lg_kini_catalog_read ON public.%I FOR SELECT TO kini_app USING (true)',
            relation
        );
    END LOOP;
END;
$policies$;

CREATE POLICY lg_kini_stock_workflow ON kini_private.operation_logs TO kini_app
USING (account_id = nullif(current_setting('kini.account_id', true), '')::uuid
       AND category = 'workflow' AND event_name = 'inventory_confirmation')
WITH CHECK (account_id = nullif(current_setting('kini.account_id', true), '')::uuid
            AND category = 'workflow' AND event_name = 'inventory_confirmation');

CREATE POLICY lg_kini_active_releases ON sources.active_data_releases FOR SELECT TO kini_app USING (true);
COMMIT;
