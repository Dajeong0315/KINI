-- Switch the server and import jobs to the matching release before resuming traffic.
BEGIN;
SET LOCAL lock_timeout = '2s';
ALTER VIEW public.catalog_food_nutrients_resolved RENAME TO food_nutrients_resolved;
ALTER TABLE public.catalog_food_nutrients RENAME TO food_nutrients;
ALTER TABLE public.catalog_foods RENAME TO foods;
ALTER TABLE public.catalog_import_quarantine RENAME TO import_quarantine;
ALTER TABLE public.catalog_recipe_ingredients RENAME TO recipe_ingredients;
ALTER TABLE public.catalog_recipe_nutrients RENAME TO recipe_nutrients;
ALTER TABLE public.catalog_recipe_steps RENAME TO recipe_steps;
ALTER TABLE public.catalog_recipes RENAME TO recipes;
ALTER TABLE public.catalog_storage_policy RENAME TO storage_policy;

-- PostgreSQL tracks view and FK dependencies by object ID. PL/pgSQL bodies
-- and the name lists in the capacity checks need to be updated explicitly.
DO $rename$
DECLARE
    signature regprocedure;
    definition text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'public.assert_catalog_capacity(bigint)'::regprocedure,
        'public.catalog_capacity_status()'::regprocedure,
        to_regprocedure('public.assert_operational_capacity(bigint)')
    ] LOOP
        -- Some deployments also gate private writes with the shared policy.
        IF signature IS NULL THEN
            CONTINUE;
        END IF;
        definition := pg_get_functiondef(signature);
        definition := regexp_replace(
            definition,
            '\mcatalog_(food_nutrients_resolved|food_nutrients|foods|import_quarantine|recipe_ingredients|recipe_nutrients|recipe_steps|recipes|storage_policy)\M',
            '\1',
            'g'
        );
        EXECUTE definition;
    END LOOP;
END
$rename$;

NOTIFY pgrst, 'reload schema';
COMMIT;
