-- Eight-table target. Run only inside the explicit cutover transaction.
CREATE SCHEMA kini_private AUTHORIZATION kini_migrator;
SET LOCAL ROLE kini_migrator;
SET LOCAL search_path = kini_private, pg_catalog;

CREATE FUNCTION json_shape(v jsonb, shape text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
 SELECT v IS NOT NULL AND jsonb_typeof(v) = shape;
$$;

CREATE FUNCTION finite_nonnegative(v numeric) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
 SELECT v IS NOT NULL AND v >= 0 AND v < 'Infinity'::numeric;
$$;

CREATE TABLE accounts (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 login_name text NOT NULL CHECK (login_name = btrim(login_name) AND length(login_name) BETWEEN 1 AND 100),
 password_hash text NOT NULL CHECK (length(password_hash) >= 20),
 household_name text NOT NULL CHECK (length(btrim(household_name)) BETWEEN 1 AND 100),
 settings jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(settings,'object')),
 consents jsonb NOT NULL DEFAULT '[]' CHECK (json_shape(consents,'array')),
 active boolean NOT NULL DEFAULT true,
 auth_version integer NOT NULL DEFAULT 1 CHECK (auth_version > 0),
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK (updated_at >= created_at)
);
CREATE UNIQUE INDEX accounts_login_name_uq ON accounts(lower(login_name));

CREATE TABLE members (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
 age integer NOT NULL CHECK (age BETWEEN 0 AND 150),
 profile jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(profile,'object')),
 allergy_status text NOT NULL DEFAULT 'unknown' CHECK (allergy_status IN ('unknown','none','declared')),
 allergies jsonb NOT NULL DEFAULT '[]' CHECK (json_shape(allergies,'array')),
 preferences jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(preferences,'object')),
 nutrition_targets jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(nutrition_targets,'object')),
 reminder_settings jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(reminder_settings,'object')),
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(account_id,id),
 CHECK (updated_at >= created_at),
 CHECK ((allergy_status='declared' AND jsonb_array_length(allergies)>0)
     OR (allergy_status IN ('unknown','none') AND jsonb_array_length(allergies)=0))
);

CREATE TABLE inventory_items (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 ingredient_id text CHECK (length(btrim(ingredient_id)) BETWEEN 1 AND 160),
 name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 160),
 quantity numeric NOT NULL CHECK (finite_nonnegative(quantity)),
 unit text NOT NULL CHECK (length(btrim(unit)) BETWEEN 1 AND 24),
 weight_info jsonb NOT NULL DEFAULT '{"status":"unknown","grams":null}' CHECK (json_shape(weight_info,'object')),
 expires_on date,
 storage_location text CHECK (length(btrim(storage_location)) BETWEEN 1 AND 80),
 received_at timestamptz,
 opened_at timestamptz,
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(account_id,id)
);
CREATE INDEX inventory_account_expiry_idx ON inventory_items(account_id,expires_on);

CREATE TABLE recommendations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 request_key uuid NOT NULL,
 participant_ids jsonb NOT NULL CHECK (json_shape(participant_ids,'array') AND jsonb_array_length(participant_ids)>0),
 conditions jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(conditions,'object')),
 candidates jsonb NOT NULL DEFAULT '[]' CHECK (json_shape(candidates,'array')),
 selected_candidate_id uuid,
 status text NOT NULL DEFAULT 'processing' CHECK (status IN ('processing','completed','failed')),
 created_at timestamptz NOT NULL DEFAULT now(),
 completed_at timestamptz,
 UNIQUE(account_id,id),
 UNIQUE(account_id,request_key),
 CHECK ((status='processing')=(completed_at IS NULL)),
 CHECK (completed_at IS NULL OR completed_at >= created_at),
 CHECK (selected_candidate_id IS NULL OR status='completed')
);
CREATE INDEX recommendations_account_time_idx ON recommendations(account_id,created_at DESC);

CREATE TABLE cooking_sessions (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 recommendation_id uuid,
 recipe_ref jsonb NOT NULL CHECK (json_shape(recipe_ref,'object')),
 menu_name text NOT NULL CHECK (length(btrim(menu_name)) BETWEEN 1 AND 160),
 planned_servings numeric CHECK (planned_servings IS NULL OR (finite_nonnegative(planned_servings) AND planned_servings>0)),
 ingredients jsonb NOT NULL DEFAULT '[]' CHECK (json_shape(ingredients,'array')),
 current_step integer NOT NULL DEFAULT 1 CHECK (current_step>0),
 status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','completed','cancelled')),
 revision integer NOT NULL DEFAULT 1 CHECK (revision>0),
 started_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 completed_at timestamptz,
 UNIQUE(account_id,id),
 FOREIGN KEY(account_id,recommendation_id) REFERENCES recommendations(account_id,id),
 CHECK ((status IN ('completed','cancelled'))=(completed_at IS NOT NULL)),
 CHECK (updated_at >= started_at),
 CHECK (completed_at IS NULL OR completed_at >= started_at)
);

CREATE TABLE inventory_events (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 request_key uuid NOT NULL,
 payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
 event_type text NOT NULL CHECK (event_type IN ('stock_in','stock_out','adjust','cooking','restore')),
 source text NOT NULL CHECK (source IN ('manual','vision','cooking','migration')),
 status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','applied','rejected')),
 cooking_session_id uuid,
 items jsonb NOT NULL CHECK (json_shape(items,'array') AND jsonb_array_length(items)>0),
 created_at timestamptz NOT NULL DEFAULT now(),
 applied_at timestamptz,
 UNIQUE(account_id,id),
 UNIQUE(account_id,request_key),
 FOREIGN KEY(account_id,cooking_session_id) REFERENCES cooking_sessions(account_id,id),
 CHECK ((status='applied')=(applied_at IS NOT NULL)),
 CHECK (applied_at IS NULL OR applied_at >= created_at),
 CHECK (event_type NOT IN ('cooking','restore') OR cooking_session_id IS NOT NULL)
);
CREATE UNIQUE INDEX inventory_one_cooking_deduction_uq ON inventory_events(cooking_session_id)
 WHERE event_type='cooking' AND status='applied';
CREATE INDEX inventory_events_account_time_idx ON inventory_events(account_id,created_at DESC);

CREATE TABLE meals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 member_id uuid NOT NULL,
 meal_date date NOT NULL,
 meal_slot text NOT NULL CHECK (meal_slot IN ('breakfast','lunch','dinner')),
 status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','confirmed','skipped')),
 items jsonb NOT NULL DEFAULT '[]' CHECK (json_shape(items,'array')),
 feedback jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(feedback,'object')),
 save_request_key uuid,
 payload_hash text CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
 revision integer NOT NULL DEFAULT 1 CHECK (revision>0),
 confirmed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(account_id,id),
 FOREIGN KEY(account_id,member_id) REFERENCES members(account_id,id) ON DELETE CASCADE,
 UNIQUE(account_id,member_id,meal_date,meal_slot),
 UNIQUE(account_id,save_request_key,member_id),
 CHECK ((status='draft')=(confirmed_at IS NULL)),
 CHECK (status<>'skipped' OR jsonb_array_length(items)=0),
 CHECK (status<>'confirmed' OR jsonb_array_length(items)>0),
 CHECK ((save_request_key IS NULL)=(payload_hash IS NULL)),
 CHECK (status='draft' OR save_request_key IS NOT NULL),
 CHECK (updated_at >= created_at),
 CHECK (confirmed_at IS NULL OR confirmed_at >= created_at)
);
CREATE INDEX meals_account_date_idx ON meals(account_id,meal_date DESC);

CREATE TABLE operation_logs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid REFERENCES accounts(id) ON DELETE CASCADE,
 member_id uuid,
 category text NOT NULL CHECK (category IN ('workflow','ai','reminder','evaluation','nutrition_recalc','migration')),
 event_name text NOT NULL CHECK (event_name ~ '^[a-z][a-z0-9_]{0,79}$'),
 correlation_id uuid NOT NULL DEFAULT gen_random_uuid(),
 dedupe_key text CHECK (length(dedupe_key) BETWEEN 1 AND 200),
 status text NOT NULL CHECK (status IN ('pending','processing','success','failed','suppressed','snoozed','declined','cancelled')),
 duration_ms integer CHECK (duration_ms>=0),
 details jsonb NOT NULL DEFAULT '{}' CHECK (json_shape(details,'object')),
 scheduled_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(account_id,member_id) REFERENCES members(account_id,id) ON DELETE CASCADE,
 CHECK (member_id IS NULL OR account_id IS NOT NULL),
 CHECK (updated_at >= created_at)
);
CREATE UNIQUE INDEX operation_logs_dedupe_uq ON operation_logs(account_id,category,dedupe_key) NULLS NOT DISTINCT
 WHERE dedupe_key IS NOT NULL;
CREATE INDEX operation_logs_due_idx ON operation_logs(scheduled_at)
 WHERE status IN ('pending','snoozed');
CREATE INDEX operation_logs_account_time_idx ON operation_logs(account_id,created_at DESC);

COMMENT ON TABLE accounts IS 'One login account is one household. No per-device session storage in v2.';
COMMENT ON TABLE members IS 'Household profiles without separate login credentials.';
COMMENT ON TABLE inventory_items IS 'Current stock. Preserve entered units; unknown or estimated grams are explicit.';
COMMENT ON TABLE inventory_events IS 'Immutable applied inventory journal; balance updates require one server transaction.';
COMMENT ON TABLE recommendations IS 'Household-specific request, participants and public recipe references.';
COMMENT ON TABLE cooking_sessions IS 'Applied ingredient snapshot for one cooking session, not public recipe master data.';
COMMENT ON TABLE meals IS 'One profile per date and meal slot; menus and nutrient snapshots are structured JSON.';
COMMENT ON TABLE operation_logs IS 'Typed metadata only; no passwords, tokens, raw conversations, prompts or AI responses.';
