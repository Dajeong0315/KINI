-- Representative photos for the remaining catalog items in current stock.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

UPDATE public.ingredients AS ingredient
SET image_url = seed.image_url
FROM (VALUES
    ('버섯', '/static/images/ingredients/mushrooms.webp'),
    ('치즈', '/static/images/ingredients/cheese.webp')
) AS seed(name, image_url)
WHERE ingredient.name = seed.name
  AND ingredient.image_url IS NULL;

COMMIT;
