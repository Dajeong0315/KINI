-- Compensating migration template, not an automatically applied file.
-- Execute in one transaction after inspecting the target and taking a fresh backup.
-- Restore original time fields from the first saved previous_state, then remove v2 columns.
SET LOCAL lock_timeout='3s';
LOCK TABLE public.recipes IN SHARE ROW EXCLUSIVE MODE;
DO $guard$
BEGIN
    IF EXISTS(SELECT 1 FROM public.recipes WHERE cook_time_estimate_version IS NOT NULL
        AND cook_time_estimate_version<>'lg_kini_elapsed_v2') THEN
        RAISE EXCEPTION 'A newer estimate version exists; review rollback manually';
    END IF;
    IF EXISTS(SELECT 1 FROM public.recipes r WHERE r.cook_time_estimate_version='lg_kini_elapsed_v2'
        AND NOT EXISTS(SELECT 1 FROM sources.evidence e WHERE e.release_id=r.release_id AND e.external_id=r.external_id
            AND e.field_name='recipe_time_estimate_v2' AND e.evidence ? 'previous_state')) THEN
        RAISE EXCEPTION 'Missing original time state; restore from offline snapshot';
    END IF;
END;
$guard$;
WITH restored AS (
    UPDATE public.recipes r SET
        estimated_cook_time_minutes=(e.evidence->'previous_state'->>'estimated_cook_time_minutes')::integer,
        cook_time_status=e.evidence->'previous_state'->>'cook_time_status',
        cook_time_estimate_basis=NULL,
        cook_time_step_total_minutes=NULL,
        cook_time_estimate_version=NULL,
        cooking=r.cooking||jsonb_build_object(
            '조리시간_분',e.evidence->'previous_state'->'cooking_time_value',
            '조리시간상태',e.evidence->'previous_state'->'cooking_time_status')
    FROM sources.evidence e WHERE e.release_id=r.release_id AND e.external_id=r.external_id
        AND e.field_name='recipe_time_estimate_v2' AND r.cook_time_estimate_version='lg_kini_elapsed_v2'
    RETURNING r.release_id
)
UPDATE sources.active_data_releases a SET cache_version=cache_version+1,updated_at=now()
WHERE EXISTS(SELECT 1 FROM restored r WHERE r.release_id=a.release_id);
DELETE FROM sources.evidence WHERE field_name='recipe_time_estimate_v2';
ALTER TABLE public.recipes
    DROP CONSTRAINT recipes_time_estimate_details_check,
    DROP COLUMN total_cook_time_minutes,
    DROP COLUMN cook_time_estimate_basis,
    DROP COLUMN cook_time_step_total_minutes,
    DROP COLUMN cook_time_estimate_version;
