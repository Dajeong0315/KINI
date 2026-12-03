-- Compensation template; not automatically applied. Run in one transaction.
-- Refuse to overwrite a newer/manual estimate. Keep migration history intact.
SET LOCAL lock_timeout='3s';
LOCK TABLE public.recipes IN SHARE ROW EXCLUSIVE MODE;
DO $guard$
BEGIN
 IF EXISTS(SELECT 1 FROM public.recipes r JOIN sources.evidence e USING(release_id,external_id)
   WHERE e.field_name='recipe_time_practical_v3' AND
    (r.estimated_cook_time_minutes IS DISTINCT FROM (e.evidence->>'minutes')::integer
     OR NOT e.evidence?'previous_state')) THEN
   RAISE EXCEPTION 'Recipe time changed or original state missing; review rollback';
 END IF;
END;
$guard$;
ALTER TABLE public.recipes
 ADD COLUMN cook_time_minutes integer CHECK(cook_time_minutes>0),
 ADD COLUMN cook_time_status text,
 ADD COLUMN cook_time_estimate_basis text,
 ADD COLUMN cook_time_step_total_minutes numeric(12,3),
 ADD COLUMN cook_time_estimate_version text;
WITH restored AS (
 UPDATE public.recipes r SET
  estimated_cook_time_minutes=(e.evidence->'previous_state'->>'estimated_cook_time_minutes')::integer,
  cook_time_minutes=(e.evidence->'previous_state'->>'cook_time_minutes')::integer,
  cook_time_status=e.evidence->'previous_state'->>'cook_time_status',
  cook_time_estimate_basis=e.evidence->'previous_state'->>'cook_time_estimate_basis',
  cook_time_step_total_minutes=(e.evidence->'previous_state'->>'cook_time_step_total_minutes')::numeric,
  cook_time_estimate_version=e.evidence->'previous_state'->>'cook_time_estimate_version',
  cooking=r.cooking
    ||CASE WHEN (e.evidence->'previous_state'->>'had_cooking_time')::boolean
       THEN jsonb_build_object('조리시간_분',e.evidence->'previous_state'->'cooking_time_value') ELSE '{}'::jsonb END
    ||CASE WHEN (e.evidence->'previous_state'->>'had_cooking_status')::boolean
       THEN jsonb_build_object('조리시간상태',e.evidence->'previous_state'->'cooking_time_status') ELSE '{}'::jsonb END
 FROM sources.evidence e WHERE e.release_id=r.release_id AND e.external_id=r.external_id AND e.field_name='recipe_time_practical_v3'
 RETURNING r.release_id
)
UPDATE sources.active_data_releases a SET cache_version=cache_version+1,updated_at=now()
WHERE EXISTS(SELECT 1 FROM restored r WHERE r.release_id=a.release_id);
ALTER TABLE public.recipes
 ADD COLUMN total_cook_time_minutes integer GENERATED ALWAYS AS(coalesce(cook_time_minutes,estimated_cook_time_minutes)) STORED,
 ADD CONSTRAINT recipes_time_estimate_details_check CHECK(
   num_nonnulls(cook_time_estimate_basis,cook_time_step_total_minutes,cook_time_estimate_version)=0
   OR(num_nonnulls(cook_time_estimate_basis,cook_time_step_total_minutes,cook_time_estimate_version)=3
    AND estimated_cook_time_minutes IS NOT NULL
    AND cook_time_estimate_basis IN('step_duration','method_and_steps')
    AND cook_time_step_total_minutes>=0 AND cook_time_step_total_minutes<'Infinity'::numeric
    AND estimated_cook_time_minutes>=cook_time_step_total_minutes AND btrim(cook_time_estimate_version)<>''));
DELETE FROM sources.evidence WHERE field_name='recipe_time_practical_v3';
