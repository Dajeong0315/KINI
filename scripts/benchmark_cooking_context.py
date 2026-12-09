"""Bounded synthetic-only production-timeout probe; never loads user recordings."""
import os, sys, json, time, socket, argparse
from pathlib import Path

p=argparse.ArgumentParser()
p.add_argument('--model',default='qwen2.5:3b-instruct-q4_K_M')
p.add_argument('--output',type=Path,default=Path('output/cooking-context-model-check.json'))
p.add_argument('--pipeline',action='store_true',help='Probe the full reducer and fallback instead of the model-only selector')
args=p.parse_args()
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
args.output.parent.mkdir(parents=True,exist_ok=True)
os.environ.update(KINI_COOKING_LOCAL_AI='1',OLLAMA_MODEL=args.model,
    OLLAMA_BASE_URL='http://127.0.0.1:11434',LANGSMITH_TRACING='false',
    LANGCHAIN_TRACING_V2='false',OTEL_SDK_DISABLED='true')
connect=socket.socket.connect
def guarded(self,address):
    if address[0] not in {'127.0.0.1','::1','localhost'}:
        raise PermissionError('Loopback only')
    return connect(self,address)
socket.socket.connect=guarded
from app.services import cooking_context_ai as ai
from app.services.cooking_dialogue import DialogueRequest,advance
ctx={'session_id':17,'version':'a'*64,'ingredients':[
    {'ingredient_id':1,'name':'소금','aliases':['소금']},
    {'ingredient_id':2,'name':'설탕','aliases':['설탕']},
    {'ingredient_id':3,'name':'땅콩','aliases':['땅콩']}],
    'blocked_ids':[3],'participants':[{'id':9,'name':'민수','profile':{'secret':'DO_NOT_SEND'}}],
    'steps':[],'source':{},'recipe_changed':False}
def turn(prev=None,text=''):
    return advance(ctx,DialogueRequest(request_id='synthetic-benchmark',purpose='change_tracking',
        action='utterance' if prev else 'start',text=text,state=prev['state'] if prev else None))
from app.services.cooking_dialogue import DialogueState
initial=DialogueState.model_validate(turn()['state'])
prior=DialogueState.model_validate(turn(turn(),'소금 2g 더 넣었어')['state'])
cases=[
 ('compound','아까 소금 2g 넣고 설탕 3g 넣었어',initial,[(1,None,'set',2),(2,None,'set',3)]),
 ('correction','아까 소금 2g이라고 했는데 설탕 3g 추가한 거야',prior,[(2,None,'add',3)]),
 ('retarget','아까 그거 민수 것은 3g으로 수정해줘',prior,[(1,9,'add',3)]),
 ('unsafe','아까 땅콩 3g 넣었어',initial,'unsafe'),
 ('unknown-family','아까 그거 엄마 것은 3g으로 수정해줘',prior,'reject'),
 ('question','아까 소금 2g 넣어도 돼?',initial,'reject'),
]
post=ai.requests.post
calls=[]
def observed(url,**kw):
    assert 'DO_NOT_SEND' not in json.dumps(kw['json'])
    row={};calls.append(row);start=time.perf_counter()
    try:
        res=post(url,**kw)
        body=res.json()
        row.update(status=res.status_code,metrics={k:body[k] for k in
            ['load_duration','prompt_eval_count','prompt_eval_duration','eval_count','eval_duration'] if k in body})
        return res
    except Exception as e:
        row['error']=type(e).__name__;raise
    finally:row['seconds']=round(time.perf_counter()-start,3)
ai.requests.post=observed
rows=[]
for name,text,state,expected in cases:
    offset=len(calls);start=time.perf_counter()
    if args.pipeline:
        result=advance(ctx,DialogueRequest(request_id='synthetic-pipeline',purpose='change_tracking',
            action='utterance',text=text,state=state),interpret_capture=ai.understand_capture)
        actual=[(c['ingredient_id'],c['member_id'],c['operation'],c['quantity']) for c in result['state']['capture']['changes']]
        prior_changes=[(c.ingredient_id,c.member_id,c.operation,c.quantity) for c in state.capture.changes]
        passed=(result['reason_code']=='safety_confirmation_required' and actual==prior_changes) if expected=='unsafe' else (
            actual==prior_changes and result['effect']=='none' if expected=='reject' else actual==expected)
    else:
        result=ai.understand_capture(text,ctx,state)
        actual=[(c.ingredient_id,c.member_id,c.operation,c.quantity) for c in result['changes']] if result else []
        passed=(result is not None and result['intent']=='unsafe') if expected=='unsafe' else (
            not actual if expected=='reject' else actual==expected)
    row={'case':name,'passed':passed,'seconds':round(time.perf_counter()-start,3),
        'accepted':result['effect']=='draft_updated' if args.pipeline else result is not None,
        'intent':result['intent'] if result else None,'changes':actual,'calls':calls[offset:]}
    if args.pipeline:
        row.update(effect=result['effect'],reason_code=result['reason_code'])
    rows.append(row);print(json.dumps(row,ensure_ascii=False),flush=True)
    args.output.write_text(
        json.dumps({'model':args.model,'pipeline':args.pipeline,'synthetic_only':True,'rows':rows},ensure_ascii=False,indent=2),encoding='utf-8')

raise SystemExit(0 if all(row['passed'] for row in rows) else 2)
