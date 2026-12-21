"""Real local HTTP + Chrome E2E; AI/nutrition/chat are deterministic test doubles.
Run: python -m pip install playwright; python -m pytest tests/ui/test_live_flow.py -q
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from threading import Thread

import pytest
from werkzeug.serving import make_server


@pytest.fixture
def live(monkeypatch, tmp_path):
    monkeypatch.setenv('KINI_DB_PATH', str(tmp_path / 'flow.sqlite3'))
    monkeypatch.setenv('KINI_USE_OPENAI', '0')
    import app.main as main
    from app.services.ai import recommendation_chain
    from app.services.ai.openai_client import FakeOpenAIRecommendationClient, OpenAIClientError
    from app.services.local_identity import create_account
    from app.services.recommendation_repository import open_db
    with closing(open_db()) as db:
        create_account(db, 'browser-owner', 'synthetic-browser-password', 1)
        viewer = create_account(db, 'browser-viewer', 'synthetic-browser-password', 1)
        with db:
            db.execute("UPDATE account_households SET role='viewer' WHERE account_id=?", (viewer,))
    mode = {'error': False}
    class Fake:
        def explain(self, payload):
            if mode['error']:
                raise OpenAIClientError('test failure')
            return FakeOpenAIRecommendationClient().explain(payload)
    monkeypatch.setattr(recommendation_chain, 'configured_recommendation_client', lambda: Fake())
    monkeypatch.setattr(main, '_answer_question', lambda text: {'answer': '로컬 채팅 테스트 응답', 'question': text})
    monkeypatch.setattr(main, 'nutrition_for_food', lambda name: {'food_name': name, 'energy_kcal': 101, 'protein_g': 5, 'sodium_mg': 12, 'source': '테스트 영양 응답', 'serving_size': '100g'})
    server = make_server('127.0.0.1', 0, main.app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}', mode
    server.shutdown()
    thread.join(timeout=5)


@pytest.fixture
def browser_page():
    pw = pytest.importorskip('playwright.sync_api')
    executable = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(executable) if executable.exists() else None, headless=True)
        page = browser.new_page(viewport={'width':390,'height':844}, device_scale_factor=1)
        page.set_default_timeout(10000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        yield page
        assert not errors
        browser.close()


def sign_in(page, name='browser-owner', password='synthetic-browser-password'):
    page.get_by_label('로그인 ID', exact=True).fill(name)
    page.get_by_label('비밀번호').fill(password)
    with page.expect_response(lambda r: r.url.endswith('/api/auth/login')) as login:
        page.get_by_role('button', name='로그인', exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    return login.value.json().get('access_token')


def open_recommend(page, base, name='browser-owner', *, from_home=False, token=None):
    page.goto(base + '/mobile')
    if token is None:
        token = sign_in(page, name)
    members = page.request.get(base + '/api/households/1', headers={'Authorization': f'Bearer {token}'}).json()['members']
    member = next(m for m in members if m['id'] == 3)
    entry = '.home-recommendation-link' if from_home else '[data-view-link=recommend]'
    page.locator(entry).click()
    page.get_by_role('button', name=member['name'], exact=True).click()
    if from_home:
        request_recommend(page)


def reopen_home(page):
    page.locator('[data-view-link=inventory]:visible').first.click()
    page.locator('[data-view-link=home]:visible').first.click()


@pytest.mark.parametrize('width', [390, 1440])
def test_purchase_suggestions_refresh_depleted_stock_and_failure(live, browser_page, width):
    from uuid import uuid4
    from playwright.sync_api import expect
    from app.services import inventory_events
    from app.services.recommendation_repository import open_db
    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 900})
    page.goto(base + '/mobile')
    with page.expect_response('**/api/purchase-suggestions'):
        token = sign_in(page)
    panel = page.locator('.purchase-suggestions')
    expect(panel).to_contain_text('다 떨어진 재료가 없어요')
    with closing(open_db()) as db:
        lot = db.execute('''SELECT * FROM inventory_items WHERE household_id=1
            AND quantity_g>0 ORDER BY id LIMIT 1''').fetchone()
        with db:
            db.execute("UPDATE inventory_items SET storage_location='refrigerator' WHERE id=?", (lot['id'],))
        name = db.execute('SELECT name FROM ingredients WHERE id=?', (lot['ingredient_id'],)).fetchone()['name']
        event = inventory_events.ingest(db, token, dict(client_event_id=str(uuid4()), source='manual', action='stock_out', detected_label=name))
        inventory_events.confirm(db, token, event['event_id'], dict(ingredient_id=lot['ingredient_id'], inventory_item_id=lot['id'], quantity_g=lot['quantity_g']))
    with page.expect_response('**/api/purchase-suggestions') as result:
        reopen_home(page)
    assert result.value.status == 200
    row = panel.locator('.purchase-suggestion-item').filter(has_text=name)
    expect(row).to_contain_text('최근 30일 사용 1회')
    expect(row).to_contain_text('최근 사용')
    expect(row).not_to_contain_text('등록 잔량')
    criteria = panel.locator('.purchase-suggestion-criteria')
    expect(criteria).not_to_have_attribute('open', '')
    criteria.locator('summary').click()
    expect(criteria.get_by_text('외부 구매 연결·주문·결제는 제공하지 않습니다.', exact=False)).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    with closing(open_db()) as db:
        event = inventory_events.ingest(db, token, dict(client_event_id=str(uuid4()), source='manual', action='stock_in', detected_label=name))
        inventory_events.confirm(db, token, event['event_id'], dict(ingredient_id=lot['ingredient_id'], quantity_g=1))
    reopen_home(page)
    expect(row).to_have_count(0)
    expect(panel).to_contain_text('다 떨어진 재료가 없어요')
    def unavailable(route):
        route.fulfill(status=503, json={'error': '구매 제안 조회 실패'})

    page.route('**/api/purchase-suggestions', unavailable)
    reopen_home(page)
    expect(panel.get_by_text('구매 제안을 불러오지 못했어요.', exact=True)).to_be_visible()
    retry = panel.get_by_role('button', name='구매 제안 다시 불러오기')
    expect(retry).to_be_enabled()
    expect(panel).not_to_contain_text('다 떨어진 재료가 없어요')
    page.unroute('**/api/purchase-suggestions', unavailable)
    retry.click()
    expect(panel).to_contain_text('다 떨어진 재료가 없어요')


@pytest.mark.parametrize(('device', 'width'), [('mobile', 390), ('fridge', 1440)])
def test_purchase_suggestions_pages_use_the_same_results(live, browser_page, device, width):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 900})
    names = [f'시연 재료 {i:02d}' for i in range(1, 18)]
    results = [{'name': name, 'use_count': 1, 'last_used_at': '2026-12-10T12:00:00+09:00'}
               for name in names]
    requests = []

    def respond(route):
        requests.append(route.request.method)
        items = results[:5] if len(requests) == 3 else results
        route.fulfill(json={'items': items, 'start_date': '2026-11-12', 'end_date': '2026-12-11',
                            'notice': '구매 제안 검수용 데이터'})

    page.route('**/api/purchase-suggestions', respond)
    page.goto(f'{base}/{device}')
    sign_in(page)
    panel = page.locator('.purchase-suggestions')
    headings = panel.locator('.purchase-suggestion-item h3')
    pager = panel.get_by_role('navigation', name='구매 제안 페이지')
    previous = pager.get_by_role('button', name='이전 구매 제안')
    next_page = pager.get_by_role('button', name='다음 구매 제안')

    expect(headings).to_have_text(names[:5])
    expect(panel.get_by_role('button', name='구매 제안 확인', exact=True)).to_have_count(0)
    expect(previous).to_be_disabled()
    expect(pager).to_contain_text('1 / 4')
    for start in (5, 10, 15):
        next_page.click()
        expect(headings).to_have_text(names[start:start + 5])
    expect(pager).to_contain_text('4 / 4')
    expect(next_page).to_be_disabled()
    previous.click()
    expect(headings).to_have_text(names[10:15])
    page.locator('[data-view-link=home]:visible').first.click()
    expect(headings).to_have_text(names[10:15])
    assert requests == ['GET']
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')

    reopen_home(page)
    expect(headings).to_have_text(names[:5])
    expect(pager).to_contain_text('1 / 4')
    expect(previous).to_be_disabled()
    reopen_home(page)
    expect(panel).to_contain_text('5개 재료')
    expect(headings).to_have_text(names[:5])
    expect(pager).to_have_count(0)
    assert requests == ['GET', 'GET', 'GET']


def request_recommend(page):
    page.locator('.picker-actions .primary').click()
    page.locator('body[aria-busy=false]').wait_for()


@pytest.mark.parametrize('view,path', [
    ('inventory', '**/api/data/inventory'),
    ('report', '**/api/reports/nutrition?**'),
])
def test_slow_view_read_does_not_lock_navigation(live, browser_page, view, path):
    from playwright.sync_api import expect
    base, _ = live
    page = browser_page
    page.goto(base + '/mobile')
    sign_in(page)
    # Let the home inventory read finish before holding the next read open.
    expect(page.locator('[data-view-link=profile]:visible')).to_be_enabled()
    pending = []
    page.route(path, lambda route: pending.append(route))
    with page.expect_request(lambda request: '/api/' in request.url and
                             ('inventory' in request.url if view == 'inventory' else '/reports/nutrition?' in request.url)):
        page.locator(f'[data-view-link={view}]:visible').click()
    expect(page.locator('body')).to_have_attribute('aria-busy', 'false')
    profile = page.locator('[data-view-link=profile]:visible')
    expect(profile).to_be_enabled()
    profile.click()
    expect(page).to_have_url(base + '/mobile#profile')
    # The pending request must not pull the user back to the old screen.
    for route in pending:
        route.abort()
    expect(page).to_have_url(base + '/mobile#profile')


def test_thinq_demo_menu_opens_kini_login_even_with_existing_session(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.goto(base + '/mobile')
    sign_in(page)
    home_heading = page.get_by_role('heading', name='오늘은 무엇을 먹을까요?', exact=True)
    expect(home_heading).to_be_visible()

    demo_url = base + '/thinq'
    page.goto(demo_url)
    expect(page.get_by_role('heading', name='wonjoon 홈', exact=True)).to_be_visible()
    page.get_by_role('link', name='메뉴', exact=True).click()
    expect(page).to_have_url(demo_url + '#menu')
    menu_list = page.get_by_role('region', name='메뉴 목록')
    assert menu_list.evaluate('(list) => list.scrollHeight > list.clientHeight')
    page.get_by_role('link', name='홈', exact=True).click()
    expect(page).to_have_url(demo_url + '#home')
    page.get_by_role('link', name='메뉴', exact=True).click()
    page.get_by_role('link', name='제품 및 앱 활용', exact=True).click()
    login_name = page.get_by_label('로그인 ID', exact=True)
    expect(login_name).to_be_visible()
    page.reload()
    expect(login_name).to_be_visible()

    page.goto(demo_url + '#menu')
    page.get_by_role('link', name='ThinQ Recipe', exact=True).click()
    expect(login_name).to_be_visible()
    page.goto(demo_url + '#menu')
    kini_entry = page.get_by_role('link', name='ThinQ KINI', exact=True)
    page.wait_for_function('''() => {
      const logo = document.querySelector('.kini-entry img');
      return logo.complete && logo.naturalWidth > 0;
    }''')
    kini_entry.click()
    expect(login_name).to_be_visible()
    sign_in(page)
    expect(home_heading).to_be_visible()
    expect(page).to_have_url(base + '/mobile#home')
    page.reload()
    expect(home_heading).to_be_visible()


def test_mobile_hides_household_navigation_until_sign_in(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.goto(base + '/mobile')
    login = page.get_by_role('button', name='로그인', exact=True)
    family = page.locator('#household-settings')
    navigation = page.locator('.sidebar')
    expect(login).to_be_visible()
    expect(family).to_be_hidden()
    expect(navigation).to_be_hidden()
    expect(page.locator('#device-switcher')).to_be_hidden()

    sign_in(page)
    expect(family).to_be_visible()
    expect(navigation).to_be_visible()
    expect(page.locator('#device-switcher')).to_be_hidden()
    mic = navigation.get_by_role('button', name='음성 서비스', exact=True)
    expect(mic).to_be_visible()
    expect(mic).to_be_enabled()
    nav_box, mic_box = navigation.bounding_box(), mic.bounding_box()
    assert mic_box['x'] + mic_box['width'] / 2 == pytest.approx(nav_box['x'] + nav_box['width'] / 2, abs=1)
    family.click()
    expect(page).to_have_url(base + '/mobile#profile')
    page.locator('#profile-options summary').click()
    page.get_by_role('button', name='로그아웃', exact=True).click()
    expect(login).to_be_visible()
    expect(family).to_be_hidden()
    expect(navigation).to_be_hidden()


def test_mobile_selection_prepares_once_without_holding_up_the_recommendation(live, browser_page):
    from playwright.sync_api import expect
    base, _ = live
    page = browser_page
    page.add_init_script('window.KINI_PREPARE_RECOMMENDATIONS = true;')
    pending = []
    def prepare(route):
        if not pending:
            pending.append(route)
        else:
            route.fulfill(json={'prepared':True})
    page.route('**/api/recommendations/prepare', prepare)
    with page.expect_request(base + '/api/recommendations/prepare') as request:
        open_recommend(page, base)
    assert request.value.post_data_json == {'household_id': 1, 'participant_ids': [3]}
    submit = page.get_by_role('button', name='맞춤 메뉴 추천받기', exact=True)
    expect(submit).to_be_enabled()
    with page.expect_response(base + '/api/recommendations'):
        submit.click()
    assert len(pending) == 1
    # The first attempt was still in flight when the user asked for a menu.
    # Replenish once for the next request, with the same participants.
    with page.expect_response(lambda reply: reply.url == base + '/api/recommendations/prepare'
                              and reply.status == 200) as next_response:
        pending[0].fulfill(status=503, json={'error': 'unavailable'})
    assert next_response.value.request.post_data_json == request.value.post_data_json
    expect(page.get_by_role('button', name='다시 추천받기', exact=True)).to_be_enabled()
    expect(page.get_by_role('heading', name='맞춤 메뉴 ·', exact=False)).to_be_visible()


def test_mobile_and_fridge_share_recommendation_features(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    recipe = {'external_id': 'tomato', 'name': '토마토 수프', 'image_url': '/static/images/ingredients/tomato.webp'}
    catalog_requests = []
    page.on('request', lambda request: catalog_requests.append(request.url)
            if request.url.split('?', 1)[0] == base + '/api/data/catalog/recipes' else None)
    page.route('**/api/data/inventory/recipes', lambda route: route.fulfill(json={
        'catalog_available': True,
        'ready': [{**recipe, 'matched': [], 'missing': [], 'unverified': []}],
        'needs_review': [],
    }))
    page.route('**/api/data/catalog/recipes/tomato', lambda route: route.fulfill(json={'item': {
        **recipe, 'ingredients_text': '토마토 80g', 'steps': ['토마토를 썰어요.', '재료를 끓여요.'],
    }}))
    page.goto(base + '/mobile')
    sign_in(page)
    expect(page.locator('.home-recommendation-link')).to_contain_text('메뉴 추천')
    expect(page.get_by_role('heading', name='오늘은 누가 식사하나요?')).to_have_count(0)
    header = page.get_by_role('banner')
    expect(header.get_by_role('button', name='메뉴', exact=True)).to_have_count(0)
    expect(header.get_by_role('button', name='가족 관리', exact=True)).to_be_visible()
    navigation = page.get_by_role('navigation', name='주요 메뉴')
    expect(navigation.locator('[data-view-link]')).to_have_text(['홈', '식재료', '메뉴 추천', '영양 관리'])
    navigation.get_by_role('button', name='메뉴 추천', exact=True).click()
    expect(page).to_have_url(base + '/mobile#recommend')
    expect(page.get_by_role('button', name='맞춤 메뉴 추천받기', exact=True)).to_be_visible()
    expect(page.get_by_label('조리 제한 시간 (분)')).to_be_visible()
    expect(page.get_by_text('레시피 찾기', exact=True)).to_have_count(0)
    page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).click()
    page.get_by_role('button', name='토마토 수프 조리법 보기').click()
    detail = page.get_by_role('dialog', name='토마토 수프')
    expect(detail.get_by_text('토마토 80g')).to_be_visible()
    assert detail.evaluate('(dialog) => dialog.clientWidth === innerWidth && dialog.clientHeight === innerHeight')
    detail.locator('.recipe-steps > summary').click()
    expect(detail.get_by_role('listitem')).to_have_text(['토마토를 썰어요.', '재료를 끓여요.'])
    detail.get_by_role('button', name='닫기').click()
    expect(detail).to_be_hidden()
    assert page.evaluate('document.documentElement.scrollWidth === innerWidth')
    page.goto(base + '/fridge#recommend')
    expect(page).to_have_url(base + '/fridge#recommend')
    expect(navigation.locator('[data-view-link]')).to_have_text(['홈', '식재료', '메뉴 추천', '영양 관리'])
    expect(page.get_by_role('button', name='메뉴', exact=True)).to_have_count(0)
    expect(page.get_by_label('조리 제한 시간 (분)')).to_be_visible()
    page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).click()
    expect(page.get_by_role('button', name='토마토 수프 조리법 보기')).to_be_visible()
    assert catalog_requests == []
    navigation.get_by_role('button', name='홈', exact=True).click()
    expect(page.get_by_role('heading', name='오늘은 누가 식사하나요?')).to_have_count(0)
    page.locator('.home-recommendation-link').click()
    expect(page).to_have_url(base + '/fridge#recommend')
    expect(page.get_by_role('heading', name='식사 대상')).to_be_visible()


@pytest.mark.parametrize(('detail_device', 'missing_weight'), [('fridge', False), ('mobile', False), ('mobile', True)])
def test_recommendation_cards_show_three_recipes_with_photos_and_lightweight_copy(
        live, browser_page, detail_device, missing_weight):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': 1280, 'height': 850})
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    member = '10000000-0000-4000-8000-000000000002'
    request_id = '10000000-0000-4000-8000-000000000003'
    menu = ['식혜 팥빙수', '수삼과 당근을 곁들인 달콤하고 향긋한 수제 정과', '잡곡강정']
    menu += [f'추천 메뉴 {index}' for index in range(4, 31)]
    warning = 'DB에 등록된 추정 조리 시간입니다.'
    serving_warning = '재료량 기반 추정 인분입니다.'
    result = {
        'status': 'recommendations_available', 'request_id': request_id, 'participant_ids': [member],
        'requires_confirmation': True, 'data_quality': 'confirmation_required', 'warnings': [warning],
        'message': '서버가 반환한 후보입니다. 재료와 데이터 품질을 확인해 주세요.',
        'recommendations': [
            {'recipe_id': f'recipe:{index}', 'catalog_recipe_id': f'recipe:{index}', 'name': name,
             'cook_time_minutes': 15, 'cook_time_status': 'estimated', 'servings': None if index == 1 else 1,
             'ingredients': [{'name': '물', 'quantity_g': 10}], 'steps': ['1. 팥을 삶는다.'],
             'image_url': f'https://www.foodsafetykorea.go.kr/upload/recipe-{index}.png',
             'warnings': [warning, serving_warning], 'requires_confirmation': True,
             'data_quality': 'confirmation_required',
             'nutrition_status': 'estimated' if index != 1 else 'published',
             'nutrition_per_serving': None if index == 5 else {
                 'energy_kcal': 1250.5 if index == 2 else 136,
                 'protein_g': 41.1 if index == 1 else 3.6,
                 'carbohydrate_g': 21.4, 'fat_g': 2.3, 'sodium_mg': 12345.6 if index == 2 else 5,
                 'sugar_g': 0, 'fiber_g': None}}
            for index, name in enumerate(menu)
        ],
    }
    result['recommendations'][4].update(
        ingredients=[{'name':'간장','quantity_g':10}],
        source_preview={'names':['진간장'], 'snapshot':'a'*64, 'label_checks':['진간장']})
    replies = {
        'auth/login': {'access_token': 'synthetic-token', 'household_id': account, 'role': 'owner', 'expires_at': 4102444800},
        f'households/{account}': {'id': account, 'name': '합성 가구', 'members': [{'id': member, 'name': '엄마'}]},
        'recommendations': result,
        f'recommendations/{request_id}': result,
        'data/inventory/recipes': {'catalog_available': True, 'needs_review': [], 'ready': [
            {'external_id': 'R1', 'name': menu[0], 'matched': [], 'missing': [], 'unverified': []}]},
        'data/catalog/recipes/R1': {'cooking_available': True, 'item': {
            'source': '10000recipe', 'name': menu[0], 'steps': ['팥을 삶는다.']}},
        'recipes/recipe:0/instructions': {'status': 'linked', 'steps': ['1. 팥을 삶는다.', '2) 팥을 으깬다.']},
        'cooking-sessions': {'id': 'synthetic-cooking', 'status': 'active', 'menu_name': menu[0],
                             'ingredients': [{'name': '물', 'quantity_g': 20}, {'name': '소금', 'quantity_g': 0.5}],
                             'planned_servings': 2, 'steps': ['팥을 삶는다.', '팥을 으깬다.']},
    }

    inspection_count = 0
    pending_inspections = []
    recommendation_requests = []
    instruction_requests = []
    cooking_requests = []
    cancel_requests = []

    def synthetic_api(route):
        nonlocal inspection_count
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == 'recommendations' and route.request.method == 'POST':
            recommendation_requests.append(route.request.post_data_json)
        if path.endswith('/instructions'):
            instruction_requests.append(path)
        if path == 'cooking-sessions':
            cooking_requests.append(route.request.post_data_json)
        if path == 'cooking-sessions/synthetic-cooking/cancel':
            cancel_requests.append(route.request.post_data_json)
            if missing_weight and len(cancel_requests) == 1:
                route.fulfill(status=409, json={'error': '조리 취소 결과를 확인해 주세요.'})
            else:
                route.fulfill(json={'id':'synthetic-cooking', 'status':'cancelled'})
            return
        if path == f'recommendations/{request_id}/preparation':
            payload = route.request.post_data_json
            action = payload['action']
            if payload.get('preparation_token'):
                route.fulfill(status=400, json={'error': '요청 항목과 조건을 확인해 주세요.'})
                return
            if action == 'inspect':
                inspection_count += 1
                pending_inspections.append((route, {'status': 'preparation_required', 'preparation': {
                    'snapshot': 'synthetic-snapshot', 'recipe_servings': 1,
                    'steps': replies['recipes/recipe:0/instructions']['steps'],
                    'planned_servings': 2,
                    'published_nutrition_available': True,
                    'lines': [{'line_index': 0, 'name': '물', 'ingredient_id': 'ingredient:water',
                               'quantity_g': 10, 'ingredient_options': [
                                   {'ingredient_id': 'ingredient:water', 'name': '물',
                                    'nutrition_selection_required': True,
                                    'use_recipe_water_nutrition': True}]},
                              {'line_index': 1, 'name': '소금', 'ingredient_id': 'ingredient:salt',
                               'quantity_g': None if missing_weight else 0.25, 'ingredient_options': [
                                   {'ingredient_id': 'ingredient:salt', 'name': '소금'}]}],
                }}))
            else:
                count = payload['confirmation']['planned_servings']
                route.fulfill(json={'status': 'preparation_confirmed', 'preparation_token': f'synthetic-confirmation-{count}',
                                    'planned_servings': count, 'nutrition_per_serving': {
                                        'energy_kcal': 142 if count == 3 else 136, 'protein_g': 3.6, 'sodium_mg': 5,
                                        'carbohydrate_g': 21.4, 'fat_g': 2.3, 'sugar_g': None, 'fiber_g': 0.7,
                                    }})
            return
        route.fulfill(status=401 if path == 'auth/session' else 200, json=replies.get(path, {}))

    page.route('**/api/**', synthetic_api)
    page.route('https://www.foodsafetykorea.go.kr/upload/recipe-*.png', lambda route:
               route.fulfill(path=str(Path('app/static/images/kini-logo.png').resolve()), content_type='image/png'))
    page.goto(f'{base}/{detail_device}#recommend')
    sign_in(page)
    page.get_by_role('checkbox', name='전체 선택').check()
    expect(page.locator('.picker-actions > button + .data-note')).to_have_text('1명 선택')
    required = page.get_by_label('반드시 포함할 재료 (쉼표로 구분)')
    featured = page.get_by_label('주재료로 원하는 재료 (쉼표로 구분)')
    required.press_sequentially('달걀,두부')
    featured.press_sequentially('닭가슴살')
    expect(required).to_have_value('달걀,두부')
    request_recommend(page)
    assert recommendation_requests[0]['required_ingredients'] == ['달걀', '두부', '닭가슴살']
    assert recommendation_requests[0]['featured_ingredients'] == ['닭가슴살']
    grid = page.locator('.recommendation-card-grid')
    expect(grid.get_by_role('heading')).to_have_text(menu[:3])
    expect(grid.get_by_text('확인 필요', exact=True)).to_have_count(0)
    expect(grid.get_by_text('레시피 영양은 재료와 분량을 바탕으로 추정한 참고값입니다.', exact=True)).to_have_count(2)
    expect(grid.locator('.recommendation-card-nutrition > p')).to_have_text(['1인분 영양'] * 3)
    last_card = grid.locator('article').nth(2)
    expect(last_card.locator('.nutrient-grid dt')).to_have_text(['열량 kcal', '단백질 g', '나트륨 mg'])
    expect(last_card.locator('.nutrient-grid dd')).to_have_text(['1,250.5', '3.6', '12,345.6'])
    assert grid.locator('article').evaluate_all(
        '(cards) => new Set(cards.map(card => card.offsetTop)).size') == 1
    page.wait_for_function('''device => {
      const photos = [...document.querySelectorAll('.recommendation-card-grid img')];
      return photos.length === 3 && photos.every(img => {
        const heading = img.closest('article').querySelector('h3').getBoundingClientRect();
        const photo = img.getBoundingClientRect();
        return img.naturalWidth > 0 && (device === 'mobile' ? photo.bottom <= heading.top : heading.bottom <= photo.top);
      });
    }''', arg=detail_device)
    for text in (result['message'], warning, '추천 근거와 제외된 후보', '공개 DB 레시피'):
        expect(page.get_by_text(text, exact=False)).to_have_count(0)
    pager = page.get_by_role('navigation', name='맞춤 메뉴 페이지')
    expect(page.get_by_role('button', name='음성으로 메뉴 변경', exact=True)).to_have_count(0)
    expect(page.get_by_role('navigation', name='주요 메뉴').get_by_role('button', name='음성 서비스')).to_be_enabled()
    previous = pager.get_by_role('button', name='이전 맞춤 메뉴')
    next_page = pager.get_by_role('button', name='다음 맞춤 메뉴')
    refinement = page.get_by_role('heading', name='KINI와 이야기하며 메뉴 바꾸기', exact=True)
    assert refinement.bounding_box()['y'] > pager.bounding_box()['y']
    expect(previous).to_be_disabled()
    expect(pager.get_by_text('1 / 10')).to_be_visible()
    next_page.click()
    expect(grid.get_by_role('heading')).to_have_text(menu[3:6])
    expect(grid.locator('.recommendation-card-nutrition > p')).to_have_text(['1인분 영양', '1인분 영양', '영양 정보 미제공'])
    expect(grid.locator('article img')).to_have_count(3)
    expect(pager.get_by_text('2 / 10')).to_be_visible()
    grid.get_by_role('button', name=f'{menu[4]} 조리법 확인').click()
    quick = page.get_by_role('dialog', name=menu[4], exact=True)
    quick_start = quick.get_by_role('button', name='이 재료로 조리 시작')
    expect(quick_start).to_be_enabled()
    expect(quick_start).to_be_in_viewport()
    expect(quick.get_by_text('재료와 분량을 확인한 뒤 시작해 주세요.', exact=True)).to_be_visible()
    expect(quick).not_to_contain_text('알레르기')
    quick.locator('summary').filter(has_text='재료와 조리 순서').click()
    expect(quick.locator('.recipe-ingredient-text')).to_have_text('간장 (진간장) 10g')
    assert inspection_count == 0
    if detail_device == 'fridge':
        page.route('**/api/cooking-sessions', lambda route: route.fulfill(
            status=400, json={'code':'preparation_refresh_required', 'error':'다시 확인해 주세요.'}), times=1)
        with page.expect_request('**/cooking-sessions') as attempted, page.expect_request('**/preparation'):
            quick_start.click()
        assert attempted.value.post_data_json['preparation'] == {'confirmed':True, 'source_preview':'a'*64}
        expect(quick_start).to_be_disabled()
        pending, updated = pending_inspections.pop()
        pending.fulfill(json=updated)
        expect(quick.get_by_text('추천 이후 정보가 바뀌었어요.', exact=False)).to_be_visible()
        expect(quick_start).to_be_enabled()
        expect(quick).not_to_contain_text('알레르기')
        assert not cooking_requests
        inspection_count = 0
    quick.get_by_role('button', name='닫기', exact=True).click()
    grid.get_by_role('button', name=f'{menu[3]} 조리법 확인').click()
    next_detail = page.get_by_role('dialog', name=menu[3], exact=True)
    expect(next_detail.get_by_role('img', name=f'{menu[3]} 완성 사진')).to_be_visible()
    expect(next_detail.get_by_role('button', name='이 재료로 조리 시작')).to_be_disabled()
    assert len(pending_inspections) == 1
    next_detail.get_by_role('button', name='닫기', exact=True).click()
    pending_inspections.clear()
    for _ in range(8):
        next_page.click()
    expect(next_page).to_be_disabled()
    expect(grid.get_by_role('heading')).to_have_text(menu[-3:])
    for _ in range(9):
        previous.click()
    expect(grid.get_by_role('heading')).to_have_text(menu[:3])
    assert len(recommendation_requests) == 1 and recommendation_requests[0]['result_limit'] == 30
    layouts = {'fridge': [(1060, 1), (820, 1), (740, 1), (700, 1), (320, 3), (390, 3)],
               'mobile': [(390, 2), (550, 2), (740, 1), (820, 1)]}
    for width, rows in layouts[detail_device]:
        page.set_viewport_size({'width': width, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert grid.locator('article').evaluate_all(
            '(cards) => new Set(cards.map(card => card.offsetTop)).size') == rows, (detail_device, width)
        overflowing = grid.locator('.nutrient-grid :is(dt, dd)').evaluate_all('''values => values.flatMap(value => {
          const range = document.createRange();
          range.selectNodeContents(value);
          const lines = range.getClientRects();
          const bounds = value.getBoundingClientRect();
          return lines.length === 1 && lines[0].right <= bounds.right + 1 ? [] :
            [{text: value.textContent, available: bounds.width, rendered: lines[0]?.width}];
        })''')
        assert not overflowing, (width, overflowing)
        assert grid.locator('.recommendation-card-heading').evaluate_all('''headings => headings.every(heading =>
          heading.querySelector('h3').getBoundingClientRect().bottom <= heading.querySelector('.badge').getBoundingClientRect().top)''')
        metric_rows = grid.locator('.nutrient-grid').evaluate_all('''grids => grids.map(grid =>
          new Set([...grid.children].map(metric => metric.offsetTop)).size)''')
        assert len(set(metric_rows)) == 1
        misaligned = grid.locator('article').evaluate_all('''cards => {
          const positions = new Map();
          const selectors = ['h3', '.recommendation-card-heading .badge', '.public-recipe-photo',
            '.recommendation-card-portion', '.nutrient-grid', '.recommendation-card-notices',
            'article > .badge', 'button'];
          return cards.flatMap(card => selectors.flatMap(selector => {
            const element = card.querySelector(selector);
            if (!element) return [];
            const key = `${card.offsetTop}:${selector}`;
            const top = element.getBoundingClientRect().top;
            if (!positions.has(key)) positions.set(key, top);
            return Math.abs(top - positions.get(key)) > 1 ?
              [{selector, top, expected: positions.get(key), rows: getComputedStyle(card).gridTemplateRows}] : [];
          }));
        }''')
        assert not misaligned, (detail_device, width, misaligned)
        if width == 1060:
            assert metric_rows == [1, 1, 1]
            headings = grid.get_by_role('heading').all()
            assert headings[1].bounding_box()['height'] > headings[0].bounding_box()['height']
            expect(grid.locator('.recommendation-card-portion')).to_have_count(2)
    nutrition_labels = ['열량', '단백질', '탄수화물', '지방', '나트륨', '당류', '식이섬유']
    grid.get_by_role('button', name='식혜 팥빙수 조리법 확인').click()
    detail = page.get_by_role('dialog', name='식혜 팥빙수', exact=True)
    expect(detail.get_by_text('재료·분량 기준 · 1인분 영양', exact=True)).to_be_visible()
    expect(detail.locator('.recipe-nutrition dt')).to_have_text(nutrition_labels)
    assert detail.evaluate('(dialog) => dialog.scrollWidth <= dialog.clientWidth')
    start = detail.get_by_role('button', name='이 재료로 조리 시작')
    expect(start).to_be_disabled()
    expect(start).to_be_in_viewport()
    assert len(pending_inspections) == 1
    page.keyboard.press('Escape')
    pending_inspections.clear()
    if detail_device == 'mobile':
        page.set_viewport_size({'width': 390, 'height': 844})
    grid.get_by_role('button', name='식혜 팥빙수 조리법 확인').click()
    nutrition = detail.locator('.recipe-nutrition')
    expect(nutrition.locator('dt')).to_have_text(nutrition_labels)
    expect(nutrition.locator('dd')).to_have_text(['136 kcal', '3.6 g', '21.4 g', '2.3 g', '5 mg', '0 g', '미제공'])
    photo = detail.get_by_role('img', name='식혜 팥빙수 완성 사진', exact=True)
    expect(photo).to_be_visible()
    expect(photo).to_have_attribute('src', result['recommendations'][0]['image_url'])
    for text in (warning, serving_warning, '추가 확인 필요', '사용자 확인 필요'):
        expect(detail.get_by_text(text, exact=True)).to_have_count(0)
    expect(detail.get_by_text('조리 순서 확인', exact=True)).to_have_count(0)
    expect(detail.get_by_text('재료·인분 확인하기', exact=True)).to_have_count(0)
    disclosure = detail.locator('details.recipe-ingredients')
    summary = disclosure.locator('summary').filter(has_text='재료와 조리 순서')
    expect(summary).to_be_visible()
    assert disclosure.get_attribute('open') is None
    expect(start).to_be_disabled()
    assert inspection_count == 3
    expected_inspections = 3
    if detail_device == 'mobile' and not missing_weight:
        page.keyboard.press('Escape')
        pending_inspections.clear()
        expected_inspections += 1
        page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).click()
        page.get_by_role('button', name=f'{menu[0]} 조리법 보기').click()
        detail.get_by_role('button', name='재료 확인', exact=True).click()
    else:
        summary.click()
    ingredients = disclosure.locator('.recipe-ingredient-text')
    expect(ingredients).to_have_text('물 10g')
    expect(disclosure.locator('.cooking-instructions li')).to_have_text(['팥을 삶는다.'])
    expect(start).to_be_disabled()
    expect(start).to_be_in_viewport()
    assert len(pending_inspections) == 1
    pending, response = pending_inspections.pop()
    if detail_device == 'fridge':
        with page.expect_request('**/preparation'):
            pending.fulfill(status=504, json={'ai_error_code': 'deadline_exceeded'})
        expect(start).to_be_disabled()
        assert len(pending_inspections) == 1
        pending, response = pending_inspections.pop()
        pending.fulfill(status=504, json={'ai_error_code': 'deadline_exceeded'})
        expect(detail.get_by_text('재료 확인이 지연됐어요.', exact=False)).to_be_visible()
        expect(ingredients).to_have_text('물 10g')
        expect(start).to_be_disabled()
        assert not cooking_requests
        with page.expect_request('**/preparation'):
            detail.get_by_role('button', name='다시 확인', exact=True).click()
        pending, response = pending_inspections.pop()
        expected_inspections += 2
    pending.fulfill(json=response)
    expect(ingredients).to_have_text('물 20g, 소금' if missing_weight else '물 20g, 소금 0.5g')
    expect(disclosure.locator('.recipe-ingredient:visible')).to_have_count(int(missing_weight))
    expect(disclosure.get_by_text('재료 · 전체 2인분 기준', exact=True)).to_be_visible()
    steps = disclosure.locator('.cooking-instructions')
    expect(steps.locator('li')).to_have_text(['팥을 삶는다.', '팥을 으깬다.'])
    assert ingredients.bounding_box()['y'] < steps.bounding_box()['y']
    expect(detail.get_by_text('실제 사용할 재료와 인분 확인', exact=True)).to_have_count(0)
    expect(detail.get_by_role('checkbox')).to_have_count(0)
    expect(disclosure.locator('select:visible, input:visible')).to_have_count(int(missing_weight))
    expect(photo).to_be_visible()
    expect(nutrition).to_be_visible()
    assert detail.evaluate('(dialog) => dialog.scrollWidth <= dialog.clientWidth')
    expect(start).to_be_enabled()
    if missing_weight:
        start.click()
        expect(detail.get_by_text('모든 재료의 식품과 실제 중량을 확인해 주세요.', exact=True)).to_be_visible()
        assert cooking_requests == []
        detail.get_by_role('spinbutton', name='소금 전체 사용량(g)').fill('0.5')
        expect(ingredients).to_have_text('물 20g, 소금 0.5g')
    summary.click()
    expect(start).to_be_visible()
    summary.press('Enter')
    expect(start).to_be_visible()
    assert inspection_count == expected_inspections
    assert instruction_requests == []
    assert cooking_requests == []
    requests = []
    page.on('request', lambda request: requests.append(request.url.split('/api/')[-1]))
    with page.expect_request(lambda request: request.url.endswith('/cooking-sessions')) as submitted:
        start.click()
    body = submitted.value.post_data_json['preparation']
    assert body['snapshot'] == 'synthetic-snapshot' and body['confirmed'] is True
    assert body['planned_servings'] == 2
    assert body['lines'] == [
        {'line_index': 0, 'ingredient_id': 'ingredient:water', 'quantity_g': 20},
        {'line_index': 1, 'ingredient_id': 'ingredient:salt', 'quantity_g': 0.5},
    ]
    expect(page).to_have_url(f'{base}/{detail_device}#cook')
    expect(detail).to_be_hidden()
    assert len(cooking_requests) == 1
    assert 'preparation_token' not in cooking_requests[0]
    assert not any(path.startswith('recommendations/') for path in requests)
    assert instruction_requests == []
    guide = page.locator('details.cooking-review-recipe')
    expect(guide.locator('summary')).to_have_text('재료와 조리 순서')
    cooking = page.locator('[data-view=cook]')
    expect(cooking.locator('.cooking-menu .badge')).to_have_text('조리 중')
    dish = cooking.locator('.cooking-menu img')
    expect(dish).to_have_attribute('src', result['recommendations'][0]['image_url'])
    expect(dish).to_be_visible()
    expect(guide.locator('.recipe-ingredient-text')).to_be_visible()
    assert cooking.locator('h1').bounding_box()['y'] < dish.bounding_box()['y'] < guide.bounding_box()['y']
    assert guide.bounding_box()['y'] < cooking.locator('.cooking-review').bounding_box()['y']
    expect(guide.locator('h4')).to_have_text(['재료 · 전체 2인분 기준', '조리 순서'])
    expect(guide.locator('.recipe-ingredient-text')).to_have_text('물 20g, 소금 0.5g')
    assert guide.evaluate('(el) => el.scrollWidth <= el.clientWidth')
    expect(page.locator('#cooking-guide-steps li')).to_have_text(['팥을 삶는다.', '팥을 으깬다.'])
    expect(page.locator('#cooking-guide-steps li').last).to_be_visible()
    guide.locator('summary').click()
    expect(guide.locator('.recipe-ingredient-text')).to_be_hidden()
    guide.locator('summary').click()
    expect(guide.locator('.recipe-ingredient-text')).to_be_visible()
    assert instruction_requests == []
    expect(cooking.get_by_role('button', name='음성 입력 시작', exact=True)).to_have_count(0)
    expect(page.get_by_role('button', name='음성 서비스', exact=True)).to_be_visible()
    send = cooking.get_by_role('button', name='보내기', exact=True).bounding_box()
    finish = cooking.get_by_role('button', name='조리 완료', exact=True).bounding_box()
    assert finish['y'] >= send['y'] + send['height']
    assert abs(finish['x'] + finish['width'] - send['x'] - send['width']) < 1
    previous_request_count = len(recommendation_requests)
    cancel = page.locator('.heading-row').get_by_role('button', name='조리 취소', exact=True)
    cancel.click()
    prompt = page.get_by_role('dialog', name='조리를 취소하시겠어요?')
    expect(prompt).to_contain_text('식사 기록과 재고에는 반영되지 않습니다.')
    prompt.get_by_role('button', name='계속 조리하기').click()
    expect(cancel).to_be_visible()
    assert not cancel_requests
    cancel.click()
    confirm = prompt.get_by_role('button', name='조리 취소', exact=True)
    confirm.click()
    if missing_weight:
        expect(prompt.locator('#dialog-error')).to_be_visible()
        expect(page).to_have_url(f'{base}/{detail_device}#cook')
        confirm.click()
    expect(page).to_have_url(f'{base}/{detail_device}#recommend')
    assert cancel_requests == [{'confirmed':True}] * (2 if missing_weight else 1)
    expect(page.get_by_role('button', name='진행 중인 조리 보기')).to_have_count(0)
    request_recommend(page)
    expect(grid.get_by_role('heading')).to_have_text(menu[:3])
    assert len(recommendation_requests) == previous_request_count + 1


@pytest.mark.parametrize('short_ids',[False,True])
def test_voice_text_storage_notice_history_delete_and_no_automatic_resume(live,browser_page,short_ids):
    base,_=live;page=browser_page;writes=[];sid='10000000-0000-4000-8000-000000000099';saved=[];session_nonce=None
    page.add_init_script('window.KINI_VOICE_TEXT_STORAGE=true')
    def storage(route):
        req=route.request;body=req.post_data_json if req.method=='POST' else {}
        path=req.url.split('/api/recommendation-conversations',1)[1]
        if req.method=='POST': writes.append(body)
        if req.method=='POST' and not path:
            nonlocal sid,session_nonce
            session_nonce=body['session_id'];sid='CV000099' if short_ids else session_nonce
            value={'session_id':sid,'revision':0,'status':'active',**({'session_request_key':session_nonce} if short_ids else {})}
        elif req.method=='POST':
            value={'session_id':sid,'turn_id':f'CT{len(saved)+1:06}' if short_ids else body['turn_id'],
                **({'session_request_key':session_nonce,'turn_request_key':body['turn_id']} if short_ids else {}),
                'revision':body['base_revision']+1,'action':'refine',
                'status':'conditions_proposed','question':'20분·브로콜리 변경안','conditions':{
                    'household_id':1,'participant_ids':[3],'meal_type':'dinner','cook_time_limit_minutes':20,
                    'purchase_allowed':False,'required_ingredients':['브로콜리'],'featured_ingredients':['브로콜리'],
                    'excluded_ingredients':[],'nutrition_focus':[]}}
            saved.append(value)
        elif req.method=='DELETE': value={'deleted':True,'session_id':sid}
        elif not path: value={'sessions':[{'id':sid,'started_at':'synthetic date','status':'active'}]}
        else: value={'session_id':sid,'turns':saved,'messages':[{'role':'user','content':'브로콜리 먹고 싶어'}]}
        route.fulfill(status=200,json=value)
    page.route('**/api/recommendation-conversations**',storage)
    open_recommend(page,base);request_recommend(page)
    assert writes==[]
    assert page.get_by_text('원본 음성은 저장하지 않아요.',exact=False).is_visible()
    assert page.get_by_role('button',name='대화 기록 저장 시작',exact=True).count()==0
    assert page.get_by_text('조건을 처음 입력하거나 음성이 인식되면 대화 기록을 자동으로 저장하고',exact=False).is_visible()
    page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
    page.get_by_label('바꾸고 싶은 점').fill('브로콜리 먹고 싶어')
    page.get_by_role('button',name='KINI와 조건 조정',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert writes[0]['storage_notice_version']=='voice-text-30d-v1'
    assert writes[1]['input_mode']=='text' and writes[1]['base_revision']==0
    if short_ids:
        assert sid=='CV000099' and saved[0]['turn_id']=='CT000001'
        assert saved[0]['turn_request_key']==writes[1]['turn_id']
    assert page.locator('.recommendation-change-feedback.inline-success').inner_text() == (
        '조리 시간을 20분으로, 브로콜리 중심 메뉴로 바꿀게요.')
    page.get_by_role('button',name='저장한 대화 이력 조회',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    page.get_by_role('button',name='synthetic date · active · 대화 보기',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_text('나: 브로콜리 먹고 싶어',exact=True).is_visible()
    assert len(writes)==2
    page.get_by_role('button',name='이 대화 기록 삭제',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_role('button',name='대화 기록 저장 시작',exact=True).count()==0
    assert page.get_by_text('다음 조건 입력부터 대화 기록이 자동으로 저장됩니다.',exact=True).is_visible()
    page.reload();page.locator('body[aria-busy=false]').wait_for()
    assert len(writes)==2  # No microphone, model, session creation or execution on reload.


@pytest.mark.parametrize('device', ['mobile', 'fridge'])
def test_family_allergy_summary_distinguishes_confirmed_none_from_unknown(live,browser_page,device):
    base,_=live
    page=browser_page
    def allergy_states(route):
        response=route.fetch()
        body=response.json()
        assert len(body['members'])>=2
        body['members'][0].update(name='확인한 가족', allergies=[], allergy_status='none')
        body['members'][1].update(name='미확인 가족', allergies=[], allergy_status='unknown')
        route.fulfill(response=response,json=body)
    page.route('**/api/households/1',allergy_states)
    page.goto(f'{base}/{device}#profile')
    sign_in(page, 'browser-viewer')
    cards = page.locator('.family-card')
    confirmed = cards.filter(has=page.get_by_role('heading', name='확인한 가족', exact=True))
    unknown = cards.filter(has=page.get_by_role('heading', name='미확인 가족', exact=True))
    confirmed.get_by_text('없음', exact=True).wait_for()
    assert unknown.get_by_text('아직 확인하지 않았어요', exact=True).is_visible()
    page.get_by_role('button', name='확인한 가족 상세 보기').click()
    page.locator('.family-member-detail').get_by_text('없음', exact=True).wait_for()
    page.locator('#dialog-close').click()
    page.get_by_role('button', name='미확인 가족 상세 보기').click()
    assert page.locator('.family-member-detail').get_by_text('아직 확인하지 않았어요', exact=True).is_visible()
    assert page.get_by_role('dialog').get_by_role('button', name='저장', exact=True).count() == 0


@pytest.mark.parametrize(('device', 'width'), [('mobile', 390), ('fridge', 1280)])
def test_family_card_shows_profile_summary_in_header(live, browser_page, device, width):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 850})

    def profile_values(route):
        response = route.fetch()
        household = response.json()
        household['nutrition_profile_supported'] = True
        household['activity_level_supported'] = True
        household['members'][0].update(
            name='시연 첫째', age=39, reference_sex='male', height_cm=177, weight_kg=74,
            activity_level='active', allergies=['새우', '게', '우유'],
            constraints=[{'kind': 'excluded_ingredient', 'value': '버섯'}],
            preferences=[{'kind': 'nutrition_goal', 'value': 'sodium_management' if device == 'mobile' else '나트륨 줄이기'},
                         {'kind': 'like', 'value': '두부'},
                         {'kind': 'dislike', 'value': '향신료와 여러 가지 양념이 들어간 고기와 채소 반찬'}],
        )
        household['members'][1].update(name='시연 둘째', age=67, reference_sex=None, height_cm=None, weight_kg=None)
        route.fulfill(response=response, json=household)

    page.route('**/api/households/1', profile_values)
    page.goto(f'{base}/{device}#profile')
    sign_in(page)
    cards = page.locator('.family-grid')
    for name, summary in [('시연 첫째', '만 39세 · 남성'), ('시연 둘째', '만 67세 · 미정')]:
        header = cards.locator('.family-card-heading').filter(has=page.get_by_role('heading', name=name, exact=True))
        expect(header.locator('.family-card-summary')).to_have_text(summary)
    positions = cards.locator('.family-card').evaluate_all('''cards => cards.map(card => {
        const rect = card.getBoundingClientRect();
        return [rect.height, rect.bottom - card.querySelector(".family-card-actions").getBoundingClientRect().bottom];
    })''')
    assert len(positions) >= 2
    for values in zip(*positions):
        assert max(values) - min(values) <= 1
    first = cards.locator('.family-card').filter(has=page.get_by_role('heading', name='시연 첫째', exact=True))
    readout = first.locator('.family-card-detail')
    expect(readout.locator('dt')).to_have_text(['키·몸무게', '활동량', '알레르기', '건강 및 식단', '식습관 목표', '음식 취향'])
    expect(readout.locator('dd')).to_have_text([
        '177 cm · 74 kg', '활동적', '새우, 게, 우유', '제외 재료 버섯',
        '나트륨 섭취 관리', '두부 · 비선호 향신료와 여러 가지 양념이 들어간 고기와 채소 반찬',
    ])
    expect(cards.get_by_role('button', name='정보 수정')).to_have_count(0)
    cards.get_by_role('button', name='시연 첫째 상세 보기').click()
    editor = page.get_by_role('dialog', name='가족 정보 수정')
    expect(editor.get_by_label('가족 호칭', exact=True)).to_have_value('시연 첫째')
    expect(editor.get_by_label('나이', exact=True)).to_have_value('39')
    expect(editor.get_by_role('button', name='저장', exact=True)).to_be_disabled()


def test_home_is_usable_while_inventory_recent_meals_and_purchase_suggestions_are_loading(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': 1280, 'height': 850})
    pending = {}
    requested = []
    page.on('request', lambda request: requested.append(request.url))
    page.route('**/api/data/inventory', lambda route: pending.update(inventory=route))
    page.route('**/api/meal-records?period=week&limit=3', lambda route: pending.update(meals=route))
    page.route('**/api/purchase-suggestions', lambda route: pending.update(purchases=route))
    page.goto(base + '/fridge#home')
    with (
        page.expect_request(lambda request: request.url.endswith('/api/data/inventory')),
        page.expect_request(lambda request: request.url.endswith('/api/meal-records?period=week&limit=3')),
        page.expect_request('**/api/purchase-suggestions'),
    ):
        sign_in(page)
    expect(page.get_by_role('heading', name='오늘은 무엇을 먹을까요?', exact=True)).to_be_visible()
    expect(page.locator('.home-recommendation-link')).to_be_enabled()
    expect(page.get_by_text('재고를 확인하고 있어요.', exact=True)).to_be_visible()
    expect(page.get_by_text('저장된 식사 기록을 확인하고 있어요.', exact=True)).to_be_visible()
    expect(page.get_by_text('구매 제안을 불러오고 있어요.', exact=True)).to_be_visible()
    assert not any(url.endswith(('/api/data-releases', '/api/data-quality/summary')) for url in requested)
    pending['inventory'].continue_()
    pending['meals'].continue_()
    expect(page.get_by_text('재고를 확인하고 있어요.', exact=True)).to_have_count(0)
    expect(page.get_by_text('저장된 식사 기록을 확인하고 있어요.', exact=True)).to_have_count(0)
    page.locator('.home-recommendation-link').click()
    expect(page).to_have_url(f'{base}/fridge#recommend')
    pending['purchases'].continue_()
    expect(page).to_have_url(f'{base}/fridge#recommend')


def test_header_groups_meal_reminders_without_requiring_microphone(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    account = '10000000-0000-4000-8000-000000000001'
    mother = '10000000-0000-4000-8000-000000000002'
    father = '10000000-0000-4000-8000-000000000003'
    members = [{'id': mother, 'name': '엄마', 'feature_consents': {
        'voice_reminders': {'granted': True, 'expires_at': '2099-01-01T00:00:00Z'}}}, {'id': father, 'name': '아빠'}]
    profile = {'id': account, 'name': '합성 가구', 'members': members, 'meal_reminders_enabled': True,
               'meal_reminder_voice_enabled': True}
    reminders = {'enabled': True, 'voice_delivery_enabled': True, 'reminders': [
        {'member_id': member, 'meal_date': '2026-12-10', 'meal_slot': slot, 'meal_slot_label': label, 'attempt': 1}
        for member, slot, label in [(mother, 'breakfast', '아침'), (mother, 'lunch', '점심'), (father, 'lunch', '점심')]
    ]}
    responses = {'auth/login': {'access_token': 'synthetic-token', 'household_id': account,
                                'role': 'owner', 'expires_at': 4102444800}, f'households/{account}': profile}
    manual_requests = []
    records = []
    defer_reminders = False

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == 'meal-reminders':
            if defer_reminders:
                manual_requests.append(route)
            else:
                route.fulfill(json=reminders)
        elif path == 'meal-reminders/respond':
            answer = route.request.post_data_json
            if answer['action'] == 'not_eaten':
                assert answer['member_id'] == mother and answer['meal_slot'] == 'breakfast'
                reminders['reminders'].pop(0)
            else:
                assert (answer['action'], answer['member_id'], answer['meal_slot']) == ('record', father, 'lunch')
            route.fulfill(json={'status': 'resolved'})
        elif path == 'meal-records':
            if route.request.method == 'POST':
                meal = route.request.post_data_json
                assert meal['member_id'] == father and meal['meal_slot'] == 'lunch'
                records.append({'recipe_name': meal['items'][0]['name'], 'meal_date': meal['meal_date'],
                                'meal_type': 'lunch', 'items': [{'member_name': '아빠', 'servings': 1}]})
                route.fulfill(status=201, json={'status': 'saved'})
            else:
                route.fulfill(json={'household_id': account, 'records': records})
        else:
            route.fulfill(status=401 if path == 'auth/session' else 200, json=responses.get(path, {}))

    page.add_init_script('''
        window.KINI_DB_CONTRACT = 'lg_kini_v2';
        window.AudioContext = class { async resume() {} async close() {} };
        window.testMicAttempts = 0;
        navigator.mediaDevices.getUserMedia = async () => {
          window.testMicAttempts++;
          if (!window.testMicAllowed) throw new DOMException('Denied for test', 'NotAllowedError');
          return { getTracks: () => [] };
        };
    ''')
    page.route('**/api/**', synthetic_api)
    page.goto(f'{base}/mobile#home')
    with page.expect_response(lambda response: '/api/meal-reminders' in response.url):
        sign_in(page)

    bell = page.get_by_role('banner').get_by_role('button', name='식사 알림', exact=True)
    expect(bell.locator('#meal-reminder-count')).to_have_text('3')
    expect(page.get_by_role('button', name='식사 알림 확인', exact=True)).to_have_count(0)
    expect(page.get_by_role('button', name='이 기기 음성 알림 켜기', exact=True)).to_have_count(0)
    defer_reminders = True
    with page.expect_request(lambda request: '/api/meal-reminders' in request.url and request.method == 'GET'):
        bell.click(delay=160)
    popup = page.get_by_role('dialog', name='식사 알림', exact=True)
    expect(popup.get_by_text('식사 알림을 불러오고 있어요.', exact=True)).to_be_visible()
    next(route for route in manual_requests if route.request.method == 'GET').fulfill(json=reminders)
    groups = popup.locator('.meal-reminder-family')
    expect(groups.locator('summary strong')).to_have_text(['엄마', '아빠'])
    expect(groups.locator('summary .badge')).to_have_text(['2건', '1건'])
    next(route for route in manual_requests if route.request.method == 'POST').fulfill(
        status=503, json={'status': 'api_error', 'message': '식사 알림 갱신 실패'})
    expect(popup.get_by_text('식사 알림 갱신 실패', exact=True)).to_be_visible()
    expect(groups.locator('summary strong')).to_have_text(['엄마', '아빠'])
    expect(popup.get_by_role('button', name='알림 다시 확인', exact=True)).to_be_visible()
    defer_reminders = False
    breakfast = groups.first.locator('.meal-reminder-row').filter(has_text='아침')
    breakfast.get_by_role('button', name='먹지 않음', exact=True).click()
    breakfast.get_by_role('button', name='먹지 않음 저장', exact=True).click()
    expect(bell.locator('#meal-reminder-count')).to_have_text('2')
    expect(groups.first.get_by_text('아침', exact=True)).to_have_count(0)
    groups.last.locator('summary').click()
    expect(groups.last.get_by_role('button', name='기록하기', exact=True)).to_be_visible()
    assert page.evaluate('window.testMicAttempts') == 0

    enable = popup.get_by_role('button', name='이 기기 음성 알림 켜기', exact=True)
    enable.click()
    expect(popup.get_by_role('button', name='이 기기 음성 알림 끄기', exact=True)).to_be_visible()
    assert page.evaluate('window.testMicAttempts') == 0

    groups.last.get_by_role('button', name='기록하기', exact=True).click()
    form = page.get_by_role('dialog', name='식사 기록 확인')
    form.get_by_label('먹은 메뉴').fill('양파볶음밥')
    form.get_by_role('button', name='식사 기록 저장').click()
    expect(form).to_have_count(0)
    expect(page.get_by_role('heading', name='양파볶음밥')).to_be_visible()
    expect(bell.locator('#meal-reminder-count')).to_have_text('1')


def test_household_signup_finishes_from_meal_time_without_consent(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.add_init_script("window.KINI_DB_CONTRACT = 'lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    household = {'id': account, 'name': '합성 가구', 'members': []}

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == 'auth/login-name-availability':
            login = route.request.post_data_json['login_name']
            assert route.request.post_data_json == {'login_name': login}
            if login == 'retry-signup':
                route.fulfill(status=503, json={'error': '로그인 ID 확인을 다시 시도해 주세요.'})
            else:
                route.fulfill(json={'available': login != 'taken-signup'})
        elif path == 'auth/register' and route.request.post_data_json['login_name'] == 'claimed-during-signup':
            route.fulfill(status=409, json={'error': '다른 로그인 ID를 입력해 주세요.', 'code': 'login_name_taken'})
        elif path == 'auth/register':
            route.fulfill(status=201, json={'access_token': 'synthetic-token', 'household_id': account,
                                           'expires_at': 4102444800, 'role': 'owner', 'household': household})
        elif path == f'households/{account}/members':
            member = {**route.request.post_data_json, 'id': 'synthetic-member'}
            household['members'].append(member)
            route.fulfill(status=201, json=member)
        elif path == f'households/{account}/members/synthetic-member' and route.request.method == 'PATCH':
            household['members'][0].update(route.request.post_data_json)
            route.fulfill(json=household['members'][0])
        elif path == f'households/{account}':
            route.fulfill(json=household)
        else:
            route.fulfill(status=401 if path == 'auth/session' else 200, json={})

    page.route('**/api/**', synthetic_api)
    page.goto(f'{base}/mobile#home')
    page.get_by_role('button', name='회원가입', exact=True).click()
    dialog = page.get_by_role('dialog', name='가구 계정 회원가입')
    dialog.get_by_label('우리 집 이름', exact=True).fill('합성 가구')
    dialog.get_by_label('로그인 ID', exact=True).fill('synthetic-signup')
    password = dialog.get_by_label('비밀번호', exact=True)
    confirm = dialog.get_by_label('비밀번호 확인', exact=True)
    expect(password).to_have_attribute('placeholder', '4자 이상')
    for short in ('123', '🍎🍎🍎'):
        password.fill(short)
        confirm.fill(short)
        dialog.get_by_role('button', name='다음', exact=True).click()
        expect(dialog.get_by_text('가구 계정 정보 · 1 / 2', exact=True)).to_be_visible()
    password.fill('1234')
    confirm.fill('1234')
    login = dialog.get_by_label('로그인 ID', exact=True)
    for value, message in [('taken-signup', '이미 사용 중인 로그인 ID예요.'), ('retry-signup', '다시 시도해 주세요.')]:
        login.fill(value)
        dialog.get_by_role('button', name='다음', exact=True).click()
        expect(dialog.get_by_role('alert').filter(has_text=message)).to_be_visible()
        expect(dialog.get_by_text('가구 계정 정보 · 1 / 2', exact=True)).to_be_visible()
    login.fill('claimed-during-signup')
    dialog.get_by_role('button', name='다음', exact=True).click()
    dialog.get_by_role('button', name='가구 계정 만들기', exact=True).click()
    expect(login).to_be_focused()
    expect(dialog.get_by_role('alert').filter(has_text='다른 로그인 ID를 입력해 주세요.')).to_be_visible()
    expect(password).to_have_value('1234')
    login.fill('synthetic-signup')
    dialog.get_by_role('button', name='다음', exact=True).click()
    expect(dialog.get_by_text('식사 시간 · 2 / 2', exact=True)).to_be_visible()
    expect(dialog.get_by_text('선택 기능 이용 동의', exact=True)).to_have_count(0)
    with page.expect_request('**/api/auth/register') as sent:
        dialog.get_by_role('button', name='가구 계정 만들기', exact=True).click()
    body = sent.value.post_data_json
    assert 'feature_consents' not in body
    assert body['meal_times']['breakfast'] == {'enabled': True, 'time': '08:00'}
    expect(page.get_by_role('dialog', name='가구 계정을 만들었어요')).to_be_visible()
    page.get_by_role('button', name='홈으로', exact=True).click()
    page.locator('#household-settings').click()
    page.get_by_role('button', name='+ 구성원 추가', exact=True).click()
    member_form = page.get_by_role('dialog', name='가족 구성원 추가')
    member_form.get_by_label('가족 호칭 또는 이름').fill('서연')
    member_form.get_by_label('나이', exact=True).fill('30')
    member_form.get_by_label('성별 (필수)').select_option('female')
    next_step = member_form.get_by_role('button', name='다음', exact=True)
    next_step.click()
    next_step.click()
    expect(member_form.get_by_role('heading', name='현재 건강 상태를 알려주세요')).to_be_visible()
    health_choices = member_form.get_by_role('group', name='건강 상태 선택').locator('.family-setup-chips')
    assert health_choices.evaluate('''group => {
        const left = group.getBoundingClientRect().left;
        const buttons = [...group.children].map(button => button.getBoundingClientRect());
        return buttons.every((box, index) => index > 0 && box.top === buttons[index - 1].top
            || Math.abs(box.left - left) < 1);
    }''')
    member_form.get_by_role('button', name='고혈압', exact=True).click()
    member_form.get_by_role('button', name='당뇨병', exact=True).click()
    member_form.get_by_label('기타 건강 상태', exact=True).fill('테스트 메모')
    next_step.click()
    expect(member_form.get_by_role('button', name='영양 균형 개선')).to_have_css('justify-items', 'center')
    member_form.get_by_role('button', name='영양 균형 개선').click()
    member_form.get_by_role('button', name='단백질 섭취 관리').click()
    expect(member_form.get_by_label('직접 입력한 영양 목표')).to_have_count(0)
    member_form.locator('summary').filter(has_text='식이섬유 목표 (선택)').click()
    member_form.get_by_label('하루 식이섬유 목표 (g)').fill('18')
    next_step.click()
    member_form.get_by_role('button', name='순한 맛', exact=True).click()
    member_form.get_by_role('button', name='채소 중심', exact=True).click()
    member_form.get_by_role('button', name='밥 중심', exact=True).click()
    member_form.get_by_role('group', name='간의 정도').get_by_role('button', name='보통').click()
    member_form.get_by_role('group', name='단맛', exact=True).get_by_role('button', name='보통').click()
    with page.expect_request(f'**/api/households/{account}/members') as created:
        member_form.get_by_role('button', name='구성원 추가', exact=True).click()
    assert created.value.post_data_json['nutrition_goals'] == ['단백질 관리']
    assert created.value.post_data_json['spiciness'] == 'mild'
    assert created.value.post_data_json['saltiness'] == created.value.post_data_json['sweetness'] == 'normal'
    assert created.value.post_data_json['meal_styles'] == ['vegetable_based', 'rice_based']
    assert created.value.post_data_json['health_status'] == 'declared'
    assert created.value.post_data_json['health_conditions'] == [
        {'condition_code': 'hypertension'}, {'condition_code': 'diabetes'},
        {'condition_code': 'other', 'other_text': '테스트 메모'}]
    assert created.value.post_data_json['nutrition_targets'] == {'fiber_g': 18}
    assert 'allergies' not in created.value.post_data_json
    expect(page.get_by_role('heading', name='서연', exact=True)).to_be_visible()
    page.get_by_role('button', name='서연 상세 보기').click()
    editor = page.get_by_role('dialog', name='가족 정보 수정')
    editor.locator('summary').filter(has_text='맛 취향·식사 스타일').click()
    expect(editor.get_by_role('button', name='순한 맛', exact=True)).to_have_attribute('aria-pressed', 'true')
    expect(editor.get_by_role('button', name='밥 중심')).to_have_attribute('aria-pressed', 'true')
    editor.get_by_role('button', name='밥 중심').click()
    editor.locator('summary').filter(has_text='건강 상태').click()
    expect(editor.get_by_role('button', name='당뇨병')).to_have_attribute('aria-pressed', 'true')
    editor.get_by_role('button', name='해당 없음', exact=True).click()
    expect(editor.get_by_label('기타 건강 상태', exact=True)).to_have_value('')
    with page.expect_request(f'**/api/households/{account}/members/synthetic-member') as changed:
        editor.get_by_role('button', name='저장', exact=True).click()
    assert changed.value.post_data_json == {'health_status': 'none', 'health_conditions': [],
                                            'meal_styles': ['vegetable_based']}


@pytest.mark.parametrize('device,width', [('mobile', 390), ('fridge', 1280)])
def test_family_profile_saves_each_members_consents_in_the_editor(live, browser_page, device, width):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 850})
    page.add_init_script("window.KINI_DB_CONTRACT = 'lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    mother = '10000000-0000-4000-8000-000000000002'
    father = '10000000-0000-4000-8000-000000000003'
    granted = {'granted': True, 'expires_at': '2099-01-01T00:00:00Z'}
    members = [
        {'id': mother, 'name': '엄마', 'age': 38, 'allergy_status': 'none',
         'feature_consents': {'voice_reminders': granted, 'report_ai': {'granted': False, 'renewal_required': True}}},
        {'id': father, 'name': '아빠', 'age': 40, 'allergy_status': 'unknown', 'feature_consents': {}},
    ]
    profile = {'id': account, 'name': '합성 가구', 'members': members, 'period_reports_enabled': True}
    session = {'access_token': 'synthetic-token', 'household_id': account, 'role': 'owner', 'expires_at': 4102444800}
    responses = {'auth/login': session, f'households/{account}': profile,
                 'meal-records': {'household_id': account, 'records': []},
                 'reports/nutrition': {'household_id': account, 'members': [], 'nutrition_totals': {}},
                 'reports/period/weekly': {'reports': [{'title': '합성 주간 보고서',
                     'period': {'start': '2026-12-07', 'end': '2026-12-13'},
                     'sections': {'tips': ['섭취량 (AI 추정 포함)']},
                     'notices': ['일부 영양값은 AI가 추정한 값이에요.'], 'analysis': {}}]}}
    writes = []
    fail = True

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == f'households/{account}/members/{father}':
            assert route.request.post_data_json == {'allergies': []}
            members[1].update(allergy_status='none', allergies=[])
            route.fulfill(json=members[1])
        elif path == f'households/{account}/members/{mother}':
            assert route.request.method == 'PATCH'
            changes = route.request.post_data_json
            writes.append(changes)
            if fail:
                route.fulfill(status=503, json={'error': '동의를 저장하지 못했어요.'})
                return
            for scope, accepted in changes['feature_consents'].items():
                members[0]['feature_consents'][scope] = granted if accepted else {'granted': False}
            route.fulfill(json=members[0])
        else:
            route.fulfill(status=401 if path == 'auth/session' else 200, json=responses.get(path, {}))

    page.route('**/api/**', synthetic_api)
    page.goto(f'{base}/{device}#profile')
    sign_in(page)
    family = page.locator('[data-view="profile"]')
    expect(family.get_by_text('선택 기능 이용 동의', exact=True)).to_have_count(0)
    expect(family.get_by_role('button', name='선택 기능 동의 관리', exact=True)).to_have_count(0)

    dialog = page.get_by_role('dialog', name='가족 정보 수정', exact=True)
    section = dialog.locator('summary').filter(has_text='선택 기능 이용 동의')
    voice = dialog.get_by_role('checkbox', name='음성 식사 알림 이용에 동의합니다')
    report = dialog.get_by_role('checkbox', name='보고서 AI 해설 이용에 동의합니다')
    family.get_by_role('button', name='엄마 상세 보기').click()
    expect(section).to_be_visible()
    expect(voice).to_be_hidden()
    expect(report).to_be_hidden()
    section.click()
    expect(voice).to_be_checked()
    expect(report).not_to_be_checked()
    expect(dialog.get_by_text('동의 기간이 끝났거나 내용이 변경됐어요.', exact=False)).to_be_visible()
    voice.uncheck()
    report.check()
    assert writes == []
    save = dialog.get_by_role('button', name='저장', exact=True)
    save.click()
    expect(dialog.get_by_role('alert')).to_have_text('동의를 저장하지 못했어요.')
    expect(voice).not_to_be_checked()
    expect(report).to_be_checked()
    fail = False
    save.click()
    expect(dialog).to_be_hidden()
    assert writes == [{'feature_consents': {'voice_reminders': False, 'report_ai': True}}] * 2

    family.get_by_role('button', name='아빠 상세 보기').click()
    expect(voice).to_be_hidden()
    section.click()
    expect(voice).not_to_be_checked()
    expect(report).not_to_be_checked()
    dialog.locator('summary').filter(has_text='알레르기·음식 취향').click()
    dialog.get_by_label('알레르기 없음으로 확인').check()
    save.click()
    expect(dialog).to_be_hidden()
    assert members[1]['allergy_status'] == 'none'
    page.get_by_role('button', name='영양 관리', exact=True).click()
    picker = page.get_by_role('group', name='영양 현황 대상')
    manage = page.get_by_role('button', name='보고서 AI 동의 관리', exact=True)
    for label, member, method in [('엄마', mother, 'POST'), ('아빠', father, 'GET')]:
        picker.get_by_role('button', name=label).click()
        expect(manage).to_have_count(0)
        with page.expect_request(lambda request: '/api/reports/period/weekly' in request.url) as sent:
            page.get_by_role('button', name='지난주 보고서', exact=True).click()
        assert sent.value.method == method
        if method == 'POST':
            assert sent.value.post_data_json == {'member_id': member, 'report_ai_consent': True}
        else:
            assert sent.value.url.endswith(f'?member_id={member}')
        expect(page.get_by_role('dialog', name='합성 주간 보고서')).to_be_visible()
        expect(page.get_by_text('섭취량 (AI 추정 포함)', exact=True)).to_be_visible()
        expect(page.get_by_text('일부 영양값은 AI가 추정한 값이에요.', exact=True)).to_be_visible()
        page.keyboard.press('Escape')



def test_family_profile_defers_inventory_and_data_status_until_requested(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': 1280, 'height': 850})
    data_paths = {'/api/data-releases', '/api/data-quality/summary', '/api/data/status'}
    inventory_path = '/api/data/inventory'
    requested = []

    def record_lookup(request):
        path = request.url.removeprefix(base).partition('?')[0]
        if path in data_paths or path == inventory_path:
            requested.append(path)

    page.on('request', record_lookup)
    page.goto(base + '/fridge#profile')
    sign_in(page)
    card = page.locator('.family-grid .card').first
    expect(card).to_be_visible()
    assert requested == []

    page.reload()
    expect(card).to_be_visible()
    card.get_by_role('button', name='상세 보기', exact=False).click()
    expect(page.get_by_role('dialog', name='가족 정보 수정')).to_be_visible()
    page.locator('#dialog-close').click()
    assert requested == []

    with page.expect_response(lambda response: response.url.endswith('/api/data-quality/summary')) as quality:
        page.get_by_text('가구 계정 및 데이터 출처', exact=True).click()
    assert quality.value.ok
    page.locator('body[aria-busy=false]').wait_for()
    assert set(requested) == data_paths

    requested.clear()
    with page.expect_response(lambda response: response.url.endswith(inventory_path)) as inventory:
        page.locator('[data-view-link=home]:visible').first.click()
    assert inventory.value.ok
    page.locator('body[aria-busy=false]').wait_for()
    assert requested == [inventory_path]


@pytest.mark.parametrize('mode', ['lg_kini_v2', 'lg_kini_preview'])
def test_vision_stock_out_preserves_uuid_in_both_lg_modes(live, browser_page, mode):
    base, _ = live
    page = browser_page
    account = '10000000-0000-4000-8000-000000000001'
    lot = '10000000-0000-4000-8000-000000000002'
    event = '10000000-0000-4000-8000-000000000003'
    raw_name = '닭고기, 가슴(껍질 제거), 생것'
    cooked_name = '닭고기, 가슴(껍질 제거), 삶은것'
    confirmations = []
    if mode == 'lg_kini_v2':
        page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    else:
        def preview_screen(route):
            response = route.fetch()
            route.fulfill(response=response, body=response.text().replace(
                'data-db-layout="legacy"', 'data-db-layout="lg_kini"'))
        page.route('**/mobile', preview_screen)

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        status = 200
        if path == 'auth/session':
            status, body = 401, {'error': 'synthetic signed out'}
        elif path == 'auth/login':
            body = {'access_token': 'synthetic-token', 'household_id': account,
                    'role': 'owner', 'expires_at': 4102444800}
        elif path == f'households/{account}':
            body = {'id': account, 'name': '합성 가구', 'members': []}
        elif path == 'data/inventory':
            body = {'items': [
                    {'id': lot, 'ingredient_id': 'ingredient:chicken-raw',
                     'name': raw_name, 'quantity_g': 100, 'quantity': 100, 'unit': 'g',
                     'received_at': '2026-12-01', 'image_url': '/static/images/ingredients/chicken-breast.webp'},
                    {'id': '10000000-0000-4000-8000-000000000004', 'ingredient_id': 'ingredient:chicken-cooked',
                     'name': cooked_name, 'quantity_g': 50, 'quantity': 50, 'unit': 'g',
                     'received_at': '2026-12-01', 'image_url': '/static/images/ingredients/missing.webp'}], 'pending_vision_count': 1,
                    'pending_events': [{'event_id': event, 'source': 'yolo',
                    'action': 'stock_out', 'detected_label': '닭가슴살'}]}
        elif path == 'nutrition':
            assert 'ingredient_id=ingredient%3Achicken-raw' in route.request.url
            body = {'food_name': raw_name, 'protein_g': 23}
        elif path == 'inventory/normalize':
            body = {'ingredient': {'ingredient_id': 'ingredient:chicken-raw',
                    'name': raw_name, 'match_status': 'matched'}}
        elif path == f'data/inventory/events/{event}/confirm':
            confirmations.append(route.request.post_data_json)
            body = {'status': 'confirmed'}
        else:
            body = {}
        route.fulfill(status=status, json=body)

    page.route('**/api/**', synthetic_api)
    page.goto(base + '/mobile#inventory')
    sign_in(page)
    names = page.locator('.inventory-table tbody .item-name')
    compact = page.get_by_role('button', name='간단히 보기', exact=True)
    detail = page.get_by_role('button', name='상세보기', exact=True)
    assert compact.get_attribute('aria-pressed') == 'true'
    cards = page.locator('.inventory-card-grid .inventory-card')
    photo = cards.first.locator('img')
    photo.scroll_into_view_if_needed()
    page.wait_for_function("document.querySelector('.inventory-item-photo')?.naturalWidth > 0")
    assert photo.get_attribute('alt') == ''
    cards.nth(1).locator('img').wait_for(state='detached')
    assert cards.nth(1).locator('.inventory-thumbnail .icon-inventory').is_visible()
    assert page.get_by_role('button', name='영양 조회', exact=True).count() == 0
    assert page.get_by_role('link', name='식재료 사진 출처').count() == 0
    search = page.get_by_label('식재료 검색')
    search.fill('닭가슴살')
    assert cards.count() == 2
    search.fill(raw_name)
    assert cards.count() == 1
    detail.click()
    assert search.input_value() == raw_name
    assert names.all_text_contents() == ['닭가슴살 (껍질 제거)']
    assert page.locator('.inventory-table img').count() == 0
    assert not page.get_by_role('link', name='식재료 사진 출처').is_visible()
    page.get_by_role('button', name='영양 조회', exact=True).click()
    page.get_by_role('dialog').get_by_role('heading', name='닭가슴살 (껍질 제거)').wait_for()
    page.keyboard.press('Escape')
    page.get_by_role('button', name='재료·중량 확인', exact=True).click()
    page.get_by_label('확인한 표준 재료명').fill('닭가슴살')
    page.get_by_role('button', name='표준 재료 확인', exact=True).click()
    page.get_by_label('실제 측정 중량 (g)').fill('25')
    page.get_by_label('출고할 실제 재고').select_option(lot)
    page.get_by_label('표준 재료·실제 중량과 입출고 방향을 확인했습니다').check()
    page.get_by_role('button', name='재고 확정', exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert confirmations == [{'ingredient_id': 'ingredient:chicken-raw',
                              'quantity_g': 25, 'inventory_item_id': lot}]


def test_reports_failure_retry_and_expired_session_do_not_show_old_totals(live,browser_page):
    base,_=live;page=browser_page
    page.goto(base+'/mobile');sign_in(page)
    page.locator('[data-view-link=report]:visible').first.click()
    page.get_by_role('heading',name='최근 가족 식사 기록',exact=True).wait_for()
    assert page.locator('[data-view=report] [data-status=empty]').first.is_visible()
    assert page.get_by_role('button',name='기록 다시 조회',exact=True).count()==0
    page.route('**/api/reports/nutrition?**',lambda route:route.fulfill(status=503,json={'error':'합성 조회 실패'}))
    page.get_by_role('button',name='최근 한 달',exact=True).click()
    page.locator('[data-view=report] [data-status=error]').wait_for()
    assert page.locator('[data-view=report] .nutrient-grid').count()==0
    assert page.locator('[data-view=report] [data-status=empty]').count()==0
    page.unroute('**/api/reports/nutrition?**')
    page.get_by_role('button',name='조회 재시도',exact=True).click()
    page.get_by_role('heading',name='최근 가족 식사 기록',exact=True).wait_for()
    page.route('**/api/meal-records?**',lambda route:route.fulfill(status=401,json={'error':'합성 만료'}))
    page.get_by_role('button',name='최근 7일',exact=True).click()
    page.get_by_role('heading',name='로컬 가구 로그인',exact=True).wait_for()
    assert page.locator('[data-view=report] .nutrient-grid').count()==0
    assert not page.evaluate('localStorage.length || sessionStorage.length')
    page.unroute('**/api/meal-records?**')
    sign_in(page)
    page.get_by_role('heading',name='최근 가족 식사 기록',exact=True).wait_for()
    assert page.locator('[data-view=report] [data-status=empty]').first.is_visible()


@pytest.mark.parametrize('device', ['fridge', 'mobile'])
def test_family_report_rounds_displayed_portions_and_nutrition(live, browser_page, device):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': 390 if device == 'mobile' else 1280, 'height': 900})
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    member = '10000000-0000-4000-8000-000000000002'
    nutrition = {'energy_kcal': 93.33333333333333, 'protein_g': 2.072,
                 'carbohydrate_g': 23.301666666666666, 'fat_g': 0.2693333333333333, 'sodium_mg': 0}
    entry = {'record_id': '10000000-0000-4000-8000-000000000003', 'recipe_name': '수삼당근정과',
             'meal_type': 'dinner', 'meal_date': '2026-12-09', 'nutrition_totals': nutrition,
             'items': [{'member_name': '엄마', 'servings': 2 / 3}]}
    responses = {
        'auth/login': {'access_token': 'synthetic-token', 'household_id': account,
                       'role': 'owner', 'expires_at': 4102444800},
        f'households/{account}': {'id': account, 'members': [{'id': member, 'name': '엄마'}]},
        'reports/nutrition': {
            'household_id': account, 'start_date': '2026-12-03', 'end_date': '2026-12-09',
            'period': 'week', 'meal_record_count': 1, 'nutrition_totals': nutrition,
            'history': {'household_id': account, 'records': [entry], 'offset': 0, 'has_more': False},
            'members': [{'member_id': member, 'member_name': '엄마', 'meal_record_count': 1,
                         'nutrition_totals': nutrition, 'nutrition_balance': {'energy_kcal': 'below'},
                         'meal_comparison': {'meal_count': 1, 'nutrition_totals': nutrition,
                                             'targets': {'energy_kcal': 500, 'sodium_mg': 600},
                                             'target_ranges': {'fat_g': {'min': 0.1, 'max': 0.2}}}}],
        },
    }

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == 'reports/nutrition' and 'period=month' in route.request.url:
            weekly = responses[path]
            empty = dict(weekly, period='month', start_date='2026-11-10',
                         meal_record_count=0, nutrition_totals={},
                         history=dict(weekly['history'], records=[], total=0))
            empty['members'] = [dict(weekly['members'][0], meal_record_count=0,
                                     meal_comparison={'meal_count': 0, 'targets': {}, 'nutrition_totals': {}})]
            route.fulfill(json=empty)
            return
        if path == 'reports/nutrition' and 'member_id=' in route.request.url:
            weekly = responses[path]
            meals = [dict(entry, record_id=f'ME{i:06}', recipe_name=f'메뉴 {i}') for i in range(1, 5)]
            route.fulfill(json=dict(weekly, history=dict(weekly['history'], records=meals, total=len(meals))))
            return
        if path == 'reports/nutrition' and device == 'mobile':
            weekly = responses[path]
            others = [dict(member_id=f'M{i:06}', member_name=name, meal_record_count=48,
                           nutrition_balance={}, nutrition_totals={'energy_kcal': 15567.6, 'sodium_mg': 22404})
                      for i, name in enumerate(('아들', '아빠', '할머니'), 1)]
            route.fulfill(json=dict(weekly, members=weekly['members'] + others))
            return
        route.fulfill(status=401 if path == 'auth/session' else 200, json=responses.get(path, {}))

    page.route('**/api/**', synthetic_api)
    page.goto(f'{base}/{device}#report')
    sign_in(page)
    balance = page.get_by_role('region', name='구성원별 영양 상태 표')
    expect(balance.get_by_text('목표 미만')).to_be_visible()
    amounts = ['93.3 kcal', '2.1 g', '23.3 g', '0.3 g', '0 mg']
    for amount in amounts:
        expect(balance.get_by_text(amount, exact=True)).to_be_visible()
    member_heading = balance.get_by_role('button', name='엄마', exact=True)
    expect(member_heading).to_have_accessible_description('1끼 기록')
    if device == 'mobile':
        assert balance.evaluate('el => el.scrollWidth > el.clientWidth')
        label = balance.locator('thead th').first
        before = label.bounding_box()['x']
        balance.evaluate('el => el.scrollLeft = el.scrollWidth')
        assert abs(label.bounding_box()['x'] - before) < 2
        page.set_viewport_size({'width': 548, 'height': 900})
        assert balance.evaluate('el => el.scrollWidth <= el.clientWidth')
        page.set_viewport_size({'width': 390, 'height': 900})

    page.get_by_role('button', name='수삼당근정과').click()
    detail = page.get_by_role('dialog')
    expect(detail.get_by_text('엄마 · 0.7인분', exact=True)).to_be_visible()
    expect(detail.locator('.nutrient-grid dd')).to_have_text(amounts)
    page.keyboard.press('Escape')
    member_heading.click()
    overview = page.locator('.nutrition-overview')
    expect(overview.locator('.energy-report').get_by_text('93.3 kcal', exact=True)).to_be_visible()
    expect(overview.locator('.energy-report').get_by_text('19%', exact=True)).to_be_visible()
    expect(overview.locator('.nutrition-metric')).to_have_count(5)
    expect(overview.get_by_text('범위 초과', exact=True)).to_be_visible()
    expect(overview.get_by_text('비교 기준 없음', exact=True)).to_be_visible()
    saved = page.locator('.nutrition-bottom')
    expect(saved.locator('.receipts h3')).to_have_text(['메뉴 1', '메뉴 2', '메뉴 3'])
    saved.get_by_role('button', name='다음 식사 기록').click()
    expect(saved.locator('.receipts h3')).to_have_text(['메뉴 4'])
    expect(overview.locator('.energy-report').get_by_text('93.3 kcal', exact=True)).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')

    page.get_by_role('group', name='영양 조회 기간').get_by_role('button', name='최근 한 달').click()
    expect(saved.get_by_text('최근 30일간 저장된 식사 기록이 없어요.', exact=True)).to_be_visible()
    expect(overview.get_by_text('저장된 식사 없음', exact=True)).to_be_visible()
    expect(overview.locator('.nutrition-track')).to_have_count(0)
    expect(overview.locator('.nutrition-metric')).to_have_count(0)


def test_recipe_browsing_is_hidden_and_inventory_lists_open_on_request(live, browser_page):
    from app.services.catalog_repository import publish, stage, validate
    from app.services.recommendation_repository import open_db

    base, _ = live
    photo = 'https://www.foodsafetykorea.go.kr/uploadimg/cook/preview.gif'
    failed_photo = photo.replace('preview.gif', 'missing.gif')
    recipes = [
        {'kind': 'recipe', 'external_id': f'R{i}', 'name': f'공개 레시피 {i}',
         'ingredients_text': '두부 100g', 'steps': ['두부를 찐다.'],
         'image_url': photo.replace('https:', 'http:') if i == 1 else None,
         'nutrition': {'basis_amount': 1, 'basis_unit': 'serving',
                       'nutrients': {'energy_kcal': 110, 'protein_g': 2.1}}}
        for i in range(1, 8)
    ]
    with closing(open_db(seed_demo=False)) as db:
        release = stage(db, 'mfds_recipe', recipes, source_revision='fixture')
        assert validate(db, release) == []
        db.execute("UPDATE catalog_data_sources SET rights_status='approved' WHERE code='mfds_recipe'")
        publish(db, release)

    page = browser_page
    image = bytes.fromhex('47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b')
    page.route(photo, lambda route: route.fulfill(body=image, content_type='image/gif'))
    page.route(failed_photo, lambda route: route.fulfill(status=404))
    estimate_label = '예상 조리시간 약 1시간 5분 · 준비·대기 포함'

    def add_recipe_estimate(route):
        response = route.fetch()
        payload = response.json()
        payload['item']['estimated_cook_time_minutes'] = 65
        route.fulfill(response=response, json=payload)

    inventory_requests = []
    browsing_requests = []

    def inventory_candidates(route):
        inventory_requests.append(route.request.url)
        items = {'matched': [], 'missing': [], 'ambient': [], 'unverified': []}
        route.fulfill(json={'catalog_available': True,
            'ready': [{**items, 'external_id': 'R1', 'name': '재고 충족 메뉴', 'image_url': photo}],
            'needs_review': [{**items, 'external_id': 'R2', 'name': '재료 확인 메뉴',
                              'image_url': failed_photo,
                              'missing': [{'name': '양배추', 'missing_g': 39.666667, 'storage_type': 'refrigerated'},
                                          {'name': '새우', 'missing_g': 0.25, 'storage_type': 'frozen'}],
                              'ambient': ['소금'], 'unverified': ['향신료 식자재 정보 확인 필요']},
                             {**items, 'external_id': 'R3', 'name': '재료가 여러 가지인 메뉴',
                              'missing': [{'name': name, 'missing_g': 99, 'storage_type': 'refrigerated'}
                                          for name in ('닭가슴살', '방울토마토', '다진 마늘', '발사믹식초', '굴소스')]}]})

    page.on('request', lambda request: browsing_requests.append(request.url)
            if request.url.split('?', 1)[0] == base + '/api/data/catalog/recipes' else None)
    page.route('**/api/data/inventory/recipes', inventory_candidates)
    page.route(f'{base}/api/data/catalog/recipes/R1', add_recipe_estimate)
    page.goto(base + '/fridge?recipe=R1#recommend')
    sign_in(page)
    assert page.get_by_role('heading', name='식약처 레시피', exact=True).count() == 0
    ready = page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).locator('..')
    review = page.get_by_text('재료가 부족하거나 확인이 필요한 메뉴', exact=True).locator('..')
    assert ready.get_attribute('open') is None and review.get_attribute('open') is None
    assert inventory_requests == []
    ready.locator('summary').click()
    ready.get_by_role('heading', name='재고 충족 메뉴').wait_for()
    page.wait_for_function("document.querySelector('.public-recipe-thumbnail')?.naturalWidth > 0")
    assert not review.get_by_role('heading', name='재료 확인 메뉴').is_visible()
    review.locator('summary').click()
    details = review.get_by_role('listitem').filter(has_text='재료 확인 메뉴').locator('.recipe-stock-details')
    assert details.locator('dt').all_text_contents() == ['냉장 재료 부족', '냉동 재료 부족', '상온 재료', '확인 필요 재료']
    assert details.locator('dd').all_text_contents() == ['양배추 40g', '새우 1g 미만', '소금', '향신료 (식자재 정보)']
    assert not review.get_by_text('원문 확인 · 인분·식재료 분량 확인 필요', exact=True).is_visible()
    missing_thumbnail = review.get_by_role('listitem').filter(has_text='재료 확인 메뉴').locator('.public-recipe-thumbnail-frame')
    missing_thumbnail.locator('img').wait_for(state='detached')
    assert missing_thumbnail.locator('.icon-menu').is_visible()
    long_row = review.get_by_role('listitem').filter(has_text='재료가 여러 가지인 메뉴')
    page.set_viewport_size({'width': 820, 'height': 1080})
    assert long_row.evaluate('''row => {
        const preview = row.firstElementChild.getBoundingClientRect();
        const button = row.lastElementChild.getBoundingClientRect();
        return button.left >= preview.right && button.top < preview.bottom;
    }''')
    assert review.locator('.recipe-stock-details dd:first-of-type').evaluate_all(
        '(values) => new Set(values.map(value => value.getBoundingClientRect().left)).size === 1'
    )
    assert ready.get_by_role('heading', name='재료 확인 메뉴').count() == 0
    assert len(inventory_requests) == 1
    ready.locator('summary').click()
    assert ready.get_attribute('open') is None

    page.get_by_role('button', name='공유받은 레시피 보기', exact=True).click()
    dialog = page.get_by_role('dialog')
    dialog.get_by_text('두부 100g', exact=True).wait_for()
    assert dialog.get_by_text(estimate_label, exact=True).is_visible()
    dialog.locator('.recipe-steps > summary').click()
    assert dialog.get_by_text('두부를 찐다.', exact=True).is_visible()
    assert dialog.get_by_text('식약처 제공 · 1인분 기준', exact=True).is_visible()
    assert dialog.get_by_text('110 kcal', exact=True).is_visible()
    assert dialog.get_by_text('2.1 g', exact=True).is_visible()
    assert dialog.get_by_role('img', name='공개 레시피 1 완성 사진', exact=True).get_attribute('src') == photo
    assert dialog.get_by_role('button', name='조리 시작', exact=True).count() == 0
    page.keyboard.press('Escape')
    assert browsing_requests == []
    assert page.locator('.recipe-option').count() == 0
    assert page.request.get(base + '/api/data/catalog/recipes?member_id=3').status == 400
    # Estimated recipe nutrition must never claim to be a published MFDS value.
    def estimated_recipe(route):
        response = route.fetch()
        payload = response.json()
        payload['item'].update(source='10000recipe', nutrition_status='estimated')
        route.fulfill(response=response, json=payload)
    page.route('**/api/data/catalog/recipes/R1', estimated_recipe)
    assert 'recipe=R1' in page.url
    page.reload()
    page.get_by_role('button', name='공유받은 레시피 보기', exact=True).click()
    dialog.get_by_text('재료·분량 기반 추정 영양 · 1인분 기준', exact=True).wait_for()
    assert dialog.get_by_text('식약처 제공 · 1인분 기준', exact=True).count() == 0
    assert dialog.get_by_text('레시피 영양은 재료와 분량을 바탕으로 추정한 참고값입니다.', exact=True).is_visible()



def install_test_voice_capture(page):
    page.add_init_script("""
      const voice = window.testCookingVoice = {
        opened: 0, stopped: 0, playing: 0, closed: 0, speaking: false, calls: [],
        async transport({ action, recipeExternalId, state, recording, signal, apiRequest }) {
          voice.signal = signal;
          voice.calls.push({
            action, recipeExternalId, previousStep: state?.step_index ?? null,
            recording: recording ? await recording.text() : null,
            hasApiRequest: typeof apiRequest === "function",
          });
          return {
            state: { mode: "listening", step_index: action === "start" ? 0 : 1 },
            answer: action === "start" ? "조리 안내를 시작할게요." : "2단계. 두부를 찐다.",
            audio: { listen: true },
            speech: new ArrayBuffer(1),
          };
        },
      };
      Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
        value: async () => {
          if (voice.denyMicrophone) throw new DOMException("denied", "NotAllowedError");
          voice.opened++;
          const track = { stop: () => voice.stopped++ };
          return { getTracks: () => [track], getAudioTracks: () => [track] };
        },
      });
      window.MediaRecorder = class {
        static isTypeSupported() { return true; }
        constructor() { this.state = "inactive"; this.mimeType = "audio/webm"; }
        start() { this.state = "recording"; }
        stop() {
          this.state = "inactive";
          this.ondataavailable({ data: new Blob(["microphone capture"]) });
          this.onstop();
        }
      };
      window.AudioContext = class {
        constructor() { this.state = "running"; }
        async resume() {}
        async close() { this.state = "closed"; voice.closed++; }
        async decodeAudioData() { return {}; }
        createMediaStreamSource() { return { connect() {} }; }
        createAnalyser() {
          return { fftSize: 8, getFloatTimeDomainData: samples => samples.fill(voice.speaking ? 0.1 : 0) };
        }
        createBufferSource() {
          return {
            connect() {},
            disconnect() { voice.playing = 0; },
            start() {
              voice.playing++;
              voice.finishPlayback = () => { voice.playing--; this.onended?.(); };
              if (voice.playing === 1 && (!voice.welcomeHeard || voice.autoFinish)) {
                voice.welcomeHeard = true;
                setTimeout(voice.finishPlayback, 10);
              }
            },
          };
        }
      };
    """)


def test_injected_menu_voice_adapter_remains_supported(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    install_test_voice_capture(page)
    open_recommend(page, base, from_home=True)

    results = page.locator('.recommendation-results')
    trigger = page.get_by_role('button', name='음성 서비스', exact=True)
    trigger.click()
    expect(trigger).to_have_attribute('title', '듣는 중 · 중지')
    trigger.click()
    assert page.evaluate('window.testCookingVoice.opened') == 1

    page.evaluate("""() => {
      window.KiniMenuVoiceApi = async ({ recording, conditions, requestId }) => {
        window.menuVoiceRequest = { recording: await recording.text(), conditions, requestId };
        return {
          recommendation: {
            status: "recommendations_available", request_id: requestId + 1,
            participant_ids: conditions.participant_ids,
            recommendations: [{ recipe_id: 2, name: "음성으로 변경된 메뉴", cook_time_minutes: 20 }],
          },
          conditions: { cook_time_limit_minutes: 20 },
        };
      };
    }""")
    trigger.click()
    expect(trigger).to_have_attribute('title', '듣는 중 · 중지')
    page.evaluate("""() => {
      window.testCookingVoice.speaking = true;
      setTimeout(() => { window.testCookingVoice.speaking = false; }, 180);
    }""")
    results.get_by_role('heading', name='음성으로 변경된 메뉴', exact=True).wait_for()
    trigger.wait_for()
    assert results.get_by_role('heading', level=3).all_text_contents() == ['음성으로 변경된 메뉴']
    assert results.get_by_text('인식한 요청', exact=True).count() == 0
    assert results.get_by_role('button', name='추천에 적용', exact=True).count() == 0
    assert page.evaluate('window.testCookingVoice.stopped') == 2
    voice_request = page.evaluate('window.menuVoiceRequest')
    assert voice_request['recording'] == 'microphone capture'
    assert voice_request['conditions']['participant_ids'] == [3]
    assert voice_request['requestId'] > 0
    assert page.get_by_label('조리 제한 시간 (분)').input_value() == '20'


def test_transcript_survives_audio_error_in_shared_screen(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    install_test_voice_capture(page)
    page.add_init_script("""
      history.replaceState(null, '', location.pathname + '?voice_test=1');
      window.KiniMenuVoiceApi = async ({ onTranscript }) => {
        onTranscript('20분으로 바꿔줘');
        const error = new Error('synthetic blocked playback');
        error.name = 'AudioPlaybackError';
        throw error;
      };
    """)
    open_recommend(page, base, from_home=True)
    mic = page.get_by_role('button', name='음성 서비스', exact=True)
    mic.click()
    expect(mic).to_have_attribute('title', '듣는 중 · 중지')
    page.evaluate("""() => { window.testCookingVoice.speaking = true;
      setTimeout(() => { window.testCookingVoice.speaking = false; }, 180); }""")
    page.locator('[data-view=recommend]').get_by_text('안내 소리를 재생하지 못했어요. 음성 버튼을 다시 눌러 주세요. 화면의 변경안은 유지돼요.', exact=True).wait_for()
    assert page.locator('#menu-voice-transcript').inner_text().replace('\n\n', '\n') == '음성 인식 결과\n20분으로 바꿔줘'
    assert page.locator('.recipe-option').count() > 0
    assert 'voice_test=1' in page.url


def test_featured_draft_survives_text_refinement_and_explicit_request(live,browser_page,monkeypatch):
    import app.main as main
    from app.services import recommendation_refinement
    monkeypatch.delitem(main.app.config,'B_REFINEMENT_PARSER',raising=False)
    monkeypatch.setattr(recommendation_refinement, 'local_intent', lambda *_: pytest.fail('Unnecessary model request'))
    base,_=live;page=browser_page
    open_recommend(page,base,from_home=True)
    page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
    page.get_by_label('바꾸고 싶은 점').fill('조리시간을 1시간으로 늘려줘')
    page.get_by_role('button',name='KINI와 조건 조정',exact=True).click()
    page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).wait_for()
    feedback = page.locator('.recommendation-change-feedback.inline-success')
    feedback.get_by_text('조리 시간을 60분으로 바꿀게요.', exact=True).wait_for()
    assert page.get_by_label('조리 제한 시간 (분)').input_value() == '30'
    page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
    page.get_by_label('바꾸고 싶은 점').fill('브로콜리가 주재료인 요리로 추천해줘')
    page.get_by_role('button',name='KINI와 조건 조정',exact=True).click()
    feedback.get_by_text('브로콜리 중심 메뉴로 바꿀게요.', exact=True).wait_for()
    with page.expect_response(lambda r:r.url.endswith('/api/recommendations') and r.request.method=='POST') as changed:
        page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).click()
    assert changed.value.request.post_data_json['featured_ingredients']==['브로콜리']
    assert changed.value.request.post_data_json['required_ingredients']==['브로콜리']
    assert changed.value.request.post_data_json['cook_time_limit_minutes']==60
    # Synthetic seed has no broccoli evidence; a confirmed request must not
    # silently relax the main-ingredient condition to return another dish.
    assert changed.value.json()['status']=='no_safe_recommendation'
    assert page.get_by_label('주재료로 원하는 재료 (쉼표로 구분)').input_value()=='브로콜리'
    page.locator('.recommendation-change-feedback.inline-warning').get_by_text('시도한 변경 조건: 브로콜리 중심 메뉴로', exact=True).wait_for()
    page.get_by_text('변경한 조건에 맞는 메뉴를 찾지 못했어요. 조건을 조정해 다시 요청할 수 있어요.', exact=True).wait_for()


def test_menu_voice_egg_and_shopping_changes_reach_confirmed_request(live,browser_page,monkeypatch):
    from playwright.sync_api import expect
    import app.main as main
    from app.services import recommendation_refinement
    monkeypatch.delitem(main.app.config,'B_REFINEMENT_PARSER',raising=False)
    monkeypatch.setattr(recommendation_refinement, 'local_intent', lambda *_: pytest.fail('unexpected model request'))
    utterances = iter(['계란 빼줘', '부족한 재료 구매 가능 못해', '네'])
    monkeypatch.setitem(main.app.config,'B_STT_TRANSCRIBER',lambda _: next(utterances))
    monkeypatch.setitem(main.app.config,'B_TTS_SYNTHESIZER',lambda _: b'synthetic audio')
    base,_=live
    page=browser_page
    install_test_voice_capture(page)
    open_recommend(page,base)
    purchase=page.get_by_role('checkbox',name='부족한 재료 구매 가능',exact=True)
    purchase.check()
    request_recommend(page)
    page.evaluate('window.testCookingVoice.autoFinish = true')
    mic=page.get_by_role('button',name='음성 서비스',exact=True)
    def speak():
        expect(mic).to_have_attribute('aria-pressed','false')
        mic.click()
        expect(mic).to_have_attribute('title', '듣는 중 · 중지')
        page.evaluate('''() => {window.testCookingVoice.speaking=true;
          setTimeout(()=>{window.testCookingVoice.speaking=false;},180);}''')
    for allowed in (True,False):
        with page.expect_response(lambda r:r.url.endswith('/api/recommendations/refine'),timeout=10000) as draft:
            speak()
        conditions=draft.value.json()['conditions']
        assert conditions['excluded_ingredients']==['계란']
        assert conditions['purchase_allowed'] is allowed
    with page.expect_response(lambda r:r.url.endswith('/api/recommendations') and r.request.method=='POST',timeout=10000) as changed:
        speak()
    assert changed.value.status==201
    assert changed.value.request.post_data_json['purchase_allowed'] is False
    assert changed.value.request.post_data_json['excluded_ingredients']==['계란']
    expect(purchase).not_to_be_checked()


def test_default_menu_voice_asks_and_confirms_before_new_recommendation(live,browser_page,monkeypatch):
    from playwright.sync_api import expect
    import app.main as main
    utterance={'text':'두부는 꼭 넣고 20분 안에 식이섬유 많은 메뉴로'}
    monkeypatch.setitem(main.app.config,'B_STT_TRANSCRIBER',lambda _:utterance['text'])
    monkeypatch.setitem(main.app.config,'B_REFINEMENT_PARSER',lambda *_:dict(
        clarification='none',cook_time_limit_minutes=20,required_ingredients=['두부'],nutrition_focus=['higher_fiber']))
    monkeypatch.setitem(main.app.config, 'B_TTS_SYNTHESIZER', lambda _: b'synthetic audio')
    base,_=live;page=browser_page
    install_test_voice_capture(page)
    page.add_init_script("if (window.speechSynthesis) window.speechSynthesis.getVoices=()=>[];")
    posts=[]
    mic = page.get_by_role('button', name='음성 서비스', exact=True)
    page.on('request',lambda r:posts.append(r.post_data_json) if r.method=='POST' and r.url.endswith('/api/recommendations') else None)
    def check_stage(route, label):
        assert mic.get_attribute('title') == label
        assert mic.is_disabled()
        assert page.evaluate('testCookingVoice.opened === testCookingVoice.stopped')
        assert page.locator('#menu-voice-status').inner_text() == label
        assert mic.locator('#voice-nav-phase').inner_text() == {
            '음성 인식 중':'인식 중', '조건 확인 중':'조건 확인', '안내 소리 준비 중':'재생 준비',
        }[label]
        route.continue_()
    page.route('**/api/recommendations/transcribe?*', lambda route: check_stage(route, '음성 인식 중'))
    page.route('**/api/recommendations/refine', lambda route: check_stage(route, '조건 확인 중'))
    page.route('**/api/recommendations/speech', lambda route: check_stage(route, '안내 소리 준비 중'))
    open_recommend(page,base,from_home=True)
    mic.click()
    expect(mic).to_have_attribute('title', '듣는 중 · 중지')
    expect(page.locator('#menu-voice-status')).to_have_text('듣는 중')
    page.evaluate('''() => {window.testCookingVoice.speaking=true;
      setTimeout(()=>{window.testCookingVoice.speaking=false;},180);}''')
    page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).wait_for()
    expect(mic).to_have_attribute('aria-pressed','false')
    assert page.evaluate('testCookingVoice.opened === testCookingVoice.stopped && testCookingVoice.opened === 1')
    mic.click()
    expect(mic).to_have_attribute('title', '듣는 중 · 중지')
    assert len(posts)==1
    assert page.get_by_label('조리 제한 시간 (분)').input_value()=='30'
    utterance['text']='네'
    with page.expect_response(lambda r:r.url.endswith('/api/recommendations') and r.request.method=='POST') as changed:
        page.evaluate('''() => {window.testCookingVoice.speaking=true;
          setTimeout(()=>{window.testCookingVoice.speaking=false;},180);}''')
    assert changed.value.status==201
    expect(mic).to_have_attribute('title', '안내를 끊고 말하기')
    page.evaluate('window.testCookingVoice.finishPlayback()')
    expect(mic).to_have_attribute('aria-pressed', 'false')
    assert len(posts)==2 and posts[-1]['required_ingredients']==['두부']
    assert posts[-1]['nutrition_focus']==['higher_fiber'] and posts[-1]['excluded_recipe_ids']==[]
    assert page.get_by_label('조리 제한 시간 (분)').input_value()=='20'
    assert page.evaluate('window.testCookingVoice.stopped')==2


def test_menu_voice_empty_result_speaks_and_shows_attempted_conditions(live,browser_page,monkeypatch):
    from playwright.sync_api import expect
    import app.main as main
    utterance={'text':'없는재료를 꼭 넣어줘'}
    spoken=[]
    monkeypatch.setitem(main.app.config,'B_STT_TRANSCRIBER',lambda _:utterance['text'])
    monkeypatch.setitem(main.app.config,'B_REFINEMENT_PARSER',lambda *_:dict(
        clarification='none',required_ingredients=['없는재료']))
    monkeypatch.setitem(main.app.config,'B_TTS_SYNTHESIZER',lambda text:spoken.append(text) or b'synthetic audio')
    base,_=live;page=browser_page
    install_test_voice_capture(page)
    open_recommend(page,base,from_home=True)
    mic=page.get_by_role('button',name='음성 서비스',exact=True)
    mic.click()
    page.evaluate('''() => {window.testCookingVoice.speaking=true;
      setTimeout(()=>{window.testCookingVoice.speaking=false;},180);}''')
    page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).wait_for()
    utterance['text']='좋아'
    expect(mic).to_have_attribute('aria-pressed','false')
    mic.click()
    expect(mic).to_have_attribute('title', '듣는 중 · 중지')
    with page.expect_response(lambda r:r.url.endswith('/api/recommendations') and r.request.method=='POST') as changed:
        page.evaluate('''() => {window.testCookingVoice.speaking=true;
          setTimeout(()=>{window.testCookingVoice.speaking=false;},180);}''')
    assert changed.value.json()['status']=='no_safe_recommendation'
    expect(page.locator('#recommendation-status')).to_be_visible()
    page.get_by_text('시도한 변경 조건: 없는재료 필수 포함으로',exact=True).wait_for()
    page.get_by_text('변경한 조건에 맞는 메뉴를 찾지 못했어요. 조건을 조정해 다시 요청할 수 있어요.',exact=True).wait_for()
    assert any('메뉴를 찾지 못했어요' in text for text in spoken)


def test_menu_voice_failures_keep_visible_recommendations_and_draft(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    install_test_voice_capture(page)
    page.add_init_script('window.speechSynthesis.getVoices = () => [];')
    open_recommend(page, base, from_home=True)
    results = page.locator('.recommendation-results .recipe-option h3')
    initial = results.all_text_contents()
    assert initial
    mic = page.get_by_role('button', name='음성 서비스', exact=True)

    def speak():
        if mic.get_attribute('aria-pressed') != 'true':
            mic.click()
        expect(mic).to_have_attribute('aria-pressed', 'true')
        page.evaluate('''() => { window.testCookingVoice.speaking = true;
          setTimeout(() => { window.testCookingVoice.speaking = false; }, 180); }''')

    transcripts = '**/api/recommendations/transcribe?*'
    page.route(transcripts, lambda route: route.fulfill(status=503, json={'error': 'unavailable'}))
    speak()
    page.locator('[data-view=recommend]').get_by_text('음성을 인식하지 못했어요. 다시 말씀해 주세요.', exact=True).wait_for()
    assert results.all_text_contents() == initial
    page.unroute(transcripts)

    def transcribe(route):
        request_id = int(route.request.url.rsplit('=', 1)[-1])
        route.fulfill(json={'source_request_id': request_id, 'transcript': '두부 넣고 20분으로'})

    draft = {'cook_time_limit_minutes': 20, 'purchase_allowed': True,
             'required_ingredients': ['두부'], 'excluded_ingredients': [], 'nutrition_focus': []}
    refinements = '**/api/recommendations/refine'
    page.route(transcripts, transcribe)
    page.route(refinements, lambda route: route.fulfill(json={
        'source_request_id': route.request.post_data_json['request_id'],
        'status': 'conditions_proposed', 'conditions': draft,
    }))
    page.route('**/api/recommendations/speech', lambda route: route.fulfill(status=503, json={'error': 'unavailable'}))
    speak()
    expect(page.locator('#menu-voice-status')).to_contain_text('안내 소리를 재생하지 못했어요. 화면에서 답변을 확인해 주세요.')
    page.get_by_role('button', name='이 조건으로 다시 추천', exact=True).wait_for()
    assert results.all_text_contents() == initial
    page.unroute(refinements)

    def delayed(route):
        assert route.request.post_data_json['pending_conditions'] == draft
        route.fulfill(status=504, json={'error': 'timeout'})

    page.route(refinements, delayed)
    speak()
    page.locator('[data-view=recommend]').get_by_text('조건 확인이 지연됐어요.', exact=False).wait_for()
    assert page.get_by_role('button', name='이 조건으로 다시 추천', exact=True).is_visible()
    assert page.get_by_label('조리 제한 시간 (분)').input_value() == '30'
    assert results.all_text_contents() == initial


@pytest.mark.parametrize('device, extra_ingredients', [
    ('fridge', ', 우유 30g, 소금 약간'),
    ('mobile', ''),
])
def test_inventory_recipe_shows_all_steps_and_connects_to_voice_api(live, browser_page, device, extra_ingredients):
    from app.services.catalog_repository import publish, stage, validate
    from app.services.recommendation_repository import open_db

    ingredients = '두부 100g' + extra_ingredients
    steps = ['두부를 자른다.', '두부를 찐다.']
    with closing(open_db(seed_demo=False)) as db:
        release = stage(db, 'mfds_recipe', [{
            'kind': 'recipe', 'external_id': 'inventory-tofu', 'name': '두부찜',
            'ingredients_text': ingredients, 'steps': [f'{index}. {step}' for index, step in enumerate(steps, 1)],
            'nutrition': {'basis_amount': 1, 'basis_unit': 'serving',
                          'nutrients': {'energy_kcal': 110, 'protein_g': 2.1, 'sodium_mg': 8}},
        }], source_revision='fixture')
        assert validate(db, release) == []
        db.execute("UPDATE catalog_data_sources SET rights_status='approved' WHERE code='mfds_recipe'")
        publish(db, release)

    base, _ = live
    page = browser_page
    install_test_voice_capture(page)
    if device == 'fridge':
        page.set_viewport_size({'width': 1280, 'height': 800})
    page.goto(f'{base}/{device}#recommend')
    if device == 'fridge':
        page.evaluate('() => { window.KiniCookingVoiceApi = window.testCookingVoice.transport; }')
    sign_in(page)
    writes = []

    def capture_write(request):
        if request.method == 'POST' and '/api/' in request.url:
            writes.append(request.url)

    page.on('request', capture_write)
    group = '재료가 부족하거나 확인이 필요한 메뉴' if extra_ingredients else '냉장고 속 재료로 만들 수 있는 메뉴'
    inventory = page.get_by_text(group, exact=True).locator('..')
    inventory.locator('summary').click()
    inventory.get_by_role('button', name='두부찜 조리법 보기').click()
    dialog = page.get_by_role('dialog')
    dialog.get_by_role('paragraph').filter(has_text=ingredients).wait_for()
    if extra_ingredients:
        assert dialog.locator('.recipe-stock-details').locator('dt').all_text_contents() == ['보유 재료', '부족한 재료', '원문 확인']
        assert dialog.locator('.recipe-stock-details').locator('dd').all_text_contents() == ['두부 100g', '우유 30g', '소금 약간']

    toggle = dialog.locator('.recipe-steps > summary').filter(has_text='조리 순서 확인')
    instructions = dialog.locator('.cooking-instructions')
    start = dialog.get_by_role('button', name='조리 시작', exact=True)
    confirm = dialog.get_by_role('checkbox', name='사용할 재료와 분량을 확인했습니다')
    assert not instructions.is_visible()
    toggle.click()
    assert instructions.get_by_role('listitem').all_text_contents() == steps
    assert instructions.bounding_box()['y'] + instructions.bounding_box()['height'] <= confirm.bounding_box()['y']
    assert confirm.bounding_box()['y'] < start.bounding_box()['y']
    toggle.click()
    assert not instructions.is_visible()
    assert start.is_disabled()
    assert page.evaluate('window.testCookingVoice.opened') == 0
    confirm.check()
    start.click()

    page.wait_for_url(f'{base}/{device}#cook')
    assert not dialog.is_visible()
    cooking = page.locator('[data-view=cook]')
    assert cooking.get_by_role('heading', name='두부찜', exact=True).is_visible()
    materials = cooking.get_by_role('heading', name='사용할 재료', exact=True).locator('..')
    assert materials.get_by_text('조리 기록 연결 대기', exact=True).is_visible()
    assert materials.get_by_text('식약처 제공 · 1인분 기준', exact=True).is_visible()
    assert materials.get_by_text('110 kcal', exact=True).is_visible()
    assert materials.get_by_text('2.1 g', exact=True).is_visible()
    assert materials.get_by_text('8 mg', exact=True).is_visible()
    assert materials.get_by_text(ingredients, exact=True).is_visible()
    if extra_ingredients:
        assert materials.locator('.recipe-stock-details').locator('dt').all_text_contents() == ['부족한 재료', '원문 확인']
        assert materials.locator('.recipe-stock-details').locator('dd').all_text_contents() == ['우유 30g', '소금 약간']
    assert materials.get_by_label('변경할 정확한 재료명').is_disabled()
    assert materials.get_by_role('button', name='변경 및 영양 재검증').is_disabled()
    assert cooking.get_by_role('listitem').all_text_contents() == steps
    assert cooking.get_by_role('button', name='다음 단계', exact=True).count() == 0
    if device == 'mobile':
        cooking.get_by_text('음성 서비스 연결 대기 중', exact=True).wait_for()
        assert page.evaluate('window.testCookingVoice.opened') == 0
        cooking.get_by_role('button', name='안내 종료', exact=True).click()
        page.wait_for_url(f'{base}/{device}#recommend')
        assert not writes
        return

    assert page.evaluate('window.testCookingVoice.opened') == 0
    page.evaluate('window.testCookingVoice.welcomeHeard = true')
    page.get_by_role('button', name='음성 서비스', exact=True).click()
    cooking.get_by_text('듣는 중', exact=True).wait_for()
    assert page.evaluate('window.testCookingVoice.opened') == 1
    page.evaluate("""
      window.testCookingVoice.speaking = true;
      setTimeout(() => { window.testCookingVoice.speaking = false; }, 180);
    """)
    cooking.get_by_text(f'2단계. {steps[1]}', exact=True).wait_for()
    cooking.get_by_text('음성 안내 중', exact=True).wait_for()
    assert cooking.get_by_role('listitem').all_text_contents() == steps
    assert page.evaluate('window.testCookingVoice.playing') == 1
    cooking.get_by_role('button', name='안내 종료', exact=True).click()
    page.wait_for_url(f'{base}/{device}#recommend')
    assert page.evaluate('([window.testCookingVoice.stopped, window.testCookingVoice.playing, window.testCookingVoice.closed])') == [1, 0, 1]
    assert page.get_by_role('button', name='진행 중인 조리 보기').count() == 0
    assert page.evaluate('window.testCookingVoice.signal.aborted')
    assert page.evaluate('window.testCookingVoice.calls') == [
        {'action': 'start', 'recipeExternalId': 'inventory-tofu', 'previousStep': None,
         'recording': None, 'hasApiRequest': True},
        {'action': 'utterance', 'recipeExternalId': 'inventory-tofu', 'previousStep': 0,
         'recording': 'microphone capture', 'hasApiRequest': True},
    ]
    assert not writes


@pytest.mark.parametrize('optional,device,width,height', [
    (True, 'fridge', 820, 1180), (False, 'fridge', 820, 1180),
    (False, 'mobile', 390, 844), (False, 'fridge', 1280, 820),
])
def test_v2_fridge_opens_the_review_without_requiring_microphone(live, browser_page, optional, device, width, height):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': width, 'height': height})
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    member = '10000000-0000-4000-8000-000000000002'
    request_id = '10000000-0000-4000-8000-000000000003'
    cooking_id = '10000000-0000-4000-8000-000000000004'
    recipe_id = 'inventory-review-tofu'
    recipe_name = '두부 채소볶음'
    recipe = {'name': recipe_name, 'external_id': recipe_id, 'nutrition': {},
              'ingredients_text': '두부 100g, 소금 적당량',
              'steps': ['두부를 자른다.'] + [f'준비한 채소 {i}번째를 넣어 볶는다.' for i in range(1, 21)],
              'missing_cooking_weights': [{'line_index': 1, 'name': '소금', 'optional': optional}]}
    if not optional:
        recipe['image_url'] = base + '/static/images/ingredients/tofu.webp'
    result = {'status': 'recommendations_available', 'request_id': request_id,
              'recommendations': [{'recipe_id': recipe_id, 'name': recipe_name}]}
    writes = []
    start_payloads = []
    profile_updates = []
    saved_reviews = []
    eaten = []
    replies = {
        'auth/login': {'access_token': 'synthetic-token', 'household_id': account,
                       'role': 'owner', 'expires_at': 4102444800},
        f'households/{account}': {'id': account, 'name': '합성 가구',
                                  'members': [{'id': member, 'name': '엄마', 'habitual_servings': None if optional else 1}]},
        'data/inventory': {'items': []},
        'data/inventory/recipes': {'catalog_available': True, 'needs_review': [],
                                   'ready': [{**recipe, 'matched': [], 'missing': [],
                                              'ambient': [], 'unverified': []}]},
        f'data/catalog/recipes/{recipe_id}': {'item': recipe, 'cooking_available': True},
        'recommendations': result,
        f'recommendations/{request_id}': result,
        'cooking-sessions': {'id': cooking_id, 'request_id': request_id, 'status': 'active',
                             'menu_name': recipe_name, 'planned_servings': 1,
                             'ingredients': [{'name':'두부','quantity_g':100}] + (
                                 [] if optional else [{'name':'소금','quantity_g':1.25}]),
                             'unmeasured_ingredients': [{'name': '소금', 'quantity_g': None}] if optional else []},
    }

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == f'cooking-sessions/{cooking_id}/dialogue':
            body = route.request.post_data_json
            action = body['action']
            writes.append(action)
            capture = body.get('state', {}).get('capture', {
                'participant_ids': [member], 'changes': [], 'leftover_ratio': 0,
            })
            capture['phase'] = 'review' if action == 'complete' else 'cooking'
            route.fulfill(json={'state': {'context_version': 'b' * 64 if profile_updates else 'a' * 64,
                                          'capture': capture}})
        elif path == f'households/{account}/members/{member}':
            assert route.request.method == 'PATCH'
            profile_updates.append(route.request.post_data_json)
            route.fulfill(json={'id': member, 'name': '엄마', **profile_updates[-1]})
        elif path == f'cooking-sessions/{cooking_id}/review':
            saved_reviews.append(route.request.post_data_json)
            route.fulfill(json={'status': 'cooking_saved', 'review': {
                'defer_intake': True, 'portions': [],
            }})
        elif path == 'reports/nutrition':
            today=page_date
            pending = {'session_id':cooking_id,'cooked_on':today,'meal_slot':'dinner','menu_name':recipe_name,
                       'changes':([{'name':'양파','operation':'set','quantity':2,'unit':'개'},
                                   {'name':'소시지','operation':'set','quantity':2,'unit':'개',
                                    'is_new':True,'input_facts':{'input_g':76,'grams_per_unit':38,
                                        'reference_name':'프랑크소시지',
                                        'nutrition':{'energy_kcal':183.16,'protein_g':10.9516}}},
                                   {'name':'버섯','operation':'add','quantity':1,'unit':'팩',
                                    'weight_unknown':True}] if optional else []),
                       'energy_unavailable': optional,
                       'members':[{'member_id':member,'name':'엄마','ratio':.5},{'member_id':'dad','name':'아빠','ratio':.5}]}
            route.fulfill(json={'household_id':account,'members':[], 'start_date':today, 'end_date':today,
                'nutrition_totals':{},'history':{'household_id':account,'records':[],'total':0,'offset':0},
                'pending_cooking': [pending] if saved_reviews and not eaten else []})
        elif path == f'cooking-sessions/{cooking_id}/eat':
            eaten.append(route.request.post_data_json)
            route.fulfill(status=201,json={'status':'saved','record_ids':['ME1','ME2']})
        else:
            if path in ('recommendations', 'cooking-sessions'):
                writes.append(path)
            if path == 'cooking-sessions':
                start_payloads.append(route.request.post_data_json)
            route.fulfill(status=401 if path == 'auth/session' else 200, json=replies.get(path, {}))

    page_date = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    page.route('**/api/**', synthetic_api)
    page.goto(f'{base}/{device}#recommend')
    sign_in(page)
    page.get_by_role('checkbox', name='전체 선택').check()
    page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).click()
    page.get_by_role('button', name=f'{recipe_name} 조리법 보기').click()
    dialog = page.get_by_role('dialog')
    dialog.get_by_role('checkbox', name='사용할 재료와 분량을 확인했습니다').check()
    start = dialog.get_by_role('button', name='조리 시작')
    if optional:
        expect(dialog.get_by_role('spinbutton', name='소금 사용량 (g)')).to_be_hidden()
        expect(start).to_be_enabled()
    else:
        expect(start).to_be_disabled()
        dialog.get_by_role('spinbutton', name='소금 사용량 (g)').fill('1.25')
    start.click()
    page.wait_for_url(f'{base}/{device}#cook')
    cooking = page.locator('[data-view=cook]')
    expect(cooking.get_by_text('음성 서비스 연결 대기 중', exact=True)).to_have_count(0)
    expect(cooking.get_by_text('재료와 조리 순서', exact=True)).to_be_visible()
    photo = cooking.locator('.cooking-menu img')
    if 'image_url' in recipe:
        expect(photo).to_be_visible()
        cooking_size = photo.evaluate('img => [img.clientWidth, img.clientHeight]')
    else:
        expect(photo).to_have_count(0)
    expect(cooking.locator('#cooking-guide-steps')).to_be_visible()
    expect(cooking.locator('#cooking-guide-steps .recipe-ingredient-text')).to_have_text(
        '두부 100g, 소금 (분량 미입력)' if optional else '두부 100g, 소금 1.25g')
    expect(cooking.get_by_text('두부를 자른다.', exact=True)).to_be_visible()
    page.evaluate('''() => {
      window.bottomCookingCapture={opened:0,stopped:0};
      window.originalCookingCapture=window.createCookingVoice;
      window.createCookingVoice=options=>({
        display:{phase:'listening'},
        start(){
          bottomCookingCapture.opened++;
          window.cookingCallbacks = options;
          window.simulateCookingVoice=(phase,label)=>{
            this.display.phase=phase;
            options.onStatus(label,'합성 조리 답변');
          };
          simulateCookingVoice('listening','듣는 중');
        },
        stop(){bottomCookingCapture.stopped++;}
      });
    }''')
    nav_voice=page.get_by_role('button',name='음성 서비스',exact=True)
    command = cooking.get_by_role('textbox', name='조리 변경 또는 질문')
    command.fill('입력 중인 질문')
    original_input = command.element_handle()
    def position():
        return original_input.evaluate('''async input => {
            await new Promise(requestAnimationFrame);
            return [scrollY, input.getBoundingClientRect().top, input.isConnected];
        }''')
    page.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
    before = position()
    assert before[0] > 0
    nav_voice.click()
    assert position() == before
    expect(nav_voice).to_have_attribute('aria-pressed','true')
    expect(cooking.get_by_role('button', name='음성 입력 중지', exact=True)).to_have_count(0)
    expect(page.locator('#voice-nav-reply')).to_contain_text('합성 조리 답변')
    page.evaluate("cookingCallbacks.onTranscript('양파는 언제 넣어?')")
    page.evaluate("simulateCookingVoice('thinking','답변 준비 중')")
    assert position() == before
    expect(nav_voice).to_be_disabled()
    # The cook can scroll back to a step while waiting for the reply.
    page.evaluate('window.scrollBy(0, -180)')
    reading = position()
    assert 0 < reading[0] < before[0]
    page.evaluate("cookingCallbacks.onReply('두부를 자른 다음에 넣어 주세요.')")
    page.evaluate("simulateCookingVoice('speaking','음성 안내 중')")
    assert position() == reading
    expect(cooking.get_by_role('log')).to_contain_text('두부를 자른 다음에 넣어 주세요.')
    expect(nav_voice).to_be_enabled()
    nav_voice.click()
    expect(nav_voice).to_have_attribute('data-voice-phase','listening')
    assert page.evaluate('window.bottomCookingCapture')=={'opened':2,'stopped':1}
    nav_voice.click()
    expect(nav_voice).to_have_attribute('aria-pressed','false')
    page.evaluate("""() => {
      window.dispatchEvent(new Event('online'));
      navigator.mediaDevices.dispatchEvent(new Event('devicechange'));
    }""")
    assert page.evaluate('window.bottomCookingCapture')=={'opened':2,'stopped':2}
    assert position() == reading
    nav_voice.click()
    page.evaluate("cookingCallbacks.onStatus('', '', true)")
    assert position() == reading
    expect(command).to_have_value('입력 중인 질문')
    page.evaluate('() => {window.createCookingVoice=window.originalCookingCapture;}')
    cooking.get_by_role('button', name='조리 완료', exact=True).click()
    expect(cooking.locator('.cooking-menu .badge')).to_have_text('조리 완료')
    assert page.evaluate('window.scrollY') == 0
    if 'image_url' in recipe:
        expect(photo).to_be_visible()
        assert photo.evaluate('img => [img.clientWidth, img.clientHeight]') == cooking_size
    else:
        expect(photo).to_have_count(0)
    expect(cooking.get_by_role('heading',name='재료 사용량 확인')).to_be_visible()
    expect(cooking.locator('.cooking-review-recipe, .cooking-review-composer')).to_have_count(0)
    expect(cooking.get_by_role('button',name='조리 취소')).to_be_hidden()
    expect(nav_voice).to_be_disabled()
    assert not saved_reviews and not eaten
    cooking.get_by_role('button',name='조리로 돌아가기').click()
    expect(cooking.locator('.cooking-menu .badge')).to_have_text('조리 중')
    expect(cooking.get_by_text('두부를 자른다.', exact=True)).to_be_visible()
    expect(nav_voice).to_be_enabled()
    expect(cooking.locator('.cooking-edit')).to_have_count(0)
    cooking.get_by_role('button', name='조리 완료', exact=True).click()
    expect(cooking.get_by_role('heading',name='재료 사용량 확인')).to_be_visible()
    assert not saved_reviews and not eaten
    if optional:
        expect(cooking.get_by_text('조리 시작 시 사용량 미입력 · 소금')).to_be_visible()
        assert 'missing_weights_g' not in start_payloads[0]
        expect(cooking.get_by_text('엄마의 평소 식사량을 입력하고 저장해 주세요.')).to_be_visible()
        assert not saved_reviews
        servings = cooking.get_by_role('spinbutton', name='엄마 평소 식사량 (인분)')
        servings.fill('0')
        save_servings = cooking.get_by_role('button', name='엄마 평소 식사량 저장')
        save_servings.click()
        assert not servings.evaluate('(input) => input.validity.valid')
        assert not profile_updates
        servings.fill('0.5')
        save_servings.click()
        expect(save_servings).to_have_count(0)
        expect(cooking.get_by_text('함께 먹는 가족',exact=True)).to_have_count(0)
        assert profile_updates == [{'habitual_servings': .5}]
    else:
        assert start_payloads[0]['missing_weights_g'] == {'1': 1.25}
    cooking.get_by_role('button',name='조리 기록 저장', exact=True).click()
    page.wait_for_url(f'{base}/{device}#home')
    expect(cooking.get_by_role('heading', name='조리 종료 요약')).to_have_count(0)
    assert len(saved_reviews) == 1 and saved_reviews[0]['defer_intake'] is True
    assert saved_reviews[0]['context_version'] == ('b' if optional else 'a')*64
    assert not eaten
    page.get_by_role('button',name='식사 기록하기',exact=True).click()
    page.wait_for_url(f'{base}/{device}#report')
    intake = page.get_by_role('button',name='섭취량 입력',exact=True)
    expect(intake).to_be_in_viewport()
    box = page.locator('.pending-intakes')
    expect(page.locator('.pending-intakes + .nutrition-bottom h2')).to_have_text('최근 가족 식사 기록')
    assert box.evaluate("""box => box.previousElementSibling.textContent.includes('우리 가족 영양 밸런스') ||
                           box.previousElementSibling.textContent.includes('가족 맞춤 영양 보완 메뉴')""")
    for width in (390, 820):
        page.set_viewport_size({'width': width, 'height': 840})
        assert box.evaluate("""box => {
            const right = box.getBoundingClientRect().right - parseFloat(getComputedStyle(box).paddingRight);
            return Math.abs(right - box.querySelector('button').getBoundingClientRect().right) < 2 &&
                   box.scrollWidth <= box.clientWidth;
        }""")
    intake.click()
    expect(dialog.get_by_text(page_date + ' · 저녁',exact=True)).to_be_visible()
    expect(dialog).to_contain_text('같은 날 같은 끼니에 기록한 음식이 있으면 함께 저장돼요.')
    expect(dialog.locator('input[type="date"], input[type="time"], select')).to_have_count(0)
    if optional:
        expect(dialog.get_by_text('양파 총 2개',exact=True)).to_be_visible()
        expect(dialog.get_by_text('소시지 2개 추가',exact=True)).to_be_visible()
        dialog.get_by_text('프랑크소시지 1개 약 38g 기준 · 76g · 183.2 kcal',exact=True).click()
        expect(dialog.get_by_text('11 g',exact=True)).to_be_visible()
        assert dialog.locator('.batch-ingredient-nutrition').evaluate('el => el.scrollWidth <= el.clientWidth')
        expect(dialog.get_by_text('중량 미확인',exact=True)).to_be_visible()
        expect(dialog.get_by_text('이 요리의 열량은 합계에 포함되지 않아요.',exact=False)).to_be_visible()
    else:
        expect(dialog.get_by_text('조리 중 바꾼 재료가 없어요.',exact=True)).to_be_visible()
        expect(dialog.get_by_text('이 요리의 열량은 합계에 포함되지 않아요.',exact=False)).to_have_count(0)
    dialog.get_by_role('spinbutton',name='엄마 (%)').fill('60')
    save = dialog.get_by_role('button',name='식사 기록 저장')
    expect(save).to_be_disabled()
    dialog.get_by_role('spinbutton',name='엄마 (%)').fill('30')
    expect(dialog.get_by_text('먹은 양 80% · 남은 음식 20%')).to_be_visible()
    save.click()
    expect(dialog).not_to_be_visible()
    expect(page.get_by_text('섭취량 입력 대기')).to_have_count(0)
    assert len(eaten)==1 and eaten[0]['percentages']==[{'member_id':member,'percent':30},{'member_id':'dad','percent':50}]
    assert set(eaten[0]) == {'request_id', 'confirmed', 'percentages'}


@pytest.mark.parametrize('viewport_width', [390, 1280])
def test_new_family_api_registration_then_existing_mobile_login(live, browser_page, viewport_width):
    from playwright.sync_api import expect
    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': viewport_width, 'height': 844})
    credentials = {'login_name': 'new-family-owner', 'password': 'synthetic-onboarding-password'}
    assert page.request.post(base + '/api/auth/register', data=credentials).status == 201
    account = page.request.post(base + '/api/auth/account-login', data=credentials)
    assert account.status == 200
    created = page.request.post(base + '/api/households', data={'name': '신규 테스트 가족'},
                               headers={'Authorization': f"Bearer {account.json()['access_token']}"})
    assert created.status == 201
    household_id = created.json()['id']
    login = page.request.post(base + '/api/auth/login', data={**credentials, 'household_id': household_id})
    assert login.status == 200
    headers = {'Authorization': f"Bearer {login.json()['access_token']}"}
    for name, age in [('새 구성원 하나', 40), ('새 구성원 둘', 10)]:
        registered = page.request.post(base + f'/api/households/{household_id}/members',
                                      headers=headers, data={'name': name, 'age': age})
        assert registered.status == 201
    assert page.request.get(base + f'/api/members?household_id={household_id}').status == 401
    page.context.clear_cookies()
    page.goto(base + '/mobile')
    page.get_by_label('가구 ID').fill(str(household_id))
    sign_in(page, credentials['login_name'], credentials['password'])
    expect(page.get_by_text('등록된 식재료가 없어요.', exact=True)).to_be_visible()
    expect(page.get_by_text('최근 7일간 저장된 식사 기록이 없어요.', exact=True)).to_be_visible()
    page.locator('.home-recommendation-link').click()
    expect(page.locator('[data-view=recommend] .member')).to_have_count(2)
    for name in ('새 구성원 하나', '새 구성원 둘'):
        expect(page.get_by_role('button', name=name, exact=True)).to_be_visible()
    page.locator('#household-settings').click()
    page.get_by_role('button', name='+ 구성원 추가', exact=True).click()
    page.get_by_label('가족 호칭', exact=True).fill('첫째')
    assert page.get_by_text('엄마, 아빠, 첫째처럼 가족 안에서 부르는 호칭을 입력해 주세요.', exact=True).is_visible()
    page.get_by_label('나이', exact=True).fill('12')
    page.get_by_label('키 (cm, 선택)', exact=True).fill('153.5')
    page.get_by_label('알레르기 (쉼표 구분)').fill('새우')
    dialog = page.get_by_role('dialog')
    fields = dialog.locator('form > .scenario-controls')
    field_labels = fields.locator(':scope > .scenario-field > span:first-child')
    upper_fields = ['가족 호칭', '나이', '키 (cm, 선택)', '몸무게 (kg, 선택)', '영양 기준 성별 (선택)']
    assert field_labels.all_text_contents()[:5] == upper_fields
    columns = fields.evaluate('(grid) => getComputedStyle(grid).gridTemplateColumns')
    assert len(columns.split()) == 2
    assert dialog.get_by_role('radio', name='잘 모르겠어요', exact=True).is_checked()
    assert dialog.get_by_text('대부분 앉아서 지내고, 걷거나 운동하는 시간이 적어요.', exact=True).is_visible()
    assert dialog.get_by_text('주로 앉아서 지내지만, 출퇴근이나 산책으로 꾸준히 걸어요.', exact=True).is_visible()
    dialog.get_by_role('radio', name='저활동적', exact=True).check()
    with page.expect_response(lambda r: r.url.endswith(f'/api/households/{household_id}/members')) as member:
        page.get_by_role('button', name='구성원 추가', exact=True).click()
    assert member.value.status == 201
    page.get_by_role('heading', name='첫째', exact=True).wait_for()
    page.get_by_role('button', name='첫째 상세 보기', exact=True).click()
    dialog = page.get_by_role('dialog', name='가족 정보 수정')
    edit = dialog.locator('form.member-edit')
    basics = edit.locator('.member-edit-basic')
    expect(basics.get_by_label('나이', exact=True)).to_be_visible()
    expect(basics.get_by_label('영양 기준 성별 (선택)', exact=True)).to_be_visible()
    assert dialog.get_by_label('가족 호칭', exact=True).input_value() == '첫째'
    physical = edit.locator('summary').filter(has_text='키·몸무게·활동량')
    food = edit.locator('summary').filter(has_text='알레르기·음식 취향')
    expect(physical).to_contain_text('153.5 cm · 저활동적')
    expect(food).to_contain_text('알레르기 · 새우')
    expect(dialog.get_by_label('키 (cm, 선택)', exact=True)).to_be_hidden()
    expect(dialog.get_by_label('알레르기 (쉼표 구분)', exact=True)).to_be_hidden()
    physical.click()
    food.click()
    assert dialog.get_by_label('알레르기').input_value() == '새우'
    assert dialog.get_by_label('키 (cm, 선택)', exact=True).input_value() == '153.5'
    expect(dialog.get_by_label('활동량', exact=True)).to_have_value('low_active')
    dialog.get_by_role('button', name='활동량 설명').click()
    expect(page.get_by_role('heading', name='활동량 안내')).to_be_visible()
    page.keyboard.press('Escape')
    expect(page.get_by_role('heading', name='활동량 안내')).to_be_hidden()
    assert page.get_by_role('button', name='저장', exact=True).is_disabled()
    dialog.get_by_label('가족 호칭', exact=True).fill('둘째')
    dialog.get_by_label('나이', exact=True).fill('13')
    dialog.get_by_label('알레르기 (쉼표 구분)', exact=True).fill('게')
    dialog.get_by_label('비선호 음식 (쉼표 구분)', exact=True).fill('고수, 버섯')
    dialog.get_by_label('몸무게 (kg, 선택)', exact=True).fill('48.2')
    dialog.get_by_label('활동량', exact=True).select_option('active')
    expect(physical).to_contain_text('153.5 cm · 48.2 kg · 활동적')
    expect(food).to_contain_text('알레르기 · 게')
    physical.click()
    food.click()
    with page.expect_response(lambda r: r.request.method == 'PATCH') as updated:
        dialog.get_by_role('button', name='저장', exact=True).click()
    assert updated.value.status == 200
    assert updated.value.request.post_data_json == {
        'name': '둘째', 'age': 13, 'allergies': ['게'], 'dislikes': ['고수', '버섯'],
        'weight_kg': 48.2, 'activity_level': 'active',
    }
    card = page.locator('.family-card').filter(has=page.get_by_role('heading', name='둘째', exact=True))
    expect(card.get_by_text('153.5 cm · 48.2 kg', exact=True)).to_be_visible()
    page.get_by_role('button', name='둘째 삭제', exact=True).click()
    expect(page.get_by_text('현재 연결에서는 구성원 삭제를 지원하지 않아요.', exact=True)).to_be_visible()
    assert page.get_by_role('button', name='최종 삭제', exact=True).count() == 0
    page.get_by_role('button', name='닫기', exact=True).first.click()
    page.locator('[data-view-link=home]').last.click()
    page.locator('.home-recommendation-link').click()
    assert page.get_by_role('button', name='둘째', exact=True).get_attribute('aria-pressed') == 'false'
    page.get_by_role('button', name='둘째', exact=True).click()
    page.locator('[data-view-link=home]').last.click()
    page.locator('[data-view-link=recommend]').click()
    assert page.get_by_role('button', name='둘째', exact=True).get_attribute('aria-pressed') == 'true'
    select_all = page.get_by_role('checkbox', name='전체 선택', exact=True)
    assert select_all.evaluate('(input) => input.indeterminate')
    select_all.press('Space')
    page.locator('body[aria-busy=false]').wait_for()
    expect(select_all).to_be_checked()
    expect(page.locator('[data-view=recommend] .member[aria-pressed=true]')).to_have_count(3)
    select_all.press('Space')
    page.locator('body[aria-busy=false]').wait_for()
    expect(select_all).not_to_be_checked()
    expect(page.locator('[data-view=recommend] .member[aria-pressed=true]')).to_have_count(0)
    assert page.get_by_role('button', name='맞춤 메뉴 추천받기', exact=True).is_disabled()
    assert not page.evaluate('localStorage.length || sessionStorage.length')
    page.context.clear_cookies()
    page.goto(base + '/fridge#profile')
    page.reload()
    page.get_by_label('가구 ID').fill(str(household_id))
    sign_in(page, credentials['login_name'], credentials['password'])
    page.get_by_role('button', name='둘째 상세 보기', exact=True).click()
    expect(physical).to_contain_text('153.5 cm · 48.2 kg · 활동적')
    assert dialog.get_by_label('나이', exact=True).input_value() == '13'
    expect(food).to_contain_text('알레르기 · 게')
    food.click()
    assert dialog.get_by_label('알레르기 (쉼표 구분)', exact=True).input_value() == '게'
    assert dialog.get_by_label('비선호 음식 (쉼표 구분)', exact=True).input_value() == '고수, 버섯'


@pytest.mark.parametrize('width, from_inventory', [(390, False), (1280, False), (1280, True)])
def test_real_api_cooking_and_saved_nutrition(live, browser_page, tmp_path, monkeypatch, width, from_inventory):
    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 844 if width == 390 else 800})
    if from_inventory:
        from app.services import recipe_instructions
        from app.services.catalog_repository import publish, stage, validate
        from app.services.recommendation_repository import open_db

        recipe_name = '두부 버섯밥'
        instructions = ['쌀을 씻는다.', '두부와 버섯을 넣어 익힌다.']
        recipe_external_id = 'approved-inventory-tofu'
        with closing(open_db(seed_demo=False)) as db:
            recipe = db.execute('SELECT id, name, servings FROM recipes WHERE name=?', (recipe_name,)).fetchone()
            release = stage(db, 'mfds_recipe', [{
                'kind': 'recipe', 'external_id': recipe_external_id, 'name': recipe_name,
                'ingredients_text': '쌀 400g, 두부 400g, 버섯 300g',
                'servings': recipe['servings'], 'steps': instructions,
            }], source_revision='fixture')
            assert validate(db, release) == []
            db.execute("UPDATE catalog_data_sources SET rights_status='approved' WHERE code='mfds_recipe'")
            publish(db, release)
            link = {
                'recipe_id': recipe['id'], 'expected_recipe_name': recipe['name'],
                'servings': recipe['servings'], 'external_id': recipe_external_id,
                'ingredients_sha256': recipe_instructions.ingredient_fingerprint(db, recipe['id']),
                'reviewed_at': '2026-12-01', 'review_evidence': 'synthetic test mapping',
                'release_id': release, 'expected_public_name': recipe_name,
            }
        links = tmp_path / 'instruction-links.json'
        links.write_text(json.dumps({'version': 1, 'links': [link]}), encoding='utf-8')
        monkeypatch.setattr(recipe_instructions, 'LINKS', links)
        open_recommend(page, base)
        stock = page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).locator('..')
        stock.locator('summary').click()
        stock.get_by_role('button', name=f'{recipe_name} 조리법 보기').click()
        page.get_by_label('사용할 재료·분량과 알레르기 조건을 확인했습니다').check()
    else:
        open_recommend(page, base, from_home=True)
        assert page.locator('#recommendation-status').get_attribute('data-state') == 'recommendations_available'
        assert page.locator('.recipe-option').count() > 0
        Path('output/ui').mkdir(parents=True,exist_ok=True)
        page.screenshot(path=f'output/ui/live-recommend-{width}.png',full_page=True)
        recipe = page.locator('.recipe-option').filter(has_text='두부').first
        recipe_name = recipe.get_by_role('heading').inner_text()
        recipe.get_by_role('button').click()
        page.get_by_label('실제 재료·분량 및 데이터 품질을 확인했습니다').check()
    page.get_by_role('button', name='조리 시작', exact=True).click()
    page.locator('[data-view=cook]').get_by_text('음성 서비스 연결 대기 중', exact=True).wait_for()
    materials = page.get_by_role('heading', name='사용할 재료', exact=True).locator('..')
    assert materials.get_by_text('서버 계산 1인분 영양', exact=True).is_visible()
    assert materials.get_by_role('button', name='변경 및 영양 재검증').is_enabled()
    if from_inventory:
        assert page.locator('#cooking-guide-steps li').all_text_contents() == instructions
    page.get_by_role('button', name='안내 종료', exact=True).click()
    page.wait_for_url(f'{base}/mobile#recommend')
    page.get_by_role('button', name='진행 중인 조리 보기', exact=True).click()
    page.wait_for_url(f'{base}/mobile#cook')
    assert page.locator('[data-view=cook]').get_by_text('음성 안내가 종료되었어요.', exact=True).is_visible()
    page.get_by_label('변경할 정확한 재료명').fill('버섯')
    page.get_by_label('이번 조리 총 사용량').fill('0')
    page.get_by_role('button', name='변경 및 영양 재검증').click()
    page.locator('body[aria-busy=false]').wait_for()
    assert '버섯:' not in page.locator('[data-view=cook]').inner_text()
    # A rejected change preserves the last server-validated ingredients.
    page.get_by_label('변경할 정확한 재료명').fill('새우')
    page.get_by_label('이번 조리 총 사용량').fill('100')
    page.get_by_role('button', name='변경 및 영양 재검증').click()
    page.get_by_role('alert').wait_for()
    assert '새우: 100g' not in page.locator('[data-view=cook]').inner_text()
    assert '계획 1인분' in page.locator('[data-view=cook]').inner_text()
    page.get_by_role('button', name='조리 완료 · 섭취량 확인', exact=True).click()
    assert page.get_by_label('실제 섭취량 (인분)').input_value() == ''
    page.get_by_label('실제 섭취량 (인분)').fill('0.5')
    page.get_by_label('실제 사용량과 개인별 섭취량을 확인했습니다').check()
    from app.services.recommendation_repository import open_db
    with open_db() as db:
        used=json.loads(db.execute("SELECT ingredients_json FROM cooking_sessions WHERE status='active'").fetchone()[0])
        stock_before={r['ingredient_id']:r['quantity_g'] for r in db.execute('SELECT ingredient_id,quantity_g FROM inventory_items')}
    # Check the A snapshot directly after applying the outflows and after B completes.
    page.get_by_role('button', name='수동 출고량 확인', exact=True).click()
    page.get_by_label('아직 출고하지 않은 재료이며 위 재고와 중량을 확인했습니다').check()
    with page.expect_response(lambda r: r.url.endswith('/api/data/inventory')) as withdrawn:
        page.get_by_role('button', name='수동 출고 확정', exact=True).click()
    after_withdrawal = withdrawn.value.json()
    page.get_by_label('실제 사용량과 개인별 섭취량을 확인했습니다').check()
    with page.expect_response(lambda r: r.url.endswith('/api/data/inventory')) as refreshed, page.expect_response(lambda r: r.url.endswith('/complete')) as saved:
        page.get_by_role('button', name='서버에 식사 기록 저장', exact=True).click()
    assert saved.value.status == 201
    assert refreshed.value.json() == after_withdrawal
    saved_nutrition=saved.value.json()['nutrition_per_serving']
    report = page.locator('[data-view=report]')
    recent = report.locator('.family-meals button').filter(has_text=recipe_name)
    recent.wait_for()
    from app.services.recommendation_repository import open_db
    with open_db() as db:
        assert db.execute('SELECT COUNT(*) FROM meal_records').fetchone()[0] == 1
        assert db.execute('SELECT servings FROM meal_record_items').fetchone()[0] == .5
        protein = db.execute("SELECT amount FROM nutrition_intakes WHERE nutrient='protein_g'").fetchone()[0]
        assert protein == round(saved_nutrition['protein_g'] * .5, 2)
        member_name = db.execute('SELECT name FROM members WHERE id=3').fetchone()[0]
        stock_after={r['ingredient_id']:r['quantity_g'] for r in db.execute('SELECT ingredient_id,quantity_g FROM inventory_items')}
        for ingredient in used:
            assert stock_after[ingredient['ingredient_id']]==stock_before[ingredient['ingredient_id']]-ingredient['quantity_g']
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    Path('output/ui').mkdir(parents=True,exist_ok=True)
    page.screenshot(path=f'output/ui/live-record-{width}.png',full_page=True)
    feedback = page.get_by_role('dialog')
    recent.click()
    feedback.get_by_role('button', name='식후 평가', exact=True).click()
    feedback.get_by_role('group', name='맛', exact=True).wait_for()
    assert feedback.get_by_role('button', name='평가 저장', exact=True).is_disabled()
    feedback.get_by_role('button', name='평가 건너뛰기').click()
    page.reload()
    recent.wait_for()
    family_summary = report.get_by_role('table')
    protein_row = family_summary.get_by_role('row').filter(has_text='단백질')
    shown_protein = Decimal(str(protein)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP).normalize()
    assert protein_row.get_by_text(f'{shown_protein:f} g', exact=True).is_visible()
    assert protein_row.get_by_text('기록 더 필요', exact=True).is_visible()
    badge_tops = protein_row.locator('.badge').evaluate_all('badges => badges.map(badge => badge.getBoundingClientRect().top)')
    assert max(badge_tops) - min(badge_tops) < 0.5
    assert family_summary.get_by_role('row').filter(has_text='식이섬유').get_by_text('미제공', exact=True).is_visible()
    filters = report.get_by_role('group', name='영양 현황 대상')
    filter_names = filters.get_by_role('button').all_text_contents()
    other_member = next(name for name in filter_names if name not in ('우리 가족', member_name))
    filters.get_by_role('button', name=other_member, exact=True).click()
    report.locator('.nutrition-bottom [data-status=empty]').wait_for()
    assert not report.get_by_role('heading', name=recipe_name, exact=True).count()
    filters.get_by_role('button', name='우리 가족', exact=True).click()
    family_summary.get_by_role('button', name=member_name, exact=True).click()
    report.get_by_role('heading', name=recipe_name, exact=True).wait_for()
    member_summary = report.locator('section').filter(
        has=page.get_by_role('heading', name=f'{member_name}의 최근 영양 현황', exact=True),
    )
    assert member_summary.get_by_text(f'{shown_protein:f} g', exact=True).is_visible()
    page.get_by_role('link', name='KINI 홈', exact=True).click()
    home_records = page.locator('[data-view=home] .receipts')
    home_records.get_by_role('heading', name=recipe_name, exact=True).wait_for()
    assert '0.5인분' in home_records.inner_text()
    home_records.get_by_role('button', name='식후 평가', exact=True).click()
    taste = feedback.get_by_role('group', name='맛', exact=True)
    salt = feedback.get_by_role('group', name='간', exact=True)
    taste.get_by_role('button', name='이 항목 건너뛰기', pressed=True).wait_for()
    taste.get_by_role('button', name='맛있어요', exact=True).click()
    salt.get_by_role('button', name='적당해요', exact=True).click()
    save = feedback.get_by_role('button', name='평가 저장', exact=True)
    with page.expect_response(lambda r: r.url.endswith('/feedback') and r.request.method == 'POST') as review:
        save.click()
    assert review.value.status == 200
    assert review.value.json()['feedback'] == {'taste': 'good', 'salt': 'balanced', 'difficulty': None}
    feedback.get_by_text('평가를 저장했어요.', exact=True).wait_for()
    page.reload()
    home_records.get_by_role('button', name='식후 평가', exact=True).click()
    taste.get_by_role('button', name='맛있어요', pressed=True).wait_for()
    assert salt.get_by_role('button', name='적당해요', pressed=True).is_visible()
    difficulty = feedback.get_by_role('group', name='난이도', exact=True)
    assert difficulty.get_by_role('button', name='이 항목 건너뛰기', pressed=True).is_visible()
    page.keyboard.press('Escape')
    page.locator('button[data-view-link=report]').click()
    assert report.get_by_role('button', name='가족 맞춤 메뉴 찾기', exact=True).count() == 0


def test_terminal_states_never_show_previous_candidates(live, browser_page):
    base, mode = live
    page=browser_page
    open_recommend(page,base)
    request_recommend(page)
    controls = page.get_by_role('region', name='추천 조건', exact=True)
    meal = controls.get_by_role('group', name='식사 끼니')
    limit = controls.get_by_label('조리 제한 시간 (분)')
    purchase = controls.get_by_role('checkbox', name='부족한 재료 구매 가능', exact=True)
    assert meal.get_by_role('radio', name='저녁').is_checked()
    assert limit.is_visible() and purchase.is_visible()
    assert controls.get_by_label('반드시 포함할 재료 (쉼표로 구분)').is_visible()
    assert controls.get_by_label('주재료로 원하는 재료 (쉼표로 구분)').is_visible()
    assert meal.get_by_role('radio').count() == 3
    limit.fill('241')
    request_recommend(page)
    assert page.get_by_role('alert').inner_text() == '조리 제한 시간은 1~240분으로 입력해 주세요.'
    limit.fill('1')
    breakfast = meal.get_by_role('radio', name='아침')
    breakfast.check()
    breakfast.press('ArrowRight')
    assert meal.get_by_role('radio', name='점심').is_checked()
    assert not meal.get_by_role('radio', name='저녁').is_checked()
    purchase.uncheck()
    with page.expect_request(lambda request: request.method == 'POST' and request.url.endswith('/api/recommendations')) as recommendation:
        request_recommend(page)
    payload = recommendation.value.post_data_json
    assert payload['participant_ids'] == [3]
    assert payload['cook_time_limit_minutes'] == 1 and payload['purchase_allowed'] is False
    assert payload['meal_type'] == 'lunch' and payload['excluded_ingredients'] == []
    assert payload['required_ingredients'] == []
    assert page.locator('#recommendation-status').get_attribute('data-state') == 'no_safe_recommendation'
    assert page.locator('.recipe-option').count() == 0
    limit.fill('30')
    purchase.check()

    def add_private_filter(route):
        payload = {**route.request.post_data_json, 'excluded_ingredients': ['010-1234-5678']}
        route.fulfill(response=route.fetch(post_data=json.dumps(payload)))

    page.route('**/api/recommendations', add_private_filter)
    request_recommend(page)
    assert page.locator('#recommendation-status').get_attribute('data-state') == 'privacy_blocked'
    assert page.locator('.reason-card').count() == 0
    page.unroute('**/api/recommendations', add_private_filter)
    mode['error']=True
    request_recommend(page)
    assert page.locator('#recommendation-status').get_attribute('data-state') == 'api_error'
    assert page.locator('.recipe-option').count() == 0
    mode['error']=False
    request_recommend(page)
    assert page.locator('.recipe-option').count() > 0
    page.route('**/api/recommendations',lambda route:route.fulfill(status=500,content_type='text/html',body='server failure'))
    request_recommend(page)
    assert page.locator('#recommendation-status').get_attribute('data-state') == 'api_error'
    assert page.locator('.recipe-option').count() == 0
    assert '서버 응답을 읽을 수 없습니다' in page.get_by_role('alert').inner_text()


def test_cooking_help_dialogue_draft_survives_common_guide_integration(live, browser_page):
    """The merged common cooking page keeps dialogue edits transient."""
    from app.services.recommendation_repository import open_db
    base, _ = live
    page = browser_page
    open_recommend(page, base, from_home=True)
    page.locator('.recipe-option').filter(has_text='두부').first.get_by_role('button').click()
    page.get_by_label('실제 재료·분량 및 데이터 품질을 확인했습니다').check()
    page.get_by_role('button', name='조리 시작', exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    with closing(open_db()) as db:
        before = db.execute('SELECT ingredients_json FROM cooking_sessions ORDER BY id DESC LIMIT 1').fetchone()[0]
        stock = [tuple(row) for row in db.execute('SELECT id,quantity_g FROM inventory_items ORDER BY id')]
    page.get_by_text('조리 도움말', exact=True).click()
    page.get_by_label('조리 질문', exact=True).fill('버섯 빼줘')
    with page.expect_response(lambda r: r.url.endswith('/dialogue') and r.request.post_data_json.get('action') == 'utterance') as response:
        page.get_by_role('button', name='질문 보내기', exact=True).click()
    result = response.value.json()
    assert response.value.status == 200 and result['effect'] == 'draft_updated'
    assert result['state']['draft'][0]['quantity'] == 0 and result['persisted'] is False
    page.get_by_role('heading', name='대화로 변경한 사용량 초안', exact=True).wait_for()
    assert page.get_by_text('버섯: 제외', exact=True).is_visible()
    page.get_by_label('조리 질문', exact=True).fill('일시정지')
    with page.expect_response(lambda r: r.url.endswith('/dialogue')) as response:
        page.get_by_role('button', name='질문 보내기', exact=True).click()
    assert response.value.json()['state']['mode'] == 'paused'
    assert response.value.json()['state']['draft'] == result['state']['draft']
    with closing(open_db()) as db:
        assert db.execute('SELECT ingredients_json FROM cooking_sessions ORDER BY id DESC LIMIT 1').fetchone()[0] == before
        assert [tuple(row) for row in db.execute('SELECT id,quantity_g FROM inventory_items ORDER BY id')] == stock
        assert db.execute('SELECT COUNT(*) FROM meal_records').fetchone()[0] == 0


def test_legacy_queries_data_state_and_stale_start(live,browser_page):
    base,_=live;page=browser_page
    page.route('**/api/data-quality/summary',lambda route:route.fulfill(status=404,json={'error':'contract pending'}))
    open_recommend(page,base)
    request_recommend(page)
    page.locator('.recipe-option').first.get_by_role('button').click()
    page.get_by_label('실제 재료·분량 및 데이터 품질을 확인했습니다').check()
    page.route('**/api/recommendations/*',lambda route:route.fulfill(json={'status':'stale_unvalidated','recommendations':[{'name':'MUST NOT DISPLAY'}],'warnings':['release changed']}))
    page.get_by_role('button',name='조리 시작',exact=True).click()
    page.get_by_role('alert').wait_for()
    assert page.get_by_role('button',name='조리 시작',exact=True).count()==0
    page.locator('[data-view-link=inventory]:visible').first.click()
    page.locator('body[aria-busy=false]').wait_for()
    page.get_by_role('button', name='상세보기', exact=True).click()
    page.get_by_role('button',name='영양 조회',exact=True).first.click()
    page.get_by_role('dialog').wait_for()
    assert '데모 추정치' in page.get_by_role('dialog').inner_text()
    assert '기준량: 100 g' in page.get_by_role('dialog').inner_text()
    legacy_nutrition = page.request.get(base + '/api/nutrition', params={'food_name': '두부'})
    assert legacy_nutrition.status == 200 and legacy_nutrition.json()['source'] == '테스트 영양 응답'
    page.get_by_role('button',name='닫기',exact=True).click()
    assert not page.get_by_text('기타 식재료 도구', exact=True).count()
    assert not page.get_by_role('button', name='재고에 대해 질문', exact=True).count()
    # The separate local general-chat API remains backward compatible.
    legacy = page.request.post(base + '/api/chat', data={'question': '테스트 질문'})
    assert legacy.status == 200 and legacy.json()['answer'] == '로컬 채팅 테스트 응답'
    page.locator('[data-view-link=profile]:visible').first.click()
    page.get_by_text('가구 계정 및 데이터 출처', exact=True).click()
    page.locator('[data-view=profile]').get_by_text('/api/data-quality/summary', exact=False).wait_for()
    page.set_viewport_size({'width':1280,'height':900})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    Path('output/ui').mkdir(parents=True,exist_ok=True)
    page.screenshot(path='output/ui/live-desktop-data.png',full_page=True)


@pytest.mark.parametrize('device,width', [('mobile', 390), ('fridge', 1280)])
def test_member_meals_page_by_three(live, browser_page, device, width):
    from urllib.parse import parse_qs, urlsplit
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 844})
    page.goto(f'{base}/{device}')
    sign_in(page)
    page.locator('[data-view-link=report]:visible').first.click()
    page.locator('.family-balance thead th button').first.wait_for()
    offsets = []

    def records(route):
        query = parse_qs(urlsplit(route.request.url).query)
        offset, limit = int(query['offset'][0]), int(query['limit'][0])
        offsets.append(offset)
        total = 3 if query['period'][0] == 'month' else 22
        rows = [dict(record_id=i, recipe_name=f'식사 {i}', meal_type='lunch', meal_date='2026-12-15',
                     items=[dict(member_name='엄마', servings=1)], nutrition_totals={'energy_kcal': 100 + i})
                for i in range(offset + 1, min(offset + limit, total) + 1)]
        if not offset:
            rows[0]['items'] = [dict(member_name='엄마', name='밥', servings=1),
                                dict(member_name='엄마', name='된장국', servings=.5)]
        route.fulfill(json=dict(household_id=1, records=rows, offset=offset, limit=limit, total=total,
                                has_more=offset + limit < total))

    page.route('**/api/meal-records?**', records)
    page.route('**/api/meal-records/4/feedback**', lambda route: route.fulfill(json={'feedback': None}))
    page.locator('.family-balance thead th button').first.click()
    card = page.locator('.nutrition-bottom')
    rows = card.locator('.receipts h3')
    previous = card.get_by_role('button', name='이전 식사 기록')
    following = card.get_by_role('button', name='다음 식사 기록')

    def assert_centered_pager():
        parent = card.bounding_box()
        left, right = previous.bounding_box(), following.bounding_box()
        assert abs(left['x'] + right['x'] + right['width'] - 2 * parent['x'] - parent['width']) < 3

    expect(rows).to_have_text(['식사 1', '식사 2', '식사 3'])
    expect(card.get_by_text('엄마 · 밥 · 1인분',exact=True)).to_be_visible()
    expect(card.get_by_text('엄마 · 된장국 · 0.5인분',exact=True)).to_be_visible()
    expect(previous).to_be_disabled()
    assert_centered_pager()
    expect(page.get_by_text('보완이 필요한 영양소', exact=True)).to_have_count(0)
    following.click()
    expect(rows).to_have_text(['식사 4', '식사 5', '식사 6'])
    expect(card.get_by_text('2 / 8', exact=True)).to_be_visible()
    assert offsets == [0]
    card.get_by_role('button', name='식후 평가').first.click()
    expect(page.get_by_role('dialog')).to_contain_text('평가 대상 · 식사 4')
    page.keyboard.press('Escape')
    expect(rows.first).to_have_text('식사 4')
    for _ in range(6):
        following.click()
    expect(rows).to_have_text(['식사 22'])
    expect(following).to_be_disabled()
    previous.click()
    expect(rows).to_have_text(['식사 19', '식사 20', '식사 21'])
    assert offsets == [0, 21, 0]
    page.get_by_role('group', name='영양 조회 기간').get_by_role('button', name='최근 한 달').click()
    expect(rows).to_have_text(['식사 1', '식사 2', '식사 3'])
    expect(card.locator('nav')).to_have_count(0)

    periods = page.get_by_role('group', name='영양 조회 기간')
    expect(periods.get_by_role('button')).to_have_text(['최근 7일', '최근 한 달'])
    page.get_by_role('group', name='영양 현황 대상').get_by_role('button', name='우리 가족').click()
    names = card.locator('.family-meals strong')
    expect(names).to_have_text(['식사 1', '식사 2', '식사 3'])
    expect(card.locator('nav')).to_have_count(0)
    with page.expect_response(lambda r: '/api/reports/nutrition?' in r.url and 'period=week' in r.url) as week:
        periods.get_by_role('button', name='최근 7일').click()
    from datetime import date
    report = week.value.json()
    assert (date.fromisoformat(report['end_date']) - date.fromisoformat(report['start_date'])).days == 6
    expect(previous).to_be_disabled()
    following.click()
    expect(names).to_have_text(['식사 4', '식사 5', '식사 6'])
    expect(card.get_by_text('2 / 8', exact=True)).to_be_visible()
    assert_centered_pager()
    assert card.locator('.family-meal-button').first.bounding_box()['width'] > card.bounding_box()['width'] - 60
    names.first.click()
    expect(page.get_by_role('dialog')).to_contain_text('식사 4')
    page.keyboard.press('Escape')
    expect(names.first).to_have_text('식사 4')
    previous.click()
    expect(names.first).to_have_text('식사 1')
    following.click()
    with page.expect_response(lambda r: '/api/reports/nutrition?' in r.url and 'period=month' in r.url) as month:
        periods.get_by_role('button', name='최근 한 달').click()
    report = month.value.json()
    assert (date.fromisoformat(report['end_date']) - date.fromisoformat(report['start_date'])).days == 29
    expect(names).to_have_text(['식사 1', '식사 2', '식사 3'])
    expect(card.locator('nav')).to_have_count(0)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_daily_needs_keep_profile_targets_and_inventory_menu(live, browser_page):
    from app.services.recommendation_repository import open_db
    with open_db() as db:
        db.execute("UPDATE members SET reference_sex='male',height_cm=170,weight_kg=70,activity_level='low_active' WHERE id=1")
    base, _ = live
    page = browser_page
    page.goto(base + '/mobile')
    token = sign_in(page)
    page.locator('[data-view-link=report]:visible').first.click()
    page.locator('body[aria-busy=false]').wait_for()
    page.locator('.family-balance thead th button').first.click()
    page.locator('body[aria-busy=false]').wait_for()
    page.get_by_role('heading', name='식사 기록 저장 확인').wait_for()
    assert not page.get_by_role('button', name='오늘 기록 기준 확인').count()
    needs = page.request.get(base + '/api/reports/nutrition/needs?period=today&household_id=1&member_id=1',
                             headers={'Authorization': f'Bearer {token}'})
    assert needs.status == 200
    facts = needs.json()['members'][0]['nutrients']
    assert facts['energy_kcal']['target_source'] == 'kdri_formula'
    assert facts['fat_g']['target_range']['min'] > 0
    assert facts['fat_g']['remaining_range'] is None
    assert not page.get_by_role('button', name='이 구성원 메뉴 추천', exact=True).count()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('[data-view-link=recommend]:visible').first.click()
    page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).wait_for()


def test_inventory_registration_uses_normalization_without_replacing_legacy_stock(live,browser_page):
    base,_=live;page=browser_page
    open_recommend(page,base)
    page.locator('[data-view-link=inventory]:visible').first.click()
    page.get_by_role('button', name='+ 식재료 추가', exact=True).click()
    assert page.get_by_role('dialog').get_by_text('보관일은 입고 확정일로 기록돼요.', exact=True).is_visible()
    page.get_by_label('등록할 정확한 재료명').fill('당근')
    page.get_by_label('측정 중량').fill('0.123')
    page.get_by_label('단위', exact=True).select_option('kg')
    page.get_by_label('재료명·실제 중량을 확인했습니다').check()
    page.get_by_role('button',name='입고 확정',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_role('alert').count()==0
    from app.services.recommendation_repository import open_db
    with open_db() as db:
        row=db.execute('SELECT quantity_g,received_at,expiry_date FROM inventory_items ORDER BY id DESC LIMIT 1').fetchone()
        assert row['quantity_g']==123
        assert row['received_at']==datetime.now(timezone(timedelta(hours=9))).date().isoformat()
        assert row['expiry_date'] is None
    assert page.request.get(base+'/api/inventory').json()['items'][0]['quantity']!=123

@pytest.mark.parametrize('mode', ['lg_kini_preview', 'lg_kini_v2'])
def test_external_meal_add_hides_when_switching_to_fridge(live, browser_page, mode):
    base, _ = live
    page = browser_page
    page.set_viewport_size({'width': 820, 'height': 1180})
    if mode == 'lg_kini_v2':
        page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    else:
        def preview_screen(route):
            response = route.fetch()
            route.fulfill(response=response, body=response.text().replace(
                'data-db-layout="legacy"', 'data-db-layout="lg_kini"'))
        page.route('**/mobile', preview_screen)
        page.route('**/fridge', preview_screen)

    account = '10000000-0000-4000-8000-000000000001'
    history = {'household_id': account, 'records': [
        {'record_id': '10000000-0000-4000-8000-000000000002', 'recipe_name': '돈가스', 'meal_type': 'external',
         'meal_date': '2026-12-07', 'items': [{'member_name': '아들', 'servings': None}]}], 'offset': 0, 'has_more': False}
    summary = {'household_id': account, 'start_date': '2026-12-01', 'end_date': '2026-12-07',
               'nutrition_totals': {}, 'members': []}
    replies = {
        'auth/login': {'access_token': 'synthetic-token', 'household_id': account, 'role': 'owner', 'expires_at': 4102444800},
        f'households/{account}': {'id': account, 'name': '합성 가구', 'members': [{'id': 'M000001', 'name': '아들'}]},
        'external-meals/catalog/nutrition': {'foods': [], 'nutrition_storage_available': True},
        'data/inventory': {'items': []},
        'meal-records': history,
        'reports/nutrition': {**summary, **({'history': history} if mode == 'lg_kini_v2' else {})},
    }

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == 'auth/login':
            replies['auth/session'] = replies['auth/login']
        route.fulfill(status=401 if path == 'auth/session' and path not in replies else 200, json=replies.get(path, {}))

    page.route('**/api/**', synthetic_api)
    page.goto(base + '/mobile#report')
    sign_in(page)
    add = page.get_by_role('button', name='외식 기록', exact=True)
    add.wait_for()
    if mode == 'lg_kini_v2':
        from base64 import b64decode
        from playwright.sync_api import expect
        page.route('**/api/external-meals/catalog/identify', lambda route: route.fulfill(
            status=503, json={'error': '사진 인식 연결이 준비되지 않았어요. 메뉴 이름을 직접 입력해 주세요.'}))
        add.click()
        page.get_by_role('button', name='카메라로 찍기').click()
        dialog = page.get_by_role('dialog')
        photo = dialog.get_by_label('음식 사진', exact=True)
        expect(photo).to_have_attribute('capture', 'environment')
        dialog.get_by_role('button', name='입력 방법 변경').click()
        with page.expect_file_chooser():
            dialog.get_by_role('button', name='갤러리에서 선택').click()
        expect(photo).to_have_attribute('accept', 'image/*')
        assert photo.get_attribute('capture') is None
        menu = dialog.get_by_label('메뉴 이름', exact=True)
        menu.fill('돈가스')
        pixel = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6F0AAAAASUVORK5CYII=')
        dialog.get_by_label('음식 사진', exact=True).set_input_files(
            {'name': 'photo.png', 'mimeType': 'image/png', 'buffer': pixel})
        dialog.get_by_role('button', name='사진으로 메뉴 찾기').click()
        expect(dialog.get_by_text('지금은 사진 인식을 사용할 수 없어요.', exact=False)).to_be_visible()
        expect(menu).to_have_value('돈가스')
        expect(menu).to_be_focused()
        page.route('**/api/external-meals/catalog/identify', lambda route: route.fulfill(
            status=429, json={'error': '외식 AI 호출 한도에 도달했어요.'}), times=1)
        dialog.get_by_role('button', name='사진으로 메뉴 찾기').click()
        expect(dialog.get_by_text('사진 인식 호출 한도에 도달했어요.', exact=False)).to_be_visible()
        expect(menu).to_have_value('돈가스')
        expect(menu).to_be_focused()
        expect(page.locator('#dialog-error')).to_be_hidden()
        dialog.get_by_label('식사 끼니', exact=True).select_option('lunch')
        dialog.get_by_role('checkbox', name='아들').check()
        dialog.get_by_role('spinbutton', name='아들 · 먹은 인분 (필수)', exact=True).fill('1')
        page.route('**/api/external-meals/catalog/records', lambda route: route.fulfill(
            status=400, json={'error': '테스트 저장 중단'}))
        with page.expect_request('**/api/external-meals/catalog/records') as saved:
            dialog.get_by_role('button', name='외식 기록 저장').click()
        assert saved.value.post_data_json['input_method'] == 'text'
        assert saved.value.post_data_json['menu_name'] == '돈가스'
        page.locator('body[aria-busy=false]').wait_for()
        # Retry the gallery photo with a successful identification and a liquid serving.
        food = {'food_id': 'milk', 'release_id': account, 'name': '우유', 'basis_unit': 'ml',
                'basis_amount': 100, 'nutrition': {'energy_kcal': 60}}
        replies['external-meals/catalog/nutrition'] = {
            'foods': [food], 'selected': food, 'nutrition_storage_available': True, 'suggested_amount': 225}
        page.route('**/api/external-meals/catalog/identify', lambda route: route.fulfill(json={'menu_name': '우유'}))
        with page.expect_request('**/api/external-meals/catalog/identify') as recognized:
            dialog.get_by_role('button', name='사진으로 메뉴 찾기').click()
        assert recognized.value.headers['content-type'] == 'image/jpeg'
        expect(menu).to_have_value('우유')
        dialog.get_by_text('1인분 약 225mL 기준', exact=True).wait_for()
        dialog.get_by_role('spinbutton', name='아들 · 먹은 인분 (필수)', exact=True).fill('0.5')
        dialog.get_by_text('약 67.8 kcal', exact=True).wait_for()
        with page.expect_request('**/api/external-meals/catalog/records') as saved:
            dialog.get_by_role('button', name='외식 기록 저장').click()
        record = saved.value.post_data_json
        assert record['input_method'] == 'photo' and record['menu_name'] == '우유'
        assert record['servings'] == [{'member_id': 'M000001', 'quantity': 0.5}]
        assert record['portions'] == [{'member_id': 'M000001', 'unit': 'ml', 'amount': 113, 'source': 'estimated'}]
        page.locator('body[aria-busy=false]').wait_for()
        page.keyboard.press('Escape')
    page.goto(base + '/fridge#report')
    add.wait_for(state='hidden')
    assert page.url.endswith('/fridge#report')

    page.get_by_role('button', name='돈가스', exact=False).click()
    page.get_by_role('dialog').get_by_role('heading', name='돈가스', exact=True).wait_for()
    page.get_by_role('dialog').get_by_role('button', name='닫기', exact=True).click()
    page.go_back()
    add.wait_for()
    page.go_forward()
    add.wait_for(state='hidden')


def test_operating_inventory_uses_saved_units_for_add_edit_and_display(live, browser_page):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    stock = [
        {'id': f'10000000-0000-4000-8000-00000000000{index}', 'name': name, 'unit': unit,
         'quantity': quantity, 'quantity_g': grams, 'received_at': '2026-12-06'}
        for index, (name, quantity, unit, grams) in enumerate([
            ('달걀', 4, '개', 240), ('우유', 500, 'ml', None), ('당근', 500, 'g', 500),
            ('물', .75, 'L', None), ('두부', 2 / 3, '팩', 200), ('베이컨', .03, '개', 3),
        ], 2)
    ]
    replies = {
        'auth/login': {'access_token': 'synthetic-token', 'household_id': account, 'role': 'owner', 'expires_at': 4102444800},
        f'households/{account}': {'id': account, 'name': '합성 가구', 'members': []},
        'inventory/normalize': {'ingredient': {'ingredient_id': 'ingredient:tofu'}, 'conversion': {'quantity_g': None}},
    }
    additions, edits, confirmations = [], [], []

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == 'data/inventory':
            route.fulfill(json={'items': stock})
        elif path.endswith('/capacity'):
            confirmations.append(route.request.post_data_json)
            route.fulfill(json={'status': 'saved'})
        elif path == 'data/inventory/stock-in':
            body = route.request.post_data_json
            additions.append(body)
            stock.append({'id': '10000000-0000-4000-8000-000000000008', 'name': '두부',
                          'quantity': body['quantity'], 'unit': body['unit'],
                          'quantity_g': body['quantity'] * body['package_capacity']['amount']})
            route.fulfill(json={'status': 'applied', 'inventory_item_id': stock[-1]['id']})
        elif route.request.method == 'PATCH':
            body = route.request.post_data_json
            edits.append(body)
            item = next(item for item in stock if path.endswith('/' + item['id']))
            item.update(quantity=body['quantity'], unit=body['unit'], quantity_g=None)
            route.fulfill(json={'status': 'saved', 'inventory_item_id': item['id']})
        else:
            route.fulfill(status=401 if path == 'auth/session' else 200, json=replies.get(path, {}))

    page.route('**/api/**', synthetic_api)
    page.goto(base + '/fridge#inventory')
    sign_in(page)
    page.get_by_role('button', name='상세보기', exact=True).click()
    table = page.get_by_role('table', name='보유 식재료 목록')
    for amount in ('4개 (240g)', '500ml', '500g', '0.8L', '0.7팩 (200g)'):
        expect(table.locator('td[data-label="수량"]', has_text=amount)).to_have_text(amount)
    search = page.get_by_role('searchbox', name='식재료 검색')
    search.fill('베이컨')
    expect(table.locator('td[data-label="수량"]')).to_have_text('0.1개 미만 (3g)')
    search.fill('')

    dialog = page.get_by_role('dialog')
    page.get_by_role('button', name='두부 수정', exact=True).click()
    expect(dialog.get_by_label('수량', exact=True)).to_have_value('0.7')
    dialog.get_by_label('1팩당 중량 (g, 선택)').fill('320')
    dialog.get_by_role('button', name='변경 저장').click()
    expect(dialog).not_to_be_visible()
    assert not edits and confirmations[0]['package_capacity']['amount'] == 320
    page.get_by_role('button', name='물 수정', exact=True).click()
    expect(dialog.get_by_label('수량', exact=True)).to_have_value('0.75')
    dialog.get_by_role('button', name='취소', exact=True).click()
    page.get_by_role('button', name='당근 수정', exact=True).click()
    assert dialog.locator('.scenario-field > span').all_text_contents() == ['식재료명', '보관일', '단위', '수량']
    expect(dialog.get_by_label('단위', exact=True)).to_have_value('g')
    dialog.get_by_label('수량', exact=True).fill('2.555')
    dialog.get_by_label('단위', exact=True).select_option('개')
    dialog.get_by_role('button', name='변경 저장').click()
    expect(table.locator('td[data-label="수량"]', has_text='2.6개')).to_have_text('2.6개 (중량 미확인)')
    assert len(edits) == 1 and (edits[0]['quantity'], edits[0]['unit']) == (2.555, '개')
    assert edits[0]['client_event_id']

    page.get_by_role('button', name='+ 식재료 추가', exact=True).click()
    dialog.get_by_label('등록할 정확한 재료명').fill('두부')
    dialog.get_by_label('수량', exact=True).fill('2')
    dialog.get_by_label('단위', exact=True).select_option('모')
    dialog.get_by_label('1모당 중량 (g, 선택)').fill('360')
    dialog.get_by_role('checkbox', name='재료명·수량·단위를 확인했습니다').check()
    dialog.get_by_role('button', name='입고 확정').click()
    search.fill('두부')
    expect(table.locator('td[data-label="수량"]', has_text='2모')).to_have_text('2모 (720g)')
    assert additions[0]['package_capacity']['amount'] == 360
    assert len(additions) == 1 and (additions[0]['quantity'], additions[0]['unit']) == (2, '모')
    assert 'quantity_g' not in additions[0]


@pytest.mark.parametrize('device', ['fridge', 'mobile'])
def test_inventory_vision_photos_keep_catalog_fallback(live, browser_page, device):
    from playwright.sync_api import expect
    base, _ = live
    page = browser_page
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    catalog = '/static/images/ingredients/apple.webp'
    prefix = 'https://synthetic.supabase.co/storage/v1/object/sign/fridge-photos/F000001/c1/'
    photos = {'I000001':prefix+'obj_1.jpg?token=test', 'I000002':prefix+'obj_2.jpg?token=test'}
    items = [dict(id=f'I{n:06}', ingredient_id='apple', name='사과', quantity=n, unit='개',
                  quantity_g=n * (100+n), received_at='2026-12-06', image_url=catalog) for n in range(1,4)]
    items[1]['received_at'] = '2026-12-05T15:00:00Z'
    items[2]['received_at'] = '2026-12-06T14:59:59Z'
    items += [
        {**items[0], 'id':'I000004', 'received_at':'2026-12-06T15:00:00Z'},
        {**items[0], 'id':'I000005', 'unit':'g'},
        {**items[0], 'id':'I000006', 'received_at':None},
        {**items[0], 'id':'I000007', 'received_at':None},
    ]
    responses = {
        'auth/login': {'access_token':'synthetic','household_id':account,'role':'owner','expires_at':4102444800},
        f'households/{account}': {'id':account,'name':'합성 가구','members':[]},
        'data/inventory': {'items':items},
        'fridges/inventory-photos': {'photos':photos},
    }
    def handle(route):
        path = route.request.url.split('/api/',1)[1].split('?',1)[0]
        route.fulfill(status=401 if path=='auth/session' else 200,json=responses.get(path,{}))
    page.route('**/api/**',handle)
    page.route(photos['I000001'], lambda route: route.fulfill(path='app/static/images/ingredients/banana.webp'))
    page.route(photos['I000002'], lambda route: route.fulfill(status=404))
    page.goto(f'{base}/{device}#inventory')
    sign_in(page)
    cards = page.locator('.inventory-card-grid .inventory-card')
    expect(page.locator('#inventory-results .pagination .data-note')).to_contain_text('/ 5개')
    expect(cards.first.locator('.inventory-card-amount')).to_have_text('6개 (614g)')
    expect(cards.first.locator('img')).to_have_attribute('src',photos['I000001'])
    with page.expect_response(lambda r: r.url == photos['I000002']) as failed:
        cards.first.click()
    assert failed.value.status == 404
    grouped = page.get_by_role('dialog', name='사과', exact=True)
    expect(grouped.get_by_text('6개 (614g)',exact=True)).to_be_visible()
    expect(grouped.locator('.inventory-lot-info strong')).to_have_text(['1개 (101g)','2개 (204g)','3개 (309g)'])
    expect(grouped.get_by_role('checkbox')).to_have_count(3)
    assert grouped.evaluate('el => el.scrollWidth <= el.clientWidth')
    images = grouped.locator('.inventory-lots .inventory-item-photo')
    expect(images).to_have_count(3)
    expect(images.first).to_have_attribute('src',photos['I000001'])
    for i in (1,2):
        expect(images.nth(i)).to_have_attribute('src',catalog)
    assert images.first.evaluate('el => el.naturalWidth > 0')
    grouped.locator('.inventory-lots li').nth(1).get_by_role('button',name='사과 수정').click()
    expect(page.get_by_role('dialog').get_by_label('수량', exact=True)).to_have_value('2')


@pytest.mark.parametrize('device', ['fridge', 'mobile'])
def test_operating_inventory_card_and_table_show_lot_details(live, browser_page, device):
    from playwright.sync_api import expect
    base, _ = live
    page = browser_page
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    item = {'id':'10000000-0000-4000-8000-000000000002','ingredient_id':'ingredient:bean',
            'name':'콩','category':'두류','quantity':3,'unit':'개','quantity_g':None,'received_at':'2026-12-06'}
    another_lot = {**item, 'id':'10000000-0000-4000-8000-000000000003', 'quantity':9, 'received_at':'2026-12-09'}
    custom = {**item, 'id':'10000000-0000-4000-8000-000000000004', 'quantity':2, 'name':'선물, 생것',
              'ingredient_id':None, 'category':None, 'has_nutrition':False}
    no_facts = {**item, 'id':'10000000-0000-4000-8000-000000000005', 'quantity':4, 'name':'수제 간식',
                'ingredient_id':'ingredient:snack', 'has_nutrition':False}
    storage_updates = []
    pending_saves = []
    inventory_reads = []
    edits = []

    def synthetic_api(route):
        path = route.request.url.split('/api/',1)[1].split('?',1)[0]
        if path == 'auth/login':
            route.fulfill(json={'access_token':'synthetic-token','household_id':account,'role':'owner','expires_at':4102444800})
        elif path == f'households/{account}':
            route.fulfill(json={'id':account,'name':'합성 가구','members':[]})
        elif path == 'data/inventory':
            inventory_reads.append(path)
            route.fulfill(json={'items':[item, another_lot, custom, no_facts]})
        elif path == f"data/inventory/items/{item['id']}" and route.request.method == 'PATCH':
            edits.append(route.request.post_data_json)
            item.update(name=edits[-1]['name'], ingredient_id=None, has_nutrition=False, category=None)
            route.fulfill(json={'status':'saved', 'inventory_item_id':item['id']})
        elif path == f"data/inventory/items/{item['id']}/storage-class" and route.request.method == 'PUT':
            storage_updates.append(route.request.post_data_json)
            if len(storage_updates) == 1:
                route.fulfill(status=503, json={'error':'장기보관 설정을 저장하지 못했어요.'})
            else:
                pending_saves.append(route)
        elif path == 'nutrition':
            route.fulfill(json={'food_name':'콩','energy_kcal':112,'source':'테스트 영양 응답','serving_size':'100g'})
        else:
            route.fulfill(status=401 if path=='auth/session' else 200,json={})
    page.route('**/api/**',synthetic_api)
    page.goto(f'{base}/{device}#inventory')
    sign_in(page)

    for lot in (custom, no_facts):
        page.locator('.inventory-card-grid').get_by_role('button', name=lot['name']).click()
        popup = page.get_by_role('dialog', name=lot['name'], exact=True)
        expect(popup).to_be_visible()
        expect(popup.get_by_role('button', name='영양 조회')).to_have_count(0)
        expect(popup.get_by_role('button', name='삭제')).to_be_visible()
        page.locator('#dialog-close').click()
    card = page.locator('.inventory-card-grid').get_by_role('button', name='콩').first
    storage_badge = card.locator('.badge').inner_text()
    card.press('Enter')
    detail = page.get_by_role('dialog', name='콩', exact=True)
    for value in ('두류', '3개 (중량 미확인)', '2026-12-06'):
        expect(detail.get_by_text(value, exact=True)).to_be_visible()
    expect(detail.locator('.inventory-popup-storage .badge')).to_have_text(storage_badge)
    storage = detail.get_by_role('checkbox', name='장기보관 식재료', exact=True)
    expect(storage).not_to_be_checked()
    reads_before = len(inventory_reads)
    storage.click()
    expect(detail.get_by_text('장기보관 설정을 저장하지 못했어요.')).to_be_visible()
    expect(storage).not_to_be_checked()
    with page.expect_request('**/storage-class'):
        storage.click()
    expect(detail.get_by_text('장기보관 설정을 저장하지 못했어요.')).to_have_count(0)
    expect(storage).to_be_checked()
    expect(storage).to_be_disabled()
    expect(detail.get_by_role('button', name='콩 수정', exact=True)).to_be_enabled()
    page.locator('#dialog-close').click()
    card.click()
    expect(storage).to_be_checked()
    expect(storage).to_be_disabled()
    assert storage_updates == [{'storage_class':'long_term'}] * 2
    item['storage_class_override'] = 'long_term'
    pending_saves.pop().fulfill(json={'status':'saved', 'storage_class':'long_term'})
    expect(storage).to_be_enabled()
    expect(storage).to_be_checked()
    assert len(inventory_reads) == reads_before

    detail.get_by_role('button', name='콩 수정', exact=True).click()
    edit = page.get_by_role('dialog', name='식재료 수정', exact=True)
    expect(edit.get_by_label('수량', exact=True)).to_have_value('3')
    expect(edit.get_by_label('식재료명', exact=True)).to_be_editable()
    expect(edit.get_by_label('보관일', exact=True)).not_to_be_editable()
    page.locator('#dialog-close').click()
    card.click()
    detail.get_by_role('button', name='콩 삭제', exact=True).click()
    delete = page.get_by_role('dialog', name='식재료 삭제 확인', exact=True)
    expect(delete.get_by_role('button', name='재고에서 삭제', exact=True)).to_be_visible()
    delete.get_by_role('button', name='취소', exact=True).click()
    card.click()
    detail.get_by_role('button', name='영양 조회', exact=True).click()
    nutrition = page.get_by_role('dialog', name='영양 조회', exact=True)
    expect(nutrition.get_by_text('기준량: 100g', exact=True)).to_be_visible()
    page.locator('#dialog-close').click()

    page.get_by_role('button',name='상세보기',exact=True).click()
    table = page.get_by_role('table', name='보유 식재료 목록')
    row = table.get_by_role('row').filter(has_text='3개')
    expect(row.locator('td[data-label="관리"]').get_by_role('button')).to_have_text(['수정', '삭제', '영양 조회'])
    expect(row.get_by_role('checkbox', name='장기보관 식재료', exact=True)).to_be_checked()
    other = table.get_by_role('row').filter(has_text='9개').get_by_role('checkbox')
    expect(other).not_to_be_checked()
    checkbox = row.get_by_role('checkbox')
    with page.expect_request('**/storage-class'):
        checkbox.uncheck()
    expect(checkbox).to_be_disabled()
    expect(other).to_be_enabled()
    expect(page.get_by_role('searchbox')).to_be_enabled()
    assert storage_updates[-1] == {'storage_class':'regular'}
    item['storage_class_override'] = 'regular'
    pending_saves.pop().fulfill(json={'status':'saved', 'storage_class':'regular'})
    expect(checkbox).to_be_enabled()
    expect(checkbox).not_to_be_checked()
    assert len(inventory_reads) == reads_before
    for lot in (custom, no_facts):
        row = table.get_by_role('row').filter(has_text=lot['name'])
        expect(row.locator('td[data-label="관리"]').get_by_role('button')).to_have_text(['수정', '삭제'])
    table.get_by_role('row').filter(has_text='3개').get_by_role('button', name='콩 수정').click()
    name = edit.get_by_label('식재료명', exact=True)
    name.fill('   ')
    edit.get_by_role('button', name='변경 저장').click()
    expect(edit.locator('#dialog-error')).to_be_visible()
    assert not edits
    name.fill('  우리집 콩  ')
    edit.get_by_role('button', name='변경 저장').click()
    renamed = table.get_by_role('row').filter(has_text='우리집 콩')
    expect(renamed).to_contain_text('3개')
    expect(renamed.get_by_role('button', name='영양 조회')).to_have_count(0)
    expect(table.get_by_role('row').filter(has_text='9개').get_by_role('button', name='콩 수정', exact=True)).to_be_enabled()
    assert len(edits) == 1 and edits[0]['client_event_id']
    assert edits[0]['quantity'] == 3 and edits[0]['name'] == '우리집 콩' and 'unit' not in edits[0]


@pytest.mark.parametrize('device,flags', [
    ('mobile', {}),
    ('fridge', {'needs_name': {'moved': False, 'string': 'true', 'number': 1}, 'new_unknown_count': 0}),
])
def test_unknown_fridge_manual_review_without_name_prompt(live, browser_page, device, flags):
    from playwright.sync_api import expect
    base, _ = live
    page = browser_page
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    crop = page.evaluate("document.createElement('canvas').toDataURL('image/jpeg')")
    responses = {
        'auth/login': {'access_token':'synthetic', 'household_id':account, 'role':'owner', 'expires_at':4102444800},
        f'households/{account}': {'id':account, 'name':'합성 가구', 'members':[]},
        'data/inventory': {'items':[]},
        'fridges/unknown-objects': {'objects':['moved','string','number'], 'shared':True, **flags},
    }
    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1]
        if path.startswith('fridges/unknown-objects?photo='):
            route.fulfill(json={'url':crop})
        else:
            route.fulfill(status=401 if path == 'auth/session' else 200, json=responses.get(path, {}))
    page.route('**/api/**', synthetic_api)
    page.goto(f'{base}/{device}#inventory')
    sign_in(page)
    card = page.locator('#fridge-review')
    popup = page.get_by_role('dialog', name='사진 속 물건을 확인해 주세요')
    expect(card.get_by_role('img')).to_have_count(3)
    expect(popup).to_be_hidden()
    card.get_by_role('button', name='등록', exact=True).first.click()
    expect(popup.get_by_label('물건 이름', exact=True)).to_be_visible()


@pytest.mark.parametrize('device', ['mobile', 'fridge'])
def test_unknown_fridge_popup_delays_and_registers_each_object(live, browser_page, device):
    from base64 import b64decode
    from playwright.sync_api import expect
    base, _ = live
    page = browser_page
    page.set_viewport_size({'width':390 if device == 'mobile' else 1024, 'height':820})
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    image_url = 'https://storage.example.test/crop.jpg?token=synthetic'
    inline_crop = page.evaluate("document.createElement('canvas').toDataURL('image/jpeg')")
    responses = {
        'auth/login': {'access_token':'synthetic', 'household_id':account, 'role':'owner', 'expires_at':4102444800},
        f'households/{account}': {'id':account, 'name':'합성 가구', 'members':[]},
        'data/inventory': {'items':[]},
    }
    objects, writes, deferred = ['crop3', 'crop1', 'crop2', 'crop4'], [], ['crop4']
    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1]
        if path == 'fridges/unknown-objects' and route.request.method == 'POST':
            writes.append(route.request.post_data_json)
            if writes[-1].get('action') == 'defer':
                deferred.append(writes[-1]['object_id'])
            else:
                objects.remove(writes[-1]['object_id'])
            route.fulfill(json={'status':'applied'})
        elif path == 'fridges/unknown-objects':
            needs_name = {key: key in ('crop1', 'crop2') and key not in deferred for key in objects}
            route.fulfill(json={'objects':objects,'deferred':deferred,'shared':True,
                                'needs_name':needs_name, 'new_unknown_count':sum(needs_name.values()),
                                'captured_at':{key:'2026-12-15T08:00:00Z' for key in objects}})
        elif path.startswith('fridges/unknown-objects?photo='):
            route.fulfill(json={'url':inline_crop if path.endswith('crop1') else image_url})
        else:
            route.fulfill(status=401 if path == 'auth/session' else 200, json=responses.get(path, {}))
    pixel = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6F0AAAAASUVORK5CYII=')
    page.route('**/api/**', synthetic_api)
    page.route(image_url, lambda route: route.fulfill(body=pixel, content_type='image/png'))
    page.goto(f'{base}/{device}#inventory')
    sign_in(page)
    popup = page.get_by_role('dialog', name='사진 속 물건을 확인해 주세요')
    expect(popup).not_to_contain_text('식재료')
    expect(popup.get_by_role('button',name='등록하지 않기',exact=True)).to_be_visible()
    expect(popup.get_by_role('img')).to_be_visible()
    assert popup.evaluate('(el) => el.scrollWidth <= el.clientWidth')
    popup.get_by_role('button', name='나중에').click()
    expect(popup).to_be_hidden()
    assert writes == [{'object_id':'crop1','action':'defer'}]
    card = page.locator('#fridge-review')
    notice = page.locator('[data-view="inventory"] > .inline-success:first-child')
    expect(notice).to_have_text('확인 대기 목록에 저장했어요.')
    expect(card.get_by_role('img')).to_have_count(3)
    assert card.evaluate('(el) => el.scrollWidth <= el.clientWidth')
    pager = card.get_by_role('navigation', name='확인 대기 페이지')
    pager.get_by_role('button', name='다음').click()
    expect(card.get_by_role('img')).to_have_count(1)
    expect(pager.get_by_text('2 / 2')).to_be_visible()
    pager.get_by_role('button', name='이전').click()
    expect(card.get_by_role('img')).to_have_count(3)
    card.get_by_role('button',name='삭제',exact=True).first.click()
    page.get_by_role('button',name='목록에서 삭제',exact=True).click()
    expect(notice).to_have_text('확인 대기 목록에서 제외했어요.')
    expect(pager).to_have_count(0)
    for label, quantity, unit in [('양파','2','개'),('콩','0.75','kg')]:
        if label == '콩':
            card.get_by_role('button',name='등록',exact=True).first.click()
        expect(popup.get_by_role('img')).to_be_visible()
        expect(popup.get_by_role('img')).to_have_js_property('naturalWidth', 300 if label == '콩' else 1)
        popup.get_by_label('물건 이름',exact=True).fill(label)
        popup.get_by_label('수량', exact=True).fill(quantity)
        popup.get_by_label('단위',exact=True).select_option(unit)
        popup.get_by_role('button',name='등록하기',exact=True).click()
        expect(notice).to_have_text(f'{label} {quantity}{unit} 입고 완료')
        expect(notice).to_be_visible()
    expect(popup).to_be_hidden()
    expect(card.get_by_role('img')).to_have_count(1)
    card.get_by_role('button',name='삭제',exact=True).click()
    page.get_by_role('button',name='목록에서 삭제',exact=True).click()
    expect(page.locator('#fridge-review')).to_be_hidden()
    assert writes[1:] == [{'object_id':'crop3','action':'dismiss'},
                          {'object_id':'crop2','name':'양파','quantity':2,'unit':'개'},
                          {'object_id':'crop1','name':'콩','quantity':0.75,'unit':'kg'},
                          {'object_id':'crop4','action':'dismiss'}]


def test_inventory_fridge_photo_popup_displays_latest_image_and_empty_state(live, browser_page):
    from base64 import b64decode
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    image_url = 'https://storage.example.test/storage/v1/object/sign/captures/after.jpg?token=synthetic'
    responses = {
        'auth/login': {'access_token': 'synthetic-token', 'household_id': account,
                       'role': 'owner', 'expires_at': 4102444800},
        f'households/{account}': {'id': account, 'name': '합성 가구', 'members': []},
        'data/inventory': {'items': []},
        'fridges/latest-photos': {'photos': [{'url': image_url, 'captured_at': '2026-12-10T09:00:00Z'}]},
    }

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        route.fulfill(status=401 if path == 'auth/session' else 200, json=responses.get(path, {}))

    pixel = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6F0AAAAASUVORK5CYII=')
    page.route('**/api/**', synthetic_api)
    page.route(image_url, lambda route: route.fulfill(body=pixel, content_type='image/png'))
    page.goto(f'{base}/mobile#inventory')
    sign_in(page)
    inventory_actions = page.locator('[data-view="inventory"] .heading-row .button-row')
    expect(inventory_actions.get_by_role('button')).to_have_text(['냉장고 보기', '+ 식재료 추가'])
    popup = page.get_by_role('dialog', name='냉장고 보기', exact=True)
    show = inventory_actions.get_by_role('button', name='냉장고 보기', exact=True)
    show.click()
    expect(popup.get_by_role('img', name='문이 닫힌 후 촬영된 냉장고 내부')).to_be_visible()
    expect(popup.locator('time')).to_have_attribute('datetime', '2026-12-10T09:00:00Z')
    page.get_by_role('button', name='닫기', exact=True).click()

    responses['fridges/latest-photos'] = {'photos': []}
    show.click()
    expect(popup.get_by_text('아직 촬영된 사진이 없어요. 냉장고 문을 닫은 뒤 다시 확인해 주세요.', exact=True)).to_be_visible()


def test_operating_inventory_delete_confirms_and_removes_only_selected_lot(live, browser_page):
    base, _ = live
    page = browser_page
    page.add_init_script("window.KINI_DB_CONTRACT='lg_kini_v2'")
    account = '10000000-0000-4000-8000-000000000001'
    targets = ['10000000-0000-4000-8000-000000000002', '10000000-0000-4000-8000-000000000003']
    stock = [{'id': item_id, 'name': '양배추', 'unit': 'g', 'category': '채소류',
              'quantity': quantity, 'quantity_g': quantity, 'received_at': '2026-12-06'}
             for item_id, quantity in zip(targets, (120, 40))]
    delete_calls = []
    replies = {
        'auth/login': {'access_token': 'synthetic-token', 'household_id': account, 'role': 'owner', 'expires_at': 4102444800},
        f'households/{account}': {'id': account, 'name': '합성 가구', 'members': []},
    }

    def synthetic_api(route):
        path = route.request.url.split('/api/', 1)[1].split('?', 1)[0]
        if route.request.method == 'DELETE':
            delete_calls.append(path)
            if len(delete_calls) == 1:
                route.fulfill(status=503, json={'error': '삭제 요청을 처리하지 못했어요.'})
                return
            stock[:] = [item for item in stock if item['id'] != targets[0]]
            route.fulfill(json={'status': 'removed', 'inventory_item_id': targets[0]})
        elif path == 'data/inventory':
            route.fulfill(json={'items': stock})
        else:
            route.fulfill(status=401 if path == 'auth/session' else 200, json=replies.get(path, {}))

    page.route('**/api/**', synthetic_api)
    page.goto(base + '/fridge#inventory')
    sign_in(page)
    page.get_by_role('button', name='상세보기', exact=True).click()
    row = page.get_by_role('row').filter(has_text='160g')
    manage = row.get_by_role('button', name='입고별 관리', exact=True)
    remove = page.locator('.inventory-lots li').filter(has_text='120g').get_by_role('button', name='양배추 삭제', exact=True)
    dialog = page.get_by_role('dialog', name='식재료 삭제 확인')
    confirm = dialog.get_by_role('button', name='재고에서 삭제', exact=True)

    manage.click()
    remove.click()
    dialog.get_by_role('button', name='취소', exact=True).click()
    assert not delete_calls
    manage.click()
    remove.click()
    confirm.click()
    dialog.get_by_text('삭제 요청을 처리하지 못했어요.').wait_for()
    assert row.count() == 1
    confirm.click()
    row.wait_for(state='hidden')
    assert delete_calls == [f'data/inventory/items/{targets[0]}'] * 2
    assert page.get_by_role('row').filter(has_text='40g').is_visible()
    page.get_by_text('양배추 재고를 삭제했어요.').wait_for()


@pytest.mark.parametrize('device', ['fridge','mobile'])
def test_explicit_surfaces_keep_mode_across_resize_refresh_and_switch(live,browser_page,device):
    base,_=live;page=browser_page
    page.set_viewport_size({'width':1280,'height':960})
    page.goto(base+'/'+device)
    sign_in(page)
    home_entry = page.locator('.home-recommendation-link')
    home_entry.wait_for()
    assert page.locator('#app-shell').get_attribute('data-device')==device
    assert page.locator('[data-view=home] .ai-answer:visible').count() == 0
    page.wait_for_function('''count => {
      const grid = document.querySelector('.home-summary');
      return grid && getComputedStyle(grid).gridTemplateColumns.match(/[0-9.]+px/g)?.length === count;
    }''', arg=1 if device == 'mobile' else 2)
    nav = page.get_by_role('navigation', name='주요 메뉴')
    assert nav.evaluate('(n)=>getComputedStyle(n).position') == ('fixed' if device == 'mobile' else 'sticky')
    header = page.get_by_role('banner')
    shell = page.locator('#app-shell')
    layout = page.locator('.app-layout')
    for width,height in [(320,780),(390,844),(744,1133),(820,1180),(1032,1376),(1180,820),(1280,960)]:
        page.set_viewport_size({'width':width,'height':height})
        assert shell.get_attribute('data-device')==device
        header_box = header.bounding_box()
        available = shell.bounding_box()['width']
        assert header_box['width'] == pytest.approx(min(available, 600) if device == 'mobile' else available)
        assert header_box['x'] == pytest.approx(layout.bounding_box()['x'])
        assert header_box['width'] == pytest.approx(layout.bounding_box()['width'])
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        if device == 'fridge' and 700 <= width <= 1100 and height >= width:
            assert nav.evaluate('(n)=>getComputedStyle(n).position') == 'fixed'
            assert nav.bounding_box()['y'] + nav.bounding_box()['height'] == pytest.approx(height - 12)
            assert page.locator('.home-summary').evaluate('(n)=>getComputedStyle(n).gridTemplateColumns.split(" ").length') == 1
            page.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
            assert header.bounding_box()['y'] == pytest.approx(0)
            last_card = page.locator('[data-view=home] > :last-child')
            assert last_card.bounding_box()['y'] + last_card.bounding_box()['height'] <= nav.bounding_box()['y']
            page.evaluate('window.scrollTo(0, 0)')
        elif device == 'fridge' and width > 760:
            assert nav.evaluate('(n)=>getComputedStyle(n).position') == 'sticky'
    Path('output/ui').mkdir(parents=True,exist_ok=True)
    page.screenshot(path=f'output/ui/separate-{device}-desktop.png',full_page=True)
    page.set_viewport_size({'width':390,'height':844})
    if device == 'mobile':
        page.set_viewport_size({'width':390,'height':680})
        before = nav.bounding_box()
        assert 0 < 680 - (before['y'] + before['height']) <= 24
        page.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
        assert page.evaluate('window.scrollY') > 0
        assert header.bounding_box()['y'] == pytest.approx(0)
        assert nav.bounding_box()['y'] == pytest.approx(before['y'])
        last_card = page.locator('[data-view=home] > :last-child')
        assert last_card.bounding_box()['y'] + last_card.bounding_box()['height'] <= before['y']
        page.evaluate('window.scrollTo(0, 0)')
        page.set_viewport_size({'width':390,'height':844})
    page.screenshot(path=f'output/ui/separate-{device}-narrow.png',full_page=True)
    page.reload()
    home_entry.wait_for()
    assert page.locator('#app-shell').get_attribute('data-device')==device
    # Each surface has its own direct URL and shares the signed-in session.
    home_entry.click()
    page.locator('[data-view=recommend] .member').first.click()
    selected=page.locator('[data-view=recommend] .member[aria-pressed=true]').count()
    assert selected == 1
    other='mobile' if device=='fridge' else 'fridge'
    page.set_viewport_size({'width':1280,'height':960})
    assert not page.locator('#device-switcher').is_visible()
    page.goto(f'{base}/{other}#recommend')
    page.locator('[data-view=recommend] .member').first.wait_for()
    assert page.locator('#app-shell').get_attribute('data-device')==other
    assert page.url.endswith(f'/{other}#recommend')
    assert header.bounding_box()['width'] == pytest.approx(600 if other == 'mobile' else shell.bounding_box()['width'])
    assert header.bounding_box()['x'] == pytest.approx(layout.bounding_box()['x'])
    assert not page.locator('#device-switcher').is_visible()
    page.go_back()
    page.locator(f'#app-shell[data-device={device}]').wait_for()
    assert page.url.endswith(f'/{device}#recommend')
    page.go_forward()
    page.locator(f'#app-shell[data-device={other}]').wait_for()
    assert page.url.endswith(f'/{other}#recommend')
    page.locator('#household-settings').click()
    logout = page.get_by_role('button', name='로그아웃', exact=True)
    if not logout.is_visible():
        page.get_by_text('가구 계정 및 데이터 출처', exact=True).click()
    logout.click()
    page.get_by_role('heading', name='로컬 가구 로그인', exact=True).wait_for()
    page.reload()
    page.get_by_role('heading', name='로컬 가구 로그인', exact=True).wait_for()



@pytest.mark.parametrize('width,height', [(1280, 800), (1024, 768), (820, 1180), (390, 844)])
def test_tablet_screens_fit_and_pending_actions_are_explicit(live, browser_page, width, height):
    from playwright.sync_api import expect

    base, _ = live
    page = browser_page
    output = Path('output/ui')
    output.mkdir(parents=True, exist_ok=True)
    from app.services.recommendation_repository import open_db

    today = datetime.now(timezone(timedelta(hours=9))).date()
    with open_db() as db:
        db.execute('UPDATE inventory_items SET expiry_date=NULL,received_at=NULL WHERE household_id=1')
        ids = db.execute('SELECT id FROM inventory_items WHERE household_id=1 AND quantity_g>0 ORDER BY id LIMIT 2').fetchall()
        db.executemany('UPDATE inventory_items SET received_at=?,expiry_date=? WHERE id=?', [
            (today.isoformat(), (today + timedelta(days=2)).isoformat(), ids[0]['id']),
            ((today - timedelta(days=7)).isoformat(), (today - timedelta(days=1)).isoformat(), ids[1]['id']),
        ])

    page.set_viewport_size({'width': width, 'height': height})
    page.goto(base + '/fridge')
    sign_in(page)
    storage_list = page.locator('[data-view=home] .storage-list')
    expect(storage_list.locator('.badge')).to_have_text(['보관 7일', '오늘 보관'])
    assert not page.get_by_text('소비기한', exact=False).is_visible()
    assert not page.get_by_text('KINI가 궁금해요', exact=True).is_visible()
    expect(page.locator('.home-recommendation-link')).to_be_enabled()
    nav = page.get_by_role('navigation', name='주요 메뉴')
    portrait_tablet = 700 <= width <= 1100 and height >= width
    assert nav.get_by_role('button').count() == 5
    expect(nav.get_by_role('button', name='음성 서비스', exact=True)).to_be_enabled()
    assert nav.evaluate('(nav) => getComputedStyle(nav).position') == ('fixed' if portrait_tablet else 'sticky' if width > 760 else 'relative')
    for screen in ['home', 'inventory', 'profile', 'report', 'recommend']:
        page.locator(f'button[data-view-link={screen}]').click()
        page.locator('body[aria-busy=false]').wait_for()
        if screen == 'report':
            expect(page.get_by_role('heading', name='우리 가족 영양 밸런스', exact=True)).to_be_visible()
        assert page.locator('[data-root-view]:visible').count() == 1
        assert page.locator('button[aria-current=page]').get_attribute('data-view-link') == screen
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert nav.get_by_role('button').evaluate_all(
            '(buttons) => buttons.every(button => button.getBoundingClientRect().height >= 44)'
        )
        page.screenshot(path=output / f'tablet-{width}-{screen}.png', full_page=not portrait_tablet, animations='disabled')
        if screen == 'home':
            assert page.get_by_role('heading', name='최근 식사 기록', exact=True).is_visible()
            assert page.get_by_role('heading', name='KINI 맞춤 구매 제안', exact=True).is_visible()
        elif screen == 'inventory':
            view_switch = page.get_by_role('group', name='식재료 보기 방식')
            assert view_switch.get_by_role('button').all_text_contents() == ['간단히 보기', '상세보기']
            assert page.get_by_role('button', name='간단히 보기', exact=True).get_attribute('aria-pressed') == 'true'
            assert page.locator('.inventory-card-grid').evaluate(
                '(grid) => new Set(Array.from(grid.children, item => item.getBoundingClientRect().top)).size <= 2'
            )
            summary = page.locator('.inventory-category > summary')
            categories = page.get_by_role('group', name='식재료 분류')
            results = page.locator('.inventory-list')
            collapsed_top = results.evaluate('(list) => list.offsetTop')
            assert summary.inner_text() == '전체'
            assert not categories.is_visible()
            summary.press('Enter')
            assert categories.is_visible()
            assert results.evaluate('(list) => list.offsetTop') > collapsed_top

            page.get_by_role('button', name='상세보기', exact=True).click()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            categories.get_by_role('button', name='채소', exact=True).click()
            assert summary.inner_text() == '채소'
            summary.click()
            assert not categories.is_visible()
            assert page.locator('.inventory-table tbody td[data-label="분류"]').all_text_contents() == ['채소'] * 3
            summary.click()
            categories.get_by_role('button', name='전체', exact=True).click()
            summary.click()
            storage_order = page.get_by_role('combobox', name='보관일 정렬')
            rows = page.locator('.inventory-table tbody tr')
            storage_order.select_option('oldest')
            assert rows.first.locator('time').get_attribute('datetime') == (today - timedelta(days=7)).isoformat()
            assert rows.nth(1).get_by_text('오늘 보관', exact=True).is_visible()
            assert rows.nth(2).get_by_text('보관일 미확인', exact=True).is_visible()
            storage_order.select_option('default')
            edit = page.locator('.inventory-table button', has_text='수정').first
            edit.click()
            assert page.get_by_role('dialog').get_by_label('식재료명').evaluate('(input) => input.readOnly')
            assert page.get_by_role('dialog').get_by_label('보관일', exact=True).input_value() == today.isoformat()
            assert page.get_by_role('button', name='변경 저장', exact=True).is_disabled()
            page.keyboard.press('Escape')
            assert edit.evaluate('(button) => button === document.activeElement')
            page.locator('.inventory-table button', has_text='삭제').first.click()
            assert page.get_by_role('dialog').get_by_role('button', name='재고에서 삭제', exact=True).is_disabled()
            page.keyboard.press('Escape')
            page.get_by_label('식재료 검색').fill('일치하지 않는 재료명')
            assert page.locator('.inventory-list [data-status="empty"]').is_visible()
        elif screen == 'report':
            assert page.get_by_role('table').get_by_text('기록 없음', exact=True).count() > 0
            assert page.get_by_role('heading', name='가족 맞춤 영양 보완 메뉴', exact=True).count() == 0
        elif screen == 'recommend':
            assert page.get_by_role('button', name='맞춤 메뉴 추천받기', exact=True).is_disabled()
            stock = page.get_by_text('냉장고 속 재료로 만들 수 있는 메뉴', exact=True).locator('..')
            assert stock.locator('summary').is_visible() and stock.get_attribute('open') is None
            assert page.locator('.recipe-option').count() == 0

    page.route('**/api/data/inventory', lambda route: route.fulfill(status=500, json={'error': 'test failure'}))
    page.locator('[data-view-link=inventory]').click()
    page.locator('.inventory-list [data-status="error"]').wait_for()


def test_short_stock_preflight_creates_no_events_and_preserves_intake_draft(live,browser_page):
    base,_=live;page=browser_page
    open_recommend(page,base);request_recommend(page)
    page.locator('.recipe-option').filter(has_text='두부').first.get_by_role('button').click()
    page.get_by_label('실제 재료·분량 및 데이터 품질을 확인했습니다').check()
    page.get_by_role('button',name='조리 시작',exact=True).click()
    page.get_by_role('button',name='조리 완료 · 섭취량 확인',exact=True).click()
    from app.services.recommendation_repository import open_db
    with open_db() as db:
        db.execute('UPDATE inventory_items SET quantity_g=1,quantity=1 WHERE ingredient_id=4')
        before=[tuple(r) for r in db.execute('SELECT id,quantity_g FROM inventory_items ORDER BY id')]
    page.get_by_label('실제 섭취량 (인분)').fill('0.5')
    page.get_by_role('button',name='수동 출고량 확인',exact=True).click()
    page.locator('[role=alert][data-http-status="409"]').wait_for()
    assert page.get_by_label('실제 섭취량 (인분)').input_value()=='0.5'
    with open_db() as db:
        assert db.execute('SELECT COUNT(*) FROM meal_records').fetchone()[0]==0
        assert db.execute('SELECT COUNT(*) FROM inventory_events').fetchone()[0]==0
        assert [tuple(r) for r in db.execute('SELECT id,quantity_g FROM inventory_items ORDER BY id')]==before
        assert db.execute('SELECT status FROM cooking_sessions').fetchone()[0]=='active'


def test_login_failure_and_completion_http_errors(live, browser_page):
    base, _ = live
    page = browser_page
    page.goto(base + '/mobile')
    sign_in(page, password='synthetic-invalid-password')
    assert page.locator('[role=alert][data-http-status="401"]').is_visible()
    assert page.get_by_label('비밀번호').input_value() == ''

    open_recommend(page, base, 'browser-viewer')
    request_recommend(page)
    page.locator('.recipe-option').first.get_by_role('button').click()
    page.get_by_label('실제 재료·분량 및 데이터 품질을 확인했습니다').check()
    page.get_by_role('button', name='조리 시작', exact=True).click()
    page.get_by_role('button', name='조리 완료 · 섭취량 확인', exact=True).click()
    page.get_by_label('기존 확정 출고 ID (쉼표 구분)').fill('99999')
    page.get_by_label('실제 섭취량 (인분)').fill('1')

    def save_with_error(status):
        page.get_by_label('실제 사용량과 개인별 섭취량을 확인했습니다').check()
        with page.expect_response(lambda r: r.url.endswith('/complete')) as saved:
            page.get_by_role('button', name='서버에 식사 기록 저장', exact=True).click()
        assert saved.value.status == status
        page.locator(f'[role=alert][data-http-status="{status}"]').wait_for()

    save_with_error(403)
    page.get_by_role('button', name='다시 로그인', exact=True).click()
    owner_token = sign_in(page)
    # A different account must not inherit the viewer's unfinished form.
    assert page.get_by_label('실제 섭취량 (인분)').count() == 0
    open_recommend(page, base, token=owner_token)
    request_recommend(page)
    page.locator('.recipe-option').first.get_by_role('button').click()
    page.get_by_label('실제 재료·분량 및 데이터 품질을 확인했습니다').check()
    page.get_by_role('button', name='조리 시작', exact=True).click()
    page.get_by_role('button', name='조리 완료 · 섭취량 확인', exact=True).click()
    page.get_by_label('기존 확정 출고 ID (쉼표 구분)').fill('99999')
    page.get_by_label('실제 섭취량 (인분)').fill('1')
    save_with_error(409)
    assert '출고 확인 필요' in page.get_by_role('alert').inner_text()

    def omit_header(route):
        headers = {key: value for key, value in route.request.headers.items() if key.lower() != 'authorization'}
        route.continue_(headers=headers)

    page.route('**/complete', omit_header)
    save_with_error(401)
    page.get_by_role('heading', name='로컬 가구 로그인', exact=True).wait_for()
    assert not page.evaluate('localStorage.length || sessionStorage.length')


def test_menu_voice_recovers_saved_turn_and_processing_confirmation(live, browser_page, monkeypatch):
    from playwright.sync_api import expect
    import app.main as main
    base, _ = live
    page = browser_page
    install_test_voice_capture(page)
    page.add_init_script("window.KINI_VOICE_TEXT_STORAGE=true")
    spoken, writes, reads, saved = [], [], [], {}
    monkeypatch.setitem(main.app.config,'B_STT_TRANSCRIBER',lambda _: '네' if writes else '조리시간 20분으로 바꿔줘')
    monkeypatch.setitem(main.app.config,'B_TTS_SYNTHESIZER',lambda text: spoken.append(text) or b'synthetic')
    def storage(route):
        req=route.request
        if req.method=='GET':
            reads.append(req.url.split('/')[-1])
            assert reads[-1]==saved['turn_id']
            assert '이전 요청을 확인' in page.locator('#menu-voice-status').inner_text()
            if saved['action']=='confirm' and len(reads)==2:
                route.fulfill(json={**saved,'execution_status':'processing'})
            elif saved['action']=='confirm':
                route.fulfill(json={**saved,'execution_status':'succeeded','result_request_id':12345})
            else:
                route.fulfill(json=saved)
            return
        body=req.post_data_json
        if not req.url.endswith('/turns'):
            route.fulfill(json={'session_id':body['session_id'],'revision':0,'status':'active'})
            return
        writes.append(body)
        saved.update(session_id=req.url.split('/')[-2],turn_id=body['turn_id'],revision=len(writes),
                     action=body['action'],status='conditions_proposed' if len(writes)==1 else 'clarification_required',
                     answer='20분으로 바꿀까요?',conditions={'cook_time_limit_minutes':20,'participant_ids':[3]},
                     changed_fields=['cook_time_limit_minutes'])
        route.fulfill(status=504,json={'error':'synthetic lost response'})
    page.route('**/api/recommendation-conversations**',storage)
    page.route('**/api/recommendations/12345',lambda route:route.fulfill(json={
        'request_id':12345,'participant_ids':[3],'status':'no_safe_recommendation','recommendations':[]}))
    open_recommend(page,base,from_home=True)
    mic=page.get_by_role('button',name='음성 서비스',exact=True)
    for _ in range(2):
        expect(mic).to_have_attribute('aria-pressed','false')
        mic.click()
        expect(mic).to_have_attribute('title','듣는 중 · 중지')
        page.evaluate('''() => {window.testCookingVoice.speaking=true;
          setTimeout(()=>{window.testCookingVoice.speaking=false;},180);}''')
        if not writes:
            page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).wait_for()
    expect(page.get_by_label('조리 제한 시간 (분)')).to_have_value('20',timeout=10000)
    assert [body['action'] for body in writes]==['refine','confirm']
    assert len(reads)==3
    assert '메뉴를 찾지 못했어요' in spoken[-1]
    assert page.get_by_text('미확인 발화 상태 조회',exact=True).count()==0
    assert page.get_by_role('alert').count()==0


def test_stored_clarification_disables_confirm_then_accepts_next_condition(live,browser_page):
    base,_=live;page=browser_page;writes=[];sid=None
    page.add_init_script('window.KINI_VOICE_TEXT_STORAGE=true')
    conditions={'household_id':1,'participant_ids':[3],'meal_type':'dinner','cook_time_limit_minutes':20,
        'purchase_allowed':True,'required_ingredients':[],'featured_ingredients':[],
        'excluded_ingredients':[],'nutrition_focus':[]}
    def storage(route):
        nonlocal sid
        req=route.request;body=req.post_data_json if req.method=='POST' else {};writes.append(body)
        path=req.url.split('/api/recommendation-conversations',1)[1]
        if not path:
            sid=body['session_id'];route.fulfill(json={'session_id':sid,'revision':0,'status':'active'});return
        assert body['action']=='refine'  # No invalid confirm request after a clarification.
        clarification=body['text']=='별로야'
        if '30' in body['text']: conditions['cook_time_limit_minutes']=30
        route.fulfill(json={'session_id':sid,'turn_id':body['turn_id'],'revision':body['base_revision']+1,
            'action':'refine','status':'clarification_required' if clarification else 'conditions_proposed',
            'question':'어떤 점이 아쉬우세요?' if clarification else '변경안을 확인해 주세요.',
            'answer':'질문','conditions':conditions,'execution_status':'not_requested'})
    page.route('**/api/recommendation-conversations**',storage)
    open_recommend(page,base);request_recommend(page)
    assert writes==[]  # Browsing alone never creates a stored session.
    def ask(text):
        page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
        page.get_by_label('바꾸고 싶은 점').fill(text)
        page.get_by_role('button',name='KINI와 조건 조정',exact=True).click()
        page.locator('body[aria-busy=false]').wait_for()
    ask('20분으로 해줘');ask('별로야')
    assert page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).is_disabled()
    ask('30분으로 해줘')
    assert page.get_by_role('button',name='이 조건으로 다시 추천',exact=True).is_enabled()
    assert writes[-1]['base_revision']==2
    assert page.get_by_text('조리 시간을 30분으로 바꿀게요.',exact=True).is_visible()
    assert page.get_by_role('button',name='미확인 발화 상태 조회',exact=True).count()==0


def test_stored_history_pages_reach_older_session_and_last_turn_then_delete(live,browser_page):
    base,_=live;page=browser_page;reads=[];deleted=[]
    page.add_init_script('window.KINI_VOICE_TEXT_STORAGE=true')
    sessions=[{'id':'20000000-0000-4000-8000-'+str(i).zfill(12),'started_at':'synthetic '+str(i),'status':'ended'} for i in range(31)]
    def storage(route):
        from urllib.parse import urlparse,parse_qs
        req=route.request;url=urlparse(req.url);query=parse_qs(url.query)
        path=url.path.split('/api/recommendation-conversations',1)[1]
        if req.method=='DELETE':
            deleted.append(path[1:]);route.fulfill(json={'deleted':True,'session_id':path[1:]});return
        assert req.method=='GET';reads.append(req.url)
        if not path:
            offset=int(query.get('offset',[0])[0])
            value={'sessions':sessions[offset:offset+30],'offset':offset,'has_more':offset==0}
        else:
            after=int(query.get('after_revision',[0])[0]);revisions=range(1,51) if after==0 else [51]
            value={'session_id':path[1:],'turns':[{'revision':i,'action':'refine'} for i in revisions],
                'messages':[{'role':'user','content':'합성 발화 '+str(i)} for i in revisions],'has_more':after==0}
        route.fulfill(json=value)
    page.route('**/api/recommendation-conversations**',storage)
    open_recommend(page,base);request_recommend(page)
    page.get_by_role('button',name='저장한 대화 이력 조회',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    page.get_by_role('button',name='다음 대화 목록',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_role('button',name='synthetic 30 · ended · 대화 보기',exact=True).is_visible()
    page.get_by_role('button',name='이전 대화 목록',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_role('button',name='synthetic 0 · ended · 대화 보기',exact=True).is_visible()
    page.get_by_role('button',name='다음 대화 목록',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    page.get_by_role('button',name='synthetic 30 · ended · 대화 보기',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_text('나: 합성 발화 50',exact=True).is_visible()
    page.get_by_role('button',name='다음 발화',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_text('나: 합성 발화 51',exact=True).is_visible()
    page.get_by_role('button',name='이전 발화',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert page.get_by_text('나: 합성 발화 1',exact=True).is_visible()
    page.get_by_role('button',name='대화 목록으로',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    page.get_by_role('button',name='synthetic 30 · ended · 대화 보기',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    page.get_by_role('button',name='이 대화 기록 삭제',exact=True).click()
    page.locator('body[aria-busy=false]').wait_for()
    assert deleted==[sessions[30]['id']]
    assert any('offset=30' in url for url in reads) and any('after_revision=50' in url for url in reads)


def test_context_dialogue_consent_gates_input_persists_and_can_be_revoked(live,browser_page,monkeypatch):
    """Real DOM, synthetic persisted consent API; no cloud call or production write."""
    from playwright.sync_api import expect
    import app.main as main
    monkeypatch.setitem(main.app.config,'B_REFINEMENT_PARSER',lambda *_:dict(clarification='none',cook_time_limit_minutes=20))
    base,_=live;page=browser_page;stored={'granted':False};writes=[]
    def household(route):
        response=route.fetch();value=response.json()
        value['external_dialogue_consent']=stored['granted']
        route.fulfill(response=response,json=value)
    def consent_api(route):
        assert route.request.method=='PUT'
        body=route.request.post_data_json;writes.append(body)
        stored['granted']=body['granted']
        route.fulfill(json={'external_dialogue_consent':stored['granted']})
    page.route('**/api/households/1',household)
    page.route('**/api/account/dialogue-consent',consent_api)
    page.add_init_script('window.KINI_EXTERNAL_DIALOGUE=true;')
    open_recommend(page,base);request_recommend(page)
    page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
    ask=page.get_by_role('button',name='KINI와 조건 조정',exact=True)
    expect(ask).to_be_disabled()
    page.get_by_role('button', name='음성 서비스', exact=True).click()
    expect(page.locator('#menu-voice-status')).to_contain_text('동의')
    page.locator('#household-settings').click()
    family=page.locator('[data-view="profile"]')
    consent_label='대화 텍스트를 OpenAI에 전달해 조건을 해석하는 데 동의합니다'
    consent=family.get_by_role('checkbox', name=consent_label, exact=True)
    settings = family.locator('#profile-options > summary')
    expect(consent).to_be_hidden()
    settings.click()
    expect(consent).not_to_be_checked()
    consent.check()
    page.locator('body[aria-busy=false]').wait_for()
    assert writes==[{'granted':True}]
    page.locator('[data-view-link=recommend]:visible').click()
    page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
    expect(ask).to_be_enabled()
    page.get_by_label('바꾸고 싶은 점',exact=True).fill('요리 시간을 이십분으로')
    with page.expect_request(lambda r:r.url.endswith('/api/recommendations/refine')) as sent:
        ask.click()
    assert sent.value.post_data_json['external_dialogue_consent'] is True
    page.locator('body[aria-busy=false]').wait_for()
    expect(page.get_by_text('조리 시간을 20분으로 바꿀게요.',exact=True)).to_be_visible()
    page.reload();page.locator('body[aria-busy=false]').wait_for()
    token=page.request.get(base+'/api/auth/session').json().get('access_token')
    open_recommend(page,base,token=token);request_recommend(page)
    page.locator('#household-settings').click()
    settings.click()
    expect(consent).to_be_checked()
    consent.uncheck()
    page.locator('body[aria-busy=false]').wait_for()
    expect(consent).not_to_be_checked()
    assert writes==[{'granted':True},{'granted':False}]
    page.locator('[data-view-link=recommend]:visible').click()
    page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
    expect(ask).to_be_disabled()


def test_bottom_voice_without_recommendation_guides_and_clears_on_navigation(live,browser_page):
    from playwright.sync_api import expect
    base,_=live;page=browser_page
    install_test_voice_capture(page)
    page.goto(base+'/mobile');sign_in(page)
    mic=page.get_by_role('button',name='음성 서비스',exact=True)
    expect(mic).to_be_enabled();mic.click()
    expect(page).to_have_url(base+'/mobile#recommend')
    expect(page.locator('#voice-nav-reply')).to_contain_text('메뉴를 먼저 추천')
    assert page.evaluate('window.testCookingVoice.opened')==0
    page.locator('#household-settings').click()
    expect(page.locator('#voice-nav-reply')).to_be_hidden()


def test_bottom_voice_reuses_menu_capture_shows_reply_and_stops(live,browser_page):
    from playwright.sync_api import expect
    base,_=live;page=browser_page
    install_test_voice_capture(page)
    open_recommend(page,base,from_home=True)
    page.evaluate("""() => {
      window.testCookingVoice.welcomeHeard=true;
      window.KiniMenuVoiceApi=async ({onTranscript}) => {
        onTranscript('두부로 바꿔줘');
        return {answer:'합성 음성 응답',state:{mode:'active'},audio:{listen:true},speech:new ArrayBuffer(1)};
      };
    }""")
    mic=page.get_by_role('button',name='음성 서비스',exact=True)
    mic.click();expect(mic).to_have_attribute('aria-pressed','true')
    expect(mic).to_have_attribute('title', '듣는 중 · 중지')
    phase = mic.locator('#voice-nav-phase')
    expect(phase).to_have_text('듣는 중')
    expect(mic.locator('.icon-mic')).to_be_visible()
    assert page.evaluate('window.testCookingVoice.opened')==1
    page.evaluate('window.testCookingVoice.speaking=true;setTimeout(()=>window.testCookingVoice.speaking=false,180)')
    expect(phase).to_have_text('말하는 중')
    expect(mic.locator('.voice-speaker')).to_be_visible()
    expect(mic.locator('.icon-mic')).to_be_hidden()
    expect(page.locator('#voice-nav-reply .kini-chat-user')).to_contain_text('두부로 바꿔줘')
    expect(page.locator('#voice-nav-reply')).to_contain_text('합성 음성 응답')
    assert page.evaluate('testCookingVoice.stopped') == 1
    # A single tap cuts the answer short and starts exactly one new capture.
    mic.click()
    expect(phase).to_have_text('듣는 중')
    assert page.evaluate('[testCookingVoice.playing,testCookingVoice.opened]') == [0,2]
    page.evaluate('window.testCookingVoice.speaking=true;setTimeout(()=>window.testCookingVoice.speaking=false,180)')
    expect(phase).to_have_text('말하는 중')
    page.evaluate('window.testCookingVoice.finishPlayback()')
    expect(mic).to_have_attribute('aria-pressed','false')
    expect(phase).to_be_hidden()
    expect(page.locator('#voice-nav-reply')).to_be_hidden()
    page.evaluate("""() => {
        window.dispatchEvent(new Event('online'));
        navigator.mediaDevices.dispatchEvent(new Event('devicechange'));
    }""")
    assert page.evaluate('[testCookingVoice.opened,testCookingVoice.stopped]') == [2,2]
    mic.click();expect(mic).to_have_attribute('title', '듣는 중 · 중지')
    page.locator('[data-view-link=inventory]:visible').click()
    expect(mic).to_have_attribute('aria-pressed','false')
    expect(page.locator('#voice-nav-reply')).to_be_hidden()
    assert page.evaluate('window.testCookingVoice.stopped')==3


def test_bottom_voice_consent_denial_never_opens_microphone(live,browser_page):
    from playwright.sync_api import expect
    base,_=live;page=browser_page
    install_test_voice_capture(page)
    page.add_init_script('window.KINI_EXTERNAL_DIALOGUE=true')
    open_recommend(page,base,from_home=True)
    page.get_by_role('button',name='음성 서비스',exact=True).click()
    expect(page.locator('#voice-nav-reply')).to_contain_text('동의')
    assert page.evaluate('window.testCookingVoice.opened')==0


def test_bottom_voice_microphone_denial_is_visible_and_releases_state(live,browser_page):
    from playwright.sync_api import expect
    base,_=live;page=browser_page
    install_test_voice_capture(page)
    open_recommend(page,base,from_home=True)
    page.evaluate("window.testCookingVoice.denyMicrophone=true")
    mic=page.get_by_role('button',name='음성 서비스',exact=True);mic.click()
    expect(page.locator('#voice-nav-reply')).to_contain_text('마이크')
    expect(mic).to_have_attribute('aria-pressed','false')
    assert page.evaluate('window.testCookingVoice.opened')==0



def test_auto_storage_start_failure_keeps_notice_and_retries_same_session_without_unsaved_fallback(live,browser_page):
    base,_=live;page=browser_page;starts=[];turns=[];unsaved=[]
    page.add_init_script('window.KINI_VOICE_TEXT_STORAGE=true')
    def storage(route):
        body=route.request.post_data_json
        if route.request.url.endswith('/api/recommendation-conversations'):
            starts.append(body)
            if len(starts)==1:
                route.fulfill(status=503,json={'error':'저장 연결을 확인해 주세요.'});return
            route.fulfill(json={'session_id':body['session_id'],'revision':0,'status':'active'});return
        turns.append(body)
        route.fulfill(json={'session_id':starts[-1]['session_id'],'turn_id':body['turn_id'],
            'revision':body['base_revision']+1,'action':'refine','status':'clarification_required',
            'question':'어떤 재료를 원하세요?','answer':'어떤 재료를 원하세요?','changed_fields':[]})
    page.route('**/api/recommendation-conversations**',storage)
    page.route('**/api/recommendations/refine',lambda route: (unsaved.append(True),route.fulfill(json={'error':'unexpected'},status=500)))
    open_recommend(page,base);request_recommend(page)
    assert starts==[] and turns==[]
    def ask():
        page.get_by_text('직접 입력해서 바꾸기',exact=True).click()
        page.get_by_label('바꾸고 싶은 점').fill('20분으로 해줘')
        page.get_by_role('button',name='KINI와 조건 조정',exact=True).click()
        page.locator('body[aria-busy=false]').wait_for()
    ask()
    assert len(starts)==1 and turns==[] and unsaved==[]
    retry=page.get_by_role('button',name='같은 대화 저장 시작 요청 다시 확인',exact=True)
    retry.wait_for(state='visible')
    assert retry.is_visible()
    retry.click();page.locator('body[aria-busy=false]').wait_for()
    assert starts[0]==starts[1] and turns==[]
    ask()
    assert len(starts)==2 and len(turns)==1 and turns[0]['base_revision']==0
    assert unsaved==[]
