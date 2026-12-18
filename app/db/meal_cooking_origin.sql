-- LG_KINI candidate. Install in a reviewed transaction before exposing the field.
BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE kini_private.meals
    ADD COLUMN cooking_origin jsonb
    CHECK (cooking_origin IS NULL OR jsonb_typeof(cooking_origin) = 'array');

COMMENT ON COLUMN kini_private.meals.cooking_origin IS
    'Immutable original cooking session IDs. NULL is an uncaptured legacy row or an unfinished draft; [] means no verified origin at capture.';

CREATE FUNCTION kini_private.capture_meal_cooking_origin()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, kini_private
AS $$
DECLARE
    original_items jsonb;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.account_id IS DISTINCT FROM OLD.account_id THEN
            RAISE EXCEPTION 'meal_cooking_origin_account_changed' USING ERRCODE = '23514';
        END IF;
        -- Do not accept caller changes to provenance. A legacy confirmed row
        -- must be inspected before this UPDATE can replace its original items.
        IF OLD.cooking_origin IS NOT NULL THEN
            NEW.cooking_origin := OLD.cooking_origin;
            RETURN NEW;
        END IF;
        IF OLD.status IN ('confirmed', 'skipped') THEN
            original_items := OLD.items;
        END IF;
    END IF;

    IF original_items IS NULL AND NEW.status IN ('confirmed', 'skipped') THEN
        original_items := NEW.items;
    END IF;
    IF original_items IS NULL THEN
        NEW.cooking_origin := NULL;
        RETURN NEW;
    END IF;

    SELECT COALESCE(jsonb_agg(to_jsonb(origin.id) ORDER BY origin.id), '[]'::jsonb)
    INTO NEW.cooking_origin
    FROM (
        SELECT DISTINCT item->>'cooking_session_id' AS id
        FROM jsonb_array_elements(original_items) AS item
        WHERE EXISTS (
            SELECT 1 FROM kini_private.cooking_sessions AS session
            WHERE session.account_id = NEW.account_id
              AND session.id::text = item->>'cooking_session_id'
        )
    ) AS origin;
    RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION kini_private.capture_meal_cooking_origin() FROM PUBLIC;

-- Existing validate_row runs first. New item references still follow its
-- household, existence and locking checks; archived IDs are not stock links.
CREATE TRIGGER zz_capture_meal_cooking_origin
BEFORE INSERT OR UPDATE ON kini_private.meals
FOR EACH ROW EXECUTE FUNCTION kini_private.capture_meal_cooking_origin();

COMMIT;
