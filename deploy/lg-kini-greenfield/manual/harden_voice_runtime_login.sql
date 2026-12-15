-- API-VOICE-RET-07 / NFR-012: manual DBA candidate, NOT an automatic migration.
-- In the same protected DBA session, explicitly choose the reviewed runtime role:
-- SELECT set_config('kini.reviewed_runtime_login','<reviewed-runtime-role>',false);
-- No password, role membership, business ACL or object owner is changed.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='15s';
DO $guard$
DECLARE target text := nullif(current_setting('kini.reviewed_runtime_login',true),'');
BEGIN
    IF target IS NULL OR target IN ('postgres','kini_app','kini_voice_retention')
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=target AND rolcanlogin
           AND NOT rolsuper AND NOT rolbypassrls) THEN
        RAISE EXCEPTION 'reviewed_runtime_login_required';
    END IF;
    IF NOT pg_has_role(target,'kini_app','MEMBER')
       OR pg_has_role(target,'kini_voice_retention','MEMBER') THEN
        RAISE EXCEPTION 'runtime_membership_review_required';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner WHERE r.rolname=target) THEN
        RAISE EXCEPTION 'runtime_object_ownership_review_required';
    END IF;
    EXECUTE format('ALTER ROLE %I NOCREATEDB NOCREATEROLE NOREPLICATION',target);
END;
$guard$;
COMMIT;
-- Reconnect the app identity and run check_voice_retention.py --mode app.
-- Never restore elevated flags merely to bypass a failed operational check.
