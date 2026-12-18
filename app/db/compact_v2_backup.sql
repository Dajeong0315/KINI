-- Reviewed project only. Run before the cutover, with the app stopped for writes.
-- This private rollback schema is not part of the exposed service schema.
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
DO $guard$
BEGIN
 IF current_user <> 'postgres' OR to_regnamespace('kini_cutover_backup_20261214') IS NOT NULL
    OR to_regclass('kini_private.recommendations') IS NULL THEN
  RAISE EXCEPTION 'reviewed_admin_and_unused_backup_name_required';
 END IF;
END $guard$;
CREATE SCHEMA kini_cutover_backup_20261214 AUTHORIZATION postgres;
REVOKE ALL ON SCHEMA kini_cutover_backup_20261214 FROM PUBLIC,anon,authenticated,service_role,kini_app;
DO $backup$
DECLARE t record;
BEGIN
 FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='kini_private' AND c.relkind IN ('r','p') ORDER BY c.relname
 LOOP
  EXECUTE format('CREATE TABLE kini_cutover_backup_20261214.%I AS TABLE kini_private.%I',t.relname,t.relname);
 END LOOP;
END $backup$;
CREATE TABLE kini_cutover_backup_20261214.ingredient_nutrition AS
 SELECT id,nutrition FROM public.ingredients;
CREATE TABLE kini_cutover_backup_20261214.active_releases AS TABLE sources.active_data_releases;
CREATE TABLE kini_cutover_backup_20261214.schema_state AS
 SELECT 'function'::text AS kind,n.nspname AS schema_name,p.proname AS object_name,
        pg_get_functiondef(p.oid) AS definition
 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
 WHERE n.nspname='kini_private' AND p.prokind='f'
 UNION ALL
 SELECT 'constraint',n.nspname,c.relname||'.'||k.conname,pg_get_constraintdef(k.oid)
 FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private'
 UNION ALL
 SELECT 'index',schemaname,indexname,indexdef FROM pg_indexes WHERE schemaname='kini_private';
REVOKE ALL ON ALL TABLES IN SCHEMA kini_cutover_backup_20261214 FROM PUBLIC,anon,authenticated,service_role,kini_app;
COMMENT ON SCHEMA kini_cutover_backup_20261214 IS
 'Protected pre-cutover rollback data. Not an application schema. No backend/client access.';
COMMIT;
