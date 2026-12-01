-- Requires supabase_recipe_time_estimate_schema.sql.
-- Source instructions are read only; only the estimate fields are updated.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '45s';

CREATE OR REPLACE FUNCTION kini_private.estimate_recipe_elapsed_time(
    recipe_method text, recipe_category text, recipe_steps text[]
) RETURNS TABLE (
    estimated_minutes integer, estimate_basis text, step_total_minutes numeric
)
LANGUAGE sql IMMUTABLE SECURITY INVOKER SET search_path = pg_catalog AS $duration$
    WITH cleaned AS (
        SELECT regexp_replace(
            replace(normalize(coalesce(raw_step, ''), NFKC), chr(92) || 'n', ' '),
            '[[:space:]]+', ' ', 'g'
        ) AS step
        FROM unnest(recipe_steps) AS input(raw_step)
    ),
    step_work AS (
        SELECT step,
            CASE
                WHEN step ~ '(밥솥|취사|밥을[[:space:]]*짓|밥을[[:space:]]*지어)' THEN 30
                WHEN step ~ '(발효|숙성|휴지|굳힌|얼린|얼리|냉장고에[[:space:]]*(넣|두))' THEN 20
                WHEN step ~ '(불린|불리|불려)' THEN 20
                WHEN step ~ '(오븐|에어프라이어|찐다|쪄|삶는다|삶아|끓인다|끓여|삶은 뒤)' THEN 12
                WHEN step ~ '(데친|데쳐|데치|예열)' THEN 4
                WHEN step ~ '(굽는다|구운|구워|볶는다|볶아|튀긴|튀겨|부친|부쳐|졸인|조린|조려)' THEN 7
                WHEN step ~ '(썰|자른|채[[:space:]]*치|손질|다진|다져|껍질을[[:space:]]*벗)' THEN 4
                ELSE 2
            END AS work_minutes,
            CASE
                WHEN step ~ '(하룻밤|하룻[[:space:]]+밤|밤새|하루[[:space:]]*전)' THEN 480
                WHEN step ~ '(하루|24[[:space:]]*시간)' AND step ~ '(숙성|냉장|불린|불리|재운|재워|말린|두었다|둔다|두고)' THEN 1440
                WHEN step ~ '반나절' THEN 360
                ELSE 0
            END AS text_wait_minutes
        FROM cleaned WHERE btrim(step) <> ''
    ),
    per_step AS (
        SELECT work.work_minutes,
            greatest(work.text_wait_minutes, coalesce(duration.minutes, 0)) AS timed_minutes
        FROM step_work AS work
        LEFT JOIN LATERAL (
            SELECT sum(
                CASE WHEN part[3] IS NULL
                    THEN part[1]::numeric * scale.end_factor
                    ELSE greatest(part[1]::numeric * coalesce(scale.start_factor, scale.end_factor),
                                  part[3]::numeric * scale.end_factor)
                END
            ) AS minutes
            FROM regexp_matches(
                work.step,
                '(?<![0-9./])([0-9]{1,3}(?:[.][0-9]{1,2})?)[[:space:]]*(?:(시간|분|초|일)?[[:space:]]*[~〜∼–—-][[:space:]]*([0-9]{1,3}(?:[.][0-9]{1,2})?)[[:space:]]*)?(시간|분|초|일)(?![량과차째])',
                'g'
            ) AS found(part)
            CROSS JOIN LATERAL (
                SELECT
                    CASE part[2] WHEN '시간' THEN 60 WHEN '분' THEN 1
                        WHEN '초' THEN 1::numeric / 60 WHEN '일' THEN 1440 END AS start_factor,
                    CASE part[4] WHEN '시간' THEN 60 WHEN '분' THEN 1
                        WHEN '초' THEN 1::numeric / 60 WHEN '일' THEN 1440 END AS end_factor
            ) AS scale
            WHERE (part[4] <> '일' AND part[2] IS DISTINCT FROM '일')
                OR work.step ~ '(숙성|냉장|불린|불리|재운|재워|말린|두었다|둔다|두고|일간)'
        ) AS duration ON true
    ),
    total AS (
        SELECT coalesce(sum(timed_minutes), 0) AS step_minutes,
            coalesce(sum(CASE WHEN timed_minutes = 0 THEN work_minutes
                              ELSE greatest(timed_minutes, work_minutes)
                                    + CASE WHEN work_minutes >= 12 THEN 3 ELSE 1 END END), 0) AS elapsed
        FROM per_step
    ),
    method_floor AS (
        SELECT CASE
            WHEN recipe_category IN ('밥', '죽') AND recipe_method IN ('끓이기', '찌기') THEN 30
            WHEN recipe_method = '찌기' THEN 20
            WHEN recipe_method = '끓이기' THEN 20
            WHEN recipe_method IN ('굽기', '튀기기') THEN 20
            WHEN recipe_method = '볶기' THEN 15
            ELSE 10
        END AS minutes
    )
    SELECT
        (5 * ceil(greatest(method_floor.minutes, total.elapsed + 3) / 5))::integer,
        CASE WHEN total.step_minutes > 0 THEN 'step_duration' ELSE 'method_and_steps' END,
        round(total.step_minutes, 3)
    FROM total CROSS JOIN method_floor;
$duration$;

REVOKE EXECUTE ON FUNCTION kini_private.estimate_recipe_elapsed_time(text, text, text[])
    FROM PUBLIC, anon, authenticated, service_role, kini_app;

-- Cover the active, approved COOKRCP01 release only. The source or verified
-- column is deliberately never changed, and a repeat invocation is idempotent.
WITH active AS (
    SELECT a.release_id
    FROM public.active_data_releases AS a
    JOIN public.data_sources AS s ON s.code = a.source_code AND s.rights_status = 'approved'
    WHERE a.source_code = 'mfds_recipe'
),
instructions AS (
    SELECT step.release_id, step.recipe_id,
        array_agg(step.instruction ORDER BY step.step_no) AS steps
    FROM public.catalog_recipe_steps AS step
    JOIN active AS a ON a.release_id = step.release_id
    GROUP BY step.release_id, step.recipe_id
),
estimates AS (
    SELECT r.release_id, r.external_id, e.*
    FROM public.catalog_recipes AS r
    JOIN active AS a ON a.release_id = r.release_id
    LEFT JOIN instructions AS i ON i.release_id = r.release_id AND i.recipe_id = r.external_id
    CROSS JOIN LATERAL kini_private.estimate_recipe_elapsed_time(r.method, r.category, i.steps) AS e
    WHERE r.cook_time_minutes IS NULL
), updated AS (
UPDATE public.catalog_recipes AS r
SET estimated_cook_time_minutes = e.estimated_minutes,
    cook_time_estimate_basis = e.estimate_basis,
    cook_time_step_total_minutes = e.step_total_minutes,
    cook_time_estimate_version = 'mfds_elapsed_v1'
FROM estimates AS e
WHERE (r.release_id, r.external_id) = (e.release_id, e.external_id)
  AND (r.estimated_cook_time_minutes, r.cook_time_estimate_basis, r.cook_time_step_total_minutes,
       r.cook_time_estimate_version)
      IS DISTINCT FROM (e.estimated_minutes, e.estimate_basis, e.step_total_minutes, 'mfds_elapsed_v1')
RETURNING r.release_id
)
UPDATE public.active_data_releases AS a
SET cache_version = cache_version + 1, updated_at = now()
WHERE a.source_code = 'mfds_recipe'
  AND EXISTS (SELECT 1 FROM updated WHERE updated.release_id = a.release_id);

COMMIT;
