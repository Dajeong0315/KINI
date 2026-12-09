"""Synthetic local DB and parser only; no server/model connections."""
from contextlib import closing
import json
import pytest

from app.services.recommendation_repository import open_db
from app.services.local_identity import create_account, login


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setenv('KINI_DB_BACKEND','sqlite')
    monkeypatch.setenv('KINI_DB_PATH',str(tmp_path/'synthetic.sqlite3'))
    monkeypatch.setenv('KINI_SEED_DEMO','1')
    from app.main import app
    monkeypatch.setitem(app.config,'B_REFINEMENT_PARSER',lambda *_:dict(clarification='none',cook_time_limit_minutes=20))
    with closing(open_db()) as db, db:
        create_account(db,'refine-owner','synthetic-password',1)
        token=login(db,'refine-owner','synthetic-password',1)
        db.execute("INSERT INTO households(id,name) VALUES (2,'other household')")
        conditions=dict(household_id=1,participant_ids=[1],meal_type='dinner',cook_time_limit_minutes=30)
        own=db.execute("INSERT INTO recommendation_requests(household_id,request_json,result_json) VALUES (1,?,'{}')",(json.dumps(conditions),)).lastrowid
        foreign=db.execute("INSERT INTO recommendation_requests(household_id,request_json,result_json) VALUES (2,?,'{}')",(json.dumps({**conditions,'household_id':2}),)).lastrowid
    return app,app.test_client(),{'Authorization':'Bearer '+token},own,foreign


def test_auth_scope_and_transient_draft(scenario):
    app,client,headers,own,foreign=scenario
    path='/api/recommendations/refine'
    assert client.post(path,json=dict(request_id=own,text='20분')).status_code==401
    assert client.post(path,headers=headers,json=dict(request_id=foreign,text='20분')).status_code==403
    with closing(open_db()) as db: before=list(db.iterdump())
    response=client.post(path,headers=headers,json=dict(request_id=own,text='20분'))
    assert response.status_code==200 and response.json['conditions']['cook_time_limit_minutes']==20
    assert response.json['source_request_id']==own
    with closing(open_db()) as db: assert list(db.iterdump())==before


def test_parser_failure_and_oversized_history_preserve_old_request(scenario,monkeypatch):
    app,client,headers,own,_=scenario
    def timeout(*_): raise TimeoutError('private provider text')
    monkeypatch.setitem(app.config,'B_REFINEMENT_PARSER',timeout)
    response=client.post('/api/recommendations/refine',headers=headers,json=dict(request_id=own,text='다시'))
    assert response.status_code==503 and 'private provider text' not in response.text
    assert client.post('/api/recommendations/refine',headers=headers,
        json=dict(request_id=own,text='다시',prior_turns=['x'*1001])).status_code==400


def test_followup_ingredient_and_fiber_preserve_time_without_saving(scenario,monkeypatch):
    from app.services import recommendation_refinement as module
    app,client,headers,own,_=scenario
    monkeypatch.delitem(app.config,'B_REFINEMENT_PARSER')
    monkeypatch.setattr(module,'local_intent',lambda *_:pytest.fail('Unnecessary model request'))
    with closing(open_db()) as db: before=list(db.iterdump())
    pending=None
    turns=[]
    for text in ['조리 시간은 20분으로 해줘','브로콜리 먹고 싶어','식이섬유가 더 많은 메뉴를 추천해줘요']:
        body=dict(request_id=own,text=text,prior_turns=turns)
        if pending is not None: body['pending_conditions']=pending
        response=client.post('/api/recommendations/refine',headers=headers,json=body)
        assert response.status_code==200
        assert response.json['status']=='conditions_proposed'
        pending=response.json['conditions']
        assert pending['cook_time_limit_minutes']==20
        assert pending['household_id']==1 and pending['participant_ids']==[1]
        turns.append(text)
    assert pending['required_ingredients']==['브로콜리']
    assert pending['nutrition_focus']==['higher_fiber']
    repeated=client.post('/api/recommendations/refine',headers=headers,json=dict(
        request_id=own,text='식이섬유도 많은 메뉴를 추천해줘',prior_turns=turns,pending_conditions=pending))
    assert repeated.status_code==200 and repeated.json['status']=='conditions_proposed'
    assert repeated.json['conditions']==pending and repeated.json['changed_fields']==[]
    assert '이미 반영' in repeated.json['message']
    with closing(open_db()) as db: assert list(db.iterdump())==before


def test_voice_transcription_scopes_before_model_and_never_writes_audio_or_db(scenario,monkeypatch):
    app,client,headers,own,foreign=scenario
    calls=[]
    monkeypatch.setitem(app.config,'B_STT_TRANSCRIBER',lambda data:(calls.append(data) or '두부는 꼭 넣고 20분 안에'))
    path='/api/recommendations/transcribe'
    assert client.post(path+f'?request_id={own}',data=b'audio',content_type='audio/webm').status_code==401
    assert client.post(path+f'?request_id={foreign}',headers=headers,data=b'audio',content_type='audio/webm').status_code==403
    assert calls==[]
    with closing(open_db()) as db: before=list(db.iterdump())
    response=client.post(path+f'?request_id={own}',headers=headers,data=b'synthetic audio',content_type='audio/webm;codecs=opus')
    assert response.status_code==200 and response.json['source_request_id']==own
    assert response.json['transcript']=='두부는 꼭 넣고 20분 안에'
    assert calls==[b'synthetic audio']
    with closing(open_db()) as db: assert list(db.iterdump())==before


@pytest.mark.parametrize('body,mime,status',[(b'audio','text/plain',400),(b'x'*(2*1024*1024+1),'audio/webm',413),(b'','audio/webm',413)],ids=['wrong-type','too-large','empty'])
def test_invalid_voice_input_never_calls_transcriber(scenario,monkeypatch,body,mime,status):
    app,client,headers,own,_=scenario
    monkeypatch.setitem(app.config,'B_STT_TRANSCRIBER',lambda *_:pytest.fail('unexpected transcription'))
    assert client.post(f'/api/recommendations/transcribe?request_id={own}',headers=headers,
        data=body,content_type=mime).status_code==status


def test_voice_timeout_is_sanitized_and_keeps_the_source_request(scenario,monkeypatch):
    app,client,headers,own,_=scenario
    def timeout(_): raise TimeoutError('sensitive audio provider detail')
    monkeypatch.setitem(app.config,'B_STT_TRANSCRIBER',timeout)
    response=client.post(f'/api/recommendations/transcribe?request_id={own}',headers=headers,data=b'audio',content_type='audio/wav')
    assert response.status_code==504 and 'sensitive audio' not in response.text
    with closing(open_db()) as db:
        assert db.execute('SELECT COUNT(*) FROM recommendation_requests').fetchone()[0]==2


def test_external_dialogue_opt_in_is_required_before_interpretation(scenario,monkeypatch):
    app,client,headers,own,_=scenario
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    seen=[]
    monkeypatch.setitem(app.config,'B_REFINEMENT_PARSER',lambda *args:(seen.append(args) or dict(clarification='none',cook_time_limit_minutes=20)))
    body=dict(request_id=own,text='조리시간 20분으로 해줘')
    denied=client.post('/api/recommendations/refine',headers=headers,json=body)
    assert denied.status_code==403 and denied.json['code']=='dialogue_consent_required' and seen==[]
    accepted=client.post('/api/recommendations/refine',headers=headers,json={**body,'external_dialogue_consent':True})
    assert accepted.status_code==200 and accepted.json['conditions']['cook_time_limit_minutes']==20
    assert len(seen)==1
