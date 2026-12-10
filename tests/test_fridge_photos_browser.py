"""Synthetic photo-dialog checks using the actual app callback in Chrome."""
from pathlib import Path

import pytest


@pytest.mark.parametrize('width', [390, 1280])
def test_photo_dialog_states_and_session_changes(width):
    playwright = pytest.importorskip('playwright.sync_api')
    source = Path('app/static/app.js').read_text(encoding='utf-8')
    callback = source[source.index('  async function openFridgePhotos()'):source.index('  function inventory(root)')]
    with playwright.sync_playwright() as pw:
        executable = Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        if not executable.exists():
            executable = Path(pw.chromium.executable_path)
        if not executable.exists():
            pytest.skip('Chrome/Playwright Chromium is not installed')
        browser = pw.chromium.launch(headless=True, executable_path=str(executable))
        page = browser.new_page(viewport={'width':width, 'height':850})
        try:
            page.set_content('<dialog id="dialog"><h2>냉장고 보기</h2><div id="body"></div></dialog>')
            page.add_style_tag(content=Path('app/static/mobile.css').read_text(encoding='utf-8'))
            page.evaluate('''() => {
              window.s={session:{id:1}};
              window.result={photos:[]};window.failure=false;window.waiting=false;
              window.api={latestFridgePhotos:()=>window.waiting
                ? new Promise(resolve=>window.resolve=resolve)
                : window.failure ? Promise.reject(new Error('사진 연결 실패')) : Promise.resolve(window.result)};
              window.node=(tag,text,cls)=>{const el=document.createElement(tag);
                if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el;};
              window.note=text=>node('p',text);
              window.button=(text,action)=>{const el=node('button',text);el.onclick=action;return el;};
              window.openDialog=(title,content)=>{document.querySelector('#body').replaceChildren(content);
                const dialog=document.querySelector('#dialog');if(!dialog.open)dialog.showModal();};
            }''')
            page.add_script_tag(content=callback)
            page.evaluate('openFridgePhotos()')
            assert '아직 촬영된 사진이 없어요' in page.locator('#body').inner_text()
            page.evaluate("failure=true;openFridgePhotos()")
            assert '사진 연결 실패' in page.locator('#body').inner_text()
            assert page.get_by_role('button', name='다시 시도').is_visible()
            page.evaluate('''() => {
              failure=false; result={photos:[{captured_at:'2026-12-10T07:30:00Z',
                url:'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'}]};
            }''')
            page.get_by_role('button', name='다시 시도').click()
            image=page.get_by_role('img', name='문이 닫힌 후 촬영된 냉장고 내부')
            image.wait_for(state='visible')
            assert image.get_attribute('referrerpolicy') == 'no-referrer'
            assert '촬영 시각' in page.locator('figcaption').inner_text()
            assert page.locator('figcaption time').get_attribute('datetime') == '2026-12-10T07:30:00Z'
            assert image.bounding_box()['width'] <= width
            page.evaluate("result.photos[0].url='data:image/jpeg;base64,invalid'")
            page.get_by_role('button', name='새로고침').click()
            page.get_by_text('사진을 불러오지 못했어요. 새로고침해 주세요.', exact=True).wait_for()
            assert page.locator('#body img').count() == 0
            page.evaluate('waiting=true;openFridgePhotos();s.session={id:2};resolve(result)')
            assert page.locator('#body img').count() == 0
            page.evaluate('openFridgePhotos();document.querySelector("#body").replaceChildren();resolve(result)')
            assert page.locator('#body img').count() == 0
        finally:
            browser.close()
