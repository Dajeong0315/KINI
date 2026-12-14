"""Create the synthetic preference-learning fixture for the demo household.

The script is intentionally dry-run by default. It writes only when --apply is
provided and refuses historical conversation rows that would violate the
30-day conversation-retention contract. Meal rows remain the durable source
for the preference snapshot.
"""
import argparse
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.private_nonces import nonce_storage

# 30-day conversation retention as of 2026-12-15. Older dates belong in
# durable meal evidence, not in the retained conversation tables.
START = date(2026, 11, 16)
END = date(2026, 12, 14)
KST = timezone(timedelta(hours=9))
RECIPE = 'kini:shrimp-broccoli-cream-pasta-v1'

MESSAGES = {
    'son': [('브로콜리 들어간 요리가 좋아. 다른 채소보다 브로콜리를 더 잘 먹어.', '브로콜리 선호를 기록할게요.')],
    'mother': [('새우를 좋아하고, 요즘은 체중과 열량을 관리하고 싶어.', '새우 선호와 열량 관리 목표를 확인했어요.')],
    'father': [('당뇨 식단이라 탄수화물과 당류를 조절해야 해.', '등록된 건강 목표와 식사 조건을 확인할게요.')],
}


def payload_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def seed(conn, account_id, members, *, apply):
    now = datetime.now(KST)
    if now.date() - START > timedelta(days=30):
        raise RuntimeError('conversation_retention_would_be_bypassed')
    if not apply:
        return {'status': 'dry_run', 'conversation_rows': sum(len(v) for v in MESSAGES.values()),
                'meal_dates': (START.isoformat(), END.isoformat())}
    with conn.transaction():
        for key, member_id in members.items():
            if key not in MESSAGES:
                continue
            for offset, (user_text, assistant_text) in enumerate(MESSAGES[key]):
                observed = START + timedelta(days=offset * 14)
                sid, tid = str(uuid4()), str(uuid4())
                stamp = datetime.combine(observed, time(12), KST)
                expires = stamp + timedelta(hours=720)
                # The deployed short-id contract requires N23 request keys;
                # this fixture is written directly rather than through the API.
                session_key = nonce_storage(sid)
                turn_key = nonce_storage(tid)
                conn.execute('''INSERT INTO kini_private.conversation_sessions
                    (request_key,account_id,purpose,source_recommendation_id,speaker_member_id,storage_notice_version,
                     retention_policy_version,
                     current_revision,status,started_at,last_activity_at,ended_at)
                    VALUES (%s,%s,'recommendation',NULL,%s,'voice-text-30d-v1','voice-text-30d-v1',1,'ended',%s,%s,%s)
                    ON CONFLICT DO NOTHING''', (session_key, account_id, member_id, stamp, stamp, stamp))
                session_id = conn.execute('SELECT id FROM kini_private.conversation_sessions WHERE account_id=%s AND request_key=%s',
                                          (account_id, session_key)).fetchone()[0]
                conditions = {
                    'meal_type': 'dinner',
                    'cook_time_limit_minutes': None,
                    'menu': {'name': None, 'cuisine': None},
                    'purchase_allowed': False,
                    'nutrition_focus': [],
                    'ingredient_rules': [],
                    'excluded_catalog_recipe_ids': [],
                    'target_recipe_id': None,
                }
                conn.execute('''INSERT INTO kini_private.conversation_turns
                    (request_key,account_id,session_id,base_revision,revision,action,conditions_before,
                     conditions_after,extracted_changes,changed_fields,interpretation_status,decision_status,
                     payload_hash,created_at,expires_at)
                    VALUES (%s,%s,%s,0,1,'refine',%s::jsonb,%s::jsonb,'{}'::jsonb,'[]'::jsonb,
                            'success','proposed',%s,%s,%s)
                    ON CONFLICT DO NOTHING''', (turn_key, account_id, session_id,
                                                json.dumps(conditions), json.dumps(conditions),
                                                payload_hash(user_text), stamp, expires))
                turn_id = conn.execute('SELECT id FROM kini_private.conversation_turns WHERE account_id=%s AND request_key=%s',
                                       (account_id, turn_key)).fetchone()[0]
                for seq, role, input_mode, text in ((1, 'user', 'text', user_text),
                                                     (2, 'assistant', 'system', assistant_text)):
                    conn.execute('''INSERT INTO kini_private.conversation_messages
                        (account_id,session_id,turn_id,sequence_no,role,input_mode,content,created_at,expires_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (id) DO NOTHING''',
                        (account_id, session_id, turn_id, seq, role, input_mode, text,
                         stamp + timedelta(seconds=seq), expires))
        # Durable meal evidence: one confirmed meal per family member per week.
        # Production app roles may intentionally have no direct meals INSERT
        # grant; callers can seed retained conversations independently.
        if os.getenv('KINI_SEED_SKIP_MEALS') != '1':
          for member_id in members.values():
            for observed in (date(2026, 11, 12), date(2026, 11, 19), date(2026, 11, 26),
                             date(2026, 12, 3), date(2026, 12, 10)):
                item = {'recipe_id': RECIPE, 'quantity': 1,
                        'recipe_ref': {'id': RECIPE, 'name': '새우 브로콜리 크림파스타'}}
                feedback = {'taste': 'good', 'seasoning': 'balanced', 'difficulty': 'easy'}
                request_key = str(uuid4())
                conn.execute('''INSERT INTO kini_private.meals
                    (account_id,member_id,meal_date,meal_slot,status,items,feedback,save_request_key,
                     payload_hash,revision,confirmed_at,created_at,updated_at)
                    VALUES (%s,%s,%s,'dinner','confirmed',%s::jsonb,%s::jsonb,%s,%s,1,%s,%s,%s)
                    ON CONFLICT (account_id,member_id,meal_date,meal_slot) DO UPDATE SET
                      items=EXCLUDED.items,feedback=EXCLUDED.feedback,revision=kini_private.meals.revision+1,
                      updated_at=EXCLUDED.updated_at''',
                    (account_id, member_id, observed, json.dumps([item], ensure_ascii=False),
                     json.dumps(feedback), request_key, payload_hash(item),
                     datetime.combine(observed, time(19), KST), datetime.combine(observed, time(19), KST),
                     datetime.combine(observed, time(19), KST)))
    return {'status': 'applied', 'conversation_rows': sum(len(v) for v in MESSAGES.values()),
            'meal_dates': (START.isoformat(), END.isoformat())}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--account-id')
    parser.add_argument('--login-name')
    parser.add_argument('--credentials-file')
    parser.add_argument('--member-id', action='append', nargs=2, metavar=('ROLE', 'ID'))
    parser.add_argument('--list-members', action='store_true')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if os.getenv('KINI_DB_BACKEND') != 'postgres' or not os.getenv('KINI_DATABASE_URL'):
        raise SystemExit('명시적으로 설정한 PostgreSQL 연결이 필요합니다.')
    with psycopg.connect(os.environ['KINI_DATABASE_URL'], connect_timeout=8) as conn:
        if args.list_members:
            for account in conn.execute('SELECT id,household_name FROM kini_private.accounts ORDER BY id'):
                print('ACCOUNT', account[0], account[1])
                for member in conn.execute('SELECT id,name FROM kini_private.members WHERE account_id=%s ORDER BY id', (account[0],)):
                    print('MEMBER', member[0], member[1])
            raise SystemExit(0)
        account_id = args.account_id
        if args.credentials_file:
            payload = json.loads(Path(args.credentials_file).read_text(encoding='utf-8'))
            account_id = account_id or payload.get('household_id')
            if str(account_id).isdigit():
                account_id = f'H{int(account_id):06d}'
        if not account_id and args.login_name:
            account = conn.execute('SELECT id FROM kini_private.accounts WHERE login_name=%s', (args.login_name,)).fetchone()
            if not account:
                raise SystemExit('account_not_found')
            account_id = str(account[0])
        if not account_id:
            raise SystemExit('--account-id 또는 --login-name 중 하나가 필요합니다.')
        conn.execute('SELECT set_config(%s,%s,false)', ('kini.account_id', str(account_id)))
        members = dict(args.member_id or [])
        if args.credentials_file and not members and not all(str(x).isdigit() for x in (payload.get('participant_ids') or [])):
            participants = payload.get('participant_ids') or []
            for role, member_id in zip(('mother', 'son', 'father'), participants):
                members[role] = str(member_id)
        if not members:
            names = {'mother': '엄마', 'son': '아들', 'father': '아빠'}
            for role, name in names.items():
                row = conn.execute('SELECT id FROM kini_private.members WHERE account_id=%s AND name=%s',
                                   (account_id, name)).fetchone()
                if row:
                    members[role] = str(row[0])
        if not members:
            raise SystemExit('members_not_found')
        print(json.dumps(seed(conn, account_id, members, apply=args.apply), ensure_ascii=False))
