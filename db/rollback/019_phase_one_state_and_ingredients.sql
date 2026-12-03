-- Run only to reverse 019_phase_one_state_and_ingredients.
-- As the migration owner or DBA, set the session search_path to the app schema first.
BEGIN;
SET LOCAL lock_timeout = '5s';
SELECT pg_advisory_xact_lock(1263095369);

LOCK TABLE members, meal_record_items, nutrition_intake_status, ingredients IN ACCESS EXCLUSIVE MODE;

CREATE TABLE member_profile_state (
    member_id bigint PRIMARY KEY REFERENCES members(id) ON DELETE CASCADE,
    allergy_status text NOT NULL DEFAULT 'unknown' CHECK (allergy_status IN ('unknown', 'none', 'declared')),
    confirmed_at timestamptz,
    CHECK (allergy_status = 'unknown' OR confirmed_at IS NOT NULL)
);
ALTER TABLE member_profile_state ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON member_profile_state FROM PUBLIC;

CREATE TABLE meal_intake_state (
    record_item_id bigint PRIMARY KEY REFERENCES meal_record_items(id) ON DELETE CASCADE,
    meal_date date NOT NULL,
    meal_slot text NOT NULL CHECK (meal_slot IN ('breakfast', 'lunch', 'dinner')),
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE meal_intake_state ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON meal_intake_state FROM PUBLIC;

INSERT INTO member_profile_state
SELECT id, allergy_status, allergy_confirmed_at FROM members WHERE allergy_status IS NOT NULL;
INSERT INTO meal_intake_state
SELECT id, intake_meal_date, intake_meal_slot, intake_revision, intake_updated_at
FROM meal_record_items WHERE intake_revision IS NOT NULL;

ALTER TABLE nutrition_intake_status
    DROP CONSTRAINT nutrition_intake_status_record_item_id_fkey,
    ADD CONSTRAINT nutrition_intake_status_record_item_id_fkey
        FOREIGN KEY (record_item_id) REFERENCES meal_intake_state(record_item_id) ON DELETE CASCADE;

CREATE OR REPLACE FUNCTION apply_nutrition_recalculation(p_job_id uuid, p_amount numeric, p_basis_source text, p_basis_reference text)
 RETURNS boolean
 LANGUAGE plpgsql
 SET search_path FROM CURRENT
AS $function$
DECLARE
    v_job nutrition_recalc_jobs%ROWTYPE;
    v_state_revision integer;
    v_nutrient_revision integer;
    v_nutrient_status text;
BEGIN
    IF p_amount IS NULL OR p_amount < 0 OR p_amount >= 'Infinity'::numeric
       OR p_basis_source IS NULL OR p_basis_reference IS NULL THEN
        RAISE EXCEPTION 'invalid_nutrition_evidence' USING ERRCODE = '22023';
    END IF;

    -- Lock parents first, consistent with revision updates and cascading deletes.
    SELECT * INTO v_job FROM nutrition_recalc_jobs WHERE id = p_job_id;
    IF NOT FOUND OR v_job.status <> 'queued' THEN RETURN false; END IF;
    SELECT revision INTO v_state_revision FROM meal_intake_state
    WHERE record_item_id = v_job.record_item_id FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    SELECT meal_revision, status INTO v_nutrient_revision, v_nutrient_status
    FROM nutrition_intake_status
    WHERE record_item_id = v_job.record_item_id AND nutrient_code = v_job.nutrient_code
    FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    SELECT * INTO v_job FROM nutrition_recalc_jobs WHERE id = p_job_id FOR UPDATE;
    IF NOT FOUND OR v_job.status <> 'queued' THEN RETURN false; END IF;

    IF v_state_revision <> v_job.meal_revision OR v_nutrient_revision <> v_job.meal_revision
       OR v_nutrient_status <> 'pending' THEN
        UPDATE nutrition_recalc_jobs SET status = 'superseded', finished_at = now()
        WHERE id = v_job.id;
        RETURN false;
    END IF;

    INSERT INTO nutrition_intakes(record_item_id, nutrient, amount)
    VALUES (v_job.record_item_id, v_job.nutrient_code, p_amount)
    ON CONFLICT (record_item_id, nutrient) DO UPDATE SET amount = EXCLUDED.amount;
    UPDATE nutrition_intake_status
    SET status = 'calculated', pending_reason = NULL, basis_source = p_basis_source,
        basis_reference = p_basis_reference, calculated_at = now()
    WHERE record_item_id = v_job.record_item_id AND nutrient_code = v_job.nutrient_code;
    UPDATE nutrition_recalc_jobs SET status = 'done', finished_at = now() WHERE id = v_job.id;
    RETURN true;
END;
$function$;

CREATE OR REPLACE FUNCTION finish_meal_save(p_household_id bigint, p_request_id uuid, p_record_item_ids bigint[])
 RETURNS text
 LANGUAGE plpgsql
 SET search_path FROM CURRENT
AS $function$
DECLARE
    v_request meal_save_requests%ROWTYPE;
    v_item_id bigint;
    v_revision integer;
BEGIN
    SELECT * INTO STRICT v_request
    FROM meal_save_requests AS r
    WHERE r.id = p_request_id AND r.household_id = p_household_id
    FOR UPDATE;

    IF v_request.status <> 'processing' THEN
        RETURN v_request.status;
    END IF;

    IF p_record_item_ids IS NULL THEN
        RAISE EXCEPTION 'meal_save_result_not_confirmed' USING ERRCODE = '22023';
    END IF;
    -- An explicit empty array is only for confirmed not_saved. Never use it on timeout.
    IF cardinality(p_record_item_ids) = 0 THEN
        UPDATE meal_save_requests SET status = 'not_saved', resolved_at = now()
        WHERE id = v_request.id;
        RETURN 'not_saved';
    END IF;

    FOREACH v_item_id IN ARRAY p_record_item_ids LOOP
        SELECT s.revision INTO v_revision
        FROM meal_record_items AS item
        JOIN members AS m ON m.id = item.member_id AND m.household_id = p_household_id
        JOIN meal_records AS r ON r.id = item.record_id
        JOIN meal_sessions AS ms ON ms.id = r.session_id AND ms.household_id = p_household_id
        JOIN meal_intake_state AS s ON s.record_item_id = item.id
        WHERE item.id = v_item_id
        FOR SHARE OF s, item, m, r, ms;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'meal_save_item_scope_or_state' USING ERRCODE = '22023';
        END IF;
        INSERT INTO meal_save_results(save_request_id, record_item_id, saved_revision)
        VALUES (v_request.id, v_item_id, v_revision)
        ON CONFLICT (save_request_id, record_item_id) DO NOTHING;
    END LOOP;

    UPDATE meal_save_requests SET status = 'saved', resolved_at = now()
    WHERE id = v_request.id;
    RETURN 'saved';
END;
$function$;

DROP VIEW ingredient_nutrition RESTRICT;
DROP FUNCTION write_ingredient_nutrition();
DROP TRIGGER protect_ingredient_with_nutrition ON ingredients;
DROP TRIGGER protect_ingredient_nutrition_key ON ingredients;
DROP FUNCTION protect_ingredient_with_nutrition();

CREATE TABLE ingredient_nutrition (
    ingredient_id bigint PRIMARY KEY REFERENCES ingredients(id),
    energy_kcal double precision,
    protein_g double precision,
    carbohydrate_g double precision,
    fat_g double precision,
    sodium_mg double precision,
    basis_amount_g double precision,
    source_type text NOT NULL DEFAULT 'unknown'::text,
    source_reference text,
    verified_at text,
    confidence double precision,
    dietary_fiber_g double precision,
    preparation_state text,
    CHECK (dietary_fiber_g >= 0 AND dietary_fiber_g < 'Infinity'::double precision),
    CHECK (preparation_state IN ('raw','cooked','processed'))
);
INSERT INTO ingredient_nutrition
SELECT id, nutrition_energy_kcal, nutrition_protein_g, nutrition_carbohydrate_g, nutrition_fat_g, nutrition_sodium_mg, nutrition_basis_amount_g, nutrition_source_type, nutrition_source_reference, nutrition_verified_at, nutrition_confidence, nutrition_dietary_fiber_g, nutrition_preparation_state
FROM ingredients WHERE nutrition_source_type IS NOT NULL;
REVOKE ALL ON ingredient_nutrition FROM PUBLIC;

DO $restore_access$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='kini_app')
        AND has_column_privilege('kini_app', 'members', 'id', 'SELECT')
        AND has_column_privilege('kini_app', 'meal_record_items', 'id', 'SELECT') THEN
        GRANT SELECT, INSERT, UPDATE ON members, meal_record_items TO kini_app;
        ALTER TABLE ingredient_nutrition ENABLE ROW LEVEL SECURITY;
        CREATE POLICY kini_app_backend_access ON ingredient_nutrition TO kini_app
            USING (true) WITH CHECK (true);
        GRANT SELECT ON ingredient_nutrition TO kini_app;
    END IF;
    IF to_regprocedure('public.guard_operational_capacity()') IS NOT NULL
        AND EXISTS (SELECT 1 FROM pg_trigger
                    WHERE tgrelid = 'ingredients'::regclass AND tgname = 'operational_capacity_check') THEN
        CREATE TRIGGER operational_capacity_check BEFORE INSERT OR UPDATE ON ingredient_nutrition
            FOR EACH STATEMENT EXECUTE FUNCTION public.guard_operational_capacity();
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='kini_migrator')
        AND current_schema()='kini_private' THEN
        ALTER TABLE member_profile_state OWNER TO kini_migrator;
        ALTER TABLE meal_intake_state OWNER TO kini_migrator;
        ALTER TABLE ingredient_nutrition OWNER TO kini_migrator;
    END IF;
END;
$restore_access$;

ALTER TABLE members DROP COLUMN allergy_status, DROP COLUMN allergy_confirmed_at;
ALTER TABLE meal_record_items DROP COLUMN intake_state_item_id, DROP COLUMN intake_meal_date,
    DROP COLUMN intake_meal_slot, DROP COLUMN intake_revision, DROP COLUMN intake_updated_at;
ALTER TABLE ingredients
    DROP COLUMN nutrition_energy_kcal,
    DROP COLUMN nutrition_protein_g,
    DROP COLUMN nutrition_carbohydrate_g,
    DROP COLUMN nutrition_fat_g,
    DROP COLUMN nutrition_sodium_mg,
    DROP COLUMN nutrition_basis_amount_g,
    DROP COLUMN nutrition_source_type,
    DROP COLUMN nutrition_source_reference,
    DROP COLUMN nutrition_verified_at,
    DROP COLUMN nutrition_confidence,
    DROP COLUMN nutrition_dietary_fiber_g,
    DROP COLUMN nutrition_preparation_state;

DELETE FROM schema_migrations WHERE version = '019_phase_one_state_and_ingredients';
COMMIT;
