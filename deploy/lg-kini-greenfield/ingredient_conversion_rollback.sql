-- TBL-LGK-014-ROLLBACK-01 / parent TBL-LGK-014.
-- Compensation for ingredient-conversions-20261208-v1 only. Not auto-executed.
-- Tested with BEGIN/ROLLBACK on LG_KINI; do not execute against another project.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.ingredient_conversions IN SHARE ROW EXCLUSIVE MODE;
DO $guard$
BEGIN
 PERFORM 1 FROM public.ingredients WHERE id IN
   (SELECT ingredient_id FROM public.ingredient_conversions
    WHERE source_payload->>'batch_id'='ingredient-conversions-20261208-v1') FOR UPDATE;
 IF (SELECT count(*) FROM public.ingredient_conversions
     WHERE source_payload->>'batch_id'='ingredient-conversions-20261208-v1') <> 105
 OR EXISTS (
   SELECT 1 FROM public.ingredient_conversions c JOIN public.ingredients i ON i.id=c.ingredient_id
   WHERE c.source_payload->>'batch_id'='ingredient-conversions-20261208-v1'
   AND (c.grams <> (c.source_payload->>'중량_g')::numeric
        OR c.basis_quantity <> (c.source_payload->>'기준수량')::numeric
        OR c.unit_name <> c.source_payload->>'단위'
        OR c.is_estimated IS NOT TRUE OR c.is_default IS NOT TRUE
        OR NOT (COALESCE(i.details->'중량환산','[]'::jsonb) @> jsonb_build_array(c.source_payload)))) THEN
   RAISE EXCEPTION 'Batch was edited or is incomplete; review before rollback';
 END IF;
END $guard$;
WITH changed AS (
 SELECT i.id, COALESCE((SELECT jsonb_agg(v ORDER BY n)
 FROM jsonb_array_elements(i.details->'중량환산') WITH ORDINALITY AS t(v,n)
 WHERE COALESCE(v->>'batch_id','')<>'ingredient-conversions-20261208-v1'),'[]'::jsonb) kept
 FROM public.ingredients i WHERE EXISTS (
 SELECT 1 FROM public.ingredient_conversions c WHERE c.ingredient_id=i.id
 AND c.source_payload->>'batch_id'='ingredient-conversions-20261208-v1')
)
UPDATE public.ingredients i SET details=CASE WHEN c.kept='[]'::jsonb
 THEN i.details-'중량환산' ELSE jsonb_set(i.details,'{중량환산}',c.kept) END
FROM changed c WHERE i.id=c.id;
DELETE FROM public.ingredient_conversions
WHERE source_payload->>'batch_id'='ingredient-conversions-20261208-v1';
COMMIT;
