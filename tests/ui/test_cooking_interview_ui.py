"""Real headless Chrome rendering with synthetic API/microphone, not fridge hardware."""
from pathlib import Path
import pytest
from playwright.sync_api import sync_playwright, expect


@pytest.mark.parametrize('width,height', [(1280, 900), (820, 1180), (390, 680)])
def test_end_summary_edit_save_and_meal_completion_are_separate(width, height):
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='chrome',headless=True,args=['--disable-background-networking','--disable-component-update','--host-resolver-rules=MAP * ~NOTFOUND'])
        page=browser.new_page(viewport={'width':width,'height':height})
        page.route('**/*', lambda route: route.abort())
        page.set_content('<main id="root" class="content"></main>')
        for stylesheet in ('style.css','scenario.css'):
            page.add_style_tag(path=str(Path('app/static',stylesheet).resolve()))
        page.evaluate('''() => {
          window.state={selected:['one','two'],household:{members:[
              {id:'one',name:'첫째',habitual_servings:1},{id:'two',name:'둘째',habitual_servings:.5}]},
            cooking:{id:'cook',request_id:'recipe',status:'active',menu_name:'두부 채소볶음',planned_servings:3},
            ingredientNames:{salt:'소금',pepper:'고추',carrot:'당근'}};
          window.meals=0;window.saves=0;
          window.api={state,request:async()=>{throw new Error('synthetic TTS disabled');},
            async cookingCommand(action,text){
              state.cookingDialogue ||= {context_version:'a'.repeat(64),capture:{
                phase:'cooking',participant_ids:['one','two'],changes:[],leftover_ratio:0,missing_segments:0}};
              const capture=state.cookingDialogue.capture;
              if(action==='complete')capture.phase='review';
              if(action==='utterance'){
                capture.changes=[
                  {ingredient_id:'salt',operation:'add',quantity:null,unit:null,planned:true,target_unknown:true},
                  {ingredient_id:'pepper',operation:'exclude',member_id:'two'},
                  {ingredient_id:'carrot',operation:'set',quantity:30,unit:'g'},
                ];
                capture.unresolved_ingredient=true;
                capture.missing_segments=2;
              }
              return {state:state.cookingDialogue,answer:'알았어.',audio:{listen:true}};
            },
            async cookingVoiceTurn(packet){
              if(packet.action==='start') return api.cookingCommand('start');
              const capture=structuredClone(state.cookingDialogue.capture);
              capture.unresolved_ingredient=false;
              capture.changes.find(c=>c.ingredient_id==='carrot').quantity=45;
              state.cookingDialogue={...state.cookingDialogue,capture};
              return {state:state.cookingDialogue,answer:'당근을 45g으로 고쳤어.'};
            },
            async saveCookingReview(){
              window.savedCapture=structuredClone(state.cookingDialogue.capture);saves++;
              state.cooking.cooking_review={estimation_label:'프로필 기준 추정 섭취량',
                leftover_declared:savedCapture.leftover_declared,leftover_ratio:savedCapture.leftover_ratio,
                portions:[{member_id:'one',name:'첫째',servings:2/3,weight:1.23456,nutrition:{energy_kcal:null}}]};state.cookingDialogue=null;},
            async finishCookingMeal(portions){window.savedIntakes=structuredClone(portions);meals++;state.cooking.status='completed';}, clearSession(){} };
          window.createCookingVoice=config=>{
            const run=async action=>{
              const result=await config.transport({action,signal:new AbortController().signal});
              config.onReply(result.answer);
            };
            window.changeCarrotByVoice=()=>run('utterance');
            return {async start(){
              await run('start');
              config.onStatus('음성 안내 중','');
            },stop(){}};
          };
        }''')
        page.add_script_tag(path=str(Path('app/static/cooking_review.js').resolve()))
        page.evaluate("KiniCookingReviewUI.mount(document.querySelector('#root'),{api,state,isCurrent:()=>true,onProfile:()=>{}})")
        # Text input begins a capture even when the microphone cannot start.
        command=page.get_by_role('textbox',name='조리 변경 또는 질문')
        command.fill('소금 더 넣었어')
        page.get_by_role('button',name='보내기',exact=True).click()
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.get_by_role('heading',name='조리 종료 요약')).to_be_visible()
        expect(page.get_by_text('사용 예정 · 실제 사용 확인',exact=True)).to_be_visible()
        expect(page.get_by_text('인식하지 못한 재료',exact=False)).to_be_visible()
        expect(page.get_by_text('음성 수신 누락 2구간',exact=False)).to_be_visible()
        expect(page.get_by_text('적용 대상이 미확인',exact=False)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        changes=page.locator('.cooking-review-changes').bounding_box()
        side=page.locator('.cooking-review-side').bounding_box()
        assert (side['x'] > changes['x']) == (width >= 820)

        page.get_by_role('button',name='음성으로 요약 수정·확인',exact=True).click()
        expect(page.get_by_text('음성 안내 중',exact=True)).to_be_visible()
        salt=page.get_by_role('spinbutton',name='소금 사용량')
        page.evaluate("state.cookingDialogue.conversation_context={last_target:{ingredient_id:'salt'},recent_turns:[{role:'user',text:'synthetic temporary turn'}]}")
        salt.fill('3')
        assert page.evaluate('state.cookingDialogue.conversation_context') is None
        page.get_by_role('combobox',name='소금 단위').select_option('kg')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].unit')=='kg'
        salt.fill('')
        expect(salt).to_have_attribute('placeholder','양 미상')
        kept=page.get_by_role('checkbox',name='첫째',exact=False)
        expect(kept).to_be_checked()
        page.get_by_role('checkbox',name='둘째',exact=False).uncheck()
        page.get_by_role('combobox',name='소금 적용 대상').select_option('one')
        page.locator('.cooking-review-change').filter(has_text='고추').get_by_role(
            'button',name='이 변경 기록 지우기').click()
        expect(page.get_by_text('적용 대상이 미확인',exact=False)).to_have_count(0)
        page.get_by_role('spinbutton',name='남겨둘 음식 (%)').fill('50')

        command.fill('입력 중인 내용')
        page.evaluate('changeCarrotByVoice()')
        expect(page.get_by_role('log',name='최근 대화')).to_contain_text('당근을 45g으로 고쳤어.')
        expect(command).to_be_focused()
        expect(command).to_have_value('입력 중인 내용')
        expect(page.get_by_role('spinbutton',name='당근 사용량')).to_have_value('45')
        expect(page.get_by_text('인식하지 못한 재료',exact=False)).to_have_count(0)
        assert page.locator('.cooking-review-footer').evaluate('(node) => getComputedStyle(node).position')=='static'
        page.set_viewport_size({'width':width,'height':420})
        page.wait_for_function('''() => {
          const box=document.activeElement.getBoundingClientRect();
          return box.top>=0 && box.bottom<=visualViewport.height;
        }''')

        page.get_by_role('button',name='확인하고 조리 기록 저장').click()
        expect(page.get_by_text('조리 기록 저장 · 식사 완료 대기',exact=True)).to_be_visible()
        expect(page.get_by_text('0.7인분 · 평소 식사량 비율 1.2',exact=True)).to_be_visible()
        assert page.evaluate('meals')==0 and page.evaluate('saves')==1
        snapshot=page.evaluate('savedCapture')
        assert snapshot['participant_ids']==['one']
        assert snapshot['leftover_ratio']==.5
        assert snapshot['changes'][0]['member_id']=='one'
        assert snapshot['changes'][0]['quantity'] is None and snapshot['changes'][0]['unit'] is None
        assert [row['ingredient_id'] for row in snapshot['changes']]==['salt','carrot']
        if width!=1280:
            page.get_by_role('spinbutton',name='첫째 실제 섭취량 (인분)').fill('0.5')
        page.get_by_role('button',name='식사 완료',exact=True).click()
        expect(page.get_by_text('식사 기록 완료',exact=True)).to_be_visible()
        assert page.evaluate('meals')==1
        assert page.evaluate('savedIntakes')==[{'member_id':'one','servings':2/3 if width==1280 else .5}]
        browser.close()
