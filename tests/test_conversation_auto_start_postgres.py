"""Automatic conversation start against current voice guards in owned disposable PG.

Only the existing Docker fixture is accepted; no supplied or production URL.
The original UUID reference fixture is retained, with current compact voice
functions installed verbatim. No inference provider is called.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import re
import threading
from uuid import uuid4
import pytest
from tests.test_recommendation_conversations import pg as original_pg, setup as original_setup, turn, post
from app.services.recommendation_conversations import NOTICE

pytestmark=pytest.mark.skipif(__import__('os').getenv('KINI_RUN_VOICE_DB_TESTS')!='1',reason='owned disposable PostgreSQL opt-in')


MODES={}

@pytest.fixture(scope='module',params=['legacy_uuid','short_v1'])
def pg(request):
    import psycopg
    owned=original_pg.__wrapped__()
    fixture=next(owned)
    try:
        source=(Path(__file__).resolve().parents[1]/'app/db/compact_v2_contract.sql').read_text(encoding='utf-8')
        pattern=r'CREATE OR REPLACE FUNCTION kini_private\.(compact_json_keys|voice_condition_keys_valid|guard_voice_record)\b.*?\bAS\s+(\$[A-Za-z_]*\$)(.*?)\2\s*;'
        functions=list(re.finditer(pattern,source,re.S|re.I))
        assert {item.group(1) for item in functions}=={'compact_json_keys','voice_condition_keys_valid','guard_voice_record'}
        with psycopg.connect(fixture[0],autocommit=True) as db:
            for item in functions:db.execute(item.group(0),prepare=False)
            if request.param=='short_v1':
                db.execute((Path(__file__).resolve().parents[1]/'app/db/conversation_short_ids.sql').read_text(encoding='utf-8-sig'),prepare=False)
        MODES[fixture[0]]=request.param
        yield fixture
    finally:
        try:next(owned)
        except StopIteration:pass


@pytest.fixture
def setup(pg,monkeypatch):
    monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2')
    monkeypatch.setenv('KINI_CONVERSATION_IDS',MODES[pg[0]])
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')
    return original_setup.__wrapped__(pg,monkeypatch)


def start(setup):
    nonce=str(uuid4())
    response=setup[0].test_client().post('/api/recommendation-conversations',headers=setup[1],json={'session_id':nonce,'request_id':setup[4],'storage_notice_version':NOTICE})
    assert response.status_code==201,response.json
    assert response.json['session_request_key']==nonce
    return response.json['session_id']


def test_concurrent_identical_automatic_start_creates_one_empty_session(setup):
    sid=str(uuid4());gate=threading.Barrier(2)
    data={'session_id':sid,'request_id':setup[4],'storage_notice_version':NOTICE}
    def attempt():
        service=setup[-2](parser=lambda *args:pytest.fail('Starting a session must not infer conditions'))
        try:
            gate.wait(timeout=5)
            return service.start(data)
        finally:service.db.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(attempt) for _ in range(2)]
        replies=[future.result(timeout=10) for future in futures]
    assert replies[0]==replies[1]
    assert replies[0]['revision']==0 and replies[0]['source_request_id']==setup[4]
    with closing(setup[-1]()) as db:
        db.set_lg_scope(account_id=setup[2])
        for table,expected in [('conversation_sessions',1),('conversation_turns',0),('conversation_messages',0)]:
            column='id' if table=='conversation_sessions' else 'session_id'
            assert db.execute(f'SELECT count(*) FROM kini_private.{table} WHERE {column}=?',(replies[0]['session_id'],)).fetchone()[0]==expected


@pytest.mark.parametrize('input_mode',['text','voice'])
def test_first_automatic_turn_and_cancel_retries_preserve_single_history(setup,monkeypatch,input_mode):
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')
    sid=start(setup)
    first=turn('20분으로 해줘',input_mode=input_mode)
    reply=post(setup,sid,first);assert reply.status_code==200,reply.json
    assert post(setup,sid,first).json==reply.json
    cancel=turn('취소',1,action='cancel',input_mode=input_mode)
    cancelled=post(setup,sid,cancel);assert cancelled.status_code==200,cancelled.json
    assert post(setup,sid,cancel).json==cancelled.json
    assert cancelled.json['conditions']==setup[5]
    history=setup[0].test_client().get(f'/api/recommendation-conversations/{sid}',headers=setup[1]).json
    assert history['revision']==2 and len(history['turns'])==2 and len(history['messages'])==4
    with closing(setup[-1]()) as db:
        db.set_lg_scope(account_id=setup[2])
        rows=db.execute("SELECT input_mode FROM kini_private.conversation_messages WHERE session_id=? AND role='user' ORDER BY sequence_no",(sid,)).fetchall()
        assert [row['input_mode'] for row in rows]==[input_mode,input_mode]


def test_automatic_start_does_not_grant_external_dialogue_consent(setup,monkeypatch):
    monkeypatch.setenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','openai')
    calls=[]
    def parse(*args):
        calls.append(1)
        return {'clarification':'none','cook_time_limit_minutes':20}
    setup[0].config['B_REFINEMENT_PARSER']=parse
    sid=start(setup);first=turn('20분으로 해줘',input_mode='text')
    denied=post(setup,sid,first)
    assert denied.status_code==403 and denied.json['code']=='dialogue_consent_required'
    history=setup[0].test_client().get(f'/api/recommendation-conversations/{sid}',headers=setup[1]).json
    assert history['revision']==0 and history['turns']==[] and history['messages']==[] and calls==[]
    consented={**first,'external_dialogue_consent':True}
    allowed=post(setup,sid,consented);assert allowed.status_code==200,allowed.json
    assert allowed.json['conditions']['cook_time_limit_minutes']==20
    assert post(setup,sid,consented).json==allowed.json and calls==[1]


def test_automatic_start_rejects_foreign_source_without_creating_session(setup):
    sid=str(uuid4());other=setup[-2](setup[3])
    try:
        with pytest.raises(PermissionError):
            other.start({'session_id':sid,'request_id':setup[4],'storage_notice_version':NOTICE})
    finally:other.db.close()
    with closing(setup[-1]()) as db:
        db.set_lg_scope(account_id=setup[3])
        column='request_key' if __import__('os').getenv('KINI_CONVERSATION_IDS')=='short_v1' else 'id'
        assert db.execute(f'SELECT count(*) FROM kini_private.conversation_sessions WHERE {column}=?',(sid,)).fetchone()[0]==0



def test_short_alias_confirmation_hash_and_execution_nonce_preserved(setup,monkeypatch):
    from app.services.recommendation_conversations import fingerprint,normalized_request
    sid_nonce=str(uuid4());start_body={'session_id':sid_nonce,'request_id':setup[4],'storage_notice_version':NOTICE}
    started=setup[0].test_client().post('/api/recommendation-conversations',headers=setup[1],json=start_body).json
    sid=started['session_id'];first_body=turn('20분으로 해줘',input_mode='text')
    first=post(setup,sid,first_body);assert first.status_code==200,first.json
    assert first.json['turn_request_key']==first_body['turn_id']
    assert first.json['session_request_key']==sid_nonce
    alias=setup[0].test_client().get(f'/api/recommendation-conversations/{sid_nonce}/turns/{first_body["turn_id"]}',headers=setup[1]);assert alias.json==first.json
    executions=[]
    def execute(repo,conditions,*,request_key):
        executions.append(request_key)
        return {'request_id':setup[4]}
    monkeypatch.setattr('app.services.lg_kini_api.publish_recommendation',execute)
    body=turn('확인',1,action='confirm',confirmed_turn_id=first.json['turn_id'])
    result=post(setup,sid,body);assert result.status_code==200,result.json
    assert result.json['execution_status']=='succeeded'
    same_nonce={**body,'confirmed_turn_id':first_body['turn_id']}
    assert post(setup,sid_nonce,same_nonce).json==result.json
    assert executions==[body['turn_id']]
    expected=fingerprint(normalized_request(same_nonce))
    with closing(setup[-1]()) as db:
        db.set_lg_scope(account_id=setup[2])
        stored=db.execute('SELECT * FROM kini_private.conversation_turns WHERE account_id=? AND id=?',(setup[2],result.json['turn_id'])).fetchone()
        assert stored['payload_hash']==expected and str(stored['confirmed_turn_id'])==first.json['turn_id']
        if __import__('os').getenv('KINI_CONVERSATION_IDS')=='short_v1':
            assert re.fullmatch(r'CV[0-9]{6}',sid) and re.fullmatch(r'CT[0-9]{6}',result.json['turn_id'])
            assert str(stored['request_key'])==body['turn_id']
    # A canonical turn ID also resolves to exactly the same nonce fingerprint.
    assert post(setup,sid,{**same_nonce,'turn_id':result.json['turn_id']}).json==result.json
    assert executions==[body['turn_id']]


def test_conversation_nonce_alias_is_scoped_to_account_and_session(setup):
    sid_nonce=str(uuid4());service=setup[-2]()
    try:
        started=service.start({'session_id':sid_nonce,'request_id':setup[4],'storage_notice_version':NOTICE})
        first=service.apply(started['session_id'],turn('20분으로 해줘',input_mode='text'))
        other=setup[-2](setup[3])
        try:
            with pytest.raises(PermissionError):other.session(sid_nonce)
            with pytest.raises(PermissionError):other.read_turn(sid_nonce,first['turn_request_key'])
        finally:other.db.close()
        second=service.start({'session_id':str(uuid4()),'request_id':setup[4],'storage_notice_version':NOTICE})
        assert service.read_turn(second['session_id'],first['turn_request_key']) is None
    finally:service.db.close()


def test_seeded_uuid_history_migrates_without_hash_or_message_identity_changes(monkeypatch):
    import json,psycopg
    from app.services.recommendation_conversations import ConversationError
    owned=original_pg.__wrapped__();fixture=next(owned)
    try:
        source=(Path(__file__).resolve().parents[1]/'app/db/compact_v2_contract.sql').read_text(encoding='utf-8')
        pattern=r'CREATE OR REPLACE FUNCTION kini_private\.(compact_json_keys|voice_condition_keys_valid|guard_voice_record)\b.*?\bAS\s+(\$[A-Za-z_]*\$)(.*?)\2\s*;'
        with psycopg.connect(fixture[0],autocommit=True) as admin:
            for match in re.finditer(pattern,source,re.S|re.I):admin.execute(match.group(0),prepare=False)
        monkeypatch.setenv('KINI_PRIVATE_STORAGE_VERSION','compact_v2');monkeypatch.setenv('KINI_CONVERSATION_IDS','legacy_uuid')
        seeded=original_setup.__wrapped__(fixture,monkeypatch)
        session_nonce=start(seeded);proposal_body=turn('20분으로 해줘',input_mode='text');proposal=post(seeded,session_nonce,proposal_body).json
        calls=[]
        def execute(repo,conditions,*,request_key):
            calls.append(request_key);return {'request_id':seeded[4]}
        monkeypatch.setattr('app.services.lg_kini_api.publish_recommendation',execute)
        confirmation=turn('확인',1,action='confirm',confirmed_turn_id=proposal['turn_id']);before=post(seeded,session_nonce,confirmation)
        assert before.status_code==200,before.json
        with psycopg.connect(fixture[0],autocommit=True) as admin:
            old_hashes=dict(admin.execute('SELECT id::text,payload_hash FROM kini_private.conversation_turns').fetchall())
            old_messages=admin.execute('SELECT id::text,content,created_at,expires_at FROM kini_private.conversation_messages ORDER BY id').fetchall()
            admin.execute((Path(__file__).resolve().parents[1]/'app/db/conversation_short_ids.sql').read_text(encoding='utf-8'),prepare=False)
            assert dict(admin.execute('SELECT request_key::text,payload_hash FROM kini_private.conversation_turns').fetchall())==old_hashes
            assert admin.execute('SELECT id::text,content,created_at,expires_at FROM kini_private.conversation_messages ORDER BY id').fetchall()==old_messages
            with pytest.raises(psycopg.errors.CheckViolation):
                admin.execute('UPDATE kini_private.conversation_sessions SET request_key=gen_random_uuid()')
        monkeypatch.setenv('KINI_CONVERSATION_IDS','short_v1')
        replay=post(seeded,session_nonce,confirmation);assert replay.status_code==200,replay.json
        assert re.fullmatch(r'CV[0-9]{6}',replay.json['session_id']) and re.fullmatch(r'CT[0-9]{6}',replay.json['turn_id'])
        assert replay.json['turn_request_key']==confirmation['turn_id'] and calls==[confirmation['turn_id']]
        history=seeded[0].test_client().get(f'/api/recommendation-conversations/{session_nonce}',headers=seeded[1]).json
        first=history['turns'][0]
        canonical={**confirmation,'turn_id':replay.json['turn_id'],'confirmed_turn_id':first['turn_id']}
        assert post(seeded,replay.json['session_id'],canonical).json==replay.json and calls==[confirmation['turn_id']]
    finally:
        try:next(owned)
        except StopIteration:pass


def test_short_id_allocator_is_app_only_and_retention_cannot_call_business_functions(pg):
    import psycopg
    if MODES[pg[0]]!='short_v1':pytest.skip('short schema only')
    with psycopg.connect(pg[0],autocommit=True) as admin:
        for function in ['next_conversation_id(text)','guard_conversation_request_key()']:
            assert admin.execute('SELECT has_function_privilege(%s,%s,%s)',('kini_app','kini_private.'+function,'EXECUTE')).fetchone()[0]
            for role in ['kini_voice_retention','anon','authenticated','service_role']:
                assert not admin.execute('SELECT has_function_privilege(%s,%s,%s)',(role,'kini_private.'+function,'EXECUTE')).fetchone()[0]
        for sequence in ['short_cv_id','short_ct_id']:
            for role in ['kini_app','kini_voice_retention']:
                assert not admin.execute('SELECT has_sequence_privilege(%s,%s,%s)',(role,'kini_private.'+sequence,'USAGE')).fetchone()[0]
        admin.execute('SET ROLE kini_voice_retention')
        with pytest.raises(psycopg.errors.InsufficientPrivilege):admin.execute("SELECT kini_private.next_conversation_id('CV')")
        admin.execute('RESET ROLE')


def test_history_reuses_authorized_parent_session_instead_of_querying_per_turn(setup,monkeypatch):
    sid=start(setup)
    for revision in range(3):assert post(setup,sid,turn('20분으로 해줘',revision,input_mode='text')).status_code==200
    service=setup[-2]()
    try:
        original=service.session;calls=[]
        def tracked(*args,**kwargs):calls.append(1);return original(*args,**kwargs)
        monkeypatch.setattr(service,'session',tracked)
        result=service.history(sid)
        assert len(result['turns'])==3 and len(calls)==1
    finally:service.db.close()


def test_short_history_retention_still_cascades_under_restricted_role(pg,setup):
    import psycopg
    from scripts.ops.purge_recommendation_conversations import purge
    if MODES[pg[0]]!='short_v1':pytest.skip('short schema only')
    sid=start(setup);assert post(setup,sid,turn('20분으로 해줘',input_mode='text')).status_code==200
    with psycopg.connect(pg[0],autocommit=True) as admin:
        for table in ['conversation_turns','conversation_messages']:
            admin.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
            try:admin.execute(f"UPDATE kini_private.{table} SET created_at=created_at-interval '31 days',expires_at=expires_at-interval '31 days' WHERE session_id=%s",(sid,))
            finally:admin.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
    with closing(pg[1]('postgres')) as db:
        assert purge(db,setup[2],apply=True)=={'expired_turns':1,'applied':True}
        db.set_lg_scope(account_id=setup[2])
        assert db.execute('SELECT count(*) FROM kini_private.conversation_messages WHERE session_id=?',(sid,)).fetchone()[0]==0


def test_expired_history_is_db_only_and_filtered_before_pagination(pg,setup):
    import psycopg
    from app.services.lg_kini_api import signer
    client=setup[0].test_client();bodies=[];recent=[]
    for _ in range(31):
        body={'session_id':str(uuid4()),'request_id':setup[4],'storage_notice_version':NOTICE}
        response=client.post('/api/recommendation-conversations',headers=setup[1],json=body)
        assert response.status_code==201;recent.append(response.json['session_id']);bodies.append(body)
    old_empty=start(setup);expired=start(setup);expired_turn=turn('20분으로 해줘',input_mode='text')
    assert post(setup,expired,expired_turn).status_code==200
    with psycopg.connect(pg[0],autocommit=True) as admin:
        for table in ['conversation_turns','conversation_messages']:
            admin.execute(f'ALTER TABLE kini_private.{table} DISABLE TRIGGER voice_record_guard')
            try:admin.execute(f"UPDATE kini_private.{table} SET created_at=created_at-interval '31 days',expires_at=expires_at-interval '31 days' WHERE session_id=%s",(expired,))
            finally:admin.execute(f'ALTER TABLE kini_private.{table} ENABLE TRIGGER voice_record_guard')
        admin.execute("UPDATE kini_private.conversation_sessions SET started_at=now()-interval '32 days',last_activity_at=now()-interval '31 days' WHERE id=%s",(old_empty,))
        assert admin.execute('SELECT count(*) FROM kini_private.conversation_turns WHERE session_id=%s',(expired,)).fetchone()[0]==1
    page=client.get('/api/recommendation-conversations',headers=setup[1]).json
    later=client.get('/api/recommendation-conversations?offset=30',headers=setup[1]).json
    assert len(page['sessions'])==30 and page['has_more'] and len(later['sessions'])==1 and not later['has_more']
    assert {x['id'] for x in page['sessions']+later['sessions']}==set(recent)
    for sid in [old_empty,expired]:
        response=client.get(f'/api/recommendation-conversations/{sid}',headers=setup[1])
        assert response.status_code==410 and response.json['code']=='conversation_expired'
    recovered=client.get(f'/api/recommendation-conversations/{recent[0]}',headers=setup[1]);assert recovered.status_code==200 and recovered.json['turns']==[]
    retried=client.post('/api/recommendation-conversations',headers=setup[1],json=bodies[0]);assert retried.status_code==201 and retried.json['session_id']==recent[0]
    with setup[0].app_context():foreign=signer().dumps({'account_id':setup[3],'auth_version':1})
    assert client.get(f'/api/recommendation-conversations/{recent[0]}',headers={'Authorization':'Bearer '+foreign}).status_code==403
    assert client.delete(f'/api/recommendation-conversations/{expired}',headers=setup[1]).status_code==200
