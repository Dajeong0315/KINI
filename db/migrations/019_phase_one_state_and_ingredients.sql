-- Consolidate one-to-one state while retaining the existing application contract.
-- The migration runner executes this file and its history update in a single transaction.
SET LOCAL lock_timeout = '5s';

LOCK TABLE members, member_profile_state, meal_record_items, meal_intake_state,
    nutrition_intake_status, ingredients, ingredient_nutrition IN ACCESS EXCLUSIVE MODE;

ALTER TABLE members
    ADD COLUMN allergy_status text CHECK (allergy_status IN ('unknown', 'none', 'declared')),
    ADD COLUMN allergy_confirmed_at timestamptz,
    ADD CONSTRAINT members_allergy_state_check CHECK (
        (allergy_status IS NULL AND allergy_confirmed_at IS NULL)
        OR (allergy_status IS NOT NULL AND (allergy_status = 'unknown' OR allergy_confirmed_at IS NOT NULL))
    );

UPDATE members AS member
SET allergy_status = state.allergy_status, allergy_confirmed_at = state.confirmed_at
FROM member_profile_state AS state
WHERE member.id = state.member_id;

ALTER TABLE meal_record_items
    ADD COLUMN intake_meal_date date,
    ADD COLUMN intake_meal_slot text CHECK (intake_meal_slot IN ('breakfast', 'lunch', 'dinner')),
    ADD COLUMN intake_revision integer CHECK (intake_revision > 0),
    ADD COLUMN intake_updated_at timestamptz,
    ADD COLUMN intake_state_item_id bigint GENERATED ALWAYS AS
        (CASE WHEN intake_revision IS NOT NULL THEN id END) STORED UNIQUE,
    ADD CONSTRAINT meal_record_items_intake_state_check CHECK (
        num_nonnulls(intake_meal_date, intake_meal_slot, intake_revision, intake_updated_at) IN (0, 4)
    );

UPDATE meal_record_items AS item
SET intake_meal_date = state.meal_date, intake_meal_slot = state.meal_slot,
    intake_revision = state.revision, intake_updated_at = state.updated_at
FROM meal_intake_state AS state
WHERE item.id = state.record_item_id;

ALTER TABLE nutrition_intake_status
    DROP CONSTRAINT nutrition_intake_status_record_item_id_fkey,
    ADD CONSTRAINT nutrition_intake_status_record_item_id_fkey
        FOREIGN KEY (record_item_id) REFERENCES meal_record_items(intake_state_item_id) ON DELETE CASCADE;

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
        SELECT item.intake_revision INTO v_revision
        FROM meal_record_items AS item
        JOIN members AS m ON m.id = item.member_id AND m.household_id = p_household_id
        JOIN meal_records AS r ON r.id = item.record_id
        JOIN meal_sessions AS ms ON ms.id = r.session_id AND ms.household_id = p_household_id
        WHERE item.id = v_item_id AND item.intake_revision IS NOT NULL
        FOR SHARE OF item, m, r, ms;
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
    SELECT intake_revision INTO v_state_revision FROM meal_record_items
    WHERE id = v_job.record_item_id AND intake_revision IS NOT NULL FOR UPDATE;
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

ALTER TABLE ingredients
    ADD COLUMN nutrition_energy_kcal double precision,
    ADD COLUMN nutrition_protein_g double precision,
    ADD COLUMN nutrition_carbohydrate_g double precision,
    ADD COLUMN nutrition_fat_g double precision,
    ADD COLUMN nutrition_sodium_mg double precision,
    ADD COLUMN nutrition_basis_amount_g double precision,
    ADD COLUMN nutrition_source_type text,
    ADD COLUMN nutrition_source_reference text,
    ADD COLUMN nutrition_verified_at text,
    ADD COLUMN nutrition_confidence double precision,
    ADD COLUMN nutrition_dietary_fiber_g double precision,
    ADD COLUMN nutrition_preparation_state text,
    ADD CONSTRAINT ingredients_nutrition_fiber_check CHECK (
        nutrition_dietary_fiber_g >= 0 AND nutrition_dietary_fiber_g < 'Infinity'::double precision
    ),
    ADD CONSTRAINT ingredients_nutrition_preparation_check CHECK (
        nutrition_preparation_state IN ('raw','cooked','processed')
    ),
    ADD CONSTRAINT ingredients_nutrition_presence_check CHECK (
        nutrition_source_type IS NOT NULL OR num_nonnulls(nutrition_energy_kcal, nutrition_protein_g, nutrition_carbohydrate_g, nutrition_fat_g, nutrition_sodium_mg, nutrition_basis_amount_g, nutrition_source_reference, nutrition_verified_at, nutrition_confidence, nutrition_dietary_fiber_g, nutrition_preparation_state) = 0
    );

UPDATE ingredients AS ingredient
SET nutrition_energy_kcal = nutrition.energy_kcal,
        nutrition_protein_g = nutrition.protein_g,
        nutrition_carbohydrate_g = nutrition.carbohydrate_g,
        nutrition_fat_g = nutrition.fat_g,
        nutrition_sodium_mg = nutrition.sodium_mg,
        nutrition_basis_amount_g = nutrition.basis_amount_g,
        nutrition_source_type = nutrition.source_type,
        nutrition_source_reference = nutrition.source_reference,
        nutrition_verified_at = nutrition.verified_at,
        nutrition_confidence = nutrition.confidence,
        nutrition_dietary_fiber_g = nutrition.dietary_fiber_g,
        nutrition_preparation_state = nutrition.preparation_state
FROM ingredient_nutrition AS nutrition
WHERE ingredient.id = nutrition.ingredient_id;

-- Verify the migration preserves both values and the distinction between absent and unknown.
DO $verify$
BEGIN
    IF EXISTS (
        (SELECT member_id, allergy_status, confirmed_at FROM member_profile_state
         EXCEPT ALL SELECT id, allergy_status, allergy_confirmed_at FROM members WHERE allergy_status IS NOT NULL)
        UNION ALL
        (SELECT id, allergy_status, allergy_confirmed_at FROM members WHERE allergy_status IS NOT NULL
         EXCEPT ALL SELECT member_id, allergy_status, confirmed_at FROM member_profile_state)
    ) OR EXISTS (
        (SELECT record_item_id, meal_date, meal_slot, revision, updated_at FROM meal_intake_state
         EXCEPT ALL SELECT id, intake_meal_date, intake_meal_slot, intake_revision, intake_updated_at
             FROM meal_record_items WHERE intake_revision IS NOT NULL)
        UNION ALL
        (SELECT id, intake_meal_date, intake_meal_slot, intake_revision, intake_updated_at
             FROM meal_record_items WHERE intake_revision IS NOT NULL
         EXCEPT ALL SELECT record_item_id, meal_date, meal_slot, revision, updated_at FROM meal_intake_state)
    ) OR EXISTS (
        (SELECT ingredient_id, energy_kcal, protein_g, carbohydrate_g, fat_g, sodium_mg, basis_amount_g, source_type, source_reference, verified_at, confidence, dietary_fiber_g, preparation_state FROM ingredient_nutrition
         EXCEPT ALL SELECT id, nutrition_energy_kcal, nutrition_protein_g, nutrition_carbohydrate_g, nutrition_fat_g, nutrition_sodium_mg, nutrition_basis_amount_g, nutrition_source_type, nutrition_source_reference, nutrition_verified_at, nutrition_confidence, nutrition_dietary_fiber_g, nutrition_preparation_state FROM ingredients WHERE nutrition_source_type IS NOT NULL)
        UNION ALL
        (SELECT id, nutrition_energy_kcal, nutrition_protein_g, nutrition_carbohydrate_g, nutrition_fat_g, nutrition_sodium_mg, nutrition_basis_amount_g, nutrition_source_type, nutrition_source_reference, nutrition_verified_at, nutrition_confidence, nutrition_dietary_fiber_g, nutrition_preparation_state FROM ingredients WHERE nutrition_source_type IS NOT NULL
         EXCEPT ALL SELECT ingredient_id, energy_kcal, protein_g, carbohydrate_g, fat_g, sodium_mg, basis_amount_g, source_type, source_reference, verified_at, confidence, dietary_fiber_g, preparation_state FROM ingredient_nutrition)
    ) THEN
        RAISE EXCEPTION 'Phase 1 backfill changed source data';
    END IF;
END;
$verify$;

-- RESTRICT makes any unexpected dependency abort the entire migration.
DROP TABLE member_profile_state, meal_intake_state, ingredient_nutrition RESTRICT;

-- The app reads this relation across recipe, nutrition, and reporting paths.
CREATE VIEW ingredient_nutrition WITH (security_invoker = true) AS
SELECT id AS ingredient_id,
    nutrition_energy_kcal AS energy_kcal,
    nutrition_protein_g AS protein_g,
    nutrition_carbohydrate_g AS carbohydrate_g,
    nutrition_fat_g AS fat_g,
    nutrition_sodium_mg AS sodium_mg,
    nutrition_basis_amount_g AS basis_amount_g,
    nutrition_source_type AS source_type,
    nutrition_source_reference AS source_reference,
    nutrition_verified_at AS verified_at,
    nutrition_confidence AS confidence,
    nutrition_dietary_fiber_g AS dietary_fiber_g,
    nutrition_preparation_state AS preparation_state
FROM ingredients
WHERE nutrition_source_type IS NOT NULL
WITH LOCAL CHECK OPTION;
ALTER VIEW ingredient_nutrition ALTER COLUMN source_type SET DEFAULT 'unknown';
REVOKE ALL ON ingredient_nutrition FROM PUBLIC;

-- The seed script inserts nutrition after creating its ingredient. Keep that interface.
CREATE FUNCTION write_ingredient_nutrition() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path FROM CURRENT
AS $function$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.source_type IS NULL THEN
            RAISE not_null_violation USING MESSAGE = 'Nutrition source type is required';
        END IF;
        UPDATE ingredients
        SET nutrition_energy_kcal = NEW.energy_kcal,
        nutrition_protein_g = NEW.protein_g,
        nutrition_carbohydrate_g = NEW.carbohydrate_g,
        nutrition_fat_g = NEW.fat_g,
        nutrition_sodium_mg = NEW.sodium_mg,
        nutrition_basis_amount_g = NEW.basis_amount_g,
        nutrition_source_type = NEW.source_type,
        nutrition_source_reference = NEW.source_reference,
        nutrition_verified_at = NEW.verified_at,
        nutrition_confidence = NEW.confidence,
        nutrition_dietary_fiber_g = NEW.dietary_fiber_g,
        nutrition_preparation_state = NEW.preparation_state
        WHERE id = NEW.ingredient_id AND nutrition_source_type IS NULL;
        IF FOUND THEN RETURN NEW; END IF;
        IF EXISTS (SELECT 1 FROM ingredients WHERE id = NEW.ingredient_id) THEN
            RAISE unique_violation USING MESSAGE = 'Ingredient already has nutrition';
        END IF;
        RAISE foreign_key_violation USING MESSAGE = 'Ingredient does not exist';
    END IF;
    UPDATE ingredients SET
            nutrition_energy_kcal = NULL,
            nutrition_protein_g = NULL,
            nutrition_carbohydrate_g = NULL,
            nutrition_fat_g = NULL,
            nutrition_sodium_mg = NULL,
            nutrition_basis_amount_g = NULL,
            nutrition_source_type = NULL,
            nutrition_source_reference = NULL,
            nutrition_verified_at = NULL,
            nutrition_confidence = NULL,
            nutrition_dietary_fiber_g = NULL,
            nutrition_preparation_state = NULL
    WHERE id = OLD.ingredient_id AND nutrition_source_type IS NOT NULL;
    IF FOUND THEN RETURN OLD; END IF;
    RETURN NULL;
END;
$function$;

-- UPDATE remains automatically updatable. Only INSERT and DELETE require translation.
CREATE TRIGGER write_ingredient_nutrition
INSTEAD OF INSERT OR DELETE ON ingredient_nutrition
FOR EACH ROW EXECUTE FUNCTION write_ingredient_nutrition();
REVOKE ALL ON FUNCTION write_ingredient_nutrition() FROM PUBLIC;

CREATE FUNCTION protect_ingredient_with_nutrition() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path FROM CURRENT
AS $function$
BEGIN
    IF OLD.nutrition_source_type IS NOT NULL THEN
        RAISE foreign_key_violation USING MESSAGE = 'Remove ingredient nutrition first';
    END IF;
    RETURN OLD;
END;
$function$;
CREATE TRIGGER protect_ingredient_with_nutrition
BEFORE DELETE ON ingredients
FOR EACH ROW EXECUTE FUNCTION protect_ingredient_with_nutrition();
CREATE TRIGGER protect_ingredient_nutrition_key
BEFORE UPDATE OF id ON ingredients
FOR EACH ROW WHEN (OLD.id IS DISTINCT FROM NEW.id)
EXECUTE FUNCTION protect_ingredient_with_nutrition();
REVOKE ALL ON FUNCTION protect_ingredient_with_nutrition() FROM PUBLIC;

-- Preserve the legacy backend role's prior privileges. Phase 1 state remains private.
DO $grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'kini_app')
        AND has_table_privilege('kini_app', 'members', 'SELECT')
        AND has_table_privilege('kini_app', 'meal_record_items', 'SELECT') THEN
        REVOKE SELECT, INSERT, UPDATE ON members, meal_record_items FROM kini_app;
        GRANT SELECT (id, household_id, name, age, height_cm, weight_kg, activity_level, reference_sex),
              INSERT (id, household_id, name, age, height_cm, weight_kg, activity_level, reference_sex),
              UPDATE (id, household_id, name, age, height_cm, weight_kg, activity_level, reference_sex)
              ON members TO kini_app;
        GRANT SELECT (id, record_id, member_id, servings),
              INSERT (id, record_id, member_id, servings),
              UPDATE (id, record_id, member_id, servings)
              ON meal_record_items TO kini_app;
        GRANT SELECT ON ingredient_nutrition TO kini_app;
    END IF;
END;
$grants$;
