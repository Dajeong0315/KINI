"""Real renderer with isolated stub API; no production DB or external AI."""
from pathlib import Path
import json
import pytest
from test_substitution_controls import ui_server


@pytest.mark.parametrize('device,width', [('mobile',390),('fridge',1280)])
@pytest.mark.parametrize('cuisine,label', [('western','양식'),('chinese','중식'),('japanese','일식')])
def test_cuisine_confirmation_and_purchase_default(ui_server, device, width, cuisine, label):
    pw = pytest.importorskip('playwright.sync_api')
    script = r'''globalThis.KINI_DB_CONTRACT='lg_kini_v2';
    globalThis.KINIAPI={createClient(){
      const state={household:{id:'one',members:[{id:'member',name:'테스트 가족',allergy_status:'none',allergies:[]}]},
        selected:['member'],session:{role:'owner',expiresAt:Date.now()+100000},
        result:{request_id:'request',status:'recommendations_available',recommendations:[{recipe_id:'safe',catalog_recipe_id:'safe',name:'콩 요리',can_start_cooking:true,allergen_conflicts:[],ingredients:[],steps:[],nutrition_per_serving:{energy_kcal:200,protein_g:20,carbohydrate_g:20,fat_g:4,sodium_mg:50},warnings:[]}],allergy_review_candidates:[],warnings:[]},
        dataErrors:[],receipts:[],recentMeals:{status:'idle',records:[]},inventoryRecipes:{status:'idle'},cooking:null};
      globalThis.cuisineRequests=[];
      return {state,restoreSession:async()=>false,clearPreCooking(){},invalidate(){},
        loadInventoryRecipes:async()=>{state.inventoryRecipes={status:'ready',data:{catalog_available:false,ready:[],needs_review:[]}};},
        refineRecommendation:async()=>({status:'conditions_proposed',changed_fields:['cuisine'],message:'변경안을 확인해 주세요.',conditions:{
          meal_type:'dinner',cook_time_limit_minutes:30,purchase_allowed:false,cuisine:CUISINE,desired_menu:null,
          required_ingredients:[],featured_ingredients:[],excluded_ingredients:[],nutrition_focus:[],ingredient_preferences:[]}}),
        recommend:async conditions=>{cuisineRequests.push(structuredClone(conditions));state.result={...state.result,request_id:'next'};return state.result;}};
    }};'''.replace('CUISINE',json.dumps(cuisine))
    with pw.sync_playwright() as p:
        executable=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        browser=p.chromium.launch(executable_path=str(executable) if executable.exists() else None,headless=True)
        page=browser.new_page(viewport={'width':width,'height':900})
        page.set_default_timeout(5000)
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.route('**/static/api_client.js',lambda route:route.fulfill(body=script,content_type='text/javascript'))
        page.goto(ui_server+'/'+device+'#recommend')
        page.locator('body[aria-busy=false]').wait_for()
        assert not errors
        assert not page.get_by_role('checkbox',name='부족한 재료 구매 가능').is_checked()
        page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
        page.get_by_role('textbox',name='바꾸고 싶은 점').fill(label+'으로 추천해줘')
        page.get_by_role('button',name='KINI와 조건 조정',exact=True).click()
        page.get_by_text(label+' 위주로 바꿀게요.',exact=True).wait_for()
        assert page.evaluate('cuisineRequests.length') == 0
        page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).click()
        page.wait_for_function('cuisineRequests.length === 1')
        assert page.evaluate('cuisineRequests[0].cuisine') == cuisine
        assert page.evaluate('cuisineRequests[0].purchase_allowed') is False
        assert not errors
        browser.close()
