"""Synthetic family and HTTP state in the real mobile/fridge renderer."""
from pathlib import Path
import json
import pytest
from test_substitution_controls import ui_server


def test_fridge_home_microphone_answers_inventory_without_opening_recommendations(ui_server):
    pw = pytest.importorskip('playwright.sync_api')
    script = '''globalThis.KINI_DB_CONTRACT='lg_kini_v2';
    globalThis.KINIAPI={createClient(){
      const state={household:{id:1,members:[{id:1,name:'합성 가족'}]},selected:[],
        session:{role:'owner',expiresAt:Date.now()+100000},result:null,cooking:null,
        dataErrors:[],receipts:[],recentMeals:{status:'idle',records:[]},inventoryRecipes:{status:'idle'},
        inventory:{items:[]},inventoryStatus:'ready',purchasesStatus:'ready'};
      return {state,restoreSession:async()=>false,
        inventoryByVoice:async()=>({answer:'두부는 2팩 남아 있어요. 보관 3일째예요.'})};
    }};'''
    executable = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(executable) if executable.exists() else None, headless=True)
        page = browser.new_page(viewport={'width':1280,'height':900})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/static/api_client.js', lambda route: route.fulfill(body=script, content_type='text/javascript'))
        page.goto(ui_server + '/fridge#home')
        page.locator('body[aria-busy=false]').wait_for()
        page.evaluate('''window.createCookingVoice = config => ({
          display:{phase:'listening'},start(){window.inventoryVoiceConfig=config;},stop(){}
        });''')
        page.get_by_role('button', name='음성 서비스').click()
        page.evaluate('''async () => {
          const config=window.inventoryVoiceConfig;
          config.onTranscript('두부 남아 있어?');
          const result=await config.transport({recording:new Blob(['audio']),signal:new AbortController().signal});
          config.onReply(result.answer);
          config.onStatus('',result.answer,true);
        }''')
        assert page.url.endswith('#home')
        assert page.locator('#voice-nav-reply').is_visible()
        assert '두부는 2팩 남아 있어요. 보관 3일째예요.' in page.locator('#voice-nav-reply').inner_text()
        assert not errors
        browser.close()

@pytest.mark.parametrize('device,width', [('mobile', 390), ('fridge', 1280)])
def test_allergy_notices_follow_selected_diners(ui_server, device, width):
    pw = pytest.importorskip('playwright.sync_api')
    script = '''globalThis.KINI_DB_CONTRACT='lg_kini_v2';
    document.querySelector('#app-shell').dataset.dbLayout='lg_kini';
    globalThis.KINIAPI={createClient(){
      const state={household:{id:1,members:[
        {id:1,name:'가족 가',allergy_status:'none',allergies:[]},
        {id:2,name:'가족 나',allergy_status:'declared',allergies:['새우']}]},
        selected:[1],session:{role:'owner',expiresAt:Date.now()+100000},result:null,
        dataErrors:[],receipts:[],recentMeals:{status:'idle',records:[]},cooking:null,
        inventoryRecipes:{status:'ready',data:{catalog_available:true,ready:[],needs_review:[]}}};
      const menu={recipe_id:'rice',name:'간장밥',can_start_cooking:true,servings:1,
        ingredients:[{name:'간장',quantity_g:10}],steps:['섞는다.'],nutrition_per_serving:{},
        source_preview:{names:['진간장'],snapshot:'a'.repeat(64),label_checks:['진간장']}};
      return {state,restoreSession:async()=>false,loadInventoryRecipes:async()=>state.inventoryRecipes,
        selectMembers(ids){state.selected=ids;state.result=null;},
        recommend:async()=>state.result={status:'recommendations_available',participant_ids:state.selected,
          recommendations:[menu,{...menu,recipe_id:'other',name:'간장볶음밥',source_preview:null}]},
        recipePreparation:async()=>({preparation:{planned_servings:state.selected.length,recipe_servings:1,
          steps:menu.steps,label_checks:['진간장'],lines:[{name:'간장',ingredient_id:'soy',quantity_g:10,
            ingredient_options:[{ingredient_id:'soy',name:'진간장'}]}]}})};
    }};'''
    executable = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(executable) if executable.exists() else None, headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/static/api_client.js', lambda route: route.fulfill(body=script, content_type='text/javascript'))
        page.goto(ui_server + '/' + device + '#recommend')
        page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).click()
        inventory = page.locator('[data-inventory-recipe-results="ready"]')
        for index, allergic in enumerate((False, True, False)):
            if index:
                page.get_by_role('button', name='가족 나', exact=True).click()
            assert ('알레르기' in inventory.inner_text()) == allergic
            page.get_by_role('button', name='맞춤 메뉴 추천받기', exact=True).click()
            for name in ('간장밥', '간장볶음밥'):
                page.get_by_role('button', name=name + ' 조리법 확인', exact=True).click()
                dialog = page.get_by_role('dialog')
                pw.expect(dialog.get_by_role('button', name='이 재료로 조리 시작')).to_be_enabled()
                if allergic:
                    pw.expect(dialog.get_by_text('진간장에 들어가는 성분')).to_be_visible()
                    pw.expect(dialog).to_contain_text('알레르기·혼입 표시')
                else:
                    pw.expect(dialog).to_contain_text('재료와 분량을 확인한 뒤 시작해 주세요.')
                    pw.expect(dialog).not_to_contain_text('알레르기')
                dialog.get_by_role('button', name='닫기', exact=True).click()
        assert errors == []
        browser.close()


@pytest.mark.parametrize('device,width',[('mobile',390),('fridge',1280)])
@pytest.mark.parametrize('preview_mode',[False,True])
@pytest.mark.parametrize('review_only',[False,True])
def test_safe_menu_and_conflicting_menu_keep_distinct_controls(ui_server,device,width,preview_mode,review_only):
    pw=pytest.importorskip('playwright.sync_api')
    facts={'energy_kcal':300,'protein_g':20,'carbohydrate_g':40,'fat_g':7,'sodium_mg':500}
    script='''globalThis.KINI_DB_CONTRACT=PREVIEW_MODE ? 'lg_kini_preview' : 'lg_kini_v2';
    if(PREVIEW_MODE)document.querySelector('#app-shell').dataset.dbLayout='lg_kini';
    globalThis.KINIAPI={createClient(){
      const rows=[{recipe_id:'safe',catalog_recipe_id:'safe',name:'합성 닭고기볶음밥',can_start_cooking:true,allergen_conflicts:[],ingredients:[{ingredient_id:'rice',name:'밥',quantity_g:100}],steps:['볶기'],nutrition_per_serving:FACTS,warnings:[]},
        {recipe_id:'shrimp',catalog_recipe_id:'shrimp',name:'합성 새우볶음밥',can_start_cooking:false,allergen_conflicts:['새우'],ingredients:[{ingredient_id:'shrimp',name:'새우',quantity_g:50}],steps:['볶기'],nutrition_per_serving:FACTS,warnings:[]}];
      const state={household:{id:1,members:[{id:'synthetic-person',name:'합성 가족',allergy_status:'declared',allergies:['새우']}]},selected:['synthetic-person'],
        session:{role:'owner',expiresAt:Date.now()+100000},result:{status:REVIEW_ONLY?'no_safe_recommendation':'recommendations_available',recommendations:REVIEW_ONLY?[]:[rows[0]],allergy_review_candidates:[rows[1]]},
        dataErrors:[],receipts:[],recentMeals:{status:'idle',records:[]},inventoryRecipes:{status:'idle'},cooking:null};
      globalThis.__allergyState=state;
      return {state,restoreSession:async()=>false,clearPreCooking(){state.preCooking=null;},
        loadInventoryRecipes:async()=>{state.inventoryRecipes={status:'ready',data:{catalog_available:false,ready:[],needs_review:[]}};}};
    }};'''.replace('FACTS',json.dumps(facts)).replace('PREVIEW_MODE',str(preview_mode).lower()).replace('REVIEW_ONLY',str(review_only).lower())
    executable=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=str(executable) if executable.exists() else None,headless=True)
        page=browser.new_page(viewport={'width':width,'height':900});errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.route('**/static/api_client.js',lambda route:route.fulfill(body=script,content_type='text/javascript'))
        page.goto(ui_server+'/'+device+'#recommend');page.locator('body[aria-busy=false]').wait_for()
        review=page.locator('[data-testid="allergy-warning-card"]')
        review.get_by_text('알레르기 충돌 재료가 있어 원본으로 조리할 수 없어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요.',exact=True).first.wait_for()
        assert review.get_by_text('알레르기 주의 · 원본 조리 불가',exact=True).is_visible()
        assert page.get_by_role('heading',name='맞춤 메뉴 · 합성 가족').is_visible()
        assert review.get_by_role('button',name='합성 새우볶음밥 조리법 확인').is_visible()
        assert review.get_by_role('button',name='합성 닭고기볶음밥 조리법 확인').count()==0
        if preview_mode:
            assert page.get_by_role('button',name='합성 닭고기볶음밥 조리법 확인').count()==(0 if review_only else 1)
            assert page.get_by_role('button',name='합성 새우볶음밥 조리법 확인').is_visible()
            assert errors==[]
            browser.close();return
        modal=page.get_by_role('dialog')
        if not review_only:
            page.get_by_role('button',name='합성 닭고기볶음밥 조리법 확인').click()
            assert modal.get_by_role('button',name='조리 시작',exact=True).count()==0
            assert modal.locator('details.recipe-ingredients > summary').inner_text() == '재료와 조리 순서'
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
        assert len(page.evaluate('__allergyState.result.recommendations'))==(0 if review_only else 1)
        assert len(page.evaluate('__allergyState.result.allergy_review_candidates'))==1
        assert errors==[]
        browser.close()


@pytest.mark.parametrize('device,width',[('mobile',390),('fridge',1280)])
def test_inventory_menu_enters_separate_replacement_review(ui_server,device,width):
    pw=pytest.importorskip('playwright.sync_api')
    script='''globalThis.KINI_DB_CONTRACT='lg_kini_v2';
    globalThis.KINIAPI={createClient(){
      const menu={recipe_id:'shrimp',catalog_recipe_id:'shrimp',external_id:'shrimp',name:'합성 새우볶음밥',
        can_start_cooking:false,allergen_conflicts:['새우'],ingredients:[{ingredient_id:'shrimp',name:'새우',quantity_g:50}],
        steps:['볶기'],nutrition_per_serving:{energy_kcal:300,protein_g:20,carbohydrate_g:40,fat_g:7,sodium_mg:500},warnings:[]};
      const state={household:{id:1,members:[{id:'synthetic-person',name:'합성 가족',allergy_status:'declared',allergies:['새우']}]},
        selected:['synthetic-person'],session:{role:'owner',expiresAt:Date.now()+100000},result:null,
        dataErrors:[],receipts:[],recentMeals:{status:'idle',records:[]},cooking:null,
        inventoryRecipes:{status:'ready',data:{catalog_available:true,ready:[{...menu,matched:[],missing:[],unverified:[]}],needs_review:[]}}};
      globalThis.__inventoryReviewWrites=0;
      return {state,restoreSession:async()=>false,clearPreCooking(){state.preCooking=null;},
        loadInventoryRecipes:async()=>state.inventoryRecipes,
        publicRecipe:async()=>({item:{...menu,ingredients_text:'새우 50g',missing_cooking_weights:[]},cooking_available:true}),
        recommend:async()=>state.result={status:'no_safe_recommendation',request_id:1,recommendations:[],allergy_review_candidates:[menu]},
        startCooking:async()=>{globalThis.__inventoryReviewWrites++;throw Error('Original cooking must stay blocked');}};
    }};'''
    executable=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser=p.chromium.launch(executable_path=str(executable) if executable.exists() else None,headless=True)
        page=browser.new_page(viewport={'width':width,'height':900});errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.route('**/static/api_client.js',lambda route:route.fulfill(body=script,content_type='text/javascript'))
        page.goto(ui_server+'/'+device+'#recommend');page.locator('body[aria-busy=false]').wait_for()
        page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴',exact=True).click()
        page.get_by_role('button',name='합성 새우볶음밥 조리법 보기').click()
        modal=page.get_by_role('dialog')
        modal.get_by_role('checkbox',name='사용할 재료·분량과 알레르기 조건을 확인했습니다').check()
        modal.get_by_role('button',name='조리 시작',exact=True).click()
        modal.get_by_role('button',name='재료를 대체하기',exact=True).wait_for()
        assert modal.get_by_role('button',name='다른 메뉴 선택하기',exact=True).is_enabled()
        assert modal.get_by_role('button',name='조리 시작',exact=True).count()==0
        assert page.evaluate('__inventoryReviewWrites')==0
        assert errors==[]
        browser.close()
