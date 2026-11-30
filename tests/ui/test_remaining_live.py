"""Read-only UI regression on the protected synthetic household; no paid AI calls."""
import json
import os
from pathlib import Path

import pytest


@pytest.mark.skipif(not os.getenv('KINI_LIVE_DEMO_FILE'), reason='protected synthetic credential required')
@pytest.mark.parametrize('route,width', [('/fridge', 1440), ('/mobile', 390)])
def test_remaining_features_on_live_server(route, width):
    from playwright.sync_api import sync_playwright
    credential_file = Path(os.environ['KINI_LIVE_DEMO_FILE'])
    credential = json.loads(credential_file.read_text(encoding='utf-8'))
    assert credential['synthetic'] is True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe', headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        page.set_default_timeout(40000)
        errors, generations = [], []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        page.on('request', lambda request: generations.append(1) if request.method == 'POST' and request.url.endswith('/api/recommendations') else None)
        page.goto(os.environ['KINI_LIVE_URL'] + route)
        page.get_by_label('로그인 이름', exact=True).fill(credential['login_name'])
        page.get_by_label('비밀번호', exact=True).fill(credential['password'])
        page.get_by_label('가구 ID', exact=True).fill(str(credential['household_id']))
        page.get_by_role('button', name='로그인', exact=True).click()
        page.locator('body[aria-busy=false]').wait_for()
        with page.expect_response(lambda response: '/api/purchase-suggestions' in response.url) as purchase:
            page.get_by_role('button', name='구매 제안 확인', exact=True).click()
        assert purchase.value.status == 200
        assert purchase.value.json()['window_days'] == 30
        page.locator('body[aria-busy=false]').wait_for()
        page.locator('[data-view-link=inventory]:visible').first.click()
        page.locator('body[aria-busy=false]').wait_for()
        page.get_by_text('기타 식재료 도구', exact=True).click()
        page.get_by_role('button', name='재고에 대해 질문', exact=True).click()
        dialog = page.get_by_role('dialog')
        dialog.get_by_label('질문', exact=True).fill('재고 목록')
        with page.expect_response(lambda response: response.url.endswith('/api/inventory/questions')) as question:
            dialog.get_by_role('button', name='질문 보내기', exact=True).click()
        assert question.value.status == 200
        assert question.value.json()['answer_source'] == 'household_inventory'
        page.locator('body[aria-busy=false]').wait_for()
        page.locator('#dialog-close').click()
        page.locator('[data-view-link=report]:visible').first.click()
        page.locator('body[aria-busy=false]').wait_for()
        page.locator('.family-balance thead th button').first.click()
        page.locator('body[aria-busy=false]').wait_for()
        with page.expect_response(lambda response: '/api/reports/nutrition/needs?' in response.url) as needs:
            page.get_by_role('button', name='오늘 기록 기준 확인', exact=True).click()
        assert needs.value.status == 200
        facts = needs.value.json()
        assert facts['basis'] == 'recorded_intake_only' and facts['diagnosis'] is False
        assert facts['members'][0]['nutrients']['sodium_mg']['kind'] == 'management_budget'
        page.get_by_role('button', name='이 구성원 메뉴 추천', exact=True).wait_for()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(credential_file.parent / f'{route[1:]}-daily-needs.png'), full_page=True, animations='disabled')
        assert not errors and not generations
        browser.close()
