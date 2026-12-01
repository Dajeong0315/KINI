ALTER TABLE ingredients ADD COLUMN inventory_scope TEXT NOT NULL DEFAULT 'KINI_MANAGED'
  CHECK (inventory_scope IN ('KINI_MANAGED', 'USER_MANAGED'));

-- Seed explicit ingredient identities without classifying an entire food category.
UPDATE ingredients SET inventory_scope = 'USER_MANAGED'
WHERE inventory_scope = 'KINI_MANAGED'
  AND COALESCE(canonical_name, name) IN
    ('쌀', '백미', '멥쌀', '멥쌀, 백미, 생것', '파스타면', '건파스타', '스파게티면',
     '소금', '설탕', '식용유');
