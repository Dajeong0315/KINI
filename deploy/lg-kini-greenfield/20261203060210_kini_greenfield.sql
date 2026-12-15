-- LG_KINI greenfield database. Apply only to a fresh KINI project.
CREATE SCHEMA kini_private;
CREATE SCHEMA sources;
SET LOCAL search_path = pg_catalog;

CREATE TABLE sources.registry (
    code text PRIMARY KEY,
    name text NOT NULL,
    documentation_url text NOT NULL,
    rights_status text NOT NULL CHECK (rights_status IN ('approved','review_required','internal')),
    rights_reference text
);
CREATE TABLE sources.releases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_code text NOT NULL REFERENCES sources.registry(code),
    source_revision text NOT NULL,
    status text NOT NULL CHECK (status IN ('staging','validated','published','retired')),
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    import_reference text NOT NULL,
    UNIQUE (source_code, source_revision),
    UNIQUE (id, source_code, status),
    CHECK (status <> 'published' OR published_at IS NOT NULL)
);
CREATE TABLE sources.active_data_releases (
    source_code text PRIMARY KEY REFERENCES sources.registry(code),
    release_id uuid NOT NULL,
    release_status text NOT NULL DEFAULT 'published' CHECK (release_status = 'published'),
    cache_version integer NOT NULL DEFAULT 1 CHECK (cache_version > 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (release_id, source_code, release_status)
        REFERENCES sources.releases(id, source_code, status)
);
CREATE TABLE sources.source_records (
    release_id uuid NOT NULL REFERENCES sources.releases(id),
    external_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('ingredient','recipe','food','conversion')),
    payload_json jsonb NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
    payload_sha256 text CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (release_id, external_id)
);
CREATE TABLE sources.evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    release_id uuid NOT NULL,
    external_id text NOT NULL,
    field_name text NOT NULL,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    FOREIGN KEY (release_id, external_id) REFERENCES sources.source_records(release_id, external_id),
    UNIQUE (release_id, external_id, field_name)
);

CREATE TABLE public.ingredients (
    id text PRIMARY KEY,
    name text NOT NULL UNIQUE,
    category text NOT NULL,
    nutrition jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(nutrition) = 'object'),
    details jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(details) = 'object'),
    storage_type text NOT NULL DEFAULT 'unknown'
        CHECK (storage_type IN ('ambient','refrigerated','frozen','unknown')),
    dietary_fiber_g numeric CHECK (dietary_fiber_g >= 0 AND dietary_fiber_g < 'Infinity'::numeric)
);
CREATE TABLE public.recipes (
    id text PRIMARY KEY,
    name text NOT NULL,
    category text NOT NULL,
    cuisine text CHECK (cuisine IN ('korean','western','chinese','japanese','other')),
    nutrition jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(nutrition) = 'object'),
    ingredients jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(ingredients) = 'array'),
    cooking jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(cooking) = 'object'),
    release_id uuid,
    external_id text,
    servings numeric CHECK (servings > 0 AND servings < 'Infinity'::numeric),
    cook_time_minutes integer CHECK (cook_time_minutes > 0),
    estimated_cook_time_minutes integer CHECK (estimated_cook_time_minutes > 0),
    cook_time_status text,
    cooking_steps jsonb CHECK (jsonb_typeof(cooking_steps) = 'array'),
    ingredients_text text,
    image_url text,
    CHECK ((release_id IS NULL) = (external_id IS NULL)),
    UNIQUE (release_id, external_id),
    FOREIGN KEY (release_id, external_id) REFERENCES sources.source_records(release_id, external_id)
);
CREATE TABLE public.foods (
    release_id uuid NOT NULL,
    external_id text NOT NULL,
    kind text NOT NULL DEFAULT 'food' CHECK (kind = 'food'),
    name text NOT NULL,
    category text,
    basis_amount numeric NOT NULL CHECK (basis_amount > 0 AND basis_amount < 'Infinity'::numeric),
    basis_unit text NOT NULL CHECK (btrim(basis_unit) <> ''),
    energy_kcal numeric CHECK (energy_kcal >= 0 AND energy_kcal < 'Infinity'::numeric),
    protein_g numeric CHECK (protein_g >= 0 AND protein_g < 'Infinity'::numeric),
    carbohydrate_g numeric CHECK (carbohydrate_g >= 0 AND carbohydrate_g < 'Infinity'::numeric),
    fat_g numeric CHECK (fat_g >= 0 AND fat_g < 'Infinity'::numeric),
    sodium_mg numeric CHECK (sodium_mg >= 0 AND sodium_mg < 'Infinity'::numeric),
    sugar_g numeric CHECK (sugar_g >= 0 AND sugar_g < 'Infinity'::numeric),
    dietary_fiber_g numeric CHECK (dietary_fiber_g >= 0 AND dietary_fiber_g < 'Infinity'::numeric),
    PRIMARY KEY (release_id, external_id),
    FOREIGN KEY (release_id, external_id) REFERENCES sources.source_records(release_id, external_id)
);
CREATE TABLE public.recipe_ingredients (
    recipe_id text NOT NULL REFERENCES public.recipes(id) ON DELETE CASCADE,
    line_no bigint NOT NULL CHECK (line_no > 0),
    ingredient_id text REFERENCES public.ingredients(id),
    ingredient_name text,
    original_text text,
    quantity numeric CHECK (quantity >= 0 AND quantity < 'Infinity'::numeric),
    unit text,
    quantity_g numeric CHECK (quantity_g >= 0 AND quantity_g < 'Infinity'::numeric),
    mapping_status text,
    PRIMARY KEY (recipe_id, line_no)
);
CREATE INDEX recipe_ingredients_ingredient_id_idx ON public.recipe_ingredients (ingredient_id);

CREATE TABLE public.ingredient_conversions (
    ingredient_id text NOT NULL REFERENCES public.ingredients(id) ON DELETE CASCADE,
    rule_no bigint NOT NULL CHECK (rule_no > 0),
    unit_name text NOT NULL CHECK (btrim(unit_name) <> ''),
    basis_quantity numeric NOT NULL CHECK (basis_quantity > 0 AND basis_quantity < 'Infinity'::numeric),
    grams numeric NOT NULL CHECK (grams > 0 AND grams < 'Infinity'::numeric),
    is_estimated boolean,
    is_default boolean,
    source_payload jsonb NOT NULL CHECK (jsonb_typeof(source_payload) = 'object'),
    PRIMARY KEY (ingredient_id, rule_no)
);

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

SET LOCAL search_path = kini_private, pg_catalog;

CREATE FUNCTION valid_recipe_ref(v jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
 SELECT coalesce(jsonb_typeof(v)='object'
 AND jsonb_typeof(v->'source')='string' AND length(btrim(v->>'source')) BETWEEN 1 AND 100
 AND jsonb_typeof(v->'id')='string' AND length(btrim(v->>'id')) BETWEEN 1 AND 160
 AND jsonb_typeof(v->'version')='string' AND length(btrim(v->>'version')) BETWEEN 1 AND 160,false);
$$;

CREATE FUNCTION assert_json(ok boolean, message text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
 IF ok IS DISTINCT FROM true THEN RAISE EXCEPTION USING ERRCODE='23514', MESSAGE=message; END IF;
END;
$$;

CREATE FUNCTION member_belongs(p_account uuid, p_member uuid) RETURNS boolean
LANGUAGE plpgsql SET search_path = kini_private, pg_catalog AS $$
BEGIN
 PERFORM 1 FROM members WHERE account_id=p_account AND id=p_member FOR KEY SHARE;
 RETURN FOUND;
END;
$$;

CREATE FUNCTION validate_private_row() RETURNS trigger
LANGUAGE plpgsql SET search_path = kini_private, pg_catalog AS $$
DECLARE
 v jsonb; n jsonb; e record; stock inventory_items%ROWTYPE;
 ids text[]; line_ids text[]; ranks integer[]; unit_name text;
BEGIN
 IF TG_OP='UPDATE' THEN
  PERFORM assert_json(NEW.id=OLD.id,'id_is_immutable');
  IF TG_TABLE_NAME<>'accounts' THEN
   PERFORM assert_json(NEW.account_id IS NOT DISTINCT FROM OLD.account_id,'account_id_is_immutable');
  END IF;
  IF TG_TABLE_NAME IN ('members','accounts','inventory_items','cooking_sessions','meals','operation_logs') THEN
   NEW.updated_at:=clock_timestamp();
  END IF;
 END IF;

 IF TG_TABLE_NAME='accounts' THEN
  IF TG_OP='UPDATE' THEN
   PERFORM assert_json(NEW.auth_version>=OLD.auth_version,'auth_version_cannot_decrease');
  END IF;
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.consents) LOOP
   PERFORM assert_json(jsonb_typeof(v)='object' AND v->>'purpose' IN ('service','evaluation','ai_processing')
    AND jsonb_typeof(v->'version')='string' AND length(btrim(v->>'version'))>0
    AND v->>'decision' IN ('granted','withdrawn')
    AND jsonb_typeof(v->'decided_at')='string','invalid_consent');
   PERFORM (v->>'decided_at')::timestamptz;
  END LOOP;

 ELSIF TG_TABLE_NAME='members' THEN
  ids:=ARRAY[]::text[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.allergies) LOOP
   PERFORM assert_json(jsonb_typeof(v)='string' AND length(btrim(v#>>'{}')) BETWEEN 1 AND 100
    AND NOT ((v#>>'{}')=ANY(ids)),'invalid_or_duplicate_allergy');
   ids:=array_append(ids,v#>>'{}');
  END LOOP;
  FOR e IN SELECT * FROM jsonb_each(NEW.nutrition_targets) LOOP
   PERFORM assert_json(e.key IN ('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g','dietary_fiber_g')
    AND jsonb_typeof(e.value)='object' AND jsonb_typeof(e.value->'amount')='number'
    AND jsonb_typeof(e.value->'source')='string','invalid_nutrition_target');
   PERFORM assert_json(finite_nonnegative((e.value->>'amount')::numeric),'invalid_nutrition_target_amount');
   unit_name:=CASE e.key WHEN 'energy_kcal' THEN 'kcal' WHEN 'sodium_mg' THEN 'mg' ELSE 'g' END;
   PERFORM assert_json(e.value->>'unit'=unit_name,'invalid_nutrition_target_unit');
  END LOOP;
  FOR e IN SELECT * FROM jsonb_each(NEW.reminder_settings) LOOP
   PERFORM assert_json(e.key IN ('breakfast','lunch','dinner') AND jsonb_typeof(e.value)='object'
    AND jsonb_typeof(e.value->'enabled')='boolean'
    AND jsonb_typeof(e.value->'time')='string','invalid_reminder_setting');
   PERFORM (e.value->>'time')::time;
  END LOOP;
  FOREACH unit_name IN ARRAY ARRAY['food','health_constraints'] LOOP
   IF NEW.preferences ? unit_name THEN
    PERFORM assert_json(jsonb_typeof(NEW.preferences->unit_name)='array','invalid_preference_list');
    FOR v IN SELECT value FROM jsonb_array_elements(NEW.preferences->unit_name) LOOP
     PERFORM assert_json(jsonb_typeof(v)='object' AND jsonb_typeof(v->'kind')='string'
      AND jsonb_typeof(v->'value')='string' AND length(btrim(v->>'kind'))>0
      AND length(btrim(v->>'value'))>0,'invalid_preference_item');
    END LOOP;
   END IF;
  END LOOP;

 ELSIF TG_TABLE_NAME='inventory_items' THEN
  PERFORM assert_json(NEW.weight_info->>'status' IN ('unknown','exact','estimated'),'invalid_weight_status');
  IF NEW.weight_info->>'status'='unknown' THEN
   PERFORM assert_json(NEW.weight_info->'grams'='null'::jsonb,'unknown_weight_must_be_null');
  ELSE
   PERFORM assert_json(jsonb_typeof(NEW.weight_info->'grams')='number'
    AND finite_nonnegative((NEW.weight_info->>'grams')::numeric),'invalid_weight');
   PERFORM assert_json(jsonb_typeof(NEW.weight_info->'source')='string'
    AND length(btrim(NEW.weight_info->>'source'))>0,'weight_source_required');
  END IF;

 ELSIF TG_TABLE_NAME='recommendations' THEN
  ids:=ARRAY[]::text[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.participant_ids) LOOP
   PERFORM assert_json(jsonb_typeof(v)='string' AND NOT ((v#>>'{}')=ANY(ids)),'duplicate_or_invalid_participant');
   PERFORM assert_json(member_belongs(NEW.account_id,(v#>>'{}')::uuid),'participant_account_mismatch');
   ids:=array_append(ids,v#>>'{}');
  END LOOP;
  ids:=ARRAY[]::text[]; ranks:=ARRAY[]::integer[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.candidates) LOOP
   PERFORM assert_json(jsonb_typeof(v)='object' AND jsonb_typeof(v->'id')='string'
    AND jsonb_typeof(v->'rank')='number' AND (v->>'rank')::integer>0
    AND valid_recipe_ref(v->'recipe_ref'),'invalid_recommendation_candidate');
   PERFORM (v->>'id')::uuid;
   PERFORM assert_json(NOT ((v->>'id')=ANY(ids)) AND NOT ((v->>'rank')::integer=ANY(ranks)),
    'duplicate_candidate_or_rank');
   ids:=array_append(ids,v->>'id'); ranks:=array_append(ranks,(v->>'rank')::integer);
  END LOOP;
  PERFORM assert_json(NEW.selected_candidate_id IS NULL OR NEW.selected_candidate_id::text=ANY(ids),
   'selected_candidate_missing');
  PERFORM assert_json(NEW.status<>'completed' OR cardinality(ids)>0,'completed_recommendation_requires_candidates');

 ELSIF TG_TABLE_NAME='cooking_sessions' THEN
  PERFORM assert_json(valid_recipe_ref(NEW.recipe_ref),'invalid_recipe_reference');
  IF NEW.recommendation_id IS NOT NULL THEN
   PERFORM 1 FROM recommendations r CROSS JOIN LATERAL jsonb_array_elements(r.candidates) x
    WHERE r.account_id=NEW.account_id AND r.id=NEW.recommendation_id AND r.status='completed'
     AND x->'recipe_ref'=NEW.recipe_ref FOR KEY SHARE OF r;
   PERFORM assert_json(FOUND,'cooking_recipe_not_in_recommendation');
  END IF;
  IF TG_OP='UPDATE' AND NEW.ingredients IS DISTINCT FROM OLD.ingredients THEN
   PERFORM assert_json(NEW.revision=OLD.revision+1,'cooking_revision_must_increment');
  END IF;
  ids:=ARRAY[]::text[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.ingredients) LOOP
   PERFORM assert_json(jsonb_typeof(v)='object' AND jsonb_typeof(v->'id')='string'
    AND jsonb_typeof(v->'name')='string' AND length(btrim(v->>'name'))>0
    AND jsonb_typeof(v->'quantity')='number' AND finite_nonnegative((v->>'quantity')::numeric)
    AND jsonb_typeof(v->'unit')='string' AND length(btrim(v->>'unit'))>0,'invalid_cooking_ingredient');
   PERFORM (v->>'id')::uuid;
   PERFORM assert_json(NOT ((v->>'id')=ANY(ids)),'duplicate_cooking_ingredient');
   ids:=array_append(ids,v->>'id');
  END LOOP;

 ELSIF TG_TABLE_NAME='inventory_events' THEN
  PERFORM pg_advisory_xact_lock(hashtextextended(NEW.account_id::text,81202));
  IF TG_OP='UPDATE' THEN
   PERFORM assert_json(OLD.status='pending','finished_inventory_event_is_immutable');
   PERFORM assert_json(NEW.request_key=OLD.request_key AND NEW.payload_hash=OLD.payload_hash
    AND NEW.event_type=OLD.event_type AND NEW.source=OLD.source
    AND NEW.cooking_session_id IS NOT DISTINCT FROM OLD.cooking_session_id,'event_request_is_immutable');
  END IF;
  ids:=ARRAY[]::text[]; line_ids:=ARRAY[]::text[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.items) LOOP
   PERFORM assert_json(jsonb_typeof(v)='object' AND jsonb_typeof(v->'id')='string'
    AND jsonb_typeof(v->'inventory_item_id')='string' AND jsonb_typeof(v->'delta')='number'
    AND jsonb_typeof(v->'unit')='string','invalid_inventory_event_item');
   PERFORM (v->>'id')::uuid;
   PERFORM assert_json(NOT ((v->>'id')=ANY(line_ids)),'duplicate_inventory_event_line');
   line_ids:=array_append(line_ids,v->>'id');
   PERFORM assert_json(NOT ((v->>'inventory_item_id')=ANY(ids)),'duplicate_stock_in_event');
   ids:=array_append(ids,v->>'inventory_item_id');
   SELECT * INTO stock FROM inventory_items
    WHERE account_id=NEW.account_id AND id=(v->>'inventory_item_id')::uuid FOR UPDATE;
   PERFORM assert_json(FOUND,'event_stock_account_mismatch');
   PERFORM assert_json(v->>'unit'=stock.unit,'event_stock_unit_mismatch');
   PERFORM assert_json((v->>'delta')::numeric > '-Infinity'::numeric
    AND (v->>'delta')::numeric < 'Infinity'::numeric,'invalid_event_delta');
   PERFORM assert_json(NEW.event_type NOT IN ('stock_in','restore') OR (v->>'delta')::numeric>0,'incoming_delta_must_be_positive');
   PERFORM assert_json(NEW.event_type NOT IN ('stock_out','cooking') OR (v->>'delta')::numeric<0,'outgoing_delta_must_be_negative');
   IF NEW.event_type='restore' THEN
    PERFORM assert_json(jsonb_typeof(v->'original_event_id')='string'
     AND jsonb_typeof(v->'original_item_id')='string','restore_source_required');
    -- Serialize restorations against the original journal entry.
    PERFORM 1 FROM inventory_events WHERE account_id=NEW.account_id
     AND id=(v->>'original_event_id')::uuid AND event_type='cooking'
     AND cooking_session_id=NEW.cooking_session_id AND status='applied' FOR UPDATE;
    PERFORM assert_json(FOUND,'restore_source_missing');
    SELECT item INTO n FROM inventory_events e2 CROSS JOIN LATERAL jsonb_array_elements(e2.items) item
     WHERE e2.id=(v->>'original_event_id')::uuid AND item->>'id'=v->>'original_item_id';
    PERFORM assert_json(n IS NOT NULL AND n->>'inventory_item_id'=v->>'inventory_item_id'
     AND n->>'unit'=v->>'unit' AND (v->>'delta')::numeric=-(n->>'delta')::numeric,'restore_must_match_original_deduction');
    IF NEW.status='applied' THEN
     PERFORM assert_json(NOT EXISTS (
      SELECT 1 FROM inventory_events e2 CROSS JOIN LATERAL jsonb_array_elements(e2.items) x
      WHERE e2.account_id=NEW.account_id AND e2.status='applied' AND e2.event_type='restore' AND e2.id<>NEW.id
       AND x->>'original_event_id'=v->>'original_event_id' AND x->>'original_item_id'=v->>'original_item_id'
     ),'deduction_already_restored');
    END IF;
   END IF;
   IF NEW.status='applied' THEN
    PERFORM assert_json(jsonb_typeof(v->'before')='number' AND jsonb_typeof(v->'after')='number'
     AND finite_nonnegative((v->>'before')::numeric) AND finite_nonnegative((v->>'after')::numeric)
     AND (v->>'after')::numeric=(v->>'before')::numeric+(v->>'delta')::numeric
     AND stock.quantity=(v->>'before')::numeric,'event_balance_mismatch');
    UPDATE inventory_items SET quantity=(v->>'after')::numeric,
     weight_info=weight_info || CASE WHEN unit='g' THEN
      jsonb_build_object('status','exact','grams',(v->>'after')::numeric,'source','entered_grams')
     ELSE jsonb_build_object('status','unknown','grams',NULL) END
     WHERE id=stock.id;
   END IF;
  END LOOP;

 ELSIF TG_TABLE_NAME='meals' THEN
  IF TG_OP='UPDATE' THEN
   PERFORM assert_json(NEW.member_id=OLD.member_id,'meal_member_is_immutable');
   IF (NEW.items,NEW.status,NEW.meal_date,NEW.meal_slot) IS DISTINCT FROM (OLD.items,OLD.status,OLD.meal_date,OLD.meal_slot) THEN
    PERFORM assert_json(NEW.revision=OLD.revision+1,'meal_revision_must_increment');
    PERFORM assert_json(NEW.save_request_key IS DISTINCT FROM OLD.save_request_key OR OLD.save_request_key IS NULL,
     'changed_meal_requires_new_request_key');
   END IF;
  END IF;
  ids:=ARRAY[]::text[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.items) LOOP
   PERFORM assert_json(jsonb_typeof(v)='object' AND jsonb_typeof(v->'id')='string'
    AND jsonb_typeof(v->'name')='string' AND length(btrim(v->>'name'))>0
    AND jsonb_typeof(v->'quantity')='number' AND finite_nonnegative((v->>'quantity')::numeric)
    AND (v->>'quantity')::numeric>0 AND v->>'quantity_type' IN ('servings','whole_recipe_ratio')
    AND jsonb_typeof(v->'nutrition')='object','invalid_meal_item');
   PERFORM (v->>'id')::uuid;
   PERFORM assert_json(NOT ((v->>'id')=ANY(ids)),'duplicate_meal_item');
   ids:=array_append(ids,v->>'id');
   PERFORM assert_json(v->>'quantity_type'<>'whole_recipe_ratio' OR (v->>'quantity')::numeric<=1,'invalid_whole_recipe_ratio');
   IF v ? 'recipe_ref' AND v->'recipe_ref'<>'null'::jsonb THEN
    PERFORM assert_json(valid_recipe_ref(v->'recipe_ref'),'invalid_meal_recipe_reference');
   END IF;
   IF v ? 'cooking_session_id' AND v->'cooking_session_id'<>'null'::jsonb THEN
    PERFORM 1 FROM cooking_sessions WHERE account_id=NEW.account_id AND id=(v->>'cooking_session_id')::uuid FOR KEY SHARE;
    PERFORM assert_json(FOUND,'meal_cooking_account_mismatch');
   END IF;
   PERFORM assert_json((SELECT count(*) FROM jsonb_object_keys(v->'nutrition'))=6,'six_nutrient_states_required');
   FOR e IN SELECT * FROM jsonb_each(v->'nutrition') LOOP
    PERFORM assert_json(e.key IN ('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g')
     AND jsonb_typeof(e.value)='object' AND e.value->>'status' IN ('pending','calculated'),'invalid_nutrient');
    unit_name:=CASE e.key WHEN 'energy_kcal' THEN 'kcal' WHEN 'sodium_mg' THEN 'mg' ELSE 'g' END;
    PERFORM assert_json(e.value->>'unit'=unit_name,'invalid_nutrient_unit');
    IF e.value->>'status'='pending' THEN
     PERFORM assert_json(e.value->'amount'='null'::jsonb AND jsonb_typeof(e.value->'reason')='string'
      AND length(btrim(e.value->>'reason'))>0,'pending_nutrient_requires_null_and_reason');
    ELSE
     PERFORM assert_json(jsonb_typeof(e.value->'amount')='number' AND finite_nonnegative((e.value->>'amount')::numeric)
      AND jsonb_typeof(e.value->'basis')='object' AND e.value->'basis'<>'{}'::jsonb,'calculated_nutrient_requires_basis');
    END IF;
   END LOOP;
  END LOOP;
  IF NEW.feedback ? 'member_id' THEN
   PERFORM assert_json(member_belongs(NEW.account_id,(NEW.feedback->>'member_id')::uuid),'feedback_author_account_mismatch');
  END IF;
 ELSIF TG_TABLE_NAME='operation_logs' THEN
  PERFORM assert_json(NOT EXISTS(
   WITH RECURSIVE tree(v) AS (
    SELECT NEW.details UNION ALL
    SELECT child FROM tree CROSS JOIN LATERAL (
     SELECT value child FROM jsonb_each(CASE WHEN jsonb_typeof(tree.v)='object' THEN tree.v ELSE '{}'::jsonb END)
     UNION ALL SELECT value FROM jsonb_array_elements(CASE WHEN jsonb_typeof(tree.v)='array' THEN tree.v ELSE '[]'::jsonb END)
    ) children
   ) SELECT 1 FROM tree CROSS JOIN LATERAL jsonb_object_keys(CASE WHEN jsonb_typeof(tree.v)='object' THEN tree.v ELSE '{}'::jsonb END) k
    WHERE lower(k) IN ('password','password_hash','api_key','token','access_token','refresh_token',
     'prompt','raw_prompt','response','raw_response','utterance','conversation','image','audio')
  ),'sensitive_log_field_forbidden');
 END IF;
 RETURN NEW;
END;
$$;

-- Embedded references cannot use ordinary foreign keys. Refuse parent deletion
-- until the associated records have been explicitly removed or anonymized.
CREATE FUNCTION protect_embedded_references() RETURNS trigger
LANGUAGE plpgsql SET search_path = kini_private, pg_catalog AS $$
BEGIN
 IF NOT EXISTS(SELECT 1 FROM accounts WHERE id=OLD.account_id) THEN RETURN OLD; END IF;
 IF TG_TABLE_NAME='members' THEN
  IF EXISTS(SELECT 1 FROM recommendations WHERE account_id=OLD.account_id AND participant_ids @> jsonb_build_array(OLD.id::text))
   OR EXISTS(SELECT 1 FROM meals WHERE account_id=OLD.account_id AND feedback->>'member_id'=OLD.id::text) THEN
   RAISE EXCEPTION 'member_has_embedded_references' USING ERRCODE='23503';
  END IF;
 ELSIF TG_TABLE_NAME='inventory_items' THEN
  IF EXISTS(SELECT 1 FROM inventory_events e CROSS JOIN LATERAL jsonb_array_elements(e.items) x
   WHERE e.account_id=OLD.account_id AND x->>'inventory_item_id'=OLD.id::text) THEN
   RAISE EXCEPTION 'stock_has_journal_history' USING ERRCODE='23503';
  END IF;
 ELSIF TG_TABLE_NAME='cooking_sessions' THEN
  IF EXISTS(SELECT 1 FROM meals m CROSS JOIN LATERAL jsonb_array_elements(m.items) x
   WHERE m.account_id=OLD.account_id AND x->>'cooking_session_id'=OLD.id::text) THEN
   RAISE EXCEPTION 'cooking_has_meal_history' USING ERRCODE='23503';
  END IF;
 ELSIF TG_TABLE_NAME='inventory_events' THEN
  RAISE EXCEPTION 'inventory_events_are_audit_records' USING ERRCODE='23503';
 END IF;
 RETURN OLD;
END;
$$;

DO $triggers$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs'] LOOP
  EXECUTE format('CREATE TRIGGER validate_row BEFORE INSERT OR UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION validate_private_row()',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['members','inventory_items','inventory_events','cooking_sessions'] LOOP
  EXECUTE format('CREATE TRIGGER protect_history BEFORE DELETE ON %I FOR EACH ROW EXECUTE FUNCTION protect_embedded_references()',t);
 END LOOP;
END;
$triggers$;

CREATE FUNCTION apply_inventory_event(
 p_account uuid, p_request uuid, p_hash text, p_type text, p_source text,
 p_cooking uuid, p_items jsonb
) RETURNS uuid LANGUAGE plpgsql SET search_path = kini_private, pg_catalog AS $$
DECLARE prior inventory_events%ROWTYPE; result uuid;
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended(p_account::text,81202));
 SELECT * INTO prior FROM inventory_events WHERE account_id=p_account AND request_key=p_request;
 IF FOUND THEN
  IF prior.payload_hash<>p_hash THEN RAISE EXCEPTION 'request_key_payload_mismatch' USING ERRCODE='22023'; END IF;
  IF prior.status<>'applied' THEN RAISE EXCEPTION 'request_already_pending_or_rejected' USING ERRCODE='22023'; END IF;
  RETURN prior.id;
 END IF;
 INSERT INTO inventory_events(account_id,request_key,payload_hash,event_type,source,cooking_session_id,items,status,applied_at)
 VALUES(p_account,p_request,p_hash,p_type,p_source,p_cooking,p_items,'applied',now()) RETURNING id INTO result;
 RETURN result;
END;
$$;

CREATE TABLE kini_private.fridges (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL REFERENCES kini_private.accounts(id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    zones jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(zones) = 'array'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (account_id, id),
    UNIQUE (account_id, name)
);
ALTER TABLE kini_private.inventory_items
    ADD COLUMN fridge_id uuid,
    ADD FOREIGN KEY (account_id, fridge_id) REFERENCES kini_private.fridges(account_id, id),
    ADD FOREIGN KEY (ingredient_id) REFERENCES public.ingredients(id);
CREATE INDEX inventory_fridge_idx ON kini_private.inventory_items(account_id, fridge_id);
CREATE INDEX inventory_ingredient_idx ON kini_private.inventory_items(ingredient_id);

RESET search_path;
REVOKE ALL ON SCHEMA kini_private, sources FROM PUBLIC, anon, authenticated;
GRANT USAGE ON SCHEMA kini_private, sources TO service_role;

REVOKE ALL ON ALL TABLES IN SCHEMA kini_private, sources, public FROM PUBLIC, anon, authenticated;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA kini_private, sources FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA kini_private TO service_role;
GRANT SELECT ON ALL TABLES IN SCHEMA public, sources TO service_role;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA kini_private TO service_role;

DO $rls$
DECLARE
    relation record;
BEGIN
    FOR relation IN
        SELECT schemaname, tablename FROM pg_catalog.pg_tables
        WHERE schemaname IN ('kini_private','public','sources')
    LOOP
        EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', relation.schemaname, relation.tablename);
    END LOOP;
END;
$rls$;
