-- Backfill the reviewed common name for an existing Step 2 demo catalog.
-- Fresh catalogs register the alias when their demo reference rows are seeded.
INSERT INTO ingredient_aliases(ingredient_id,alias,normalized_alias,alias_type,confidence,source_type)
SELECT id,'당근','당근','common',1,'demo'
FROM ingredients
WHERE id=900003 AND name='당근, 뿌리, 생것' AND canonical_name=name
  AND source_type='demo' AND active=TRUE
  AND NOT EXISTS (
    SELECT 1 FROM ingredient_aliases WHERE alias='당근' OR normalized_alias='당근'
  )
ON CONFLICT (alias) DO NOTHING;
