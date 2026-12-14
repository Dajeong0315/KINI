-- Explicit rollback for 20261215090000_kini_recipe_cuisine.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
DROP INDEX IF EXISTS public.recipes_release_cuisine_idx;
ALTER TABLE public.recipes DROP CONSTRAINT IF EXISTS recipes_cuisine_check;
ALTER TABLE public.recipes DROP COLUMN IF EXISTS cuisine;
COMMIT;
