\set ON_ERROR_STOP on
CREATE SCHEMA kini_private;
CREATE TABLE kini_private.cooking_sessions (id text PRIMARY KEY, account_id text NOT NULL);
CREATE TABLE kini_private.meals (
  id text PRIMARY KEY, account_id text NOT NULL, status text NOT NULL, items jsonb NOT NULL
);
INSERT INTO kini_private.cooking_sessions VALUES ('cook-a', 'a'), ('cook-b', 'b');
INSERT INTO kini_private.meals VALUES
  ('legacy', 'a', 'confirmed', '[{"cooking_session_id":"cook-a"}]'),
  ('legacy-unknown', 'a', 'confirmed', '[{"cooking_session_id":"unknown"}]');

\ir ../../app/db/meal_cooking_origin.sql

CREATE ROLE meal_origin_app;
GRANT USAGE ON SCHEMA kini_private TO meal_origin_app;
GRANT SELECT ON kini_private.cooking_sessions, kini_private.meals TO meal_origin_app;
GRANT INSERT (id,account_id,status,items), UPDATE (status,items) ON kini_private.meals TO meal_origin_app;
GRANT DELETE ON kini_private.meals TO meal_origin_app;
SET ROLE meal_origin_app;
INSERT INTO kini_private.meals (id,account_id,status,items) VALUES
  ('cooked', 'a', 'confirmed', '[{"cooking_session_id":"cook-a"},{"cooking_session_id":"cook-a"}]'),
  ('direct', 'a', 'confirmed', '[{"cooking_session_id":null}]'),
  ('draft', 'a', 'draft', '[]'),
  ('foreign', 'a', 'confirmed', '[{"cooking_session_id":"cook-b"}]');
UPDATE kini_private.meals SET status='confirmed', items='[{"cooking_session_id":"cook-a"}]' WHERE id='draft';
DO $$
BEGIN
  IF (SELECT cooking_origin FROM kini_private.meals WHERE id='draft') IS DISTINCT FROM '["cook-a"]'::jsonb THEN
    RAISE EXCEPTION 'draft did not capture provenance at first confirmation';
  END IF;
END;
$$;
UPDATE kini_private.meals SET items='[{"name":"replacement","cooking_session_id":null}]' WHERE id IN ('cooked','legacy','legacy-unknown');
UPDATE kini_private.meals SET status='skipped', items='[]' WHERE id='cooked';
DELETE FROM kini_private.meals WHERE id='draft';
DO $$
BEGIN
  IF (SELECT cooking_origin FROM kini_private.meals WHERE id='cooked') IS DISTINCT FROM '["cook-a"]'::jsonb
     OR (SELECT cooking_origin FROM kini_private.meals WHERE id='legacy') IS DISTINCT FROM '["cook-a"]'::jsonb
     OR (SELECT cooking_origin FROM kini_private.meals WHERE id='direct') IS DISTINCT FROM '[]'::jsonb
     OR (SELECT cooking_origin FROM kini_private.meals WHERE id='foreign') IS DISTINCT FROM '[]'::jsonb
     OR (SELECT cooking_origin FROM kini_private.meals WHERE id='legacy-unknown') IS DISTINCT FROM '[]'::jsonb
     OR (SELECT items FROM kini_private.meals WHERE id='cooked') IS DISTINCT FROM '[]'::jsonb
     OR EXISTS (SELECT 1 FROM kini_private.meals WHERE id='draft') THEN
    RAISE EXCEPTION 'initial meal origin was lost, leaked across households, or changed current items';
  END IF;
END;
$$;
RESET ROLE;
UPDATE kini_private.meals SET cooking_origin='["cook-b"]' WHERE id='cooked';
DO $$
BEGIN
  IF (SELECT cooking_origin FROM kini_private.meals WHERE id='cooked') IS DISTINCT FROM '["cook-a"]'::jsonb THEN
    RAISE EXCEPTION 'caller overwrote the original source';
  END IF;
END;
$$;
