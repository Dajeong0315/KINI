"""Shorten member IDs in the existing local logical snapshot; no network access."""
import datetime
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

from apply_accounts_local import OUT, encode, sha


def main():
    source = OUT / 'snapshot.sqlite3'
    target = OUT / 'snapshot.accounts-local.sqlite3'
    source_hash = sha(source)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = OUT / 'backups' / ('before-member-ids-' + stamp)
    backup.mkdir(parents=True)
    with sqlite3.connect(target.as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(backup / target.name) as dst:
        src.backup(dst)
    for name in ['accounts-local-changes.json', 'accounts-local-summary.md']:
        shutil.copy2(OUT / name, backup / name)
    with sqlite3.connect(target) as db:
        assert json.loads(db.execute("SELECT value FROM snapshot WHERE key='project_ref'").fetchone()[0]) == 'rgmtyjsmojsfqzdzawvu'
        rid = db.execute("SELECT id FROM relations WHERE schema_name='kini_private' AND table_name='members'").fetchone()[0]
        people = [json.loads(r[0]) for r in db.execute('SELECT body FROM records WHERE relation_id=? ORDER BY ordinal', (rid,))]
        assert people and all(len(p['id']) == 36 for p in people), 'Expected original UUID member IDs; refusing to reapply.'
        mapping = {p['id']: f'M{i:06d}' for i, p in enumerate(sorted(people, key=lambda p: (p['account_id'], p['name'], p['id'])), 1)}
        assert len(set(mapping.values())) == len(people)
        counts = list(db.execute('SELECT relation_id,count(*) FROM records GROUP BY relation_id ORDER BY relation_id'))

        def remap(v):
            if isinstance(v, str):
                return mapping.get(v, v)
            if isinstance(v, list):
                return [remap(x) for x in v]
            if isinstance(v, dict):
                return {mapping.get(k, k): remap(x) for k, x in v.items()}
            return v

        changes = []
        expected = {}
        for relation_id, schema, table, raw in db.execute('SELECT id,schema_name,table_name,metadata FROM relations').fetchall():
            meta = json.loads(raw)
            schema_changed = False
            if schema == 'kini_private':
                for col in meta['columns']:
                    if (table == 'members' and col['name'] == 'id') or col['name'] in {'member_id', 'speaker_member_id'}:
                        assert col['type'] == 'uuid'
                        col.update(type='text', default_sql=None)
                        schema_changed = True
            if schema_changed:
                db.execute('UPDATE relations SET metadata=? WHERE id=?', (encode(meta), relation_id))
            changed = 0
            for ordinal, body in db.execute('SELECT ordinal,body FROM records WHERE relation_id=?', (relation_id,)).fetchall():
                row = json.loads(body)
                revised = remap(row)
                if revised != row:
                    if relation_id == rid:
                        revised['updated_at'] = now
                    db.execute('UPDATE records SET body=? WHERE relation_id=? AND ordinal=?', (encode(revised), relation_id, ordinal))
                    changed += 1
                expected[(relation_id, ordinal)] = hashlib.sha256(encode(revised).encode()).hexdigest()
            if changed or schema_changed:
                changes.append({'schema': schema, 'table': table, 'schema_changed': schema_changed, 'changed_rows': changed})
        assert counts == list(db.execute('SELECT relation_id,count(*) FROM records GROUP BY relation_id ORDER BY relation_id'))
        ownership = {mapping[p['id']]: p['account_id'] for p in people}
        for relation_id, ordinal, body in db.execute('SELECT relation_id,ordinal,body FROM records'):
            row = json.loads(body)
            assert hashlib.sha256(encode(row).encode()).hexdigest() == expected[(relation_id, ordinal)]
            assert remap(row) == row
            for key in ['member_id', 'speaker_member_id']:
                if row.get(key) in ownership and row.get('account_id') is not None:
                    assert ownership[row[key]] == row['account_id']
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        report = {'kind': 'local_member_id_revision', 'modified_at': now, 'source_sha256': source_hash,
                  'backup': str(backup), 'id_mapping': [{'account_id': p['account_id'], 'name': p['name'], 'old': p['id'], 'new': mapping[p['id']]} for p in people],
                  'changes': changes, 'notes': ['Local logical snapshot only; no production migration or API implementation.',
                                             'Exact structured ID values and keys remapped. Embedded historical text, hashes and request keys are preserved.',
                                             'profile values unchanged; only members.updated_at refreshed.']}
        revision = json.loads(db.execute("SELECT value FROM snapshot WHERE key='local_revision'").fetchone()[0])
        revision['member_id_mapping'] = report['id_mapping']
        revision['member_id_changes'] = changes
        revision['modified_at'] = now
        db.execute("UPDATE snapshot SET value=? WHERE key='local_revision'", (encode(revision),))
    assert sha(source) == source_hash
    (OUT / 'members-local-changes.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'members': len(people), 'source_unchanged': True, 'record_count_preserved': True,
                      'profile_preserved': True, 'changes': changes, 'backup': str(backup)}, ensure_ascii=True))


if __name__ == '__main__':
    main()
