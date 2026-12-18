"""Real PostgreSQL rehearsal, ONLY an owned disposable Docker container.

Opt in with KINI_RUN_VOICE_DB_TESTS=1; never accepts an external DB URL.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
import re
from pathlib import Path
import subprocess
import threading
import time
from uuid import uuid4

import pytest
from flask import Flask

from app.services.lg_kini_api import api, Conditions, signer
from app.services.lg_kini_repository import Repository
from app.services.postgres_repository import PostgresConnection, hybrid_row
from app.services.recommendation_conversations import Conversations, ConversationError, NOTICE

pytestmark=pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS')!='1',reason='owned disposable PostgreSQL opt-in')
ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def pg():
    import psycopg
    cid=subprocess.check_output(['docker','run','--detach','--rm','--tmpfs','/var/lib/postgresql/data:rw',
        '-p','127.0.0.1::5432','-e','POSTGRES_HOST_AUTH_METHOD=trust','postgres:16-alpine'],text=True).strip()
    try:
        port=json.loads(subprocess.check_output(['docker','inspect',cid],text=True))[0]['NetworkSettings']['Ports']['5432/tcp'][0]['HostPort']
        dsn=f'host=127.0.0.1 port={port} user=postgres dbname=postgres connect_timeout=2'
        for _ in range(40):
            try:
                admin=psycopg.connect(dsn,autocommit=True,row_factory=hybrid_row);break
            except psycopg.OperationalError: time.sleep(.25)
        else: raise RuntimeError('Disposable database not ready')
        with admin:
            admin.execute('CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN; CREATE ROLE service_role NOLOGIN; CREATE ROLE kini_app NOLOGIN NOBYPASSRLS;')
            for path,transaction in [
                ('deploy/lg-kini-greenfield/20261203060210_kini_greenfield.sql',True),
                ('deploy/lg-kini-greenfield/20261203120000_kini_app_access.sql',False),
                ('deploy/lg-kini-greenfield/20261204005957_kini_app_runtime_permissions.sql',False),
                ('docs/02_기술문서/96_추천_음성대화_DB_설계.sql',False)]:
                sql=(ROOT/path).read_text(encoding='utf-8')
                admin.execute('BEGIN;'+sql+'COMMIT;' if transaction else sql,prepare=False)
            # Current voice guards are tested verbatim; the surrounding historical
            # catalog fixture remains UUID/legacy to retain its business-row tests.
            current=(ROOT/'app/db/compact_v2_contract.sql').read_text(encoding='utf-8')
            pattern=r'CREATE OR REPLACE FUNCTION kini_private\.(compact_json_keys|voice_condition_keys_valid|guard_voice_record)\b.*?\bAS\s+(\$[A-Za-z_]*\$)(.*?)\2\s*;'
            functions=list(re.finditer(pattern,current,re.S|re.I))
            assert {item.group(1) for item in functions}=={'compact_json_keys','voice_condition_keys_valid','guard_voice_record'}
            for item in functions:admin.execute(item.group(0),prepare=False)
            admin.execute('REVOKE ALL ON FUNCTION kini_private.compact_json_keys(jsonb,text[]) FROM PUBLIC; GRANT EXECUTE ON FUNCTION kini_private.compact_json_keys(jsonb,text[]) TO kini_app;',prepare=False)
        def connect(role='kini_app'):
            raw=psycopg.connect(dsn,row_factory=hybrid_row)
            assert role in {'kini_app','kini_voice_retention','postgres'}
            raw.execute('SET ROLE '+role);raw.commit()
            return PostgresConnection(raw)
        yield dsn,connect
    finally:
        subprocess.run(['docker','rm','--force',cid],check=True,capture_output=True)


@pytest.fixture
def setup(pg,monkeypatch):
    import psycopg
    dsn,connect=pg
    account,other,person,rid=map(str,[uuid4(),uuid4(),uuid4(),uuid4()])
    conditions=Conditions.model_validate({'household_id':account,'participant_ids':[person],
        'meal_type':'dinner','purchase_allowed':True}).model_dump(mode='json')
    with psycopg.connect(dsn,autocommit=True) as db:
        for identifier in [account,other]:
            db.execute("INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name) VALUES (%s,%s,repeat('x',30),'synthetic')",(identifier,identifier))
        db.execute("INSERT INTO kini_private.members(id,account_id,name,age) VALUES (%s,%s,'synthetic',30)",(person,account))
        db.execute("INSERT INTO kini_private.recommendations(id,account_id,request_key,participant_ids,conditions,status,completed_at) VALUES (%s,%s,%s,%s::jsonb,%s::jsonb,'failed',clock_timestamp())",
            (rid,account,str(uuid4()),json.dumps([person]),json.dumps(conditions)))
    # Exercise the production voice snapshot codec while legacy catalog rows
    # keep their original schema, IDs and unrelated integrity constraints.
    monkeypatch.setattr('app.services.recommendation_conversations.compact_storage',lambda:True)
    monkeypatch.setenv('KINI_DB_CONTRACT','lg_kini_v2')
    monkeypatch.setenv('KINI_SESSION_SECRET','synthetic-voice-test-secret-at-least-32')
    monkeypatch.setenv('KINI_VOICE_TEXT_STORAGE','1');monkeypatch.setenv('KINI_VOICE_RETENTION_READY','1')
    import app.services.lg_kini_api as module
    monkeypatch.setattr(module,'open_db',connect)
    app=Flask(__name__);app.register_blueprint(api);app.testing=True
    token=signer().dumps({'account_id':account,'auth_version':1})
    headers={'Authorization':'Bearer '+token}
    def service(who=account,**kwargs):
        db=connect();db.set_lg_scope(account_id=who)
        return Conversations(Repository(db,who),Conditions,**kwargs)
    return app,headers,account,other,rid,conditions,service,connect


def start(setup):
    app,headers,_,_,rid,*_=setup
    sid=str(uuid4())
    response=app.test_client().post('/api/recommendation-conversations',headers=headers,
        json={'session_id':sid,'request_id':rid,'storage_notice_version':NOTICE})
    assert response.status_code==201,response.json
    return sid


def turn(text,revision=0,**kwargs):
    return {'turn_id':str(uuid4()),'base_revision':revision,'action':'refine','text':text,'input_mode':'voice',**kwargs}


def post(setup,sid,data):
    return setup[0].test_client().post(f'/api/recommendation-conversations/{sid}/turns',headers=setup[1],json=data)


def test_storage_disabled_and_notice_required(setup,monkeypatch):
    app,headers,*_=setup
    monkeypatch.delenv('KINI_VOICE_RETENTION_READY')
    assert app.test_client().get('/api/recommendation-conversations',headers=headers).status_code==404
    monkeypatch.setenv('KINI_VOICE_RETENTION_READY','1')
    assert app.test_client().post('/api/recommendation-conversations',headers=headers,json={}).status_code==400
    assert app.test_client().get('/api/recommendation-conversations').status_code==401


def test_voice_egg_exclusion_and_no_shopping_carry_over_in_compact_draft(setup,monkeypatch):
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    monkeypatch.setattr('app.services.recommendation_refinement.local_intent',
                        lambda *_: pytest.fail('unexpected external request'))
    sid=start(setup)
    first=post(setup,sid,turn('계란 빼줘',external_dialogue_consent=True))
    assert first.status_code == 200
    assert first.json['conditions']['excluded_ingredients'] == ['계란']
    second=post(setup,sid,turn('부족한 재료 구매 가능 못해',1,external_dialogue_consent=True))
    assert second.status_code == 200
    assert second.json['conditions']['excluded_ingredients'] == ['계란']
    assert second.json['conditions']['purchase_allowed'] is False
    assert second.json['changed_fields'] == ['purchase_allowed']
    assert '계란 제외' in second.json['answer'] and '보유 재료 사용' in second.json['answer']


def test_server_accumulation_idempotency_history_and_delete(setup):
    sid=start(setup);first=turn('조리 시간은 20분으로 해줘')
    one=post(setup,sid,first);assert one.status_code==200,one.json
    assert one.json['conditions']['cook_time_limit_minutes']==20
    assert post(setup,sid,first).json==one.json
    assert post(setup,sid,{**first,'text':'30분으로 해줘'}).status_code==409
    assert post(setup,sid,turn('브로콜리 먹고 싶어',0)).status_code==409
    two=post(setup,sid,turn('브로콜리 먹고 싶어',1)).json
    assert two['conditions']['cook_time_limit_minutes']==20
    assert two['conditions']['featured_ingredients']==['브로콜리']
    three=post(setup,sid,turn('식이섬유도 많은 메뉴로 해줘',2)).json
    assert three['conditions']['nutrition_focus']==['higher_fiber']
    assert three['conditions']['featured_ingredients']==['브로콜리']
    client=setup[0].test_client();headers=setup[1]
    history=client.get(f'/api/recommendation-conversations/{sid}',headers=headers).json
    assert len(history['turns'])==3 and len(history['messages'])==6
    assert [m['sequence_no'] for m in history['messages']]==list(range(1,7))
    assert history['messages'][0]['expires_at']==history['messages'][1]['expires_at']
    assert client.get(f'/api/recommendation-conversations/{sid}?after_revision=2',headers=headers).json['turns'][0]['revision']==3
    assert client.delete(f'/api/recommendation-conversations/{sid}',headers=headers).json['deleted']
    with closing(setup[-1]()) as db:
        db.set_lg_scope(account_id=setup[2])
        assert db.execute('SELECT count(*) FROM kini_private.conversation_turns WHERE session_id=?',(sid,)).fetchone()[0]==0
        assert Repository(db,setup[2]).recommendation(setup[4])


def test_failed_and_clarification_keep_conditions_and_block_confirmation(setup):
    sid=start(setup)
    first=post(setup,sid,turn('20분으로 해줘')).json
    setup[0].config['B_REFINEMENT_PARSER']=lambda *args:{'clarification':'needs'}
    second=post(setup,sid,turn('별로야',1)).json
    assert second['conditions']==first['conditions'] and second['status']=='clarification_required'
    request=turn('응',2,action='confirm',confirmed_turn_id=first['turn_id'])
    assert post(setup,sid,request).status_code==409
    def failing(*args): raise TimeoutError()
    setup[0].config['B_REFINEMENT_PARSER']=failing
    third=post(setup,sid,turn('추가 요청',2)).json
    assert third['reason_code']=='interpretation_unavailable' and third['conditions']==first['conditions']


def test_soft_preferences_survive_compact_confirmation_but_stay_out_of_history_wire(setup,monkeypatch):
    sid=start(setup)
    calls=[]
    def execute(repo,conditions,*,request_key):
        calls.append(conditions)
        return repo.save_recommendation(conditions,{'status':'no_safe_recommendation','recommendations':[]},request_key=request_key)
    monkeypatch.setattr('app.services.lg_kini_api.publish_recommendation',execute)
    monkeypatch.setitem(setup[0].config,'B_REFINEMENT_PARSER',lambda *_:{
        'clarification':'none','excluded_ingredients':['계란'],'ranking_preferences':['mild']})
    first=post(setup,sid,turn('계란은 빼고 맵지 않은 메뉴로')).json
    assert '순한 맛' in first['answer'] and 'ranking_preferences' in first['changed_fields']
    setup[0].config.pop('B_REFINEMENT_PARSER')
    second=post(setup,sid,turn('20분으로 해줘',1)).json
    assert second['conditions']['ranking_preferences']==['mild']
    assert second['conditions']['excluded_ingredients']==['계란']
    assert second['changed_fields']==['cook_time_limit_minutes']
    body=turn('확인',2,action='confirm',confirmed_turn_id=second['turn_id'])
    assert post(setup,sid,body).json['execution_status']=='succeeded'
    assert post(setup,sid,body).json['execution_status']=='succeeded'
    assert len(calls)==1 and calls[0]['ranking_preferences']==['mild']
    history=setup[0].test_client().get(f'/api/recommendation-conversations/{sid}',headers=setup[1])
    assert history.status_code==200 and 'kini_reply_v1' not in history.text
    assert history.json['messages'][1]['content']==first['answer']


def test_confirmation_executes_once_uses_turn_request_key_and_replay_never_calls_model(setup,monkeypatch):
    sid=start(setup);first=post(setup,sid,turn('20분으로 해줘')).json
    history = object()
    monkeypatch.setitem(setup[0].config, 'B_PREPARED_HISTORY', history)
    calls=[]
    def execute(repo,conditions,*,request_key):
        assert repo.prepared_history is history
        calls.append(request_key)
        # New connection observes the claim BEFORE execution and no row lock is held.
        with closing(setup[-1]()) as db:
            db.set_lg_scope(account_id=setup[2])
            assert db.execute('SELECT execution_status FROM kini_private.conversation_turns WHERE id=?',(request_key,)).fetchone()[0]=='processing'
        return repo.save_recommendation(conditions,{'status':'no_safe_recommendation','recommendations':[],
            'participant_ids':conditions['participant_ids']},request_key=request_key)
    monkeypatch.setattr('app.services.lg_kini_api.publish_recommendation',execute)
    data=turn('좋아, 그 조건으로 추천해줘',1,action='confirm',confirmed_turn_id=first['turn_id'])
    response=post(setup,sid,data);assert response.status_code==200,response.json
    assert response.json['execution_status']=='succeeded'
    assert 'B_PREPARED_HISTORY' not in setup[0].config
    reply = response.json
    inline = reply.pop('recommendation')
    assert inline['request_id'] == reply['result_request_id'] and inline['status'] == 'no_safe_recommendation'
    assert post(setup,sid,data).json==reply
    client=setup[0].test_client()
    assert client.get(f'/api/recommendation-conversations/{sid}/turns/{data["turn_id"]}',headers=setup[1]).status_code==200
    assert client.get(f'/api/recommendation-conversations/{sid}',headers=setup[1]).status_code==200
    assert calls==[data['turn_id']]
    assert post(setup,sid,turn('확인',2,action='confirm',confirmed_turn_id=first['turn_id'])).status_code==410


def test_confirmation_crash_after_save_resolves_by_key_without_second_execution(setup,monkeypatch):
    sid=start(setup);first=post(setup,sid,turn('20분으로 해줘')).json;calls=[]
    def crash(repo,conditions,*,request_key):
        calls.append(request_key)
        repo.save_recommendation(conditions,{'status':'no_safe_recommendation','recommendations':[]},request_key=request_key)
        raise TimeoutError()
    monkeypatch.setattr('app.services.lg_kini_api.publish_recommendation',crash)
    data=turn('응',1,action='confirm',confirmed_turn_id=first['turn_id'])
    response=post(setup,sid,data);assert response.status_code==200,response.json
    assert response.json['execution_status']=='succeeded' and response.json['result_request_id']
    assert post(setup,sid,data).json==response.json and len(calls)==1


def test_unknown_execution_does_not_retry_and_cancel_resets_source(setup,monkeypatch):
    sid=start(setup);first=post(setup,sid,turn('20분으로 해줘')).json
    cancelled=post(setup,sid,turn('취소',1,action='cancel')).json
    assert cancelled['conditions']==setup[5]
    first=post(setup,sid,turn('30분으로 해줘',2)).json;calls=[]
    def fail(*args,**kwargs): calls.append(1);raise TimeoutError()
    monkeypatch.setattr('app.services.lg_kini_api.publish_recommendation',fail)
    data=turn('확인',3,action='confirm',confirmed_turn_id=first['turn_id'])
    assert post(setup,sid,data).json['execution_status']=='unknown'
    assert post(setup,sid,data).json['execution_status']=='unknown' and calls==[1]


def test_real_two_connection_revision_race_does_not_hold_lock_during_inference(setup):
    sid=start(setup);started=threading.Event();release=threading.Event()
    def slow(*args): started.set();assert release.wait(8);return {'clarification':'none','cook_time_limit_minutes':30}
    def task(data,parser=None):
        service=setup[-2](parser=parser)
        try: return service.apply(sid,data)
        finally: service.db.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future=pool.submit(task,turn('느린 조건 변경'),slow)
        assert started.wait(5)
        fast=pool.submit(task,turn('20분으로 해줘')).result(timeout=4)
        assert fast['conditions']['cook_time_limit_minutes']==20
        release.set()
        with pytest.raises(ConversationError,match='stale_revision'): future.result(timeout=5)


def test_foreign_household_and_missing_scope_are_denied(setup):
    sid=start(setup);service=setup[-2](setup[3])
    try:
        with pytest.raises(PermissionError): service.history(sid)
        with pytest.raises(PermissionError): service.delete(sid)
        with pytest.raises(PermissionError): service.apply(sid,turn('20분으로 해줘'))
    finally: service.db.close()
    with closing(setup[-1]()) as db:
        assert db.execute('SELECT count(*) FROM kini_private.conversation_sessions WHERE id=?',(sid,)).fetchone()[0]==0


def test_client_snapshots_and_implicit_confirmation_are_rejected(setup):
    sid=start(setup)
    assert post(setup,sid,{**turn('20분으로 해줘'),'pending_conditions':setup[5]}).status_code==400
    first=post(setup,sid,turn('20분으로 해줘')).json
    assert post(setup,sid,turn('아직 추천하지 마',1,action='confirm',confirmed_turn_id=first['turn_id'])).status_code==400
    held=post(setup,sid,turn('아니, 아직 다시 추천하지 마',1)).json
    assert held['conditions']==first['conditions'] and held['execution_status']=='not_requested'
    assert held['changed_fields']==[]


def test_session_start_retry_is_idempotent_and_history_does_not_restore_a_draft(setup):
    sid=start(setup)
    data={'session_id':sid,'request_id':setup[4],'storage_notice_version':NOTICE}
    client=setup[0].test_client();headers=setup[1]
    assert client.post('/api/recommendation-conversations',headers=headers,json=data).status_code==201
    post(setup,sid,turn('20분으로 해줘'))
    newer=start(setup)
    history=client.get(f'/api/recommendation-conversations/{newer}',headers=headers).json
    assert history['turns']==[] and history['revision']==0


def test_long_valid_ingredient_lists_store_complete_conditions_and_bounded_spoken_answer(setup):
    sid=start(setup)
    foods=[chr(0xAC00+i)+'가'*58 for i in range(20)]
    setup[0].config['B_REFINEMENT_PARSER']=lambda *args:{'clarification':'none','required_ingredients':foods}
    response=post(setup,sid,turn('지정한 재료들로 해줘'))
    assert response.status_code==200,response.json
    assert response.json['conditions']['required_ingredients']==foods
    assert len(response.json['answer'])<=480


def test_rejected_confirmation_does_not_advance_revision_or_block_refinement(setup):
    sid=start(setup)
    assert post(setup,sid,turn('20분으로 해줘')).status_code==200
    setup[0].config['B_REFINEMENT_PARSER']=lambda *args:{'clarification':'needs'}
    assert post(setup,sid,turn('별로야',1)).json['status']=='clarification_required'
    invalid=post(setup,sid,turn('확인',2,action='confirm',confirmed_turn_id=None))
    assert invalid.status_code==400
    setup[0].config.pop('B_REFINEMENT_PARSER')
    follow=post(setup,sid,turn('30분으로 해줘',2))
    assert follow.status_code==200 and follow.json['conditions']['cook_time_limit_minutes']==30


def test_history_pagination_exposes_31st_session_and_51st_turn(setup):
    sessions=[start(setup) for _ in range(31)]
    client=setup[0].test_client();headers=setup[1]
    first=client.get('/api/recommendation-conversations',headers=headers).json
    later=client.get('/api/recommendation-conversations?offset=30',headers=headers).json
    assert len(first['sessions'])==30 and first['has_more'] and len(later['sessions'])==1
    sid=sessions[-1]
    for revision in range(51):
        assert post(setup,sid,turn('20분으로 해줘',revision)).status_code==200
    history=client.get('/api/recommendation-conversations/'+sid,headers=headers).json
    assert len(history['turns'])==50 and history['has_more']
    rest=client.get('/api/recommendation-conversations/'+sid+'?after_revision=50',headers=headers).json
    assert len(rest['turns'])==1 and rest['turns'][0]['revision']==51


def test_expiry_hides_text_and_purge_dry_run_then_cascade(setup,pg):
    import psycopg
    from scripts.ops.purge_recommendation_conversations import purge
    sid=start(setup);post(setup,sid,turn('20분으로 해줘'))
    # Only the disposable DB owner can move immutable test timestamps.
    with psycopg.connect(pg[0],autocommit=True) as db:
        db.execute('ALTER TABLE kini_private.conversation_turns DISABLE TRIGGER voice_record_guard')
        db.execute('ALTER TABLE kini_private.conversation_messages DISABLE TRIGGER voice_record_guard')
        try:
            db.execute("UPDATE kini_private.conversation_turns SET created_at=created_at-interval '31 days',expires_at=expires_at-interval '31 days' WHERE session_id=%s",(sid,))
            db.execute("UPDATE kini_private.conversation_messages SET created_at=created_at-interval '31 days',expires_at=expires_at-interval '31 days' WHERE session_id=%s",(sid,))
        finally:
            db.execute('ALTER TABLE kini_private.conversation_turns ENABLE TRIGGER voice_record_guard')
            db.execute('ALTER TABLE kini_private.conversation_messages ENABLE TRIGGER voice_record_guard')
    expired=setup[0].test_client().get(f'/api/recommendation-conversations/{sid}',headers=setup[1])
    assert expired.status_code==410 and expired.json['code']=='conversation_expired'
    with closing(pg[1]('postgres')) as db:
        assert purge(db,setup[2])=={'expired_turns':1,'applied':False}
        assert purge(db,setup[2],apply=True)=={'expired_turns':1,'applied':True}
        assert purge(db,setup[2])=={'expired_turns':0,'applied':False}


def voice_snapshot(db):
    """Owner-only digest: never print conversation bodies or household identifiers."""
    return {table: db.execute(
        f"SELECT count(*), md5(coalesce(string_agg(row_to_json(t)::text, '' ORDER BY id),'')) "
        f"FROM kini_private.{table} t").fetchone()
        for table in ('conversation_sessions','conversation_turns','conversation_messages')}


def test_retention_exact_boundary_tenant_scope_empty_sessions_and_dry_run(pg,setup):
    import psycopg
    from scripts.ops.purge_recommendation_conversations import purge
    account,other=setup[2:4]
    # Seed valid records through the API; alter time only in the owned disposable DB.
    live=start(setup); post(setup,live,turn('20분으로 해줘'))
    expired=start(setup); post(setup,expired,turn('20분으로 해줘'))
    boundary=start(setup); post(setup,boundary,turn('20분으로 해줘'))
    foreign=start(setup); post(setup,foreign,turn('20분으로 해줘'))
    ended=start(setup); recent=start(setup); old=start(setup)
    with psycopg.connect(pg[0],autocommit=True) as admin:
        for table in ('conversation_turns','conversation_messages'):
            admin.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
        try:
            for table in ('conversation_turns','conversation_messages'):
                admin.execute(f"UPDATE kini_private.{table} SET created_at=created_at-interval '31 days', "
                    "expires_at=expires_at-interval '31 days' WHERE session_id IN (%s,%s)",(expired,foreign))
            # A separate household with expired data, retaining its own valid FK chain.
            admin.execute('INSERT INTO kini_private.conversation_sessions '
                '(id,account_id,storage_notice_version) VALUES (%s,%s,%s)',(str(uuid4()),other,NOTICE))
            foreign_session=admin.execute('SELECT id FROM kini_private.conversation_sessions '
                'WHERE account_id=%s',(other,)).fetchone()[0]
            # Copy the validated graph in dependency order under the other household.
            foreign_turn=str(uuid4())
            admin.execute("INSERT INTO kini_private.conversation_turns SELECT "
                "(jsonb_populate_record(NULL::kini_private.conversation_turns, to_jsonb(t) || "
                "jsonb_build_object('id',%s::text,'account_id',%s::text,'session_id',%s::text))).* "
                "FROM kini_private.conversation_turns t WHERE session_id=%s",
                (foreign_turn,other,str(foreign_session),foreign))
            admin.execute("INSERT INTO kini_private.conversation_messages SELECT "
                "(jsonb_populate_record(NULL::kini_private.conversation_messages, to_jsonb(m) || "
                "jsonb_build_object('id',gen_random_uuid(),'account_id',%s::text,"
                "'session_id',%s::text,'turn_id',%s::text))).* "
                "FROM kini_private.conversation_messages m WHERE session_id=%s",
                (other,str(foreign_session),foreign_turn,foreign))
            # Only own tenant expired records are needed below; remove the original seed via app API.
            assert setup[0].test_client().delete(f'/api/recommendation-conversations/{foreign}',headers=setup[1]).status_code==200
        finally:
            for table in ('conversation_turns','conversation_messages'):
                admin.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
        admin.execute("UPDATE kini_private.conversation_sessions SET status='ended',ended_at=now() WHERE id=%s",(ended,))
        admin.execute("UPDATE kini_private.conversation_sessions SET started_at=now()-interval '32 days', "
            "last_activity_at=now()-interval '31 days' WHERE id=%s",(old,))
        # Pin the exact expiry to the purge transaction's CURRENT_TIMESTAMP.
        raw=psycopg.connect(pg[0],row_factory=hybrid_row)
        try:
            for table in ('conversation_turns','conversation_messages'):
                raw.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
                raw.execute(f"UPDATE kini_private.{table} SET created_at=CURRENT_TIMESTAMP-interval '720 hours', "
                    'expires_at=CURRENT_TIMESTAMP WHERE session_id=%s',(boundary,))
                raw.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
            before=voice_snapshot(raw)
            # Dry-run shares the exact boundary timestamp; it commits without deleting.
            db=PostgresConnection(raw)
            assert purge(db,account)=={'expired_turns':2,'applied':False}
            raw.execute('RESET ROLE')
            assert voice_snapshot(raw)==before
            raw.commit()
            assert purge(db,account,apply=True)=={'expired_turns':2,'applied':True}
        finally:
            raw.close()
        for sid in (expired,boundary):
            assert admin.execute('SELECT count(*) FROM kini_private.conversation_turns WHERE session_id=%s',(sid,)).fetchone()[0]==0
            assert admin.execute('SELECT count(*) FROM kini_private.conversation_messages WHERE session_id=%s',(sid,)).fetchone()[0]==0
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_turns WHERE session_id=%s',(live,)).fetchone()[0]==1
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_turns WHERE account_id=%s',(other,)).fetchone()[0]==1
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_messages WHERE account_id=%s',(other,)).fetchone()[0]==2
        for sid in (ended,old):
            assert admin.execute('SELECT count(*) FROM kini_private.conversation_sessions WHERE id=%s',(sid,)).fetchone()[0]==0
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_sessions WHERE id=%s',(recent,)).fetchone()[0]==1
    with closing(pg[1]('postgres')) as db:
        assert purge(db,account)=={'expired_turns':0,'applied':False}


def test_retention_preserves_nonempty_business_rows_and_explicit_delete(pg,setup):
    import psycopg
    from scripts.ops.purge_recommendation_conversations import purge
    account,rid=setup[2],setup[4]
    sid=start(setup); post(setup,sid,turn('20분으로 해줘'))
    with psycopg.connect(pg[0],autocommit=True) as admin:
        person=admin.execute('SELECT id FROM kini_private.members WHERE account_id=%s',(account,)).fetchone()[0]
        candidate,stock,cooking,event,meal=map(str,[uuid4() for _ in range(5)])
        recipe={'source':'test','id':'sample','version':'1'}
        admin.execute("UPDATE kini_private.recommendations SET status='completed',candidates=%s::jsonb, "
            'selected_candidate_id=%s WHERE id=%s',
            (json.dumps([{'id':candidate,'rank':1,'recipe_ref':recipe}]),candidate,rid))
        admin.execute("INSERT INTO kini_private.cooking_sessions "
            "(id,account_id,recommendation_id,recipe_ref,menu_name,status,completed_at) "
            "VALUES (%s,%s,%s,%s::jsonb,'Synthetic','completed',now())",(cooking,account,rid,json.dumps(recipe)))
        admin.execute("INSERT INTO kini_private.inventory_items(id,account_id,name,quantity,unit) "
            "VALUES (%s,%s,'Synthetic',10,'g')",(stock,account))
        admin.execute("INSERT INTO kini_private.inventory_events "
            "(id,account_id,request_key,payload_hash,event_type,source,items,status,applied_at) "
            "VALUES (%s,%s,%s,repeat('a',64),'stock_out','manual',%s::jsonb,'applied',now())",
            (event,account,str(uuid4()),json.dumps([{'id':str(uuid4()),'inventory_item_id':stock,
                'delta':-1,'unit':'g','before':10,'after':9}])))
        nutrition={name:{'status':'pending','amount':None,'unit':unit,'reason':'synthetic'}
            for name,unit in [('energy_kcal','kcal'),('protein_g','g'),('carbohydrate_g','g'),
                              ('fat_g','g'),('sodium_mg','mg'),('sugar_g','g')]}
        items=[{'id':str(uuid4()),'name':'Synthetic','quantity':1,'quantity_type':'servings',
                'nutrition':nutrition,'cooking_session_id':cooking,'recipe_ref':recipe}]
        admin.execute("INSERT INTO kini_private.meals "
            "(id,account_id,member_id,meal_date,meal_slot,status,items,feedback,confirmed_at,save_request_key,payload_hash) "
            "VALUES (%s,%s,%s,CURRENT_DATE,'dinner','confirmed',%s::jsonb,%s::jsonb,now(),%s,repeat('b',64))",
            (meal,account,person,json.dumps(items),json.dumps({'member_id':str(person),'rating':5}),str(uuid4())))
        def business():
            return {table:admin.execute(f"SELECT count(*),md5(string_agg(row_to_json(t)::text,'' ORDER BY id)) "
                f"FROM kini_private.{table} t WHERE account_id=%s",(account,)).fetchone()
                for table in ('recommendations','cooking_sessions','inventory_items','inventory_events','meals')}
        before=business(); assert all(row[0]>0 and row[1] for row in before.values())
        # Repeated history reads do not extend expiry. No TTS engine is invoked here.
        voice_before=voice_snapshot(admin)
        client=setup[0].test_client();headers=setup[1]
        for _ in range(2):
            assert client.get(f'/api/recommendation-conversations/{sid}',headers=headers).status_code==200
        assert voice_snapshot(admin)==voice_before
        for table in ('conversation_turns','conversation_messages'):
            admin.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
            try:
                admin.execute(f"UPDATE kini_private.{table} SET created_at=created_at-interval '31 days', "
                    "expires_at=expires_at-interval '31 days' WHERE session_id=%s",(sid,))
            finally:
                admin.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
        with closing(pg[1]('postgres')) as db:
            assert purge(db,account,apply=True)['expired_turns']==1
        assert business()==before
        assert client.delete(f'/api/recommendation-conversations/{sid}',headers=headers).status_code==200
        assert business()==before


def test_retention_statement_timeout_rolls_back_prior_turn_delete(pg,setup):
    import psycopg
    from scripts.ops.purge_recommendation_conversations import purge
    sid=start(setup); post(setup,sid,turn('20분으로 해줘'))
    with psycopg.connect(pg[0],autocommit=True) as admin:
        for table in ('conversation_turns','conversation_messages'):
            admin.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
            try:
                admin.execute(f"UPDATE kini_private.{table} SET created_at=created_at-interval '31 days', "
                    "expires_at=expires_at-interval '31 days' WHERE session_id=%s",(sid,))
            finally:
                admin.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
        admin.execute("UPDATE kini_private.conversation_sessions SET status='ended',ended_at=now() WHERE id=%s",(sid,))
        before=voice_snapshot(admin)
        admin.execute("CREATE FUNCTION kini_private.synthetic_retention_delay() RETURNS trigger LANGUAGE plpgsql "
            "AS $$ BEGIN PERFORM pg_sleep(0.2); RETURN OLD; END $$")
        admin.execute('CREATE TRIGGER synthetic_retention_delay BEFORE DELETE ON kini_private.conversation_sessions '
            'FOR EACH ROW EXECUTE FUNCTION kini_private.synthetic_retention_delay()')
        try:
            with closing(pg[1]('postgres')) as db:
                db.execute("SET LOCAL statement_timeout='50ms'")
                with pytest.raises(psycopg.errors.QueryCanceled):
                    purge(db,setup[2],apply=True)
            assert voice_snapshot(admin)==before
        finally:
            admin.execute('DROP TRIGGER synthetic_retention_delay ON kini_private.conversation_sessions')
            admin.execute('DROP FUNCTION kini_private.synthetic_retention_delay()')


def test_semantic_acceptance_claims_current_proposal_once_and_replays_without_inference(setup,monkeypatch):
    sid=start(setup);first=post(setup,sid,turn('20분으로 해줘')).json
    calls=[];interpretations=[]
    def parse(text,base,prior):
        interpretations.append(text)
        return {'action':'confirm','clarification':'none'}
    setup[0].config['B_REFINEMENT_PARSER']=parse
    def execute(repo,conditions,*,request_key):
        calls.append(request_key)
        return repo.save_recommendation(conditions,{'status':'no_safe_recommendation','recommendations':[]},request_key=request_key)
    monkeypatch.setattr('app.services.lg_kini_api.publish_recommendation',execute)
    data=turn('아 됐고 방금 말한 걸로 그냥 가자',1)
    response=post(setup,sid,data);assert response.status_code==200,response.json
    assert response.json['action']=='confirm' and response.json['execution_status']=='succeeded'
    assert response.json['conditions']['cook_time_limit_minutes']==20
    assert post(setup,sid,data).json==response.json
    assert calls==[data['turn_id']] and interpretations==[data['text']]
