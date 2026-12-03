BEGIN READ ONLY;
SELECT 'new_tables' AS check_name,string_agg(c.relname,', ' ORDER BY c.relname) AS result
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private' AND c.relkind IN ('r','p')
UNION ALL SELECT 'accounts',count(*)::text FROM kini_private.accounts
UNION ALL SELECT 'members',count(*)::text FROM kini_private.members
UNION ALL SELECT 'inventory_items',count(*)::text FROM kini_private.inventory_items
UNION ALL SELECT 'archived_tables',count(*)::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private_archive_20261202' AND c.relkind IN ('r','p')
UNION ALL SELECT 'archived_views',count(*)::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private_archive_20261202' AND c.relkind IN ('v','m')
UNION ALL SELECT 'archive_write_guards',count(*)::text FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
 JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='kini_private_archive_20261202'
 AND t.tgname='v2_archive_read_only' AND t.tgenabled='O'
UNION ALL SELECT 'enforced_rls_tables',count(*)::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname='kini_private' AND c.relkind IN ('r','p') AND c.relrowsecurity AND c.relforcerowsecurity
UNION ALL SELECT 'unvalidated_constraints',count(*)::text FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
 WHERE n.nspname='kini_private' AND NOT c.convalidated
UNION ALL SELECT 'runtime_private_access',has_schema_privilege('kini_app','kini_private','USAGE')::text
UNION ALL SELECT 'runtime_archive_access',has_schema_privilege('kini_app','kini_private_archive_20261202','USAGE')::text
UNION ALL SELECT 'anon_private_access',has_schema_privilege('anon','kini_private','USAGE')::text
UNION ALL SELECT 'migration_record',count(*)::text FROM kini_private.operation_logs
 WHERE category='migration' AND event_name='private_eight_table_cutover' AND status='success';
COMMIT;
