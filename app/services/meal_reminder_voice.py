"""Single-delivery reminder claims. Audio and transcripts are never persisted."""
from datetime import datetime, timedelta, timezone, time
import json
import re
from uuid import uuid4

from modules.meal_record.meal_reminders import KST, MealKey
from .lg_kini_reminders import ReminderStore, active
from .lg_kini_repository import uid, obj
from .lg_kini_ids import entity_id
from .private_nonces import server_nonce, runtime_key


def key_from(data, account):
    from datetime import date
    if type(data.get('attempt')) is not int or data['attempt'] < 1:
        raise ValueError('알림 회차를 확인해 주세요.')
    return MealKey(account, entity_id(data['member_id']), date.fromisoformat(data['meal_date']), data['meal_slot'])


def eligible(repo, config, data, now):
    key = key_from(data, repo.account_id)
    repo.members([key.member_id])
    local = now.astimezone(KST)
    if key.meal_date != local.date() or not time(8) <= local.time().replace(tzinfo=None) <= time(21):
        raise ValueError('오늘 알림만 음성으로 안내해요.')
    choices = active(repo, config, now=now)
    if not any(r['member_id'] == key.member_id and r['meal_slot'] == key.meal_slot
               and r['attempt'] == data['attempt'] for r in choices):
        raise ValueError('알림 상태가 바뀌었어요.')
    return key


def claim(repo, config, data, *, now=None):
    now = now or datetime.now(timezone.utc)
    key = eligible(repo, config, data, now)
    store = ReminderStore(repo, draft_policy=config['draft'])
    state = store.get_reminder(key)
    token = str(uuid4())
    delivery = {'claim_id': token, 'attempt': state.attempt, 'status': 'claimed',
                'claimed_at': now.isoformat(), 'expires_at': (now + timedelta(seconds=90)).isoformat()}
    result = repo.db.execute("""UPDATE kini_private.operation_logs
        SET details=jsonb_set(details,'{voice_delivery}',?::jsonb)
        WHERE account_id=? AND member_id=? AND category='reminder'
          AND event_name='meal_record_reminder' AND dedupe_key=?
          AND (details->>'revision')::int=?
          AND COALESCE((details->'voice_delivery'->>'attempt')::int,0)<>?""",
        (json.dumps({**delivery, 'claim_id': server_nonce(token)}), repo.account_id, key.member_id, key.dedupe_key, state.revision, state.attempt))
    if result.rowcount != 1:
        return None
    return delivery


def verify(repo, config, data, *, now=None):
    now = now or datetime.now(timezone.utc)
    key = eligible(repo, config, data, now)
    row = repo.db.execute("""SELECT details FROM kini_private.operation_logs WHERE account_id=?
        AND category='reminder' AND event_name='meal_record_reminder' AND dedupe_key=?""",
        (repo.account_id, key.dedupe_key)).fetchone()
    value = obj(row['details']).get('voice_delivery', {}) if row else {}
    if (runtime_key(value.get('claim_id')) != uid(data['claim_id']) or value.get('attempt') != data['attempt']
            or value.get('status') not in ('claimed','played')
            or now >= datetime.fromisoformat(value['expires_at'])):
        raise ValueError('음성 안내 시간이 끝났어요. 화면에서 확인해 주세요.')
    return key, {**value, 'claim_id': runtime_key(value['claim_id'])}


def delivery_result(repo, data):
    key = key_from(data, repo.account_id)
    status = data['status']
    if status not in ('played', 'failed', 'suppressed', 'no_response', 'received'):
        raise ValueError('전달 결과를 확인해 주세요.')
    # Update only metadata for the original claim, even if its meal was just saved.
    result = repo.db.execute("""UPDATE kini_private.operation_logs
        SET details=jsonb_set(details,'{voice_delivery,status}',to_jsonb(?::text))
        WHERE account_id=? AND member_id=? AND category='reminder'
          AND event_name='meal_record_reminder' AND dedupe_key=?
          AND details->'voice_delivery'->>'claim_id'=?
          AND (details->'voice_delivery'->>'attempt')::int=?
          AND (details->'voice_delivery'->>'status'='claimed'
               OR (?<>'played' AND details->'voice_delivery'->>'status'='played'))""",
        (status, repo.account_id, key.member_id, key.dedupe_key, server_nonce(uid(data['claim_id'])), data['attempt'],status))
    return result.rowcount == 1


def action_from(text):
    """Only unambiguous controls are accepted; never infer a meal or quantity."""
    text = re.sub(r'[\s.!?。]', '', text)
    groups = {'record': ('기록할게', '기록할게요', '기록하기', '기록하자'),
              'not_eaten': ('안먹었어', '안먹었어요', '먹지않았어', '먹지않았어요'),
              'later': ('나중에', '나중에요', '30분뒤에', '삼십분뒤에'),
              'decline': ('알림그만', '이번알림그만', '알려주지마', '그만알려줘')}
    return next((action for action, words in groups.items() if text in words), None)
