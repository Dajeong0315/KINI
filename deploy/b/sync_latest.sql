-- Upgrade the existing private deployment from migrations 001-010 to 014.
-- No public catalog changes, credential changes, or demo reseeding.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='60s';
SELECT pg_advisory_xact_lock(1263095369);
SET LOCAL ROLE kini_migrator;
SET LOCAL search_path=kini_private,pg_catalog;
DO $guard$ BEGIN
 IF (SELECT count(*) FROM schema_migrations WHERE version IN (
 '001_step1_postgresql','002_family_profiles','003_recommendation_read',
 '004_recommendation_dependencies','005_cooking_sessions','006_cooking_completion',
 '007_meal_reporting_indexes','008_ingredient_normalization',
 '009_public_catalog_links','010_meal_feedback')) <> 10 THEN
  RAISE EXCEPTION 'Expected existing migrations 001-010';
 END IF;
END $guard$;
DO $upgrade$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version='011_member_profile') THEN
ALTER TABLE members
    ADD COLUMN IF NOT EXISTS height_cm DOUBLE PRECISION CHECK (height_cm BETWEEN 0.1 AND 300),
    ADD COLUMN IF NOT EXISTS weight_kg DOUBLE PRECISION CHECK (weight_kg BETWEEN 0.1 AND 700),
    ADD COLUMN IF NOT EXISTS activity_level TEXT
        CHECK (activity_level IN ('sedentary', 'low_active', 'active', 'very_active'));

 INSERT INTO schema_migrations(version) VALUES ('011_member_profile');
 END IF;
END $upgrade$;
DO $upgrade$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version='012_meal_account_feedback') THEN
-- Account-specific evaluations recorded in the local nutrition report.
CREATE TABLE IF NOT EXISTS meal_account_feedback (
    record_id BIGINT NOT NULL REFERENCES meal_records(id) ON DELETE CASCADE,
    account_id UUID NOT NULL REFERENCES local_accounts(id) ON DELETE CASCADE,
    taste TEXT CHECK (taste IN ('bad', 'okay', 'good')),
    salt TEXT CHECK (salt IN ('bland', 'balanced', 'salty')),
    difficulty TEXT CHECK (difficulty IN ('easy', 'normal', 'hard')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (record_id, account_id),
    CHECK (taste IS NOT NULL OR salt IS NOT NULL OR difficulty IS NOT NULL)
);
REVOKE ALL ON meal_account_feedback FROM PUBLIC;

-- Provision the runtime role on existing private deployments as well.
DO $access$ BEGIN
    IF current_schema() = 'kini_private' AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname='kini_app') THEN
        ALTER TABLE meal_account_feedback ENABLE ROW LEVEL SECURITY;
        CREATE POLICY kini_app_backend_access ON meal_account_feedback TO kini_app USING (true) WITH CHECK (true);
        GRANT SELECT, INSERT, UPDATE ON meal_account_feedback TO kini_app;
    END IF;
END $access$;

 INSERT INTO schema_migrations(version) VALUES ('012_meal_account_feedback');
 END IF;
END $upgrade$;
DO $upgrade$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version='013_demo_carrot_alias') THEN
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

 INSERT INTO schema_migrations(version) VALUES ('013_demo_carrot_alias');
 END IF;
END $upgrade$;
DO $upgrade$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version='014_profile_nutrition_targets') THEN
ALTER TABLE members ADD COLUMN IF NOT EXISTS reference_sex TEXT
    CHECK (reference_sex IN ('male', 'female'));

ALTER TABLE member_nutrition_targets ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'configured'
    CHECK (source_type IN ('configured', 'demo'));

 INSERT INTO schema_migrations(version) VALUES ('014_profile_nutrition_targets');
 END IF;
END $upgrade$;
COMMIT;
SELECT count(*) AS applied_migrations FROM kini_private.schema_migrations;
