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
