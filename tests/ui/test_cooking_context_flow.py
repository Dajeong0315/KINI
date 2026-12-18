"""Real browser + production JS + Flask contract; isolated synthetic SQLite DB.
No real microphone, model calls, operating DB or external network.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import pytest
from playwright.sync_api import sync_playwright, expect
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_lg_kini_contract import db, http
from test_cooking_interview import seed_cooking
from test_pre_cooking_substitutions import setup as recipe_setup


@contextmanager
def cooking_page(client, cooking, writes, dialogue, width=1280, start=None):
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='chrome',headless=True,args=[
            '--disable-background-networking','--disable-component-update','--host-resolver-rules=MAP * ~NOTFOUND'])
        page=browser.new_page(viewport={'width':width,'height':900})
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
        if start:
            page.evaluate("""async ({result,preparation})=>{
                state.result=result; state.picked=result.recommendations[0].recipe_id;
                await api.startCooking(state.picked,true,{},{preparation});
            }""", start)
        page.evaluate("window.createCookingVoice=config=>{window.voiceConfig=config;return {start(){},stop(){}}}")
        page.add_style_tag(path=str(Path('app/static/style.css').resolve()))
        page.add_style_tag(path=str(Path('app/static/scenario.css').resolve()))
        page.add_script_tag(path=str(Path('app/static/cooking_review.js').resolve()))
        page.evaluate("KiniCookingReviewUI.mount(document.querySelector('#root'),{api,state,isCurrent:()=>true,onProfile:()=>{},onCompleted:r=>{window.completed=r;document.querySelector('#root').replaceChildren()}})")
        yield page
        browser.close()


def test_prepared_start_opens_review_without_dialogue_or_write(recipe_setup, db, monkeypatch):
    from app.services import lg_kini_cooking_review as review
    client, headers, rid, *_ = recipe_setup
    recipe = 'recipe:chicken'
    form = client.post(f'/api/recommendations/{rid}/preparation', headers=headers,
                       json={'recipe_id':recipe, 'action':'inspect'}).json['preparation']
    start = {'result':{'status':'recommendations_available', 'request_id':rid,
                       'recommendations':[{'recipe_id':recipe}]},
             'preparation':{'snapshot':form['snapshot'], 'confirmed':True, 'recipe_servings':1,
                            'planned_servings':1, 'lines':[{k:r[k] for k in
                                ('line_index','ingredient_id','quantity_g')} for r in form['lines']]}}
    monkeypatch.setattr(review, 'deduct_known_usage', lambda *args, **kw: ([], []))
    writes, dialogue = [], []
    with cooking_page(client, None, writes, dialogue, width=390, start=start) as page:
        for turn in range(2):
            page.get_by_role('button',name='조리 완료',exact=True).click()
            expect(page.locator('.cooking-review-baseline')).to_contain_text('닭고기')
            assert dialogue == writes == []
            if not turn:
                page.get_by_role('button',name='조리로 돌아가기').click()
        page.get_by_role('button',name='조리 기록 저장').click()
        page.wait_for_function('() => window.completed?.defer_intake')
        assert not dialogue and len(writes) == 1 and writes[0].endswith('/review')


def test_typed_and_transcribed_sausage_spellings_in_one_draft(http, db, monkeypatch):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','0')
    monkeypatch.setenv('KINI_B_AI_MODE','rules-only')
    client, headers = http
    cooking = seed_cooking(db, client, headers)
    for key, name in [('regular','소시지'), ('vienna','비엔나소시지')]:
        db.execute("INSERT INTO public.ingredients VALUES (?,?, 'meat','{}','{}','refrigerated')", (key,name))
    db.connection.commit()
    writes = []
    with cooking_page(client, cooking, writes, [], width=390) as page:
        page.get_by_role('textbox',name='조리 변경 또는 질문').fill('소세지 50g 넣을게')
        page.get_by_role('button',name='보내기',exact=True).click()
        expect(page.get_by_role('log')).to_contain_text('소시지 50g 사용 예정으로 기록했어요.')
        page.route('**/api/recommendations/transcribe?*',lambda route:route.fulfill(json={
            'source_request_id':cooking['request_id'],'transcript':'비엔나 소세지 2개 추가했어'}))
        page.evaluate("""async () => {
            KiniCookingReviewUI.toggleVoice();
            const signal=new AbortController().signal;
            const result=await voiceConfig.transport({action:'utterance',signal,
                recording:new Blob(['test'],{type:'audio/wav'}),onTranscript:voiceConfig.onTranscript});
            voiceConfig.onReply(result.answer);
        }""")
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.get_by_text('함께 먹는 가족',exact=True)).to_have_count(0)
        expect(page.locator('.cooking-edit input[type=checkbox]')).to_have_count(0)
        expect(page.get_by_role('combobox',name='소시지 적용 대상',exact=True)).to_have_count(0)
        expect(page.get_by_role('spinbutton',name='소시지 사용량',exact=True)).to_have_value('50')
        expect(page.get_by_role('spinbutton',name='비엔나소시지 사용량',exact=True)).to_have_value('2')
        changes = page.evaluate('state.cookingDialogue.capture.changes')
        assert [(c['ingredient_id'],c['operation'],c['unit']) for c in changes]==[
            ('regular','set','g'),('vienna','add','개')]
        assert not writes


@pytest.mark.parametrize('transcript', ['60g', None, '없는재료 추가했어'])
def test_pork_amount_by_voice_or_manual_review_saves_once(http, db, monkeypatch, transcript):
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '0')
    monkeypatch.setenv('KINI_B_AI_MODE', 'rules-only')
    client, headers = http
    cooking = seed_cooking(db, client, headers)
    db.execute("INSERT INTO public.ingredients VALUES ('pork','삼겹살','meat','{}','{}','refrigerated')")
    db.connection.commit()
    writes = []
    path = f"/api/cooking-sessions/{cooking['id']}"
    with cooking_page(client, cooking, writes, [], width=390) as page:
        page.get_by_role('textbox', name='조리 변경 또는 질문').fill('삼겹살 60 추가해줘')
        page.get_by_role('button', name='보내기', exact=True).click()
        expect(page.get_by_role('log')).to_contain_text('삼겹살 추가했어요')
        if transcript:
            page.route('**/api/recommendations/transcribe?*', lambda route: route.fulfill(json={
                'source_request_id':cooking['request_id'], 'transcript':transcript}))
            page.evaluate("""async () => {
                KiniCookingReviewUI.toggleVoice();
                const result = await voiceConfig.transport({action:'utterance', signal:new AbortController().signal,
                    recording:new Blob(['test'],{type:'audio/wav'}), onTranscript:voiceConfig.onTranscript});
                voiceConfig.onReply(result.answer);
            }""")
        page.get_by_role('button', name='조리 완료', exact=True).click()
        amount = page.get_by_role('spinbutton', name='삼겹살 사용량')
        expect(amount).to_have_value('60' if transcript == '60g' else '')
        if transcript != '60g':
            amount.fill('60')
        save = page.get_by_role('button', name='조리 기록 저장', exact=True)
        if transcript == '없는재료 추가했어':
            save.click()
            expect(page.locator('.cooking-review-warnings')).to_be_focused()
            page.get_by_role('button', name='인식하지 못한 요청만 제외').click()
            expect(amount).to_have_value('60')
        expect(page.locator('.cooking-review-warnings')).to_be_hidden()
        assert not writes
        save.click()
        expect(page.locator('.cooking-review')).to_have_count(0)
        assert writes == [path+'/review']
        change, = client.get(path, headers=headers).json['cooking_review']['changes']
        assert (change['ingredient_id'], change['operation'], change['quantity'], change['unit']) == ('pork','add',60,'g')


@pytest.mark.parametrize('command,needs_amount', [('소시지 2개 넣을게', False), ('소시지 넣을게', True)])
def test_planned_sausage_always_reviewed_before_saving(http, db, monkeypatch, command, needs_amount):
    from app.services import lg_kini_cooking_review
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','0')
    monkeypatch.setenv('KINI_B_AI_MODE','rules-only')
    deductions = []
    def record_usage(*args, counts):
        deductions.append(counts)
        return [], []
    monkeypatch.setattr(lg_kini_cooking_review,'deduct_known_usage',record_usage)
    client, headers = http
    cooking = seed_cooking(db, client, headers)
    if not needs_amount:
        db.execute("ALTER TABLE kini_private.cooking_sessions ADD COLUMN review TEXT DEFAULT '{}'")
        monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION', 'compact_v2')
        monkeypatch.setenv('KINI_COOKING_LINE_IDS', 'short_v1')
    food = {} if needs_amount else {'기준량':100,'기준단위':'g','열량_kcal':241,'단백질_g':14.41}
    db.execute("INSERT INTO public.ingredients VALUES ('sausage','소시지','meat',?,'{}','refrigerated')",
               (json.dumps(food),))
    db.execute('CREATE TABLE public.ingredient_conversions(ingredient_id TEXT, basis_quantity REAL, grams REAL, unit_name TEXT, source_payload TEXT)')
    db.connection.commit()
    path = f"/api/cooking-sessions/{cooking['id']}"
    writes = []
    with cooking_page(client, cooking, writes, [], width=390) as page:
        page.get_by_role('textbox',name='조리 변경 또는 질문').fill(command)
        page.get_by_role('button',name='보내기',exact=True).click()
        finish = page.get_by_role('button',name='조리 완료',exact=True)
        expect(finish).to_be_enabled()
        assert page.evaluate('state.cookingDialogue.capture.changes[0].planned')
        assert not writes and not deductions
        finish.click()
        expect(page.get_by_text('재료 사용량 확인',exact=True)).to_be_visible()
        assert not writes and not deductions
        if needs_amount:
            page.get_by_role('combobox',name='소시지 단위').select_option('개')
            page.get_by_role('spinbutton',name='소시지 사용량').fill('2')
        page.get_by_role('button',name='조리로 돌아가기').click()
        expect(page.get_by_role('log')).to_contain_text(command)
        finish.click()
        expect(page.get_by_role('spinbutton',name='소시지 사용량')).to_have_value('2')
        assert not writes and not deductions
        page.get_by_role('button',name='조리 기록 저장',exact=True).click()
        expect(page.locator('.cooking-review')).to_have_count(0)
        assert writes == [path+'/review']
        assert deductions == [{'sausage': (2,'개')}]
        change, = client.get(path,headers=headers).json['cooking_review']['changes']
        assert (change['ingredient_id'], change['quantity'], change['unit'], change['planned']) == ('sausage',2,'개',False)
        page.evaluate("api.loadReports()")
        batch = page.evaluate("state.nutritionReport.pending_cooking[0]")
        added, = batch['changes']
        assert added['operation'] == change['operation']
        assert added['name'] == '소시지' and added['is_new']
        if needs_amount:
            assert added['weight_unknown'] and batch['energy_unavailable']
        else:
            assert not batch['energy_unavailable']
            assert added['input_facts']['input_g'] == 76
            assert added['input_facts']['nutrition']['energy_kcal'] == pytest.approx(183.16)
        assert writes == [path+'/review']


@pytest.mark.parametrize('transcript', ['양파 두 개 사용했어', '양파 두 개 넣을게'])
def test_spoken_onion_count_replaces_missing_amount_and_survives_save(http, db, monkeypatch, transcript):
    from app.services import lg_kini_cooking_review
    from app.services.lg_kini_cooking import UNMEASURED_KEY
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','0')
    monkeypatch.setattr(lg_kini_cooking_review,'deduct_known_usage',lambda *args,**kw:([],[]))
    client, headers = http
    session_id = seed_cooking(db,client,headers)['id']
    db.execute("INSERT INTO public.ingredients VALUES ('ingredient:onion','양파','vegetable','{}','{}','refrigerated')")
    # No gram conversion: the spoken unit must remain visible on its own.
    db.execute('CREATE TABLE public.ingredient_conversions(ingredient_id TEXT, basis_quantity REAL, grams REAL, unit_name TEXT, source_payload TEXT)')
    lines = json.loads(db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',(session_id,)).fetchone()[0])
    lines[0][UNMEASURED_KEY] = [{'ingredient_id':'ingredient:onion','name':'양파','quantity_g':None}]
    db.execute('UPDATE kini_private.cooking_sessions SET ingredients=? WHERE id=?',(json.dumps(lines),session_id))
    db.connection.commit()
    path = f'/api/cooking-sessions/{session_id}'
    cooking = client.get(path,headers=headers).json
    writes = []
    with cooking_page(client, cooking, writes, [], width=390) as page:
        page.route('**/api/recommendations/transcribe?*', lambda route: route.fulfill(json={
            'source_request_id':cooking['request_id'], 'transcript':transcript}))
        page.evaluate("""async () => {
            KiniCookingReviewUI.toggleVoice();
            const signal = new AbortController().signal;
            const result = await voiceConfig.transport({action:'utterance', signal,
              recording:new Blob(['test'],{type:'audio/wav'}), onTranscript:voiceConfig.onTranscript});
            voiceConfig.onReply(result.answer);
        }""")
        assert not writes
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.get_by_role('spinbutton',name='양파 사용량')).to_have_value('2')
        assert not writes
        with page.expect_response(lambda r:r.url.endswith('/review')):
            page.get_by_role('button',name='조리 기록 저장',exact=True).click()
        expect(page.locator('.cooking-review')).to_have_count(0)
        assert page.evaluate('state.cooking') is None
        assert page.evaluate('completed.changes[0].quantity') == 2
        assert writes == [path+'/review']
        review = client.get(path,headers=headers).json['cooking_review']
        assert [(c['ingredient_id'],c['quantity'],c['unit']) for c in review['changes']] == [('ingredient:onion',2,'개')]
        page.evaluate("api.loadReports()")
        onion = page.evaluate("state.nutritionReport.pending_cooking[0].changes[0]")
        assert onion['name'] == '양파' and onion['weight_unknown'] and not onion.get('is_new')
        assert db.execute('SELECT COUNT(*) FROM kini_private.meals').fetchone()[0] == 0


def test_voice_finish_and_lost_response_never_repeat_stock_deduction(http, db, monkeypatch):
    from app.services import lg_kini_cooking_review
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI', '0')
    monkeypatch.setenv('KINI_B_AI_MODE', 'rules-only')
    deductions = []

    def deduct(*args, **kwargs):
        deductions.append(1)
        return [], []

    monkeypatch.setattr(lg_kini_cooking_review, 'deduct_known_usage', deduct)
    client, headers = http
    cooking = seed_cooking(db, client, headers)
    path = f"/api/cooking-sessions/{cooking['id']}"
    writes = []
    with cooking_page(client, cooking, writes, [], width=390) as page:
        page.route('**/api/recommendations/transcribe?*', lambda r: r.fulfill(json={
            'source_request_id': cooking['request_id'], 'transcript': '조리 끝났어'}))
        page.evaluate("""async () => {
            KiniCookingReviewUI.toggleVoice();
            const signal = new AbortController().signal;
            await voiceConfig.transport({action:'utterance',signal,recording:new Blob(['test'],{type:'audio/wav'})});
        }""")
        expect(page.get_by_role('heading', name='재료 사용량 확인')).to_be_visible()
        assert not page.evaluate('KiniCookingReviewUI.voiceState().active')
        assert not writes and not deductions
        # Commit in Flask, then simulate losing just the response in transit.
        def lose_response(route):
            response = client.post(path+'/review', headers=headers, json=route.request.post_data_json)
            assert response.status_code == 200
            route.abort()

        page.route('**/review', lose_response, times=1)
        page.get_by_role('button', name='조리 기록 저장', exact=True).click()
        retry = page.get_by_role('button',name='저장 결과 확인·같은 요청 재시도')
        expect(retry).to_be_visible()
        expect(page.get_by_role('button',name='조리로 돌아가기')).to_have_count(0)
        retry.click()
        expect(page.locator('.cooking-review')).to_have_count(0)
        assert not writes and len(deductions) == 1
        assert db.execute('SELECT COUNT(*) FROM kini_private.meals').fetchone()[0] == 0


def test_pending_voice_context_screen_edit_and_saved_review(http, db, monkeypatch):
    from app.services import lg_kini_cooking_review
    monkeypatch.setenv('KINI_COOKING_LOCAL_AI','0')
    monkeypatch.setattr(lg_kini_cooking_review,'deduct_known_usage',lambda *args,**kw:([],[]))
    client, headers=http
    cooking=seed_cooking(db,client,headers)
    writes=[]
    dialogue=[]
    with cooking_page(client, cooking, writes, dialogue) as page:
        def say(text):
            page.get_by_role('textbox',name='조리 변경 또는 질문').fill(text)
            with page.expect_response(lambda response: response.url.endswith('/dialogue')):
                page.get_by_role('button',name='보내기',exact=True).click()
            if text != '조리 끝났어':
                expect(page.get_by_role('button',name='보내기',exact=True)).to_be_enabled()
        # This fixture mounts the cooking panel alone. Use the navigation mic's handler.
        page.evaluate("KiniCookingReviewUI.toggleVoice()")
        say('콩 2g 추가해줘')
        expect(page.locator('.kini-chat li p')).to_have_text(['콩 2g 추가해줘', '콩 추가량은 총 2g입니다.'])
        say('콩 3g 추가했어')
        expect(page.locator('.kini-chat li p')).to_have_text(['콩 추가량은 총 2g입니다.', '콩 3g 추가했어', '콩 추가량은 총 5g입니다.'])
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity') == 5
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.locator('.cooking-amount-comparison').locator('span,strong')).to_have_text(
            ['기존 100g','→','총 105g','5g 증가'])
        page.get_by_role('button',name='조리로 돌아가기').click()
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
        expect(page.get_by_text('재료 사용량 확인',exact=True)).to_be_visible()
        expect(page.get_by_role('heading',name='조리 종료 요약')).to_have_count(0)
        assert page.evaluate('state.cookingDialogue.conversation_context.pending_question.kind')=='quantity'
        assert not writes
        page.get_by_role('button',name='조리로 돌아가기').click()
        say('삼 그램')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity') == 3
        say('그거 4g으로 고쳐줘')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity') == 4
        say('아니 총 50g이야')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity') == 50
        assert page.evaluate('state.cookingDialogue.capture.changes[0].operation') == 'set'
        # A microphone failure is injected, not a hardware microphone test.
        # The existing capture stays intact and reconnecting does not write it.
        page.evaluate("KiniCookingReviewUI.toggleVoice()")
        assert page.evaluate("""async () => (await voiceConfig.transport({
            action:'start',signal:new AbortController().signal})).intent""") == 'resume'
        assert not writes
        page.evaluate("voiceConfig.onError(new DOMException('', 'RecordingTooLongError'))")
        page.evaluate("""() => {
          window.dispatchEvent(new Event('online'));
          navigator.mediaDevices.dispatchEvent(new Event('devicechange'));
        }""")
        assert not page.evaluate('KiniCookingReviewUI.voiceState().active')
        expect(page.get_by_text('짧게 나눠 다시 말씀해 주세요.',exact=False)).to_be_visible()
        assert page.evaluate('state.cookingDialogue.capture.missing_segments') == 1
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity') == 50
        assert not writes
        page.evaluate("voiceConfig.onError(new DOMException('', 'NotFoundError'))")
        expect(page.get_by_text('사용할 수 있는 마이크가 없어요.',exact=False)).to_be_visible()
        page.evaluate("voiceConfig.onError(new DOMException('', 'NotAllowedError'))")
        expect(page.get_by_text('마이크 권한이 허용되지 않았어요.',exact=False)).to_be_visible()
        assert page.evaluate('state.cookingDialogue.capture.missing_segments') == 1
        assert not writes
        page.get_by_role('button',name='조리 완료',exact=True).click()
        expect(page.get_by_role('spinbutton',name='콩 사용량')).to_have_value('50')
        page.get_by_role('spinbutton',name='콩 사용량').fill('5')
        assert page.evaluate('state.cookingDialogue.conversation_context') is None
        page.get_by_role('button',name='조리로 돌아가기').click()
        say('그거 6g으로 고쳐줘')
        assert page.evaluate('state.cookingDialogue.capture.changes[0].quantity') == 5
        say('콩 5g으로 고쳐줘')
        assert page.evaluate('state.cookingDialogue.capture.unresolved_ingredient') is False, json.dumps(dialogue[-2:],ensure_ascii=False)
        page.get_by_role('button',name='조리 완료',exact=True).click()
        page.get_by_role('button',name='조리 기록 저장',exact=True).click()
        expect(page.locator('.cooking-review')).to_have_count(0)
        assert len(writes)==1 and writes[0].endswith('/review')
        assert page.evaluate('state.cookingDialogue') is None
        stored=db.execute('SELECT ingredients FROM kini_private.cooking_sessions WHERE id=?',(cooking['id'],)).fetchone()[0]
        assert 'recent_turns' not in stored and 'pending_question' not in stored
        assert db.execute('SELECT COUNT(*) FROM kini_private.meals').fetchone()[0]==0
        page.evaluate("api.loadReports()")
        pending = page.evaluate("state.nutritionReport.pending_cooking[0]")
        page.evaluate("b=>api.finishCookingMeal(null,{id:b.session_id,percentages:b.members.map(m=>({member_id:m.member_id,percent:80}))})", pending)
        page.evaluate("api.loadReports()")
        assert page.evaluate("state.nutritionReport.pending_cooking") == []
        assert len(writes)==2 and writes[-1].endswith('/eat')
        assert db.execute('SELECT COUNT(*) FROM kini_private.meals').fetchone()[0]==1
