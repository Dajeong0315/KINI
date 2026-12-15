"""Verify the complete local read-only snapshot and browser navigation."""
import hashlib,json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from playwright.sync_api import sync_playwright,expect
OUT=Path(__file__).resolve().parents[2]/'output/db-explorer'
BASE='http://127.0.0.1:8880'
def read(path):
    with urlopen(BASE+path,timeout=30) as response:return json.load(response)
def main():
    before=hashlib.sha256((OUT/'snapshot.sqlite3').read_bytes()).hexdigest()
    catalog=read('/api/catalog');stats=catalog['snapshot']['summary']
    assert (stats['schemas'],stats['relations'],stats['columns'])==(12,73,757)
    counted=columns=0
    for table in catalog['tables']:
        response=read('/api/table?id='+str(table['id']))
        assert response['status']=='완료' and response['total']==table['count']
        assert len(response['rows'])==min(25,table['count'])
        assert response['metadata']['schema']==table['schema']
        counted+=response['total'];columns+=len(response['metadata']['columns'])
    assert counted==stats['rows'] and columns==stats['columns']
    for method in ['POST','PUT','PATCH','DELETE']:
        try:urlopen(Request(BASE+'/api/table?id=1',data=b'{}',method=method),timeout=5);raise AssertionError(method)
        except HTTPError as error:assert error.code==405
    for path in ['/api/table?id=-1','/api/table?id=1&size=999','/binary/..%2fsnapshot.sqlite3']:
        try:urlopen(BASE+path,timeout=5);raise AssertionError(path)
        except HTTPError as error:assert error.code==400
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,channel='chrome')
        page=browser.new_page(viewport={'width':1512,'height':1050})
        errors=[];requests=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda req:requests.append(req.url))
        page.goto(BASE);page.locator('.schema-card').first.wait_for()
        assert page.locator('.schema-card').count()==12
        assert page.locator('textarea,[contenteditable="true"]').count()==0
        assert page.locator('input').count()==2
        page.screenshot(path=str(OUT/'overview-preview.png'),full_page=True)
        page.locator('[data-card="kini_private"]').click()
        expect(page.locator('#table-title')).to_have_text('accounts')
        page.locator('#data-grid tbody tr').first.wait_for()
        page.locator('[data-tab="columns"]').click()
        assert page.locator('#column-grid tbody tr').count()==(9 if catalog['snapshot'].get('local_revision') else 10)
        page.screenshot(path=str(OUT/'columns-preview.png'),full_page=True)
        page.locator('[data-tab="data"]').click();page.locator('[data-cell-col="4"]').first.click()
        assert page.locator('#detail').is_visible()
        page.locator('#show-full-row').click();assert page.locator('#detail-title').inner_text()=='행 전체'
        page.locator('#close-detail').click()
        members=next(t for t in catalog['tables'] if t['schema']=='kini_private' and t['name']=='members')
        page.locator(f'[data-table="{members["id"]}"]').click()
        expect(page.locator('#table-title')).to_have_text('members')
        page.locator('#data-grid tbody tr').first.wait_for()
        page.locator('[data-cell-col="4"]').first.click();page.screenshot(path=str(OUT/'data-preview.png'),full_page=True)
        page.locator('#close-detail').click();page.locator('[data-schema="public"]').click()
        expect(page.locator('#table-title')).to_have_text('foods')
        expect(page.locator('#next-page')).to_be_enabled()
        page.locator('#next-page').click();expect(page.locator('#page-status')).to_contain_text('2 /')
        page.locator('#row-search').fill('존재하지않는검색값_20261209')
        expect(page.locator('#data-grid .empty-state')).to_have_text('검색 결과가 없습니다.')
        page.locator('#overview-button').click();page.locator('[data-card="graphql"]').click()
        assert '테이블·뷰가 없습니다' in page.locator('#notice').inner_text()
        page.locator('#table-search').fill('<script>alert(1)</script>');assert page.locator('#schema-tree .table-button').count()==0
        page.locator('#table-search').fill('');page.locator('#overview-button').click()
        page.set_viewport_size({'width':390,'height':844});assert page.evaluate('()=>document.documentElement.scrollWidth<=window.innerWidth')
        page.screenshot(path=str(OUT/'mobile-preview.png'),full_page=True)
        assert not errors,errors
        assert all(url.startswith(BASE) for url in requests),requests
        page.goto('http://127.0.0.1:8879/index.html')
        page.wait_for_url(BASE+'/')
        page.locator('.schema-card').first.wait_for()
        assert page.locator('textarea,[contenteditable="true"]').count()==0
        browser.close()
    assert before==hashlib.sha256((OUT/'snapshot.sqlite3').read_bytes()).hexdigest()
    print(json.dumps({'result':'passed','schemas':stats['schemas'],'relations_checked':len(catalog['tables']),'columns_checked':columns,'rows_checked':counted,'browser_errors':errors,'snapshot_hash_unchanged':True,'mutating_methods_rejected':4,'external_network_requests':0},ensure_ascii=False))
if __name__=='__main__':main()
