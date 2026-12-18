"""Real headless Chrome rendering with synthetic API/microphone, not fridge hardware."""
from pathlib import Path
import pytest
from playwright.sync_api import sync_playwright, expect


@pytest.mark.parametrize('width,height', [(1280, 900), (820, 1180), (390, 680)])
def test_separate_cooking_review_without_meal_pages(width, height):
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
            cooking:{id:'cook',request_id:'recipe',status:'active',menu_name:'두부 채소볶음',planned_servings:3,
              ingredients:[{ingredient_id:'tofu',name:'두부',quantity_g:50},{ingredient_id:'tofu',name:'두부',quantity_g:25}],
              unmeasured_ingredients:[{ingredient_id:'salt',name:'소금'},{ingredient_id:'carrot',name:'당근'},
                {ingredient_id:'pepper',name:'고추'}]},
            inventory:{items:[{ingredient_id:'carrot',unit:'개'}]},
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
            async completeCooking(){
              window.savedCapture=structuredClone(state.cookingDialogue.capture);saves++;
              state.cooking=state.cookingDialogue=null;
              return {changes:savedCapture.changes};}, clearSession(){} };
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
        page.evaluate("KiniCookingReviewUI.mount(document.querySelector('#root'),{api,state,isCurrent:()=>true,onProfile:()=>{},onCompleted:()=>document.querySelector('#root').replaceChildren()})")
        expect(page.locator('.cooking-edit')).to_have_count(0)
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.locator('.cooking-review-baseline')).to_contain_text('두부 75g')
        expect(page.locator('.cooking-review-composer')).to_have_count(0)
        page.get_by_role('combobox',name='레시피 재료 총사용량 수정').select_option(label='두부')
        amount=page.get_by_role('spinbutton',name='두부 사용량')
        unit=page.get_by_role('combobox',name='두부 단위')
        comparison=page.locator('.cooking-amount-comparison')
        expect(amount).to_have_value('75')
        expect(comparison.locator('span,strong')).to_have_text(['기존 75g','→','총 75g','변경 없음'])
        assert page.evaluate('state.cookingDialogue.capture.changes')==[]
        edge=page.locator('.cooking-edit').bounding_box()['x']
        for field in (page.get_by_role('heading',name='재료 사용량 확인'),comparison,amount):
            assert abs(field.bounding_box()['x']-edge)<1
        unit.select_option('kg')
        expect(amount).to_have_value('0.075')
        expect(comparison).to_contain_text('변경 없음')
        unit.select_option('개')
        expect(amount).to_have_value('')
        assert page.evaluate('state.cookingDialogue.capture.changes')==[]
        page.get_by_role('button',name='0.5개',exact=True).click()
        expect(comparison.locator('span,strong')).to_have_text(['기존 75g','→','총 0.5개'])
        unit.select_option('g')
        amount.fill('100')
        expect(comparison.locator('span,strong')).to_have_text(['기존 75g','→','총 100g','25g 증가'])
        amount.fill('50')
        expect(comparison).to_contain_text('25g 감소')
        amount.fill('0')
        expect(comparison).to_contain_text('75g 감소')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity')==0
        amount.fill('75')
        assert page.evaluate('state.cookingDialogue.capture.changes')==[]
        page.get_by_role('button',name='이 변경 기록 지우기').click()
        page.get_by_role('combobox',name='레시피 재료 총사용량 수정').select_option(label='당근')
        page.get_by_role('button',name='0.5개',exact=True).click()
        expect(page.get_by_text('총 0.5개',exact=True)).to_be_visible()
        expect(comparison).to_contain_text('기존량 미확인')
        page.get_by_role('button',name='이 변경 기록 지우기').click()
        assert page.evaluate('saves')==0
        page.get_by_role('button',name='조리로 돌아가기').click()
        command=page.get_by_role('textbox',name='조리 변경 또는 질문')
        command.fill('소금 더 넣었어')
        page.get_by_role('button',name='보내기',exact=True).click()
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.get_by_text('재료 사용량 확인',exact=True)).to_be_visible()
        expect(page.get_by_text('사용 예정 · 저장 시 반영',exact=True)).to_be_visible()
        expect(page.get_by_text('인식하지 못한 재료',exact=False)).to_be_visible()
        expect(page.get_by_text('음성 수신 누락 2구간',exact=False)).to_be_visible()
        expect(page.get_by_text('적용 대상이 미확인',exact=False)).to_be_visible()
        page.get_by_role('button',name='인식하지 못한 요청만 제외').click()
        page.get_by_role('button',name='조리 기록 저장',exact=True).click()
        expect(page.locator('.cooking-review-warnings')).to_be_focused()
        expect(page.get_by_text('적용 대상이 미확인',exact=False)).to_be_visible()
        assert page.evaluate('saves')==0
        note = page.locator('.cooking-review-unmeasured')
        expect(note).to_have_text('조리 시작 시 사용량 미입력 · 소금, 고추')
        carrot = page.get_by_role('spinbutton',name='당근 사용량')
        expect(page.get_by_text('총 30g',exact=True)).to_be_visible()
        carrot.fill('')
        expect(note).to_contain_text('당근')
        carrot.fill('0.5')
        page.get_by_role('combobox',name='당근 단위').select_option('개')
        expect(page.get_by_text('총 0.5개',exact=True)).to_be_visible()
        expect(note).not_to_contain_text('당근')
        target = page.get_by_role('combobox',name='당근 적용 대상')
        target.select_option('one')
        expect(note).to_contain_text('당근')
        target.select_option('')
        page.get_by_role('combobox',name='당근 단위').select_option('g')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        changes=page.locator('.cooking-review-changes').bounding_box()
        assert changes['width'] > page.locator('.cooking-edit').bounding_box()['width'] * .85
        expect(page.get_by_text('함께 먹는 가족',exact=True)).to_have_count(0)
        expect(page.locator('.cooking-edit input[type=checkbox]')).to_have_count(0)

        page.evaluate("KiniCookingReviewUI.toggleVoice()")
        assert not page.evaluate('KiniCookingReviewUI.voiceState().active')
        salt=page.get_by_role('spinbutton',name='소금 사용량')
        page.evaluate("state.cookingDialogue.conversation_context={last_target:{ingredient_id:'salt'},recent_turns:[{role:'user',text:'synthetic temporary turn'}]}")
        salt.fill('3')
        assert page.evaluate('state.cookingDialogue.conversation_context') is None
        page.get_by_role('combobox',name='소금 단위').select_option('kg')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].unit')=='kg'
        expect(page.get_by_text('3kg 추가',exact=True)).to_be_visible()
        page.get_by_role('combobox',name='소금 적용 대상').select_option('')
        expect(note).to_contain_text('추가 전 분량 미입력 · 소금')
        salt.fill('')
        expect(salt).to_have_attribute('placeholder','양 미상')
        page.get_by_role('combobox',name='고추 적용 대상').select_option('one')
        expect(note).to_contain_text('고추')
        page.get_by_role('combobox',name='고추 적용 대상').select_option('')
        expect(note).not_to_contain_text('고추')
        page.get_by_role('combobox',name='소금 적용 대상').select_option('one')
        page.locator('.cooking-review-change').filter(has_text='고추').get_by_role(
            'button',name='이 변경 기록 지우기').click()
        expect(note).to_contain_text('고추')
        expect(page.get_by_text('적용 대상이 미확인',exact=False)).to_have_count(0)
        expect(page.get_by_role('spinbutton',name='남겨둘 음식 (%)')).to_have_count(0)

        page.get_by_role('button',name='조리로 돌아가기').click()
        page.evaluate("KiniCookingReviewUI.toggleVoice()")
        expect(page.get_by_text('음성 안내 중',exact=True)).to_be_visible()
        command.fill('입력 중인 내용')
        page.evaluate('changeCarrotByVoice()')
        expect(page.get_by_role('log',name='최근 대화')).to_contain_text('당근을 45g으로 고쳤어.')
        expect(command).to_be_focused()
        expect(command).to_have_value('입력 중인 내용')
        command.fill('')
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.get_by_role('spinbutton',name='당근 사용량')).to_have_value('45')
        page.get_by_role('spinbutton',name='당근 사용량').focus()
        expect(page.get_by_text('총 45g',exact=True)).to_be_visible()
        expect(note).not_to_contain_text('당근')
        expect(page.get_by_text('인식하지 못한 재료',exact=False)).to_have_count(0)
        expect(page.get_by_role('button',name='조리 기록 저장')).to_be_visible()
        page.set_viewport_size({'width':width,'height':420})
        page.wait_for_function('''() => {
          const box=document.activeElement.getBoundingClientRect();
          return box.top>=0 && box.bottom<=visualViewport.height;
        }''')

        page.get_by_role('button',name='조리 기록 저장').click()
        expect(page.locator('.cooking-review')).to_have_count(0)
        assert page.evaluate('meals')==0 and page.evaluate('saves')==1
        snapshot=page.evaluate('savedCapture')
        assert snapshot['participant_ids']==['one','two']
        assert snapshot['leftover_ratio']==0
        assert snapshot['changes'][0]['member_id']=='one'
        assert snapshot['changes'][0]['quantity'] is None and snapshot['changes'][0]['unit'] is None
        assert [row['ingredient_id'] for row in snapshot['changes']]==['salt','carrot']
        browser.close()
