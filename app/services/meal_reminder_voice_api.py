"""Authenticated voice delivery; fixed prompt, local speech, no raw storage."""
import base64
import os
from flask import current_app, jsonify, request

from .lg_kini_api import api, scoped, payload
from .lg_kini_reminders import configuration
from . import meal_reminder_voice as voice

FIELDS = {'member_id', 'meal_date', 'meal_slot', 'attempt'}


def config():
    value = configuration()
    if value is None or os.getenv('KINI_REMINDER_VOICE_ENABLED') != '1':
        raise ValueError('음성 식사 알림이 꺼져 있어요.')
    return value


@api.post('/api/meal-reminders/voice/claim')
@scoped
def reminder_voice_claim(repo, account):
    data = payload()
    if set(data) != FIELDS | {'device_ready'} or data['device_ready'] is not True:
        raise ValueError('화면과 음성 상태를 확인해 주세요.')
    if not repo.member_feature_consent(data['member_id'], 'voice_reminders'):
        return jsonify(error='이 구성원의 음성 식사 알림 동의를 확인해 주세요.',code='voice_consent_required'),403
    with repo.db:
        delivery = voice.claim(repo, config(), data)
    if delivery is None:
        return jsonify(claimed=False)
    try:
        from .local_tts import synthesize_speech_bytes
        from modules.meal_record.meal_reminders import SLOT_LABELS
        person=repo.members([data['member_id']])[0]
        text = (f"{person['name']}님의 {SLOT_LABELS[data['meal_slot']]} 기록이 비어 있어요. 기록할까요? "
                '나중에나 알림 그만이라고 말씀하셔도 돼요.')
        audio = (current_app.config.get('B_TTS_SYNTHESIZER') or synthesize_speech_bytes)(text)
        if not repo.member_feature_consent(data['member_id'], 'voice_reminders'):
            with repo.db:
                voice.delivery_result(repo, {**data, 'claim_id': delivery['claim_id'], 'status': 'suppressed'})
            return jsonify(error='이 구성원의 음성 식사 알림 동의를 확인해 주세요.',code='voice_consent_required'),403
        return jsonify(claimed=True, claim_id=delivery['claim_id'], text=text,
                       audio_base64=base64.b64encode(audio).decode('ascii'), mime_type='audio/wav')
    except Exception:
        with repo.db:
            voice.delivery_result(repo, {**data, 'claim_id': delivery['claim_id'], 'status': 'failed'})
        return jsonify(error='음성 안내를 만들지 못했어요. 화면에서 확인해 주세요.'),503


@api.post('/api/meal-reminders/voice/result')
@scoped
def reminder_voice_result(repo, account):
    data = payload()
    if set(data) != FIELDS | {'claim_id', 'status'}:
        raise ValueError()
    with repo.db:
        saved = voice.delivery_result(repo, data)
    return jsonify(saved=saved),200 if saved else 409


@api.post('/api/meal-reminders/voice/transcribe')
@scoped
def reminder_voice_transcribe(repo, account):
    if set(request.args) != FIELDS | {'claim_id'} or any(len(request.args.getlist(k)) != 1 for k in request.args):
        raise ValueError()
    data = dict(request.args)
    if not repo.member_feature_consent(data['member_id'], 'voice_reminders'):
        return jsonify(error='이 구성원의 음성 식사 알림 동의가 만료되거나 철회됐어요.',code='voice_consent_required'),403
    data['attempt'] = int(data['attempt'])
    voice.verify(repo, config(), data)
    if request.mimetype not in {'audio/webm','audio/mp4','audio/ogg','audio/wav'}:
        raise ValueError()
    audio = request.stream.read(2*1024*1024+1)
    if not 0 < len(audio) <= 2*1024*1024:
        return jsonify(error='음성은 2MB 이하로 보내 주세요.'),413
    try:
        from .local_stt import transcribe_audio_bytes
        text = (current_app.config.get('B_STT_TRANSCRIBER') or transcribe_audio_bytes)(audio)
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 500:
            raise ValueError()
        if not repo.member_feature_consent(data['member_id'], 'voice_reminders'):
            return jsonify(error='이 구성원의 음성 식사 알림 동의가 만료되거나 철회됐어요.',code='voice_consent_required'),403
        # Recheck the current meal after inference; never apply a stale action.
        voice.verify(repo, config(), data)
        with repo.db:
            voice.delivery_result(repo, {**data, 'status': 'received'})
        return jsonify(action=voice.action_from(text), confirmation_required=True)
    except Exception:
        return jsonify(error='음성을 확인하지 못했어요. 화면에서 선택해 주세요.'),503
