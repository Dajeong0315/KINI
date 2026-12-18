"""Stream public/sources from LG_KINI into a local compressed snapshot.

No credentials leave the existing server. No DDL, DML, role or policy changes.
The source list comes from the freshly exported LG_KINI metadata.
"""
import json
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'output/db-explorer'
REMOTE=r'''
import base64,datetime,decimal,gzip,json,sys
from pathlib import Path
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
cfg={}
for line in Path('/etc/kini-b/runtime.env').read_text().splitlines():
 if '=' in line and not line.lstrip().startswith('#'):
  k,v=line.split('=',1);cfg[k.strip()]=v.strip().strip(chr(34)).strip(chr(39))
info=conninfo_to_dict(cfg['KINI_DATABASE_URL']);ref='rgmtyjsmojsfqzdzawvu'
assert ref in info.get('host','') or ref in info.get('user',''),'target_project_mismatch'
assert info.get('sslmode')=='verify-full','verified_tls_required'
db=psycopg.connect(cfg['KINI_DATABASE_URL'],connect_timeout=8,options='-c default_transaction_read_only=on -c statement_timeout=60000')
def default(v):
 if isinstance(v,(bytes,bytearray,memoryview)):
  b=bytes(v);return {'$binary':base64.b64encode(b).decode('ascii'),'bytes':len(b)}
 if isinstance(v,decimal.Decimal):return int(v) if v==v.to_integral_value() else float(v)
 return str(v)
stream=gzip.GzipFile(fileobj=sys.stdout.buffer,mode='wb',mtime=0)
def emit(value):stream.write((json.dumps(value,ensure_ascii=False,default=default,separators=(',',':'))+'\n').encode('utf-8'))
try:
 db.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
 assert db.execute('SHOW transaction_read_only').fetchone()[0]=='on'
 emit({'kind':'context','project_ref':ref,'read_only':True,'checked_at':db.execute('SELECT statement_timestamp()').fetchone()[0]})
 tables=db.execute("""SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('public','sources') AND c.relkind IN ('r','p','v','m','f') ORDER BY 1,2""").fetchall()
 for idx,(schema,table) in enumerate(tables):
  actual=db.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier(schema),sql.Identifier(table))).fetchone()[0]
  emit({'kind':'table','schema':schema,'table':table,'count':actual})
  count=0
  with db.cursor(name='export_'+str(idx)) as cur:
   cur.itersize=100
   cur.execute(sql.SQL('SELECT * FROM {}.{}').format(sql.Identifier(schema),sql.Identifier(table)))
   names=[d.name for d in cur.description]
   for row in cur:
    emit({'kind':'row','schema':schema,'table':table,'data':dict(zip(names,row))});count+=1
  assert count==actual,'row_count_mismatch'
  emit({'kind':'end_table','schema':schema,'table':table,'count':count})
 emit({'kind':'complete','tables':len(tables),'read_only':db.execute('SHOW transaction_read_only').fetchone()[0]=='on'})
finally:
 db.rollback();db.close();stream.close()
'''

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    pending=OUT/'catalog.ndjson.gz.partial'
    try:
        with pending.open('wb') as output:
            result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','kini-b',
                'sudo -n /opt/kini-b/current/.venv/bin/python -u -'],input=REMOTE.encode('utf-8'),
                stdout=output,stderr=subprocess.PIPE,timeout=900)
        if result.returncode:
            raise RuntimeError('LG_KINI read-only export failed; inspect connectivity without printing credentials.')
        destination=OUT/'catalog.ndjson.gz'
        pending.replace(destination)
        print(json.dumps({'path':str(destination),'bytes':destination.stat().st_size},ensure_ascii=False))
    except Exception:
        if pending.exists():pending.unlink()
        raise

if __name__=='__main__':main()
