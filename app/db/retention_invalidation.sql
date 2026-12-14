-- Candidate fragment only: caller owns the transaction and project/data guards.
-- Keep all existing trigger bindings and AI validation functions unchanged.
CREATE OR REPLACE FUNCTION kini_private.invalidate_preference_sources()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog,kini_private
AS $invalidation$
DECLARE a text; m text; sid text; privileged_session boolean; same_profile boolean:=false;
BEGIN
 IF TG_LEVEL<>'ROW' THEN
  RAISE EXCEPTION 'preference_invalidation_context_forbidden' USING ERRCODE='42501';
 END IF;
 -- Real relation OIDs, timings and operations: a same-name temp trigger is invalid.
 IF TG_RELID='kini_private.meals'::regclass AND TG_WHEN='AFTER' AND TG_OP IN ('INSERT','UPDATE','DELETE') THEN
  IF TG_OP='DELETE' THEN a:=OLD.account_id; m:=OLD.member_id;
  ELSE
   a:=NEW.account_id; m:=NEW.member_id;
   IF TG_OP='UPDATE' AND (NEW.account_id IS DISTINCT FROM OLD.account_id OR NEW.id IS DISTINCT FROM OLD.id) THEN
    RAISE EXCEPTION 'preference_source_identity_changed' USING ERRCODE='23514'; END IF;
  END IF;
 ELSIF TG_RELID='kini_private.members'::regclass AND TG_WHEN='AFTER' AND TG_OP='UPDATE' THEN
  IF NEW.account_id IS DISTINCT FROM OLD.account_id OR NEW.id IS DISTINCT FROM OLD.id THEN
   RAISE EXCEPTION 'preference_source_identity_changed' USING ERRCODE='23514'; END IF;
  a:=OLD.account_id; m:=OLD.id;
  same_profile:=(NEW.preferences,NEW.allergies,NEW.allergy_status) IS NOT DISTINCT FROM (OLD.preferences,OLD.allergies,OLD.allergy_status);
 ELSIF TG_RELID='kini_private.conversation_sessions'::regclass AND TG_WHEN='BEFORE' AND TG_OP='DELETE' THEN
  a:=OLD.account_id; m:=OLD.speaker_member_id;
 ELSIF TG_RELID='kini_private.conversation_messages'::regclass AND TG_WHEN='AFTER' AND TG_OP IN ('INSERT','DELETE') THEN
  IF TG_OP='DELETE' THEN a:=OLD.account_id; sid:=OLD.session_id::text;
  ELSE a:=NEW.account_id; sid:=NEW.session_id::text; END IF;
 ELSE
  RAISE EXCEPTION 'preference_invalidation_context_forbidden' USING ERRCODE='42501';
 END IF;
 -- CURRENT_USER is the definer. Only the real authenticated DBA session may
 -- import across scopes; app and worker logins must retain their exact scope.
 SELECT rolsuper OR rolbypassrls INTO privileged_session FROM pg_catalog.pg_roles WHERE rolname=SESSION_USER;
 IF a IS NULL OR (pg_catalog.current_setting('kini.account_id',true) IS DISTINCT FROM a AND NOT coalesce(privileged_session,false)) THEN
  RAISE EXCEPTION 'preference_invalidation_scope_mismatch' USING ERRCODE='42501';
 END IF;
 IF same_profile THEN RETURN NEW; END IF;
 IF sid IS NOT NULL THEN
  SELECT speaker_member_id INTO m FROM kini_private.conversation_sessions WHERE account_id=a AND id::text=sid;
 END IF;
 IF m IS NOT NULL THEN
  UPDATE kini_private.ai_preference_analysis SET analysis='{}',status='pending',source_hash=NULL,revision=revision+1
   WHERE account_id=a AND member_id=m AND learning_enabled;
 END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END;
$invalidation$;
ALTER FUNCTION kini_private.invalidate_preference_sources() OWNER TO postgres;
REVOKE EXECUTE ON FUNCTION kini_private.invalidate_preference_sources() FROM PUBLIC,kini_voice_retention,kini_voice_retention_worker;
GRANT EXECUTE ON FUNCTION kini_private.invalidate_preference_sources() TO kini_app;
REVOKE SELECT ON TABLE kini_private.ai_preference_analysis FROM kini_voice_retention;
REVOKE UPDATE(analysis,revision,source_hash,status) ON TABLE kini_private.ai_preference_analysis FROM kini_voice_retention;
