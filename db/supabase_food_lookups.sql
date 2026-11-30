-- Run after the public food sources and the USDA portion data are installed.
CREATE OR REPLACE VIEW kini_private.ingredient_nutrition_lookup
WITH (security_invoker = true) AS
SELECT
    'mfds_nutrition'::text AS source_code, f.external_id AS source_food_id,
    a.release_id, f.name AS name, NULL::text AS preparation, 'reference'::text AS portion_kind,
    NULL::text AS size_label, f.basis_amount, f.basis_unit,
    NULL::numeric AS edible_grams, f.energy_kcal, f.protein_g, f.fat_g,
    f.carbohydrate_g, NULL::numeric AS fiber_g, f.sugar_g, f.sodium_mg,
    s.documentation_url AS source_url
FROM public.active_data_releases AS a
JOIN public.data_sources AS s ON s.code = a.source_code AND s.rights_status = 'approved'
JOIN public.catalog_foods AS f ON f.release_id = a.release_id
WHERE a.source_code = 'mfds_nutrition' AND f.external_id LIKE 'R%'
UNION ALL
SELECT
    'usda_fdc', p.fdc_id::text || ':' || p.fdc_portion_id::text,
    NULL::uuid, p.food_name_ko, p.preparation_ko, 'piece',
    p.source_size_label, 1::numeric, 'piece',
    p.edible_grams, p.energy_kcal, p.protein_g, p.fat_g,
    p.carbohydrate_g, p.fiber_g, p.sugar_g, p.sodium_mg, p.source_url
FROM kini_private.ingredient_piece_nutrition AS p;

CREATE OR REPLACE VIEW kini_private.food_photo_lookup
WITH (security_invoker = true) AS
SELECT
    f.release_id, f.external_id AS food_id, f.name, f.category,
    f.basis_amount, f.basis_unit, f.energy_kcal, f.protein_g, f.fat_g,
    f.carbohydrate_g, f.sugar_g, f.sodium_mg, s.documentation_url AS source_url
FROM public.active_data_releases AS a
JOIN public.data_sources AS s ON s.code = a.source_code AND s.rights_status = 'approved'
JOIN public.catalog_foods AS f ON f.release_id = a.release_id
WHERE a.source_code = 'mfds_nutrition' AND f.external_id LIKE 'D%';

CREATE OR REPLACE VIEW kini_private.recipe_recommendation_lookup
WITH (security_invoker = true) AS
SELECT
    r.release_id, r.external_id AS recipe_id, r.name, r.category,
    r.ingredients_text, r.servings, r.cook_time_minutes, r.image_url,
    coalesce(r.source_url, s.documentation_url) AS source_url
FROM public.active_data_releases AS a
JOIN public.data_sources AS s ON s.code = a.source_code AND s.rights_status = 'approved'
JOIN public.catalog_recipes AS r ON r.release_id = a.release_id
WHERE a.source_code = 'mfds_recipe'
  AND btrim(r.ingredients_text) <> ''
  AND EXISTS (
      SELECT 1
      FROM public.catalog_recipe_steps AS step
      WHERE step.release_id = r.release_id AND step.recipe_id = r.external_id
        AND btrim(step.instruction) <> ''
  );

COMMENT ON VIEW kini_private.ingredient_nutrition_lookup IS
    'Ingredient nutrition with explicit source and basis: MFDS raw reference or USDA one-piece estimates.';
COMMENT ON VIEW kini_private.food_photo_lookup IS
    'MFDS cooked-dish candidates for labels from photo recognition. Basis is source weight or volume.';
COMMENT ON VIEW kini_private.recipe_recommendation_lookup IS
    'COOKRCP01 recipe candidates. Ingredient text is unstructured and does not certify suitability.';

REVOKE ALL ON
    kini_private.ingredient_nutrition_lookup,
    kini_private.food_photo_lookup,
    kini_private.recipe_recommendation_lookup
FROM PUBLIC, anon, authenticated;

-- Invoker views use the existing restricted PostgreSQL app role.
GRANT SELECT ON
    kini_private.usda_food_nutrition,
    kini_private.usda_food_portions,
    kini_private.ingredient_piece_nutrition,
    kini_private.ingredient_nutrition_lookup,
    kini_private.food_photo_lookup,
    kini_private.recipe_recommendation_lookup
TO kini_app;

CREATE POLICY usda_nutrition_app_read ON kini_private.usda_food_nutrition
    FOR SELECT TO kini_app USING (true);
CREATE POLICY usda_portions_app_read ON kini_private.usda_food_portions
    FOR SELECT TO kini_app USING (true);
