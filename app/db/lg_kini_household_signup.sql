-- Install with the schema owner. The app role can create a household only
-- through this function, without direct INSERT access to the accounts table.
BEGIN;

DROP FUNCTION IF EXISTS kini_private.register_household(text, text, text, boolean);
DROP FUNCTION IF EXISTS kini_private.register_household(text, text, text, jsonb);

CREATE OR REPLACE FUNCTION kini_private.register_household(
    p_login_name text, p_password_hash text, p_household_name text,
    p_feature_consents jsonb, p_household_settings jsonb
) RETURNS TABLE(id text, auth_version integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $signup$
BEGIN
    IF jsonb_typeof(p_feature_consents) IS DISTINCT FROM 'object'
       OR (p_feature_consents - 'voice_reminders' - 'report_ai') <> '{}'::jsonb
       OR jsonb_typeof(p_household_settings) IS DISTINCT FROM 'object'
       OR (p_household_settings - 'household_setup' - 'household_meals') <> '{}'::jsonb
       OR length(btrim(p_login_name)) NOT BETWEEN 1 AND 100
       OR length(btrim(p_household_name)) NOT BETWEEN 1 AND 100
       OR p_login_name IS NULL OR p_household_name IS NULL
       OR p_password_hash IS NULL OR p_password_hash NOT LIKE 'scrypt:%'
       OR length(p_password_hash) NOT BETWEEN 20 AND 512 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'invalid_household_registration';
    END IF;

    RETURN QUERY
        INSERT INTO kini_private.accounts AS a (login_name, password_hash, household_name, settings)
        VALUES (lower(btrim(p_login_name)), p_password_hash, btrim(p_household_name),
                p_household_settings || jsonb_build_object('feature_consents', p_feature_consents))
        RETURNING a.id::text, a.auth_version;
END;
$signup$;

REVOKE ALL ON FUNCTION kini_private.register_household(text, text, text, jsonb, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION kini_private.register_household(text, text, text, jsonb, jsonb) TO kini_app;
COMMIT;
