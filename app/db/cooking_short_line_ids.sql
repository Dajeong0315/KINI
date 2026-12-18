-- TBL-ID-SHORT-1214 / API-VOICE-AUTO-1214. Reviewed DBA migration; never app startup.
-- Install this contract before the guarded, data-specific 39-session JSON transition.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
DO $admin$ BEGIN IF current_user<>'postgres' THEN RAISE EXCEPTION 'reviewed_admin_required'; END IF; END $admin$;
-- KEY SHARE needs catalog UPDATE privileges even for an absent row. Keep the
-- reference lock without granting the runtime a catalog mutation capability.
CREATE FUNCTION kini_private.lock_cooking_catalog_reference(recipe_key text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $reference$
BEGIN
 IF recipe_key IS NULL OR length(recipe_key)>160
    OR NOT (recipe_key ~ '^(10000recipe|recipe|kini):.+' OR recipe_key ~ '^R[0-9]{6}$') THEN RETURN false; END IF;
 PERFORM 1 FROM public.recipes WHERE id=recipe_key FOR KEY SHARE;
 RETURN FOUND;
END $reference$;
REVOKE ALL ON FUNCTION kini_private.lock_cooking_catalog_reference(text)
 FROM PUBLIC,anon,authenticated,service_role,kini_voice_retention;
GRANT EXECUTE ON FUNCTION kini_private.lock_cooking_catalog_reference(text) TO kini_app;
CREATE OR REPLACE FUNCTION kini_private.compact_cooking_review_valid(state jsonb, ids text[], account text) RETURNS boolean
LANGUAGE plpgsql SET search_path=pg_catalog,kini_private AS $review$
DECLARE e record; c jsonb; p jsonb; line jsonb; member jsonb;
BEGIN
 IF jsonb_typeof(state) IS DISTINCT FROM 'object' OR EXISTS(SELECT 1 FROM jsonb_object_keys(state) k WHERE k NOT IN ('plan','confirmation','line_sources','unmeasured_lines','line_keys')) THEN RETURN false; END IF;
 IF state ? 'line_keys' THEN
  IF jsonb_typeof(state->'line_keys')<>'object' THEN RETURN false; END IF;
  FOR e IN SELECT * FROM jsonb_each(state->'line_keys') LOOP
   IF e.key !~ '^L[0-9]{3,6}$' OR substring(e.key FROM 2)::integer=0 OR jsonb_typeof(e.value)<>'string' THEN RETURN false; END IF;
   PERFORM (e.value#>>'{}')::uuid;
  END LOOP;
  IF (SELECT count(*) FROM jsonb_each(state->'line_keys'))<>(SELECT count(DISTINCT (value#>>'{}')::uuid) FROM jsonb_each(state->'line_keys')) THEN RETURN false; END IF;
 END IF;
 IF EXISTS(SELECT 1 FROM unnest(ids) x WHERE x ~ '^L[0-9]{3,6}$' AND NOT coalesce(state->'line_keys' ? x,false)) THEN RETURN false; END IF;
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

DO $change$
DECLARE source text; anchor text := $anchor$  IF TG_OP='UPDATE' AND (NEW.ingredients,NEW.review) IS DISTINCT FROM (OLD.ingredients,OLD.review) THEN$anchor$;
 privacy_anchor text := $privacy$      AND NEW.review='{}'::jsonb$privacy$;
 privacy_replacement text := $privacy$      AND NEW.review - ARRAY['line_keys','unmeasured_lines']='{}'::jsonb
      AND (NEW.review->'line_keys') IS NOT DISTINCT FROM (OLD.review->'line_keys')
      AND coalesce(NEW.review->'unmeasured_lines','[]'::jsonb) <@ coalesce(OLD.review->'unmeasured_lines','[]'::jsonb)$privacy$;
 reference_anchor text := $reference$   PERFORM 1 FROM public.recipes WHERE id=NEW.recipe_ref->>'id' FOR KEY SHARE;
   IF NOT FOUND THEN$reference$;
 reference_replacement text := $reference$   IF NOT kini_private.lock_cooking_catalog_reference(NEW.recipe_ref->>'id') THEN$reference$;
 catalog_anchor text := $catalog$IF NEW.recipe_ref->>'id' LIKE '10000recipe:%' OR NEW.recipe_ref->>'id' LIKE 'recipe:%' OR NEW.recipe_ref->>'id' LIKE 'kini:%' THEN$catalog$;
 catalog_replacement text := $catalog$IF NEW.recipe_ref->>'id' LIKE '10000recipe:%' OR NEW.recipe_ref->>'id' LIKE 'recipe:%' OR NEW.recipe_ref->>'id' LIKE 'kini:%' OR NEW.recipe_ref->>'id' ~ '^R[0-9]{6}$' THEN$catalog$;
 reference_crlf text; lf_count integer; crlf_count integer; old_catalog_count integer; new_catalog_count integer;
 replacement text := $replacement$  IF TG_OP='UPDATE' AND OLD.review ? 'line_keys' THEN
   PERFORM assert_json(NEW.review ? 'line_keys' AND (NEW.review->'line_keys') @> (OLD.review->'line_keys'),'cooking_line_keys_are_immutable');
  END IF;
  IF TG_OP='UPDATE' AND (NEW.ingredients,NEW.review) IS DISTINCT FROM (OLD.ingredients,OLD.review) THEN$replacement$;
BEGIN
 source:=pg_get_functiondef('kini_private.validate_private_row()'::regprocedure);
 old_catalog_count:=(length(source)-length(replace(source,catalog_anchor,'')))/length(catalog_anchor);
 new_catalog_count:=(length(source)-length(replace(source,catalog_replacement,'')))/length(catalog_replacement);
 IF old_catalog_count+new_catalog_count<>1 THEN RAISE EXCEPTION 'unexpected_cooking_catalog_namespace_definition'; END IF;
 IF old_catalog_count=1 THEN
  source:=replace(source,catalog_anchor,catalog_replacement);
 END IF;
 IF strpos(source,'cooking_line_keys_are_immutable')>0 THEN RAISE EXCEPTION 'cooking_short_lines_already_installed'; END IF;
 IF (length(source)-length(replace(source,anchor,'')))/length(anchor)<>1 THEN RAISE EXCEPTION 'unexpected_cooking_guard_definition'; END IF;
 IF (length(source)-length(replace(source,privacy_anchor,'')))/length(privacy_anchor)<>1 THEN RAISE EXCEPTION 'unexpected_archived_cooking_privacy_definition'; END IF;
 reference_crlf:=replace(reference_anchor,chr(10),chr(13)||chr(10));
 lf_count:=(length(source)-length(replace(source,reference_anchor,'')))/length(reference_anchor);
 crlf_count:=(length(source)-length(replace(source,reference_crlf,'')))/length(reference_crlf);
 IF lf_count+crlf_count<>1 THEN RAISE EXCEPTION 'unexpected_cooking_catalog_lock_definition'; END IF;
 IF crlf_count=1 THEN reference_anchor:=reference_crlf; END IF;
 source:=replace(source,anchor,replacement);
 source:=replace(source,privacy_anchor,privacy_replacement);
 EXECUTE replace(source,reference_anchor,reference_replacement);
END $change$;
REVOKE ALL ON FUNCTION kini_private.compact_cooking_review_valid(jsonb,text[],text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION kini_private.compact_cooking_review_valid(jsonb,text[],text) TO kini_app;
COMMIT;
