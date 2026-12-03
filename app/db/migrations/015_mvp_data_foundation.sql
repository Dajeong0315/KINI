-- Additive MVP data storage. Existing tables remain the app's source of truth.
-- Apply in the app schema as its migration owner. No production data is copied.
CREATE UNIQUE INDEX mvp_members_household_id_uq ON members (household_id, id);

CREATE TABLE consent_records (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id bigint NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    notice_version text NOT NULL CHECK (notice_version ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    purpose_code text NOT NULL CHECK (purpose_code IN ('service', 'evaluation', 'ai_processing')),
    decision text NOT NULL CHECK (decision IN ('granted', 'withdrawn')),
    decided_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX consent_records_household_idx ON consent_records (household_id, purpose_code, decided_at DESC);

CREATE TABLE member_profile_state (
    member_id bigint PRIMARY KEY REFERENCES members(id) ON DELETE CASCADE,
    allergy_status text NOT NULL DEFAULT 'unknown' CHECK (allergy_status IN ('unknown', 'none', 'declared')),
    confirmed_at timestamptz,
    CHECK (allergy_status = 'unknown' OR confirmed_at IS NOT NULL)
);

CREATE TABLE evaluation_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    suite_version text NOT NULL CHECK (suite_version ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    cohort_code text NOT NULL CHECK (cohort_code IN ('baseline', 'mvp')),
    environment_code text NOT NULL CHECK (environment_code ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    app_version text NOT NULL CHECK (app_version ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    started_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE event_log (
    id uuid PRIMARY KEY,
    household_id bigint REFERENCES households(id) ON DELETE CASCADE,
    subject_member_id bigint,
    evaluation_run_id uuid REFERENCES evaluation_runs(id) ON DELETE CASCADE,
    case_key text CHECK (case_key ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    case_item_key text CHECK (case_item_key ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    attempt_id uuid NOT NULL,
    related_attempt_id uuid,
    event_name text NOT NULL CHECK (event_name IN (
        'action_started','screen_result_shown','menu_started','menu_confirmed','candidate_displayed',
        'meal_started','meal_saved','meal_abandoned','meal_save_failed','meal_deleted',
        'utterance_ended','first_audio_started','voice_change_started','voice_change_result',
        'voice_change_corrected','barge_in_detected','voice_output_stopped',
        'nutrition_evaluated','history_used','vision_frame_confirmed','vision_candidates_shown',
        'vision_candidate_corrected','vision_failed','nutrition_basis_available',
        'nutrition_recalc_applied','nutrition_recalc_failed','reminder_eligible','reminder_delivered',
        'reminder_snoozed','reminder_declined','external_request_finished','fallback_shown'
    )),
    surface text NOT NULL CHECK (surface IN ('voice','fridge_role','thin_q_role','server','web')),
    input_mode text CHECK (input_mode IN ('voice','touch','text','video')),
    outcome text CHECK (outcome IN ('success','failed','timeout','abandoned','suppressed')),
    reason_code text CHECK (reason_code ~ '^[a-z0-9_]{1,64}$'),
    duration_ms integer CHECK (duration_ms >= 0),
    item_count integer CHECK (item_count >= 0),
    occurred_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (household_id, subject_member_id) REFERENCES members(household_id, id) ON DELETE CASCADE,
    CHECK (subject_member_id IS NULL OR household_id IS NOT NULL),
    CHECK (case_key IS NULL OR evaluation_run_id IS NOT NULL),
    CHECK (case_item_key IS NULL OR case_key IS NOT NULL),
    CHECK (related_attempt_id IS NULL OR related_attempt_id <> attempt_id)
);
CREATE INDEX event_log_attempt_idx ON event_log (attempt_id, occurred_at);
CREATE INDEX event_log_related_attempt_idx ON event_log (related_attempt_id);
CREATE INDEX event_log_evaluation_idx ON event_log (evaluation_run_id, case_key, occurred_at);
CREATE INDEX event_log_name_time_idx ON event_log (event_name, occurred_at);
CREATE INDEX event_log_scope_idx ON event_log (household_id, subject_member_id);

CREATE TABLE ai_call_log (
    id uuid PRIMARY KEY,
    trigger_event_id uuid NOT NULL REFERENCES event_log(id) ON DELETE CASCADE,
    call_type text NOT NULL CHECK (call_type IN ('vision','stt','llm','tts')),
    provider_code text NOT NULL CHECK (provider_code ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    model_version text NOT NULL CHECK (model_version ~ '^[a-zA-Z0-9._:/-]{1,120}$'),
    attempt_no integer NOT NULL DEFAULT 1 CHECK (attempt_no > 0),
    retry_origin text CHECK (retry_origin IN ('user','automatic')),
    outcome text NOT NULL DEFAULT 'pending'
        CHECK (outcome IN ('pending','success','error','timeout','cancelled')),
    error_code text CHECK (error_code ~ '^[a-z0-9_]{1,64}$'),
    input_tokens integer CHECK (input_tokens >= 0),
    output_tokens integer CHECK (output_tokens >= 0),
    duration_ms integer CHECK (duration_ms >= 0),
    started_at timestamptz NOT NULL,
    finished_at timestamptz,
    UNIQUE (trigger_event_id, call_type, attempt_no),
    CHECK ((outcome = 'pending') = (finished_at IS NULL)),
    CHECK (finished_at IS NULL OR finished_at >= started_at)
);
CREATE INDEX ai_call_log_type_time_idx ON ai_call_log (call_type, started_at);
COMMENT ON TABLE event_log IS 'Typed workflow events only. Never store user utterances, images, prompts, model responses or credentials.';
COMMENT ON TABLE ai_call_log IS 'One AI attempt per row; model, timing, counters and result codes only.';

CREATE TABLE meal_drafts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id bigint NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    cooking_session_id bigint REFERENCES cooking_sessions(id) ON DELETE CASCADE,
    meal_date date NOT NULL,
    meal_slot text NOT NULL CHECK (meal_slot IN ('breakfast','lunch','dinner')),
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (household_id, id)
);
CREATE INDEX meal_drafts_cooking_idx ON meal_drafts (cooking_session_id);

CREATE TABLE meal_draft_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id bigint NOT NULL,
    draft_id uuid NOT NULL,
    member_id bigint NOT NULL,
    menu_name text NOT NULL CHECK (char_length(btrim(menu_name)) BETWEEN 1 AND 160),
    quantity numeric(14,4) NOT NULL CHECK (quantity > 0 AND quantity < 'Infinity'::numeric),
    quantity_type text NOT NULL CHECK (quantity_type IN ('servings','portion_ratio','whole_recipe_ratio')),
    total_cooked_servings numeric(14,4) CHECK (total_cooked_servings > 0 AND total_cooked_servings < 'Infinity'::numeric),
    FOREIGN KEY (household_id, draft_id) REFERENCES meal_drafts(household_id, id) ON DELETE CASCADE,
    FOREIGN KEY (household_id, member_id) REFERENCES members(household_id, id) ON DELETE CASCADE,
    CHECK (quantity_type = 'servings' OR quantity <= 1)
);
CREATE INDEX meal_draft_items_draft_idx ON meal_draft_items (household_id, draft_id);
CREATE INDEX meal_draft_items_member_idx ON meal_draft_items (household_id, member_id);
COMMENT ON COLUMN meal_draft_items.menu_name IS 'Confirmed menu label only, never free-form conversation.';

CREATE TABLE meal_save_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id bigint NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    client_request_id uuid NOT NULL,
    payload_digest text NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$'),
    status text NOT NULL DEFAULT 'processing' CHECK (status IN ('processing','saved','not_saved')),
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    UNIQUE (household_id, client_request_id),
    CHECK ((status = 'processing') = (resolved_at IS NULL))
);

CREATE TABLE meal_intake_state (
    record_item_id bigint PRIMARY KEY REFERENCES meal_record_items(id) ON DELETE CASCADE,
    meal_date date NOT NULL,
    meal_slot text NOT NULL CHECK (meal_slot IN ('breakfast','lunch','dinner')),
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- Keep legacy meal_records as the header and meal_record_items as the person-level record.
CREATE TABLE meal_save_results (
    save_request_id uuid NOT NULL REFERENCES meal_save_requests(id) ON DELETE CASCADE,
    record_item_id bigint NOT NULL REFERENCES meal_record_items(id) ON DELETE CASCADE,
    saved_revision integer NOT NULL CHECK (saved_revision > 0),
    PRIMARY KEY (save_request_id, record_item_id)
);
CREATE INDEX meal_save_results_item_idx ON meal_save_results (record_item_id);

CREATE TABLE nutrition_intake_status (
    record_item_id bigint NOT NULL REFERENCES meal_intake_state(record_item_id) ON DELETE CASCADE,
    nutrient_code text NOT NULL CHECK (nutrient_code IN (
        'energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g'
    )),
    meal_revision integer NOT NULL CHECK (meal_revision > 0),
    status text NOT NULL CHECK (status IN ('pending','calculated')),
    pending_reason text CHECK (pending_reason IN ('source_missing','basis_missing','portion_missing','lookup_failed')),
    basis_source text CHECK (basis_source ~ '^[a-zA-Z0-9_.-]{1,64}$'),
    basis_reference text CHECK (basis_reference ~ '^[a-zA-Z0-9._:/-]{1,160}$'),
    calculated_at timestamptz,
    PRIMARY KEY (record_item_id, nutrient_code),
    CHECK (
        (status = 'pending' AND pending_reason IS NOT NULL AND calculated_at IS NULL)
        OR (status = 'calculated' AND pending_reason IS NULL AND calculated_at IS NOT NULL
            AND basis_source IS NOT NULL AND basis_reference IS NOT NULL)
    )
);
COMMENT ON TABLE nutrition_intake_status IS
    'State and provenance for current intake; the amount lives once in existing nutrition_intakes.';

CREATE TABLE nutrition_recalc_jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    record_item_id bigint NOT NULL,
    nutrient_code text NOT NULL,
    meal_revision integer NOT NULL CHECK (meal_revision > 0),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','done','failed','superseded')),
    due_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    UNIQUE (record_item_id, nutrient_code, meal_revision),
    FOREIGN KEY (record_item_id, nutrient_code)
        REFERENCES nutrition_intake_status(record_item_id, nutrient_code) ON DELETE CASCADE,
    CHECK ((status = 'queued') = (finished_at IS NULL))
);
CREATE INDEX nutrition_recalc_jobs_due_idx ON nutrition_recalc_jobs (due_at) WHERE status = 'queued';

CREATE TABLE member_meal_skips (
    member_id bigint NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    meal_date date NOT NULL,
    meal_slot text NOT NULL CHECK (meal_slot IN ('breakfast','lunch','dinner')),
    confirmed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (member_id, meal_date, meal_slot)
);
COMMENT ON TABLE member_meal_skips IS 'Explicitly skipped meals; absence is not a confirmed skip.';

CREATE TABLE meal_reminder_settings (
    member_id bigint NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    meal_slot text NOT NULL CHECK (meal_slot IN ('breakfast','lunch','dinner')),
    local_meal_time time NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (member_id, meal_slot)
);

CREATE TABLE meal_reminders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    member_id bigint NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    meal_date date NOT NULL,
    meal_slot text NOT NULL CHECK (meal_slot IN ('breakfast','lunch','dinner')),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','delivered','snoozed','declined','resolved','expired')),
    next_due_at timestamptz,
    attempt_seq integer NOT NULL DEFAULT 0 CHECK (attempt_seq >= 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (member_id, meal_date, meal_slot),
    CHECK (status <> 'snoozed' OR next_due_at IS NOT NULL)
);
CREATE INDEX meal_reminders_due_idx ON meal_reminders (status, next_due_at);

CREATE TABLE meal_reminder_deliveries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    reminder_id uuid NOT NULL REFERENCES meal_reminders(id) ON DELETE CASCADE,
    attempt_seq integer NOT NULL CHECK (attempt_seq >= 0),
    surface text NOT NULL CHECK (surface IN ('voice','role_web')),
    delivery_no integer NOT NULL CHECK (delivery_no > 0),
    outcome text NOT NULL CHECK (outcome IN ('delivered','failed','suppressed')),
    reason_code text CHECK (reason_code ~ '^[a-z0-9_]{1,64}$'),
    attempted_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (reminder_id, attempt_seq, surface, delivery_no)
);
CREATE UNIQUE INDEX meal_reminder_one_delivery_per_surface
    ON meal_reminder_deliveries (reminder_id, attempt_seq, surface) WHERE outcome = 'delivered';

CREATE TABLE inventory_restore_offers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cooking_session_id bigint NOT NULL UNIQUE REFERENCES cooking_sessions(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','restored','keep','dismissed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    CHECK ((status = 'open') = (resolved_at IS NULL))
);
CREATE TABLE inventory_restore_items (
    deduction_event_id bigint PRIMARY KEY REFERENCES inventory_event_changes(event_id) ON DELETE CASCADE,
    offer_id uuid NOT NULL REFERENCES inventory_restore_offers(id) ON DELETE CASCADE,
    confirmed_quantity numeric(14,4) NOT NULL CHECK (confirmed_quantity > 0 AND confirmed_quantity < 'Infinity'::numeric),
    unit_code text NOT NULL CHECK (char_length(btrim(unit_code)) BETWEEN 1 AND 24),
    restore_event_id bigint UNIQUE REFERENCES inventory_events(id) ON DELETE CASCADE,
    restored_at timestamptz,
    CHECK ((restore_event_id IS NULL) = (restored_at IS NULL))
);
CREATE INDEX inventory_restore_items_offer_idx ON inventory_restore_items (offer_id);
COMMENT ON TABLE inventory_restore_items IS
    'Confirmed deductions only. Populate quantity and unit from a verified change; no historical conversion/backfill.';
-- Owner-only until the app's authorization, rollout and logging policies are approved.
-- Use the same transaction for finalizing a request and persisting its actual meal rows.
CREATE FUNCTION begin_meal_save(
    p_household_id bigint,
    p_client_request_id uuid,
    p_payload_digest text,
    p_retry_not_saved boolean DEFAULT false
) RETURNS TABLE (request_id uuid, request_status text, should_write boolean)
LANGUAGE plpgsql SECURITY INVOKER SET search_path FROM CURRENT AS $$
DECLARE
    v_request meal_save_requests%ROWTYPE;
BEGIN
    INSERT INTO meal_save_requests(household_id, client_request_id, payload_digest)
    VALUES (p_household_id, p_client_request_id, p_payload_digest)
    ON CONFLICT (household_id, client_request_id) DO NOTHING
    RETURNING * INTO v_request;

    IF FOUND THEN
        RETURN QUERY SELECT v_request.id, v_request.status, true;
        RETURN;
    END IF;

    SELECT * INTO STRICT v_request
    FROM meal_save_requests AS r
    WHERE r.household_id = p_household_id AND r.client_request_id = p_client_request_id
    FOR UPDATE;

    IF v_request.payload_digest IS DISTINCT FROM p_payload_digest THEN
        RAISE EXCEPTION 'meal_save_payload_changed' USING ERRCODE = '22023';
    END IF;

    IF v_request.status = 'not_saved' AND p_retry_not_saved THEN
        UPDATE meal_save_requests AS r SET status = 'processing', resolved_at = NULL
        WHERE r.id = v_request.id RETURNING * INTO v_request;
        RETURN QUERY SELECT v_request.id, v_request.status, true;
        RETURN;
    END IF;

    RETURN QUERY SELECT v_request.id, v_request.status, false;
END;
$$;

CREATE FUNCTION finish_meal_save(
    p_household_id bigint,
    p_request_id uuid,
    p_record_item_ids bigint[]
) RETURNS text
LANGUAGE plpgsql SECURITY INVOKER SET search_path FROM CURRENT AS $$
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
$$;

CREATE FUNCTION get_meal_save_result(p_household_id bigint, p_client_request_id uuid)
RETURNS TABLE (request_status text, record_item_ids bigint[])
LANGUAGE sql STABLE SECURITY INVOKER SET search_path FROM CURRENT AS $$
    SELECT r.status, ARRAY(
        SELECT result.record_item_id
        FROM meal_save_results AS result
        JOIN meal_record_items AS item ON item.id = result.record_item_id
        JOIN members AS m ON m.id = item.member_id AND m.household_id = r.household_id
        JOIN meal_records AS meal ON meal.id = item.record_id
        JOIN meal_sessions AS session ON session.id = meal.session_id
            AND session.household_id = r.household_id
        WHERE result.save_request_id = r.id AND r.status = 'saved'
        ORDER BY result.record_item_id
    )
    FROM meal_save_requests AS r
    WHERE r.household_id = p_household_id AND r.client_request_id = p_client_request_id;
$$;

CREATE FUNCTION apply_nutrition_recalculation(
    p_job_id uuid,
    p_amount numeric,
    p_basis_source text,
    p_basis_reference text
) RETURNS boolean
LANGUAGE plpgsql SECURITY INVOKER SET search_path FROM CURRENT AS $$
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
$$;

REVOKE EXECUTE ON FUNCTION
    begin_meal_save(bigint, uuid, text, boolean),
    finish_meal_save(bigint, uuid, bigint[]),
    get_meal_save_result(bigint, uuid),
    apply_nutrition_recalculation(uuid, numeric, text, text)
FROM PUBLIC;

-- Never include these tables in the legacy database role's blanket grants.
DO $secure$
DECLARE
    t text;
    r text;
BEGIN
    FOREACH t IN ARRAY ARRAY['consent_records', 'member_profile_state', 'evaluation_runs', 'event_log', 'ai_call_log', 'meal_drafts', 'meal_draft_items', 'meal_save_requests', 'meal_intake_state', 'meal_save_results', 'nutrition_intake_status', 'nutrition_recalc_jobs', 'member_meal_skips', 'meal_reminder_settings', 'meal_reminders', 'meal_reminder_deliveries', 'inventory_restore_offers', 'inventory_restore_items'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('REVOKE ALL ON TABLE %I FROM PUBLIC', t);
        FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role','kini_app'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
                EXECUTE format('REVOKE ALL ON TABLE %I FROM %I', t, r);
            END IF;
        END LOOP;
    END LOOP;
    FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role','kini_app'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('REVOKE EXECUTE ON FUNCTION begin_meal_save(bigint, uuid, text, boolean), finish_meal_save(bigint, uuid, bigint[]), get_meal_save_result(bigint, uuid), apply_nutrition_recalculation(uuid, numeric, text, text) FROM %I', r);
        END IF;
    END LOOP;
END
$secure$;
