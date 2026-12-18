-- TBL-LGK-014-REF-02. Render using scripts/catalog/ingredient_reference_expansion.py.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.ingredients, public.ingredient_conversions, public.recipes,
    public.recipe_ingredients IN SHARE ROW EXCLUSIVE MODE;

DO $load$
BEGIN
    PERFORM set_config('kini.reviewed_conversion_refs', (/* reviewed reference JSON */)::text, true);
END $load$;

DO $guard$
BEGIN
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(current_setting('kini.reviewed_conversion_refs')::jsonb) a(ref)
               LEFT JOIN public.ingredients i
               ON i.name=a.ref->>'name' WHERE i.id IS NULL)
       OR EXISTS (SELECT 1 FROM public.ingredient_conversions GROUP BY ingredient_id HAVING count(*)>1)
       OR EXISTS (SELECT 1 FROM public.ingredient_conversions WHERE NOT source_payload ? 'unit_rules')
       OR EXISTS (SELECT 1 FROM public.ingredients i WHERE i.details ? '중량환산'
                  AND NOT EXISTS (SELECT 1 FROM public.ingredient_conversions c WHERE c.ingredient_id=i.id)) THEN
        RAISE EXCEPTION 'Review exact ingredient names and consolidated conversion state';
    END IF;
END $guard$;

WITH pending AS (
    SELECT i.id, i.details->>'기본단위' AS default_unit, a.ref,
        coalesce((SELECT max((v->>'rule_no')::bigint) FROM jsonb_each(c.source_payload->'unit_rules') t(k,v)),0)
            AS max_rule
    FROM jsonb_array_elements(current_setting('kini.reviewed_conversion_refs')::jsonb) a(ref)
    JOIN public.ingredients i ON i.name=a.ref->>'name'
    LEFT JOIN public.ingredient_conversions c ON c.ingredient_id=i.id
    WHERE NOT coalesce(c.source_payload->'unit_rules' ? (a.ref->>'unit'),false)
), numbered AS (
    SELECT *, row_number() OVER (
        PARTITION BY id ORDER BY ((ref->>'unit')=default_unit) DESC NULLS LAST,
        array_position(ARRAY['개','통','알','대','뿌리','장','공기','큰술','작은술','컵','ml'],ref->>'unit') NULLS LAST,
        ref->>'unit') AS priority
    FROM pending
), rules AS (
    SELECT id, priority, ref->>'unit' AS unit_name,
        jsonb_build_object(
          'ingredient_id',id,'rule_no',max_rule+priority,'unit_name',ref->>'unit',
          'basis_quantity',(ref->>'basis_quantity')::numeric,'grams',(ref->>'grams')::numeric,
          'is_default',priority=1 AND max_rule=0,'is_estimated',true,
          'source_payload',ref || jsonb_build_object(
              'batch_id','ingredient-reference-expansion-20261208',
              'requires_confirmation',true,'추정',true,'기본값',priority=1 AND max_rule=0,
              '단위',ref->>'unit','기준수량',(ref->>'basis_quantity')::numeric,
              '중량_g',(ref->>'grams')::numeric)) AS row_data
    FROM numbered
), packed AS (
    SELECT id, jsonb_object_agg(unit_name,row_data) AS unit_rules,
           (array_agg(row_data ORDER BY priority))[1] AS representative
    FROM rules GROUP BY id
), updated AS (
    UPDATE public.ingredient_conversions c
    SET source_payload=jsonb_set(c.source_payload,'{unit_rules}',(c.source_payload->'unit_rules')||p.unit_rules)
    FROM packed p WHERE c.ingredient_id=p.id
    RETURNING c.ingredient_id,c.source_payload
), inserted AS (
    INSERT INTO public.ingredient_conversions
        (ingredient_id,rule_no,unit_name,basis_quantity,grams,is_estimated,is_default,source_payload)
    SELECT p.id,(p.representative->>'rule_no')::bigint,p.representative->>'unit_name',
        (p.representative->>'basis_quantity')::numeric,(p.representative->>'grams')::numeric,true,true,
        p.representative->'source_payload' || jsonb_build_object('unit_rules',p.unit_rules)
    FROM packed p WHERE NOT EXISTS (SELECT 1 FROM public.ingredient_conversions c WHERE c.ingredient_id=p.id)
    RETURNING ingredient_id,source_payload
), mirror AS (
    SELECT * FROM updated UNION ALL SELECT * FROM inserted
)
UPDATE public.ingredients i
SET details=jsonb_set(i.details,'{중량환산}',jsonb_build_array(m.source_payload-'previous_ingredient_details'))
FROM mirror m WHERE i.id=m.ingredient_id;

-- Only extend the display for source lines explicitly awaiting conversion.
-- Keep past gram values, unresolved source text, ordering, and source rows.
WITH display_items AS (
    SELECT r.id AS recipe_id, entry.item, entry.item_no
    FROM public.recipes r CROSS JOIN LATERAL
        jsonb_array_elements(r.cooking->'재료_g_표시'->'items') WITH ORDINALITY entry(item,item_no)
), source_lines AS (
    SELECT d.*, s.line, s.line_pos, ri.quantity, ri.original_text,
        CASE
            WHEN ri.unit IN ('T','Ts','tbsp','큰술') THEN '큰술'
            WHEN ri.unit IN ('t','ts','tsp','작은술') THEN '작은술'
            WHEN ri.unit IN ('ml','mL','㎖','cc','L','l','리터') THEN 'ml'
            ELSE ri.unit
        END AS lookup_unit,
        CASE WHEN ri.unit IN ('L','l','리터') THEN 1000 ELSE 1 END AS multiplier,
        c.source_payload->'unit_rules' AS units
    FROM display_items d
    CROSS JOIN LATERAL jsonb_array_elements(d.item->'원문_행') WITH ORDINALITY s(line,line_pos)
    JOIN public.recipe_ingredients ri ON ri.recipe_id=d.recipe_id AND ri.line_no=(s.line->>'행번호')::bigint
    JOIN public.ingredient_conversions c ON c.ingredient_id=ri.ingredient_id
    WHERE s.line->>'근거'='환산 기준 확인 필요' AND ri.quantity>0
      AND ri.mapping_status !~ '확인 필요|선택·대체'
), new_amounts AS (
    SELECT s.*,
           round(s.quantity*s.multiplier*(u.rule->>'grams')::numeric/(u.rule->>'basis_quantity')::numeric,4) AS grams,
           u.rule->'source_payload' AS ref
    FROM source_lines s CROSS JOIN LATERAL (SELECT s.units->s.lookup_unit AS rule) u
    WHERE u.rule->'source_payload'->>'batch_id'='ingredient-reference-expansion-20261208'
      AND ((u.rule->'source_payload'->>'required_pattern') IS NULL
           OR coalesce(s.original_text,'') ~ (u.rule->'source_payload'->>'required_pattern')
           OR coalesce(s.item->>'형태','') ~ (u.rule->'source_payload'->>'required_pattern'))
      AND NOT (s.lookup_unit='컵' AND coalesce(s.original_text,'') ~ '(180|240|250)[[:space:]]*(m[lL]|㎖|cc)')
      AND NOT (u.rule->'source_payload'->>'name'='소금'
           AND coalesce(s.original_text,'') ~ '천일염|굵은|함초|구운|꽃소금|맛소금')
      AND NOT (u.rule->'source_payload'->>'name'='후추'
           AND coalesce(s.original_text,'') ~ '통후추|흰후추|백후추')
      AND NOT (u.rule->'source_payload'->>'name'='우유'
           AND coalesce(s.original_text,'') ~ '탈지|저지방|무지방|두유|분유')
      AND NOT (u.rule->'source_payload'->>'name'='고춧가루' AND coalesce(s.original_text,'') ~ '굵은')
      AND NOT (u.rule->'source_payload'->>'name'='참깨' AND coalesce(s.original_text,'') ~ '깨소금|볶은|빻은')
      AND NOT (u.rule->'source_payload'->>'name' IN ('쌀','찹쌀') AND coalesce(s.original_text,'') ~ '불린|익힌')
), affected AS (
    SELECT DISTINCT recipe_id,item_no FROM new_amounts
), rebuilt_lines AS (
    SELECT d.recipe_id, d.item_no, s.line_pos,
        CASE WHEN n.grams IS NOT NULL THEN s.line || jsonb_build_object(
              '중량_g',n.grams,'근거','공식 자료 계량 참고','환산출처',n.ref)
             ELSE s.line END AS line
    FROM display_items d JOIN affected a USING (recipe_id,item_no)
    CROSS JOIN LATERAL jsonb_array_elements(d.item->'원문_행') WITH ORDINALITY s(line,line_pos)
    LEFT JOIN new_amounts n ON n.recipe_id=d.recipe_id AND n.item_no=d.item_no AND n.line_pos=s.line_pos
), totals AS (
    SELECT recipe_id,item_no,
           jsonb_agg(line ORDER BY line_pos) AS lines,
           count(*) FILTER (WHERE NOT line ? '중량_g') AS unknown_count,
           sum((line->>'중량_g')::numeric) AS subtotal
    FROM rebuilt_lines GROUP BY recipe_id,item_no
), touched AS (
    SELECT d.recipe_id, jsonb_agg(CASE WHEN t.lines IS NULL THEN d.item ELSE d.item || jsonb_build_object(
        '원문_행',t.lines,'추정',true,'미확인_분량_수',t.unknown_count,
        '중량_g',CASE WHEN t.unknown_count=0 THEN t.subtotal END,
        '확인된_부분중량_g',CASE WHEN t.unknown_count>0 THEN t.subtotal END)
        END ORDER BY d.item_no) AS items
    FROM display_items d LEFT JOIN totals t USING (recipe_id,item_no)
    WHERE d.recipe_id IN (SELECT recipe_id FROM affected)
    GROUP BY d.recipe_id
)
UPDATE public.recipes r
SET cooking=jsonb_set(r.cooking,'{재료_g_표시}',r.cooking->'재료_g_표시' || jsonb_build_object(
    'items',t.items,'reference_expansion_batch','ingredient-reference-expansion-20261208'))
FROM touched t WHERE t.recipe_id=r.id;

DO $verify$
BEGIN
    IF EXISTS (SELECT 1 FROM public.ingredient_conversions GROUP BY ingredient_id HAVING count(*)>1)
       OR EXISTS (SELECT 1 FROM public.ingredient_conversions c JOIN public.ingredients i ON i.id=c.ingredient_id
           WHERE c.ingredient_name<>i.name OR NOT c.source_payload->'unit_rules' ? c.unit_name)
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(current_setting('kini.reviewed_conversion_refs')::jsonb) a(ref)
           JOIN public.ingredients i ON i.name=a.ref->>'name'
           LEFT JOIN public.ingredient_conversions c ON c.ingredient_id=i.id
           WHERE NOT coalesce(c.source_payload->'unit_rules' ? (a.ref->>'unit'),false)) THEN
        RAISE EXCEPTION 'Incomplete source-backed conversion batch';
    END IF;
END $verify$;
COMMIT;
