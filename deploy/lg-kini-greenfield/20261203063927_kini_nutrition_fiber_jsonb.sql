-- Move dietary fiber into nutrition JSON and recover the legacy MFDS test rows
-- from exact official CSV matches while retaining the original source payloads.

ALTER TABLE public.foods ADD COLUMN nutrition jsonb NOT NULL DEFAULT '{}'::jsonb;

WITH exact_matches AS MATERIALIZED (
    SELECT a.release_id, a.external_id, c.release_id AS donor_release_id,
           jsonb_strip_nulls(jsonb_build_object(
               'energy_kcal', CASE WHEN a.energy_kcal IS NULL THEN c.energy_kcal END,
               'protein_g', CASE WHEN a.protein_g IS NULL THEN c.protein_g END,
               'carbohydrate_g', CASE WHEN a.carbohydrate_g IS NULL THEN c.carbohydrate_g END,
               'fat_g', CASE WHEN a.fat_g IS NULL THEN c.fat_g END,
               'sodium_mg', CASE WHEN a.sodium_mg IS NULL THEN c.sodium_mg END,
               'sugar_g', CASE WHEN a.sugar_g IS NULL THEN c.sugar_g END,
               'dietary_fiber_g', CASE WHEN a.dietary_fiber_g IS NULL THEN c.dietary_fiber_g END)
           ) AS amounts
    FROM public.foods AS a
    JOIN sources.releases AS ar ON ar.id = a.release_id AND ar.source_code = 'mfds_nutrition'
    JOIN sources.active_data_releases AS active ON active.source_code = 'mfds_food_csv'
    JOIN public.foods AS c ON c.release_id = active.release_id
       AND c.external_id = a.external_id AND c.name = a.name
       AND c.basis_amount = a.basis_amount AND c.basis_unit = a.basis_unit
), backfill AS (
    UPDATE public.foods AS f
    SET energy_kcal = coalesce(f.energy_kcal, (m.amounts->>'energy_kcal')::numeric),
        protein_g = coalesce(f.protein_g, (m.amounts->>'protein_g')::numeric),
        carbohydrate_g = coalesce(f.carbohydrate_g, (m.amounts->>'carbohydrate_g')::numeric),
        fat_g = coalesce(f.fat_g, (m.amounts->>'fat_g')::numeric),
        sodium_mg = coalesce(f.sodium_mg, (m.amounts->>'sodium_mg')::numeric),
        sugar_g = coalesce(f.sugar_g, (m.amounts->>'sugar_g')::numeric),
        dietary_fiber_g = coalesce(f.dietary_fiber_g, (m.amounts->>'dietary_fiber_g')::numeric)
    FROM exact_matches AS m
    WHERE f.release_id = m.release_id AND f.external_id = m.external_id AND m.amounts <> '{}'::jsonb
    RETURNING f.release_id, f.external_id, m.donor_release_id, m.amounts
)
INSERT INTO sources.evidence(release_id, external_id, field_name, evidence)
SELECT release_id, external_id, 'nutrition_exact_csv',
       jsonb_build_object('method','exact_food_code_name_and_basis',
                          'source_code','mfds_food_csv','donor_release_id',donor_release_id,
                          'donor_external_id',external_id,'amounts',amounts)
FROM backfill
ON CONFLICT (release_id, external_id, field_name) DO NOTHING;

UPDATE public.foods
SET nutrition = jsonb_build_object('dietary_fiber_g', dietary_fiber_g);

UPDATE public.ingredients
SET nutrition = nutrition || jsonb_build_object('식이섬유_g', to_jsonb(dietary_fiber_g))
WHERE NOT (nutrition ? '식이섬유_g');

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.foods
        WHERE nutrition->'dietary_fiber_g' IS DISTINCT FROM coalesce(to_jsonb(dietary_fiber_g), 'null'::jsonb))
       OR EXISTS (SELECT 1 FROM public.ingredients
        WHERE dietary_fiber_g IS NOT NULL
          AND nutrition->'식이섬유_g' IS DISTINCT FROM to_jsonb(dietary_fiber_g))
    THEN
        RAISE EXCEPTION 'Dietary fiber move would not preserve source values';
    END IF;
END $$;

ALTER TABLE public.foods
    ADD CONSTRAINT foods_nutrition_fiber_check CHECK (
        jsonb_typeof(nutrition) = 'object'
        AND CASE
            WHEN nutrition->'dietary_fiber_g' IS NULL OR nutrition->'dietary_fiber_g' = 'null'::jsonb THEN true
            WHEN jsonb_typeof(nutrition->'dietary_fiber_g') = 'number'
                THEN (nutrition->>'dietary_fiber_g')::numeric >= 0
            ELSE false
        END
    ),
    DROP COLUMN dietary_fiber_g RESTRICT;

ALTER TABLE public.ingredients
    ADD CONSTRAINT ingredients_nutrition_fiber_check CHECK (
        CASE
            WHEN nutrition->'식이섬유_g' IS NULL OR nutrition->'식이섬유_g' = 'null'::jsonb THEN true
            WHEN jsonb_typeof(nutrition->'식이섬유_g') = 'number' THEN (nutrition->>'식이섬유_g')::numeric >= 0
            ELSE false
        END
    ),
    DROP COLUMN dietary_fiber_g RESTRICT;
