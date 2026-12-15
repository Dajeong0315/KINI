"""보고서 데이터 원천 (담당: 조민준).

- KiniPrivateReportSource: Supabase kini_private의 accounts·members·meals를 **읽기 전용 트랜잭션**으로만 조회한다.
  공용 DB에 쓰거나 스키마를 바꾸지 않는다. 접속 정보는 KINI_PRIVATE_DATABASE_URL(환경변수 또는 현재 폴더 .env).
- JsonReportSource: 같은 모양의 JSON 파일(합성 시연 자료·내보낸 자료)을 읽는다. 네트워크 없이 시험할 때 쓴다.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
import json
import os
from typing import Callable
from app.services.lg_kini_ids import entity_id

DSN_ENV = 'KINI_PRIVATE_DATABASE_URL'
_MEMBER_COLUMNS = ('id', 'name', 'age', 'profile', 'allergy_status', 'allergies', 'preferences', 'nutrition_targets')
_MEAL_COLUMNS = ('id', 'member_id', 'meal_date', 'meal_slot', 'status', 'items', 'feedback', 'revision', 'updated_at')


class ReportSourceError(RuntimeError):
    """조회 실패. message는 그대로 사용자에게 보여 줄 한국어 문구다(접속 정보·SQL 원문 없음)."""


def _identifier(value, name: str) -> str:
    try:
        return entity_id(value)
    except ValueError:
        raise ValueError(f'{name}의 ID 형식을 확인해 주세요.') from None


def _error_message(error) -> str:
    import psycopg
    if isinstance(error, psycopg.errors.InsufficientPrivilege):
        return '접속은 됐지만 kini_private을 읽을 권한이 없어요. 읽기 권한이 있는 역할이 필요해요.'
    if isinstance(error, (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName)):
        return '접속한 DB에 kini_private 스키마나 테이블이 없어요. 올바른 프로젝트인지 확인해 주세요.'
    if isinstance(error, psycopg.OperationalError):
        return '접속에 실패했어요. 접속 주소의 호스트·포트·사용자·비밀번호와 네트워크를 확인해 주세요.'
    return f'kini_private 조회에 실패했어요({type(error).__name__}).'


class KiniPrivateReportSource:
    def __init__(self, connect: Callable, *, schema: str = 'kini_private'):
        self._connect, self._schema = connect, schema

    def _query(self, statement: str, params: tuple) -> list[tuple]:
        import psycopg
        from psycopg import sql
        try:
            with closing(self._connect()) as conn:
                conn.read_only = True                     # 이 연결의 모든 트랜잭션을 읽기 전용으로
                rows = conn.execute(sql.SQL(statement).format(schema=sql.Identifier(self._schema)), params).fetchall()
                conn.rollback()
                return rows
        except psycopg.Error as error:
            raise ReportSourceError(_error_message(error)) from None

    def accounts(self) -> list[dict]:
        return [{'account_id': r[0], 'household_name': r[1]} for r in self._query(
            'SELECT id::text, household_name FROM {schema}.accounts ORDER BY created_at, id', ())]

    def members(self, account_id, member_id=None) -> list[dict]:
        params = [_identifier(account_id, '--account')]
        clause = ''
        if member_id:
            clause, params = ' AND id=%s', [*params, _identifier(member_id, '--member')]
        rows = self._query(f'SELECT id::text, name, age, profile, allergy_status, allergies, preferences, '
                           f'nutrition_targets FROM {{schema}}.members WHERE account_id=%s{clause} '
                           f'ORDER BY created_at, id', tuple(params))
        return [dict(zip(_MEMBER_COLUMNS, r)) for r in rows]

    def meals(self, account_id, start: date, end: date, member_ids) -> list[dict]:
        ids = [_identifier(m, 'member_id') for m in member_ids]
        if not ids:
            return []
        marks = ','.join('%s' for _ in ids)
        rows = self._query(f'''SELECT id::text, member_id::text, meal_date, meal_slot, status, items, feedback,
                                     revision, updated_at
                              FROM {{schema}}.meals
                              WHERE account_id=%s AND meal_date BETWEEN %s AND %s AND member_id IN ({marks})
                              ORDER BY meal_date, meal_slot, updated_at''',
                           (_identifier(account_id, '--account'), start, end, *ids))
        return [dict(zip(_MEAL_COLUMNS, r)) for r in rows]


def _dsn_from_dotenv(path: str = '.env') -> str:
    """현재 폴더 .env에서 KINI_PRIVATE_DATABASE_URL 한 줄만 읽는다."""
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                name, sep, value = line.strip().partition('=')
                if sep and name.strip() == DSN_ENV:
                    return value.strip().strip('"').strip("'")
    except OSError:
        pass
    return ''


def connect_from_env() -> Callable:
    try:
        import psycopg
    except ImportError:
        raise ReportSourceError('psycopg가 설치되지 않았어요. pip install "psycopg[binary]>=3.2,<4" 를 실행해 주세요.') from None
    dsn = os.environ.get(DSN_ENV, '').strip() or _dsn_from_dotenv()
    if not dsn:
        raise ReportSourceError(f'{DSN_ENV}에 kini_private을 읽을 수 있는 PostgreSQL 접속 주소를 넣어 주세요 '
                                '(환경변수 또는 현재 폴더 .env). 접속 없이 시험하려면 --sample을 쓰세요.')
    if dsn.lower().startswith(('http://', 'https://')):
        raise ReportSourceError(f'{DSN_ENV}에 웹 주소가 들어 있어요. PostgreSQL 접속 문자열(postgresql://…)을 넣어 주세요.')
    return lambda: psycopg.connect(dsn, connect_timeout=10)


class JsonReportSource:
    """{"accounts": [{"id", "household_name", "members": [...], "meals": [...]}]} 모양의 자료."""

    def __init__(self, data: dict):
        self._accounts = {str(a['id']): a for a in data.get('accounts', [])}

    @classmethod
    def from_file(cls, path: str) -> 'JsonReportSource':
        try:
            with open(path, encoding='utf-8') as handle:
                return cls(json.load(handle))
        except (OSError, ValueError) as error:
            raise ReportSourceError(f'자료 파일을 읽지 못했어요({type(error).__name__}).') from None

    def _account(self, account_id) -> dict:
        account = self._accounts.get(_identifier(account_id, '--account'))
        if account is None:
            raise ReportSourceError('해당 가구 계정을 찾을 수 없어요.')
        return account

    def accounts(self) -> list[dict]:
        return [{'account_id': k, 'household_name': a.get('household_name')} for k, a in self._accounts.items()]

    def members(self, account_id, member_id=None) -> list[dict]:
        members = [dict(m, id=str(m['id'])) for m in self._account(account_id).get('members', [])]
        if member_id:
            wanted = _identifier(member_id, '--member')
            members = [m for m in members if m['id'] == wanted]
        return members

    def meals(self, account_id, start: date, end: date, member_ids) -> list[dict]:
        wanted = {str(m) for m in member_ids}
        out = []
        for meal in self._account(account_id).get('meals', []):
            day = date.fromisoformat(str(meal['meal_date']))
            if start <= day <= end and str(meal['member_id']) in wanted:
                out.append(dict(meal, meal_date=day))
        return out
