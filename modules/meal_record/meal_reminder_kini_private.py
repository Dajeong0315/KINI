"""미기록 식사 감지의 kini_private(v2) 연결과 실행 진입점 (담당: 조민준).

- KiniPrivateMealSource: kini_private의 members·meals를 **읽기 전용 트랜잭션**으로만 조회한다.
  공용 DB에 쓰거나 스키마를 바꾸지 않는다.
- SqliteReminderStateStore: 안내 상태(중복 방지·나중에·거절)를 로컬 SQLite 파일에 둔다.
  공용 DB의 안내 상태 저장 위치는 김재웅 님 결정 전이므로(문서 10절) 임시로 로컬에 둔다.
  UNIQUE 키 + revision 조건부 갱신으로 운영 저장소가 지켜야 할 원자적 조건을 그대로 구현했다.
- 접속 정보는 환경변수 KINI_PRIVATE_DATABASE_URL에서만 읽는다(명령행 인자로 받지 않는다).

실행 예 (<계정 UUID>는 accounts 결과의 account_id로 바꿔 넣는다):
  python -m modules.meal_record.meal_reminder_kini_private accounts
  python -m modules.meal_record.meal_reminder_kini_private members  --account <계정 UUID>
  python -m modules.meal_record.meal_reminder_kini_private evaluate --account <계정 UUID> --cooking-state idle
  python -m modules.meal_record.meal_reminder_kini_private respond  --account <UUID> --member <UUID> --slot lunch --action later --attempt 1
  python -m modules.meal_record.meal_reminder_kini_private list     --account <계정 UUID>
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime
import json
import os
import sqlite3
import sys
from typing import Callable
import uuid

from .meal_reminders import (
    ACTIONS, COOKING_STATES, KST, MEAL_SLOTS, MealKey, ReminderState, ReminderStoreError,
    evaluate_household, list_active, respond, to_kst,
)

DSN_ENV = 'KINI_PRIVATE_DATABASE_URL'
DEFAULT_STATE_DB = '.meal_reminder_state.sqlite3'
_MEAL_STATUS = {'confirmed': 'recorded', 'skipped': 'skipped'}


def _uuid(value, name) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise ValueError(f'{name} must be a UUID') from None


def _error_kind(error) -> str:
    """psycopg 오류를 사람이 조치할 수 있는 분류로 바꾼다. 서버 메시지 원문은 쓰지 않는다."""
    import psycopg
    if isinstance(error, psycopg.errors.InsufficientPrivilege):
        return 'permission_denied'
    if isinstance(error, (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName)):
        return 'schema_or_table_missing'
    if isinstance(error, psycopg.errors.ReadOnlySqlTransaction):
        return 'read_only_violation'
    if isinstance(error, psycopg.OperationalError):
        return 'connection_failed'
    return type(error).__name__


_HELP = {
    'connection_failed': '접속에 실패했습니다. 접속 주소의 호스트·포트·사용자·비밀번호와 네트워크를 확인해 주세요.',
    'permission_denied': '접속은 됐지만 kini_private을 읽을 권한이 없습니다. 읽기 권한이 있는 역할이 필요합니다.',
    'schema_or_table_missing': '접속한 DB에 kini_private 스키마나 테이블이 없습니다. 올바른 프로젝트인지 확인해 주세요.',
}


class KiniPrivateMealSource:
    """kini_private.members·meals 읽기 전용 조회.

    draft_status: 작성 중 기록(meals.status='draft')을 무엇으로 볼지. 결정 전이라 기본값은
    'unrecorded'(완료 아님)이며 문서 10절 2번 결정에 따라 바꾼다.
    """

    def __init__(self, connect: Callable, *, schema: str = 'kini_private', draft_status: str = 'unrecorded'):
        if draft_status not in ('unrecorded', 'recorded'):
            raise ValueError("draft_status must be 'unrecorded' or 'recorded'")
        self._connect, self._schema, self._draft = connect, schema, draft_status

    def _query(self, statement: str, params: tuple) -> list[tuple]:
        import psycopg
        from psycopg import sql
        try:
            with closing(self._connect()) as conn:
                conn.read_only = True                       # 이 연결의 모든 트랜잭션을 읽기 전용으로
                rows = conn.execute(sql.SQL(statement).format(schema=sql.Identifier(self._schema)), params).fetchall()
                conn.rollback()
                return rows
        except psycopg.Error as error:
            # 접속 정보·SQL 원문을 메시지에 넣지 않는다
            raise ReminderStoreError(f'kini_private read failed: {_error_kind(error)}') from None

    def check(self) -> None:
        """접속과 스키마 조회 권한만 확인한다(행 수는 RLS에 따라 0일 수 있음)."""
        self._query('SELECT 1 FROM {schema}.members LIMIT 1', ())

    def accounts(self) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self._query(
            'SELECT id::text, household_name FROM {schema}.accounts ORDER BY created_at, id', ())]

    def members(self, household_id) -> list[str]:
        rows = self._query('SELECT id::text FROM {schema}.members WHERE account_id=%s ORDER BY created_at, id',
                           (_uuid(household_id, 'household_id'),))
        return [row[0] for row in rows]

    def member_names(self, household_id) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self._query(
            'SELECT id::text, name FROM {schema}.members WHERE account_id=%s ORDER BY created_at, id',
            (_uuid(household_id, 'household_id'),))]

    def meal_times(self, household_id, member_id) -> dict:
        rows = self._query('SELECT reminder_settings FROM {schema}.members WHERE account_id=%s AND id=%s',
                           (_uuid(household_id, 'household_id'), _uuid(member_id, 'member_id')))
        if not rows:
            raise ReminderStoreError('member not visible')
        return dict(rows[0][0] or {})

    def meal_status(self, key: MealKey) -> str:
        """정확히 같은 (계정, 구성원, 식사 날짜, 끼니)의 meals 행만 본다.

        구성원 행이 보이지 않으면(삭제·권한·RLS) 미기록으로 추정하지 않고 오류로 올린다.
        """
        rows = self._query(
            '''SELECT (SELECT status FROM {schema}.meals
                        WHERE account_id=m.account_id AND member_id=m.id AND meal_date=%s AND meal_slot=%s)
               FROM {schema}.members m WHERE m.account_id=%s AND m.id=%s''',
            (key.meal_date, key.meal_slot, _uuid(key.household_id, 'household_id'), _uuid(key.member_id, 'member_id')))
        if not rows:
            raise ReminderStoreError('member not visible')
        status = rows[0][0]
        if status is None:
            return 'unrecorded'
        if status == 'draft':
            return self._draft
        if status not in _MEAL_STATUS:
            raise ReminderStoreError('unknown meal status')
        return _MEAL_STATUS[status]


class SqliteReminderStateStore:
    """로컬 SQLite 안내 상태 저장소. 삽입은 UNIQUE 키, 갱신은 revision 조건으로 원자적으로 처리한다."""

    _COLUMNS = ('household_id', 'member_id', 'meal_date', 'meal_slot', 'status', 'attempt', 'revision',
                'updated_at', 'next_due_at', 'last_action', 'resolution')

    def __init__(self, path: str):
        self._path = path
        self._run('''CREATE TABLE IF NOT EXISTS meal_reminder_states(
            household_id TEXT NOT NULL, member_id TEXT NOT NULL, meal_date TEXT NOT NULL, meal_slot TEXT NOT NULL,
            status TEXT NOT NULL, attempt INTEGER NOT NULL, revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
            next_due_at TEXT, last_action TEXT, resolution TEXT,
            PRIMARY KEY(household_id, member_id, meal_date, meal_slot))''')

    def _run(self, statement, params=()):
        try:
            with closing(sqlite3.connect(self._path, timeout=10)) as conn, conn:
                cursor = conn.execute(statement, params)
                return cursor.fetchall(), cursor.rowcount
        except sqlite3.Error as error:
            raise ReminderStoreError(f'reminder state store failed: {type(error).__name__}') from None

    @staticmethod
    def _row(state: ReminderState) -> tuple:
        k = state.key
        return (k.household_id, k.member_id, k.meal_date.isoformat(), k.meal_slot, state.status, state.attempt,
                state.revision, state.updated_at.isoformat(),
                state.next_due_at.isoformat() if state.next_due_at else None, state.last_action, state.resolution)

    @staticmethod
    def _state(row) -> ReminderState:
        hid, mid, day, slot, status, attempt, revision, updated, due, action, resolution = row
        return ReminderState(MealKey(hid, mid, date.fromisoformat(day), slot), status, attempt, revision,
                             datetime.fromisoformat(updated), datetime.fromisoformat(due) if due else None,
                             action, resolution)

    def get_reminder(self, key):
        rows, _ = self._run(f'SELECT {",".join(self._COLUMNS)} FROM meal_reminder_states WHERE household_id=? '
                            'AND member_id=? AND meal_date=? AND meal_slot=?',
                            (key.household_id, key.member_id, key.meal_date.isoformat(), key.meal_slot))
        return self._state(rows[0]) if rows else None

    def list_reminders(self, household_id, meal_date):
        rows, _ = self._run(f'SELECT {",".join(self._COLUMNS)} FROM meal_reminder_states '
                            'WHERE household_id=? AND meal_date=? ORDER BY member_id, meal_slot',
                            (str(household_id), meal_date.isoformat()))
        return [self._state(row) for row in rows]

    def insert_reminder(self, state):
        _, count = self._run(f'INSERT INTO meal_reminder_states({",".join(self._COLUMNS)}) '
                             f'VALUES ({",".join("?" * len(self._COLUMNS))}) ON CONFLICT DO NOTHING', self._row(state))
        return count == 1

    def replace_reminder(self, state, expected_revision):
        row = self._row(state)
        _, count = self._run('''UPDATE meal_reminder_states SET status=?, attempt=?, revision=?, updated_at=?,
                next_due_at=?, last_action=?, resolution=?
                WHERE household_id=? AND member_id=? AND meal_date=? AND meal_slot=? AND revision=?''',
                             (*row[4:], *row[:4], expected_revision))
        return count == 1


class CombinedReminderStore:
    """기록 상태는 source(kini_private 읽기 전용), 안내 상태는 states(로컬)에서 다룬다."""

    def __init__(self, source, states):
        self.source, self.states = source, states
        self.members, self.meal_times, self.meal_status = source.members, source.meal_times, source.meal_status
        self.get_reminder, self.list_reminders = states.get_reminder, states.list_reminders
        self.insert_reminder, self.replace_reminder = states.insert_reminder, states.replace_reminder


# ---------------------------------------------------------------- 실행 진입점

def _dsn_from_dotenv(path: str = '.env') -> str:
    """현재 폴더 .env에서 KINI_PRIVATE_DATABASE_URL 한 줄만 읽는다(다른 값은 읽지 않는다)."""
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                name, sep, value = line.strip().partition('=')
                if sep and name.strip() == DSN_ENV:
                    return value.strip().strip('"').strip("'")
    except OSError:
        pass
    return ''


def _connect_from_env():
    import psycopg
    dsn = os.environ.get(DSN_ENV, '').strip() or _dsn_from_dotenv()
    if not dsn:
        raise SystemExit(f'{DSN_ENV}에 kini_private을 읽을 수 있는 PostgreSQL 접속 주소를 넣어 주세요 '
                         '(환경변수 또는 현재 폴더 .env). SUPABASE_URL·API 키(REST)로는 kini_private을 읽을 수 없습니다.')
    if dsn.lower().startswith(('http://', 'https://')):
        raise SystemExit(f'{DSN_ENV}에 웹 주소(https://…)가 들어 있습니다. Supabase 대시보드 Connect 메뉴의 '
                         'PostgreSQL 접속 문자열(postgresql://…)을 넣어 주세요.')
    try:
        psycopg.conninfo.conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        raise SystemExit(f'{DSN_ENV}의 접속 문자열 형식이 올바르지 않습니다. '
                         '비밀번호에 @ : / # 같은 문자가 있으면 URL 인코딩이 필요합니다.') from None
    return lambda: psycopg.connect(dsn, connect_timeout=10)


def _now(value: str | None) -> datetime:
    if not value:
        return datetime.now(KST)
    parsed = datetime.fromisoformat(value)
    return to_kst(parsed if parsed.utcoffset() is not None else parsed.replace(tzinfo=KST))


def main(argv=None, *, connect=None, out=sys.stdout) -> int:
    parser = argparse.ArgumentParser(prog='meal_reminder_kini_private', description='미기록 식사 감지 (kini_private 읽기 전용)')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('accounts', help='읽을 수 있는 가구 계정 목록(UUID 확인용)')
    for name in ('members', 'evaluate', 'list', 'respond'):
        p = sub.add_parser(name)
        p.add_argument('--account', required=True, help='kini_private.accounts.id (가구 계정 UUID)')
        p.add_argument('--now', help='평가 시각 ISO 8601. 시간대가 없으면 KST. 생략 시 현재 시각')
        p.add_argument('--state-db', default=DEFAULT_STATE_DB, help='로컬 안내 상태 SQLite 파일')
        p.add_argument('--draft-status', choices=('unrecorded', 'recorded'), default='unrecorded')
        if name == 'evaluate':
            p.add_argument('--cooking-state', choices=COOKING_STATES, default='unknown')
        if name == 'respond':
            p.add_argument('--member', required=True)
            p.add_argument('--slot', required=True, choices=MEAL_SLOTS)
            p.add_argument('--date', help='식사 날짜 YYYY-MM-DD. 생략 시 --now의 KST 날짜')
            p.add_argument('--action', required=True, choices=ACTIONS)
            p.add_argument('--attempt', required=True, type=int)
    args = parser.parse_args(argv)
    try:
        result = _run(args, connect)
    except ReminderStoreError as error:
        kind = str(error).rsplit(': ', 1)[-1]
        print(_HELP.get(kind, f'kini_private 조회에 실패했습니다({kind}).'), file=sys.stderr)
        return 2
    except ValueError as error:
        print(f'입력값을 확인해 주세요: {error}', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2), file=out)
    return 0


def _run(args, connect):
    source = KiniPrivateMealSource(connect or _connect_from_env(),
                                   draft_status=getattr(args, 'draft_status', 'unrecorded'))
    source.check()                       # 접속 실패를 '보류'와 구분해 먼저 알린다
    if args.command == 'accounts':
        return [{'account_id': aid, 'household_name': name} for aid, name in source.accounts()]
    now = _now(args.now)
    account = _uuid(args.account, '--account')
    store = CombinedReminderStore(source, SqliteReminderStateStore(args.state_db))
    if args.command == 'members':
        result = [{'member_id': mid, 'name': name} for mid, name in source.member_names(account)]
    elif args.command == 'evaluate':
        evaluation = evaluate_household(store, account, now=now, cooking_state=args.cooking_state)
        result = {'evaluated_at': now.isoformat(), 'hold_reason': evaluation.hold_reason,
                  'next_evaluation_at': evaluation.next_evaluation_at.isoformat() if evaluation.next_evaluation_at else None,
                  'decisions': [d.to_dict() for d in evaluation.decisions]}
    elif args.command == 'list':
        result = [i.to_dict() for i in list_active(store, account, now=now)]
    else:
        key = MealKey(account, _uuid(args.member, '--member'),
                      date.fromisoformat(args.date) if args.date else now.date(), args.slot)
        r = respond(store, key, args.action, attempt=args.attempt, now=now)
        result = {'accepted': r.accepted, 'reason': r.reason, 'status': r.state.status if r.state else None,
                  'record_context': r.record_context, 'skip_request': r.skip_request,
                  'next_evaluation_at': r.next_evaluation_at.isoformat() if r.next_evaluation_at else None}
    return result


if __name__ == '__main__':
    raise SystemExit(main())
