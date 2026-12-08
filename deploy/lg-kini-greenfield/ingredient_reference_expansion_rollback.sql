-- TBL-LGK-014-REF-02. Remove only rules and display estimates from this batch.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.ingredients, public.ingredient_conversions, public.recipes
    IN SHARE ROW EXCLUSIVE MODE;

DO $guard$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.ingredient_conversions c
        CROSS JOIN LATERAL jsonb_each(c.source_payload->'unit_rules') u
        WHERE c.source_payload->>'batch_id'='ingredient-reference-expansion-20261208'
          AND u.value->'source_payload'->>'batch_id' IS DISTINCT FROM 'ingredient-reference-expansion-20261208'
    ) THEN
        RAISE EXCEPTION 'An expanded ingredient has newer rules; review before rollback';
    END IF;
END $guard$;

WITH kept AS (
    SELECT c.ingredient_id, c.source_payload,
        coalesce((SELECT jsonb_object_agg(key,value) FROM jsonb_each(c.source_payload->'unit_rules')
            WHERE value->'source_payload'->>'batch_id' IS DISTINCT FROM 'ingredient-reference-expansion-20261208'),
            '{}'::jsonb) AS rules
    FROM public.ingredient_conversions c
    WHERE EXISTS (SELECT 1 FROM jsonb_each(c.source_payload->'unit_rules')
                 WHERE value->'source_payload'->>'batch_id'='ingredient-reference-expansion-20261208')
), updated AS (
    UPDATE public.ingredient_conversions c SET source_payload=jsonb_set(c.source_payload,'{unit_rules}',k.rules)
    FROM kept k WHERE c.ingredient_id=k.ingredient_id AND k.rules<>'{}'::jsonb
    RETURNING c.ingredient_id,c.source_payload
), removed AS (
    DELETE FROM public.ingredient_conversions c USING kept k
    WHERE c.ingredient_id=k.ingredient_id AND k.rules='{}'::jsonb
      AND c.source_payload->>'batch_id'='ingredient-reference-expansion-20261208'
    RETURNING c.ingredient_id
), mirror AS (
    SELECT ingredient_id,source_payload FROM updated
    UNION ALL SELECT ingredient_id,NULL::jsonb FROM removed
)
UPDATE public.ingredients i
SET details=CASE WHEN m.source_payload IS NULL THEN i.details-'중량환산' ELSE
    jsonb_set(i.details,'{중량환산}',jsonb_build_array(m.source_payload-'previous_ingredient_details')) END
FROM mirror m WHERE i.id=m.ingredient_id;

WITH items AS (
    SELECT r.id,e.item,e.position
    FROM public.recipes r CROSS JOIN LATERAL
        jsonb_array_elements(r.cooking->'재료_g_표시'->'items') WITH ORDINALITY e(item,position)
    WHERE r.cooking->'재료_g_표시'->>'reference_expansion_batch'='ingredient-reference-expansion-20261208'
), lines AS (
    SELECT i.id,i.position,s.line_pos,
           (s.line->'환산출처'->>'batch_id')='ingredient-reference-expansion-20261208' AS touched,
           CASE WHEN s.line->'환산출처'->>'batch_id'='ingredient-reference-expansion-20261208' THEN
                s.line-'환산출처'-'중량_g' || jsonb_build_object('근거','환산 기준 확인 필요')
                ELSE s.line END AS line
    FROM items i CROSS JOIN LATERAL jsonb_array_elements(i.item->'원문_행') WITH ORDINALITY s(line,line_pos)
), totals AS (
    SELECT id,position,jsonb_agg(line ORDER BY line_pos) AS sources,
           count(*) FILTER (WHERE NOT line ? '중량_g') AS unknown_count,
           sum((line->>'중량_g')::numeric) AS subtotal,
           bool_or(line->>'근거' IN ('기존 환산 참고','식자재 단위 환산 참고','공식 자료 계량 참고')) AS estimated
    FROM lines GROUP BY id,position HAVING bool_or(touched)
), restored AS (
    SELECT i.id,jsonb_agg(CASE WHEN t.sources IS NULL THEN i.item ELSE i.item || jsonb_build_object(
        '원문_행',t.sources,'추정',t.estimated,'미확인_분량_수',t.unknown_count,
        '중량_g',CASE WHEN t.unknown_count=0 THEN t.subtotal END,
        '확인된_부분중량_g',CASE WHEN t.unknown_count>0 THEN t.subtotal END)
        END ORDER BY i.position) AS items
    FROM items i LEFT JOIN totals t USING (id,position) GROUP BY i.id
)
UPDATE public.recipes r SET cooking=jsonb_set(r.cooking,'{재료_g_표시}',
    (r.cooking->'재료_g_표시')-'reference_expansion_batch' || jsonb_build_object('items',d.items))
FROM restored d WHERE r.id=d.id;
COMMIT;
