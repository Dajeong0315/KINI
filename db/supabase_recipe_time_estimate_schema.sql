-- Apply before deploying the public recipe list integration.
BEGIN;
SET LOCAL lock_timeout = '3s';

ALTER TABLE public.catalog_recipes
    ADD COLUMN IF NOT EXISTS estimated_cook_time_minutes integer,
    ADD COLUMN IF NOT EXISTS cook_time_estimate_basis text,
    ADD COLUMN IF NOT EXISTS cook_time_step_total_minutes numeric(12,3),
    ADD COLUMN IF NOT EXISTS cook_time_estimate_version text;

ALTER TABLE public.catalog_recipes
    ADD CONSTRAINT recipe_time_estimate_fields_check CHECK (
        num_nonnulls(estimated_cook_time_minutes, cook_time_estimate_basis,
            cook_time_step_total_minutes, cook_time_estimate_version) = 0
        OR (num_nonnulls(estimated_cook_time_minutes, cook_time_estimate_basis,
                cook_time_step_total_minutes, cook_time_estimate_version) = 4
            AND estimated_cook_time_minutes > 0
            AND estimated_cook_time_minutes >= cook_time_step_total_minutes
            AND cook_time_step_total_minutes >= 0
            AND cook_time_estimate_basis IN ('step_duration', 'method_and_steps')
            AND btrim(cook_time_estimate_version) <> '')
    );

COMMENT ON COLUMN public.catalog_recipes.cook_time_minutes IS
    'Source-provided or independently verified total. Never store an inferred estimate here.';
COMMENT ON COLUMN public.catalog_recipes.estimated_cook_time_minutes IS
    'Estimated elapsed minutes, including preparation and indicated waits. Display as approximate; not for strict time filters.';
COMMENT ON COLUMN public.catalog_recipes.cook_time_step_total_minutes IS
    'Sum of timed hints from numbered recipe steps. Qualitative waits use documented assumptions and the sum is not a verified duration.';
COMMENT ON COLUMN public.catalog_recipes.cook_time_estimate_basis IS
    'step_duration has at least one duration hint; method_and_steps uses preparation and method heuristics alone.';

COMMIT;
