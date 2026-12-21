"""Synthetic browser render checks. API/security integration is tested separately."""
from pathlib import Path
from threading import Thread
import json

from flask import Flask, render_template
import pytest
from werkzeug.serving import make_server


@pytest.fixture
def ui_server():
    root = Path(__file__).resolve().parents[2]
    app = Flask(__name__, template_folder=str(root / 'app/templates'), static_folder=str(root / 'app/static'))
    app.add_url_rule('/<device>', view_func=lambda device: render_template('index.html', device_mode=device))
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}'
    server.shutdown()
    thread.join(timeout=5)


@pytest.mark.parametrize('device,width', [('mobile', 390), ('fridge', 1280)])
def test_goal_selection_comparison_and_explicit_apply(ui_server, device, width):
    pw = pytest.importorskip('playwright.sync_api')
    facts = dict(energy_kcal=150, protein_g=12, carbohydrate_g=20, fat_g=2, sodium_mg=10)
    candidate = dict(ingredient_id=2, name='합성 대체면', quantity_g=150,
        nutrition_per_100g=facts, original_nutrition_per_100g=facts,
        nutrition_per_serving=facts, nutrition_change_per_serving=dict(protein_g=5, carbohydrate_g=-2, sodium_mg=0))
    script = '''globalThis.KINIAPI={createClient(){
      const state={household:{id:1,members:[{id:1,name:'합성 가족',allergy_status:'none',allergies:[]},
        {id:2,name:'다른 가족',allergy_status:'declared',allergies:['새우']}]}, selected:[1,2],
        session:{role:'owner',expiresAt:Date.now()+100000},ingredientNames:{1:'합성 일반면'},
        cooking:{id:1,recipe_id:1,planned_servings:1,status:'active',ingredients:[{ingredient_id:1,quantity_g:100}],nutrition_per_serving:FACTS,warnings:[]},
        result:{status:'recommendations_available',recommendations:[{recipe_id:1,name:'합성 맞춤 메뉴',nutrition_per_serving:FACTS}]},
        dataErrors:[],receipts:[],recentMeals:{status:'idle',records:[]},inventoryRecipes:{status:'idle'}};
      const saveAssistance = (reference, data) => {
        const key = JSON.stringify(reference);
        state.mealAssistance = {...(state.mealAssistance?.key === key ? state.mealAssistance : {}), key, ...data};
      };
      globalThis.__synthetic=state;
      return {state,restoreSession:async()=>false,
        publicRecipes:async()=>({items:[{external_id:'synthetic-public',name:'합성 토마토파스타'}],offset:0,limit:6,has_more:false}),
        publicRecipe:async()=>({item:{name:'합성 토마토파스타',servings:3,servings_status:'estimated',
          estimated_weight_per_serving_g:180,weight_estimate_status:'estimated',weight_estimate_basis:'menu_type_assumption',
          nutrition:{},ingredients_text:'토마토 50g, 파스타면 100g',steps:[]}}),
        loadInventoryRecipes:async()=>{state.inventoryRecipes={status:'ready',data:{catalog_available:false,ready:[],needs_review:[]}};},
        substitutions:async(source,goal)=>{state.goal=goal;state.substitutions={message:'검토된 대체안입니다.',source_ingredient_id:1,goal,candidates:[CANDIDATE]};},
        applySubstitution:async()=>{state.cooking.ingredients=[{ingredient_id:2,quantity_g:150}];state.ingredientNames[2]='합성 대체면';state.cooking.nutrition_per_serving=FACTS;state.substitutions=null;},
        substitutionEvidence:async()=>{const result={message:'공개 검색 근거입니다.',sources:[{title:'공식 공개 식품 근거',url:'https://www.usda.gov/'}]};state.substitutions.candidates[0].search_evidence=result;return result;},
        familyAdjustments: async (reference) => {
          const tags = ['bmi_information_pending', 'recorded_intake_may_be_incomplete', 'allergen_label_confirmation_required'];
          saveAssistance(reference, {family: {message:'개인별 조정 제안', adjustments:[
            {member_id:1, actions:[{kind:'increase_protein',label:'단백질 재료를 더 먹는 방법',ingredient_name:'두부',
              delta_g:30,reason_codes:['goal'],reason_text:'등록한 단백질 섭취 목표'}],
              nutrition_delta:{protein_g:2.4,energy_kcal:0,sugar_g:null},
              nutrition_per_serving_after:{...FACTS,protein_g:14.4},
              tags, basis:{age_band:{lower:30,upper:40}}},
            {member_id:2, actions:[], nutrition_per_serving_after:{},
              tags:[...tags,'base_meal_allergen_or_exclusion_conflict']},
          ]}});
        },
        discoverMealSubstitutions: async (reference, goal) => {
          state.discoveryGoal = goal;
          saveAssistance(reference, {discovery:{message:'검색 근거 대체 제안',candidates:[
            {source_term:'일반면',target_term:'합성 검색면',proposed_quantity_g:null,
              tags:['food_identity_confirmation_required','portion_confirmation_required'],
              catalog_matches:[{name:'합성 검색면 제품',basis_unit:'g',nutrition_per_100g:FACTS}],
              sources:[{title:'새 검색 근거',url:'https://www.usda.gov/'}]},
          ]}});
        },
      };
    }};'''.replace('FACTS', json.dumps(facts)).replace('CANDIDATE', json.dumps(candidate))
    executable = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(executable) if executable.exists() else None, headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/static/api_client.js', lambda route: route.fulfill(body=script, content_type='text/javascript'))
        page.goto(ui_server + '/' + device + '?recipe=synthetic-public#cook')
        page.locator('body[aria-busy=false]').wait_for()
        page.get_by_role('button', name='대체 재료 찾기', exact=True).click()
        page.get_by_role('heading', name='합성 대체면 · 총 150g').wait_for()
        assert page.evaluate('__synthetic.goal') == 'higher_protein'
        assert page.evaluate('__synthetic.cooking.ingredients[0].ingredient_id') == 1
        page.get_by_text('같은 100g 기준으로 비교', exact=True).click()
        page.get_by_role('button', name='공개 식품 근거 검색', exact=True).click()
        page.get_by_role('link', name='공식 공개 식품 근거').wait_for()
        page.get_by_role('button', name='이 재료로 변경하고 영양 다시 계산', exact=True).click()
        page.get_by_text('합성 대체면: 150g', exact=True).wait_for()
        assert page.evaluate('__synthetic.cooking.ingredients[0].ingredient_id') == 2
        page.get_by_role('button',name='가족별 조정안 만들기',exact=True).click()
        cook_card = page.get_by_role('heading', name='합성 가족의 조정안').locator('..')
        cook_card.get_by_text('BMI 정보 입력·확인 필요', exact=True).wait_for()
        assert cook_card.get_by_text('제품 성분표 확인 필요', exact=True).is_visible()
        assert '알레르기' not in cook_card.inner_text()
        other_card = page.get_by_role('heading', name='다른 가족의 조정안').locator('..')
        assert other_card.get_by_text('알레르기·제품 성분표 확인 필요', exact=True).is_visible()
        page.get_by_role('button',name='검색으로 대체 재료 찾기',exact=True).click()
        page.get_by_role('heading',name='일반면 → 합성 검색면',exact=True).wait_for()
        page.get_by_text('정확한 식품·제품 선택 필요',exact=True).wait_for()
        page.get_by_role('link',name='새 검색 근거',exact=True).wait_for()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.evaluate('__synthetic.cooking=null')
        page.locator('button[data-view-link="recommend"]').first.click()
        page.get_by_role('button',name='공유받은 레시피 보기',exact=True).click()
        modal=page.get_by_role('dialog')
        modal.get_by_text('전체 약 3인분',exact=True).wait_for()
        modal.get_by_text('1인분 예상 중량 약 180g',exact=True).wait_for()
        assert '원문 3인분' not in modal.inner_text()
        family_button = modal.get_by_role('button', name='가족별 조정안 만들기', exact=True)
        search_button = modal.get_by_role('button', name='대체 재료 검색', exact=True)
        assert family_button.is_enabled()
        assert not search_button.is_visible()
        family_button.click()
        card = modal.get_by_role('heading', name='합성 가족의 조정안').locator('..')
        assert [line for line in card.inner_text().splitlines() if line] == [
            '합성 가족의 조정안', '두부 30g 더 담기', '이유 · 등록한 단백질 섭취 목표',
            '예상 영양 변화', '단백질', '+2.4 g',
        ]
        blocked = modal.get_by_role('heading', name='다른 가족의 조정안').locator('..')
        assert [line for line in blocked.inner_text().splitlines() if line] == [
            '다른 가족의 조정안', '조정안 보류', '기존 메뉴의 알레르기·제외 재료 확인 필요',
        ]
        assert not search_button.is_visible()
        modal.get_by_text('직접 대체 재료 찾기', exact=True).click()
        modal.get_by_label('검색형 대체 영양 목표').select_option('lower_sodium')
        search_button.click()
        modal.get_by_role('heading', name='일반면 → 합성 검색면').wait_for()
        assert page.evaluate('__synthetic.discoveryGoal') == 'lower_sodium'
        assert card.get_by_text('+2.4 g', exact=True).is_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        modal.get_by_role('button', name='닫기', exact=True).click()
        page.get_by_role('button', name='합성 맞춤 메뉴 조리법 확인').click()
        assert not search_button.is_visible()
        family_button.click()
        card.get_by_text('두부 30g 더 담기', exact=True).wait_for()
        assert errors == []
        browser.close()
