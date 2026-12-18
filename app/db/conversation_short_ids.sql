-- TBL-VOICE-01~03 / FR-166, FR-191 / NFR-012, NFR-032.
-- REVIEW/ISOLATED REHEARSAL ONLY. No application startup invokes this file.
-- Seed approved UUID history first. Apply while voice writes are disabled, as postgres.
-- Preserve UUID nonces and payload hashes; only the six conversation identity/reference columns change.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='120s';
SET LOCAL search_path=pg_catalog,kini_private;
SELECT pg_advisory_xact_lock(hashtextextended('kini:conversation-short-v1',0));
DO $preflight$
BEGIN
 IF current_user<>'postgres' THEN RAISE EXCEPTION 'reviewed_admin_required'; END IF;
 IF EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid IN ('kini_private.conversation_sessions'::regclass,'kini_private.conversation_turns'::regclass) AND attname='request_key' AND NOT attisdropped) THEN
  RAISE EXCEPTION 'conversation_id_migration_already_applied';
 END IF;
 IF EXISTS(SELECT 1 FROM pg_attribute WHERE (attrelid,attname) IN
  (('kini_private.conversation_sessions'::regclass,'id'),('kini_private.conversation_turns'::regclass,'id'),
   ('kini_private.conversation_turns'::regclass,'session_id'),('kini_private.conversation_turns'::regclass,'confirmed_turn_id'),
   ('kini_private.conversation_messages'::regclass,'session_id'),('kini_private.conversation_messages'::regclass,'turn_id'))
   AND atttypid<>'uuid'::regtype) THEN RAISE EXCEPTION 'expected_original_uuid_schema'; END IF;
 IF to_regclass('kini_private.short_cv_id') IS NOT NULL OR to_regclass('kini_private.short_ct_id') IS NOT NULL THEN RAISE EXCEPTION 'unexpected_conversation_sequence'; END IF;
END $preflight$;
LOCK TABLE kini_private.conversation_sessions,kini_private.conversation_turns,kini_private.conversation_messages IN ACCESS EXCLUSIVE MODE;
CREATE TEMP TABLE conversation_cv_map ON COMMIT DROP AS
 SELECT id AS nonce, 'CV'||lpad(row_number() OVER(ORDER BY started_at,id)::text,6,'0') AS short_id FROM kini_private.conversation_sessions;
CREATE TEMP TABLE conversation_ct_map ON COMMIT DROP AS
 SELECT id AS nonce, 'CT'||lpad(row_number() OVER(ORDER BY created_at,id)::text,6,'0') AS short_id FROM kini_private.conversation_turns;
CREATE TEMP TABLE conversation_before_sessions ON COMMIT DROP AS TABLE kini_private.conversation_sessions;
CREATE TEMP TABLE conversation_before_turns ON COMMIT DROP AS TABLE kini_private.conversation_turns;
CREATE TEMP TABLE conversation_before_messages ON COMMIT DROP AS TABLE kini_private.conversation_messages;
CREATE TEMP TABLE conversation_id_fks ON COMMIT DROP AS
 SELECT conrelid::regclass AS source_table,conname,pg_get_constraintdef(oid,true) AS definition
 FROM pg_constraint WHERE contype='f' AND confrelid IN
 ('kini_private.conversation_sessions'::regclass,'kini_private.conversation_turns'::regclass);
DO $capacity$
BEGIN
 IF (SELECT count(*) FROM conversation_cv_map)>999999 OR (SELECT count(*) FROM conversation_ct_map)>999999 THEN RAISE EXCEPTION 'conversation_short_id_capacity'; END IF;
 IF EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid IN ('kini_private.conversation_sessions'::regclass,'kini_private.conversation_turns'::regclass,'kini_private.conversation_messages'::regclass) AND tgname='voice_record_guard' AND tgenabled<>'O') THEN RAISE EXCEPTION 'unexpected_voice_guard_state'; END IF;
END $capacity$;
ALTER TABLE kini_private.conversation_sessions DISABLE TRIGGER voice_record_guard;
ALTER TABLE kini_private.conversation_turns DISABLE TRIGGER voice_record_guard;
ALTER TABLE kini_private.conversation_messages DISABLE TRIGGER voice_record_guard;
DO $drop_fks$
DECLARE item record;
BEGIN FOR item IN SELECT * FROM conversation_id_fks LOOP
 EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I',item.source_table,item.conname);
END LOOP; END $drop_fks$;
ALTER TABLE kini_private.conversation_sessions ADD COLUMN request_key uuid;
ALTER TABLE kini_private.conversation_turns ADD COLUMN request_key uuid;
UPDATE kini_private.conversation_sessions SET request_key=id;
UPDATE kini_private.conversation_turns SET request_key=id;
ALTER TABLE kini_private.conversation_sessions ALTER COLUMN id DROP DEFAULT;
ALTER TABLE kini_private.conversation_sessions ALTER COLUMN id TYPE text USING id::text;
ALTER TABLE kini_private.conversation_turns ALTER COLUMN id TYPE text USING id::text,
 ALTER COLUMN session_id TYPE text USING session_id::text,
 ALTER COLUMN confirmed_turn_id TYPE text USING confirmed_turn_id::text;
ALTER TABLE kini_private.conversation_messages ALTER COLUMN session_id TYPE text USING session_id::text;
ALTER TABLE kini_private.conversation_messages ALTER COLUMN turn_id TYPE text USING turn_id::text;
UPDATE kini_private.conversation_sessions t SET id=m.short_id FROM conversation_cv_map m WHERE t.request_key=m.nonce;
UPDATE kini_private.conversation_turns t SET id=m.short_id FROM conversation_ct_map m WHERE t.request_key=m.nonce;
UPDATE kini_private.conversation_turns t SET session_id=m.short_id FROM conversation_cv_map m WHERE t.session_id=m.nonce::text;
UPDATE kini_private.conversation_turns t SET confirmed_turn_id=m.short_id FROM conversation_ct_map m WHERE t.confirmed_turn_id=m.nonce::text;
UPDATE kini_private.conversation_messages t SET session_id=m.short_id FROM conversation_cv_map m WHERE t.session_id=m.nonce::text;
UPDATE kini_private.conversation_messages t SET turn_id=m.short_id FROM conversation_ct_map m WHERE t.turn_id=m.nonce::text;
ALTER TABLE kini_private.conversation_sessions ALTER COLUMN request_key SET NOT NULL, ADD CONSTRAINT conversation_sessions_request_key_key UNIQUE(request_key), ADD CONSTRAINT conversation_sessions_short_id_check CHECK(id ~ '^CV[0-9]{6}$');
ALTER TABLE kini_private.conversation_turns ALTER COLUMN request_key SET NOT NULL, ADD CONSTRAINT conversation_turns_request_key_key UNIQUE(request_key), ADD CONSTRAINT conversation_turns_short_id_check CHECK(id ~ '^CT[0-9]{6}$');
CREATE SEQUENCE kini_private.short_cv_id MINVALUE 1 MAXVALUE 999999 NO CYCLE;
CREATE SEQUENCE kini_private.short_ct_id MINVALUE 1 MAXVALUE 999999 NO CYCLE;
DO $seed_sequences$
DECLARE n bigint;
BEGIN
 SELECT count(*) INTO n FROM conversation_cv_map; IF n>0 THEN PERFORM setval('kini_private.short_cv_id',n,true); END IF;
 SELECT count(*) INTO n FROM conversation_ct_map; IF n>0 THEN PERFORM setval('kini_private.short_ct_id',n,true); END IF;
END $seed_sequences$;
CREATE FUNCTION kini_private.next_conversation_id(prefix text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $allocate$
DECLARE n bigint;
BEGIN
 IF prefix IS NULL OR prefix NOT IN ('CV','CT') THEN RAISE EXCEPTION 'invalid_conversation_id_prefix'; END IF;
 n:=nextval(format('kini_private.short_%s_id',lower(prefix))::regclass);
 RETURN prefix||lpad(n::text,6,'0');
END $allocate$;
REVOKE ALL ON FUNCTION kini_private.next_conversation_id(text) FROM PUBLIC,anon,authenticated,service_role,kini_voice_retention;
GRANT EXECUTE ON FUNCTION kini_private.next_conversation_id(text) TO kini_app;
REVOKE ALL ON SEQUENCE kini_private.short_cv_id,kini_private.short_ct_id FROM PUBLIC,anon,authenticated,service_role,kini_app,kini_voice_retention;
ALTER TABLE kini_private.conversation_sessions ALTER COLUMN id SET DEFAULT kini_private.next_conversation_id('CV');
ALTER TABLE kini_private.conversation_turns ALTER COLUMN id SET DEFAULT kini_private.next_conversation_id('CT');
CREATE FUNCTION kini_private.guard_conversation_request_key() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $immutable_nonce$
BEGIN
 IF NEW.request_key IS DISTINCT FROM OLD.request_key THEN RAISE EXCEPTION 'conversation_request_key_is_immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $immutable_nonce$;
REVOKE ALL ON FUNCTION kini_private.guard_conversation_request_key() FROM PUBLIC,anon,authenticated,service_role,kini_voice_retention;
GRANT EXECUTE ON FUNCTION kini_private.guard_conversation_request_key() TO kini_app;
CREATE TRIGGER conversation_request_key_guard BEFORE UPDATE ON kini_private.conversation_sessions FOR EACH ROW EXECUTE FUNCTION kini_private.guard_conversation_request_key();
CREATE TRIGGER conversation_request_key_guard BEFORE UPDATE ON kini_private.conversation_turns FOR EACH ROW EXECUTE FUNCTION kini_private.guard_conversation_request_key();
DO $restore_fks$
DECLARE item record;
BEGIN FOR item IN SELECT * FROM conversation_id_fks LOOP
 EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I %s',item.source_table,item.conname,item.definition);
END LOOP; END $restore_fks$;
ALTER TABLE kini_private.conversation_sessions ENABLE TRIGGER voice_record_guard;
ALTER TABLE kini_private.conversation_turns ENABLE TRIGGER voice_record_guard;
ALTER TABLE kini_private.conversation_messages ENABLE TRIGGER voice_record_guard;
DO $preservation$
BEGIN
 IF EXISTS(SELECT 1 FROM conversation_before_sessions b FULL JOIN kini_private.conversation_sessions n ON n.request_key=b.id WHERE n.id IS NULL OR b.id IS NULL OR (to_jsonb(n)-ARRAY['id','request_key']) IS DISTINCT FROM (to_jsonb(b)-'id')) THEN RAISE EXCEPTION 'conversation_session_facts_changed'; END IF;
 IF EXISTS(SELECT 1 FROM conversation_before_turns b FULL JOIN kini_private.conversation_turns n ON n.request_key=b.id WHERE n.id IS NULL OR b.id IS NULL OR (to_jsonb(n)-ARRAY['id','session_id','confirmed_turn_id','request_key']) IS DISTINCT FROM (to_jsonb(b)-ARRAY['id','session_id','confirmed_turn_id'])) THEN RAISE EXCEPTION 'conversation_turn_facts_changed'; END IF;
 IF EXISTS(SELECT 1 FROM conversation_before_messages b FULL JOIN kini_private.conversation_messages n ON n.id=b.id WHERE n.id IS NULL OR b.id IS NULL OR (to_jsonb(n)-ARRAY['session_id','turn_id']) IS DISTINCT FROM (to_jsonb(b)-ARRAY['session_id','turn_id'])) THEN RAISE EXCEPTION 'conversation_message_facts_changed'; END IF;
 IF EXISTS(SELECT 1 FROM pg_constraint WHERE contype='f' AND conrelid IN ('kini_private.conversation_sessions'::regclass,'kini_private.conversation_turns'::regclass,'kini_private.conversation_messages'::regclass) AND NOT convalidated) THEN RAISE EXCEPTION 'conversation_foreign_key_not_validated'; END IF;
END $preservation$;
COMMIT;
