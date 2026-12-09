"""Browser + actual API/PostgreSQL verification against the disposable server only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo


def run(base,out,require_live_model=False,verify_local_speech=False,required_product_reference=None,browser_through_meal=False):
    import requests
    from playwright.sync_api import sync_playwright
    parsed=urlsplit(base)
    if parsed.scheme!='http' or parsed.hostname!='127.0.0.1' or not parsed.port:
        raise ValueError('Only the disposable loopback server is accepted')
    out.mkdir(parents=True,exist_ok=True)
    http=requests.Session();http.trust_env=False
    def request(method,path,body=None,*,auth=True):
        response=http.request(method,base+path,json=body,headers=headers if auth else {},timeout=100)
        return response,response.json()
    state=http.get(base+'/__verification/state',timeout=10).json()
    assert state['scope']=='real_public_snapshot_and_model_isolated_postgres_synthetic_household'
    if require_live_model:
        assert state['model_mode']=='live' and state['captured_model_replays']==0
        assert state['actual_model_calls']==0
    login=http.post(base+'/api/auth/login',json={'login_name':'isolated-adaptation','password':'isolated-adaptation-only-password'},timeout=20)
    assert login.status_code==200
    headers={'Authorization':'Bearer '+login.json()['access_token']}
    report={'scope':state['scope'],'snapshot_sha256':state['public_snapshot_sha256'],
        'verification_form_bindings':state.get('verification_form_bindings',[]),'checks':[],
        'browser_through_meal':browser_through_meal,'browser_requests':[]}
    def save():
        (out/'end-to-end-result.json').write_text(json.dumps(report,ensure_ascii=True,indent=2,default=str),encoding='utf-8')
    def check(name,condition):
        assert condition,name
        report['checks'].append(name);save();print(name,flush=True)
    before=http.get(base+'/__verification/database',timeout=60).json()
    check('no_session_outflow_or_meal_before_start',all(not before[k] for k in ('cooking_sessions','inventory_events','meals')))
    initial_stock={r['ingredient_id']:Decimal(r['quantity']) for r in before['inventory_items']}
    source_before=before['public_source']
    script=http.get(base+'/static/api_client.js',timeout=60).text
    script+='''
      const originalFactory=KINIAPI.createClient;
      KINIAPI.createClient=options=>{
        const api=originalFactory(options);
        api.restoreSession=async()=>{
          await api.login('isolated-adaptation','isolated-adaptation-only-password',FIXTURE.account_id);
          api.state.selected=[FIXTURE.member_id];api.state.result=FIXTURE.recommendation;
          api.state.inventoryRecipes={status:'ready',data:{catalog_available:false,ready:[],needs_review:[]}};
          return true;
        };
        globalThis.__adaptationClient=api;return api;
      };'''.replace('FIXTURE',json.dumps(state))
    with sync_playwright() as p:
        chrome=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        browser=p.chromium.launch(executable_path=str(chrome) if chrome.exists() else None,headless=True)
        page=browser.new_page(viewport={'width':390,'height':1000})
        page.set_default_timeout(15000)
        # Static files traverse a verification SSH tunnel. This navigation wait
        # does not change frontend API deadlines or provider/model timeouts.
        page.set_default_navigation_timeout(120000)
        errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
        pending={}
        page.on('request',lambda req:pending.update({req:time.monotonic()}))
        def timing(req):
            started=pending.pop(req,None)
            if started is not None and urlsplit(req.url).path.startswith('/api/'):
                response=req.response()
                report['browser_requests'].append({'path':urlsplit(req.url).path,'method':req.method,
                    'elapsed_ms':round((time.monotonic()-started)*1000,2),
                    'status':response.status if response else None,'failure':req.failure})
                save()
        page.on('requestfinished',timing);page.on('requestfailed',timing)
        def record_failure(response):
            if response.status>=400 and '/api/' in response.url:
                try:report['last_api_failure']={'status':response.status,'body':response.json()};save()
                except Exception:pass
        page.on('response',record_failure)
        # Only restore the test session/selected menu. Network APIs and the
        # client implementation are real; no food/model/SQL response stubbing.
        page.route('**/static/api_client.js',lambda route:route.fulfill(body=script,content_type='text/javascript'))
        try:
            page.goto(base+'/mobile#recommend')
            page.locator('body[aria-busy=false]').wait_for(timeout=60000)
            page.get_by_role('button',name=state['source_name']+' 조리법 확인',exact=True).click()
            modal=page.get_by_role('dialog')
            modal.get_by_role('button',name='재료를 대체하기',exact=True).click()
            modal.get_by_label('대체할 재료',exact=True).select_option(state['source_ingredient_id'])
            modal.get_by_role('button',name='대체 재료 찾기',exact=True).click()
            modal.get_by_role('button',name=re.compile(re.escape(state['target_allergy']))).first.click()
            choices=state.get('verification_food_choices',{'물':'water-tap-usda-173647'})
            if choices:
                for food,code in choices.items():
                    select=modal.get_by_label(food+'의 실제 종류·제품을 선택해 주세요.',exact=True)
                    select.wait_for()
                    select.select_option(code)
                check('food_identity_question_before_paid_adaptation',http.get(base+'/__verification/state',timeout=10).json()['actual_model_calls']==0)
                modal.get_by_role('button',name='이 식품으로 레시피 보기',exact=True).click()
            modal.get_by_text('변경 전후 영양 · DB 기반 추정',exact=True).wait_for(timeout=16*40000)
            page.locator('body[aria-busy=false]').wait_for()
            plan=page.evaluate('globalThis.__adaptationClient.state.preCooking.preview')
            report['preview']=plan;save()
            products=[]
            for code in required_product_reference or []:
                line=next(i for i in plan['ingredients'] if i.get('nutrition_reference',{}).get('reference_code')==code)
                products.append({'reference_code':code,'ingredient_id':line['ingredient_id'],
                    'quantity_g':line['quantity_g'],'reference':line['nutrition_reference']})
                if line.get('original_name')!=line['name']:
                    check('changed_product_form_quantity_is_ai_proposal',line['quantity_basis']=='ai_adjustment')
            report['selected_products']=products
            if products:check('new_manufacturer_product_is_in_modified_recipe',True)
            check('actual_model_created_complete_recipe',bool(plan['adaptation']) and all(i['quantity_g']>0 for i in plan['ingredients']))
            if choices.get('물')=='water-tap-usda-173647':
                water=next(i for i in plan['ingredients'] if i['ingredient_id']=='ingredient:plain-water')
                check('water_reference_is_usda_tap_not_assumed_zero',water['nutrition_reference']['food_id']=='173647' and plan['nutrition_catalog']['ingredient:plain-water']['sodium_mg']==4)
            aliases={'energy_kcal':'열량_kcal','protein_g':'단백질_g','carbohydrate_g':'탄수화물_g','fat_g':'지방_g','sodium_mg':'나트륨_mg'}
            independent={}
            for nutrient,local in aliases.items():
                total=Decimal(0)
                for line in plan['ingredients']:
                    food=plan['nutrition_catalog'][line['ingredient_id']]
                    amount=food.get(nutrient,food.get(local));basis=food.get('basis_amount',food.get('기준량'))
                    assert amount is not None and basis is not None
                    total+=Decimal(str(amount))*Decimal(str(line['quantity_g']))/Decimal(str(basis))
                independent[nutrient]=float(total)
                assert abs(float(total)-plan['nutrition_comparison']['after']['total'][nutrient])<0.00011
            report['independent_total_nutrition']=independent
            check('independent_db_grams_nutrition_matches_preview',True)
            if plan['adaptation'].get('source_unquantified_foods'):
                check('unquantified_original_nutrition_remains_unknown',plan['nutrition_comparison']['before']['per_serving']['sodium_mg'] is None)
            page.screenshot(path=str(out/'actual-modified-recipe-mobile.png'),full_page=True)
            body={'recommendation_request_id':state['request_id'],'recipe_id':state['source_recipe_id'],
                'confirmed':True,'confirmation_token':plan['confirmation_token']}
            http.post(base+'/__verification/check-profiles',json={'target_conflict':True},timeout=10).raise_for_status()
            blocked,_=request('POST','/api/cooking-sessions',body)
            check('latest_profile_conflict_blocks_real_start',blocked.status_code==400)
            http.post(base+'/__verification/check-profiles',json={'target_conflict':False},timeout=10).raise_for_status()
            if products and state.get('product_test_allergy'):
                http.post(base+'/__verification/check-profiles',json={'product_conflict':True},timeout=10).raise_for_status()
                blocked,_=request('POST','/api/cooking-sessions',body)
                check('retained_product_allergen_blocks_real_start',blocked.status_code==400)
                http.post(base+'/__verification/check-profiles',json={'product_conflict':False},timeout=10).raise_for_status()
            def start(_):
                response=requests.post(base+'/api/cooking-sessions',json=body,headers=headers,timeout=60)
                return response.status_code,response.json()
            if browser_through_meal:
                with page.expect_response(lambda r:urlsplit(r.url).path=='/api/cooking-sessions' and r.request.method=='POST') as received:
                    modal.get_by_role('button',name='조리 시작',exact=True).click()
                assert received.value.status==201,received.value.text()
                session=received.value.json()
                check('browser_start_created_modified_session',True)
            else:
                with ThreadPoolExecutor(max_workers=2) as workers:started=list(workers.map(start,range(2)))
                check('concurrent_start_creates_one_session',all(code==201 for code,_ in started) and len({r['id'] for _,r in started})==1)
                session=started[0][1]
            sid=session['id'];report['session']=session;save()
            check('started_steps_and_nutrition_match_modified_recipe',session['steps']==plan['steps'] and session['nutrition_per_serving']==plan['nutrition_per_serving'])
            if not browser_through_meal:modal.get_by_role('button',name='조리 시작',exact=True).click()
            page.wait_for_function("globalThis.__adaptationClient.state.cooking?.status==='active'")
            page.screenshot(path=str(out/'actual-cooking-mobile.png'),full_page=True)
            check('browser_start_reuses_same_modified_session',page.evaluate('globalThis.__adaptationClient.state.cooking.id')==sid)
            if browser_through_meal:
                with ThreadPoolExecutor(max_workers=2) as workers:started=list(workers.map(start,range(2)))
                check('concurrent_start_retries_reuse_browser_session',all(code==201 and r['id']==sid for code,r in started))
                # Normal lifecycle mutations must originate from actual UI
                # clicks. API retries below only repeat already saved requests.
                page.get_by_role('button',name='조리 완료',exact=True).click()
                page.get_by_role('button',name='확인하고 조리 기록 저장',exact=True).wait_for()
                report['dialogue']={'state':page.evaluate('globalThis.__adaptationClient.state.cookingDialogue')}
                page.screenshot(path=str(out/'actual-cooking-review-mobile.png'),full_page=True)
                with page.expect_response(lambda r:urlsplit(r.url).path==f'/api/cooking-sessions/{sid}/review' and r.request.method=='POST') as received:
                    page.get_by_role('button',name='확인하고 조리 기록 저장',exact=True).click()
                assert received.value.status==200,received.value.text()
                review_body=received.value.request.post_data_json
                report['review']=received.value.json();save()
                page.get_by_role('button',name='식사 완료',exact=True).wait_for()
                check('browser_review_saved_modified_usage',True)
                with page.expect_response(lambda r:urlsplit(r.url).path==f'/api/cooking-sessions/{sid}/eat' and r.request.method=='POST') as received:
                    page.get_by_role('button',name='식사 완료',exact=True).click()
                assert received.value.status==201,received.value.text()
                meal_body=received.value.request.post_data_json
                browser_meal=received.value.json()
                page.get_by_role('heading',name='식사 기록 완료',exact=True).wait_for()
                page.screenshot(path=str(out/'actual-meal-saved-mobile.png'),full_page=True)
                check('browser_meal_saved_without_api_transport_recovery',
                    page.evaluate('globalThis.__adaptationClient.state.cooking.status')=='completed')
            check('browser_has_no_javascript_errors',not errors)
        except Exception:
            page.screenshot(path=str(out/'browser-failure.png'),full_page=True)
            report['browser_error']=page.locator('body').inner_text()[-6000:];save()
            raise
        finally:browser.close()
    if verify_local_speech:
        import base64
        text=next(step for step in plan['steps'] if state['target_allergy'] in step)
        response,spoken=request('POST','/api/recommendations/speech',{'request_id':state['request_id'],'text':text})
        assert response.status_code==200,spoken
        wav=base64.b64decode(spoken['audio_base64'],validate=True)
        assert wav[:4]==b'RIFF' and wav[8:12]==b'WAVE'
        (out/'synthetic-modified-step.wav').write_bytes(wav)
        response=http.post(base+'/api/recommendations/transcribe',params={'request_id':state['request_id']},
            data=wav,headers={**headers,'Content-Type':'audio/wav'},timeout=60)
        assert response.status_code==200,response.text
        transcript=response.json()['transcript']
        report['local_speech']={'scope':'synthetic_audio_real_local_tts_stt_not_physical_microphone',
            'instruction':text,'transcript':transcript,'wav_bytes':len(wav)}
        check('local_speech_roundtrip_uses_modified_food',state['target_allergy'] in transcript and state['source_allergy'] not in transcript)
    path='/api/cooking-sessions/'+sid
    if not browser_through_meal:
        response,dialogue=request('POST',path+'/dialogue',{'request_id':'verify-start','purpose':'change_tracking','action':'start'})
        assert response.status_code==200,dialogue
        response,dialogue=request('POST',path+'/dialogue',{'request_id':'verify-end','purpose':'change_tracking','action':'complete','state':dialogue['state']})
        assert response.status_code==200,dialogue
        report['dialogue']=dialogue;save()
        review_body={'confirmed':True,'request_id':str(uuid4()),'context_version':dialogue['state']['context_version'],'capture':dialogue['state']['capture']}
    def review(_):
        r=requests.post(base+path+'/review',json=review_body,headers=headers,timeout=60)
        return r.status_code,r.json()
    with ThreadPoolExecutor(max_workers=2) as workers:reviews=list(workers.map(review,range(2)))
    check('concurrent_cooking_review_deducts_once',all(code==200 for code,_ in reviews))
    report['review']=reviews[0][1];save()
    db=http.get(base+'/__verification/database',timeout=60).json()
    check('one_outflow_event_for_modified_ingredients',len(db['inventory_events'])==1)
    after_stock={r['ingredient_id']:Decimal(r['quantity']) for r in db['inventory_items']}
    usage={i['ingredient_id']:Decimal(str(i['quantity_g'])) for i in report['review']['review']['usage']}
    check('actual_postgres_stock_matches_modified_usage',all(after_stock[iid]==amount-usage.get(iid,Decimal(0)) for iid,amount in initial_stock.items()))
    check('removed_allergen_stock_is_untouched',after_stock[state['source_ingredient_id']]==initial_stock[state['source_ingredient_id']])
    if not browser_through_meal:meal_body={'confirmed':True,'request_id':str(uuid4()),'eaten_at':datetime.now(ZoneInfo('Asia/Seoul')).isoformat()}
    def eat(_):
        r=requests.post(base+path+'/eat',json=meal_body,headers=headers,timeout=60)
        return r.status_code,r.json()
    with ThreadPoolExecutor(max_workers=2) as workers:meals=list(workers.map(eat,range(2)))
    check('concurrent_meal_save_is_idempotent',all(code==201 for code,_ in meals) and len({tuple(r['record_ids']) for _,r in meals})==1)
    if browser_through_meal:check('meal_retries_match_browser_saved_record',all(r['record_ids']==browser_meal['record_ids'] for _,r in meals))
    record_id=meals[0][1]['record_ids'][0]
    response,record=request('GET','/api/meal-records/'+record_id)
    assert response.status_code==200,record
    report['meal']=record;save()
    check('saved_meal_nutrition_matches_modified_recipe',all(abs(record['nutrition_totals'][k]-plan['nutrition_per_serving'][k])<0.00011 for k in aliases))
    db=http.get(base+'/__verification/database',timeout=60).json()
    check('one_session_one_outflow_one_meal',all(len(db[k])==1 for k in ('cooking_sessions','inventory_events','meals')))
    check('public_source_recipe_was_not_overwritten',db['public_source']==source_before)
    check('public_ingredient_nutrition_catalog_unchanged',
        before['public_ingredient_count']==db['public_ingredient_count'] and before['public_ingredient_sha256']==db['public_ingredient_sha256'])
    report['public_ingredient_catalog']={'count':db['public_ingredient_count'],
        'before_sha256':before['public_ingredient_sha256'],'after_sha256':db['public_ingredient_sha256']}
    if report['selected_products']:
        stored=db['cooking_sessions'][0]['ingredients']
        if isinstance(stored,str):stored=json.loads(stored)
        snapshots=stored[0]['_pre_cooking_plan']['food_catalog_snapshots']
        check('manufacturer_product_snapshot_survives_meal_save',all(
            snapshots[p['ingredient_id']]['_food_reference']['reference_code']==p['reference_code']
            and snapshots[p['ingredient_id']]['nutrition']==plan['nutrition_catalog'][p['ingredient_id']]
            for p in report['selected_products']))
    final_state=http.get(base+'/__verification/state',timeout=10).json()
    if require_live_model:
        check('fresh_live_model_call_without_output_replay',final_state['model_mode']=='live'
            and final_state['actual_model_calls']==1 and final_state['captured_model_replays']==0)
    report.update(status='passed',actual_model_calls=final_state['actual_model_calls'],
        model_mode=final_state.get('model_mode','live'),captured_model_replays=final_state.get('captured_model_replays',0),
        limits=['synthetic household and measured-stock fixture','actual public catalog snapshot; model mode recorded separately','text cooking controls, no physical microphone or food preparation'])
    save();print(json.dumps({'status':'passed','checks':len(report['checks']),'actual_model_calls':report['actual_model_calls']}),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base-url',required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--require-live-model',action='store_true',help='Reject replay mode and require exactly one new model call')
    p.add_argument('--verify-local-speech',action='store_true',help='Round-trip one modified step through real local TTS/STT with synthetic audio')
    p.add_argument('--require-product-reference',action='append',help='Require this exact manufacturer reference in the final plan and stored session')
    p.add_argument('--browser-through-meal',action='store_true',help='Require UI clicks for first start, review and meal save; API calls only repeat saved requests')
    args=p.parse_args();run(args.base_url.rstrip('/'),args.out,args.require_live_model,args.verify_local_speech,args.require_product_reference,args.browser_through_meal)
