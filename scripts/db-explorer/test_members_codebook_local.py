"""Verify the codebook migration preserves data and serves read-only choices."""
import json
import sqlite3
from itertools import zip_longest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from apply_accounts_local import OUT, sha


def main():
    root = Path(__file__).resolve().parents[2]
    books = {name: json.loads((root / 'app/config/codebooks' / (name + '.json')).read_text(encoding='utf-8')) for name in ['accounts', 'members']}
    for book in books.values():
        for field in book['fields'].values():
            if 'options' in field:
                values = [o.get('code', o.get('value')) for o in field['options']]
                assert len(values) == len(set(map(str, values)))
                default = field.get('default')
                if default is not None:
                    assert all(v in values for v in default) if isinstance(default, list) else default in values
    report = json.loads((OUT / 'members-codebook-local-changes.json').read_text(encoding='utf-8'))
    original_hash = sha(OUT / 'snapshot.sqlite3')
    local_hash = sha(OUT / 'snapshot.accounts-local.sqlite3')
    assert original_hash == report['source_sha256']
    archive = json.loads(Path(report['archive']).read_text(encoding='utf-8'))
    with sqlite3.connect((Path(report['backup']) / 'snapshot.accounts-local.sqlite3').as_uri() + '?mode=ro', uri=True) as before, sqlite3.connect((OUT / 'snapshot.accounts-local.sqlite3').as_uri() + '?mode=ro', uri=True) as after:
        rid, raw = after.execute("SELECT id,metadata FROM relations WHERE schema_name='kini_private' AND table_name='members'").fetchone()
        assert len(json.loads(raw)['columns']) == 15
        old = {i: json.loads(b) for i, b in before.execute('SELECT ordinal,body FROM records WHERE relation_id=?', (rid,))}
        archived = {r['member_id']: r['previous_preferences'] for r in archive['records']}
        fields = books['members']['fields']
        goals = {o['code'] for o in fields['diet_goal']['options']}
        conditions = {o['code']: o['label'] for o in fields['health_conditions[].condition_code']['options']}
        pending = []
        for i, body in after.execute('SELECT ordinal,body FROM records WHERE relation_id=?', (rid,)):
            row = json.loads(body)
            assert archived[row['id']] == old[i]['preferences']
            immutable_keys = ['profile', 'consents', 'id', 'account_id', 'name', 'age', 'created_at']
            if row['account_id'] == 'H000002':
                immutable_keys += ['allergy_status', 'allergies']
            for key in immutable_keys:
                assert row[key] == old[i][key]
            assert row['diet_goal'] is None or row['diet_goal'] in goals
            if row['diet_goal'] is None:
                pending.append(row['id'])
            assert row['health_status'] in {'unknown', 'none', 'declared'}
            if row['health_conditions']:
                assert row['health_status'] == 'declared'
            else:
                assert row['health_status'] in {'unknown', 'none'}
            for c in row['health_conditions']:
                assert c['condition_name'] == conditions[c['condition_code']]
                assert set(c) == {'condition_code', 'condition_name', 'other_text'}
            p = row['preferences']
            assert set(p) == set(books['members']['defaults']['preferences'])
            assert p['spiciness'] in {None, 'mild', 'medium', 'hot'}
            assert p['saltiness'] in {None, 'light', 'normal', 'salty'}
            assert p['sweetness'] in {None, 'low', 'normal', 'sweet'}
            assert isinstance(p['meal_styles'], list)
            allowed_styles = {o['code'] for o in fields['preferences.meal_styles']['options']}
            assert set(p['meal_styles']) <= allowed_styles
            for kind, key in [('like', 'likes'), ('dislike', 'dislikes')]:
                expected = list(dict.fromkeys(x['value'] for x in old[i]['preferences'].get('food', []) if x.get('kind') == kind))
                assert p['food_preferences'][key] == expected
            targets = row['nutrition_targets']
            assert isinstance(targets, dict)
            allowed_nutrients = {o['code'] for o in fields['nutrition_targets']['allowed_nutrients']}
            assert set(targets) <= allowed_nutrients
            for nutrient, target in targets.items():
                assert set(target) == {'amount', 'unit', 'source'}
                assert isinstance(target['amount'], (int, float)) and target['amount'] >= 0
                assert isinstance(target['source'], str) and target['source']
            if row['account_id'] == 'H000002':
                assert targets == old[i]['nutrition_targets']
        assert sorted(pending) == sorted(r['member_id'] for r in report['pending_goals'])
        assert before.execute('SELECT count(*) FROM records').fetchone() == after.execute('SELECT count(*) FROM records').fetchone()
        q = 'SELECT relation_id,ordinal,body FROM records WHERE relation_id<>? ORDER BY relation_id,ordinal'
        assert all(a == b for a, b in zip_longest(before.execute(q, (rid,)), after.execute(q, (rid,))))
    base = 'http://127.0.0.1:8880'
    with urlopen(base + '/api/catalog') as response:
        catalog = json.load(response)
    for name, book in books.items():
        t = next(t for t in catalog['tables'] if t['schema'] == 'kini_private' and t['name'] == name)
        with urlopen(base + '/api/table?id=' + str(t['id'])) as response:
            payload = json.load(response)
        assert payload['metadata']['codebook'] == book
        with urlopen(base + '/api/table?id=' + str(t['id']) + '&source=original') as response:
            assert 'codebook' not in json.load(response)['metadata']
    for method in ['POST', 'PUT', 'PATCH', 'DELETE']:
        try:
            urlopen(Request(base + '/api/table', method=method))
            raise AssertionError(method)
        except HTTPError as e:
            assert e.code == 405
    assert original_hash == sha(OUT / 'snapshot.sqlite3')
    assert local_hash == sha(OUT / 'snapshot.accounts-local.sqlite3')
    print(json.dumps({'result': 'passed', 'members': 8, 'member_columns': 15, 'pending_goal_reselection': len(pending), 'original_preserved': True, 'other_rows_preserved': True, 'codebook_api': True, 'read_only': True}))


if __name__ == '__main__':
    main()
