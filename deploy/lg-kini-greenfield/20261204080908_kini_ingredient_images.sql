-- Reviewed representative photos served by KINI. Credit and license details ship with the assets.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

ALTER TABLE public.ingredients
    ADD COLUMN image_url text
    CONSTRAINT ingredients_image_url_asset_path
    CHECK (image_url ~ '^/static/images/ingredients/[a-z0-9]+(-[a-z0-9]+)*[.]webp$');

COMMENT ON COLUMN public.ingredients.image_url IS
    'Origin-relative URL of a reviewed representative ingredient photo; NULL until a suitable photo is available.';

WITH seed(name, asset) AS (
    VALUES
    ('사과', 'apple'),
    ('바나나', 'banana'),
    ('파프리카', 'bell-pepper'),
    ('피망', 'bell-pepper'),
    ('브로콜리', 'broccoli'),
    ('버터', 'butter'),
    ('양송이버섯', 'button-mushroom'),
    ('양배추', 'cabbage'),
    ('당근', 'carrot'),
    ('방울토마토', 'cherry-tomato'),
    ('닭가슴살', 'chicken-breast'),
    ('닭고기, 가슴(껍질 제거), 생것', 'chicken-breast'),
    ('오이', 'cucumber'),
    ('무', 'daikon'),
    ('달걀', 'egg'),
    ('가지', 'eggplant'),
    ('팽이버섯', 'enoki'),
    ('밀가루', 'flour'),
    ('마늘', 'garlic'),
    ('생강', 'ginger'),
    ('고추장', 'gochujang'),
    ('포도', 'grapes'),
    ('풋고추', 'green-chili'),
    ('새송이버섯', 'king-oyster'),
    ('키위', 'kiwi'),
    ('레몬', 'lemon'),
    ('우유', 'milk'),
    ('양파', 'onion'),
    ('오렌지', 'orange'),
    ('느타리버섯', 'oyster-mushroom'),
    ('배', 'pear'),
    ('후추', 'pepper'),
    ('들깻잎', 'perilla'),
    ('감자', 'potato'),
    ('홍고추', 'red-chili'),
    ('쌀', 'rice'),
    ('소금', 'salt'),
    ('대파', 'scallion'),
    ('파', 'scallion'),
    ('참깨', 'sesame'),
    ('표고버섯', 'shiitake'),
    ('새우', 'shrimp'),
    ('간장', 'soy-sauce'),
    ('시금치', 'spinach'),
    ('딸기', 'strawberry'),
    ('설탕', 'sugar'),
    ('고구마', 'sweet-potato'),
    ('두부', 'tofu'),
    ('토마토', 'tomato'),
    ('호두', 'walnut'),
    ('애호박', 'zucchini')
)
UPDATE public.ingredients AS ingredient
SET image_url = '/static/images/ingredients/' || seed.asset || '.webp'
FROM seed
WHERE ingredient.name = seed.name
  AND ingredient.image_url IS NULL;

COMMIT;
