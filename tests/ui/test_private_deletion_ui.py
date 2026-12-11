"""Real Chrome dialogs with synthetic API replies; no service or business data writes."""
import json
from pathlib import Path
from flask import Flask,render_template
import pytest
from playwright.sync_api import sync_playwright,expect


@pytest.mark.parametrize('width',[390,1280])
def test_member_delete_requires_preview_and_explicit_final_confirmation(width):
    root=Path('app').resolve();shell=Flask('deletion_shell',template_folder=str(root/'templates'),static_folder=str(root/'static'))
    with shell.test_request_context('/'):
        html=render_template('index.html',device_mode='mobile',db_layout='lg_kini').replace('</head>',
            '<script>window.KINI_DB_CONTRACT="lg_kini_v2";</script></head>')
    member={'id':'person','name':'합성 가족','age':30,'allergies':[],'allergy_status':'none','preferences':[],
            'constraints':[],'targets':{},'reminder_settings':{}}
    writes=[];errors=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='chrome',headless=True,args=['--disable-background-networking','--disable-component-update','--host-resolver-rules=MAP * ~NOTFOUND'])
        page=browser.new_page(viewport={'width':width,'height':900})
        page.on('pageerror',lambda e:errors.append(str(e)))
        def bridge(route):
            path=route.request.url.removeprefix('http://127.0.0.1').split('?',1)[0]
            if path.startswith('/mobile'):
                route.fulfill(status=200,content_type='text/html',body=html);return
            if path.startswith('/static/'):
                response=shell.test_client().get(path)
                route.fulfill(status=response.status_code,content_type=response.content_type,body=response.data);return
            response={};status=200
            if path=='/api/auth/session':
                response={'access_token':'synthetic-token','household_id':'house','role':'owner','expires_at':4102444800}
            elif path=='/api/households/house':response={'id':'house','name':'합성 가구','members':[member]}
            elif path=='/api/private-data/deletion-preview':
                response={'kind':'member','target_id':'person','counts':{'meals':2},'confirmation_token':'synthetic-proof',
                    'notice':'프로필과 연결 식사 기록을 삭제하며 다른 가족과 공동 재고는 유지합니다.'}
            elif path=='/api/private-data/delete':
                writes.append(route.request.post_data_json);response={'deleted':True,'kind':'member','target_id':'person'}
            route.fulfill(status=status,content_type='application/json',body=json.dumps(response))
        page.route('**/*',bridge)
        page.goto('http://127.0.0.1/mobile#profile')
        page.get_by_role('button',name='합성 가족 삭제',exact=True).click()
        dialog=page.get_by_role('dialog',name='삭제 범위 확인')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_text('식사 2건',exact=True)).to_be_visible()
        expect(dialog.get_by_role('button',name='최종 삭제',exact=True)).to_be_disabled()
        dialog.get_by_role('button',name='취소',exact=True).click()
        assert writes==[]
        page.get_by_role('button',name='합성 가족 삭제',exact=True).click()
        dialog.get_by_role('checkbox',name='삭제 범위를 확인했고 삭제에 동의합니다').check()
        dialog.get_by_role('button',name='최종 삭제',exact=True).click()
        expect(page.get_by_text('등록된 가족 구성원이 없어요.',exact=True)).to_be_visible()
        assert writes==[{'confirmation_token':'synthetic-proof','confirmed':True}]
        assert errors==[]
        browser.close()

@pytest.mark.parametrize('width',[390,1280])
@pytest.mark.parametrize('meal_type',['external','dinner'])
def test_meal_delete_is_available_and_scoped_to_selected_member(width,meal_type):
    root=Path('app').resolve();shell=Flask('outside_deletion_shell',template_folder=str(root/'templates'),static_folder=str(root/'static'))
    with shell.test_request_context('/'):
        html=render_template('index.html',device_mode='mobile',db_layout='lg_kini').replace('</head>',
            '<script>window.KINI_DB_CONTRACT="lg_kini_v2";</script></head>')
    member={'id':'person','name':'합성 가족','age':30,'allergies':[],'preferences':[],'constraints':[],'targets':{}}
    record={'record_id':'10000000-0000-4000-8000-000000000002','recipe_name':'합성 외식','meal_type':meal_type,
            'meal_date':'2026-12-11','participants':[{'id':'person','name':'합성 가족'}],
            'items':[{'member_id':'person','member_name':'합성 가족','servings':None,'portion':None}],
            'nutrition_totals':{}}
    writes=[];previews=[];errors=[]
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='chrome',headless=True,args=['--disable-background-networking','--disable-component-update','--host-resolver-rules=MAP * ~NOTFOUND'])
        page=browser.new_page(viewport={'width':width,'height':900});page.on('pageerror',lambda e:errors.append(str(e)))
        def bridge(route):
            path=route.request.url.removeprefix('http://127.0.0.1').split('?',1)[0]
            if path.startswith('/mobile'):
                route.fulfill(status=200,content_type='text/html',body=html);return
            if path.startswith('/static/'):
                response=shell.test_client().get(path);route.fulfill(status=response.status_code,content_type=response.content_type,body=response.data);return
            response={}
            if path=='/api/auth/session':response={'access_token':'synthetic-token','household_id':'house','role':'owner','expires_at':4102444800}
            elif path=='/api/households/house':response={'id':'house','name':'합성 가구','members':[member]}
            elif path=='/api/reports/nutrition':
                response={'household_id':'house','start_date':'2026-12-05','end_date':'2026-12-11','nutrition_totals':{},'members':[],
                          'history':{'household_id':'house','records':[] if writes else [record],'offset':0,'has_more':False}}
            elif path=='/api/private-data/deletion-preview':
                previews.append(route.request.post_data_json)
                response={'kind':'meal','target_id':record['record_id'],'counts':{'external_meals':1},
                          'confirmation_token':'synthetic-proof','notice':'선택한 가족의 외식만 삭제합니다.'}
            elif path=='/api/private-data/delete':
                writes.append(route.request.post_data_json);response={'deleted':True,'kind':'meal','target_id':record['record_id']}
            route.fulfill(status=200,content_type='application/json',body=json.dumps(response))
        page.route('**/*',bridge);page.goto('http://127.0.0.1/mobile#report')
        page.locator('.family-meals button').filter(has_text='합성 외식').click()
        page.get_by_role('button',name='합성 가족의 이 식사 삭제',exact=True).click()
        dialog=page.get_by_role('dialog',name='삭제 범위 확인')
        expect(dialog.get_by_role('button',name='최종 삭제',exact=True)).to_be_disabled()
        assert previews==[{'kind':'meal','target_id':record['record_id'],'member_id':'person'}]
        dialog.get_by_role('checkbox',name='삭제 범위를 확인했고 삭제에 동의합니다').check()
        dialog.get_by_role('button',name='최종 삭제',exact=True).click()
        expect(page.locator('.family-meals button').filter(has_text='합성 외식')).to_have_count(0)
        assert writes==[{'confirmation_token':'synthetic-proof','confirmed':True}]
        assert errors==[]
        browser.close()
