-- Outside meals have a date and participants, independent of cooking meal slots.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';

CREATE TABLE kini_private.external_meals (
    account_id uuid NOT NULL REFERENCES kini_private.accounts(id) ON DELETE CASCADE,
    id uuid NOT NULL,
    meal_date date NOT NULL,
    menu_name text NOT NULL CHECK (length(btrim(menu_name)) BETWEEN 1 AND 80),
    input_method text NOT NULL CHECK (input_method IN ('text', 'photo')),
    payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, id)
);

CREATE TABLE kini_private.external_meal_members (
    account_id uuid NOT NULL,
    meal_id uuid NOT NULL,
    member_id uuid NOT NULL,
    PRIMARY KEY (account_id, meal_id, member_id),
    FOREIGN KEY (account_id, meal_id) REFERENCES kini_private.external_meals(account_id, id) ON DELETE CASCADE,
    FOREIGN KEY (account_id, member_id) REFERENCES kini_private.members(account_id, id) ON DELETE CASCADE
);

CREATE INDEX external_meals_account_date_idx ON kini_private.external_meals(account_id, meal_date, created_at DESC);
CREATE INDEX external_meal_members_member_idx ON kini_private.external_meal_members(account_id, member_id);

ALTER TABLE kini_private.external_meals ENABLE ROW LEVEL SECURITY;
ALTER TABLE kini_private.external_meal_members ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON kini_private.external_meals, kini_private.external_meal_members FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON kini_private.external_meals, kini_private.external_meal_members TO kini_app;

CREATE POLICY external_meals_household_read ON kini_private.external_meals FOR SELECT TO kini_app
    USING (account_id = nullif(current_setting('kini.account_id', true), '')::uuid);
CREATE POLICY external_meals_household_create ON kini_private.external_meals FOR INSERT TO kini_app
    WITH CHECK (account_id = nullif(current_setting('kini.account_id', true), '')::uuid);
CREATE POLICY external_meal_members_household_read ON kini_private.external_meal_members FOR SELECT TO kini_app
    USING (account_id = nullif(current_setting('kini.account_id', true), '')::uuid);
CREATE POLICY external_meal_members_household_create ON kini_private.external_meal_members FOR INSERT TO kini_app
    WITH CHECK (account_id = nullif(current_setting('kini.account_id', true), '')::uuid);
COMMIT;
