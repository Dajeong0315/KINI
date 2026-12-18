"""Operational outside-meal API: all data and analyzers are synthetic."""
import base64
import json
from uuid import uuid4

import pytest

from test_lg_kini_contract import db, http, ACCOUNT, OTHER, PERSON
from app.meal_record.meal_analysis import FakeMealAnalyzer
from app.services import lg_kini_external_meals as module


def test_outside_detail_does_not_include_later_home_cooked_side():
    from datetime import date, datetime
    from app.services.lg_kini_catalog_meals import external_records

    class LinkedMeal:
        def execute(self, sql, params):
            if 'FROM kini_private.external_meals' in sql:
                return [{'id':str(uuid4()),'menu_name':'외식','meal_date':date.today(),'meal_slot':'dinner',
                         'created_at':datetime.now(),'input_method':'manual','food_reference':{},
                         'people':[{'id':PERSON,'name':'엄마','intake':{'meal_record_id':'ME-1'}}]}]
            assert 'FROM kini_private.meals' in sql and params == (ACCOUNT, PERSON, 'ME-1')
            return self

        def fetchone(self):
            return {'status':'confirmed','items':[
                {'quantity':1,'nutrition':{'energy_kcal':{'amount':420,'status':'calculated'}}},
                {'quantity':.5,'cooking_session_id':str(uuid4()),
                 'nutrition':{'energy_kcal':{'amount':80,'status':'calculated'}}}]}

    detail, = external_records(LinkedMeal(), ACCOUNT, available=True)
    assert detail['items'][0]['servings'] == 1
    assert detail['nutrition_totals']['energy_kcal'] == 420


def test_food_basis_estimate_preserves_nutrients_and_is_not_a_nutrient():
    from app.services.lg_kini_external_nutrition import food_view, calculate_intake

    row = dict(external_id="food", release_id="release", source_code="mfds_food_csv",
               name="쌀밥", category="밥류", basis_amount=100, basis_unit="g",
               energy_kcal=150, nutrition={"dietary_fiber_g": 1.5})
    original = food_view(row)
    assert not original.get("basis_estimated")
    row["nutrition"]["basis_estimate"] = "100ml_as_100g"
    estimated = food_view(row)
    assert estimated == {**original, "basis_estimated": True}
    intake = calculate_intake(estimated, 200, "estimated")
    assert intake["unit"] == "g"
    assert intake["nutrition"]["energy_kcal"] == 300
    assert intake["nutrition"]["fiber_g"] == 3


def body(**changes):
    return {'household_id':ACCOUNT,'meal_date':'2026-12-01','meal_slot':'lunch',
            'participant_ids':[PERSON], **changes}


def save_body(**changes):
    return body(**{'request_id':str(uuid4()),'menu_name':'샐러드','confirmed':True,
        'portions':[{'member_id':PERSON,'quantity':1}],**changes})


def test_manual_confirm_save_replay_conflict_and_recovery(http,db):
    client,headers = http
    data = save_body()
    assert client.post('/api/external-meals',json={**data,'confirmed':False},headers=headers).status_code == 400
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0] == 0
    first = client.post('/api/external-meals',json=data,headers=headers)
    assert first.status_code == 200
    assert first.json['status'] == 'saved'
    repeated = client.post('/api/external-meals',json=data,headers=headers)
    assert repeated.json['record_ids'] == first.json['record_ids']
    assert client.post('/api/external-meals',json={**data,'menu_name':'다른 메뉴'},headers=headers).status_code == 409
    assert client.get('/api/external-meals/'+data['request_id'],headers=headers).json['record_ids'] == first.json['record_ids']
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0] == 1
    stored = json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])[0]
    assert stored['nutrition']['energy_kcal']['amount'] is None
    assert client.post('/api/external-meals',json=save_body(),headers=headers).status_code == 409


def test_participant_order_does_not_change_idempotent_content(http,db):
    client,headers = http
    second = str(uuid4())
    db.execute('INSERT INTO kini_private.members(id,account_id,name,age) VALUES (?,?,?,?)',(second,ACCOUNT,'Synthetic second',30))
    db.connection.commit()
    data = save_body(participant_ids=[PERSON,second],portions=[{'member_id':PERSON,'quantity':1},{'member_id':second,'quantity':0.5}])
    first = client.post('/api/external-meals',json=data,headers=headers)
    assert first.status_code == 200
    reordered = {**data,'participant_ids':list(reversed(data['participant_ids'])),'portions':list(reversed(data['portions']))}
    replay = client.post('/api/external-meals',json=reordered,headers=headers)
    assert replay.status_code == 200
    assert replay.json['record_ids'] == first.json['record_ids']


def test_manual_save_uses_compact_meal_contract(http,db,monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v1')
    client,headers=http
    response=client.post('/api/external-meals',json=save_body(),headers=headers)
    assert response.status_code==200
    row=db.execute('SELECT items FROM kini_private.meals WHERE id=?',
                   (response.json['record_ids'][0],)).fetchone()
    item=json.loads(row['items'])[0]
    assert set(item)=={'name','quantity','entry_type','cooking_session_id','recipe_id','nutrition','ingredients'}
    assert len(item['nutrition'])==7
    assert all(fact=={'amount':None,'status':'UNKNOWN'} for fact in item['nutrition'].values())


def test_text_analysis_is_review_only_and_estimates_are_not_verified(http,db):
    client,headers = http
    client.application.config['EXTERNAL_MEAL_TEST_ANALYZER'] = FakeMealAnalyzer()
    result = client.post('/api/external-meals/analyze',json=body(text='샐러드',analysis_consent=True),headers=headers)
    assert result.status_code == 200
    assert result.json['saved'] is False
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0] == 0
    data = save_body(menu_name=result.json['menu_name'],analysis_token=result.json['analysis_token'])
    assert client.post('/api/external-meals',json=data,headers=headers).status_code == 200
    item = json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])[0]
    assert item['nutrition']['energy_kcal']['status'] == 'pending'
    assert item['nutrition']['energy_kcal']['amount'] is None
    assert item['nutrition']['energy_kcal']['estimate']['amount'] == 150
    assert item['extra_nutrition']['fiber_g']['estimate']['amount'] == 4
    # Review tokens use a distinct salt and cannot authenticate a request.
    assert client.get('/api/members',headers={'Authorization':'Bearer '+result.json['analysis_token']}).status_code == 401


def test_cross_household_and_participants_denied_before_analysis_or_save(http,db):
    client,headers = http
    class MustNotRun:
        def analyze(self,*args):
            pytest.fail('Unauthorized analysis')
    client.application.config['EXTERNAL_MEAL_TEST_ANALYZER'] = MustNotRun()
    for data in [body(household_id=OTHER,text='샐러드',analysis_consent=True),
                 body(participant_ids=[str(uuid4())],text='샐러드',analysis_consent=True)]:
        assert client.post('/api/external-meals/analyze',json=data,headers=headers).status_code == 403
    assert client.post('/api/external-meals',json=save_body(household_id=OTHER),headers=headers).status_code == 403
    assert client.post('/api/external-meals',json=save_body()).status_code == 401
    assert client.get('/api/external-meals/'+str(uuid4()),headers=headers).status_code == 404


def test_local_catalog_requires_opt_in_and_shares_a_limited_budget(http, monkeypatch, tmp_path):
    from io import BytesIO

    client, headers = http
    for key, value in {
        'KINI_B_AI_MODE': 'rules-only', 'KINI_DB_CONTRACT': 'lg_kini_v2',
        'KINI_B_EXTERNAL_APPROVED': '1', 'KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED': '1',
        'OPENAI_API_KEY': 'synthetic', 'OPENAI_MEAL_ANALYSIS_MODEL': 'gpt-6-luna',
        'KINI_OPENAI_BUDGET_FILE': str(tmp_path / 'budget.db'),
        'KINI_OPENAI_BUDGET_MODE': 'limited', 'KINI_OPENAI_TEST_MAX_USD': '1',
        'KINI_OPENAI_TEST_MAX_CALLS': '2',
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv('KINI_LOCAL_MEAL_CATALOG_AI', raising=False)
    assert module.catalog_ai() is None
    monkeypatch.setenv('KINI_LOCAL_MEAL_CATALOG_AI', '1')
    assert not module.external_analysis_enabled()
    calls = []

    def recognize(request, timeout):
        job = json.loads(request.data)
        assert job['store'] is False and timeout < 20
        assert job['reasoning'] == {'effort': 'none'}
        calls.append(job['text']['format']['name'])
        answer = {'menu_name': '바나나'} if calls[-1] == 'meal_name' else {'amount': 120}
        return BytesIO(json.dumps({'status': 'completed', 'output': [{'type': 'message', 'content': [
            {'type': 'output_text', 'text': json.dumps(answer)}]}]}).encode())

    monkeypatch.setattr(module.catalog, 'urlopen', recognize)
    def identify():
        return client.post('/api/external-meals/catalog/identify', headers=headers,
                           content_type='image/jpeg', data=b'\xff\xd8\xfftest\xff\xd9')

    assert identify().json == {'menu_name': '바나나'}
    food = {'name': '바나나', 'basis_unit': 'g'}
    assert module.catalog.suggest_portion(food, module.catalog_ai()) == 120
    assert identify().status_code == 429
    assert module.catalog.suggest_portion(food, module.catalog_ai()) is None
    assert calls == ['meal_name', 'portion_amount']
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'unlimited')
    assert module.catalog_ai() is None
    monkeypatch.setenv('KINI_OPENAI_BUDGET_MODE', 'limited')
    monkeypatch.setenv('KINI_B_EXTERNAL_APPROVED', '0')
    assert identify().status_code == 503


def test_photo_validation_and_metadata_removal(http,db):
    client,headers = http
    class Inspect(FakeMealAnalyzer):
        def analyze(self,data,meal_input):
            assert b'secret' not in meal_input.image_bytes
            assert set(data) == {'food_description','has_photo','caution_codes','allergens_to_check'}
            return super().analyze(data,meal_input)
    client.application.config['EXTERNAL_MEAL_TEST_ANALYZER'] = Inspect()
    photo = base64.b64encode(b'\xff\xd8\xff\xe1\x00\x08secret\xff\xda\x00\x02pixels\xff\xd9').decode()
    response = client.post('/api/external-meals/identify',json=body(text='샐러드',photo_base64=photo,analysis_consent=True),headers=headers)
    assert response.status_code == 200
    claims = module.ticket_signer().loads(response.json['analysis_token'])
    assert 'photo_base64' not in claims and 'text' not in claims
    assert client.post('/api/external-meals/identify',json=body(text='샐러드',analysis_consent=True),headers=headers).status_code == 400
    assert client.post('/api/external-meals/analyze',json=body(photo_base64='bad!',analysis_consent=True),headers=headers).status_code == 400


def test_explicit_opt_in_and_confirmation_cannot_be_bypassed(http,db,monkeypatch):
    client,headers = http
    monkeypatch.delenv('KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED',raising=False)
    assert client.post('/api/external-meals/analyze',json=body(text='샐러드',analysis_consent=True),headers=headers).status_code == 503
    assert client.post('/api/external-meals/analyze',json=body(text='샐러드'),headers=headers).status_code == 400
    assert client.post('/api/external-meals',json={**save_body(),'nutrition':{'energy_kcal':100}},headers=headers).status_code == 400
    assert client.post('/api/external-meals',json={**save_body(),'confirmed':'true'},headers=headers).status_code == 400
    assert client.post('/api/external-meals',json=save_body(portions=[{'member_id':PERSON,'quantity':True}]),headers=headers).status_code == 400


def test_lost_save_response_can_be_queried_and_retried(http,db,monkeypatch):
    client,headers = http
    original = module.ScopedMealStore.save
    def lost(self,*args):
        original(self,*args)
        raise module.intake.MealSaveUnknown('synthetic response loss')
    monkeypatch.setattr(module.ScopedMealStore,'save',lost)
    data = save_body()
    response = client.post('/api/external-meals',json=data,headers=headers)
    assert response.status_code == 503 and response.json['status'] == 'checking'
    assert client.get(response.json['recovery_url'],headers=headers).json['status'] == 'saved'
    monkeypatch.setattr(module.ScopedMealStore,'save',original)
    assert client.post('/api/external-meals',json=data,headers=headers).status_code == 200
    assert db.execute('SELECT count(*) FROM kini_private.meals').fetchone()[0] == 1


def test_review_ticket_cannot_change_context_or_be_forged(http,db):
    client,headers = http
    client.application.config['EXTERNAL_MEAL_TEST_ANALYZER'] = FakeMealAnalyzer()
    result = client.post('/api/external-meals/analyze',json=body(text='샐러드',analysis_consent=True),headers=headers)
    data = save_body(analysis_token=result.json['analysis_token'])
    assert client.post('/api/external-meals',json={**data,'meal_slot':'dinner'},headers=headers).status_code == 403
    assert client.post('/api/external-meals',json={**data,'analysis_token':'forged'},headers=headers).status_code == 400
    # A corrected menu may be saved, but the old food's estimates must be discarded.
    assert client.post('/api/external-meals',json={**data,'menu_name':'수정한 음식'},headers=headers).status_code == 200
    item = json.loads(db.execute('SELECT items FROM kini_private.meals').fetchone()[0])[0]
    assert 'estimate' not in item['nutrition']['energy_kcal']


def test_real_analyzer_reserves_budget_before_http_and_fails_closed(monkeypatch):
    from app.services.ai import call_budget
    from app.services.ai.openai_client import OpenAIClientError
    from app.meal_record import meal_analysis
    calls = []
    for key,value in {'KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED':'1','KINI_B_EXTERNAL_APPROVED':'1',
                      'KINI_B_AI_MODE':'real','OPENAI_API_KEY':'synthetic-test-key',
                      'OPENAI_MEAL_ANALYSIS_MODEL':'gpt-6-luna'}.items():
        monkeypatch.setenv(key,value)
    monkeypatch.setattr(call_budget,'reserve',lambda *args:calls.append(('reserve',args)))
    monkeypatch.setattr(meal_analysis.HttpOpenAIMealAnalyzer,'analyze',lambda *args:calls.append(('http',None)))
    prepared = meal_analysis.prepare_input('샐러드')
    module.BudgetedMealAnalyzer().analyze({},prepared)
    assert [c[0] for c in calls] == ['reserve','http']
    def denied(*args):
        raise OpenAIClientError('synthetic budget denial')
    monkeypatch.setattr(call_budget,'reserve',denied)
    with pytest.raises(meal_analysis.MealAnalysisError):
        module.BudgetedMealAnalyzer().analyze({},prepared)
    assert len(calls) == 2


def test_operational_route_map_registers_external_contract():
    from app.services.lg_kini_api import permitted_route
    for path in ('/api/external-meals','/api/external-meals/analyze','/api/external-meals/identify'):
        assert permitted_route('POST',path)
    assert permitted_route('GET','/api/external-meals/'+str(uuid4()))
    assert permitted_route('GET','/api/data-quality/readiness')


def test_b_dispatch_keeps_photo_exception_scoped_to_analysis(monkeypatch):
    from app import b_runtime
    captured = []
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    monkeypatch.setattr(b_runtime,'settings',lambda:('rules-only','synthetic',15))
    monkeypatch.setattr(b_runtime,'bounded',lambda *args:(captured.append(args) or ({'stub':True},200)))
    client = b_runtime.create_app().test_client()
    for path in ('/api/external-meals/analyze','/api/external-meals/identify'):
        assert client.post(path,data=b'x'*20000,content_type='application/json').status_code == 200
    assert len(captured) == 2
    assert client.post('/api/external-meals',data=b'x'*20000,content_type='application/json').status_code == 413
    assert client.post('/api/external-meals/analyze',data=b'x'*(2*1024*1024+1),content_type='application/json').status_code == 413
