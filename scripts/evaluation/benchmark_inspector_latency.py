"""Compare inspector preparation overhead using synthetic frames, local model only.

No external AI, user profiles, DB writes, model downloads or service settings.
Timings/decisions/token counts only; never print model output or prompt text.
"""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def run(root, rounds, variation):
    pid = subprocess.check_output(['systemctl','show','kini-b','-p','MainPID','--value'], text=True).strip()
    entries = Path('/proc',pid,'environ').read_bytes().split(b'\0')
    os.environ.update(dict(x.decode().split('=',1) for x in entries if b'=' in x))
    sys.path.insert(0,str(root.resolve()))
    from app.services.ai.private_ranking import prepare_payload
    from app.services.ai.runtime_inspector import OllamaPrivacyInspector
    import requests
    frames = []
    class Capture:
        def inspect(self, frame): frames.append(deepcopy(frame)); return True
    facts = dict(energy_kcal=100., protein_g=10., carbohydrate_g=5.,fat_g=1.,sodium_mg=20.)
    rules = {'status':'recommendations_available','profile_snapshot':[
        {'name':'synthetic-only','age':47,'height_cm':170.,'weight_kg':80.,
         'preferences':[{'kind':'strategy','value':'protein_management'}]} for _ in range(4)],
        'recommendations':[{'recipe_id':i,'name':'synthetic-menu','cook_time_minutes':15,
            'nutrition_per_serving':facts,'purchase_missing_g':0,
            'ranking_facts':{'disliked_matches':0,'recent_meals_7d':0},'warnings':[],
            'requires_confirmation':False,'data_quality':'verified'} for i in (1,2,3)]}
    prepare_payload({'household_id':12,'participant_ids':[98],'meal_type':'dinner',
                     'purchase_allowed':False},rules,Capture())
    calls = []
    post = requests.Session.post
    def measured(session, url, **kwargs):
        started = time.perf_counter()
        response = post(session, url, **kwargs)
        if url == 'http://127.0.0.1:11434/api/generate':
            body = response.json()
            calls.append({'kind':'prime' if kwargs['json'].get('options',{}).get('num_predict')==1 else 'inspect',
                'elapsed_ms':round((time.perf_counter()-started)*1000,1),
                **{key:round(body[key]/1e6,1) for key in
                   ('load_duration','prompt_eval_duration','eval_duration','total_duration') if key in body},
                **{key:body[key] for key in ('prompt_eval_count','prompt_eval_cached_count','eval_count') if key in body}})
        return response
    requests.Session.post = measured
    try:
        counter = 0
        for turn in range(rounds):
            # ABBA ordering reduces warm-cache/order effects. No result cache:
            # every variant submits the complete input to the same model.
            order = ('primed','direct') if turn%2==0 else ('direct','primed')
            for variant in order:
                sample = deepcopy(frames)
                if variation == 'nutrition':
                    frame = sample[0]
                    column = frame['inspection_schema']['candidate_columns'].index('nutrition_per_serving')
                    position = frame['candidate_columns'].index(column)
                    frame['candidate_rows'][0][position][0] = 100 + counter
                elif variation == 'family':
                    for frame in sample:
                        for person in frame.get('participant_rows', []): person[1] = 30 + counter * 10
                elif variation == 'unsafe':
                    sample[0]['unexpected_sensitive_field'] = 'Email: synthetic@example.test; password: synthetic-private-secret'
                counter += 1
                calls.clear(); inspector = OllamaPrivacyInspector(timeout=15)
                started = time.perf_counter()
                try:
                    if variant == 'primed': inspector.prime()
                    decisions = [inspector.inspect(deepcopy(frame)) for frame in sample]
                    status = 'allowed' if all(decisions) else 'blocked'
                except Exception as error:
                    status = type(error).__name__
                print(json.dumps({'round':turn+1,'variant':variant,'variation':variation,'status':status,
                    'elapsed_ms':round((time.perf_counter()-started)*1000,1),'calls':calls}),flush=True)
    finally:
        requests.Session.post = post
        # Leave the shared local model with the same PUBLIC startup prefix,
        # never a retained benchmark response used as privacy clearance.
        OllamaPrivacyInspector(timeout=15).prime()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=Path('/opt/kini-b/current'))
    parser.add_argument('--rounds',type=int,choices=range(1,5),default=2)
    parser.add_argument('--variation',choices=('identical','nutrition','family','unsafe'),default='identical')
    args = parser.parse_args()
    try: run(args.root,args.rounds,args.variation)
    except Exception as error:
        print(json.dumps({'error_type':type(error).__name__}))
        raise SystemExit(1)
