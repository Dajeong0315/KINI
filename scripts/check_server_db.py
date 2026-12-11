"""Read-only deployment gate. Reports status, never credentials or row data."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.postgres_repository import connect_postgres, database_schema


def pending_optional_migrations(expected, applied):
    """Only stock-capacity persistence has a tested read-only fallback."""
    optional={'018_quantity_details'}
    missing=expected-applied
    if applied-expected or missing-optional:
        raise RuntimeError('migration_version_mismatch')
    return sorted(missing)


def check():
    from app.services.lg_kini_repository import enabled
    if enabled():
        return check_lg_kini()
    if os.getenv('KINI_DB_BACKEND') != 'postgres' or os.getenv('KINI_SEED_DEMO') != '0':
        raise RuntimeError('postgres_required_and_demo_seed_must_be_disabled')
    schema = database_schema()
    if schema == 'public':
        raise RuntimeError('private_schema_required')
    import psycopg
    info = psycopg.conninfo.conninfo_to_dict(os.getenv('KINI_DATABASE_URL', ''))
    if info.get('sslmode') != 'verify-full' or not info.get('sslrootcert'):
        raise RuntimeError('verified_tls_required')
    db = connect_postgres()
    try:
        db.execute('SET TRANSACTION READ ONLY')
        if db.execute('SELECT current_schema()').fetchone()[0] != schema:
            raise RuntimeError('target_schema_missing')
        role = db.execute('SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user').fetchone()
        if role[0] or role[1]:
            raise RuntimeError('restricted_runtime_role_required')
        if db.execute('SELECT has_schema_privilege(current_user, ?, ?)', (schema, 'CREATE')).fetchone()[0]:
            raise RuntimeError('runtime_role_must_not_create_tables')
        if db.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname=? "
            "AND pg_has_role(current_user, tableowner, 'MEMBER'))", (schema,)
        ).fetchone()[0]:
            raise RuntimeError('runtime_role_must_not_own_tables')
        expected = {p.stem for p in (Path(__file__).resolve().parents[1] / 'app/db/migrations').glob('*.sql')}
        applied = {row[0] for row in db.execute('SELECT version FROM schema_migrations')}
        # Earlier local previews recorded these versions before their main integration.
        retired_preview_versions = {
            '009_meal_feedback', '010_member_measurements', '011_member_activity_level',
            '013_profile_nutrition_targets',
        }
        active=applied-retired_preview_versions
        pending=pending_optional_migrations(expected,active)
        capacity_column=db.execute('''SELECT EXISTS (SELECT 1 FROM information_schema.columns
            WHERE table_schema=? AND table_name='inventory_items' AND column_name='quantity_details_json')''',
            (schema,)).fetchone()[0]
        if '018_quantity_details' in active and not capacity_column:
            raise RuntimeError('quantity_storage_schema_mismatch')
        # Verify a representative authenticated data read with this runtime role.
        db.execute('SELECT id FROM households LIMIT 0')
        if os.getenv('KINI_PUBLIC_CATALOG_BACKEND', 'app') == 'supabase':
            # Check actual public read grants with the restricted app role.
            # No DDL/DML and no implicit fallback to the private empty catalog.
            from app.services.supabase_catalog import SupabasePublicCatalog
            catalog = SupabasePublicCatalog()
            if not catalog._pointer(db, 'mfds_nutrition'):
                raise RuntimeError('approved_public_nutrition_release_required')
            catalog.mapping_revision(db)
            for table in ('foods', 'recipes', 'recipe_steps', 'recipe_nutrients'):
                db.execute(f'SELECT * FROM public.{table} LIMIT 0')
        return {'status': 'ok', 'database': 'reachable', 'migrations': len(active),
            'pending_optional_migrations':pending,'capacity_storage_available':bool(capacity_column)}
    finally:
        db.rollback()
        db.close()


def check_lg_kini():
    """Read-only new-contract gate; never run the retired migration gate."""
    import psycopg
    info=psycopg.conninfo.conninfo_to_dict(os.getenv('KINI_DATABASE_URL',''))
    expected='rgmtyjsmojsfqzdzawvu'
    if expected not in info.get('host','') and expected not in info.get('user',''):
        raise RuntimeError('target_project_mismatch')
    if os.getenv('KINI_DB_BACKEND')!='postgres' or os.getenv('KINI_SEED_DEMO')!='0':
        raise RuntimeError('postgres_without_seed_required')
    if info.get('sslmode')!='verify-full' or not info.get('sslrootcert'):
        raise RuntimeError('verified_tls_required')
    with psycopg.connect(os.environ['KINI_DATABASE_URL'],connect_timeout=5,
        options='-c default_transaction_read_only=on -c statement_timeout=15000') as db:
        db.execute('SET TRANSACTION READ ONLY')
        role=db.execute('SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user').fetchone()
        if role[0] or role[1]: raise RuntimeError('restricted_runtime_role_required')
        required={'kini_private':{'accounts','members','inventory_items','inventory_events','recommendations','cooking_sessions','meals','operation_logs','fridges'},
            'public':{'recipes','ingredients','foods','recipe_ingredients','ingredient_conversions'},
            'sources':{'registry','releases','active_data_releases','evidence','source_records'}}
        for schema,tables in required.items():
            if db.execute('SELECT has_schema_privilege(current_user,%s,%s)',(schema,'CREATE')).fetchone()[0]:
                raise RuntimeError('runtime_must_not_create_tables')
            if db.execute("SELECT EXISTS(SELECT 1 FROM pg_tables WHERE schemaname=%s AND pg_has_role(current_user,tableowner,'MEMBER'))",(schema,)).fetchone()[0]:
                raise RuntimeError('runtime_must_not_own_tables')
            for table in tables:
                projection = ('id,login_name,password_hash,household_name,settings,active,auth_version'
                    if (schema,table)==('kini_private','accounts') else '*')
                db.execute(psycopg.sql.SQL('SELECT {} FROM {}.{} LIMIT 0').format(
                    psycopg.sql.SQL(projection),psycopg.sql.Identifier(schema),psycopg.sql.Identifier(table)))
        columns={(s,t,c,typ) for s,t,c,typ in db.execute("SELECT table_schema,table_name,column_name,data_type FROM information_schema.columns WHERE table_schema IN ('kini_private','public','sources')")}
        if os.getenv('KINI_PRIVATE_STORAGE_VERSION') == 'compact_v1' and any(
                ('kini_private', table, 'id', 'text') not in columns for table in ('accounts', 'members', 'meals')):
            raise RuntimeError('schema_contract_mismatch')
        if not any(('kini_private','members','id',kind) in columns for kind in ('text','uuid')):
            raise RuntimeError('schema_contract_mismatch')
        for col in [('kini_private','members','profile','jsonb'),
            ('kini_private','meals','items','jsonb'),('public','ingredients','storage_type','text'),('public','recipes','cooking','jsonb')]:
            if col not in columns: raise RuntimeError('schema_contract_mismatch')
        db.rollback()
    return {'status':'ok','database':'reachable','contract':'lg_kini_v2','schema_changes':False}


if __name__ == '__main__':
    try:
        result = check()
    except Exception:
        # Driver messages can include endpoint/user details; keep diagnostics private.
        print(json.dumps({'status': 'unavailable', 'database': 'not_ready'}))
        raise SystemExit(1)
    print(json.dumps(result))
