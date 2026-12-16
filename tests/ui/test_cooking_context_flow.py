"""Real browser + production JS + Flask contract; isolated synthetic SQLite DB.
No real microphone, model calls, operating DB or external network.
"""
import json
from pathlib import Path
import sys
from playwright.sync_api import sync_playwright, expect
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_lg_kini_contract import db, http
from test_cooking_interview import seed_cooking


def test_pending_voice_context_screen_edit_and_saved_review(http, db, monkeypatch):
    from app.services import lg_kini_cooking_review
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','0')
    monkeypatch.setattr(lg_kini_cooking_review,'deduct_known_usage',lambda *args:([],[]))
    client, headers=http
    cooking=seed_cooking(db,client,headers)
    writes=[]
    dialogue=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='chrome',headless=True,args=[
            '--disable-background-networking','--disable-component-update','--host-resolver-rules=MAP * ~NOTFOUND'])
        page=browser.new_page(viewport={'width':1280,'height':900})
        def bridge(route):
            req=route.request
            if req.url=='http://127.0.0.1/context-check':
                route.fulfill(status=200,content_type='text/html',body='<main id="root"></main>');return
            if not req.url.startswith('http://127.0.0.1/api/'):
                route.abort();return
            path=req.url.removeprefix('http://127.0.0.1')
            response=client.open(path,method=req.method,data=req.post_data_buffer,headers={
                k:v for k,v in req.headers.items() if k in {'authorization','content-type'}})
            if path.endswith('/dialogue'):dialogue.append({'input':req.post_data_json.get('text'),'reason':response.json.get('reason_code'),'answer':response.json.get('answer'),'capture':response.json.get('state',{}).get('capture')})
            if req.method=='POST' and path.endswith(('/review','/eat')):writes.append(path)
            route.fulfill(status=response.status_code,headers={'content-type':response.content_type},body=response.get_data())
        page.route('**/*',bridge)
        page.goto('http://127.0.0.1/context-check')
        page.evaluate('window.KINI_DB_CONTRACT="lg_kini_v2"')
        page.add_script_tag(path=str(Path('app/static/api_client.js').resolve()))
        page.evaluate("window.api=KINIAPI.createClient();window.state=api.state")
        page.evaluate("api.login('synthetic','synthetic-password')")
        page.evaluate('c=>{state.cooking=c;state.selected=state.household.members.map(p=>p.id)}',cooking)
        page.evaluate("window.createCookingVoice=config=>{window.voiceConfig=config;return {start(){},stop(){}}}")
        page.add_style_tag(path=str(Path('app/static/style.css').resolve()))
        page.add_style_tag(path=str(Path('app/static/scenario.css').resolve()))
        page.add_script_tag(path=str(Path('app/static/cooking_review.js').resolve()))
        page.evaluate("KiniCookingReviewUI.mount(document.querySelector('#root'),{api,state,isCurrent:()=>true,onProfile:()=>{}})")
        def say(text):
            page.get_by_role('textbox',name='조리 변경 또는 질문').fill(text)
            with page.expect_response(lambda response: response.url.endswith('/dialogue')):
                page.get_by_role('button',name='보내기',exact=True).click()
            expect(page.get_by_role('button',name='보내기',exact=True)).to_be_enabled()
        # This fixture mounts the cooking panel alone. Use the navigation mic's handler.
        page.evaluate("KiniCookingReviewUI.toggleVoice()")
        say('콩 2g 추가해줘')
        expect(page.locator('.kini-chat li p')).to_have_text(['콩 2g 추가해줘', '콩 추가량은 총 2g입니다.'])
        say('콩 3g 추가했어')
        expect(page.locator('.kini-chat li p')).to_have_text(['콩 추가량은 총 2g입니다.', '콩 3g 추가했어', '콩 추가량은 총 5g입니다.'])
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity') == 5
        assert not writes
        chat = page.get_by_role('log', name='최근 대화')
        expect(page.get_by_role('button', name='음성 입력 중지', exact=True)).to_have_count(0)
        finish = page.get_by_role('button', name='조리 완료', exact=True).bounding_box()
        assert finish['y'] >= chat.bounding_box()['y'] + chat.bounding_box()['height']
        expect(chat.locator('strong')).to_have_text(['KINI', '나', 'KINI'])
        assert chat.locator('li').nth(0).bounding_box()['x'] < chat.locator('li').nth(1).bounding_box()['x']
        page.evaluate("voiceConfig.onTranscript('콩 더 넣었어')")
        expect(chat.locator('strong')).to_have_text(['나', 'KINI', '나'])
        expect(chat.locator('li p').last).to_have_text('콩 더 넣었어')
        before_question = page.evaluate('state.cookingDialogue.capture')
        say('포장 두부 씻어서 써야해? 아니면 그냥 써도 돼?')
        expect(chat.locator('li p').last).to_contain_text('헹구지 않아도')
        assert page.evaluate('state.cookingDialogue.capture') == before_question
        assert not writes
        say('콩 더 넣었어')
        say('조리 끝났어')
        expect(page.get_by_role('heading',name='조리 종료 요약')).to_be_visible()
        assert page.evaluate('state.cookingDialogue.conversation_context.pending_question.kind')=='quantity'
        say('삼 그램')
        expect(page.get_by_role('spinbutton',name='콩 사용량')).to_have_value('3')
        say('그거 4g으로 고쳐줘')
        expect(page.get_by_role('spinbutton',name='콩 사용량')).to_have_value('4')
        say('아니 총 50g이야')
        expect(page.get_by_role('spinbutton',name='콩 사용량')).to_have_value('50')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].operation') == 'set'
        # A microphone failure is injected, not a hardware microphone test.
        # The existing capture stays intact and reconnecting does not write it.
        expect(page.get_by_role('button',name='음성 입력 중지',exact=True)).to_be_visible()
        page.evaluate("voiceConfig.onError(new DOMException('', 'RecordingTooLongError'))")
        expect(page.get_by_text('짧게 나눠 다시 말씀해 주세요.',exact=False)).to_be_visible()
        assert page.evaluate('state.cookingDialogue.capture.missing_segments') == 1
        expect(page.get_by_role('spinbutton',name='콩 사용량')).to_have_value('50')
        assert not writes
        page.evaluate("voiceConfig.onError(new DOMException('', 'NotFoundError'))")
        expect(page.get_by_text('사용할 수 있는 마이크가 없어요.',exact=False)).to_be_visible()
        page.evaluate("voiceConfig.onError(new DOMException('', 'NotAllowedError'))")
        expect(page.get_by_text('마이크 권한이 허용되지 않았어요.',exact=False)).to_be_visible()
        assert page.evaluate('state.cookingDialogue.capture.missing_segments') == 1
        assert not writes
        page.get_by_role('spinbutton',name='콩 사용량').fill('5')
        assert page.evaluate('state.cookingDialogue.conversation_context') is None
        say('그거 6g으로 고쳐줘')
        expect(page.get_by_role('spinbutton',name='콩 사용량')).to_have_value('5')
        say('콩 5g으로 고쳐줘')
        assert page.evaluate('state.cookingDialogue.capture.unresolved_ingredient') is False, json.dumps(dialogue[-2:],ensure_ascii=False)
        page.get_by_role('button',name='확인하고 조리 기록 저장',exact=True).click()
        expect(page.get_by_text('조리 기록 저장 · 식사 완료 대기',exact=True)).to_be_visible()
        assert len(writes)==1 and writes[0].endswith('/review')
        assert page.evaluate('state.cookingDialogue') is None
        stored=db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',(cooking['id'],)).fetchone()[0]
        assert 'recent_turns' not in stored and 'pending_question' not in stored
        assert db.execute('SELECT COUNT(*) FROM kini_private.meals').fetchone()[0]==0
        page.get_by_role('button',name='식사 완료',exact=True).click()
        expect(page.get_by_text('식사 기록 완료',exact=True)).to_be_visible()
        assert len(writes)==2 and writes[-1].endswith('/eat')
        assert db.execute('SELECT COUNT(*) FROM kini_private.meals').fetchone()[0]==1
        browser.close()
