"""Explicit account-scoped maintenance; default dry-run, no auto activation.

Run as python -m scripts.ops.run_meal_maintenance. Never accepts a DSN argument.
"""
import argparse
from contextlib import closing
from datetime import date, datetime, timezone, timedelta
import json
from pathlib import Path

from app.services.lg_kini_ids import entity_id
from app.services.lg_kini_repository import Repository, enabled
from app.services.recommendation_repository import open_db


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job', choices=('reminders','nutrition'))
    parser.add_argument('--accounts-file', required=True)
    parser.add_argument('--start', type=date.fromisoformat)
    parser.add_argument('--end', type=date.fromisoformat)
    parser.add_argument('--recent-days',type=int)
    parser.add_argument('--references-file')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.recent_days is not None:
            if args.start or args.end or not 1<=args.recent_days<=367:raise ValueError('invalid_period')
            from app.services.meal_reporting import kst_today
            args.end=kst_today();args.start=args.end-timedelta(days=args.recent_days-1)
        references=()
        if args.references_file:
            path=Path(args.references_file)
            if path.stat().st_size>2*1024*1024:raise ValueError('reference_file_too_large')
            references=json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(references,list) or len(references)>10000:raise ValueError('invalid_references')
        if not enabled():
            raise ValueError('contract_required')
        accounts = [entity_id(v.strip()) for v in Path(args.accounts_file).read_text(encoding='utf-8').splitlines() if v.strip()]
        if not accounts or len(accounts) > 100 or len(accounts) != len(set(accounts)):
            raise ValueError('invalid_allowlist')
        if args.job == 'nutrition' and (not args.start or not args.end):
            raise ValueError('period_required')
        if args.job == 'reminders':
            from app.services.lg_kini_reminders import configuration, evaluate, ReminderStoreError
            config = configuration()
            if not config:
                raise ValueError('reminder_policy_pending')
        changed = 0
        for account in accounts:
            with closing(open_db()) as db:
                db.set_lg_scope(account_id=account)
                if not db.execute('SELECT id FROM kini_private.accounts WHERE id=? AND active=TRUE', (account,)).fetchone():
                    raise ValueError('account_unavailable')
                repo = Repository(db, account)
                if args.job == 'nutrition':
                    from app.services.verified_nutrition_recalc import recalculate
                    changed += recalculate(repo,args.start,args.end,references=references,apply=args.apply)['candidate_records']
                else:
                    # A dry-run evaluates real DB constraints too, then rolls
                    # back every claim. No delivery payload or identity output.
                    result = evaluate(repo, config, now=datetime.now(timezone.utc))
                    if result.hold_reason or any(d.outcome == 'hold' and d.reason != 'draft_in_progress' for d in result.decisions):
                        raise ReminderStoreError()
                    changed += len(result.intents)
                    db.commit() if args.apply else db.rollback()
        print(json.dumps({'status':'completed','job':args.job,'applied':args.apply,'changed':changed}))
        return 0
    except Exception:
        print(json.dumps({'status':'failed','code':'meal_maintenance_not_completed'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
