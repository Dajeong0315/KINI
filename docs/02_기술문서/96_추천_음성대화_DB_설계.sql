-- TBL-VOICE-01~03 / USER-85 / FR-166, FR-191 / NFR-012, NFR-032.
-- Executable design reference, NOT a registered/applied migration.
-- Prerequisite: LG_KINI greenfield tables and the existing kini_app role.
-- Run only in a disposable rehearsal DB until a versioned migration is prepared.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

-- No login or membership is granted here. A scheduler identity must receive
-- this tenant-scoped role explicitly before retention can be enabled.
CREATE ROLE kini_voice_retention NOLOGIN NOSUPERUSER NOBYPASSRLS;
GRANT USAGE ON SCHEMA kini_private TO kini_voice_retention;

CREATE TABLE kini_private.conversation_sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL REFERENCES kini_private.accounts(id) ON DELETE CASCADE,
    purpose text NOT NULL DEFAULT 'recommendation' CHECK (purpose = 'recommendation'),
    source_recommendation_id uuid,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','ended','expired')),
    current_revision integer NOT NULL DEFAULT 0 CHECK (current_revision >= 0),
    storage_notice_version text NOT NULL CHECK (length(btrim(storage_notice_version)) BETWEEN 1 AND 80),
    retention_policy_version text NOT NULL DEFAULT 'voice-text-30d-v1'
        CHECK (retention_policy_version = 'voice-text-30d-v1'),
    started_at timestamptz NOT NULL DEFAULT now(),
    last_activity_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    UNIQUE (account_id,id),
    FOREIGN KEY (account_id,source_recommendation_id)
        REFERENCES kini_private.recommendations(account_id,id)
        ON DELETE SET NULL (source_recommendation_id),
    CHECK (last_activity_at >= started_at),
    CHECK ((status = 'active') = (ended_at IS NULL)),
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

CREATE TABLE kini_private.conversation_turns (
    id uuid PRIMARY KEY,
    account_id uuid NOT NULL,
    session_id uuid NOT NULL,
    base_revision integer NOT NULL CHECK (base_revision >= 0),
    revision integer NOT NULL CHECK (revision = base_revision + 1),
    action text NOT NULL CHECK (action IN ('refine','confirm','cancel','end')),
    parser_type text CHECK (parser_type IN ('rule','ollama')),
    parser_version text CHECK (length(btrim(parser_version)) BETWEEN 1 AND 160),
    extracted_changes jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(extracted_changes) = 'object'),
    changed_fields jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(changed_fields) = 'array'),
    conditions_before jsonb NOT NULL CHECK (jsonb_typeof(conditions_before) = 'object'),
    conditions_after jsonb NOT NULL CHECK (jsonb_typeof(conditions_after) = 'object'),
    interpretation_status text NOT NULL
        CHECK (interpretation_status IN ('success','clarification_required','failed','not_applicable')),
    decision_status text NOT NULL
        CHECK (decision_status IN ('proposed','confirmed','cancelled','not_applicable')),
    reason_code text CHECK (reason_code ~ '^[a-z][a-z0-9_]{0,79}$'),
    confirmed_turn_id uuid,
    result_recommendation_id uuid,
    execution_status text NOT NULL DEFAULT 'not_requested'
        CHECK (execution_status IN ('not_requested','processing','succeeded','failed','unknown')),
    payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    UNIQUE (account_id,session_id,id),
    UNIQUE (session_id,revision),
    FOREIGN KEY (account_id,session_id)
        REFERENCES kini_private.conversation_sessions(account_id,id) ON DELETE CASCADE,
    FOREIGN KEY (account_id,session_id,confirmed_turn_id)
        REFERENCES kini_private.conversation_turns(account_id,session_id,id)
        ON DELETE SET NULL (confirmed_turn_id),
    FOREIGN KEY (account_id,result_recommendation_id)
        REFERENCES kini_private.recommendations(account_id,id)
        ON DELETE SET NULL (result_recommendation_id),
    CHECK (confirmed_turn_id IS NULL OR (action = 'confirm' AND confirmed_turn_id <> id)),
    CHECK ((action = 'confirm') = (decision_status = 'confirmed')),
    CHECK (action = 'confirm' OR (execution_status = 'not_requested' AND result_recommendation_id IS NULL)),
    CHECK (execution_status <> 'succeeded' OR action = 'confirm'),
    CHECK ((parser_type IS NULL) = (parser_version IS NULL)),
    CHECK (action = 'refine' OR (parser_type IS NULL AND interpretation_status = 'not_applicable')),
    CHECK (interpretation_status NOT IN ('failed','clarification_required') OR reason_code IS NOT NULL),
    CHECK (expires_at = created_at + interval '720 hours')
);

CREATE TABLE kini_private.conversation_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL,
    session_id uuid NOT NULL,
    turn_id uuid NOT NULL,
    sequence_no bigint NOT NULL CHECK (sequence_no > 0),
    role text NOT NULL CHECK (role IN ('user','assistant')),
    input_mode text NOT NULL CHECK (input_mode IN ('voice','text','system')),
    content text NOT NULL CHECK (length(btrim(content)) BETWEEN 1 AND 2000),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    UNIQUE (session_id,sequence_no),
    UNIQUE (turn_id,role),
    FOREIGN KEY (account_id,session_id,turn_id)
        REFERENCES kini_private.conversation_turns(account_id,session_id,id) ON DELETE CASCADE,
    CHECK ((role = 'assistant') = (input_mode = 'system')),
    CHECK (expires_at >= created_at)
);

CREATE INDEX voice_sessions_account_time_idx ON kini_private.conversation_sessions(account_id,started_at DESC);
CREATE INDEX voice_sessions_source_idx ON kini_private.conversation_sessions(account_id,source_recommendation_id)
    WHERE source_recommendation_id IS NOT NULL;
CREATE INDEX voice_turns_account_session_idx ON kini_private.conversation_turns(account_id,session_id,revision);
CREATE INDEX voice_turns_confirmed_idx ON kini_private.conversation_turns(account_id,session_id,confirmed_turn_id)
    WHERE confirmed_turn_id IS NOT NULL;
CREATE INDEX voice_turns_result_idx ON kini_private.conversation_turns(account_id,result_recommendation_id)
    WHERE result_recommendation_id IS NOT NULL;
CREATE INDEX voice_turns_expiry_idx ON kini_private.conversation_turns(account_id,expires_at);
CREATE INDEX voice_messages_parent_idx ON kini_private.conversation_messages(account_id,session_id,turn_id);

-- Minimal structural checks. Pydantic remains responsible for field types,
-- ingredient canonicalization, safety restrictions and snapshot merge semantics.
CREATE FUNCTION kini_private.voice_condition_keys_valid(value jsonb, patch boolean)
RETURNS boolean LANGUAGE sql IMMUTABLE SECURITY INVOKER SET search_path = pg_catalog AS $$
    SELECT jsonb_typeof(value) = 'object' AND NOT EXISTS (
        SELECT 1 FROM jsonb_object_keys(value) AS k(key)
        WHERE NOT (key = ANY (
            CASE WHEN patch THEN ARRAY['clarification','cook_time_limit_minutes','purchase_allowed',
                'required_ingredients','featured_ingredients','excluded_ingredients','nutrition_focus']
            ELSE ARRAY['household_id','participant_ids','meal_type','cook_time_limit_minutes','purchase_allowed',
                'desired_menu','required_ingredients','featured_ingredients','excluded_ingredients','nutrition_focus',
                'excluded_recipe_ids','excluded_catalog_recipe_ids','inventory_recipe_external_id'] END
        ))
    );
$$;

CREATE FUNCTION kini_private.guard_voice_record() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, kini_private AS $$
DECLARE parent_turn kini_private.conversation_turns; old_proposal kini_private.conversation_turns;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.account_id IS DISTINCT FROM OLD.account_id THEN
            RAISE EXCEPTION 'voice_identity_is_immutable' USING ERRCODE = '23514';
        END IF;
        IF TG_TABLE_NAME = 'conversation_turns' AND
            (to_jsonb(NEW) - ARRAY['execution_status','result_recommendation_id','confirmed_turn_id']) IS DISTINCT FROM
            (to_jsonb(OLD) - ARRAY['execution_status','result_recommendation_id','confirmed_turn_id']) THEN
            RAISE EXCEPTION 'voice_turn_is_immutable' USING ERRCODE = '23514';
        END IF;
        IF TG_TABLE_NAME = 'conversation_messages' THEN
            RAISE EXCEPTION 'voice_message_is_immutable' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF TG_TABLE_NAME = 'conversation_turns' THEN
        IF TG_OP = 'INSERT' THEN
            NEW.created_at := clock_timestamp();
            NEW.expires_at := NEW.created_at + interval '720 hours';
            IF NEW.action = 'confirm' THEN
                SELECT * INTO old_proposal FROM kini_private.conversation_turns
                    WHERE account_id = NEW.account_id AND session_id = NEW.session_id
                    AND id = NEW.confirmed_turn_id;
                IF NOT FOUND OR old_proposal.decision_status <> 'proposed'
                    OR old_proposal.interpretation_status <> 'success'
                    OR old_proposal.revision <> NEW.base_revision
                    OR old_proposal.expires_at <= clock_timestamp()
                    OR NEW.conditions_before IS DISTINCT FROM old_proposal.conditions_after
                    OR NEW.conditions_after IS DISTINCT FROM old_proposal.conditions_after THEN
                    RAISE EXCEPTION 'voice_confirmation_requires_current_proposal' USING ERRCODE = '23514';
                END IF;
            END IF;
        END IF;
        IF NOT kini_private.voice_condition_keys_valid(NEW.extracted_changes,true)
            OR NOT kini_private.voice_condition_keys_valid(NEW.conditions_before,false)
            OR NOT kini_private.voice_condition_keys_valid(NEW.conditions_after,false)
            OR EXISTS (SELECT 1 FROM jsonb_array_elements(NEW.changed_fields) AS f(value)
                WHERE jsonb_typeof(value) <> 'string' OR value #>> '{}' NOT IN
                ('cook_time_limit_minutes','purchase_allowed','required_ingredients','featured_ingredients','excluded_ingredients',
                 'nutrition_focus','excluded_recipe_ids','excluded_catalog_recipe_ids')) THEN
            RAISE EXCEPTION 'voice_condition_field_not_allowed' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'conversation_messages' THEN
        SELECT * INTO parent_turn FROM kini_private.conversation_turns
            WHERE account_id = NEW.account_id AND session_id = NEW.session_id AND id = NEW.turn_id;
        IF NOT FOUND OR parent_turn.expires_at <= clock_timestamp() THEN
            RAISE EXCEPTION 'voice_turn_missing_or_expired' USING ERRCODE = '23514';
        END IF;
        NEW.created_at := clock_timestamp();
        NEW.expires_at := parent_turn.expires_at;
    END IF;
    RETURN NEW;
END;
$$;

DO $security$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['conversation_sessions','conversation_turns','conversation_messages'] LOOP
        EXECUTE format('ALTER TABLE kini_private.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE kini_private.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('REVOKE ALL ON kini_private.%I FROM PUBLIC, anon, authenticated, service_role', relation);
        EXECUTE format('CREATE POLICY voice_account_read ON kini_private.%I FOR SELECT TO kini_app
            USING (account_id = nullif(current_setting(''kini.account_id'',true),'''')::uuid %s)', relation,
            CASE WHEN relation = 'conversation_sessions' THEN '' ELSE 'AND expires_at > statement_timestamp()' END);
        EXECUTE format('CREATE POLICY voice_account_insert ON kini_private.%I FOR INSERT TO kini_app
            WITH CHECK (account_id = nullif(current_setting(''kini.account_id'',true),'''')::uuid)', relation);
        EXECUTE format('CREATE POLICY voice_account_update ON kini_private.%I FOR UPDATE TO kini_app
            USING (account_id = nullif(current_setting(''kini.account_id'',true),'''')::uuid)
            WITH CHECK (account_id = nullif(current_setting(''kini.account_id'',true),'''')::uuid)', relation);
        EXECUTE format('CREATE POLICY voice_account_delete ON kini_private.%I FOR DELETE TO kini_app
            USING (account_id = nullif(current_setting(''kini.account_id'',true),'''')::uuid)', relation);
        EXECUTE format('GRANT SELECT, INSERT, DELETE ON kini_private.%I TO kini_app', relation);
        EXECUTE format('GRANT SELECT, DELETE ON kini_private.%I TO kini_voice_retention', relation);
        EXECUTE format('CREATE POLICY voice_retention_scope ON kini_private.%I FOR ALL TO kini_voice_retention
            USING (account_id = nullif(current_setting(''kini.account_id'',true),'''')::uuid)
            WITH CHECK (account_id = nullif(current_setting(''kini.account_id'',true),'''')::uuid)', relation);
        EXECUTE format('CREATE TRIGGER voice_record_guard BEFORE INSERT OR UPDATE ON kini_private.%I
            FOR EACH ROW EXECUTE FUNCTION kini_private.guard_voice_record()', relation);
    END LOOP;
END;
$security$;
GRANT UPDATE (status,current_revision,last_activity_at,ended_at)
    ON kini_private.conversation_sessions TO kini_app;
GRANT UPDATE (execution_status,result_recommendation_id) ON kini_private.conversation_turns TO kini_app;
REVOKE ALL ON FUNCTION kini_private.guard_voice_record(), kini_private.voice_condition_keys_valid(jsonb,boolean)
    FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION kini_private.guard_voice_record(), kini_private.voice_condition_keys_valid(jsonb,boolean)
    TO kini_app, kini_voice_retention;

COMMENT ON TABLE kini_private.conversation_sessions IS 'TBL-VOICE-01: recommendation-only v1; no automatic resume or execution.';
COMMENT ON TABLE kini_private.conversation_turns IS 'TBL-VOICE-02: validated patches and snapshots, 720h retention; never a durable execution queue.';
COMMENT ON TABLE kini_private.conversation_messages IS 'TBL-VOICE-03: user text and displayed assistant answer, expiry inherited from turn; no raw audio.';
COMMIT;
