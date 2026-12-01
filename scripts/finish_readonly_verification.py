"""Compare data fingerprints and remove only the isolated E2E scratch server."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal


def finish():
    if os.getenv('KINI_E2E_READONLY')!='1':raise RuntimeError('isolated_e2e_only')
    root=Path('/tmp/kini-readonly-e2e-20261201').resolve()
    assert root.parent==Path('/tmp') and root.name=='kini-readonly-e2e-20261201'
    current=Path('/opt/kini-b/current').resolve()
    assert not current.is_relative_to(root)
    from app.services.postgres_repository import connect_postgres
    baseline=json.loads((root/'baseline.json').read_text());after={}
    db=connect_postgres()
    try:
        enforced=db.execute('SHOW default_transaction_read_only').fetchone()[0]=='on'
        blocked=False
        try:db.execute('UPDATE members SET age=age WHERE FALSE')
        except Exception as exc:blocked=getattr(exc,'sqlstate',None)=='25006'
        db.rollback()
        for table in baseline:
            rows=[dict(r) for r in db.execute('SELECT * FROM '+table).fetchall()]
            rows.sort(key=lambda r:json.dumps(r,sort_keys=True,default=str))
            after[table]=hashlib.sha256(json.dumps(rows,sort_keys=True,default=str).encode()).hexdigest()
    finally:db.rollback();db.close()
    events=[json.loads(row) for row in (root/'events.jsonl').read_text().splitlines()]
    result={'supabase_read_only_enforced':enforced,'write_attempt_blocked':blocked,
        'unchanged_tables':{name:after[name]==value for name,value in baseline.items()},
        'openai_completed_calls':sum(e['kind']=='openai' for e in events),
        'inspection_rejections':sum(e['kind']=='inspection' and not e['accepted'] for e in events),
        'inspection_errors':sum(e['kind']=='inspection_error' for e in events),
        'production_current_is_verification':False}
    pid=int((root/'server.pid').read_text())
    command=Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0',b' ')
    assert str(root/'scripts/verify_readonly_server.py').encode() in command
    os.kill(pid,signal.SIGTERM)
    shutil.rmtree(root)
    result['isolated_scratch_removed']=not root.exists()
    print(json.dumps(result),flush=True)


if __name__=='__main__':finish()
