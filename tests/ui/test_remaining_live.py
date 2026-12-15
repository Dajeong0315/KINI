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
        page.locator('input[autocomplete="username"]').fill(credential['login_name'])
        page.get_by_label('비밀번호', exact=True).fill(credential['password'])
        page.get_by_label('가구 ID', exact=True).fill(str(credential['household_id']))
        with page.expect_response(lambda response: '/api/purchase-suggestions' in response.url) as purchase:
            page.get_by_role('button', name='로그인', exact=True).click()
        assert purchase.value.status == 200
        assert purchase.value.json()['window_days'] == 30
        page.locator('body[aria-busy=false]').wait_for()
        page.locator('[data-view-link=inventory]:visible').first.click()
        page.locator('body[aria-busy=false]').wait_for()
        assert not page.get_by_text('기타 식재료 도구', exact=True).count()
        assert not page.get_by_role('button', name='재고에 대해 질문', exact=True).count()
        page.locator('[data-view-link=report]:visible').first.click()
        page.locator('body[aria-busy=false]').wait_for()
        page.locator('.family-balance thead th button').first.click()
        page.locator('body[aria-busy=false]').wait_for()
        page.get_by_role('heading', name='식사 기록 저장 확인', exact=True).wait_for()
        assert not page.get_by_text('보완이 필요한 영양소', exact=True).count()
        assert page.locator('.nutrition-bottom .receipts li').count() <= 3
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(credential_file.parent / f'{route[1:]}-member-meals.png'), full_page=True, animations='disabled')
        assert not errors and not generations
        browser.close()
