"""Build a reviewed, explicit schema replacement; never connects to a database."""
from pathlib import Path
import argparse

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = 'kini_private_archive_20261202'

PRELUDE = r"""
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
SET LOCAL timezone='Asia/Seoul';
SELECT pg_advisory_xact_lock(1263095369,81202);
DO $guard$
DECLARE t record;
BEGIN
 IF to_regnamespace('kini_private') IS NULL
  OR to_regclass('kini_private.local_accounts') IS NULL
  OR to_regnamespace('kini_private_archive_20261202') IS NOT NULL THEN
  RAISE EXCEPTION 'expected_legacy_schema_and_unused_archive_name_required';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='kini_migrator') THEN
  RAISE EXCEPTION 'migration_owner_required';
 END IF;
 -- Lock every original table before counting or copying. Failure aborts atomically.
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='kini_private' AND c.relkind IN ('r','p') ORDER BY c.relname LOOP
  EXECUTE format('LOCK TABLE kini_private.%I IN ACCESS EXCLUSIVE MODE',t.relname);
 END LOOP;
 IF EXISTS(SELECT 1 FROM kini_private.account_households GROUP BY account_id HAVING count(*)<>1)
  OR EXISTS(SELECT 1 FROM kini_private.account_households GROUP BY household_id HAVING count(*)<>1)
  OR EXISTS(SELECT 1 FROM kini_private.households h WHERE NOT EXISTS
   (SELECT 1 FROM kini_private.account_households a WHERE a.household_id=h.id))
  OR EXISTS(SELECT 1 FROM kini_private.local_accounts a WHERE NOT EXISTS
   (SELECT 1 FROM kini_private.account_households h WHERE h.account_id=a.id)) THEN
  RAISE EXCEPTION 'one_account_per_household_required_no_automatic_merging';
 END IF;
 IF EXISTS(SELECT 1 FROM kini_private.members m WHERE m.allergy_status='declared' AND NOT EXISTS
  (SELECT 1 FROM kini_private.member_allergies a WHERE a.member_id=m.id)) THEN
  RAISE EXCEPTION 'declared_allergy_without_items_requires_review';
 END IF;
END;
$guard$;
CREATE TEMP TABLE private_archive_fingerprints (
 object_id oid PRIMARY KEY, object_name text NOT NULL, row_count bigint NOT NULL, fingerprint text NOT NULL
) ON COMMIT DROP;
DO $fingerprints$
DECLARE t record;
BEGIN
 FOR t IN SELECT c.oid,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='kini_private' AND c.relkind IN ('r','p') ORDER BY c.relname LOOP
  EXECUTE format('INSERT INTO private_archive_fingerprints SELECT %s,%L,count(*),md5(coalesce(string_agg(md5(to_jsonb(x)::text),'''' ORDER BY md5(to_jsonb(x)::text)),'''')) FROM kini_private.%I x',t.oid,t.relname,t.relname);
 END LOOP;
END;
$fingerprints$;
ALTER SCHEMA kini_private RENAME TO kini_private_archive_20261202;
COMMENT ON SCHEMA kini_private_archive_20261202 IS 'Frozen original schema before the eight-table redesign on 2026-12-02. Original OIDs, data and dependencies preserved.';
"""

FINISH = r"""
RESET ROLE;
SET LOCAL search_path = kini_private, pg_catalog;
DO $verify$
DECLARE t record; n bigint; h text;
BEGIN
 IF (SELECT count(*) FROM pg_class c JOIN pg_namespace s ON s.oid=c.relnamespace
  WHERE s.nspname='kini_private' AND c.relkind IN ('r','p'))<>8 THEN
  RAISE EXCEPTION 'exactly_eight_tables_required';
 END IF;
 FOR t IN SELECT * FROM private_archive_fingerprints LOOP
  IF to_regclass(format('kini_private_archive_20261202.%I',t.object_name))::oid<>t.object_id THEN
   RAISE EXCEPTION 'archive_object_identity_changed';
  END IF;
  EXECUTE format('SELECT count(*),md5(coalesce(string_agg(md5(to_jsonb(x)::text),'''' ORDER BY md5(to_jsonb(x)::text)),'''')) FROM kini_private_archive_20261202.%I x',t.object_name) INTO n,h;
  IF n<>t.row_count OR h<>t.fingerprint THEN RAISE EXCEPTION 'archive_data_changed'; END IF;
 END LOOP;
 IF (SELECT count(*) FROM kini_private.accounts)<>(SELECT count(*) FROM kini_private_archive_20261202.local_accounts)
  OR (SELECT count(*) FROM kini_private.members)<>(SELECT count(*) FROM kini_private_archive_20261202.members)
  OR (SELECT count(*) FROM kini_private.inventory_items)<>(SELECT count(*) FROM kini_private_archive_20261202.inventory_items) THEN
  RAISE EXCEPTION 'copied_row_count_mismatch';
 END IF;
 IF EXISTS(SELECT 1 FROM kini_private.accounts a JOIN kini_private_archive_20261202.local_accounts b USING(id)
  WHERE a.login_name<>b.login_name OR a.password_hash<>b.password_hash OR a.active<>b.active) THEN
  RAISE EXCEPTION 'account_identity_mismatch';
 END IF;
 IF EXISTS(SELECT 1 FROM kini_private.inventory_items a
  JOIN kini_private_archive_20261202.inventory_items b ON a.id=md5('kini:v2:stock:'||b.id)::uuid
  WHERE a.quantity<>b.quantity::numeric OR a.unit<>b.unit) THEN
  RAISE EXCEPTION 'stock_quantity_mismatch';
 END IF;
END;
$verify$;

-- Freeze original data, including administrator writes, unless explicitly restored.
CREATE FUNCTION kini_private_archive_20261202.reject_archive_write() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN RAISE EXCEPTION 'private_archive_is_read_only' USING ERRCODE='55000'; END;
$$;
DO $security$
DECLARE t record; r text;
BEGIN
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='kini_private_archive_20261202' AND c.relkind IN ('r','p') LOOP
  EXECUTE format('CREATE TRIGGER v2_archive_read_only BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON kini_private_archive_20261202.%I FOR EACH STATEMENT EXECUTE FUNCTION kini_private_archive_20261202.reject_archive_write()',t.relname);
 END LOOP;
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
  WHERE n.nspname='kini_private' AND c.relkind IN ('r','p') LOOP
  EXECUTE format('ALTER TABLE kini_private.%I ENABLE ROW LEVEL SECURITY',t.relname);
  EXECUTE format('ALTER TABLE kini_private.%I FORCE ROW LEVEL SECURITY',t.relname);
 END LOOP;
 REVOKE ALL ON SCHEMA kini_private,kini_private_archive_20261202 FROM PUBLIC;
 REVOKE ALL ON ALL TABLES IN SCHEMA kini_private FROM PUBLIC;
 REVOKE ALL ON ALL FUNCTIONS IN SCHEMA kini_private FROM PUBLIC;
 REVOKE ALL ON ALL SEQUENCES IN SCHEMA kini_private FROM PUBLIC;
 REVOKE ALL ON FUNCTION kini_private_archive_20261202.reject_archive_write() FROM PUBLIC;
 FOREACH r IN ARRAY ARRAY['anon','authenticated','service_role','kini_app'] LOOP
  IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=r) THEN
   EXECUTE format('REVOKE ALL ON SCHEMA kini_private,kini_private_archive_20261202 FROM %I',r);
   EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA kini_private FROM %I',r);
   EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA kini_private FROM %I',r);
   EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA kini_private FROM %I',r);
  END IF;
 END LOOP;
END;
$security$;
NOTIFY pgrst,'reload schema';
SELECT 'private_eight_cutover_verified' AS status,
 (SELECT count(*) FROM private_archive_fingerprints) AS archived_tables,
 (SELECT count(*) FROM kini_private.accounts) AS accounts,
 (SELECT count(*) FROM kini_private.members) AS members,
 (SELECT count(*) FROM kini_private.inventory_items) AS inventory_items;
COMMIT;
"""

def build():
    parts = [PRELUDE]
    for name in ('schema.sql', 'validation.sql', 'migrate_accounts_profiles_stock.sql'):
        parts.append((ROOT / 'app/db/private_v2' / name).read_text(encoding='utf-8'))
    return '\n'.join(parts + [FINISH])

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(build(), encoding='utf-8')
    print('Built explicit cutover SQL:', args.output)
