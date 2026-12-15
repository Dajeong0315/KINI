"""Offline safety properties of catalog conversion backfills (synthetic inputs)."""
import csv
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.catalog.build_ingredient_conversions import BATCH, FDA_PORTIONS, PORTIONS, build, sql


class ConversionPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive = Path(self.temp.name) / 'sr.zip'
        names = sorted({r[0] for r in PORTIONS} | {r[0] for r in FDA_PORTIONS} | {'물', '생수'})
        self.snapshot = {'ingredients': [dict(id=n, name=n, details={'기본단위': 'g'}) for n in names],
                         'conversions': [], 'usage': []}
        self.snapshot['ingredients'].extend([
            dict(id='pack', name='우유', details={'기본단위': '개'}),
            dict(id='cooked', name='고구마, 찐것', details={'기본단위': 'g'}),
            dict(id='water', name='not-a-match', details={'기본단위': 'g'})])
        self.snapshot['conversions'] = [dict(ingredient_id='ingredient:kini:3558e19de4634b6415e56a7661abf709',
            rule_no=1, unit_name='ml', basis_quantity=1, grams=1, is_default=True,
            is_estimated=True, source_payload={'추정': True})]
        foods, portions = [], []
        for n, pid, unit in PORTIONS:
            if any(p['id'] == pid for p in portions):
                continue
            foods.append(dict(fdc_id=pid, description='synthetic raw food'))
            portions.append(dict(id=pid, fdc_id=pid, amount='1', gram_weight='12',
                                 modifier='piece' if unit else 'tbsp'))
        with zipfile.ZipFile(self.archive, 'w') as z:
            for filename, rows in [('food', foods), ('food_portion', portions)]:
                out = io.StringIO()
                writer = csv.DictWriter(out, fieldnames=rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)
                z.writestr('sr/' + filename + '.csv', out.getvalue())

    def test_ambiguous_package_and_cooked_variant_receive_no_rule(self):
        result = build(self.snapshot, self.archive)
        self.assertFalse(any(r['ingredient_id'] in {'pack', 'cooked'} for r in result['additions']))
        self.assertEqual(next(r for r in result['audit'] if r['ingredient_id'] == 'pack')['status'],
                         'needs_package_or_density_or_size')

    def test_existing_rule_is_preserved_and_numbering_continues(self):
        self.snapshot['conversions'].append(dict(ingredient_id='마늘', rule_no=9, unit_name='쪽',
            basis_quantity=1, grams=7, source_payload={'original': True}))
        result = build(self.snapshot, self.archive)
        self.assertFalse(any(r['ingredient_id'] == '마늘' and r['unit_name'] == '쪽' for r in result['additions']))
        self.assertEqual(self.snapshot['conversions'][-1]['grams'], 7)

    def test_spoons_preserve_ratio_and_never_assume_cup_or_package_size(self):
        result = build(self.snapshot, self.archive)
        honey = {r['unit_name']: r for r in result['additions'] if r['ingredient_id'] == '꿀'}
        self.assertAlmostEqual(honey['큰술']['grams'], 3 * honey['작은술']['grams'])
        self.assertEqual(honey['ml']['basis_quantity'], 15)
        self.assertFalse({'컵', '병', '팩', '판', '모'} & {r['unit_name'] for r in result['additions']})
        self.assertTrue(all(r['is_estimated'] and r['source_payload']['requires_confirmation'] for r in result['additions']))

    def test_duplicate_name_stops_plan_and_sql_has_concurrency_guard(self):
        result = build(self.snapshot, self.archive)
        self.assertIn('Catalog changed after snapshot', sql(result))
        self.assertIn('FOR UPDATE', sql(result))
        self.assertIn('Incomplete conversion batch', sql(result))
        self.snapshot['ingredients'].append(dict(id='duplicate', name='마늘', details={'기본단위': 'g'}))
        with self.assertRaises(ValueError):
            build(self.snapshot, self.archive)


if __name__ == '__main__':
    unittest.main()
