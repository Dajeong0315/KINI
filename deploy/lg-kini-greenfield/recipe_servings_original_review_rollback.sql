-- Optional rollback of the second investigation only. Not run as a migration.
-- Keep evidence and avoid overwriting subsequent edits.
BEGIN;
WITH reviewed AS (
  SELECT r.id,e.evidence
  FROM public.recipes r JOIN sources.evidence e
    ON e.release_id=r.release_id AND e.external_id=r.external_id
  WHERE e.field_name='recipe_servings_original_site_review'
    AND e.evidence->>'batch_id'='recipe-servings-original-review-20261207-v2'
    AND e.evidence->>'status'='source_confirmed'
    AND r.cooking->'인분추정'->>'batch_id'='recipe-servings-original-review-20261207-v2'
    AND r.servings=1
    AND r.ingredients_text='다슬기살 20g, 호박잎 20g , 부추 15g, 달걀 15g, 물 300g, 된장 8g, 국멸치 5g, 건다시마 2.5g, 파 5g, 다진 마늘 5g'
), restored AS (
  UPDATE public.recipes r
  SET servings=(e.evidence->>'previous_servings')::numeric,
      cooking=(r.cooking - '인분상태' - '인분추정' - '재료검증상태')
        || jsonb_build_object('인분상태',e.evidence->'previous_cooking_status',
                              '인분추정',e.evidence->'previous_cooking_estimate')
        || CASE WHEN e.evidence->'previous_ingredient_status' IS DISTINCT FROM 'null'::jsonb
                THEN jsonb_build_object('재료검증상태',e.evidence->'previous_ingredient_status') ELSE '{}'::jsonb END
  FROM reviewed e WHERE r.id=e.id
  RETURNING r.id
)
SELECT count(*) AS restored_rows FROM restored;
COMMIT;
