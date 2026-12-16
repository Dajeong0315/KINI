"""Real renderer regression with isolated API replies; no service or data writes."""
from pathlib import Path
import pytest
from test_substitution_controls import ui_server


@pytest.mark.parametrize('width', [390, 1280])
def test_external_servings_visible_required_and_preserved_during_lookup(ui_server, width):
    pw = pytest.importorskip('playwright.sync_api')
    script = r'''globalThis.KINI_DB_CONTRACT='lg_kini_v2';
    globalThis.lookupFood=false;globalThis.externalSaves=[];globalThis.suggestion=200;
    globalThis.KINIAPI={createClient(){
      const state={household:{id:'house',members:[{id:'mom',name:'엄마'},{id:'son',name:'아들'}]},selected:[],
        session:{role:'owner',expiresAt:Date.now()+100000},dataErrors:[],receipts:[],
        recentMeals:{status:'idle',records:[]},inventoryRecipes:{status:'idle'}};
      const food={food_id:'food',release_id:'release',name:'테스트 음식',category:'요리',basis_amount:100,basis_unit:'g',basis_estimated:true,nutrition:{energy_kcal:280}};
      return {state,restoreSession:async()=>false,clearPreCooking(){},invalidate(){},
        loadReports:async()=>{},newExternalMealId:()=> 'request',
        externalMealNutrition:async()=>({foods:lookupFood?[food]:[],selected:lookupFood?food:null,
          nutrition_storage_available:true,suggested_amount:lookupFood?suggestion:null}),
        saveExternalMeal:async data=>{externalSaves.push(structuredClone(data));throw Error('테스트 저장 중단');}};
    }};'''
    with pw.sync_playwright() as p:
        executable = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        browser = p.chromium.launch(executable_path=str(executable) if executable.exists() else None, headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/static/api_client.js', lambda route: route.fulfill(body=script, content_type='text/javascript'))
        page.goto(ui_server+'/mobile#report')
        page.locator('body[aria-busy=false]').wait_for()
        page.get_by_role('button', name='외식 기록', exact=True).click()
        page.get_by_role('button', name='메뉴 이름 입력', exact=True).click()
        dialog = page.get_by_role('dialog', name='외식 기록', exact=True)
        dialog.get_by_label('메뉴 이름', exact=True).fill('테스트 음식')
        dialog.get_by_role('checkbox', name='엄마', exact=True).check()
        required = dialog.get_by_role('spinbutton', name='엄마 · 먹은 인분 (필수)', exact=True)
        required.wait_for(state='visible')
        assert required.input_value() == '1'
        required.fill('')
        assert required.evaluate('(input)=>input.required && input.validity.valueMissing')
        assert dialog.locator('details').evaluate('(details)=>details.open')
        dialog.get_by_role('button', name='외식 기록 저장', exact=True).click()
        assert page.evaluate('externalSaves.length') == 0  # Native required validation blocks submission.
        required.fill('0')
        assert required.evaluate('(input)=>input.validity.rangeUnderflow')
        required.fill('1.25')
        page.evaluate('lookupFood=true')
        dialog.get_by_role('button', name='영양 정보 찾기', exact=True).click()
        dialog.get_by_text('약 700 kcal', exact=True).wait_for()
        dialog.get_by_text('영양 기준 · 테스트 음식 · 100g당 280 kcal', exact=True).wait_for()
        assert '추정' not in dialog.inner_text()
        assert '추정' not in dialog.locator('option[value="0"]').last.inner_text()
        assert required.input_value() == '1.25'
        required.fill('26')
        assert required.evaluate('(input)=>input.validity.customError')
        dialog.get_by_role('button', name='외식 기록 저장', exact=True).click()
        assert page.evaluate('externalSaves.length') == 0
        required.fill('1.25')
        son = dialog.get_by_role('checkbox', name='아들', exact=True)
        son.check()
        assert dialog.get_by_role('spinbutton').count() == 2
        assert dialog.locator('.external-meal-amount button').count() == 0
        dialog.get_by_role('spinbutton', name='아들 · 먹은 인분 (필수)', exact=True).fill('0.5')
        dialog.get_by_text('약 280 kcal', exact=True).wait_for()
        dialog.get_by_text('1인분 약 200g 기준 · 합계 약 980 kcal', exact=True).wait_for()
        assert dialog.evaluate('(d)=>d.scrollWidth <= d.clientWidth')
        dialog.get_by_role('button', name='외식 기록 저장', exact=True).click()
        page.wait_for_function('externalSaves.length===1')
        saved = page.evaluate('externalSaves[0]')
        assert saved['servings'] == [{'member_id':'mom','quantity':1.25}, {'member_id':'son','quantity':0.5}]
        assert saved['portions'] == [
            {'member_id':'mom','amount':250,'unit':'g','source':'estimated'},
            {'member_id':'son','amount':100,'unit':'g','source':'estimated'},
        ]
        son.uncheck()
        page.evaluate('suggestion=null')
        dialog.get_by_label('메뉴 이름', exact=True).fill('다른 음식')
        required.focus()
        dialog.get_by_text('1인분 기준량을 알 수 없어', exact=False).wait_for()
        dialog.get_by_role('button', name='외식 기록 저장', exact=True).click()
        page.wait_for_function('externalSaves.length===2')
        saved = page.evaluate('externalSaves[1]')
        assert saved['servings'] == [{'member_id':'mom','quantity':1.25}]
        assert 'portions' not in saved and 'food_ref' not in saved
        assert errors == []
        browser.close()
