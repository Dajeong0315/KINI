"""Start only the throwaway, loopback E2E harness; never change a service."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import re


def launch():
    root=Path('/tmp/kini-readonly-e2e-20261201').resolve()
    assert root.parent==Path('/tmp') and root.name=='kini-readonly-e2e-20261201'
    for line in Path('/etc/kini-b/runtime.env').read_text().splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            key,_,value=line.partition('='); parts=shlex.split(value)
            os.environ[key]=parts[0] if parts else ''
    os.environ.update(KINI_E2E_READONLY='1',KINI_E2E_EVENT_FILE=str(root/'events.jsonl'),
        PYTHONPATH=str(root),KINI_RECOMMENDATION_PIPELINE='langchain')
    (root/'sitecustomize.py').write_text('import os\nif os.getenv("KINI_E2E_READONLY")=="1":\n from scripts.verify_readonly_server import install_readonly_hooks\n install_readonly_hooks()\n')
    startup='''import json,hashlib
from pathlib import Path
from app.services.postgres_repository import connect_postgres
db=connect_postgres(); out={}
for table in ['members','member_preferences','member_allergies','member_health_constraints','member_nutrition_targets','inventory_items','meal_records','nutrition_intakes']:
 rows=[dict(r) for r in db.execute('SELECT * FROM '+table).fetchall()]
 rows.sort(key=lambda r:json.dumps(r,sort_keys=True,default=str))
 out[table]=hashlib.sha256(json.dumps(rows,sort_keys=True,default=str).encode()).hexdigest()
Path('baseline.json').write_text(json.dumps(out))
db.rollback();db.close()
'''
    result=subprocess.run([str(root/'venv/bin/python'),'-c',startup],cwd=root,env=os.environ,
        stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=20)
    print(json.dumps({'phase':'baseline_snapshot','exit_code':result.returncode}),flush=True)
    if result.returncode:
        error=result.stderr.decode(errors='replace')
        print(json.dumps({'phase':'baseline_diagnostic',
            'frames':[(Path(p).name,n) for p,n in re.findall(r'File "([^"]+)", line (\d+)',error)],
            'types':re.findall(r'^([A-Za-z_.]+(?:Error|Exception)):',error,re.M)}),flush=True)
    if result.returncode: raise SystemExit(1)
    with (root/'server.log').open('wb') as log:
        process=subprocess.Popen([str(root/'venv/bin/python'),str(root/'scripts/verify_readonly_server.py')],
            cwd=root,env=os.environ,stdout=log,stderr=log,start_new_session=True)
    (root/'server.pid').write_text(str(process.pid))
    print(json.dumps({'phase':'isolated_server_started','pid':process.pid}),flush=True)


if __name__=='__main__': launch()
