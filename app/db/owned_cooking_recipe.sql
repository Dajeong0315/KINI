-- API-OWNED-RECIPE-1214 / NFR-007: reviewed fragment, caller owns the transaction.
-- Install after the canonical private/catalog contract, never at app startup.
DO $owned_recipe_install$
BEGIN
 IF current_user<>'postgres'
    OR current_setting('kini.owned_cooking_recipe_reviewed',true) IS DISTINCT FROM 'true'
    OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='postgres' AND (rolsuper OR rolbypassrls))
 THEN RAISE EXCEPTION 'owned_cooking_recipe_review_required'; END IF;
 IF pg_catalog.to_regprocedure('kini_private.read_owned_cooking_recipe(text,text)') IS NOT NULL
 THEN RAISE EXCEPTION 'owned_cooking_recipe_already_installed_review_definition'; END IF;
END $owned_recipe_install$;

CREATE FUNCTION kini_private.read_owned_cooking_recipe(p_account text,p_session text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path=pg_catalog
AS $owned_recipe$
DECLARE privileged_session boolean;
BEGIN
 IF p_account IS NULL OR p_session IS NULL
    OR p_account !~ '^H[0-9]{6}$' OR p_session !~ '^CS[0-9]{6}$'
 THEN RAISE EXCEPTION 'invalid_owned_cooking_identity' USING ERRCODE='22023'; END IF;
 SELECT rolsuper OR rolbypassrls INTO privileged_session
 FROM pg_catalog.pg_roles WHERE rolname=SESSION_USER;
 IF NOT coalesce(privileged_session,false)
    AND pg_catalog.current_setting('kini.account_id',true) IS DISTINCT FROM p_account
 THEN RAISE EXCEPTION 'owned_cooking_account_scope_mismatch' USING ERRCODE='42501'; END IF;
 RETURN (
  SELECT pg_catalog.to_jsonb(r) || pg_catalog.jsonb_build_object(
    'owned_source_code',l.source_code,
    'owned_content_sha256',pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.to_jsonb(r)::text,'UTF8')),'hex'))
  FROM kini_private.cooking_sessions s
  JOIN public.recipes r ON r.id=s.recipe_ref->>'id'
  JOIN sources.releases l ON l.id=r.release_id
  JOIN sources.registry g ON g.code=l.source_code
  WHERE s.account_id=p_account AND s.id=p_session AND r.id ~ '^R[0-9]{6}$'
    AND l.source_code='mfds_recipe' AND l.status='published' AND g.rights_status='approved'
 );
END $owned_recipe$;
ALTER FUNCTION kini_private.read_owned_cooking_recipe(text,text) OWNER TO postgres;
REVOKE ALL ON FUNCTION kini_private.read_owned_cooking_recipe(text,text) FROM PUBLIC;
DO $owned_recipe_acl$
DECLARE role_name text; unexpected record;
BEGIN
 -- Newly created functions may inherit deployment-specific default ACLs.
 FOR unexpected IN
  SELECT DISTINCT r.rolname FROM pg_catalog.pg_proc p
  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
  JOIN pg_catalog.pg_roles r ON r.oid=a.grantee
  WHERE p.oid='kini_private.read_owned_cooking_recipe(text,text)'::pg_catalog.regprocedure
    AND a.grantee<>p.proowner AND r.rolname NOT IN ('kini_app','kini_voice_runtime')
 LOOP
  EXECUTE pg_catalog.format('REVOKE ALL ON FUNCTION kini_private.read_owned_cooking_recipe(text,text) FROM %I',unexpected.rolname);
 END LOOP;
 FOREACH role_name IN ARRAY ARRAY['anon','authenticated','service_role','kini_voice_retention','kini_voice_retention_worker'] LOOP
  IF EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=role_name) THEN
   EXECUTE pg_catalog.format('REVOKE ALL ON FUNCTION kini_private.read_owned_cooking_recipe(text,text) FROM %I',role_name);
  END IF;
 END LOOP;
 FOREACH role_name IN ARRAY ARRAY['kini_app','kini_voice_runtime'] LOOP
  IF EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=role_name) THEN
   EXECUTE pg_catalog.format('GRANT EXECUTE ON FUNCTION kini_private.read_owned_cooking_recipe(text,text) TO %I',role_name);
  END IF;
 END LOOP;
END $owned_recipe_acl$;

DO $owned_recipe_acl_verify$
DECLARE role_name text;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_catalog.pg_proc p
   JOIN pg_catalog.pg_roles owner_role ON owner_role.oid=p.proowner
   WHERE p.oid='kini_private.read_owned_cooking_recipe(text,text)'::pg_catalog.regprocedure
     AND owner_role.rolname='postgres' AND p.prosecdef AND p.provolatile='s'
     AND p.proconfig=ARRAY['search_path=pg_catalog'])
 THEN RAISE EXCEPTION 'owned_cooking_recipe_boundary_definition_mismatch'; END IF;
 IF EXISTS(SELECT 1 FROM pg_catalog.pg_proc p
   CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
   WHERE p.oid='kini_private.read_owned_cooking_recipe(text,text)'::pg_catalog.regprocedure
     AND a.grantee=0 AND a.privilege_type='EXECUTE')
 THEN RAISE EXCEPTION 'owned_cooking_recipe_public_execute_forbidden'; END IF;
 IF EXISTS(SELECT 1 FROM pg_catalog.pg_proc p
   CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
   WHERE p.oid='kini_private.read_owned_cooking_recipe(text,text)'::pg_catalog.regprocedure
     AND a.grantee<>p.proowner AND a.grantee<>0
     AND a.grantee NOT IN (SELECT oid FROM pg_catalog.pg_roles WHERE rolname IN ('kini_app','kini_voice_runtime')))
 THEN RAISE EXCEPTION 'owned_cooking_recipe_unexpected_execute_grantee'; END IF;
 FOREACH role_name IN ARRAY ARRAY['anon','authenticated','service_role','kini_voice_retention','kini_voice_retention_worker'] LOOP
  IF EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=role_name) THEN
   IF pg_catalog.has_function_privilege(role_name,'kini_private.read_owned_cooking_recipe(text,text)','EXECUTE')
   THEN RAISE EXCEPTION 'owned_cooking_recipe_effective_execute_forbidden:%',role_name; END IF;
  END IF;
 END LOOP;
END $owned_recipe_acl_verify$;
