"""Synthetic actual-model workflow checks; production HTTP reads only, no business writes."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
import threading
import time
from urllib.parse import quote


class WorkflowChecks:
    def __init__(self):
        from app.services.local_speech_worker import SpeechWorker
        from app.report.sample_data import sample_household,SAMPLE_ACCOUNT_ID
        from app.report.sources import JsonReportSource
        from app.services.ai import call_budget
        self.speech_worker=SpeechWorker();self.source=JsonReportSource(sample_household())
        self.account=SAMPLE_ACCOUNT_ID;self.member=self.source.members(self.account)[0]['id']
        self.reads=0;self.session=None;self.paid=0;self.lock=threading.Lock();self.failures=[]
        self.original_reserve=call_budget.reserve
        from app.services import period_report_ai
        self.report_module=period_report_ai;self.original_report_reserve=period_report_ai.reserve
        def bounded_reserve(*args,**kwargs):
            with self.lock:
                if self.paid>=8:raise RuntimeError('verification_paid_call_cap')
                self.paid+=1
            return self.original_reserve(*args,**kwargs)
        self.bounded_reserve=bounded_reserve;call_budget.reserve=bounded_reserve
        period_report_ai.reserve=bounded_reserve

    def speech(self):
        started=time.perf_counter()
        audio=self.speech_worker.call('speak','다음 조리 단계로 넘어가고 싶어요.',timeout=15)
        text=self.speech_worker.call('transcribe',audio,timeout=15)
        assert isinstance(text,str) and text.strip()
        return {'status':'tts_stt_completed','audio_bytes':len(audio),'transcript_chars':len(text),'ms':round((time.perf_counter()-started)*1000,1)}

    def cooking(self):
        from app.services.cooking_dialogue import DialogueRequest,advance
        from app.services.cooking_dialogue_ai import understand
        context={'session_id':17,'version':'a'*64,'ingredients':[
            {'ingredient_id':1,'name':'두부','aliases':['두부']}],
            'blocked_ids':[],'participants':[],'steps':['두부를 썰어요.','두부를 팬에 넣어요.'],
            'source':{},'recipe_changed':False,'instructions_status':'available'}
        started=time.perf_counter();initial=advance(context,DialogueRequest(request_id='synthetic-workflow',action='start'))
        value=advance(context,DialogueRequest(request_id='synthetic-workflow',action='utterance',
            text='다음 조리 단계로 넘어가고 싶어요.',state=initial['state']),interpret=understand)
        assert value['state']['step_index'] in (0,1)
        return {'status':'step_advanced' if value['state']['step_index']==1 else 'safe_fallback',
            'ms':round((time.perf_counter()-started)*1000,1)}

    def report(self,kind,paid=False):
        from app.report.meal_report_service import build_reports
        writer=self.report_module.RuntimeReportWriter() if paid else None
        started=time.perf_counter();result=build_reports(kind,self.source,self.account,self.member,
            today=date(2026,12,10),writer=writer)
        assert len(result)==1 and result[0]['sections']
        return {'status':'report_ready','ai_status':result[0]['ai']['status'],
            'ai_error':result[0]['ai']['error'],'ms':round((time.perf_counter()-started)*1000,1)}

    def report_and_read(self):
        self.reads+=1;result=self.report('monthly')
        if self.session and self.reads%10==1:
            response=self.session.get('http://127.0.0.1:5101/api/data/inventory',timeout=15)
            result['inventory_http']=response.status_code;response.raise_for_status()
        return result

    def ranking(self):
        from scripts.evaluation.benchmark_isolated_inspector import rules
        from app.services.ai.private_ranking import prepare_payload,apply_selection
        from app.services.ai.runtime_inspector import OllamaPrivacyInspector
        from app.services.ai.langchain_ranker import LangChainRanker
        request={'household_id':12,'participant_ids':[98,99,100,101],'meal_type':'dinner','purchase_allowed':False}
        source=rules(301,'nutrition');started=time.perf_counter()
        payload=prepare_payload(request,deepcopy(source),OllamaPrivacyInspector(timeout=15))
        selection,_=LangChainRanker().rank(payload)
        apply_selection(source,payload,selection)
        return {'status':'validated_model_selection','selected':len(selection['recommendations']),
            'ms':round((time.perf_counter()-started)*1000,1)}

    def catalog(self):
        from scripts.evaluation.benchmark_service_latency import authenticate
        session,_,_,_=authenticate();self.session=session
        response=session.get('http://127.0.0.1:5101/api/data/catalog/recipes?limit=3&offset=0',timeout=15)
        response.raise_for_status();data=response.json();rows=data.get('items',[])
        assert rows,'active catalog is empty'
        detail=session.get('http://127.0.0.1:5101/api/data/catalog/recipes/'+quote(str(rows[0]['id']),safe=''),timeout=15)
        detail.raise_for_status()
        return {'status':'live_catalog_and_detail_read','recipes':len(rows),'catalog_http':response.status_code,'detail_http':detail.status_code}

    def functional(self,emit):
        try:emit({'kind':'workflow_functional','task':'live_catalog','result':self.catalog()})
        except Exception as error:
            self.failures.append('live_catalog');emit({'kind':'workflow_functional','task':'live_catalog','error_type':type(error).__name__})
        try:self.speech_worker.call('warm',None,timeout=15)
        except Exception as error:
            self.failures.append('speech_warm');emit({'kind':'workflow_functional','task':'speech_warm','error_type':type(error).__name__})
        # Cold context changes must prepare with public input before bounded user calls.
        import os,requests
        from app.services.ollama_options import model_memory_options
        with requests.Session() as http:
            http.trust_env=False
            response=http.post('http://127.0.0.1:11436/api/generate',json={
                'model':os.environ['OLLAMA_MODEL'],'stream':False,'keep_alive':-1,
                'options':model_memory_options({'num_ctx':2048,'num_thread':2})},timeout=(1,60),allow_redirects=False)
            response.raise_for_status()
        jobs={'recommendation':self.ranking,'cooking':self.cooking,'speech':self.speech,
              'weekly_ai_report':lambda:self.report('weekly',True)}
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending={name:pool.submit(call) for name,call in jobs.items()}
            for name,task in pending.items():
                try:emit({'kind':'workflow_functional','task':name,'result':task.result()})
                except Exception as error:
                    self.failures.append(name);emit({'kind':'workflow_functional','task':name,'error_type':type(error).__name__})
        try:emit({'kind':'workflow_functional','task':'monthly_ai_report','result':self.report('monthly',True)})
        except Exception as error:
            self.failures.append('monthly_ai_report');emit({'kind':'workflow_functional','task':'monthly_ai_report','error_type':type(error).__name__})
        emit({'kind':'workflow_functional_summary','failed_tasks':self.failures,'paid_attempts':self.paid})

    def close(self):
        self.speech_worker.close()
        if self.session:self.session.close()
        from app.services.ai import call_budget
        call_budget.reserve=self.original_reserve
        self.report_module.reserve=self.original_report_reserve
