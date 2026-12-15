"""Compatibility entry point for verification of the latest local revision."""
import json
import sqlite3
from urllib.request import urlopen
from apply_accounts_local import OUT, DEFAULT_SETTINGS
from test_members_codebook_local import main as verify_members


def main():
    verify_members()
    with sqlite3.connect((OUT/'snapshot.sqlite3').as_uri()+'?mode=ro',uri=True) as original, sqlite3.connect((OUT/'snapshot.accounts-local.sqlite3').as_uri()+'?mode=ro',uri=True) as local:
        def rows(db):
            rid,meta=db.execute("SELECT id,metadata FROM relations WHERE schema_name='kini_private' AND table_name='accounts'").fetchone()
            return json.loads(meta),[json.loads(b) for b, in db.execute('SELECT body FROM records WHERE relation_id=?',(rid,))]
        old_meta,old=rows(original);meta,current=rows(local)
        assert len(old_meta['columns'])==10 and len(meta['columns'])==9
        prior={r['login_name']:r for r in old}
        assert len(current)==2 and {r['id'] for r in current}=={'H000001','H000002'}
        for r in current:
            assert r['settings']==DEFAULT_SETTINGS and 'consents' not in r
            assert all(r[k]==prior[r['login_name']][k] for k in ['login_name','household_name','password_hash','active','auth_version','created_at'])
    print('PASS: latest accounts defaults, identifiers, protected fields and original collection preserved.')


if __name__=='__main__':main()
