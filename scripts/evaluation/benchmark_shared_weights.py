"""Bounded synthetic sharing check; stops only its fixed temporary units.

Root on the approved server, staged app source plus reviewed deploy unit required.
No production config/model files/business DB mutations. Default: local models only.
--workflows additionally uses authenticated demo GETs and synthetic paid AI
under the existing approved budget (at most eight attempts). A soak repeats
local operations only; it requires explicit --workflows.
"""
import json,os,subprocess,sys,threading,time,concurrent.futures
from pathlib import Path
import requests
import argparse, hashlib
def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('--root',type=Path,required=True)
 parser.add_argument('--samples',type=int,choices=(6,30,60),default=6)
 parser.add_argument('--workflows',action='store_true')
 parser.add_argument('--soak-seconds',type=int,choices=(0,180,600),default=0)
 args=parser.parse_args()
 if args.soak_seconds and not args.workflows:
  parser.error('--soak-seconds requires --workflows and its approved paid-call scope')
 ROOT=str(args.root.resolve())
 UNITS=['kini-mmap-a-check-1210','kini-mmap-b-check-1210']
 PORTS=[11435,11436]
 def emit(row):print(json.dumps(row),flush=True)
 def sh(*args):return subprocess.check_output(args,text=True).strip()
 def available():return int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))//1024
 def stats(unit):
  d=dict(x.split('=',1) for x in sh('systemctl','show',unit,'-p','MemoryCurrent','-p','MemoryPeak','-p','ControlGroup','-p','NRestarts','-p','MainPID','-p','ActiveEnterTimestamp').splitlines())
  g=Path('/sys/fs/cgroup'+d['ControlGroup']);out={k:v for k,v in d.items() if k!='ControlGroup'}
  if g.joinpath('memory.events').exists():out['events']=dict(x.split() for x in g.joinpath('memory.events').read_text().splitlines())
  out['runners']=[]
  if g.joinpath('cgroup.procs').exists():
   for pid in g.joinpath('cgroup.procs').read_text().splitlines():
    try:
     p=Path('/proc',pid)
     if p.joinpath('comm').read_text().strip()!='llama-server':continue
     raw=p.joinpath('smaps_rollup').read_text().splitlines();mem={x.split(':')[0]:int(x.split(':')[1].split()[0]) for x in raw if ':' in x and x.split(':')[0] in ['Rss','Pss','Pss_Anon','Pss_File','Shared_Clean','Private_Dirty']}
     args=p.joinpath('cmdline').read_bytes().decode().split('\0');maps=[x.split() for x in p.joinpath('maps').read_text().splitlines() if '/models/blobs/sha256-' in x]
     out['runners'].append({'pid':pid,'mem_kib':mem,'repack_disabled':b'LLAMA_ARG_REPACK=0' in p.joinpath('environ').read_bytes().split(b'\0'),'load_mode':args[args.index('--load-mode')+1] if '--load-mode' in args else 'auto','model_mapping_inodes':sorted({x[4] for x in maps}),'model_mapped':bool(maps)})
    except (OSError,ValueError):pass
  return out
 pid=sh('systemctl','show','kini-b','-p','MainPID','--value')
 os.environ.update(dict(x.decode().split('=',1) for x in Path('/proc',pid,'environ').read_bytes().split(b'\0') if b'=' in x))
 os.environ['KINI_PRIVACY_INSPECTOR_MODE']='isolated'
 os.environ['KINI_OLLAMA_SHARED_WEIGHTS']='1'
 os.environ['OLLAMA_BASE_URL']='http://127.0.0.1:11436'
 sys.path.insert(0,ROOT)
 from app.services.ai.runtime_inspector import OllamaPrivacyInspector
 from app.services.ai.private_ranking import prepare_payload
 from app.services.ollama_options import model_memory_options
 from scripts.evaluation.benchmark_isolated_inspector import rules
 oldpost=requests.Session.post
 calls=[]
 def post(session,url,**kw):
  # Route only this verification process's hardcoded shared-model calls.
  # Production Ollama is never reconfigured by a functional probe.
  if url in ('http://127.0.0.1:11434/api/chat','http://127.0.0.1:11434/api/generate'):
   url=url.replace(':11434/',':11436/',1)
  if any(url.startswith(f'http://127.0.0.1:{p}/') for p in PORTS):
   assert kw['json'].get('options',{}).get('use_mmap') is True, 'missing real app mmap option'
   if kw['json']['options'].get('num_predict')==8:calls.append({'port':int(url.split(':')[2].split('/')[0]),'full_inspection':True,'frame_sha':hashlib.sha256(kw['json']['prompt'].encode()).hexdigest()[:16]})
  return oldpost(session,url,**kw)
 requests.Session.post=post
 def client(port,timeout=15):
  c=OllamaPrivacyInspector(timeout);c.url=f'http://127.0.0.1:{port}';return c
 created=[]
 for unit in UNITS:
  if subprocess.run(['systemctl','is-active','--quiet',unit]).returncode==0:
   raise RuntimeError('verification unit already active; do not interrupt another run')
 workflows=None;workflow_errors=[]
 stop=threading.Event();guard=threading.Event();active=False;phase='baseline';samples=[]
 def watch():
  while not stop.is_set():
   row={'phase':phase,'available_mb':available()};t=time.perf_counter()
   try:
    with requests.Session() as h:
     h.trust_env=False;q=h.get('http://127.0.0.1:5101/health/live',timeout=3)
    row['health']=q.status_code
   except requests.RequestException:row['health']='failed'
   row['health_ms']=round((time.perf_counter()-t)*1000,2);samples.append(row)
   if row['health']!=200:emit({'kind':'health_failure','utc_epoch':time.time(),**row})
   if active and row['available_mb']<1024 and not guard.is_set():
    guard.set();emit({'kind':'reserve_guard','available_mb':row['available_mb'],'phase':phase})
    for unit in created:subprocess.run(['systemctl','stop',unit],capture_output=True)
   stop.wait(.5)
 thread=threading.Thread(target=watch,daemon=True);thread.start()
 def run_unit(index):
  section='';args=['systemd-run','--unit='+UNITS[index],'--quiet','--property=RuntimeMaxSec=30min']
  for line in Path(ROOT,'deploy/api/kini-privacy-inspector.service').read_text().splitlines():
   if line.startswith('['):section=line
   elif section=='[Service]' and line and not line.startswith(('#','ExecStart=')):
    if line.startswith('Environment=OLLAMA_HOST='):line=f'Environment=OLLAMA_HOST=127.0.0.1:{PORTS[index]}'
    elif line.startswith('Environment=HOME='):line=f'Environment=HOME=/run/{UNITS[index]}'
    elif line.startswith('RuntimeDirectory='):line='RuntimeDirectory='+UNITS[index]
    elif line.startswith(('MemoryHigh=','MemoryMax=')):line=line.split('=')[0]+'=3G'
    elif line.startswith('Restart='):line='Restart=no'
    args.append('--property='+line)
  args+=['--property=Environment=LLAMA_ARG_REPACK=0'];args+=['/usr/local/bin/ollama','serve'];subprocess.run(args,check=True,capture_output=True);created.append(UNITS[index])
 def prepare(port,seed):
  t=time.perf_counter();out=prepare_payload({'household_id':12,'participant_ids':[98,99,100,101],'meal_type':'dinner','purchase_allowed':False},rules(seed,'nutrition'),client(port))
  return {'port':port,'status':'allowed' if out else 'invalid','ms':round((time.perf_counter()-t)*1000,1)}
 def public8k(seed):
  with requests.Session() as h:
   h.trust_env=False;t=time.perf_counter();r=h.post('http://127.0.0.1:11436/api/generate',json={'model':os.environ['OLLAMA_MODEL'],'stream':False,'keep_alive':-1,'prompt':f'Public cooking timer {seed}','format':{'type':'boolean'},'options':model_memory_options({'num_ctx':8192,'temperature':0,'num_predict':1,'num_thread':2})},timeout=(1,60),allow_redirects=False)
   r.raise_for_status();return {'context':8192,'ms':round((time.perf_counter()-t)*1000,1),'done':r.json().get('done')}
 try:
  emit({'kind':'before','available_mb':available(),'app':stats('kini-b'),'shared':stats('ollama'),'release':str(Path('/opt/kini-b/current').resolve())});time.sleep(5)
  active=True;phase='load_mmap'
  for i,port in enumerate(PORTS):
   run_unit(i);time.sleep(1);t=time.perf_counter();client(port,60).prime();emit({'kind':'prepared','port':port,'seconds':round(time.perf_counter()-t,3)})
   if guard.is_set():raise RuntimeError('reserve_guard')
  loaded=[stats(u) for u in UNITS]
  runners=[r for u in loaded for r in u['runners']]
  assert len(runners)==2 and all(r['model_mapped'] and r['repack_disabled'] for r in runners)
  assert runners[0]['model_mapping_inodes']==runners[1]['model_mapping_inodes']
  emit({'kind':'two_mmap','available_mb':available(),'units':loaded})
  phase='changed_inputs'
  for i in range(args.samples):
   for port in PORTS:emit({'kind':'inspection','index':i,**prepare(port,130+i)})
   if guard.is_set():raise RuntimeError('reserve_guard')
  phase='mixed_context'
  for i in range(2):
   with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    future=pool.submit(public8k,160+i);emit({'kind':'inspection_with_8k',**prepare(11435,160+i)});emit({'kind':'public_8k',**future.result()})
   if guard.is_set():raise RuntimeError('reserve_guard')
  emit({'kind':'mixed_memory','available_mb':available(),'units':[stats(u) for u in UNITS]})
  if args.workflows or args.soak_seconds:
   from scripts.evaluation.benchmark_shared_workflows import WorkflowChecks
   phase='workflows';workflows=WorkflowChecks()
   workflows.functional(emit)
   if workflows.failures:raise RuntimeError('workflow_functional_failed')
   phase='soak';deadline=time.monotonic()+args.soak_seconds;cycle=0;start=time.monotonic()
   while time.monotonic()<deadline:
    if guard.is_set():raise RuntimeError('reserve_guard')
    cycle+=1
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
     jobs={'privacy':pool.submit(prepare,11435,200+cycle),
           'cooking':pool.submit(workflows.cooking),
           'speech':pool.submit(workflows.speech),
           'report_and_read':pool.submit(workflows.report_and_read)}
     for label,task in jobs.items():
      try:emit({'kind':'workflow_soak','cycle':cycle,'task':label,'result':task.result()})
      except Exception as error:
       workflow_errors.append(label);emit({'kind':'workflow_soak','cycle':cycle,'task':label,'error_type':type(error).__name__})
   if args.soak_seconds:emit({'kind':'soak_finished','seconds':round(time.monotonic()-start,1),'cycles':cycle})
  if workflow_errors:raise RuntimeError('workflow_soak_failed')
  phase='restart';subprocess.run(['systemctl','restart',UNITS[0]],check=True,capture_output=True);time.sleep(1);t=time.perf_counter();client(11435,60).prime();emit({'kind':'restarted','prepare_ms':round((time.perf_counter()-t)*1000,1),**prepare(11435,180)})
  emit({'kind':'end','available_mb':available(),'units':[stats(u) for u in UNITS],'paid_attempts':workflows.paid if workflows else 0,'model_inspections':len(calls),'distinct_frames':len({x['frame_sha'] for x in calls}), 'frame_hashes':calls})
 except Exception as e:
  emit({'kind':'failure','type':type(e).__name__,'reserve_guard':guard.is_set()})
  raise
 finally:
  phase='cleanup'
  if workflows:
   try:workflows.close()
   except Exception as error:emit({'kind':'cleanup_failure','error_type':type(error).__name__})
  for u in created:subprocess.run(['systemctl','stop',u],capture_output=True)
  active=False;time.sleep(5);stop.set();thread.join(timeout=5);requests.Session.post=oldpost
  for p in sorted({x['phase'] for x in samples}):
   r=[x for x in samples if x['phase']==p];emit({'kind':'summary','phase':p,'n':len(r),'min_available_mb':min(x['available_mb'] for x in r),'health_200':sum(x['health']==200 for x in r),'health_max_ms':max(x['health_ms'] for x in r)})
  emit({'kind':'after','available_mb':available(),'app':stats('kini-b'),'shared':stats('ollama'),'reserve_guard':guard.is_set()})


if __name__=='__main__':
 main()
