"""Real isolated HTTP/API/UI verification. No mocked network or model responses.

Run with Playwright and an SSH loopback tunnel to verify_readonly_server.py.
Private UI captures live outside the repository. Print only aggregate outcomes.
"""
import argparse
import json
from pathlib import Path
import time


def verify(base,output):
    from playwright.sync_api import sync_playwright
    output.mkdir(parents=True,exist_ok=True)
    summary={'mocked_responses':False,'recipe_id':'510','phases':[],'browser_errors':[]}
    def report(phase,**facts):
        row={'phase':phase,**facts};summary['phases'].append(row)
        print(json.dumps(row,ensure_ascii=False),flush=True)
        (output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe')
        context=browser.new_context(viewport={'width':1280,'height':1000})
        bootstrap=context.request.get(base+'/__verification__/session')
        assert bootstrap.status==200
        offset=context.request.get(base+'/__verification__/catalog-page').json()['offset']
        # Seed only the public list cursor; every response still comes from the
        # actual HTTP API/Supabase. Pagination is not part of the AI assertion.
        from urllib.parse import urlsplit,parse_qsl,urlencode,urlunsplit
        def cursor(route):
            parts=urlsplit(route.request.url);query=dict(parse_qsl(parts.query))
            if query.get('offset')=='0':query['offset']=str(offset)
            route.continue_(url=urlunsplit((*parts[:3],urlencode(query),parts.fragment)))
        context.route('**/api/data/catalog/recipes?*',cursor)
        report('public_list_cursor',offset=offset,response_replacement=False)
        page=context.new_page()
        page.add_init_script('''Object.defineProperty(globalThis,'KINIAPI',{
          configurable:true,set(value){Object.defineProperty(globalThis,'KINIAPI',{value,configurable:true});
            const original=value.createClient;value.createClient=function(...args){
              const client=original.apply(this,args);globalThis.__liveClient=client;return client;};}});''')
        responses=[]
        def observed(response):
            if '/api/meal-plans/' not in response.url:return
            try:
                body=response.json();request_body=response.request.post_data_json or {}
                row={'endpoint':response.url.split('/api/')[-1],'stage':request_body.get('stage'),
                    'http':response.status,'status':body.get('status'),
                    'people':len(body.get('adjustments',[])),'candidates':len(body.get('candidates',[]))}
                responses.append((row,body));print(json.dumps(row,ensure_ascii=False),flush=True)
            except Exception: report('response_read_error')
        page.on('response',observed)
        page.on('pageerror',lambda exc:summary['browser_errors'].append(type(exc).__name__))
        page.goto(base+'/#recommend',wait_until='domcontentloaded')
        page.wait_for_function('globalThis.__liveClient?.state.household && !document.querySelector("[data-view=recommend] button.member")?.disabled',timeout=30000)
        group=page.locator('[data-view="recommend"] [aria-label="식사 대상 선택"]')
        people=page.evaluate('globalThis.__liveClient.state.household.members.filter(m=>!/^(QA|합성)/i.test(m.name)).slice(0,2).map(m=>({id:m.id,name:m.name}))')
        assert len(people)==2
        for person in people:group.get_by_role('button',name=person['name'],exact=True).click()
        selected=page.evaluate('globalThis.__liveClient.state.selected.length')
        assert selected==2
        report('actual_family_loaded',selected_people=selected,
            qa_profiles_selected=False,
            profile_measurements_present=page.evaluate('globalThis.__liveClient.state.household.members.filter(m=>m.height_cm&&m.weight_kg).length'))
        target=page.get_by_role('button',name='냉토마토파스타 조리법 보기',exact=True)
        for turn in range(60):
            if target.count():break
            next_button=page.get_by_role('button',name='다음 레시피',exact=True)
            if not next_button.count() or next_button.is_disabled():raise RuntimeError('recipe_not_reachable')
            with page.expect_response(lambda r:'/api/data/catalog/recipes?' in r.url,timeout=15000):next_button.click()
            page.wait_for_function('!document.querySelector("[data-view=recommend] button.member")?.disabled')
            if turn%5==4:report('catalog_navigation',pages=turn+1)
        assert target.count()==1
        target.click()
        dialog=page.get_by_role('dialog');dialog.wait_for(state='visible')
        dialog.get_by_role('button',name='가족별 조정안 만들기',exact=True).click()
        page.wait_for_function('!document.querySelector("#scenario-dialog button.outline")?.disabled',timeout=45000)
        page.wait_for_timeout(100)
        family=next((body for row,body in reversed(responses) if row['endpoint'].endswith('adjustments')),None)
        if not family:raise RuntimeError('family_response_missing')
        report('family_adjustment_result',status=family.get('status'),people=len(family.get('adjustments',[])),
            bmi_pending_people=sum('bmi_information_pending' in p.get('tags',[]) for p in family.get('adjustments',[])),
            actions=sum(len(p['actions']) for p in family.get('adjustments',[])))
        page.screenshot(path=str(output/'pc-family.png'),full_page=True)
        dialog.get_by_label('검색형 대체 영양 목표').select_option('higher_protein')
        started=time.monotonic()
        dialog.get_by_role('button',name='검색으로 대체 재료 찾기',exact=True).click()
        page.wait_for_function('!document.querySelector("#scenario-dialog button.outline")?.disabled',timeout=180000)
        page.wait_for_timeout(100)
        discovery=page.evaluate('globalThis.__liveClient.state.mealAssistance?.discovery')
        report('discovery_screen',status=(discovery or {}).get('status'),
            candidates=len((discovery or {}).get('candidates',[])),elapsed_ms=round((time.monotonic()-started)*1000),
            source_links=dialog.locator('a[target="_blank"]').count())
        if discovery:
            report('candidate_validation',all_confirm_only=all(c.get('requires_confirmation') and not c.get('can_auto_apply') for c in discovery.get('candidates',[])),
                all_have_combination_support=all(c.get('combination_support',{}).get('supported') for c in discovery.get('candidates',[])),
                catalog_leads=sum(len(c.get('catalog_matches',[])) for c in discovery.get('candidates',[])))
        if discovery and discovery.get('candidates'):
            candidate=discovery['candidates'][0]
            heading=dialog.get_by_role('heading',name=candidate['source_term']+' → '+candidate['target_term'],exact=True)
            heading.scroll_into_view_if_needed();assert heading.is_visible()
            dialog.get_by_role('button',name='실제 식품·분량 선택',exact=True).first.click()
            source=dialog.get_by_label('기존 DB 식품',exact=True).first
            source.wait_for()
            if source.locator('option').count()<2:
                dialog.get_by_label('기존 식품 DB 검색어',exact=True).first.fill('파스타')
                dialog.get_by_role('button',name='실제 식품·분량 선택',exact=True).first.click()
                page.wait_for_function('!document.querySelector("#scenario-dialog button.outline")?.disabled',timeout=20000)
                source=dialog.get_by_label('기존 DB 식품',exact=True).first
            assert source.locator('option').count()>1,'source_food_identity_not_available'
            source.select_option(index=1)
            dialog.get_by_label('대체 DB 식품',exact=True).first.select_option(index=1)
            dialog.get_by_label('기존 개인 사용량(g)',exact=True).first.fill('100')
            dialog.get_by_label('대체 개인 사용량(g)',exact=True).first.fill('150')
            dialog.get_by_label('실제 식품·제품과 개인 1회 사용량을 확인했습니다',exact=True).first.check()
            dialog.get_by_role('button',name='선택한 분량으로 영양·제약 재계산',exact=True).first.click()
            dialog.get_by_role('heading',name='선택한 개인 사용량의 영양 차이',exact=True).wait_for(timeout=20000)
            preview=page.evaluate('globalThis.__liveClient.state.mealAssistance.discovery.candidates[0].preview_result')
            assert preview['status']=='substitution_preview'
            assert len(preview['participant_checks'])==2
            report('selected_portion_preview',status=preview['status'],people=2,
                nutrition_values=sum(v is not None for v in preview['nutrition_change'].values()),
                goal_direction_met=preview['goal_direction_met'],can_auto_apply=preview['can_auto_apply'],
                portion_input='tester_entered_100g_150g_no_db_write')
        dialog.screenshot(path=str(output/'pc-substitutions.png'))
        page.set_viewport_size({'width':390,'height':844})
        # A modal deliberately blocks pointer clicks on the shell beneath it.
        # Trigger the existing device switch for responsive inspection while
        # retaining the exact real result, without repeating paid AI requests.
        page.locator('[data-device-choice="mobile"]').evaluate('(node)=>node.click()')
        if discovery and discovery.get('candidates'):
            heading.scroll_into_view_if_needed();assert heading.is_visible()
        dialog.screenshot(path=str(output/'mobile-substitutions.png'))
        report('responsive_view',width=390,dialog_visible=dialog.is_visible(),
            dialog_fits=dialog.bounding_box()['width']<=390,
            horizontal_overflow=page.evaluate('document.documentElement.scrollWidth>innerWidth'))
        session=context.request.get(base+'/api/auth/session').json()
        ids=page.evaluate('globalThis.__liveClient.state.selected')
        body={'household_id':session['household_id'],'participant_ids':ids,'catalog_recipe_id':'510'}
        no_auth=context.request.post(base+'/api/meal-plans/adjustments',data=body)
        foreign=context.request.post(base+'/api/meal-plans/adjustments',data={**body,'household_id':session['household_id']+999999},
            headers={'Authorization':'Bearer '+session['access_token']})
        report('identity_boundary',missing_token=no_auth.status,foreign_household=foreign.status)
        summary['success']=bool(family.get('status')=='adjustments_proposed' and len(family.get('adjustments',[]))==2
            and discovery and discovery.get('candidates') and not summary['browser_errors'])
        report('final',success=summary['success'],browser_error_count=len(summary['browser_errors']))
        browser.close()
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--base',default='http://127.0.0.1:15124')
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    verify(args.base,args.output)
