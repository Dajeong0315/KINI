-- API-VOICE-RET-07 / DEC-VOICE-04: DBA-reviewed manual provisioning candidate.
-- NOT an automatically applied migration. The 3 conversation tables already exist.
-- Credentials must be provisioned through the protected DBA workflow, never Git.
-- PostgreSQL 16+. Apply once; existing worker is rejected rather than overwritten.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '15s';
DO $guard$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='kini_voice_retention'
        AND NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls
        AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolreplication) THEN
        RAISE EXCEPTION 'restricted_retention_role_required';
    END IF;
    IF pg_has_role('kini_app','kini_voice_retention','MEMBER') THEN
        RAISE EXCEPTION 'app_must_not_be_retention_member';
    END IF;
    IF (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='kini_private' AND c.relname IN
        ('conversation_sessions','conversation_turns','conversation_messages')
        AND c.relkind='r' AND c.relrowsecurity AND c.relforcerowsecurity) <> 3 THEN
        RAISE EXCEPTION 'protected_conversation_tables_required';
    END IF;
END;
$guard$;
CREATE ROLE kini_voice_retention_worker LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS
    NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 2;
-- NOINHERIT: a job must SET LOCAL ROLE explicitly. No ADMIN OPTION.
GRANT kini_voice_retention TO kini_voice_retention_worker WITH INHERIT FALSE, SET TRUE;
DO $connect$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO kini_voice_retention_worker', current_database());
END;
$connect$;
ALTER ROLE kini_voice_retention_worker SET statement_timeout='15s';
ALTER ROLE kini_voice_retention_worker SET lock_timeout='5s';
ALTER ROLE kini_voice_retention_worker SET idle_in_transaction_session_timeout='30s';
COMMIT;
-- This file sets no password, creates no account roster and enables no storage/timer.
-- Before use: protected credential/TLS setup + check_voice_retention.py --mode retention.
-- Disable a provisioned identity with ALTER ROLE ... NOLOGIN; revoke membership only
-- after stopping its timer and deciding how existing conversations will be purged.
