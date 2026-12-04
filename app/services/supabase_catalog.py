"""Read the existing public catalog without copying it into the app schema.

Uses the caller's restricted database connection. Every catalog SQL statement
is SELECT, schema-qualified and parameterized; private links stay private.
"""
from decimal import Decimal
import hashlib
import json

from .public_catalog import PublicCatalog, PublicRecordMissing, NUTRIENTS, _recipe_image_url, _validate


def _number(value):
    return float(value) if isinstance(value, Decimal) else value


class SupabasePublicCatalog(PublicCatalog):
    _recipe_table = 'public.recipes'

    def adjustment_ingredient_rows(self, db, release_id, recipe_id):
        """Public culinary facts only; food_id is NOT a nutrition catalog link.

        Keep unreviewed identities/weights pending until a reviewed, release-bound
        food link and conversion evidence contract is available.
        """
        pointer = self._pointer(db, 'mfds_recipe')
        if not pointer or str(pointer['release_id']) != str(release_id):
            raise PublicRecordMissing()
        return [dict(r) for r in db.execute('''SELECT ingredient_name, mapping_status,
            quantity_g, conversion_method, conversion_confidence
            FROM public.recipe_ingredients WHERE release_id=? AND recipe_id=?
            ORDER BY line_no''', (release_id, recipe_id))]

    def recommendation_rows(self, db):
        """Two bounded-release reads; never one nutrition query per menu."""
        pointer = self._pointer(db, 'mfds_recipe')
        if not pointer:
            return None, []
        release = pointer['release_id']
        rows = [dict(r) for r in db.execute('''SELECT r.* FROM public.recipes r
            WHERE r.release_id=? AND EXISTS (SELECT 1 FROM public.recipe_steps s
                WHERE s.release_id=r.release_id AND s.recipe_id=r.external_id)
            ORDER BY r.external_id''', (release,))]
        nutrients = {}
        for r in db.execute('''SELECT recipe_id,nutrient,amount,basis_amount,basis_unit
            FROM public.recipe_nutrients WHERE release_id=?''', (release,)):
            nutrients.setdefault(r['recipe_id'], {})[r['nutrient']] = {
                k: _number(r[k]) for k in ('amount', 'basis_amount', 'basis_unit')}
        for row in rows:
            row['nutrition'] = nutrients.get(row['external_id'], {})
        return [str(release), pointer['cache_version'], 'approved', 'published'], rows

    def food_matches(self, db, term):
        """Search leads, not an automatic identity mapping or allergy approval."""
        if not isinstance(term, str) or not 1 <= len(term) <= 80:
            raise ValueError('공개 식품 검색어를 확인해 주세요.')
        pointer = self._pointer(db, 'mfds_nutrition')
        if not pointer: return []
        contains = 'POSITION(lower(?) IN lower(name))' if getattr(db, 'is_postgres', False) else 'instr(lower(name),lower(?))'
        rows = db.execute(f'''SELECT external_id,name,basis_amount,basis_unit,
            energy_kcal,protein_g,carbohydrate_g,fat_g,sodium_mg,sugar_g
            FROM public.foods WHERE release_id=? AND {contains}>0
            ORDER BY CASE WHEN name=? THEN 0 ELSE 1 END,name,external_id LIMIT 5''',
            (pointer['release_id'], term, term))
        return [{'food_id': r['external_id'], 'release_id': str(pointer['release_id']),
            'name': r['name'], 'basis_amount': _number(r['basis_amount']), 'basis_unit': r['basis_unit'],
            'nutrients': {n: _number(r[n]) for n in NUTRIENTS},
            'identity_confirmed': False} for r in rows]

    def context(self, db, source='mfds_nutrition'):
        row = db.execute('''SELECT a.release_id,a.cache_version,s.rights_status,r.status
            FROM public.active_data_releases a
            JOIN public.data_sources s ON s.code=a.source_code
            JOIN public.data_releases r ON r.id=a.release_id AND r.source_code=a.source_code
            WHERE a.source_code=?''', (source,)).fetchone()
        return [str(row['release_id']), row['cache_version'], row['rights_status'], row['status']] if row else None

    def _pointer(self, db, source):
        context = self.context(db, source)
        if not context or context[2:] != ['approved', 'published']:
            return None
        return {'release_id': context[0], 'cache_version': context[1]}

    def ingredient_link(self, db, ingredient_id):
        # Separate physical links are necessary: existing app catalog links have
        # FKs to the private catalog, which must not be populated with copies.
        return db.execute('''SELECT release_id,food_id,expected_name
            FROM public_catalog_ingredient_links
            WHERE ingredient_id=? AND trim(reviewed_at)<>'' AND trim(review_evidence)<>'' ''', (ingredient_id,)).fetchone()

    def mapping_revision(self, db):
        rows = db.execute('''SELECT ingredient_id,release_id,food_id,expected_name,reviewed_at,review_evidence
            FROM public_catalog_ingredient_links ORDER BY ingredient_id''').fetchall()
        return hashlib.sha256(json.dumps([dict(r) for r in rows], sort_keys=True,
                                        ensure_ascii=False).encode()).hexdigest()

    def _recipe_rows(self, db, release_id, limit, offset):
        # The app's public role can read projected recipe data.
        return db.execute("""SELECT r.*, NULL AS payload_json FROM public.recipes AS r
            WHERE release_id=? ORDER BY external_id LIMIT ? OFFSET ?""",
                          (release_id, limit, offset)).fetchall()

    def recipe_images(self, db, release_id, external_ids):
        if not external_ids:
            return {}
        placeholders = ','.join('?' for _ in external_ids)
        rows = db.execute(f'''SELECT * FROM public.recipes
            WHERE release_id=? AND external_id IN ({placeholders})''', (release_id, *external_ids))
        return {row['external_id']: _recipe_image_url(dict(row).get('image_url')) for row in rows}

    def _load(self, db, source, release, version, kind, external_id):
        table = 'foods' if kind == 'food' else 'recipes'
        row = db.execute(f'SELECT * FROM public.{table} WHERE release_id=? AND external_id=?',
                         (release, external_id)).fetchone()
        if not row:
            raise PublicRecordMissing()
        result = dict(kind=kind, source=source, release_id=release, cache_version=version,
                      external_id=external_id, name=row['name'])
        if kind == 'food':
            # Compact public schema stores core nutrients on the food itself.
            # NULL is missing, never zero. The provider requires all five core values.
            result.update(basis_amount=_number(row['basis_amount']), basis_unit=row['basis_unit'],
                          nutrients={key: _number(row[key]) for key in NUTRIENTS if row[key] is not None})
            if dict(row).get('fiber_g') is not None:
                result['nutrients']['fiber_g'] = _number(row['fiber_g'])
        else:
            result.update(servings=_number(row['servings']), cook_time_minutes=row['cook_time_minutes'],
                          ingredients_text=row['ingredients_text'],
                          steps=[r[0] for r in db.execute('''SELECT instruction FROM public.recipe_steps
                              WHERE release_id=? AND recipe_id=? ORDER BY step_no''', (release, external_id))],
                          nutrition={r['nutrient']: {'amount': _number(r['amount']),
                              'basis_amount': _number(r['basis_amount']), 'basis_unit': r['basis_unit']}
                              for r in db.execute('''SELECT nutrient,amount,basis_amount,basis_unit
                                  FROM public.recipe_nutrients WHERE release_id=? AND recipe_id=?''',
                                  (release, external_id))})
            estimate = dict(row).get('estimated_cook_time_minutes')
            if row['cook_time_minutes'] is None and type(estimate) is int and estimate > 0:
                result['estimated_cook_time_minutes'] = estimate
            if (image := _recipe_image_url(dict(row).get('image_url'))):
                result['image_url'] = image
        return _validate(result)
