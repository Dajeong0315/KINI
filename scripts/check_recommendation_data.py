"""Read-only recommendation data readiness; emits counts, never household data."""
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check(db, *, cloud=False):
    recipes = [dict(r) for r in db.execute('SELECT id,servings,cook_time_minutes FROM recipes')]
    complete = sum(bool(r['servings'] and r['servings'] > 0 and r['cook_time_minutes'] and r['cook_time_minutes'] > 0) for r in recipes)
    unlinked = db.execute('''SELECT COUNT(*) FROM recipe_ingredients ri LEFT JOIN ingredients i
        ON i.id=ri.ingredient_id WHERE i.id IS NULL OR ri.quantity_g IS NULL OR ri.quantity_g<=0''').fetchone()[0]
    unreviewed = db.execute("SELECT COUNT(*) FROM ingredients WHERE source_type IN ('unknown','demo') OR active=FALSE").fetchone()[0]
    result = {'internal_recipes': len(recipes), 'internal_metadata_complete': complete,
        'invalid_recipe_ingredient_rows': unlinked, 'unreviewed_or_inactive_ingredients': unreviewed,
        'status': 'review_required', 'note': 'Counts do not establish allergen clearance or verified candidate eligibility.'}
    if cloud:
        row = db.execute('''SELECT COUNT(*) total,
            COUNT(servings) with_servings,COUNT(cook_time_minutes) with_time FROM public.catalog_recipes''').fetchone()
        result['public_recipes'] = dict(row)
        result['structured_ingredients_select'] = db.execute(
            "SELECT has_table_privilege(current_user,'public.catalog_recipe_ingredients','SELECT')").fetchone()[0]
        result['reviewed_public_food_links'] = db.execute("SELECT COUNT(*) FROM public_catalog_ingredient_links WHERE trim(reviewed_at)<>'' AND trim(review_evidence)<>''").fetchone()[0]
    from app.services.substitutions import reviewed_pairs
    result['reviewed_substitution_pairs'] = len(reviewed_pairs())
    return result


if __name__ == '__main__':
    try:
        from app.services.recommendation_repository import connect, DATA
        if os.getenv('KINI_DB_BACKEND', 'sqlite').lower() == 'postgres':
            db = connect()
        else:
            path = Path(os.getenv('KINI_DB_PATH') or DATA / 'kini.sqlite3').resolve()
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
            db.row_factory = sqlite3.Row
        try:
            if getattr(db, 'is_postgres', False):
                db.execute('SET TRANSACTION READ ONLY')
            else:
                db.execute('PRAGMA query_only=ON')
            result = check(db, cloud=getattr(db, 'is_postgres', False))
        finally:
            db.rollback()
            db.close()
        print(json.dumps(result))
    except Exception:
        print(json.dumps({'status': 'audit_unavailable'}))
        raise SystemExit(1)
