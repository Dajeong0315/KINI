-- REVIEW CANDIDATE ONLY: inside approved voice-only transaction, after role creation.
-- Owner-definer invalidation performs derived AI update. App EXECUTE/owners unchanged.
REVOKE EXECUTE ON FUNCTION kini_private.guard_ai_preference_analysis(),kini_private.member_ai_preference_valid(jsonb)
FROM kini_voice_retention,kini_voice_retention_worker;
