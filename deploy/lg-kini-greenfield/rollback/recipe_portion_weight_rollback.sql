-- Optional restoration of this batch only. Never run as an automatic migration.
-- Source evidence remains; later-edited recipe rows are skipped.
BEGIN;
WITH restored AS (
  UPDATE public.recipes r
  SET servings=(e.evidence->>'previous_servings')::numeric,
      cooking=e.evidence->'previous_cooking'
  FROM sources.evidence e
  WHERE e.field_name='recipe_portion_weight_backfill'
    AND e.evidence->>'batch_id'='recipe-portions-20261207-v3'
    AND r.id=e.evidence->>'recipe_id'
    AND md5(to_jsonb(r)::text)=e.evidence->>'applied_row_fingerprint'
  RETURNING r.id
)
SELECT count(*) AS restored_rows FROM restored;
COMMIT;
