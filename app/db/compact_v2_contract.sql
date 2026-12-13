-- Normalized Vision branch SHA256: 73e45924f0b126600a9a854b599dde2e90b257e444704158f532cf4f5f12e99e

-- Apply after the ID-type migration, inside the caller-owned transaction.
-- No trigger or RLS policy is disabled or removed by this file.
ALTER TABLE kini_private.recommendations ADD COLUMN IF NOT EXISTS warnings jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE kini_private.cooking_sessions ADD COLUMN IF NOT EXISTS review jsonb NOT NULL DEFAULT '{}'::jsonb;
CREATE SEQUENCE IF NOT EXISTS kini_private.short_rc_id;
CREATE SEQUENCE IF NOT EXISTS kini_private.short_em_id;
DO $seed$
DECLARE p text; maximum bigint; current_value bigint; table_name text; column_name text;
BEGIN
 FOREACH p IN ARRAY ARRAY['H','M','ME','SR','MS','RC','EM'] LOOP
  table_name:=CASE p WHEN 'H' THEN 'accounts' WHEN 'M' THEN 'members' WHEN 'RC' THEN 'recommendations' WHEN 'EM' THEN 'external_meals' ELSE 'meals' END;
  column_name:=CASE p WHEN 'SR' THEN 'save_request_key' WHEN 'MS' THEN 'meal_session_id' ELSE 'id' END;
  IF to_regclass(format('kini_private.short_%s_id',lower(p))) IS NULL THEN
   EXECUTE format('CREATE SEQUENCE kini_private.short_%s_id',lower(p));
  END IF;
  EXECUTE format('SELECT coalesce(max(substring(%I::text from %s)::bigint),0) FROM kini_private.%I WHERE %I::text ~ $1',
    column_name,length(p)+1,table_name,column_name) INTO maximum USING '^'||p||'[0-9]{6}$';
  EXECUTE format('SELECT last_value FROM kini_private.short_%s_id',lower(p)) INTO current_value;
  IF maximum>=current_value THEN PERFORM setval(format('kini_private.short_%s_id',lower(p))::regclass,maximum,true); END IF;
 END LOOP;
END $seed$;
CREATE OR REPLACE FUNCTION kini_private.compact_json_keys(v jsonb, keys text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN jsonb_typeof(v)='object' THEN v ?& keys AND (SELECT count(*) FROM jsonb_object_keys(v))=cardinality(keys) ELSE false END;
$$;
CREATE OR REPLACE FUNCTION kini_private.compact_amount_valid(v jsonb, nullable boolean DEFAULT false, positive boolean DEFAULT false) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN v='null'::jsonb THEN nullable WHEN jsonb_typeof(v)='number' THEN kini_private.finite_nonnegative((v#>>'{}')::numeric) AND (NOT positive OR (v#>>'{}')::numeric>0) ELSE false END;
$$;
CREATE OR REPLACE FUNCTION kini_private.voice_condition_keys_valid(value jsonb, patch boolean) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $conditions$
DECLARE k text; v jsonb; a jsonb; p jsonb; names text[]; keys text[];
BEGIN
 keys:=ARRAY['meal_type','cook_time_limit_minutes','menu','purchase_allowed','nutrition_focus','ingredient_rules','excluded_catalog_recipe_ids','target_recipe_id'];
 IF jsonb_typeof(value) IS DISTINCT FROM 'object' OR patch IS NULL THEN RETURN false; END IF;
 IF EXISTS(SELECT 1 FROM jsonb_object_keys(value) t(key) WHERE NOT key=ANY(keys)) THEN RETURN false; END IF;
 IF NOT patch AND NOT kini_private.compact_json_keys(value,keys) THEN RETURN false; END IF;
 IF value ? 'meal_type' AND coalesce(value->>'meal_type','') NOT IN ('breakfast','lunch','dinner','snack') THEN RETURN false; END IF;
 IF value ? 'purchase_allowed' AND jsonb_typeof(value->'purchase_allowed')<>'boolean' THEN RETURN false; END IF;
 IF value ? 'cook_time_limit_minutes' AND value->'cook_time_limit_minutes'<>'null'::jsonb THEN
  IF jsonb_typeof(value->'cook_time_limit_minutes')<>'number' OR (value->>'cook_time_limit_minutes') !~ '^[0-9]+$' OR (value->>'cook_time_limit_minutes')::numeric NOT BETWEEN 1 AND 600 THEN RETURN false; END IF;
 END IF;
 IF value ? 'menu' THEN
  a:=value->'menu';
  IF NOT kini_private.compact_json_keys(a,ARRAY['name','cuisine']) THEN RETURN false; END IF;
  IF a->'name'<>'null'::jsonb AND (jsonb_typeof(a->'name')<>'string' OR length(btrim(a->>'name')) NOT BETWEEN 1 AND 100) THEN RETURN false; END IF;
  IF a->'cuisine'<>'null'::jsonb AND coalesce(a->>'cuisine','') NOT IN ('western','chinese','japanese') THEN RETURN false; END IF;
 END IF;
 IF value ? 'nutrition_focus' THEN
  a:=value->'nutrition_focus';names:=ARRAY[]::text[];
  IF jsonb_typeof(a)<>'array' OR jsonb_array_length(a)>4 THEN RETURN false; END IF;
  FOR v IN SELECT * FROM jsonb_array_elements(a) LOOP
   k:=v#>>'{}';
   IF jsonb_typeof(v)<>'string' OR k NOT IN ('higher_protein','higher_fiber','lower_sodium','lower_carbohydrate') OR k=ANY(names) THEN RETURN false; END IF;
   names:=array_append(names,k);
  END LOOP;
 END IF;
 IF value ? 'excluded_catalog_recipe_ids' THEN
  a:=value->'excluded_catalog_recipe_ids';
  IF jsonb_typeof(a)<>'array' OR jsonb_array_length(a)>200 THEN RETURN false; END IF;
  FOR v IN SELECT * FROM jsonb_array_elements(a) LOOP
   IF jsonb_typeof(v)<>'string' OR length(btrim(v#>>'{}')) NOT BETWEEN 1 AND 160 THEN RETURN false; END IF;
  END LOOP;
 END IF;
 IF value ? 'target_recipe_id' AND value->'target_recipe_id'<>'null'::jsonb AND (jsonb_typeof(value->'target_recipe_id')<>'string' OR length(btrim(value->>'target_recipe_id')) NOT BETWEEN 1 AND 160) THEN RETURN false; END IF;
 IF value ? 'ingredient_rules' THEN
  a:=value->'ingredient_rules';names:=ARRAY[]::text[];
  IF jsonb_typeof(a)<>'array' OR jsonb_array_length(a)>20 THEN RETURN false; END IF;
  FOR v IN SELECT * FROM jsonb_array_elements(a) LOOP
   IF NOT kini_private.compact_json_keys(v,ARRAY['ingredient_id','name','role','priority']) OR jsonb_typeof(v->'name')<>'string' OR length(btrim(v->>'name')) NOT BETWEEN 1 AND 60 OR btrim(v->>'name')=ANY(names) OR coalesce(v->>'role','') NOT IN ('exclude','required','main','optional') THEN RETURN false; END IF;
   names:=array_append(names,btrim(v->>'name'));
   IF v->'ingredient_id'<>'null'::jsonb AND (jsonb_typeof(v->'ingredient_id')<>'string' OR length(btrim(v->>'ingredient_id')) NOT BETWEEN 1 AND 160) THEN RETURN false; END IF;
   p:=v->'priority';
   IF p<>'null'::jsonb THEN
    IF v->>'role'='exclude' OR NOT kini_private.compact_json_keys(p,ARRAY['reason','use_within_days']) OR coalesce(p->>'reason','') NOT IN ('user_priority','user_confirmed_storage_age') THEN RETURN false; END IF;
    IF p->'use_within_days'<>'null'::jsonb AND (jsonb_typeof(p->'use_within_days')<>'number' OR (p->>'use_within_days') !~ '^[0-9]+$' OR (p->>'use_within_days')::numeric NOT BETWEEN 0 AND 365) THEN RETURN false; END IF;
   END IF;
  END LOOP;
 END IF;
 RETURN true;
EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range OR invalid_parameter_value THEN RETURN false;
END $conditions$;
CREATE OR REPLACE FUNCTION kini_private.compact_candidate_valid(v jsonb, warnings jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog AS $candidate$
DECLARE r jsonb; n jsonb; line jsonb; e record;
BEGIN
 IF NOT kini_private.compact_json_keys(v,ARRAY['id','recipe_id','name','reason','adjustments','review','overrides']) OR jsonb_typeof(v->'id')<>'string' OR jsonb_typeof(v->'recipe_id')<>'string' OR length(btrim(v->>'recipe_id')) NOT BETWEEN 1 AND 160 OR jsonb_typeof(v->'name')<>'string' OR length(btrim(v->>'name')) NOT BETWEEN 1 AND 160 OR (v->'reason'<>'null'::jsonb AND jsonb_typeof(v->'reason')<>'string') OR jsonb_typeof(v->'adjustments')<>'array' THEN RETURN false; END IF;
 PERFORM (v->>'id')::uuid;
 r:=v->'review';
 IF NOT kini_private.compact_json_keys(r,ARRAY['required','can_start','warning_refs','conflicts']) OR jsonb_typeof(r->'required')<>'boolean' OR jsonb_typeof(r->'can_start')<>'boolean' OR jsonb_typeof(r->'warning_refs')<>'array' OR jsonb_typeof(r->'conflicts')<>'array' THEN RETURN false; END IF;
 IF (r->>'can_start')::boolean AND jsonb_array_length(r->'conflicts')>0 THEN RETURN false; END IF;
 FOR line IN SELECT * FROM jsonb_array_elements(r->'warning_refs') LOOP
  IF jsonb_typeof(line)<>'number' OR (line#>>'{}') !~ '^[1-9][0-9]*$' OR (line#>>'{}')::numeric>jsonb_array_length(warnings) THEN RETURN false; END IF;
 END LOOP;
 FOR line IN SELECT * FROM jsonb_array_elements(r->'conflicts') LOOP
  IF jsonb_typeof(line)<>'string' OR length(btrim(line#>>'{}'))=0 THEN RETURN false; END IF;
 END LOOP;
 n:=v->'overrides';
 IF n<>'null'::jsonb THEN
  IF NOT kini_private.compact_json_keys(n,ARRAY['ingredients','nutrition_per_serving','servings','steps']) OR jsonb_typeof(n->'ingredients')<>'array' OR jsonb_typeof(n->'nutrition_per_serving')<>'object' OR NOT kini_private.compact_amount_valid(n->'servings',false,true) OR jsonb_typeof(n->'steps')<>'array' THEN RETURN false; END IF;
  FOR line IN SELECT * FROM jsonb_array_elements(n->'ingredients') LOOP
   IF jsonb_typeof(line)<>'object' OR jsonb_typeof(line->'name')<>'string' OR NOT kini_private.compact_amount_valid(line->'quantity_g',true,false) THEN RETURN false; END IF;
  END LOOP;
  FOR e IN SELECT * FROM jsonb_each(n->'nutrition_per_serving') LOOP
   IF e.key NOT IN ('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g','fiber_g') OR NOT kini_private.compact_amount_valid(e.value,true,false) THEN RETURN false; END IF;
  END LOOP;
  FOR line IN SELECT * FROM jsonb_array_elements(n->'steps') LOOP
   IF jsonb_typeof(line)<>'string' THEN RETURN false; END IF;
  END LOOP;
 END IF;
 RETURN true;
EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range OR invalid_parameter_value THEN RETURN false;
END $candidate$;
CREATE OR REPLACE FUNCTION kini_private.compact_cooking_review_valid(state jsonb, ids text[], account text) RETURNS boolean
LANGUAGE plpgsql SET search_path=pg_catalog,kini_private AS $review$
DECLARE e record; c jsonb; p jsonb; line jsonb; member jsonb;
BEGIN
 IF jsonb_typeof(state) IS DISTINCT FROM 'object' OR EXISTS(SELECT 1 FROM jsonb_object_keys(state) k WHERE k NOT IN ('plan','confirmation','line_sources','unmeasured_lines')) THEN RETURN false; END IF;
 IF state ? 'line_sources' THEN
  IF jsonb_typeof(state->'line_sources')<>'object' THEN RETURN false; END IF;
  FOR e IN SELECT * FROM jsonb_each(state->'line_sources') LOOP
   IF NOT e.key=ANY(ids) OR jsonb_typeof(e.value)<>'object' THEN RETURN false; END IF;
  END LOOP;
 END IF;
 IF state ? 'unmeasured_lines' THEN
  IF jsonb_typeof(state->'unmeasured_lines')<>'array' THEN RETURN false; END IF;
  FOR line IN SELECT * FROM jsonb_array_elements(state->'unmeasured_lines') LOOP
   IF jsonb_typeof(line)<>'string' OR NOT (line#>>'{}')=ANY(ids) THEN RETURN false; END IF;
  END LOOP;
 END IF;
 IF state ? 'plan' THEN
  p:=state->'plan';
  IF jsonb_typeof(p)<>'object' THEN RETURN false; END IF;
  IF p ? 'ingredients_hash' AND coalesce(p->>'ingredients_hash','') !~ '^[0-9a-f]{64}$' THEN RETURN false; END IF;
 END IF;
 IF state ? 'confirmation' THEN
  c:=state->'confirmation';
  IF jsonb_typeof(c)<>'object' OR jsonb_typeof(c->'usage')<>'array' OR jsonb_typeof(c->'portions')<>'array' OR jsonb_typeof(c->'request_key')<>'string' OR coalesce(c->>'payload_hash','') !~ '^[0-9a-f]{64}$' THEN RETURN false; END IF;
  FOR line IN SELECT * FROM jsonb_array_elements(c->'usage') LOOP
   IF jsonb_typeof(line)<>'object' OR jsonb_typeof(line->'line_id')<>'string' OR NOT (line->>'line_id')=ANY(ids) THEN RETURN false; END IF;
   IF line ? 'grams' AND NOT kini_private.compact_amount_valid(line->'grams',true,false) THEN RETURN false; END IF;
  END LOOP;
  FOR p IN SELECT * FROM jsonb_array_elements(c->'portions') LOOP
   IF jsonb_typeof(p)<>'object' OR jsonb_typeof(p->'member_id')<>'string' OR NOT kini_private.member_belongs(account,p->>'member_id') OR jsonb_typeof(p->'ingredients')<>'array' OR NOT kini_private.compact_amount_valid(p->'servings',false,false) THEN RETURN false; END IF;
   FOR line IN SELECT * FROM jsonb_array_elements(p->'ingredients') LOOP
    IF jsonb_typeof(line)<>'object' OR jsonb_typeof(line->'line_id')<>'string' OR NOT (line->>'line_id')=ANY(ids) THEN RETURN false; END IF;
    IF line ? 'grams' AND NOT kini_private.compact_amount_valid(line->'grams',true,false) THEN RETURN false; END IF;
   END LOOP;
  END LOOP;
  IF c ? 'participant_ids' THEN
   IF jsonb_typeof(c->'participant_ids')<>'array' THEN RETURN false; END IF;
   FOR member IN SELECT * FROM jsonb_array_elements(c->'participant_ids') LOOP
    IF jsonb_typeof(member)<>'string' OR NOT kini_private.member_belongs(account,member#>>'{}') THEN RETURN false; END IF;
   END LOOP;
  END IF;
 END IF;
 RETURN true;
EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range OR invalid_parameter_value THEN RETURN false;
END $review$;

CREATE OR REPLACE FUNCTION kini_private.next_short_id(prefix text)
 RETURNS text
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog'
AS $function$
 DECLARE n bigint; BEGIN
 IF prefix NOT IN ('H','M','ME','SR','MS','RC','EM') OR prefix IS NULL THEN RAISE EXCEPTION 'invalid_id_prefix'; END IF;
 n:=nextval(format('kini_private.short_%s_id',lower(prefix))::regclass); IF n NOT BETWEEN 1 AND 999999 THEN RAISE EXCEPTION 'short_id_capacity_exceeded'; END IF; RETURN prefix||lpad(n::text,6,'0'); END $function$
;
CREATE OR REPLACE FUNCTION kini_private.validate_private_row()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'kini_private', 'pg_catalog'
AS $function$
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
  PERFORM assert_json(NEW.weight_info->>'status' IN ('unknown','exact','estimated','confirmed','known','measured'),'invalid_weight_status');
  IF NEW.weight_info->>'status'='unknown' THEN
   PERFORM assert_json(NEW.weight_info->'grams'='null'::jsonb,'unknown_weight_must_be_null');
  ELSE
   PERFORM assert_json(jsonb_typeof(NEW.weight_info->'grams')='number'
    AND finite_nonnegative((NEW.weight_info->>'grams')::numeric),'invalid_weight');
   IF NEW.weight_info->>'status' IN ('exact','estimated') THEN
   PERFORM assert_json(jsonb_typeof(NEW.weight_info->'source')='string'
    AND length(btrim(NEW.weight_info->>'source'))>0,'weight_source_required');
   END IF;
  END IF;

 ELSIF TG_TABLE_NAME='recommendations' THEN
  ids:=ARRAY[]::text[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.participant_ids) LOOP
   PERFORM assert_json(jsonb_typeof(v)='string' AND NOT ((v#>>'{}')=ANY(ids)),'duplicate_or_invalid_participant');
   PERFORM assert_json(member_belongs(NEW.account_id,(v#>>'{}')::text),'participant_account_mismatch');
   ids:=array_append(ids,v#>>'{}');
  END LOOP;
  IF NEW.conditions ? 'menu' THEN
   PERFORM assert_json(voice_condition_keys_valid(NEW.conditions,false),'invalid_compact_conditions');
   PERFORM assert_json(jsonb_typeof(NEW.warnings)='array','invalid_recommendation_warnings');
   FOR v IN SELECT value FROM jsonb_array_elements(NEW.warnings) LOOP
    PERFORM assert_json(jsonb_typeof(v)='string','invalid_recommendation_warning');
   END LOOP;
  END IF;
  ids:=ARRAY[]::text[];ranks:=ARRAY[]::integer[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.candidates) LOOP
   IF NEW.conditions ? 'menu' THEN
    PERFORM assert_json(compact_candidate_valid(v,NEW.warnings),'invalid_compact_recommendation_candidate');
   ELSE
    PERFORM assert_json(jsonb_typeof(v)='object' AND jsonb_typeof(v->'id')='string'
     AND jsonb_typeof(v->'rank')='number' AND (v->>'rank')::integer>0
     AND valid_recipe_ref(v->'recipe_ref'),'invalid_recommendation_candidate');
    PERFORM assert_json(NOT ((v->>'rank')::integer=ANY(ranks)),'duplicate_candidate_or_rank');
    ranks:=array_append(ranks,(v->>'rank')::integer);
   END IF;
   PERFORM (v->>'id')::uuid;
   PERFORM assert_json(NOT ((v->>'id')=ANY(ids)),'duplicate_candidate_or_rank');
   ids:=array_append(ids,v->>'id');
  END LOOP;
  PERFORM assert_json(NEW.selected_candidate_id IS NULL OR NEW.selected_candidate_id::text=ANY(ids),'selected_candidate_missing');
  PERFORM assert_json(NEW.status<>'completed' OR cardinality(ids)>0,'completed_recommendation_requires_candidates');
 ELSIF TG_TABLE_NAME='cooking_sessions' THEN
  PERFORM assert_json(valid_recipe_ref(NEW.recipe_ref),'invalid_recipe_reference');
  -- Catalog deletions preserve old snapshots, never authorize another execution.
  IF NEW.recipe_ref->>'id' LIKE '10000recipe:%' OR NEW.recipe_ref->>'id' LIKE 'recipe:%' OR NEW.recipe_ref->>'id' LIKE 'kini:%' THEN
   PERFORM 1 FROM public.recipes WHERE id=NEW.recipe_ref->>'id' FOR KEY SHARE;
   IF NOT FOUND THEN
    PERFORM assert_json(TG_OP='UPDATE','cooking_recipe_archived_unavailable');
    PERFORM assert_json((NEW.recipe_ref,NEW.recommendation_id,NEW.ingredients,NEW.review,NEW.planned_servings,NEW.menu_name,NEW.current_step,NEW.completed_at)
     IS NOT DISTINCT FROM (OLD.recipe_ref,OLD.recommendation_id,OLD.ingredients,OLD.review,OLD.planned_servings,OLD.menu_name,OLD.current_step,OLD.completed_at)
     AND NEW.status=OLD.status OR
     (OLD.recommendation_id IS NOT NULL AND NEW.recommendation_id IS NULL
      AND (NEW.recipe_ref,NEW.planned_servings,NEW.menu_name,NEW.current_step)
       IS NOT DISTINCT FROM (OLD.recipe_ref,OLD.planned_servings,OLD.menu_name,OLD.current_step)
      AND NEW.review='{}'::jsonb
      AND NEW.status=CASE WHEN OLD.status IN ('active','paused') THEN 'cancelled' ELSE OLD.status END
      AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(NEW.ingredients) material
                     WHERE NOT OLD.ingredients @> jsonb_build_array(material))),
     'cooking_recipe_archived_unavailable');
   END IF;
  END IF;
  IF NEW.recommendation_id IS NOT NULL THEN
   PERFORM 1 FROM recommendations r CROSS JOIN LATERAL jsonb_array_elements(r.candidates) x
    WHERE r.account_id=NEW.account_id AND r.id=NEW.recommendation_id AND r.status='completed'
     AND coalesce(x->>'recipe_id',x->'recipe_ref'->>'id')=NEW.recipe_ref->>'id'
     AND (r.selected_candidate_id IS NULL OR x->>'id'=r.selected_candidate_id::text) FOR KEY SHARE OF r;
   PERFORM assert_json(FOUND,'cooking_recipe_not_in_recommendation');
  END IF;
  IF TG_OP='UPDATE' AND (NEW.ingredients,NEW.review) IS DISTINCT FROM (OLD.ingredients,OLD.review) THEN
   PERFORM assert_json(NEW.revision=OLD.revision+1,'cooking_revision_must_increment');
  END IF;
  ids:=ARRAY[]::text[];
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.ingredients) LOOP
   PERFORM assert_json(jsonb_typeof(v)='object' AND jsonb_typeof(v->'name')='string' AND length(btrim(v->>'name'))>0,'invalid_cooking_ingredient');
   IF v ? 'grams' OR v ? 'input' THEN
    PERFORM assert_json(compact_json_keys(v,ARRAY['id','ingredient_id','name','grams','input']) AND jsonb_typeof(v->'id')='string'
     AND ((v->>'id') ~ '^[LU][0-9]{3,6}$' OR (v->>'id') ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'),'invalid_compact_cooking_line');
    PERFORM assert_json(compact_amount_valid(v->'grams',true,false),'invalid_cooking_grams');
    PERFORM assert_json(v->'ingredient_id'='null'::jsonb OR (jsonb_typeof(v->'ingredient_id')='string' AND length(btrim(v->>'ingredient_id')) BETWEEN 1 AND 160),'invalid_cooking_ingredient_reference');
    n:=v->'input';
    IF n<>'null'::jsonb THEN
     PERFORM assert_json(compact_json_keys(n,ARRAY['quantity','unit']) AND compact_amount_valid(n->'quantity',true,false)
      AND (n->'unit'='null'::jsonb OR (jsonb_typeof(n->'unit')='string' AND length(btrim(n->>'unit')) BETWEEN 1 AND 30)),'invalid_cooking_original_input');
    END IF;
   ELSE
    IF v ? 'id' THEN PERFORM (v->>'id')::uuid; END IF;
    IF v->'quantity'<>'null'::jsonb THEN PERFORM assert_json(finite_nonnegative((v->>'quantity')::numeric),'invalid_cooking_quantity'); END IF;
   END IF;
   IF v ? 'id' THEN
    PERFORM assert_json(NOT ((v->>'id')=ANY(ids)),'duplicate_cooking_ingredient');ids:=array_append(ids,v->>'id');
   END IF;
  END LOOP;
  PERFORM assert_json(compact_cooking_review_valid(NEW.review,ids,NEW.account_id),'invalid_compact_cooking_review');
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
     AND id=(v->>'original_event_id')::uuid AND event_type IN ('cooking','stock_out')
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
    PERFORM assert_json(NEW.save_request_key IS DISTINCT FROM OLD.save_request_key OR OLD.save_request_key IS NULL,'changed_meal_requires_new_request_key');
   END IF;
  END IF;
  FOR v IN SELECT value FROM jsonb_array_elements(NEW.items) LOOP
   PERFORM assert_json(jsonb_typeof(v)='object' AND (SELECT count(*) FROM jsonb_object_keys(v))=7
    AND v ?& ARRAY['name','quantity','entry_type','cooking_session_id','recipe_id','nutrition','ingredients']
    AND jsonb_typeof(v->'name')='string' AND length(btrim(v->>'name')) BETWEEN 1 AND 160
    AND ((jsonb_typeof(v->'quantity')='number' AND finite_nonnegative((v->>'quantity')::numeric) AND (v->>'quantity')::numeric>0)
    OR (v->'quantity'='null'::jsonb AND v->>'entry_type'='DIRECT_RECORDED_MEAL' AND v->'cooking_session_id'='null'::jsonb
     AND EXISTS(SELECT 1 FROM jsonb_array_elements(v->'ingredients') measured
      WHERE measured->>'unit' IN ('g','ml') AND jsonb_typeof(measured->'consumed_quantity')='number'
       AND finite_nonnegative((measured->>'consumed_quantity')::numeric) AND (measured->>'consumed_quantity')::numeric>0)))
    AND v->>'entry_type' IN ('DIRECT_RECORDED_MEAL','RECOMMENDED_COOKING','MANUAL_COOKING')
    AND jsonb_typeof(v->'nutrition')='object' AND jsonb_typeof(v->'ingredients')='array','invalid_meal_item');
   IF v->'cooking_session_id'<>'null'::jsonb THEN
    PERFORM 1 FROM cooking_sessions WHERE account_id=NEW.account_id AND id=(v->>'cooking_session_id')::uuid FOR KEY SHARE;
    PERFORM assert_json(FOUND,'meal_cooking_account_mismatch');
   END IF;
   IF v->'recipe_id'<>'null'::jsonb THEN
    PERFORM 1 FROM public.recipes WHERE id=v->>'recipe_id';
    PERFORM assert_json(FOUND OR (TG_OP='UPDATE' AND
     (NEW.items,NEW.status,NEW.meal_date,NEW.meal_slot,NEW.save_request_key,NEW.payload_hash,NEW.confirmed_at)
      IS NOT DISTINCT FROM
     (OLD.items,OLD.status,OLD.meal_date,OLD.meal_slot,OLD.save_request_key,OLD.payload_hash,OLD.confirmed_at)),
     'meal_recipe_missing');
   END IF;
   PERFORM assert_json((SELECT count(*) FROM jsonb_object_keys(v->'nutrition'))=7,'seven_nutrient_states_required');
   FOR e IN SELECT * FROM jsonb_each(v->'nutrition') LOOP
    PERFORM assert_json(e.key IN ('energy_kcal','protein_g','carbohydrate_g','fat_g','sodium_mg','sugar_g','fiber_g')
     AND jsonb_typeof(e.value)='object' AND (SELECT count(*) FROM jsonb_object_keys(e.value))=2
     AND e.value ?& ARRAY['amount','status'] AND e.value->>'status' IN ('UNKNOWN','calculated'),'invalid_nutrient');
    PERFORM assert_json((e.value->>'status'='UNKNOWN' AND e.value->'amount'='null'::jsonb)
     OR (e.value->>'status'='calculated' AND jsonb_typeof(e.value->'amount')='number'
         AND finite_nonnegative((e.value->>'amount')::numeric)),'invalid_nutrient_amount');
   END LOOP;
   FOR n IN SELECT value FROM jsonb_array_elements(v->'ingredients') LOOP
    PERFORM assert_json(jsonb_typeof(n)='object' AND (SELECT count(*) FROM jsonb_object_keys(n))=5
     AND n ?& ARRAY['ingredient_id','name','unit','allocated_quantity','consumed_quantity']
     AND jsonb_typeof(n->'name')='string' AND length(btrim(n->>'name'))>0,'invalid_intake_ingredient');
    IF n->'ingredient_id'<>'null'::jsonb THEN
     PERFORM 1 FROM public.ingredients WHERE id=n->>'ingredient_id';
     PERFORM assert_json(FOUND,'intake_ingredient_missing');
    END IF;
    FOREACH unit_name IN ARRAY ARRAY['allocated_quantity','consumed_quantity'] LOOP
     PERFORM assert_json(n->unit_name='null'::jsonb OR (jsonb_typeof(n->unit_name)='number'
      AND finite_nonnegative((n->>unit_name)::numeric)),'invalid_intake_quantity');
    END LOOP;
   END LOOP;
  END LOOP;
  FOR e IN SELECT * FROM jsonb_each(NEW.feedback) LOOP
   PERFORM assert_json(e.key IN ('taste','salt','difficulty'),'invalid_feedback_key');
   PERFORM assert_json(e.value='null'::jsonb OR
    (e.key='taste' AND e.value#>>'{}' IN ('good','okay','bad','skipped')) OR
    (e.key='salt' AND e.value#>>'{}' IN ('bland','balanced','salty')) OR
    (e.key='difficulty' AND e.value#>>'{}' IN ('easy','normal','hard')),'invalid_feedback_value');
  END LOOP;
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
$function$
;
CREATE OR REPLACE FUNCTION kini_private.guard_voice_record()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'pg_catalog', 'kini_private'
AS $function$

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

                ('meal_type','cook_time_limit_minutes','menu','purchase_allowed','nutrition_focus','ingredient_rules','excluded_catalog_recipe_ids','target_recipe_id')) THEN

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

$function$
;

ALTER TABLE kini_private.recommendations ALTER COLUMN id SET DEFAULT kini_private.next_short_id('RC');
ALTER TABLE kini_private.external_meals ALTER COLUMN id SET DEFAULT kini_private.next_short_id('EM');
