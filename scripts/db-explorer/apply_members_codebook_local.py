"""Apply reviewed codebooks to an existing local logical snapshot, never Supabase."""
import copy
import datetime
import json
import shutil
import sqlite3
from pathlib import Path

from apply_accounts_local import OUT, encode, sha

ROOT = Path(__file__).resolve().parents[2]


def main():
    books = {name: json.loads((ROOT / 'app/config/codebooks' / (name + '.json')).read_text(encoding='utf-8')) for name in ['accounts', 'members']}
    defaults = books['members']['defaults']
    goals = {o['code'] for o in books['members']['fields']['diet_goal']['options']}
    labels = {o['code']: o['label'] for o in books['members']['fields']['health_conditions[].condition_code']['options']}
    # Exact, reviewed labels only. No inference from free-text symptoms.
    conditions = {v: k for k, v in labels.items() if k != 'other'}
    conditions['당뇨'] = 'diabetes'
    target = OUT / 'snapshot.accounts-local.sqlite3'
    source_hash = sha(OUT / 'snapshot.sqlite3')
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = OUT / 'backups' / ('before-members-codebook-' + stamp)
    backup.mkdir(parents=True)
    with sqlite3.connect(target.as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(backup / target.name) as dst:
        src.backup(dst)
    archive_path = OUT / ('members-input-migration-archive-' + stamp + '.json')
    pending = []
    with sqlite3.connect(target) as db:
        assert json.loads(db.execute("SELECT value FROM snapshot WHERE key='project_ref'").fetchone()[0]) == 'rgmtyjsmojsfqzdzawvu'
        rid, raw = db.execute("SELECT id,metadata FROM relations WHERE schema_name='kini_private' AND table_name='members'").fetchone()
        meta = json.loads(raw)
        assert not any(c['name'] == 'diet_goal' for c in meta['columns']), 'Already migrated; refusing to overwrite later edits.'
        originals = [(i, json.loads(b)) for i, b in db.execute('SELECT ordinal,body FROM records WHERE relation_id=? ORDER BY ordinal', (rid,))]
        # Preserve source input before removing its repeated runtime representation.
        archive = {'at': now, 'project_ref': 'rgmtyjsmojsfqzdzawvu', 'backup': str(backup), 'records': [
            {'member_id': r['id'], 'account_id': r['account_id'], 'previous_preferences': r['preferences']} for _, r in originals]}
        archive_path.write_text(json.dumps(archive, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        assert len(json.loads(archive_path.read_text(encoding='utf-8'))['records']) == len(originals)
        for ordinal, original in originals:
            row = copy.deepcopy(original)
            old = row['preferences']
            assert not old.get('health_constraints'), 'Nonempty explicit restrictions require a separate reviewed destination.'
            prefs = copy.deepcopy(defaults['preferences'])
            disease = []
            for entry in old.get('food', []):
                kind, value = entry.get('kind'), entry.get('value')
                if kind in ['like', 'dislike']:
                    key = 'likes' if kind == 'like' else 'dislikes'
                    if value not in prefs['food_preferences'][key]:
                        prefs['food_preferences'][key].append(value)
                elif kind == 'health_condition':
                    code = conditions.get(value)
                    item = {'condition_code': code or 'other', 'condition_name': labels[code] if code else '기타', 'other_text': None if code else value}
                    if item not in disease:
                        disease.append(item)
            goal_input = old.get('health_goal_input', {})
            candidates = goal_input.get('normalized_goal_codes')
            if not candidates:
                candidates = [x['value'] for x in old.get('food', []) if x.get('kind') == 'strategy']
            candidates = list(dict.fromkeys(books['members']['fields']['diet_goal']['legacy_aliases'].get(x, x) for x in (candidates or [])))
            # A single supported explicit selection is required. Free-text is not treated as verified.
            selected = candidates[0] if goal_input.get('mode') == 'selection' and len(candidates) == 1 and candidates[0] in goals else None
            if selected is None:
                pending.append({'member_id': row['id'], 'reason': 'Unsupported, unverified or multiple goal; user selection required.', 'previous_codes': candidates})
            row.update(health_status='declared' if disease else 'unknown', health_conditions=disease, diet_goal=selected, preferences=prefs, updated_at=now)
            assert row['diet_goal'] is None or row['diet_goal'] in goals
            assert row['profile'] == original['profile']
            assert all(row[k] == original[k] for k in ['allergy_status', 'allergies', 'nutrition_targets', 'consents', 'created_at', 'id', 'account_id', 'name', 'age'])
            db.execute('UPDATE records SET body=? WHERE relation_id=? AND ordinal=?', (encode(row), rid, ordinal))
        additions = [
            {'name': 'health_status', 'type': 'text', 'not_null': True, 'default_sql': "'unknown'::text", 'comment': 'Health status confirmation; absence of prior entries remains unknown.'},
            {'name': 'health_conditions', 'type': 'jsonb', 'not_null': True, 'default_sql': "'[]'::jsonb", 'comment': 'Structured health condition codes and preserved other_text.'},
            {'name': 'diet_goal', 'type': 'text', 'not_null': False, 'default_sql': None, 'comment': 'Exactly one of five dietary goals; null means not selected.'},
        ]
        at = next(i for i, c in enumerate(meta['columns']) if c['name'] == 'preferences')
        meta['columns'][at:at] = additions
        for i, col in enumerate(meta['columns'], 1):
            col['position'] = i
            if col['name'] == 'preferences':
                col.update(default_sql="'" + encode(defaults['preferences']) + "'::jsonb", comment='Taste, meal styles and preserved personal food likes/dislikes; no health/goal duplication.')
        meta['constraints'].extend([
            {'name': 'members_health_status_local', 'type': 'c', 'definition': "CHECK (health_status IN ('unknown','none','declared'))"},
            {'name': 'members_health_conditions_local', 'type': 'c', 'definition': "CHECK (jsonb_typeof(health_conditions) = 'array' AND ((health_status = 'declared' AND jsonb_array_length(health_conditions)>0) OR (health_status IN ('unknown','none') AND jsonb_array_length(health_conditions)=0)))"},
            {'name': 'members_diet_goal_local', 'type': 'c', 'definition': 'CHECK (diet_goal IS NULL OR diet_goal IN (' + ','.join("'" + o['code'] + "'" for o in books['members']['fields']['diet_goal']['options']) + '))'},
        ])
        meta['codebook_path'] = 'app/config/codebooks/members.json'
        db.execute('UPDATE relations SET metadata=? WHERE id=?', (encode(meta), rid))
        arid, araw = db.execute("SELECT id,metadata FROM relations WHERE schema_name='kini_private' AND table_name='accounts'").fetchone()
        ameta = json.loads(araw)
        ameta['codebook_path'] = 'app/config/codebooks/accounts.json'
        db.execute('UPDATE relations SET metadata=? WHERE id=?', (encode(ameta), arid))
        expected_settings = {'household_meals': books['accounts']['fields']['settings.household_meals']['default']}
        assert all(json.loads(b)['settings'] == expected_settings for b, in db.execute('SELECT body FROM records WHERE relation_id=?', (arid,)))
        summary = json.loads(db.execute("SELECT value FROM snapshot WHERE key='summary'").fetchone()[0])
        summary['columns'] = sum(len(json.loads(m)['columns']) for m, in db.execute('SELECT metadata FROM relations'))
        db.execute("UPDATE snapshot SET value=? WHERE key='summary'", (encode(summary),))
        revision = json.loads(db.execute("SELECT value FROM snapshot WHERE key='local_revision'").fetchone()[0])
        revision.update(modified_at=now, member_profile_defaults=defaults, member_migration_pending=pending,
                        codebooks=['app/config/codebooks/accounts.json', 'app/config/codebooks/members.json'])
        db.execute("UPDATE snapshot SET value=? WHERE key='local_revision'", (encode(revision),))
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert sha(OUT / 'snapshot.sqlite3') == source_hash
    report = {'at': now, 'backup': str(backup), 'archive': str(archive_path), 'source_sha256': source_hash,
              'members': len(originals), 'member_columns': len(meta['columns']), 'pending_goals': pending,
              'runtime_implemented': False, 'supabase_modified': False}
    (OUT / 'members-codebook-local-changes.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))


if __name__ == '__main__':
    main()
