-- Verified from USDA FoodData Central POST /fdc/v1/foods, SR Legacy records.
-- FDC IDs and portion IDs are upstream identifiers.
CREATE TABLE IF NOT EXISTS kini_private.usda_food_nutrition (
    fdc_id integer PRIMARY KEY,
    food_name_ko text NOT NULL,
    preparation_ko text NOT NULL,
    source_food_name text NOT NULL,
    energy_kcal numeric,
    protein_g numeric,
    fat_g numeric,
    carbohydrate_g numeric,
    fiber_g numeric,
    sugar_g numeric,
    sodium_mg numeric,
    imported_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kini_private.usda_food_portions (
    fdc_portion_id integer PRIMARY KEY,
    fdc_id integer NOT NULL REFERENCES kini_private.usda_food_nutrition(fdc_id),
    source_size_label text NOT NULL,
    edible_grams numeric NOT NULL CHECK (edible_grams > 0 AND edible_grams < 'Infinity'::numeric)
);

CREATE INDEX IF NOT EXISTS usda_food_portions_food_idx ON kini_private.usda_food_portions(fdc_id);
CREATE INDEX IF NOT EXISTS usda_food_nutrition_name_idx ON kini_private.usda_food_nutrition(food_name_ko);

ALTER TABLE kini_private.usda_food_nutrition ENABLE ROW LEVEL SECURITY;
ALTER TABLE kini_private.usda_food_portions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON kini_private.usda_food_nutrition, kini_private.usda_food_portions FROM PUBLIC, anon, authenticated;

COMMENT ON TABLE kini_private.usda_food_nutrition IS 'USDA FoodData Central SR Legacy profiles. Nutrients per 100 g edible portion. NULL means unavailable.';
COMMENT ON TABLE kini_private.usda_food_portions IS 'USDA FoodData Central one-piece reference measures. Weights are edible grams; size labels are as reported.';

INSERT INTO kini_private.usda_food_nutrition (
    fdc_id, food_name_ko, preparation_ko, source_food_name,
    energy_kcal, protein_g, fat_g, carbohydrate_g, fiber_g, sugar_g, sodium_mg
) VALUES
    (171688, '사과', '생것 · 껍질 포함', 'Apples, raw, with skin (Includes foods for USDA''s Food Distribution Program)', 52, 0.26, 0.17, 13.81, 2.4, 10.39, 1),
    (168482, '고구마', '생것', 'Sweet potato, raw, unprepared (Includes foods for USDA''s Food Distribution Program)', 86, 1.57, 0.05, 20.12, 3, 4.18, 55),
    (168483, '고구마', '구운 것 · 속살 · 무염', 'Sweet potato, cooked, baked in skin, flesh, without salt', 90, 2.01, 0.15, 20.71, 3.3, 6.48, 36),
    (168484, '고구마', '삶은 것 · 껍질 제외', 'Sweet potato, cooked, boiled, without skin', 76, 1.37, 0.14, 17.72, 2.5, 5.74, 27),
    (173944, '바나나', '생것', 'Bananas, raw', 89, 1.09, 0.33, 22.84, 2.6, 12.23, 1),
    (170393, '당근', '생것', 'Carrots, raw', 41, 0.93, 0.24, 9.58, 2.8, 4.74, 69),
    (170026, '감자', '생것 · 껍질 포함', 'Potatoes, flesh and skin, raw', 77, 2.05, 0.09, 17.49, 2.1, 0.82, 6),
    (170000, '양파', '생것', 'Onions, raw', 40, 1.1, 0.1, 9.34, 1.7, 4.24, 4),
    (170457, '토마토', '생것 · 붉은 토마토', 'Tomatoes, red, ripe, raw, year round average', 18, 0.88, 0.2, 3.89, 1.2, 2.63, 5),
    (171287, '달걀', '생것 · 전란', 'Egg, whole, raw, fresh', 143, 12.56, 9.51, 0.72, 0, 0.37, 142),
    (167762, '딸기', '생것', 'Strawberries, raw', 32, 0.67, 0.3, 7.68, 2, 4.89, 1),
    (169118, '배', '생것', 'Pears, raw', 57, 0.36, 0.14, 15.23, 3.1, 9.75, 1),
    (169097, '오렌지', '생것', 'Oranges, raw, all commercial varieties', 47, 0.94, 0.12, 11.75, 2.4, 9.35, 0),
    (168153, '키위', '생것 · 그린키위', 'Kiwifruit, green, raw', 61, 1.14, 0.52, 14.66, 3, 8.99, 3),
    (168409, '오이', '생것 · 껍질 포함', 'Cucumber, with peel, raw', 15, 0.65, 0.11, 3.63, 0.5, 1.67, 2)
ON CONFLICT DO NOTHING;

INSERT INTO kini_private.usda_food_portions (
    fdc_portion_id, fdc_id, source_size_label, edible_grams
) VALUES
    (89195, 171688, 'extra small (2-1/2" dia)', 101),
    (89194, 171688, 'small (2-3/4" dia)', 149),
    (89193, 171688, 'medium (3" dia)', 182),
    (89192, 171688, 'large (3-1/4" dia)', 223),
    (83167, 168482, 'sweetpotato, 5" long', 130),
    (83171, 168483, 'small', 60),
    (83170, 168483, 'medium (2" dia, 5" long, raw)', 114),
    (83169, 168483, 'large', 180),
    (83173, 168484, 'medium', 151),
    (93513, 173944, 'extra small (less than 6" long)', 81),
    (93514, 173944, 'small (6" to 6-7/8" long)', 101),
    (93515, 173944, 'medium (7" to 7-7/8" long)', 118),
    (93516, 173944, 'large (8" to 8-7/8" long)', 136),
    (93517, 173944, 'extra large (9" or longer)', 152),
    (86560, 170393, 'small (5-1/2" long)', 50),
    (86559, 170393, 'medium', 61),
    (86558, 170393, 'large (7-1/4" to 8-/1/2" long)', 72),
    (85920, 170026, 'Potato small (1-3/4" to 2-1/2" dia)', 170),
    (85919, 170026, 'Potato medium (2-1/4" to 3-1/4" dia)', 213),
    (85918, 170026, 'Potato large (3" to 4-1/4" dia)', 369),
    (85862, 170000, 'small', 70),
    (85860, 170000, 'medium (2-1/2" dia)', 110),
    (85858, 170000, 'large', 150),
    (86689, 170457, 'small whole (2-2/5" dia)', 91),
    (86686, 170457, 'medium whole (2-3/5" dia)', 123),
    (86685, 170457, 'large whole (3" dia)', 182),
    (88379, 171287, 'small', 38),
    (88378, 171287, 'medium', 44),
    (88374, 171287, 'large', 50),
    (88375, 171287, 'extra large', 56),
    (88376, 171287, 'jumbo', 63),
    (81927, 167762, 'small (1" dia)', 7),
    (81925, 167762, 'medium (1-1/4" dia)', 12),
    (81924, 167762, 'large (1-3/8" dia)', 18),
    (81923, 167762, 'extra large (1-5/8" dia)', 27),
    (84274, 169118, 'small', 148),
    (84275, 169118, 'medium', 178),
    (84276, 169118, 'large', 230),
    (84229, 169097, 'small (2-3/8" dia)', 96),
    (84230, 169097, 'fruit (2-5/8" dia)', 131),
    (84228, 169097, 'large (3-1/16" dia)', 184),
    (82567, 168153, 'fruit (2" dia)', 69),
    (83050, 168409, 'cucumber (8-1/4")', 301)
ON CONFLICT DO NOTHING;

CREATE OR REPLACE VIEW kini_private.ingredient_piece_nutrition
WITH (security_invoker = true) AS
SELECT
    f.food_name_ko,
    f.preparation_ko,
    p.source_size_label,
    p.edible_grams,
    round(f.energy_kcal     * p.edible_grams / 100, 2) AS energy_kcal,
    round(f.protein_g       * p.edible_grams / 100, 2) AS protein_g,
    round(f.fat_g           * p.edible_grams / 100, 2) AS fat_g,
    round(f.carbohydrate_g  * p.edible_grams / 100, 2) AS carbohydrate_g,
    round(f.fiber_g         * p.edible_grams / 100, 2) AS fiber_g,
    round(f.sugar_g         * p.edible_grams / 100, 2) AS sugar_g,
    round(f.sodium_mg       * p.edible_grams / 100, 2) AS sodium_mg,
    f.source_food_name,
    f.fdc_id,
    p.fdc_portion_id,
    'https://fdc.nal.usda.gov/food-details/' || f.fdc_id || '/measures' AS source_url
FROM kini_private.usda_food_nutrition AS f
JOIN kini_private.usda_food_portions AS p ON p.fdc_id = f.fdc_id;

REVOKE ALL ON kini_private.ingredient_piece_nutrition FROM PUBLIC, anon, authenticated;
COMMENT ON VIEW kini_private.ingredient_piece_nutrition IS 'One-piece estimated weight and nutrients for each available food, preparation, and size.';
