-- Code rollback only: restored stock and original journal rows remain intact.
BEGIN;
DO $patch$
DECLARE definition text;
 old_fragment text := 'AND id=(v->>''original_event_id'')::uuid AND event_type=''cooking''';
 new_fragment text := 'AND id=(v->>''original_event_id'')::uuid AND event_type IN (''cooking'',''stock_out'')';
BEGIN
 SELECT pg_get_functiondef('kini_private.validate_private_row()'::regprocedure) INTO definition;
 IF strpos(definition,old_fragment)>0 AND strpos(definition,new_fragment)=0 THEN RETURN; END IF;
 IF (length(definition)-length(replace(definition,new_fragment,'')))/length(new_fragment)<>1 THEN
  RAISE EXCEPTION 'owned restore-source validation fragment required';
 END IF;
 EXECUTE replace(definition,new_fragment,old_fragment);
END $patch$;
COMMIT;
