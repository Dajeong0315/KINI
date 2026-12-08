-- Restore the input rules and ingredient JSON for the gram display batch.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.ingredients, public.ingredient_conversions, public.recipes
    IN SHARE ROW EXCLUSIVE MODE;
DO $guard$
BEGIN
    IF (SELECT count(*) FROM public.ingredient_conversions
        WHERE source_payload->>'consolidation_batch'='grams-display-20261208') <> 46
    OR (SELECT count(*) FROM public.recipes
        WHERE cooking->'재료_g_표시'->>'batch_id'='grams-display-20261208') <> 1385
    OR EXISTS (
        SELECT 1 FROM public.ingredient_conversions c JOIN public.ingredients i ON i.id=c.ingredient_id
        WHERE c.source_payload->>'consolidation_batch'='grams-display-20261208' AND (
           to_jsonb(c)-'source_payload'-'ingredient_name'
             IS DISTINCT FROM (c.source_payload->'unit_rules'->c.unit_name)-'source_payload'-'ingredient_name'
           OR i.details->'중량환산' IS DISTINCT FROM jsonb_build_array(c.source_payload-'previous_ingredient_details'))
    ) THEN
        RAISE EXCEPTION 'Batch or consolidated rows changed; review before restoring';
    END IF;
END $guard$;

UPDATE public.ingredients i
SET details=CASE WHEN jsonb_typeof(c.source_payload->'previous_ingredient_details')='array'
       THEN jsonb_set(i.details,'{중량환산}',c.source_payload->'previous_ingredient_details')
       ELSE i.details-'중량환산' END
FROM public.ingredient_conversions c WHERE i.id=c.ingredient_id
  AND c.source_payload->>'consolidation_batch'='grams-display-20261208';

WITH restored AS (
    SELECT c.ingredient_id,c.rule_no,jsonb_populate_record(NULL::public.ingredient_conversions,u.value) AS original
    FROM public.ingredient_conversions c
    CROSS JOIN LATERAL jsonb_each(c.source_payload->'unit_rules') u
    WHERE c.source_payload->>'consolidation_batch'='grams-display-20261208'
), reset AS (
    UPDATE public.ingredient_conversions c SET source_payload=(r.original).source_payload
    FROM restored r WHERE c.ingredient_id=r.ingredient_id AND c.rule_no=r.rule_no
      AND c.rule_no=(r.original).rule_no
    RETURNING c.ingredient_id
)
INSERT INTO public.ingredient_conversions
    (ingredient_id, rule_no, unit_name, basis_quantity, grams, is_estimated, is_default, source_payload)
SELECT (r.original).ingredient_id, (r.original).rule_no, (r.original).unit_name,
       (r.original).basis_quantity, (r.original).grams, (r.original).is_estimated,
       (r.original).is_default, (r.original).source_payload
FROM restored r WHERE r.rule_no<>(r.original).rule_no;

UPDATE public.recipes SET cooking=cooking-'재료_g_표시'
WHERE cooking->'재료_g_표시'->>'batch_id'='grams-display-20261208';
COMMIT;
