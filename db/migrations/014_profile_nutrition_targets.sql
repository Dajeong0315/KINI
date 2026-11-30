ALTER TABLE members ADD COLUMN IF NOT EXISTS reference_sex TEXT
    CHECK (reference_sex IN ('male', 'female'));

ALTER TABLE member_nutrition_targets ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'configured'
    CHECK (source_type IN ('configured', 'demo'));
