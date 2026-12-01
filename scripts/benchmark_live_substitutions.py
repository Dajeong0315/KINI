"""Real HTTP stage timings. Keep credentials and private profile values in RAM."""
import argparse
import json
from pathlib import Path
import time
import requests


def benchmark(base,output,label):
    session=requests.Session();session.trust_env=False
    session.get(base+'/__verification__/session',timeout=10).raise_for_status()
    auth=session.get(base+'/api/auth/session',timeout=20).json()
    headers={'Authorization':'Bearer '+auth['access_token']}
    household=session.get(base+'/api/households/'+str(auth['household_id']),headers=headers,timeout=20).json()
    people=[m for m in household['members'] if not m['name'].startswith(('QA','합성'))][:2]
    assert len(people)==2
    body={'household_id':auth['household_id'],'participant_ids':[m['id'] for m in people],
        'catalog_recipe_id':'510','goal':'higher_protein'}
    timings=[];started=time.monotonic()
    def call(stage,**extra):
        start=time.monotonic()
        response=session.post(base+'/api/meal-plans/substitutions',json={**body,'stage':stage,**extra},headers=headers,timeout=40)
        data=response.json();timings.append({'stage':stage,'http':response.status_code,'status':data.get('status'),
            'elapsed_ms':round((time.monotonic()-start)*1000)})
        print(json.dumps({'label':label,**timings[-1]}),flush=True)
        response.raise_for_status()
        return data
    candidates=[]
    try:
        plan=call('plan')
        assert plan['status'] in {'search_plan_ready','evidence_ready'}
        evidence=plan if plan['status']=='evidence_ready' else call('evidence')
        for index in range(min(len(evidence['sources']),3)):
            if index not in evidence.get('inspection_ready_sources',[]):
                prepared=call('prepare',source_index=index)
                if prepared['status']=='no_evidence_candidates':continue
                assert prepared['status']=='proposal_ready'
            proposed=call('propose',source_index=index)
            candidates.extend(proposed['candidates'])
            if proposed['status']=='combination_verification_required':
                for candidate_index in range(proposed['pending_candidate_count']):
                    result=call('verify',source_index=index,candidate_index=candidate_index)
                    candidates.extend(result['candidates'])
            if candidates:break
        result={'label':label,'elapsed_ms':round((time.monotonic()-started)*1000),'stages':timings,
            'candidates':len(candidates),'catalog_leads':sum(len(c['catalog_matches']) for c in candidates),
            'recipe_evidence_counts':[c['combination_support']['other_recipe_count'] for c in candidates],
            'all_confirm_only':bool(candidates) and all(c['requires_confirmation'] and not c['can_auto_apply'] for c in candidates),
            'success':bool(candidates)}
    except Exception as exc:
        result={'label':label,'elapsed_ms':round((time.monotonic()-started)*1000),'stages':timings,'success':False,'error_type':type(exc).__name__}
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({'result':result}),flush=True)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--base',default='http://127.0.0.1:15124')
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--label',required=True)
    args=parser.parse_args();benchmark(args.base,args.output,args.label)
