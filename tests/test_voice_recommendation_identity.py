"""Speech authorization never hydrates decision data or weakens scope checks."""
import base64
from uuid import uuid4
import pytest
from app.services.lg_kini_repository import Repository
from test_lg_kini_contract import db, http, ACCOUNT, OTHER

@pytest.fixture
def voices(db,http,monkeypatch):
    identifier='RC000001';foreign='RC000002'
    # Deliberately uninterpretable metadata proves auxiliaries only authorize ID.
    for rec,account in ((identifier,ACCOUNT),(foreign,OTHER)):
        db.execute('INSERT INTO kini_private.recommendations(id,account_id,conditions,candidates,participant_ids,status) VALUES(?,?,?,?,?,?)',
                   (rec,account,'{}','[]','[]','failed'))
    client,headers=http;calls=[]
    client.application.config['B_STT_TRANSCRIBER']=lambda data:calls.append(('stt',data)) or '합성 발화'
    client.application.config['B_TTS_SYNTHESIZER']=lambda text:calls.append(('tts',text)) or b'RIFFsynthetic'
    monkeypatch.setattr(Repository,'recommendation',lambda *args: (_ for _ in ()).throw(AssertionError('Full hydration must not run')))
    return client,headers,identifier,foreign,calls


def test_voice_uses_identity_only_for_both_auxiliary_endpoints(voices):
    client,headers,identifier,_,calls=voices
    stt=client.post('/api/recommendations/transcribe?request_id='+identifier,data=b'synthetic-audio',headers={**headers,'Content-Type':'audio/wav'})
    assert stt.status_code==200 and stt.json=={'source_request_id':identifier,'transcript':'합성 발화'}
    tts=client.post('/api/recommendations/speech',json={'request_id':identifier,'text':'합성 발화'},headers=headers)
    assert tts.status_code==200 and tts.json['source_request_id']==identifier
    assert tts.json['mime_type']=='audio/wav'
    assert base64.b64decode(tts.json['audio_base64'])==b'RIFFsynthetic'
    assert [c[0] for c in calls]==['stt','tts']


@pytest.mark.parametrize('route',['transcribe','speech'])
@pytest.mark.parametrize('which',['foreign','missing'])
def test_missing_and_foreign_keep_same_403_without_inference(voices,route,which):
    client,headers,_,foreign,calls=voices;identifier=foreign if which=='foreign' else 'RC999999'
    if route=='transcribe':r=client.post('/api/recommendations/transcribe?request_id='+identifier,data=b'audio',headers={**headers,'Content-Type':'audio/wav'})
    else:r=client.post('/api/recommendations/speech',json={'request_id':identifier,'text':'합성'},headers=headers)
    assert r.status_code==403 and calls==[]


def test_identity_accepts_legacy_uuid_and_rejects_non_recommendation_prefix(db):
    identifier=str(uuid4());db.execute('INSERT INTO kini_private.recommendations(id,account_id) VALUES(?,?)',(identifier,ACCOUNT))
    assert Repository(db,ACCOUNT).recommendation_identity(identifier)=={'id':identifier}
    with pytest.raises(ValueError):Repository(db,ACCOUNT).recommendation_identity('EM000001')


@pytest.mark.parametrize('kind,status',[('wrong_mime',400),('too_large',413),('empty',413),('duplicate_arg',400)])
def test_stt_input_caps_and_mime_remain_enforced(voices,kind,status):
    client,headers,identifier,_,calls=voices
    raw=b'x'*(2*1024*1024+1) if kind=='too_large' else b'' if kind=='empty' else b'audio'
    query='?request_id='+identifier+('&request_id='+identifier if kind=='duplicate_arg' else '')
    r=client.post('/api/recommendations/transcribe'+query,data=raw,headers={**headers,'Content-Type':'text/plain' if kind=='wrong_mime' else 'audio/wav'})
    assert r.status_code==status and calls==[]


@pytest.mark.parametrize('error,status',[(TimeoutError(),504),(RuntimeError(),503)])
def test_stt_provider_failures_keep_bounded_responses(voices,error,status):
    client,headers,identifier,_,_=voices
    def fail(_):raise error
    client.application.config['B_STT_TRANSCRIBER']=fail
    r=client.post('/api/recommendations/transcribe?request_id='+identifier,data=b'audio',headers={**headers,'Content-Type':'audio/wav'})
    assert r.status_code==status


def test_tts_max_text_length_unchanged(voices):
    client,headers,identifier,_,calls=voices
    r=client.post('/api/recommendations/speech',json={'request_id':identifier,'text':'a'*501},headers=headers)
    assert r.status_code==400 and calls==[]
