"""Real headless Chrome rendering with synthetic API/microphone, not fridge hardware."""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def test_end_summary_edit_save_and_meal_completion_are_separate():
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='chrome',headless=True)
        page=browser.new_page(viewport={'width':1280,'height':900})
        page.set_content('<main id="root"></main>')
        page.evaluate('''() => {
          window.state={selected:['one','two'],household:{members:[{id:'one',name:'첫째'},{id:'two',name:'둘째'}]},
            cooking:{id:'cook',request_id:'recipe',status:'active',menu_name:'합성 조리'},ingredientNames:{salt:'소금'}};
          window.meals=0;window.saves=0;
          window.api={state,request:async()=>{throw new Error('synthetic TTS disabled');},
            async cookingCommand(action,text){
              state.cookingDialogue ||= {context_version:'a'.repeat(64),capture:{phase:'cooking',participant_ids:['one','two'],changes:[],leftover_ratio:0,missing_segments:0}};
              if(action==='complete')state.cookingDialogue.capture.phase='review';
              if(action==='utterance')state.cookingDialogue.capture.changes=[{ingredient_id:'salt',operation:'add',quantity:null,unit:null}];
              return {state:state.cookingDialogue,answer:'알았어.',audio:{listen:true}};
            },
            async cookingVoiceTurn(){return api.cookingCommand('start');},
            async saveCookingReview(){window.savedQuantity=state.cookingDialogue.capture.changes[0].quantity;saves++;
              state.cooking.cooking_review={estimation_label:'프로필 기준 추정 섭취량',leftover_declared:false,leftover_ratio:0,
                portions:[{name:'첫째',servings:.5,weight:.5,nutrition:{energy_kcal:null}}]};state.cookingDialogue=null;},
            async finishCookingMeal(){meals++;state.cooking.status='completed';}, clearSession(){} };
          window.createCookingVoice=config=>({async start(){await config.transport({action:'start',signal:new AbortController().signal});config.onStatus('듣는 중','');},stop(){}});
        }''')
        page.add_script_tag(path=str(Path('app/static/cooking_review.js').resolve()))
        page.evaluate("KiniCookingReviewUI.mount(document.querySelector('#root'),{api,state,isCurrent:()=>true,onProfile:()=>{}})")
        page.get_by_role('button',name='조리 시작',exact=True).click()
        page.get_by_role('textbox',name='조리 변경 또는 질문').fill('소금 더 넣었어')
        page.get_by_role('button',name='보내기',exact=True).click()
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.get_by_role('heading',name='조리 종료 요약')).to_be_visible()
        page.get_by_role('spinbutton',name='소금 사용량').fill('3')
        page.get_by_role('button',name='확인하고 조리 기록 저장').click()
        expect(page.get_by_text('조리 기록 저장 · 식사 완료 대기',exact=True)).to_be_visible()
        assert page.evaluate('meals')==0 and page.evaluate('saves')==1
        assert page.evaluate('savedQuantity')==3
        page.get_by_role('button',name='식사 완료',exact=True).click()
        expect(page.get_by_text('식사 기록 완료',exact=True)).to_be_visible()
        assert page.evaluate('meals')==1
        browser.close()
