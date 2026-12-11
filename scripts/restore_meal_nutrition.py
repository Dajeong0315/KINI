"""Restore one audited completion only if the meal has not changed since then."""
import argparse
from contextlib import closing
import json

from app.services.lg_kini_ids import entity_id
from app.services.lg_kini_repository import Repository, enabled, uid
from app.services.recommendation_repository import open_db
from app.services.verified_nutrition_recalc import restore


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account-id',required=True)
    parser.add_argument('--audit-id',required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args(argv)
    try:
        if not enabled():raise ValueError()
        account=entity_id(args.account_id)
        with closing(open_db()) as db:
            db.set_lg_scope(account_id=account)
            result=restore(Repository(db,account),uid(args.audit_id),apply=args.apply)
        print(json.dumps({'status':'completed',**result}))
        return 0
    except Exception:
        print(json.dumps({'status':'failed','code':'nutrition_restore_not_completed'}))
        return 1


if __name__=='__main__':raise SystemExit(main())
