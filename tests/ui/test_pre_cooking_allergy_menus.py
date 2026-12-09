"""Synthetic family and HTTP state in the real mobile/fridge renderer."""
from pathlib import Path
import json
import pytest
from test_substitution_controls import ui_server

@pytest.mark.parametrize('device,width',[('mobile',390),('fridge',1280)])
@pytest.mark.parametrize('preview_mode',[False,True])
def test_safe_menu_and_conflicting_menu_keep_distinct_controls(ui_server,device,width,preview_mode):
    pw=pytest.importorskip('playwright.sync_api')
    facts={'energy_kcal':300,'protein_g':20,'carbohydrate_g':40,'fat_g':7,'sodium_mg':500}
    script='''globalThis.KINI_DB_CONTRACT=PREVIEW_MODE ? 'lg_kini_preview' : 'lg_kini_v2';
    if(PREVIEW_MODE)document.querySelector('#app-shell').dataset.dbLayout='lg_kini';
    globalThis.KINIAPI={createClient(){
      const rows=[{recipe_id:'safe',catalog_recipe_id:'safe',name:'합성 닭고기볶음밥',can_start_cooking:true,allergen_conflicts:[],ingredients:[{ingredient_id:'rice',name:'밥',quantity_g:100}],steps:['볶기'],nutrition_per_serving:FACTS,warnings:[]},
        {recipe_id:'shrimp',catalog_recipe_id:'shrimp',name:'합성 새우볶음밥',can_start_cooking:false,allergen_conflicts:['새우'],ingredients:[{ingredient_id:'shrimp',name:'새우',quantity_g:50}],steps:['볶기'],nutrition_per_serving:FACTS,warnings:[]}];
      const state={household:{id:1,members:[{id:'synthetic-person',name:'합성 가족',allergy_status:'declared',allergies:['새우']}]},selected:['synthetic-person'],
        session:{role:'owner',expiresAt:Date.now()+100000},result:{status:'recommendations_available',recommendations:rows},
        dataErrors:[],receipts:[],recentMeals:{status:'idle',records:[]},inventoryRecipes:{status:'idle'},cooking:null};
      globalThis.__allergyState=state;
      return {state,restoreSession:async()=>false,clearPreCooking(){state.preCooking=null;},
        loadInventoryRecipes:async()=>{state.inventoryRecipes={status:'ready',data:{catalog_available:false,ready:[],needs_review:[]}};}};
    }};'''.replace('FACTS',json.dumps(facts)).replace('PREVIEW_MODE',str(preview_mode).lower())
    executable=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=str(executable) if executable.exists() else None,headless=True)
        page=browser.new_page(viewport={'width':width,'height':900});errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.route('**/static/api_client.js',lambda route:route.fulfill(body=script,content_type='text/javascript'))
        page.goto(ui_server+'/'+device+'#recommend');page.locator('body[aria-busy=false]').wait_for()
        page.get_by_text('알레르기 충돌 재료가 있어 원본으로 조리할 수 없어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요.',exact=True).wait_for()
        if preview_mode:
            assert page.get_by_role('button',name='합성 닭고기볶음밥 조리법 확인').is_visible()
            assert page.get_by_role('button',name='합성 새우볶음밥 조리법 확인').is_visible()
            assert errors==[]
            browser.close();return
        page.get_by_role('button',name='합성 닭고기볶음밥 조리법 확인').click()
        modal=page.get_by_role('dialog')
        assert modal.get_by_role('button',name='조리 시작',exact=True).is_visible()
        assert modal.get_by_role('button',name='재료·인분 확인하기').is_visible()
        assert modal.get_by_text('실제 사용할 제품의 알레르기 성분표와 교차접촉 표시를 확인해 주세요.', exact=True).is_visible()
        assert modal.get_by_role('button',name='재료를 대체하기').count()==0
        modal.get_by_role('button',name='닫기',exact=True).click()
        page.get_by_role('button',name='합성 새우볶음밥 조리법 확인').click()
        assert modal.get_by_text('참여 가족의 알레르기와 충돌하는 재료가 있어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요.',
                                 exact=True).is_visible()
        assert modal.get_by_role('button',name='재료를 대체하기',exact=True).is_enabled()
        assert modal.get_by_role('button',name='다른 메뉴 선택하기',exact=True).is_enabled()
        assert modal.get_by_role('button',name='조리 시작',exact=True).count()==0
        modal.get_by_role('button',name='다른 메뉴 선택하기',exact=True).click()
        assert page.evaluate('__allergyState.selected')==['synthetic-person']
        assert len(page.evaluate('__allergyState.result.recommendations'))==2
        assert errors==[]
        browser.close()
