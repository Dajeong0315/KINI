-- Target: new LG_KINI only (rgmtyjsmojsfqzdzawvu), never the existing team app DB.
-- Created with supabase migration new kini_recipe_time_details.
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='45s';
LOCK TABLE public.recipes IN SHARE ROW EXCLUSIVE MODE;

ALTER TABLE public.recipes
    ADD COLUMN total_cook_time_minutes integer GENERATED ALWAYS AS
        (coalesce(cook_time_minutes,estimated_cook_time_minutes)) STORED,
    ADD COLUMN cook_time_estimate_basis text,
    ADD COLUMN cook_time_step_total_minutes numeric(12,3),
    ADD COLUMN cook_time_estimate_version text;

COMMENT ON COLUMN public.recipes.total_cook_time_minutes IS
    'Elapsed minutes including preparation and waits. Generated from verified cook_time_minutes, otherwise estimated_cook_time_minutes. Check cook_time_status and display estimates as approximate.';
COMMENT ON COLUMN public.recipes.cook_time_estimate_basis IS
    'step_duration: source step duration hints plus estimated untimed work; method_and_steps: documented heuristics only. Neither is a verified total.';
COMMENT ON COLUMN public.recipes.cook_time_step_total_minutes IS
    'Sum of numeric duration upper bounds and qualitative wait conversions in minutes, excluding repeat intervals. Not a verified total.';
COMMENT ON COLUMN public.recipes.cook_time_estimate_version IS
    'Version of the reproducible estimator; per-step analysis is in sources.evidence field recipe_time_estimate_v2.';

-- Backfill body is embedded below to keep this migration self-contained.
-- BEGIN RECIPE_TIME_BACKFILL_V2
-- LG_KINI only: source-driven, repeatable recipe time estimation.
-- Requires the four columns from kini_recipe_time_details.
-- pg_temp keeps the estimator out of the permanent application API.
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '45s';
CREATE TEMP TABLE IF NOT EXISTS lg_kini_recipe_time_changes (
    release_id uuid PRIMARY KEY
) ON COMMIT DROP;
TRUNCATE pg_temp.lg_kini_recipe_time_changes;

CREATE OR REPLACE FUNCTION pg_temp.lg_kini_recipe_elapsed_v2(
    recipe_method text, recipe_category text, recipe_steps jsonb
) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE SECURITY INVOKER SET search_path = pg_catalog AS $recipe_time$
DECLARE
    item record; step text; parts text[]; explicit_minutes numeric;
    start_factor numeric; end_factor numeric; value_minutes numeric;
    qualitative_minutes numeric; inferred_wait numeric; work_minutes integer;
    timed_minutes numeric; elapsed_minutes numeric := 0; step_total numeric := 0;
    method_floor integer; estimated integer; details jsonb := '[]'::jsonb;
    matches jsonb; assumptions jsonb; review_required boolean := false;
    duration_pattern text := $rx$(?<![0-9./])([0-9]{1,4}(?:[.][0-9]{1,2})?)[[:space:]]*(?:(시간|분|초|일)?[[:space:]]*[~〜∼～–—-][[:space:]]*([0-9]{1,4}(?:[.][0-9]{1,2})?)[[:space:]]*)?(시간|분|초|일)(?![량과차째의])(?!(?:[[:space:]]*)(?:마다|간격))$rx$;
BEGIN
    IF recipe_steps IS NULL OR jsonb_typeof(recipe_steps) <> 'array'
       OR jsonb_array_length(recipe_steps) = 0 THEN
        RETURN NULL;
    END IF;
    FOR item IN SELECT value, ordinality FROM jsonb_array_elements(recipe_steps) WITH ORDINALITY LOOP
        step := regexp_replace(replace(normalize(coalesce(item.value->>'설명', ''), NFKC), chr(92)||'n', ' '), '[[:space:]]+', ' ', 'g');
        IF btrim(step) = '' THEN CONTINUE; END IF;
        explicit_minutes := 0; matches := '[]'::jsonb; assumptions := '[]'::jsonb;
        FOR parts IN SELECT regexp_matches(step, duration_pattern, 'g') LOOP
            IF parts[4] = '일' OR parts[2] = '일' THEN
                IF step !~ '(숙성|냉장|불린|불리|재운|재워|절여|절인|말린|두었다|둔다|두고|일간|후부터|지나)' THEN CONTINUE; END IF;
            END IF;
            end_factor := CASE parts[4] WHEN '시간' THEN 60 WHEN '분' THEN 1 WHEN '초' THEN 1::numeric/60 WHEN '일' THEN 1440 END;
            start_factor := CASE parts[2] WHEN '시간' THEN 60 WHEN '분' THEN 1 WHEN '초' THEN 1::numeric/60 WHEN '일' THEN 1440 ELSE end_factor END;
            value_minutes := CASE WHEN parts[3] IS NULL THEN parts[1]::numeric*end_factor
                ELSE greatest(parts[1]::numeric*start_factor,parts[3]::numeric*end_factor) END;
            explicit_minutes := explicit_minutes + value_minutes;
            matches := matches || jsonb_build_array(jsonb_build_object('parts',to_jsonb(parts),'minutes',round(value_minutes,3)));
        END LOOP;
        qualitative_minutes := CASE
            WHEN step ~ '(하룻밤|하룻[[:space:]]+밤|밤새)' THEN 480
            WHEN step ~ '반나절' THEN 360
            WHEN step ~ '하루' AND step ~ '(숙성|냉장|불린|불리|재운|재워|절여|절인|말린|두었다|둔다|두고|하루[[:space:]]*전)' THEN 1440
            WHEN step ~ '두[[:space:]]*시간' THEN 120
            WHEN step ~ '한[[:space:]]*시간' THEN 60
            WHEN step ~ '반[[:space:]]*시간' THEN 30
            ELSE 0 END;
        timed_minutes := greatest(explicit_minutes,qualitative_minutes);
        IF qualitative_minutes > explicit_minutes THEN
            assumptions := assumptions || '"qualitative_wait_conversion"'::jsonb;
        END IF;
        work_minutes := CASE
            WHEN step ~ '(팥|콩)' AND step ~ '(삶는다|삶아[[:space:]]|삶아준다|삶고)' THEN 60
            WHEN step ~ '(밥솥|취사|밥을[[:space:]]*짓|밥을[[:space:]]*지어)' THEN 30
            WHEN step ~ '(오븐|에어프라이어|찐다|쪄|삶는다|삶아[[:space:]]|삶아준다|삶고|끓인다|끓여)' THEN 12
            WHEN step ~ '(데친|데쳐|데치|예열)' THEN 4
            WHEN step ~ '(굽는다|구운|구워|볶는다|볶아|튀긴|튀겨|부친|부쳐|졸인|조린|조려)' THEN 7
            WHEN step ~ '(썰|자른|채[[:space:]]*치|손질|다진|다져|껍질을[[:space:]]*벗)' THEN 4
            WHEN step ~ '(씻|세척)' THEN 3
            ELSE 2 END;
        inferred_wait := CASE
            WHEN step ~ '(냉동실|얼린다|얼린 뒤|얼리면서|얼려|얼려준다)' THEN 240
            WHEN step ~ '(말린다|말려준다|건조한다)' THEN 240
            WHEN step ~ '(발효|숙성)' THEN 60
            WHEN step ~ '(얼음물|찬물)' AND step ~ '(식혀|식힌)' THEN 5
            WHEN step ~ '(휴지|냉장고에[[:space:]]*(넣|두))' THEN 30
            WHEN step ~ '(식혀|식힌)' THEN 15
            WHEN step ~ '(불린|불리|불려)' THEN 30
            ELSE 0 END;
        IF timed_minutes > 0 THEN
            elapsed_minutes := elapsed_minutes + timed_minutes + CASE WHEN work_minutes >= 12 THEN 3 ELSE 1 END;
        ELSE
            elapsed_minutes := elapsed_minutes + greatest(work_minutes,inferred_wait);
            assumptions := assumptions || '"untimed_step_work"'::jsonb;
            IF inferred_wait > 0 THEN
                review_required := true;
                assumptions := assumptions || '"unspecified_wait_default"'::jsonb;
            END IF;
        END IF;
        IF step ~ '[0-9][[:space:]]*(시간|분|초)[[:space:]]*(마다|간격)' THEN
            review_required := true;
            assumptions := assumptions || '"repeat_interval_excluded"'::jsonb;
        END IF;
        step_total := step_total + timed_minutes;
        details := details || jsonb_build_array(jsonb_build_object(
            'step_no',item.ordinality,'duration_matches',matches,'explicit_minutes',round(explicit_minutes,3),
            'qualitative_minutes',qualitative_minutes,'inferred_wait_minutes',CASE WHEN timed_minutes=0 THEN inferred_wait ELSE 0 END,
            'work_minutes',work_minutes,'assumptions',assumptions));
    END LOOP;
    IF jsonb_array_length(details)=0 THEN RETURN NULL; END IF;
    method_floor := CASE
        WHEN recipe_category IN ('밥','죽') AND recipe_method IN ('끓이기','찌기') THEN 30
        WHEN recipe_method IN ('찌기','끓이기','굽기','튀기기') THEN 20
        WHEN recipe_method='볶기' THEN 15 ELSE 10 END;
    estimated := (5*ceil(greatest(method_floor,elapsed_minutes+3)/5))::integer;
    RETURN jsonb_build_object('estimated_minutes',estimated,'estimate_basis',CASE WHEN step_total>0 THEN 'step_duration' ELSE 'method_and_steps' END,
        'step_total_minutes',round(step_total,3),'version','lg_kini_elapsed_v2','review_required',review_required,
        'scope','preparation_and_waits_sequential_upper_assumption','step_count',jsonb_array_length(details),'steps',details);
END;
$recipe_time$;
REVOKE ALL ON FUNCTION pg_temp.lg_kini_recipe_elapsed_v2(text,text,jsonb) FROM PUBLIC;

DO $guard$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM sources.active_data_releases a JOIN sources.registry s ON s.code=a.source_code
       WHERE a.source_code='mfds_recipe' AND s.rights_status='approved') THEN
        RAISE EXCEPTION 'Approved active mfds_recipe release is required';
    END IF;
END;
$guard$;

-- Cache the per-recipe analysis once; no catalog record IDs are hardcoded.
CREATE TEMP TABLE lg_kini_recipe_time_analysis ON COMMIT DROP AS
SELECT r.id,r.release_id,r.external_id,
    pg_temp.lg_kini_recipe_elapsed_v2(r.cooking->>'조리방법',r.category,r.cooking_steps) AS result,
    jsonb_build_object('estimated_cook_time_minutes',r.estimated_cook_time_minutes,'cook_time_status',r.cook_time_status,
        'cooking_time_value',r.cooking->'조리시간_분','cooking_time_status',r.cooking->'조리시간상태') AS previous_state,
    md5(r.cooking_steps::text) AS steps_md5
FROM public.recipes r JOIN sources.active_data_releases a ON a.release_id=r.release_id AND a.source_code='mfds_recipe'
WHERE r.cook_time_minutes IS NULL;

DO $coverage$
BEGIN
    IF EXISTS(SELECT 1 FROM pg_temp.lg_kini_recipe_time_analysis WHERE result IS NULL) THEN
        RAISE EXCEPTION 'Missing usable recipe steps: refuse incomplete backfill';
    END IF;
END;
$coverage$;

WITH changed AS (
    UPDATE public.recipes r SET
        estimated_cook_time_minutes=(a.result->>'estimated_minutes')::integer,
        cook_time_estimate_basis=a.result->>'estimate_basis',
        cook_time_step_total_minutes=(a.result->>'step_total_minutes')::numeric,
        cook_time_estimate_version=a.result->>'version',
        cook_time_status='추정',
        cooking=r.cooking||jsonb_build_object('조리시간_분',(a.result->>'estimated_minutes')::integer,'조리시간상태','추정')
    FROM pg_temp.lg_kini_recipe_time_analysis a WHERE r.id=a.id AND
       (r.estimated_cook_time_minutes,r.cook_time_estimate_basis,r.cook_time_step_total_minutes,r.cook_time_estimate_version,r.cook_time_status,r.cooking->'조리시간_분',r.cooking->>'조리시간상태')
       IS DISTINCT FROM ((a.result->>'estimated_minutes')::integer,a.result->>'estimate_basis',(a.result->>'step_total_minutes')::numeric,a.result->>'version','추정',to_jsonb((a.result->>'estimated_minutes')::integer),'추정')
    RETURNING r.release_id
)
INSERT INTO pg_temp.lg_kini_recipe_time_changes SELECT DISTINCT release_id FROM changed ON CONFLICT DO NOTHING;

INSERT INTO sources.evidence(release_id,external_id,field_name,evidence)
SELECT release_id,external_id,'recipe_time_estimate_v2',
    result||jsonb_build_object('method','source_steps_and_documented_heuristics','source_steps_md5',steps_md5,
        'source_documentation','https://www.foodsafetykorea.go.kr/api/newDatasetDetail.do?svc_no=COOKRCP01',
        'previous_state',previous_state)
FROM pg_temp.lg_kini_recipe_time_analysis
ON CONFLICT(release_id,external_id,field_name) DO UPDATE
SET evidence=excluded.evidence||jsonb_build_object('previous_state',sources.evidence.evidence->'previous_state')
WHERE (sources.evidence.evidence-'previous_state') IS DISTINCT FROM (excluded.evidence-'previous_state');

UPDATE sources.active_data_releases a SET cache_version=cache_version+1,updated_at=now()
WHERE a.source_code='mfds_recipe' AND EXISTS(SELECT 1 FROM pg_temp.lg_kini_recipe_time_changes c WHERE c.release_id=a.release_id);
DROP TABLE pg_temp.lg_kini_recipe_time_analysis;

-- END RECIPE_TIME_BACKFILL_V2
ALTER TABLE public.recipes ADD CONSTRAINT recipes_time_estimate_details_check CHECK (
    num_nonnulls(cook_time_estimate_basis,cook_time_step_total_minutes,cook_time_estimate_version)=0
    OR (num_nonnulls(cook_time_estimate_basis,cook_time_step_total_minutes,cook_time_estimate_version)=3
        AND estimated_cook_time_minutes IS NOT NULL
        AND cook_time_estimate_basis IN ('step_duration','method_and_steps')
        AND cook_time_step_total_minutes>=0 AND cook_time_step_total_minutes<'Infinity'::numeric
        AND estimated_cook_time_minutes>=cook_time_step_total_minutes
        AND btrim(cook_time_estimate_version)<>'')) NOT VALID;
ALTER TABLE public.recipes VALIDATE CONSTRAINT recipes_time_estimate_details_check;

