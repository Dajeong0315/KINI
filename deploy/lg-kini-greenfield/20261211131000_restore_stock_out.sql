-- Restore confirmed cooking stock_out journals as well as legacy cooking rows.
-- Preserve the original household, session, item, unit, amount and replay checks.
BEGIN;
DO $patch$
DECLARE definition text;
 old_fragment text := 'AND id=(v->>''original_event_id'')::uuid AND event_type=''cooking''';
 new_fragment text := 'AND id=(v->>''original_event_id'')::uuid AND event_type IN (''cooking'',''stock_out'')';
BEGIN
 SELECT pg_get_functiondef('kini_private.validate_private_row()'::regprocedure) INTO definition;
 IF strpos(definition,new_fragment)>0 AND strpos(definition,old_fragment)=0 THEN RETURN; END IF;
 IF (length(definition)-length(replace(definition,old_fragment,'')))/length(old_fragment)<>1 THEN
  RAISE EXCEPTION 'reviewed restore-source validation fragment required';
 END IF;
 EXECUTE replace(definition,old_fragment,new_fragment);
END $patch$;
COMMIT;
