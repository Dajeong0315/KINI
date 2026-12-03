"""Rename regression on an explicitly empty, disposable PostgreSQL database."""
import os
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(
    not os.getenv('KINI_RENAME_TEST_URL'), reason='empty disposable DB required',
)


@pytest.mark.parametrize('operational_gate', [False, True])
def test_rename_preserves_catalog_and_capacity_guarded_writes(operational_gate):
    import psycopg

    sql = (Path(__file__).parents[1] / 'app/db/supabase_rename_food_tables.sql').read_text()
    # Keep the production script inside this test's rollback-only transaction.
    sql = '\n'.join(line for line in sql.splitlines() if line not in {'BEGIN;', 'COMMIT;'})
    names = ('food_nutrients', 'foods', 'import_quarantine', 'recipe_ingredients',
             'recipe_nutrients', 'recipe_steps', 'recipes', 'storage_policy')
    with psycopg.connect(os.environ['KINI_RENAME_TEST_URL']) as db:
        try:
            for name in names:
                db.execute(f'CREATE TABLE public.catalog_{name}(id integer PRIMARY KEY)')
                db.execute(f'INSERT INTO public.catalog_{name} VALUES (42)')
            db.execute('CREATE VIEW public.catalog_food_nutrients_resolved AS SELECT * FROM public.catalog_food_nutrients')
            db.execute('''CREATE FUNCTION public.assert_catalog_capacity(bigint) RETURNS bigint
                LANGUAGE sql AS 'SELECT count(*) FROM public.catalog_foods';
                CREATE FUNCTION public.catalog_capacity_status() RETURNS bigint
                LANGUAGE plpgsql AS $$ BEGIN RETURN (SELECT count(*) FROM public.catalog_storage_policy); END $$;''')
            if operational_gate:
                db.execute('''CREATE FUNCTION public.assert_operational_capacity(bigint) RETURNS bigint
                    LANGUAGE plpgsql AS $$ DECLARE policy public.catalog_storage_policy%ROWTYPE;
                    BEGIN SELECT * INTO STRICT policy FROM public.catalog_storage_policy; RETURN policy.id; END $$;
                    CREATE TABLE public.synthetic_write(id integer);
                    CREATE FUNCTION public.synthetic_write_guard() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN PERFORM public.assert_operational_capacity(0); RETURN NEW; END $$;
                    CREATE TRIGGER capacity BEFORE INSERT ON public.synthetic_write
                        FOR EACH ROW EXECUTE FUNCTION public.synthetic_write_guard();''')
            before = {name: db.execute('SELECT %s::regclass::oid', ('public.catalog_' + name,)).fetchone()[0]
                      for name in names}
            db.execute(sql)
            for name in names:
                assert db.execute('SELECT %s::regclass::oid', ('public.' + name,)).fetchone()[0] == before[name]
                assert db.execute(f'SELECT id FROM public.{name}').fetchall() == [(42,)]
                assert db.execute('SELECT to_regclass(%s)', ('public.catalog_' + name,)).fetchone()[0] is None
            assert db.execute('SELECT public.assert_catalog_capacity(0),public.catalog_capacity_status()').fetchone() == (1, 1)
            if operational_gate:
                db.execute('INSERT INTO public.synthetic_write VALUES (1)')
                assert db.execute('SELECT id FROM public.synthetic_write').fetchall() == [(1,)]
        finally:
            db.rollback()
