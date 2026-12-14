"""Opt-in deployed PC/mobile checks using only the protected synthetic account."""
import json
import os
from pathlib import Path

import pytest


@pytest.mark.skipif(not os.getenv('KINI_LIVE_DEMO_FILE'), reason='protected synthetic credential required')
@pytest.mark.parametrize('route,width', [('/fridge', 1440), ('/mobile', 390)])
def test_deployed_nutrition_filters_recipes_and_session(route, width):
    from playwright.sync_api import sync_playwright
    credential_file = Path(os.environ['KINI_LIVE_DEMO_FILE'])
    credential = json.loads(credential_file.read_text(encoding='utf-8'))
    assert credential['synthetic'] is True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe', headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        page.set_default_timeout(35000)
        errors = []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        page.goto(os.environ['KINI_LIVE_URL'] + route)
        page.locator('input[autocomplete="username"]').fill(credential['login_name'])
        page.get_by_label('비밀번호', exact=True).fill(credential['password'])
        page.get_by_label('가구 ID', exact=True).fill(str(credential['household_id']))
        page.get_by_role('button', name='로그인', exact=True).click()
        page.locator('body[aria-busy=false]').wait_for()
        page.locator('[data-view-link=inventory]:visible').first.click()
        page.locator('body[aria-busy=false]').wait_for()
        detail = page.get_by_role('button', name='상세보기', exact=True)
        if detail.is_visible():
            detail.click()
        # Both reported ingredients must show facts and their measurement basis.
        for name in ('당근', '백미'):
            row = page.locator('[data-view=inventory] tr').filter(has_text=name).first
            row.get_by_role('button', name='영양 조회', exact=True).click()
            dialog = page.get_by_role('dialog')
            dialog.get_by_text('기준량: 100 g', exact=True).wait_for()
            assert 'catalog_published' in dialog.inner_text()
            assert '제공하지 않는 경로' not in dialog.inner_text()
            page.screenshot(path=str(credential_file.parent / f"{route[1:]}-{name}-nutrition.png"), full_page=True)
            page.locator('#dialog-close').click()
        filters = page.get_by_role('group', name='식재료 분류', exact=True)
        choices = filters.get_by_role('button').all()
        assert len(choices) > 1
        category = choices[1].inner_text()
        choices[1].click()
        cells = page.locator('[data-view=inventory] tbody tr td:nth-child(2)').all_text_contents()
        assert cells and all(value == category for value in cells)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.locator('[data-view-link=recommend]:visible').first.click()
        page.get_by_role('button', name='조리법 보기').first.click()
        dialog = page.get_by_role('dialog')
        steps = dialog.locator('.recipe-steps > summary')
        steps.click()
        dialog.locator('.cooking-instructions li').first.wait_for()
        page.locator('#dialog-close').click()
        page.reload()
        page.locator('body[aria-busy=false]').wait_for()
        assert not page.locator('input[autocomplete="username"]').is_visible()
        assert not errors
        browser.close()
