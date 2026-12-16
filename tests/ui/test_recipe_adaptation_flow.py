"""Real UI/client/API, isolated SQL, simulated culinary model/search."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from urllib.parse import urlsplit
import pytest
from test_lg_kini_contract import db, http, ACCOUNT, PERSON
from test_pre_cooking_substitutions import setup
from test_recipe_adaptation import generic_case
from test_substitution_controls import ui_server


@pytest.mark.parametrize('device,width',[('mobile',390),('fridge',1280)])
def test_choose_preview_and_start_same_draft(ui_server,generic_case,db,device,width,monkeypatch,tmp_path):
    monkeypatch.setenv('KINI_PUBLIC_EVIDENCE_CACHE_FILE',str(tmp_path/'privacy-cache.sqlite'))
    pw=pytest.importorskip('playwright.sync_api')
    client,headers,rid,cache,model,source,target=generic_case
    # Session restore also checks for unidentified objects before cooking.
    db.execute('CREATE TABLE kini_private.fridges(id TEXT, account_id TEXT, latest_objects TEXT)')
    result=client.get('/api/recommendations/'+rid,headers=headers).json
    root=Path(__file__).resolve().parents[2]
    script=(root/'app/static/api_client.js').read_text(encoding='utf-8')
    script+='''
    globalThis.KINI_DB_CONTRACT='lg_kini_v2';
    const originalFactory=KINIAPI.createClient;
    KINIAPI.createClient=options=>{
      const api=originalFactory(options);
      api.restoreSession=async()=>{
        await api.login('synthetic','synthetic-password',ACCOUNT);
        api.state.selected=[PERSON];api.state.result=RESULT;
        return true;
      };
      api.loadInventoryRecipes=async()=>{api.state.inventoryRecipes={status:'ready',data:{catalog_available:false,ready:[],needs_review:[]}};};
      globalThis.__adaptationClient=api;
      return api;
    };'''.replace('ACCOUNT',json.dumps(ACCOUNT)).replace('PERSON',json.dumps(PERSON)).replace('RESULT',json.dumps(result))
    executable=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=str(executable) if executable.exists() else None,headless=True)
        page=browser.new_page(viewport={'width':width,'height':1000})
        errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.route('**/static/api_client.js',lambda route:route.fulfill(body=script,content_type='text/javascript'))
        def api_route(route):
            req=route.request;uri=urlsplit(req.url)
            response=client.open(uri.path+('?' + uri.query if uri.query else ''),method=req.method,
                data=req.post_data,headers={**headers,'Content-Type':'application/json'})
            route.fulfill(status=response.status_code,body=response.data,content_type='application/json')
        page.route('**/api/**',api_route)
        page.goto(ui_server+'/'+device+'#recommend')
        page.locator('body[aria-busy=false]').wait_for()
        page.get_by_role('button',name=source+model.dish+' 조리법 확인',exact=True).click()
        modal=page.get_by_role('dialog')
        modal.get_by_role('button',name='재료를 대체하기',exact=True).click()
        modal.get_by_role('button',name='대체 재료 찾기',exact=True).click()
        modal.get_by_role('button',name=target,exact=True).click()
        modal.get_by_text('변경 전후 영양 · DB 기반 추정',exact=True).wait_for()
        assert modal.get_by_text('AI 제안 분량',exact=False).count()>0
        assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==0
        start=modal.get_by_role('button',name='조리 시작',exact=True)
        pw.expect(start).to_be_enabled()
        assert modal.get_by_role('checkbox').count()==0
        start.click()
        page.wait_for_function("globalThis.__adaptationClient.state.cooking?.status==='active'")
        assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==1
        saved=json.loads(db.execute('SELECT ingredients FROM kini_private.cooking_sessions').fetchone()[0])
        assert saved[0]['name']==target and saved[0]['quantity_g']==70
        assert saved[0]['_pre_cooking_plan']['steps'][0].startswith(target)
        # First lifecycle writes must come from UI controls, including review
        # and meal completion, rather than pre-creating records through APIs.
        page.get_by_role('button',name='조리 완료',exact=True).click()
        page.get_by_role('button',name='확인하고 조리 기록 저장',exact=True).click()
        page.get_by_role('button',name='식사 완료',exact=True).click()
        page.get_by_role('heading',name='식사 기록 완료',exact=True).wait_for()
        assert db.execute('SELECT count(*) FROM kini_private.cooking_sessions').fetchone()[0]==1
        # This SQLite fixture has no measured inventory. Real PG deduction is
        # checked separately by the live rehearsal, without simulating its RPC.
        assert db.execute('SELECT count(*) FROM kini_private.inventory_events').fetchone()[0]==0
        assert page.evaluate('globalThis.__adaptationClient.state.cooking.cooking_review.inventory_pending.length')==2
        assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0]==1
        assert page.evaluate('globalThis.__adaptationClient.state.cooking.status')=='completed'
        assert errors==[]
        browser.close()
