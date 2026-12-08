-- Optional rollback of the 2026-12-07 estimate batch; NOT run as a migration.
-- Preserve audit evidence. Only revert rows still carrying this batch's values.
BEGIN;
WITH reviewed AS (
  SELECT e.evidence, r.id
  FROM sources.evidence e
  JOIN public.recipes r
    ON r.release_id=e.release_id AND r.external_id=e.external_id
  WHERE e.field_name='recipe_servings_estimate_review'
    AND e.evidence->>'batch_id'='recipe-servings-estimate-20261207-v1'
    AND r.cooking->'인분추정'->>'batch_id'='recipe-servings-estimate-20261207-v1'
    AND r.servings IS NOT DISTINCT FROM (e.evidence->>'servings')::numeric
    AND md5(coalesce(r.ingredients_text,''))=e.evidence->>'source_text_md5'
), restored AS (
  UPDATE public.recipes r
  SET servings=(v.evidence->>'previous_servings')::numeric,
      cooking=(r.cooking - '인분상태' - '인분추정')
        || CASE WHEN v.evidence->'previous_cooking_status' IS DISTINCT FROM 'null'::jsonb
                THEN jsonb_build_object('인분상태',v.evidence->'previous_cooking_status') ELSE '{}'::jsonb END
        || CASE WHEN v.evidence->'previous_cooking_estimate' IS DISTINCT FROM 'null'::jsonb
                THEN jsonb_build_object('인분추정',v.evidence->'previous_cooking_estimate') ELSE '{}'::jsonb END
  FROM reviewed v WHERE r.id=v.id
  RETURNING r.id
)
SELECT count(*) AS restored_rows FROM restored;
COMMIT;
