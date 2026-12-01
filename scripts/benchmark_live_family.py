"""Read-only real family API checks; log codes/counts, never profile/model text."""
import argparse
import json
from pathlib import Path
import time
import requests


def verify(base,output,runs):
    session=requests.Session();session.trust_env=False
    session.get(base+'/__verification__/session',timeout=10).raise_for_status()
    auth=session.get(base+'/api/auth/session',timeout=20).json()
    headers={'Authorization':'Bearer '+auth['access_token']}
    household=session.get(base+'/api/households/'+str(auth['household_id']),headers=headers,timeout=20).json()
    people=[m for m in household['members'] if not m['name'].startswith(('QA','합성'))][:2]
    assert len(people)==2
    body={'household_id':auth['household_id'],'participant_ids':[m['id'] for m in people],'catalog_recipe_id':'510'}
    results=[]
    for index in range(runs):
        start=time.monotonic()
        response=session.post(base+'/api/meal-plans/adjustments',json=body,headers=headers,timeout=40)
        result=response.json()
        row={'run':index+1,'http':response.status_code,'status':result.get('status'),
            'code':result.get('ai_error_code'),'stage':result.get('failure_stage'),
            'validation_rule':result.get('validation_rule'),'people':len(result.get('adjustments',[])),
            'action_kinds':sorted({a['kind'] for p in result.get('adjustments',[]) for a in p['actions']}),
            'bmi_pending':sum('bmi_information_pending' in p.get('tags',[]) for p in result.get('adjustments',[])),
            'elapsed_ms':round((time.monotonic()-start)*1000)}
        results.append(row);print(json.dumps(row),flush=True)
        output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(results,indent=2),encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--base',default='http://127.0.0.1:15124')
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--runs',type=int,choices=range(1,6),default=1)
    args=parser.parse_args();verify(args.base,args.output,args.runs)
