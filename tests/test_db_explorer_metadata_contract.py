"""HTTP and real-renderer contract for old/new metadata, using synthetic DBs."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import pytest

ROOT=Path(__file__).resolve().parents[1]

@pytest.fixture
def viewer(tmp_path,monkeypatch):
    spec=importlib.util.spec_from_file_location('db_explorer_test_server',ROOT/'scripts/db-explorer/server.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    monkeypatch.setattr(module,'OUT',tmp_path)
    old={'project_ref':'rgmtyjsmojsfqzdzawvu','checked_at':'2026-12-14T00:00:00Z',
         'schemas':[{'name':'kini_private','original_metadata':True},{'name':'public'}],
         'summary':{'schemas':2,'relations':2,'columns':3,'rows':3,'preserved':'original'},'notes':['Original note']}
    new={'project_ref':old['project_ref'],'checked_at':old['checked_at'],'schemas':[],
         'notes':'Current partial-source note','viewer_non_deployable_masked_copy':True}
    paths=[]
    for name,snapshot in [('snapshot.sqlite3',old),('snapshot.accounts-local.sqlite3',new)]:
        path=tmp_path/name;paths.append(path)
        with sqlite3.connect(path) as db:
            db.executescript("CREATE TABLE snapshot(key TEXT,value TEXT); CREATE TABLE relations(id INTEGER,schema_name TEXT,table_name TEXT,row_count INTEGER,status TEXT,masked INTEGER,metadata TEXT); CREATE TABLE records(relation_id INTEGER,ordinal INTEGER,body TEXT);")
            db.executemany('INSERT INTO snapshot VALUES(?,?)',[(k,json.dumps(v)) for k,v in snapshot.items()])
            for identifier,schema,table,count,columns in [(1,'kini_private','demo',2,['id','name']),(2,'public','foods',1,['id'])]:
                meta={'schema':schema,'name':table,'kind':'r','columns':[{'name':c,'type':'text','not_null':False,'default_sql':None,'comment':None} for c in columns], 'comment':'Synthetic relation','constraints':[]}
                db.execute('INSERT INTO relations VALUES(?,?,?,?,?,?,?)',(identifier,schema,table,count,'완료',0,json.dumps(meta)))
                for i in range(count):db.execute('INSERT INTO records VALUES(?,?,?)',(identifier,i+1,json.dumps({'id':str(i),'name':'Synthetic'})))
    hashes=lambda:[hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
    before=hashes()
    server=module.ThreadingHTTPServer(('127.0.0.1',0),module.Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    yield {'url':f'http://127.0.0.1:{server.server_port}','old':old,'new':new}
    server.shutdown();server.server_close();thread.join(timeout=2)
    assert hashes()==before,'Read-only viewer must not rewrite snapshot metadata or bytes'


def test_catalog_derives_only_missing_metadata_and_preserves_original(viewer):
    with urlopen(viewer['url']+'/api/catalog') as r:new=json.load(r)
    assert new['snapshot']['summary']=={'schemas':2,'relations':2,'columns':3,'rows':3}
    assert new['snapshot']['schemas']==[{'name':'kini_private'},{'name':'public'}]
    assert new['snapshot']['notes']==['Current partial-source note']
    assert 'local_revision' not in new['snapshot']
    with urlopen(viewer['url']+'/api/catalog?source=original') as r:old=json.load(r)
    assert old['snapshot']==viewer['old']
    assert old['tables']==new['tables']


def test_viewer_retains_http_write_and_host_rejections(viewer):
    with pytest.raises(HTTPError) as error:urlopen(Request(viewer['url']+'/api/catalog',data=b'{}',method='POST'))
    assert error.value.code==405
    with pytest.raises(HTTPError) as error:urlopen(Request(viewer['url']+'/api/catalog',headers={'Host':'not-local.example'}))
    assert error.value.code==403


@pytest.mark.parametrize('original',[False,True])
def test_old_and_final_metadata_render_without_summary_notes_errors(viewer,original):
    pw=pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        executable=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        browser=p.chromium.launch(executable_path=str(executable) if executable.exists() else None,headless=True)
        page=browser.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(viewer['url']+('/?source=original' if original else '/'))
        page.locator('#overview').wait_for(state='visible')
        assert page.locator('#summary strong').all_text_contents()==['2','2','3','3']
        assert page.locator('#schema-cards button').count()==2
        page.locator('details.notes > summary').click()
        assert page.locator('#snapshot-notes').inner_text()==('Original note' if original else 'Current partial-source note')
        assert page.locator('.read-only').inner_text()==('Supabase 수집 원본 · 조회 전용' if original else '현재 운영 조회본 · 마스킹 · 출처 일부')
        page.locator('[data-table="1"]').click()
        page.locator('#table-view').wait_for(state='visible')
        assert page.locator('#table-title').inner_text()=='demo'
        page.get_by_role('tab',name='컬럼 구조').click()
        assert page.locator('#column-grid tbody tr').count()==2
        assert page.locator('#column-grid .definition-note').count()==0
        assert errors==[]
        browser.close()
