-- TBL-LGK-014-NAME-01. Display the canonical ingredient name in Table Editor.
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

LOCK TABLE public.ingredients IN SHARE ROW EXCLUSIVE MODE;
ALTER TABLE public.ingredient_conversions ADD COLUMN ingredient_name text;

UPDATE public.ingredient_conversions AS conversion
SET ingredient_name = ingredient.name
FROM public.ingredients AS ingredient
WHERE ingredient.id = conversion.ingredient_id;

ALTER TABLE public.ingredient_conversions ALTER COLUMN ingredient_name SET NOT NULL;
COMMENT ON COLUMN public.ingredient_conversions.ingredient_name IS
    '식재료 표시명. ingredients.name에서 자동으로 동기화됩니다.';

CREATE FUNCTION public.set_ingredient_conversion_name()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    SELECT ingredient.name INTO NEW.ingredient_name
    FROM public.ingredients AS ingredient
    WHERE ingredient.id = NEW.ingredient_id
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Ingredient ID does not exist: %', NEW.ingredient_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER set_ingredient_conversion_name
BEFORE INSERT OR UPDATE OF ingredient_id, ingredient_name ON public.ingredient_conversions
FOR EACH ROW EXECUTE FUNCTION public.set_ingredient_conversion_name();

CREATE FUNCTION public.sync_ingredient_conversion_name()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    UPDATE public.ingredient_conversions
    SET ingredient_name = NEW.name
    WHERE ingredient_id = NEW.id;
    RETURN NULL;
END;
$$;

CREATE TRIGGER sync_ingredient_conversion_name
AFTER UPDATE OF name ON public.ingredients
FOR EACH ROW WHEN (OLD.name IS DISTINCT FROM NEW.name)
EXECUTE FUNCTION public.sync_ingredient_conversion_name();

REVOKE EXECUTE ON FUNCTION public.set_ingredient_conversion_name() FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.sync_ingredient_conversion_name() FROM PUBLIC, anon, authenticated;
