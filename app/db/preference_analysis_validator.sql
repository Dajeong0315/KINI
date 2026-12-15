-- TBL-PREF-01 / USER-84. Explicit operator migration; never run at app startup.
-- Source-ID format only. Source ownership is validated by the member-scoped analyzer.
BEGIN;
CREATE OR REPLACE FUNCTION kini_private.member_ai_preference_valid(payload jsonb)
 RETURNS boolean
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'pg_catalog'
 SET "TimeZone" TO 'UTC'
AS $function$
DECLARE group_name text; item jsonb; ref jsonb; context jsonb; observed timestamptz; expiry timestamptz;
BEGIN
    IF payload IS NULL OR jsonb_typeof(payload) IS DISTINCT FROM 'object'
        OR octet_length(payload::text)>65536 THEN RETURN false; END IF;
    IF payload='{}'::jsonb THEN RETURN true; END IF;
    IF payload ? 'analyzer_version' AND (jsonb_typeof(payload->'analyzer_version') IS DISTINCT FROM 'string' OR length(payload->>'analyzer_version') NOT BETWEEN 1 AND 160) THEN RETURN false; END IF;
    IF payload ? 'analyzed_at' AND jsonb_typeof(payload->'analyzed_at') IS DISTINCT FROM 'string' THEN RETURN false; END IF;
    IF payload->>'schema_version' IS DISTINCT FROM 'member-preference-v1'
        OR NOT payload ?& ARRAY['schema_version','long_term','contextual']
        OR EXISTS(SELECT 1 FROM jsonb_object_keys(payload) k
            WHERE k NOT IN ('schema_version','long_term','contextual','analyzer_version','analyzed_at')) THEN RETURN false; END IF;
    FOREACH group_name IN ARRAY ARRAY['long_term','contextual'] LOOP
        IF jsonb_typeof(payload->group_name) IS DISTINCT FROM 'array' THEN RETURN false; END IF;
        IF jsonb_array_length(payload->group_name)>50 THEN RETURN false; END IF;
        FOR item IN SELECT value FROM jsonb_array_elements(payload->group_name) LOOP
            IF jsonb_typeof(item) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
            IF NOT item ?& ARRAY['feature_type','value','signal','confidence','support_count',
                'contradiction_count','context','last_observed_at','expires_at','evidence_refs']
                OR EXISTS(SELECT 1 FROM jsonb_object_keys(item) k WHERE k NOT IN
                    ('feature_type','value','signal','confidence','support_count','contradiction_count',
                     'context','last_observed_at','expires_at','evidence_refs')) THEN RETURN false; END IF;
            IF coalesce(item->>'feature_type','') NOT IN ('ingredient','menu','cuisine','taste','cooking_method')
                OR jsonb_typeof(item->'value') IS DISTINCT FROM 'string'
                OR length(btrim(item->>'value')) NOT BETWEEN 1 AND 100
                OR coalesce(item->>'signal','') NOT IN ('prefer','avoid')
                OR coalesce(item->>'confidence','') NOT IN ('low','medium','high')
                OR jsonb_typeof(item->'support_count') IS DISTINCT FROM 'number'
                OR coalesce(item->>'support_count','') !~ '^[1-9][0-9]{0,5}$'
                OR jsonb_typeof(item->'contradiction_count') IS DISTINCT FROM 'number'
                OR coalesce(item->>'contradiction_count','') !~ '^(0|[1-9][0-9]{0,5})$'
                THEN RETURN false; END IF;
            context:=item->'context';
            IF jsonb_typeof(context) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
            IF group_name='long_term' AND context<>'{}'::jsonb THEN RETURN false; END IF;
            IF group_name='contextual' AND context='{}'::jsonb THEN RETURN false; END IF;
            IF EXISTS(SELECT 1 FROM jsonb_object_keys(context) k
                WHERE k NOT IN ('meal_slot','dining_mode','situation')) THEN RETURN false; END IF;
            IF context ? 'meal_slot' AND coalesce(context->>'meal_slot','') NOT IN
                ('breakfast','lunch','dinner','snack') THEN RETURN false; END IF;
            IF context ? 'dining_mode' AND coalesce(context->>'dining_mode','') NOT IN
                ('home','eating_out','delivery') THEN RETURN false; END IF;
            IF context ? 'situation' AND (jsonb_typeof(context->'situation') IS DISTINCT FROM 'string'
                OR length(btrim(context->>'situation')) NOT BETWEEN 1 AND 80) THEN RETURN false; END IF;
            IF jsonb_typeof(item->'last_observed_at') IS DISTINCT FROM 'string'
                OR jsonb_typeof(item->'expires_at') IS DISTINCT FROM 'string'
                OR coalesce(item->>'last_observed_at','') !~ '(Z|[+-][0-9]{2}:[0-9]{2})$'
                OR coalesce(item->>'expires_at','') !~ '(Z|[+-][0-9]{2}:[0-9]{2})$'
                THEN RETURN false; END IF;
            observed:=(item->>'last_observed_at')::timestamptz;
            expiry:=(item->>'expires_at')::timestamptz;
            IF NOT isfinite(observed) OR NOT isfinite(expiry) OR expiry<=observed THEN RETURN false; END IF;
            IF jsonb_typeof(item->'evidence_refs') IS DISTINCT FROM 'array' THEN RETURN false; END IF;
            IF jsonb_array_length(item->'evidence_refs') NOT BETWEEN 1 AND 20 THEN RETURN false; END IF;
            IF (SELECT count(*) FROM jsonb_array_elements(item->'evidence_refs')) <>
                (SELECT count(DISTINCT value) FROM jsonb_array_elements(item->'evidence_refs')) THEN RETURN false; END IF;
            FOR ref IN SELECT value FROM jsonb_array_elements(item->'evidence_refs') LOOP
                IF jsonb_typeof(ref) IS DISTINCT FROM 'object' THEN RETURN false; END IF;
                IF NOT ref ?& ARRAY['source_type','source_id']
                    OR EXISTS(SELECT 1 FROM jsonb_object_keys(ref) k WHERE k NOT IN ('source_type','source_id'))
                    OR coalesce(ref->>'source_type','') NOT IN ('conversation_message','meal_feedback','meal_consumption','member_profile')
                    OR jsonb_typeof(ref->'source_id') IS DISTINCT FROM 'string'
                    OR NOT (
 (ref->>'source_type' IN ('meal_feedback','meal_consumption') AND ref->>'source_id' ~ '^ME[0-9]{6}$')
 OR (ref->>'source_type'='conversation_message' AND ref->>'source_id' ~ '^(CM[0-9]{6}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$')
 OR (ref->>'source_type'='member_profile' AND ref->>'source_id' ~ '^(M[0-9]{6}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$')
)
                    THEN RETURN false; END IF;
            END LOOP;
        END LOOP;
    END LOOP;
    RETURN true;
EXCEPTION WHEN invalid_text_representation OR invalid_datetime_format OR datetime_field_overflow
    OR numeric_value_out_of_range THEN RETURN false;
END;
$function$;
COMMIT;
