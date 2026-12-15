"""Read-only retention credential/ACL gate. Never prints DSNs or business rows.

This checks technical prerequisites and dynamic discovery, not monitoring ownership,
backup policy or approval to enable conversation storage.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

TABLES = ('conversation_sessions', 'conversation_turns', 'conversation_messages')
ROLE = 'kini_voice_retention'
DISCOVERY_SIGNATURE = 'kini_private.voice_retention_accounts()'
DISCOVERY_BODY = ('SELECT DISTINCT account_id::text\n'
                  'FROM kini_private.conversation_sessions\nORDER BY 1')


def inspect_discovery(db):
    """Return only the exact reviewed OID; an overload/name match is insufficient."""
    row = db.execute(
        "SELECT p.oid,p.prosrc,p.prosecdef,p.proretset,p.pronargs,"
        "p.prorettype='text'::regtype,l.lanname,p.provolatile,p.proconfig,"
        "o.rolname,o.rolbypassrls,p.proleakproof,p.proisstrict,p.proparallel "
        "FROM pg_proc p JOIN pg_roles o ON o.oid=p.proowner "
        "JOIN pg_language l ON l.oid=p.prolang JOIN pg_namespace n ON n.oid=p.pronamespace "
        "WHERE n.nspname='kini_private' AND p.proname='voice_retention_accounts' AND p.pronargs=0").fetchone()
    if not row:
        return None, False
    row = tuple(row[i] for i in range(14))
    oid = row[0]
    definition_ok = (row[1].strip() == DISCOVERY_BODY and row[2:9] ==
                     (True, True, 0, True, 'sql', 's', ['search_path=pg_catalog, kini_private'])
                     and row[9:] == ('postgres', True, False, False, 'u'))
    acl = db.execute(
        "SELECT r.rolname,a.privilege_type,a.is_grantable FROM pg_proc p "
        "CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a "
        "LEFT JOIN pg_roles r ON r.oid=a.grantee WHERE p.oid=%s", (oid,)).fetchall()
    acl_ok = ({(a[0], a[1]) for a in acl} ==
              {('postgres', 'EXECUTE'), (ROLE, 'EXECUTE')} and
              all(not a[2] for a in acl if a[0] != 'postgres'))
    return oid, definition_ok and acl_ok


def normalized(expression):
    """Accept the reference predicate and the DBA's SELECT-initplan equivalent."""
    value = (expression or '').lower().replace('::text', '').replace('::uuid', '')
    value = re.sub(r'\bselect\b', '', value)
    value = re.sub(r'\bas\s+"?nullif"?', '', value)
    return re.sub(r'[\s()]', '', value)


def inspect(db, *, mode='retention'):
    checks = {}
    with db.transaction():
        db.execute('SET TRANSACTION READ ONLY')
        checks['read_only'] = db.execute('SHOW transaction_read_only').fetchone()[0] == 'on'
        identity = db.execute('SELECT current_user, session_user').fetchone()
        principal = identity[0]
        checks['direct_login'] = principal == identity[1]
        role = db.execute('SELECT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls '
                          'AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolreplication '
                          'FROM pg_roles WHERE rolname=current_user').fetchone()
        checks['restricted_login'] = bool(role and role[0])
        retention = db.execute('SELECT NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls '
                               'AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolreplication '
                               'FROM pg_roles WHERE rolname=%s', (ROLE,)).fetchone()
        checks['restricted_retention_role'] = bool(retention and retention[0])
        if not retention:
            return {'status': 'blocked', 'mode': mode, 'checks': checks}
        checks['app_not_retention_member'] = not db.execute(
            "SELECT pg_has_role('kini_app',%s,'MEMBER')", (ROLE,)).fetchone()[0]
        if mode == 'retention':
            discovery_oid, discovery_ok = inspect_discovery(db)
            checks['dynamic_discovery_contract'] = discovery_ok
            checks['dedicated_member'] = db.execute(
                "SELECT pg_has_role(current_user,%s,'MEMBER')", (ROLE,)).fetchone()[0]
            # Managed PostgreSQL may retain multiple grants to its DBA (including
            # CREATEROLE's automatic ADMIN-only grant). Exempt only the already
            # verified discovery-function owner with real BYPASSRLS, never a name
            # alone. This does not grant/alter any membership or worker privilege.
            manager = db.execute(
                "SELECT r.oid FROM pg_roles r JOIN pg_proc p ON p.proowner=r.oid "
                "WHERE p.oid=%s::oid AND r.rolname='postgres' AND r.rolbypassrls",
                (discovery_oid if discovery_ok else None,)).fetchone()
            manager_oid = manager[0] if manager else None
            principal_oid = db.execute(
                "SELECT oid FROM pg_roles WHERE rolname=current_user").fetchone()[0]
            memberships = db.execute(
                "SELECT member,set_option,inherit_option,admin_option FROM pg_auth_members "
                "WHERE roleid=(SELECT oid FROM pg_roles WHERE rolname=%s)", (ROLE,)).fetchall()
            executors = [tuple(m[i] for i in range(4)) for m in memberships if m[0] != manager_oid]
            checks['exclusive_retention_membership'] = executors == [(principal_oid, True, False, False)]
            parents = db.execute(
                "SELECT member FROM pg_auth_members WHERE roleid=%s", (principal_oid,)).fetchall()
            checks['worker_not_granted_to_other_roles'] = all(m[0] == manager_oid for m in parents)
            checks['no_extra_memberships'] = not db.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname NOT IN (current_user,%s) "
                "AND pg_has_role(current_user,oid,'MEMBER'))", (ROLE,)).fetchone()[0]
            checks['no_owned_relations'] = not db.execute(
                'SELECT EXISTS(SELECT 1 FROM pg_class WHERE relowner IN '
                '(SELECT oid FROM pg_roles WHERE rolname IN (current_user,%s)))', (ROLE,)).fetchone()[0]
            checks['no_schema_create'] = not db.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_namespace n CROSS JOIN "
                "(SELECT oid FROM pg_roles WHERE rolname IN (current_user,%s)) r "
                "WHERE n.nspname !~ '^pg_temp_' AND has_schema_privilege(r.oid,n.oid,'CREATE'))",
                (ROLE,)).fetchone()[0]
            checks['no_database_create'] = db.execute(
                "SELECT NOT has_database_privilege(current_user,current_database(),'CREATE') "
                "AND NOT has_database_privilege(%s,current_database(),'CREATE')", (ROLE,)).fetchone()[0]
            # Column grants also matter: a table-level ACL check alone misses them.
            checks['no_business_access'] = not db.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "CROSS JOIN (SELECT oid FROM pg_roles WHERE rolname IN (current_user,%s)) r "
                "WHERE n.nspname IN ('kini_private','sources') AND c.relkind IN ('r','p','v','m','f') "
                "AND NOT (n.nspname='kini_private' AND c.relname=ANY(%s)) AND "
                "(has_table_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
                "OR has_any_column_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))",
                (ROLE, list(TABLES))).fetchone()[0]
            checks['no_business_functions'] = not db.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                "CROSS JOIN (SELECT oid FROM pg_roles WHERE rolname IN (current_user,%s)) r "
                "WHERE n.nspname IN ('kini_private','sources') "
                "AND NOT (n.nspname='kini_private' AND p.proname IN "
                "('guard_voice_record','voice_condition_keys_valid')) "
                "AND p.oid IS DISTINCT FROM %s::oid AND has_function_privilege(r.oid,p.oid,'EXECUTE'))",
                (ROLE, discovery_oid if discovery_ok else None)).fetchone()[0]
        else:
            checks['app_member'] = db.execute("SELECT pg_has_role(current_user,'kini_app','MEMBER')").fetchone()[0]
            checks['login_not_retention_member'] = not db.execute(
                "SELECT pg_has_role(current_user,%s,'MEMBER')", (ROLE,)).fetchone()[0]
        scope = normalized("account_id = nullif(current_setting('kini.account_id',true),'')::uuid")
        for table in TABLES:
            row = db.execute('SELECT c.oid,c.relrowsecurity,c.relforcerowsecurity '
                             'FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace '
                             "WHERE n.nspname='kini_private' AND c.relname=%s AND c.relkind='r'", (table,)).fetchone()
            checks[table + '_rls'] = bool(row and row[1] and row[2])
            if not row:
                continue
            policies = db.execute('SELECT policyname,cmd,roles,qual,with_check FROM pg_policies '
                                  "WHERE schemaname='kini_private' AND tablename=%s", (table,)).fetchall()
            expected = {
                'voice_account_read': ('SELECT', ['kini_app'], scope +
                    (normalized('AND expires_at > statement_timestamp()') if table != 'conversation_sessions' else ''), ''),
                'voice_account_insert': ('INSERT', ['kini_app'], '', scope),
                'voice_account_update': ('UPDATE', ['kini_app'], scope, scope),
                'voice_account_delete': ('DELETE', ['kini_app'], scope, ''),
                'voice_retention_scope': ('ALL', [ROLE], scope, scope),
            }
            checks[table + '_policies'] = len(policies) == len(expected) and all(
                expected.get(p[0]) == (p[1], list(p[2]), normalized(p[3]), normalized(p[4])) for p in policies)
            checks[table + '_guard'] = db.execute(
                "SELECT count(*)=1 FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE t.tgrelid=%s "
                "AND t.tgname='voice_record_guard' AND t.tgenabled IN ('O','A') "
                "AND n.nspname='kini_private' AND p.proname='guard_voice_record' "
                "AND p.pronargs=0 AND NOT p.prosecdef",
                (row[0],)).fetchone()[0]
            checks[table + '_retention_acl'] = db.execute(
                "SELECT has_table_privilege(%s,%s,'SELECT') AND has_table_privilege(%s,%s,'DELETE') "
                "AND NOT has_table_privilege(%s,%s,'INSERT,UPDATE,TRUNCATE,REFERENCES,TRIGGER') "
                "AND NOT has_any_column_privilege(%s,%s,'INSERT,UPDATE,REFERENCES')",
                (ROLE, row[0]) * 4).fetchone()[0]
        return {'status': 'ready' if all(checks.values()) else 'blocked', 'mode': mode, 'checks': checks}


def check_environment():
    env = {'KINI_DB_CONTRACT': 'lg_kini_v2', 'KINI_DB_BACKEND': 'postgres',
           'KINI_DB_SCHEMA': 'kini_private', 'KINI_SEED_DEMO': '0'}
    if any(os.getenv(k) != v for k, v in env.items()) or not os.getenv('KINI_DATABASE_URL'):
        raise ValueError('retention_environment_invalid')


def check_connection(db, *, mode='retention'):
    # inspect() is also used by isolated tests; this entry point enforces TLS.
    if db.info.get_parameters().get('sslmode') != 'verify-full':
        raise ValueError('retention_tls_required')
    result = inspect(db, mode=mode)
    if result['status'] != 'ready':
        raise ValueError('retention_prerequisites_missing')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('app', 'retention'), default='retention')
    args = parser.parse_args(argv)
    try:
        import psycopg
        check_environment()
        with psycopg.connect(os.environ['KINI_DATABASE_URL'], connect_timeout=8,
                options='-c default_transaction_read_only=on -c statement_timeout=10000') as db:
            if db.info.get_parameters().get('sslmode') != 'verify-full':
                raise ValueError()
            result = inspect(db, mode=args.mode)
        print(json.dumps(result))
        return 0 if result['status'] == 'ready' else 1
    except Exception:
        print(json.dumps({'status': 'blocked', 'code': 'retention_preflight_failed'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
