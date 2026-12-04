-- TBL-REC-01 (PR #105): additive runtime grants; no role or business-row changes.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

-- Refuse an unprotected or privileged runtime deployment.
DO $guard$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='kini_app'
                   AND NOT rolsuper AND NOT rolbypassrls) THEN
        RAISE EXCEPTION 'restricted kini_app role required';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
               WHERE n.nspname IN ('kini_private','sources') AND c.relkind='r'
               AND NOT c.relrowsecurity) THEN
        RAISE EXCEPTION 'RLS must already be enabled';
    END IF;
END;
$guard$;

GRANT SELECT (settings) ON kini_private.accounts TO kini_app;
GRANT UPDATE (settings, auth_version, updated_at) ON kini_private.accounts TO kini_app;
GRANT SELECT ON kini_private.recommendations, kini_private.cooking_sessions TO kini_app;
GRANT INSERT (id, account_id, request_key, participant_ids, conditions, candidates, status, completed_at)
    ON kini_private.recommendations TO kini_app;
GRANT UPDATE (selected_candidate_id) ON kini_private.recommendations TO kini_app;
GRANT INSERT (id, account_id, recommendation_id, recipe_ref, menu_name, planned_servings, ingredients)
    ON kini_private.cooking_sessions TO kini_app;
GRANT UPDATE (ingredients, revision, updated_at, status, completed_at)
    ON kini_private.cooking_sessions TO kini_app;
GRANT INSERT (id, account_id, member_id, meal_date, meal_slot, status, items,
              save_request_key, payload_hash, confirmed_at) ON kini_private.meals TO kini_app;
GRANT UPDATE (status, items, feedback, save_request_key, payload_hash, revision, confirmed_at, updated_at)
    ON kini_private.meals TO kini_app;
GRANT UPDATE (items, status, applied_at, cooking_session_id) ON kini_private.inventory_events TO kini_app;
GRANT UPDATE (updated_at) ON kini_private.inventory_items TO kini_app;
-- Called by existing validation triggers. Both remain SECURITY INVOKER;
-- member_belongs reads members through the caller's household RLS.
GRANT EXECUTE ON FUNCTION kini_private.member_belongs(uuid, uuid),
    kini_private.valid_recipe_ref(jsonb) TO kini_app;

-- Preserve the existing login SELECT exception; writes always require account scope.
CREATE POLICY lg_kini_account_update ON kini_private.accounts FOR UPDATE TO kini_app
USING (id = nullif(current_setting('kini.account_id', true), '')::uuid)
WITH CHECK (id = nullif(current_setting('kini.account_id', true), '')::uuid);

DO $policies$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['recommendations','cooking_sessions'] LOOP
        EXECUTE format('CREATE POLICY lg_kini_household_read ON kini_private.%I FOR SELECT TO kini_app
            USING (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)', relation);
    END LOOP;
    FOREACH relation IN ARRAY ARRAY['recommendations','cooking_sessions','meals'] LOOP
        EXECUTE format('CREATE POLICY lg_kini_household_insert ON kini_private.%I FOR INSERT TO kini_app
            WITH CHECK (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)', relation);
    END LOOP;
    FOREACH relation IN ARRAY ARRAY['recommendations','cooking_sessions','meals','inventory_events'] LOOP
        EXECUTE format('CREATE POLICY lg_kini_household_update ON kini_private.%I FOR UPDATE TO kini_app
            USING (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)
            WITH CHECK (account_id = nullif(current_setting(''kini.account_id'', true), '''')::uuid)', relation);
    END LOOP;
END;
$policies$;

GRANT SELECT ON sources.registry, sources.releases, sources.source_records, sources.evidence TO kini_app;
-- Acyclic policy dependencies: registry <- active <- releases <- records <- evidence.
CREATE POLICY lg_kini_approved_registry ON sources.registry FOR SELECT TO kini_app
USING (rights_status = 'approved');
ALTER POLICY lg_kini_active_releases ON sources.active_data_releases TO kini_app
USING (release_status = 'published' AND EXISTS (
    SELECT 1 FROM sources.registry s WHERE s.code = active_data_releases.source_code
    AND s.rights_status = 'approved'));
CREATE POLICY lg_kini_published_releases ON sources.releases FOR SELECT TO kini_app
USING (status = 'published' AND EXISTS (
    SELECT 1 FROM sources.active_data_releases a
    WHERE a.release_id = releases.id AND a.source_code = releases.source_code));
CREATE POLICY lg_kini_public_records ON sources.source_records FOR SELECT TO kini_app
USING (EXISTS (SELECT 1 FROM sources.releases r WHERE r.id = source_records.release_id));
CREATE POLICY lg_kini_public_evidence ON sources.evidence FOR SELECT TO kini_app
USING (EXISTS (SELECT 1 FROM sources.source_records s
    WHERE s.release_id = evidence.release_id AND s.external_id = evidence.external_id));
COMMIT;
