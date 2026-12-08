-- TBL-LGK-014-GRAM-DISPLAY / TBL-LGK-013-GRAM-DISPLAY
-- LG_KINI data maintenance. Explicit execution only. See team log for dry-run counts.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.ingredients, public.ingredient_conversions, public.recipes,
    public.recipe_ingredients IN SHARE ROW EXCLUSIVE MODE;

DO $check$
BEGIN
    IF EXISTS (SELECT 1 FROM public.ingredient_conversions
               GROUP BY ingredient_id, unit_name HAVING count(*) > 1) THEN
        RAISE EXCEPTION 'Conflicting conversion units require review';
    END IF;
    IF EXISTS (SELECT 1 FROM public.ingredient_conversions
               WHERE source_payload ? 'unit_rules') OR
       EXISTS (SELECT 1 FROM public.recipes WHERE cooking ? '재료_g_표시') THEN
        RAISE EXCEPTION 'Gram display batch already applied';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.recipes r
        LEFT JOIN LATERAL (SELECT count(*) n FROM public.recipe_ingredients i WHERE i.recipe_id=r.id) l ON true
        WHERE jsonb_typeof(r.ingredients) IS DISTINCT FROM 'array'
           OR jsonb_array_length(r.ingredients) <> l.n
    ) THEN
        RAISE EXCEPTION 'Recipe ingredient copies out of sync';
    END IF;
END $check$;

-- Keep the physical rule for the preferred input unit and preserve every other
-- input unit, weight, quality flag, and original source on that same row.
WITH ranked AS (
    SELECT c.*, row_number() OVER (
        PARTITION BY c.ingredient_id
        ORDER BY (c.is_estimated IS FALSE) DESC,
                 coalesce(c.unit_name=i.details->>'기본단위',false) DESC,
                 (c.is_default IS TRUE) DESC, c.rule_no
    ) AS priority
    FROM public.ingredient_conversions c JOIN public.ingredients i ON i.id=c.ingredient_id
), packed AS (
    SELECT ingredient_id,
           jsonb_object_agg(unit_name, to_jsonb(ranked)-'priority'-'ingredient_name') AS unit_rules
    FROM ranked GROUP BY ingredient_id
), updated AS (
    UPDATE public.ingredient_conversions c
    SET source_payload=c.source_payload || jsonb_build_object(
        'consolidation_batch','grams-display-20261208',
        'unit_rules',p.unit_rules,
        'previous_ingredient_details',i.details->'중량환산')
    FROM packed p JOIN ranked r ON r.ingredient_id=p.ingredient_id AND r.priority=1
    JOIN public.ingredients i ON i.id=p.ingredient_id
    WHERE (c.ingredient_id,c.rule_no)=(r.ingredient_id,r.rule_no)
    RETURNING c.*
), removed AS (
    DELETE FROM public.ingredient_conversions c USING ranked r
    WHERE (c.ingredient_id,c.rule_no)=(r.ingredient_id,r.rule_no) AND r.priority>1
    RETURNING c.ingredient_id
)
UPDATE public.ingredients i
SET details=jsonb_set(i.details,'{중량환산}',jsonb_build_array(
    u.source_payload-'previous_ingredient_details'))
FROM updated u WHERE i.id=u.ingredient_id;

-- Preserve ingredient/source rows for nutrition and cooking. Group amounts
-- only in the list for display. Repeated uses in source sections are additive.
WITH references_for_display(name, unit, basis_quantity, grams, fdc_id, portion_id, condition) AS (
    VALUES
    ('양송이버섯','개',1,18::numeric,'169251','84529','생 양송이 중간 크기 1개'),
    ('우유','ml',240,244,'172217','90101','일반 전지우유 기준, 포장 1개에는 적용하지 않음'),
    ('생크림','ml',240,238,'170859','87433','휘핑하기 전 액상 크림 기준'),
    ('참깨','큰술',1,9,'170150','86136','말린 통참깨 수평 계량'),
    ('참깨','작은술',3,9,'170150','86136','말린 통참깨 수평 계량'),
    ('레몬즙','큰술',16,244,'167747','81887','생 레몬즙 240mL 기준'),
    ('레몬즙','작은술',48,244,'167747','81887','생 레몬즙 240mL 기준'),
    ('라임즙','큰술',16,242,'168156','82572','생 라임즙 240mL 기준'),
    ('라임즙','작은술',48,242,'168156','82572','생 라임즙 240mL 기준'),
    ('간장','큰술',1,16,'174277','94068','일반 양조간장 참고, 국간장·저염간장 제외'),
    ('간장','작은술',1,5.3,'174277','94069','일반 양조간장 참고, 국간장·저염간장 제외'),
    ('간장','ml',240,255,'174277','94070','일반 양조간장 참고, 국간장·저염간장 제외'),
    ('저염간장','큰술',1,14.2,'172473','90677','저염 양조간장 참고'),
    ('저염간장','작은술',1,4.5,'172473','90678','저염 양조간장 참고'),
    ('식초','큰술',1,14.9,'172237','90136','일반 증류 식초 참고, 농축식초·제품명 명시 품목 제외'),
    ('식초','작은술',1,5,'172237','90138','일반 증류 식초 참고, 농축식초·제품명 명시 품목 제외')
), lines AS (
    SELECT r.id AS recipe_id, i.line_no, i.ingredient_name, i.ingredient_id,
           i.original_text, i.quantity, i.unit, i.quantity_g, i.mapping_status,
           coalesce(a.item->>'형태','') AS form,
           CASE
               WHEN i.unit IN ('T','Ts','tbsp','큰술') THEN '큰술'
               WHEN i.unit IN ('t','ts','tsp','작은술') THEN '작은술'
               WHEN i.unit IN ('ml','mL','㎖','cc','L','l','리터') THEN 'ml'
               WHEN i.unit IN ('쪽','톨') AND i.ingredient_id='ingredient:garlic' THEN '쪽'
               ELSE i.unit
           END AS lookup_unit,
           CASE WHEN i.unit IN ('L','l','리터') THEN 1000 ELSE 1 END AS volume_multiplier,
           i.mapping_status !~ '확인 필요|선택·대체' AS trusted_link,
           c.name AS catalog_name
    FROM public.recipes r
    CROSS JOIN LATERAL jsonb_array_elements(r.ingredients) WITH ORDINALITY AS a(item,seq)
    JOIN public.recipe_ingredients i ON i.recipe_id=r.id AND i.line_no=a.seq
    LEFT JOIN public.ingredients c ON c.id=i.ingredient_id
    WHERE NOT a.item ? '항목유형'
), converted AS (
    SELECT l.*, coalesce(CASE WHEN l.trusted_link THEN l.catalog_name END,
                          nullif(btrim(l.ingredient_name),''), l.original_text,'재료명 확인 필요') AS label,
           CASE
               WHEN l.original_text IN ('메밀묵 140kg','육수20kg','물16kg') AND l.quantity_g>=10000 THEN NULL
               WHEN l.unit IN ('g','그램','kg','킬로그램') AND l.quantity IS NOT NULL THEN
                   l.quantity * CASE WHEN l.unit IN ('kg','킬로그램') THEN 1000 ELSE 1 END
               WHEN l.quantity_g IS NOT NULL THEN l.quantity_g
               WHEN l.quantity>0 AND v.rule IS NOT NULL THEN
                   round(l.quantity*l.volume_multiplier*(v.rule->>'grams')::numeric/(v.rule->>'basis_quantity')::numeric,4)
               WHEN l.quantity>0 AND s.grams IS NOT NULL THEN
                   round(l.quantity*l.volume_multiplier*s.grams/s.basis_quantity,4)
           END AS grams,
           CASE
               WHEN l.original_text IN ('메밀묵 140kg','육수20kg','물16kg') AND l.quantity_g>=10000 THEN '원문 중량 확인 필요'
               WHEN l.unit IN ('g','그램','kg','킬로그램') AND l.quantity IS NOT NULL THEN '원문 질량'
               WHEN l.quantity_g IS NOT NULL THEN '기존 환산 참고'
               WHEN v.rule IS NOT NULL AND l.quantity>0 THEN '식자재 단위 환산 참고'
               WHEN s.grams IS NOT NULL AND l.quantity>0 THEN '공식 자료 계량 참고'
               WHEN l.quantity IS NULL THEN '정량 확인 필요'
               ELSE '환산 기준 확인 필요'
           END AS basis,
           CASE WHEN v.rule IS NOT NULL THEN v.rule->'source_payload'
                WHEN s.grams IS NOT NULL THEN jsonb_build_object('source_url',
                    'https://fdc.nal.usda.gov/food-details/'||s.fdc_id||'/nutrients',
                    'portion_id',s.portion_id,'적용조건',s.condition,'기준수량',s.basis_quantity,
                    '중량_g',s.grams,'입력단위',s.unit) END AS reference
    FROM lines l
    LEFT JOIN public.ingredient_conversions c ON c.ingredient_id=l.ingredient_id AND l.trusted_link
    LEFT JOIN references_for_display s ON s.name=l.catalog_name AND s.unit=l.lookup_unit
        AND l.trusted_link AND l.ingredient_name=l.catalog_name AND l.form=''
    CROSS JOIN LATERAL (SELECT c.source_payload->'unit_rules'->l.lookup_unit AS rule) v
), grouped AS (
    SELECT recipe_id, min(line_no) AS first_line, (array_agg(label ORDER BY line_no))[1] AS label,
           form, sum(grams) AS subtotal, count(*) FILTER (WHERE grams IS NULL) AS unknown_count,
           bool_or(basis IN ('기존 환산 참고','식자재 단위 환산 참고','공식 자료 계량 참고')) AS estimated,
           jsonb_agg(jsonb_strip_nulls(jsonb_build_object('행번호',line_no,'원문',original_text,
               '중량_g',grams,'근거',basis,'환산출처',reference)) ORDER BY line_no) AS source_lines
    FROM converted
    GROUP BY recipe_id,
        CASE WHEN trusted_link AND ingredient_id IS NOT NULL THEN ingredient_id
             ELSE '이름:'||regexp_replace(lower(label),'[[:space:]]+','','g') END,
        form
), display AS (
    SELECT recipe_id, jsonb_agg(jsonb_build_object('이름',label,'형태',nullif(form,''),
           '단위','g','중량_g',CASE WHEN unknown_count=0 THEN subtotal END,
           '확인된_부분중량_g',CASE WHEN unknown_count>0 THEN subtotal END,
           '미확인_분량_수',unknown_count,'추정',estimated,'원문_행',source_lines)
           ORDER BY first_line) AS items
    FROM grouped GROUP BY recipe_id
)
UPDATE public.recipes r
SET cooking=jsonb_set(coalesce(r.cooking,'{}'::jsonb),'{재료_g_표시}',jsonb_build_object(
    'batch_id','grams-display-20261208','items',d.items))
FROM display d WHERE r.id=d.recipe_id;

DO $verify$
BEGIN
    IF EXISTS (SELECT 1 FROM public.ingredient_conversions GROUP BY ingredient_id HAVING count(*)>1)
       OR EXISTS (SELECT 1 FROM public.recipes WHERE NOT cooking ? '재료_g_표시' OR cooking IS NULL) THEN
        RAISE EXCEPTION 'Incomplete ingredient display batch';
    END IF;
END $verify$;
COMMIT;
