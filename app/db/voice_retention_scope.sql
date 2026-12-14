-- DBA-reviewed fragment; run inside the approved migration transaction, never at app startup.
-- NFR-VOICE-RETENTION-01: discover only conversation-owning account IDs, not business rows.
DO $voice_scope_owner$
BEGIN
 IF current_user <> 'postgres' OR NOT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname=current_user AND rolbypassrls
 ) THEN RAISE EXCEPTION 'retention_scope_requires_reviewed_bypass_owner'; END IF;
END $voice_scope_owner$;
CREATE FUNCTION kini_private.voice_retention_accounts()
RETURNS SETOF text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,kini_private
-- Keep the exact body independent of SQL Editor/Windows clipboard line endings.
AS E'SELECT DISTINCT account_id::text\nFROM kini_private.conversation_sessions\nORDER BY 1';
ALTER FUNCTION kini_private.voice_retention_accounts() OWNER TO postgres;
REVOKE ALL ON FUNCTION kini_private.voice_retention_accounts()
FROM PUBLIC,kini_app,anon,authenticated,service_role,kini_voice_retention_worker;
GRANT EXECUTE ON FUNCTION kini_private.voice_retention_accounts() TO kini_voice_retention;
