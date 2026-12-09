"""Disposable PostgreSQL HTTP/RLS/concurrent claim checks, synthetic data only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import os
from pathlib import Path

import pytest
from flask import Flask

from test_lg_kini_account_rls_postgres import isolated_accounts
from app.services.lg_kini_repository import Repository
from app.services.lg_kini_reminders import ReminderStore, evaluate, active
from modules.meal_record.meal_reminders import KST, MealKey, respond


@pytest.fixture(scope='module')
def services(isolated_accounts):
    import psycopg
    ids, connect = isolated_accounts
    root = Path(__file__).resolve().parents[1]
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL'], autocommit=True) as db:
        for filename in ('20261204005957_kini_app_runtime_permissions.sql','meal_reminder_access.candidate.sql'):
            db.execute((root/'deploy/lg-kini-greenfield'/filename).read_text(encoding='utf-8'))
    return ids, connect


def connection(services, index=0):
    ids, connect = services
    db = connect(); db.set_lg_scope(account_id=str(ids[index]))
    return db, Repository(db, str(ids[index]))


def test_concurrent_claims_one_intent_per_slot_and_other_household_hidden(services):
    now = datetime(2026,12,1,13,1,tzinfo=KST)
    config = {'draft':'hold','after_hours':'show'}
    def claim(_):
        db, repo = connection(services)
        try:
            with db:
                value = evaluate(repo, config, now=now)
                assert value.hold_reason is None
            return len(value.intents)
        finally:
            db.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(claim, range(2))) == 2  # breakfast+lunch once each
    db, repo = connection(services, 1)
    try:
        assert active(repo, config, now=now) == []
        with pytest.raises(PermissionError):
            ReminderStore(repo,draft_policy='hold').members(str(services[0][0]))
        assert not db.execute("SELECT id FROM kini_private.operation_logs WHERE account_id=?",(str(services[0][0]),)).fetchall()
    finally:
        db.close()


def test_snooze_cas_stale_attempt_and_decline(services):
    db, repo = connection(services)
    now = datetime(2026,12,1,13,2,tzinfo=KST)
    try:
        store = ReminderStore(repo,draft_policy='hold')
        mid = repo.members()[0]['id']; key = MealKey(repo.account_id,mid,now.date(),'lunch')
        with db:
            assert respond(store,key,'later',attempt=1,now=now).accepted
        assert not evaluate(repo,{'draft':'hold'},now=datetime(2026,12,1,13,31,tzinfo=KST)).intents
        with db:
            assert len(evaluate(repo,{'draft':'hold'},now=datetime(2026,12,1,13,32,tzinfo=KST)).intents) == 1
            assert respond(store,key,'decline',attempt=1,now=now).reason == 'stale_response'
            assert respond(store,key,'decline',attempt=2,now=now).accepted
            assert len(evaluate(repo,{'draft':'hold'},now=now).intents) == 0
    finally:
        db.close()


@pytest.fixture
def http(services,monkeypatch):
    from app.services import lg_kini_api
    monkeypatch.setenv('KINI_SESSION_SECRET','isolated-meal-services-secret-at-least-32')
    monkeypatch.setattr(lg_kini_api,'open_db',services[1])
    app=Flask('meal_services'); app.register_blueprint(lg_kini_api.api); app.testing=True
    client=app.test_client()
    result=client.post('/api/auth/login',json={'login_name':'rls-family-0','password':'isolated-only-password'})
    return client, {'Authorization':'Bearer '+result.json['access_token']}


def test_http_disabled_auth_and_period_report_read_only(http,services,monkeypatch):
    client, headers=http
    assert client.get('/api/meal-reminders').status_code == 401
    assert client.get('/api/meal-reminders',headers=headers).json['enabled'] is False
    db,repo=connection(services)
    try: mid=repo.members()[0]['id']
    finally: db.close()
    monkeypatch.setenv('KINI_PERIOD_REPORTS_ENABLED','1')
    path='/api/reports/period/weekly'
    value=client.get(path,query_string={'member_id':mid},headers=headers)
    assert value.status_code == 200, value.json
    assert value.headers['Cache-Control']=='no-store'
    assert value.json['persisted'] is False
    assert value.json['reports'][0]['estimate_policy'] == 'reference'
    assert value.json['reports'][0]['diagnosis'] is False
    assert client.get(path,query_string={'member_id':mid,'estimate_policy':'guess'},headers=headers).status_code == 400
    assert client.get(path,query_string={'member_id':mid,'household_id':str(services[0][1])},headers=headers).status_code == 403
    db,repo=connection(services,1)
    try: other=repo.members()[0]['id']
    finally: db.close()
    assert client.get(path,query_string={'member_id':other},headers=headers).status_code == 403


def test_http_not_eaten_atomic_and_replay_safe(http,services,monkeypatch):
    from app.services.meal_reporting import kst_today
    client,headers=http
    for key,value in {'KINI_MEAL_REMINDERS_ENABLED':'1','KINI_REMINDER_DRAFT_POLICY':'hold',
                      'KINI_REMINDER_AFTER_HOURS':'show','KINI_REMINDER_PRESENTATION':'individual'}.items():
        monkeypatch.setenv(key,value)
    today=kst_today(); now=datetime.combine(today,datetime.min.time().replace(hour=13),tzinfo=KST)
    db,repo=connection(services)
    try:
        mid=repo.members()[0]['id']
        with db:
            evaluate(repo,{'draft':'hold'},now=now)
    finally: db.close()
    reminders=client.get('/api/meal-reminders',headers=headers)
    assert reminders.status_code == 200
    data={'member_id':mid,'meal_date':str(today),'meal_slot':'lunch','attempt':1,'action':'not_eaten'}
    value=client.post('/api/meal-reminders/respond',headers=headers,json=data)
    assert value.status_code == 200,value.json
    assert client.post('/api/meal-reminders/respond',headers=headers,json=data).status_code == 409
    db,repo=connection(services)
    try:
        rows=repo.meals(str(today),str(today))
        assert len(rows)==1 and rows[0]['status']=='skipped' and rows[0]['items']==[]
    finally: db.close()


def test_draft_hold_does_not_resolve_or_create_notification(services):
    import psycopg
    from uuid import uuid4
    day=date(2026,12,2)
    db,repo=connection(services)
    try: mid=repo.members()[0]['id']; account=repo.account_id
    finally: db.close()
    with psycopg.connect(os.environ['KINI_ACCOUNT_RLS_TEST_ADMIN_URL']) as admin:
        admin.execute("""INSERT INTO kini_private.meals(id,account_id,member_id,meal_date,meal_slot,status,items)
            VALUES (%s,%s,%s,%s,'lunch','draft','[]')""",(uuid4(),account,mid,day))
    db,repo=connection(services)
    try:
        with db:
            result=evaluate(repo,{'draft':'hold'},now=datetime(2026,12,2,13,1,tzinfo=KST))
        lunch=next(d for d in result.decisions if d.key.meal_slot=='lunch')
        assert (lunch.outcome,lunch.reason)==('hold','draft_in_progress')
        assert ReminderStore(repo,draft_policy='hold').get_reminder(lunch.key) is None
    finally: db.close()


def test_maintenance_dry_run_rolls_back_claims_apply_is_explicit_and_idempotent(services,monkeypatch,tmp_path,capsys):
    from scripts import run_meal_maintenance as maintenance
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return datetime(2026,12,3,13,1,tzinfo=KST).astimezone(tz)
    monkeypatch.setattr(maintenance,'datetime',Clock)
    monkeypatch.setattr(maintenance,'open_db',services[1])
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    monkeypatch.setenv('KINI_MEAL_REMINDERS_ENABLED','1')
    accounts=tmp_path/'synthetic-accounts.txt'
    accounts.write_text(str(services[0][0])+'\n',encoding='utf-8')
    args=['reminders','--accounts-file',str(accounts)]
    assert maintenance.main(args)==0
    assert '"changed": 2' in capsys.readouterr().out
    db,repo=connection(services)
    try:
        assert ReminderStore(repo,draft_policy='hold').list_reminders(repo.account_id,date(2026,12,3))==[]
    finally: db.close()
    assert maintenance.main(args+['--apply'])==0
    assert '"changed": 2' in capsys.readouterr().out
    assert maintenance.main(args+['--apply'])==0
    output=capsys.readouterr().out
    assert '"changed": 0' in output
    assert str(services[0][0]) not in output


def test_mobile_chrome_period_reports_and_reminder_recording(services, monkeypatch, tmp_path):
    from threading import Thread
    from flask import render_template
    from werkzeug.serving import make_server
    from playwright.sync_api import sync_playwright
    from app.services import lg_kini_api
    for key,value in {'KINI_MEAL_REMINDERS_ENABLED':'1','KINI_REMINDER_DRAFT_POLICY':'hold',
                      'KINI_REMINDER_AFTER_HOURS':'show','KINI_REMINDER_PRESENTATION':'individual',
                      'KINI_PERIOD_REPORTS_ENABLED':'1',
                      'KINI_SESSION_SECRET':'isolated-meal-services-secret-at-least-32'}.items():
        monkeypatch.setenv(key,value)
    monkeypatch.setattr(lg_kini_api,'open_db',services[1])
    root=Path(__file__).resolve().parents[1]
    app=Flask('meal_service_browser',static_folder=str(root/'app/static'),
              template_folder=str(root/'app/templates'))
    app.register_blueprint(lg_kini_api.api)
    @app.get('/mobile')
    def screen():
        page=render_template('index.html',device_mode='mobile')
        return page.replace('<head>','<head><script>window.KINI_DB_CONTRACT="lg_kini_v2";</script>',1)
    server=make_server('127.0.0.1',0,app,threaded=True)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe',headless=True)
            page=browser.new_page(viewport={'width':390,'height':844})
            page.set_default_timeout(15000); errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}/mobile?demo_login=1')
            page.get_by_label('로그인 이름',exact=True).fill('rls-family-0')
            page.get_by_label('비밀번호',exact=True).fill('isolated-only-password')
            page.get_by_role('button',name='로그인',exact=True).click()
            page.get_by_role('button',name='식사 알림 확인',exact=True).click()
            dialog=page.get_by_role('dialog')
            dialog.get_by_role('button',name='기록하기',exact=True).first.click()
            page.get_by_label('먹은 메뉴',exact=True).fill('합성 검수 식사')
            page.get_by_label('먹은 양 (인분)',exact=True).fill('0.5')
            dialog.get_by_role('button',name='식사 기록 저장',exact=True).click()
            page.locator('body[aria-busy=false]').wait_for()
            page.locator('[data-view-link=report]:visible').first.click()
            page.get_by_role('group',name='영양 현황 대상').get_by_role('button',name='Synthetic member 0',exact=True).click()
            for label in ('지난주 보고서','지난달 보고서'):
                page.get_by_role('button',name=label,exact=True).click()
                dialog.wait_for()
                assert '기록된 날 기준' in dialog.inner_text()
                assert 'AI 추정 포함' not in dialog.inner_text()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(tmp_path/(label+'.png')),full_page=True,animations='disabled')
                page.keyboard.press('Escape')
            assert not errors,errors
            browser.close()
    finally:
        server.shutdown();thread.join(timeout=5)
