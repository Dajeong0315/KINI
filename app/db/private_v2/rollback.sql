-- Only before the new application starts writing; archive both versions, delete neither.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
SELECT pg_advisory_xact_lock(1263095369,81202);
DO $guard$
DECLARE t record; n bigint;
BEGIN
 IF to_regnamespace('kini_private_archive_20261202') IS NULL
  OR to_regnamespace('kini_private_v2_retired_20261202') IS NOT NULL THEN
  RAISE EXCEPTION 'rollback_schema_state_mismatch';
 END IF;
 IF EXISTS(SELECT 1 FROM kini_private.recommendations)
  OR EXISTS(SELECT 1 FROM kini_private.cooking_sessions)
  OR EXISTS(SELECT 1 FROM kini_private.inventory_events)
  OR EXISTS(SELECT 1 FROM kini_private.meals)
  OR EXISTS(SELECT 1 FROM kini_private.operation_logs WHERE category<>'migration')
  OR EXISTS(SELECT 1 FROM kini_private.accounts WHERE updated_at>created_at)
  OR EXISTS(SELECT 1 FROM kini_private.members WHERE updated_at>created_at) THEN
  RAISE EXCEPTION 'new_data_exists_manual_reconciliation_required';
 END IF;
 IF (SELECT count(*) FROM kini_private.accounts)<>(SELECT count(*) FROM kini_private_archive_20261202.local_accounts)
  OR (SELECT count(*) FROM kini_private.members)<>(SELECT count(*) FROM kini_private_archive_20261202.members)
  OR (SELECT count(*) FROM kini_private.inventory_items)<>(SELECT count(*) FROM kini_private_archive_20261202.inventory_items)
  OR EXISTS(SELECT 1 FROM kini_private.inventory_items a JOIN kini_private_archive_20261202.inventory_items b
   ON a.id=md5('kini:v2:stock:'||b.id)::uuid WHERE a.quantity<>b.quantity::numeric OR a.unit<>b.unit) THEN
  RAISE EXCEPTION 'new_data_exists_manual_reconciliation_required';
 END IF;
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace s ON s.oid=c.relnamespace
  WHERE s.nspname='kini_private_archive_20261202' AND c.relkind IN ('r','p') LOOP
  EXECUTE format('DROP TRIGGER v2_archive_read_only ON kini_private_archive_20261202.%I',t.relname);
 END LOOP;
END;
$guard$;
ALTER SCHEMA kini_private RENAME TO kini_private_v2_retired_20261202;
ALTER SCHEMA kini_private_archive_20261202 RENAME TO kini_private;
GRANT USAGE ON SCHEMA kini_private TO kini_app;
COMMENT ON SCHEMA kini_private IS 'Legacy schema restored after eight-table cutover. Retired v2 preserved separately.';
NOTIFY pgrst,'reload schema';
COMMIT;
