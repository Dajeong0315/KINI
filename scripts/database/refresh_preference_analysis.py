"""Explicit member-scoped preference refresh. Default: calculate without writes."""
import argparse
from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.services.lg_kini_ids import entity_id
from app.services.lg_kini_repository import Repository
from app.services.meal_reporting import kst_today
from app.services.preference_analysis import refresh_member
from app.services.recommendation_repository import open_db


def refresh(db, account_id, member_ids, *, today=None, apply=False):
    account_id = entity_id(account_id)
    if not member_ids:
        raise ValueError('분석할 구성원을 지정해 주세요.')
    with db:
        db.set_lg_scope(account_id=account_id)
        repo = Repository(db, account_id)
        people = repo.members(member_ids)
        return [refresh_member(repo, person, today=today or kst_today(), apply=apply) for person in people]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account-id', required=True)
    parser.add_argument('--member-id', action='append', required=True)
    parser.add_argument('--as-of', type=date.fromisoformat)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        if os.getenv('KINI_DB_BACKEND') != 'postgres':
            raise ValueError('명시적으로 설정한 PostgreSQL 연결이 필요합니다.')
        with closing(open_db()) as db:
            result = refresh(db, args.account_id, args.member_id, today=args.as_of, apply=args.apply)
        # Never print member facts, meal IDs or raw JSON into operator logs.
        print(json.dumps({'status': 'completed', 'applied': args.apply,
                          'members': len(result), 'changed': sum(r['changed'] for r in result),
                          'unchanged': sum(r['unchanged'] for r in result)}))
    except Exception:
        print(json.dumps({'status': 'failed', 'code': 'preference_refresh_not_completed'}))
        raise SystemExit(1)
