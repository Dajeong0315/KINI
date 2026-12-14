-- Read-only freshness receipt; contains counts/hashes, never business rows.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TimeZone='UTC';
SELECT jsonb_build_object(
 'fridges',(SELECT jsonb_build_object('rows',count(*),'hash',md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY md5(to_jsonb(x)::text)),''))) FROM kini_private.fridges x),
 'inventory_items',(SELECT jsonb_build_object('rows',count(*),'hash',md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY md5(to_jsonb(x)::text)),''))) FROM kini_private.inventory_items x),
 'inventory_events',(SELECT jsonb_build_object('rows',count(*),'hash',md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY md5(to_jsonb(x)::text)),''))) FROM kini_private.inventory_events x)
) AS inventory_reviewed_source;
COMMIT;
