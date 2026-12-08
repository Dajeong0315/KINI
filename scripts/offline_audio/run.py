"""Fail-closed Linux network-none verifier; never writes audio/transcripts.
The host wrapper verifies Docker's NetworkMode before starting this process.
"""
import ast
from copy import deepcopy
import ctypes
import errno
import hashlib
import importlib.metadata
import json
import os
import re
from pathlib import Path
import socket
import sys
import time
import traceback


def assert_network_isolation():
    if sys.platform != 'linux' or not Path('/.dockerenv').exists():
        raise RuntimeError('Refusing to run outside a Linux Docker container')
    interfaces = {p.name for p in Path('/sys/class/net').iterdir()}
    if interfaces != {'lo'}:
        raise RuntimeError('Unexpected network interface; STT not started')
    routes = Path('/proc/net/route').read_text().splitlines()[1:]
    if any(line.strip() for line in routes):
        raise RuntimeError('IPv4 route exists; STT not started')
    # Native libc check, independent of Python socket monkeypatching. TEST-NET
    # address contains no user data; kernel must reject the connection.
    libc = ctypes.CDLL(None, use_errno=True)
    class SockAddr(ctypes.Structure):
        _fields_ = [('family', ctypes.c_ushort), ('port', ctypes.c_ushort),
                    ('address', ctypes.c_ubyte * 4), ('padding', ctypes.c_ubyte * 8)]
    fd = libc.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK, 0)
    if fd < 0:
        raise RuntimeError('Cannot perform native network guard')
    try:
        addr = SockAddr(socket.AF_INET, socket.htons(443), (ctypes.c_ubyte*4)(198,51,100,1))
        rc = libc.connect(fd, ctypes.byref(addr), ctypes.sizeof(addr))
        error = ctypes.get_errno()
        if rc == 0 or error not in {errno.ENETUNREACH, errno.EACCES, errno.EPERM}:
            raise RuntimeError('Native network access not proven blocked; STT not started')
    finally:
        libc.close(fd)
    return {'interfaces': sorted(interfaces), 'ipv4_routes': 0,
            'native_connect_blocked': True, 'native_errno': error}



def resource_snapshot():
    values = {}
    for name in ['pids.current','pids.max','pids.events','memory.events']:
        p = Path('/sys/fs/cgroup')/name
        if p.is_file():
            values[name] = p.read_text().strip()
    for line in Path('/proc/self/status').read_text().splitlines():
        if line.startswith(('Threads:', 'VmRSS:')):
            name, value = line.split(':',1)
            values[name] = value.strip()
    return values


def error_details(error):
    # Runtime signatures only: never serialize an arbitrary exception message
    # that might include input text. The original wrapper deliberately hides
    # provider details, but its cause chain still locates setup failures.
    signatures = {
        'thread_limit': ['pthread_create', 'thread creation failed', 'resource temporarily unavailable', 'threadpoolbuild', 'cannot allocate thread', "can't start new thread"],
        'read_only': ['read-only file system'],
        'permission': ['permission denied', 'access is denied'],
        'missing_file': ['no such file', 'unable to open file', 'not found'],
        'tokenizer': ['tokenizer'],
        'pyav_metadata_api': ['metadata_errors', 'metadata_encoding'],
        'onnx_vad': ['onnx', 'silero', 'inferencesession'],
        'unsupported_cpu': ['unsupported', 'instruction'],
    }
    chain=[]
    seen=set()
    current=error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message=str(current).lower()
        chain.append({'type':type(current).__name__,'errno':getattr(current,'errno',None),
                      'categories':[key for key,words in signatures.items() if any(w in message for w in words)],
                      'frames':[{'file':Path(f.filename).name,'function':f.name,'line':f.lineno} for f in traceback.extract_tb(current.__traceback__)[-4:]]})
        current=current.__cause__ or current.__context__
    return chain


def preflight(stt_module):
    import numpy as np
    from faster_whisper.audio import decode_audio
    from faster_whisper.vad import get_speech_timestamps
    from io import BytesIO
    report={'stages':[], 'resources_before':resource_snapshot()}
    for name, action in [
        ('model_load',lambda:stt_module._load_model()),
        ('decode_synthetic_pcm',lambda:decode_audio(BytesIO(silent_wav()))),
        ('vad_synthetic_silence',lambda:get_speech_timestamps(np.zeros(16000,dtype=np.float32))),
        ('feature_extractor',lambda:stt_module._load_model().feature_extractor(np.zeros(16000,dtype=np.float32))),
    ]:
        started=time.perf_counter()
        try:
            action()
        except Exception as error:
            report['stages'].append({'stage':name,'ok':False,'seconds':round(time.perf_counter()-started,3),'causes':error_details(error)})
            report['ready']=False
            report['resources_after']=resource_snapshot()
            return report
        report['stages'].append({'stage':name,'ok':True,'seconds':round(time.perf_counter()-started,3)})
    report['ready']=True
    report['resources_after']=resource_snapshot()
    return report


def silent_wav():
    import io,wave
    output=io.BytesIO()
    with wave.open(output,'wb') as f:
        f.setnchannels(1);f.setsampwidth(2);f.setframerate(16000);f.writeframes(bytes(32000))
    return output.getvalue()


def recognition_shape(text, expected):
    # Booleans only: enough to distinguish parser shape/spacing problems from
    # recognition changes, without persisting the recognized sentence.
    compact=lambda t:re.sub(r'[\s,.!?。！？:：]', '',t)
    return {
        'matches_expected_ignoring_spacing_punctuation':compact(text)==compact(expected),
        'deictic_present':bool(re.search(r'그거|그건',text)),
        'named_participant_present':'민수' in text,
        'deictic_topic_particle':bool(re.search(r'그거(?:는|를)',text)),
        'internal_punctuation':bool(re.search(r'[,，:：]',text)),
        'reviewed_egg_present':bool(re.search(r'계란|달걀',text)),
        'native_count_present':bool(re.search(r'하나|둘|셋|넷',text)),
        'count_attached_to_egg':bool(re.search(r'(?:계란|달걀)(?:하나|둘|셋|넷)',text)),
        'count_attached_to_use':bool(re.search(r'(?:하나|둘|셋|넷)(?:더|넣|추가)',text)),
    }


def selected_cases(value):
    if not re.fullmatch(r'[0-9]{1,2}(?:,[0-9]{1,2})*', value):
        raise ValueError('Cases must be comma-separated IDs between 1 and 19')
    cases=[int(x) for x in value.split(',')]
    if len(set(cases))!=len(cases) or any(not 1<=x<=19 for x in cases):
        raise ValueError('Case IDs must be unique and between 1 and 19')
    return cases


LEGACY_TERMS = {'01':['20'],'02':['브로콜리'],'03':['브로콜리'],'04':['식이섬유'],
    '04_small':['식이섬유'],'04_fast':['식이섬유'],'04_noise':['식이섬유'],
    '05':['식이섬유'],'06':['단백질','나트륨'],'07':['두부','새우'],
    '08':['30'],'09':['브로콜리','두부']}
LEGACY_NAMES = sorted(set(LEGACY_TERMS) | {'010','11','12','13','14','15_silence'})


def selected_legacy_cases(value):
    if value == '':
        return LEGACY_NAMES
    names=value.split(',')
    if len(set(names)) != len(names) or any(name not in LEGACY_NAMES for name in names):
        raise ValueError('Unknown or duplicate legacy case')
    return names


def check_followup(ctx, scenario, turn, initial_text, answer_text):
    # Carry the real A13 result forward, then trigger the same end-of-cooking
    # question as the product. A question is mandatory before the new answer.
    _, previous = scenario(ctx, 13, initial_text)
    previous = turn(ctx, previous, action='complete')
    memory = previous['state'].get('conversation_context') or {}
    pending = memory.get('pending_question') or {}
    if pending.get('kind') != 'quantity' or pending.get('ingredient_id') != 4:
        return {'behavior_pass':False,'quantity_question_asked':False,'reason':'expected_quantity_question_missing'}
    response = turn(ctx, previous, answer_text)
    changes = response['state']['capture']['changes']
    passed = (len(changes)==1 and changes[0]['ingredient_id']==4
        and changes[0]['quantity']==1 and changes[0]['unit']=='알'
        and response['state']['capture']['phase']=='review'
        and not response['state']['capture']['unresolved_ingredient']
        and not (response['state'].get('conversation_context') or {}).get('pending_question'))
    return {'behavior_pass':passed,'quantity_question_asked':True,
        'capture':response['state']['capture'],'reason_code':response['reason_code']}


def is_silence_rejection(error):
    return error.__cause__ is None and str(error) in {
        '음성에서 전사할 내용을 찾지 못했습니다. 더 선명한 한국어 음성 파일을 사용해 주세요.',
        '음성에서 확실한 발화를 확인하지 못했습니다. 기존 조건을 유지하고 다시 말씀해 주세요.'}


def run_extra_suite(suite, root, ctx, scenario, turn, transcribe, service_error, guard):
    rows=[]
    if suite == 'followup':
        names=['A13.m4a','A13_followup.m4a']
        texts=[]
        for name in names:
            path=Path('/audio')/name
            started=time.perf_counter()
            row={'file':name,'audio_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'transcribed':False}
            try:
                texts.append(transcribe(path.read_bytes()))
                row['transcribed']=True
            except service_error as error:
                row['error']='speech_service_error'
                row['causes']=error_details(error)
            row['seconds']=round(time.perf_counter()-started,3)
            rows.append(row)
            print(json.dumps(row,ensure_ascii=False),flush=True)
        result=check_followup(ctx,scenario,turn,*texts) if all(r['transcribed'] for r in rows) else {'behavior_pass':False,'reason':'transcription_failed'}
        del texts
        summary={'suite':suite,'total':len(rows),'expected_total':2,'transcribed':sum(r['transcribed'] for r in rows),
            'behavior_pass':int(result['behavior_pass']),'behavior_fail':int(not result['behavior_pass']),
            'flow':result,'scope':'Two actual voice files + synthetic end action and context; no real microphone, DB, TTS or external LLM','isolation':guard}
    else:
        legacy_names=selected_legacy_cases(os.getenv('KINI_LEGACY_CASES',''))
        for stem in legacy_names:
            path=Path('/audio')/(stem+'.m4a')
            started=time.perf_counter()
            row={'file':path.name,'audio_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                'transcribed':False,'expected_silence':stem=='15_silence',
                'check_scope':'term_presence' if stem in LEGACY_TERMS else 'silence_rejection' if stem=='15_silence' else 'transcription_smoke_only'}
            try:
                text=transcribe(path.read_bytes())
                row['transcribed']=True
                if stem in LEGACY_TERMS:
                    row['expected_terms_found']={term:term in text.replace(' ','') for term in LEGACY_TERMS[stem]}
                row['check_pass']=not row['expected_silence'] and all(row.get('expected_terms_found',{}).values())
                if not row['check_pass'] and os.getenv('KINI_AUDIO_SHOW_FAILED_TRANSCRIPTS','0')=='1':
                    print(json.dumps({'local_console_only_failed_transcript':path.name,'text':text},ensure_ascii=False),flush=True)
                del text
            except service_error as error:
                # A generic engine failure must never count as correct silence.
                row['silence_rejected']=row['expected_silence'] and is_silence_rejection(error)
                row['check_pass']=row['silence_rejected']
                row['error_code']=getattr(error,'code',None)
                row['causes']=error_details(error)
            row['seconds']=round(time.perf_counter()-started,3)
            rows.append(row)
            (root/'legacy.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps(row,ensure_ascii=False),flush=True)
        summary={'suite':suite,'total':len(rows),'expected_total':len(legacy_names),'selected_legacy_cases':legacy_names,'full_legacy_set':len(legacy_names)==len(LEGACY_NAMES),
            'transcribed':sum(r['transcribed'] for r in rows),'check_pass':sum(r['check_pass'] for r in rows),
            'check_fail':sum(not r['check_pass'] for r in rows),'semantic_validation_complete':False,
            'scope':'12 keyword checks + 5 speech smoke checks + 1 silence rejection; no intent or nutrition accuracy claim','isolation':guard}
    (root/('followup.json' if suite=='followup' else 'legacy.json')).write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
    (root/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return 0 if summary.get('behavior_fail',summary.get('check_fail',0))==0 else 2


def main():
    # No voice engine or application import occurs before this guard.
    guard = assert_network_isolation()
    cases=selected_cases(os.getenv('KINI_AUDIO_CASES', ','.join(map(str,range(1,20)))))
    show_failed=os.getenv('KINI_AUDIO_SHOW_FAILED_TRANSCRIPTS','0')=='1'
    suite=os.getenv('KINI_AUDIO_SUITE','audio19')
    if suite not in {'audio19','followup','legacy'}:raise ValueError('Unknown audio suite')
    root = Path('/results')
    root.mkdir(exist_ok=True)
    receipt = {'guard': guard, 'platform': sys.platform,
               'dependencies': {k: importlib.metadata.version(k) for k in ['faster-whisper','ctranslate2','onnxruntime','pydantic','av']}}
    (root/'isolation.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
    if receipt['dependencies']['faster-whisper']=='1.2.1' and int(receipt['dependencies']['av'].split('.')[0])>=19:
        print('Incompatible decoder: faster-whisper 1.2.1 requires PyAV below 19 in this checker. Rebuild the image.',flush=True)
        return 3
    sys.path.insert(0,'/src')
    import onnxruntime as ort
    ort.disable_telemetry_events()
    from app.services import local_stt
    transcribe_audio_bytes=local_stt.transcribe_audio_bytes
    from app.services.cooking_dialogue import DialogueRequest, advance
    from app.services.errors import ServiceError

    def turn(ctx, previous=None, text='', action='utterance', interpret=None):
        return advance(ctx, DialogueRequest(request_id='offline-voice-check',purpose='change_tracking',
            action=action if previous else 'start',text=text if previous and action=='utterance' else '',
            state=previous['state'] if previous else None),interpret_capture=interpret)
    # Reuse the exact reviewed scenario function without importing pytest or
    # unrelated Flask/DB fixtures. Only this trusted repository test file is read.
    test = Path('/src/tests/test_cooking_audio_scenarios.py').read_text(encoding='utf-8')
    tree = ast.parse(test)
    constants = next(n for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='SCRIPT' for t in n.targets))
    function = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='scenario')
    namespace={'deepcopy':deepcopy,'turn':turn,'SCRIPT':ast.literal_eval(constants.value)}
    exec(compile(ast.Module(body=[function],type_ignores=[]),'<reviewed-scenario>','exec'),namespace)
    scenario=namespace['scenario']
    receipt['scenario_sha256']=hashlib.sha256(ast.get_source_segment(test,function).encode()).hexdigest()
    receipt['code_sha256']={f:hashlib.sha256((Path('/src/app/services')/f).read_bytes()).hexdigest() for f in ['cooking_capture.py','cooking_context.py','cooking_context_parse.py','cooking_dialogue.py','local_stt.py']}
    (root/'isolation.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
    setup=preflight(local_stt)
    (root/'preflight.json').write_text(json.dumps(setup,indent=2),encoding='utf-8')
    print(json.dumps({'preflight':setup}),flush=True)
    if not setup['ready']:
        print('Setup failed before user recordings; see preflight.json',flush=True)
        return 3
    ctx={'session_id':17,'version':'a'*64,'ingredients':[
        {'ingredient_id':1,'name':'소금','aliases':['소금']},
        {'ingredient_id':2,'name':'설탕','aliases':['설탕']},
        {'ingredient_id':3,'name':'땅콩','aliases':['땅콩']},
        {'ingredient_id':4,'name':'달걀','aliases':['달걀']}],
        'blocked_ids':[3],'participants':[{'id':9,'name':'민수'}],
        'steps':[],'source':{},'recipe_changed':False}
    if suite != 'audio19':
        return run_extra_suite(suite,root,ctx,scenario,turn,transcribe_audio_bytes,ServiceError,guard)
    rows=[]
    for number in cases:
        path=Path('/audio')/f'A{number:02}.m4a'
        if not path.is_file():raise RuntimeError('Missing expected recording')
        started=time.perf_counter()
        row={'file':path.name,'kind':'actual_local_stt_production_vad_synthetic_context','audio_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'transcribed':False,'behavior_pass':False}
        stage='stt'
        try:
            transcript=transcribe_audio_bytes(path.read_bytes())
            row['transcribed']=True
            stage='dialogue'
            passed,response=scenario(ctx,number,transcript)
            row.update(transcribed=True,behavior_pass=passed,reason_code=response['reason_code'],capture=response['state']['capture'])
            if not passed:
                row['recognition_shape']=recognition_shape(transcript,namespace['SCRIPT'][number])
                if show_failed:
                    print(json.dumps({'local_console_only_failed_transcript':path.name,'text':transcript},ensure_ascii=False),flush=True)
            del transcript
        except ServiceError as error:
            row.update(transcribed=False,behavior_pass=False,error='speech_service_error',stage=stage,causes=error_details(error),resources=resource_snapshot(),model_loaded=local_stt._model is not None)
        except Exception as failure:
            row.update(behavior_pass=False,error=type(failure).__name__,stage=stage,causes=error_details(failure),resources=resource_snapshot())
        row['seconds']=round(time.perf_counter()-started,3)
        rows.append(row)
        (root/'audio19.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({k:row[k] for k in ['file','transcribed','behavior_pass','seconds']},ensure_ascii=False),flush=True)
        if 'causes' in row:
            print(json.dumps({'file':path.name,'causes':row['causes'],'resources':row.get('resources',{})}),flush=True)
            fatal_categories={'thread_limit','read_only','permission','onnx_vad','unsupported_cpu'}
            if row.get('stage')=='stt' and any(fatal_categories.intersection(c['categories']) for c in row['causes']):
                failure={'file':path.name,'processed':len(rows),'total_expected':len(cases),'stage':'stt_runtime','causes':row['causes'],'resources':row.get('resources',{})}
                (root/'runtime-failure.json').write_text(json.dumps(failure,indent=2),encoding='utf-8')
                print('STT runtime setup failed; stopped before repeating the same infrastructure error.',flush=True)
                return 3

    summary={'total':len(rows),'selected_cases':cases,'full_recording_set':set(cases)==set(range(1,20)),'behavior_pass':sum(x['behavior_pass'] for x in rows),'behavior_fail':sum(not x['behavior_pass'] for x in rows),'transcription_failed':sum(not x['transcribed'] for x in rows),'behavior_failed_after_transcription':sum(x['transcribed'] and not x['behavior_pass'] for x in rows),'scope':'Synthetic cooking context; no operating DB, microphone or external LLM','isolation':guard}
    (root/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return 0 if summary['behavior_fail']==0 else 2

if __name__=='__main__':
    raise SystemExit(main())
