"""Tenant-scoped voice-text retention. Dry-run by default; never creates roles.

Run under an operator-provisioned scheduler identity with membership in the
NOLOGIN kini_voice_retention role. The normal app identity must not have it.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from app.services.recommendation_repository import open_db
from app.services.lg_kini_ids import entity_id


def purge(db, account_id, *, apply=False):
    account_id=entity_id(account_id)
    with db:
        db.set_lg_scope(account_id=account_id)
        db.execute('SET LOCAL ROLE kini_voice_retention')
        count=db.execute('SELECT count(*) AS n FROM kini_private.conversation_turns '
            'WHERE account_id=? AND expires_at<=CURRENT_TIMESTAMP',(account_id,)).fetchone()['n']
        if apply:
            db.execute('DELETE FROM kini_private.conversation_turns WHERE account_id=? AND expires_at<=CURRENT_TIMESTAMP',
                (account_id,))
            db.execute('DELETE FROM kini_private.conversation_sessions s WHERE account_id=? '
                'AND NOT EXISTS (SELECT 1 FROM kini_private.conversation_turns t WHERE t.account_id=s.account_id AND t.session_id=s.id) '
                "AND (s.status<>'active' OR s.last_activity_at<=CURRENT_TIMESTAMP-interval '720 hours')",(account_id,))
    return {'expired_turns':count,'applied':apply}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account-id',required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    try:
        from scripts.ops.check_voice_retention import check_connection, check_environment
        check_environment()
        with closing(open_db()) as db:
            # Only a dedicated least-privileged LOGIN may run this operator CLI.
            check_connection(db._connection)
            result=purge(db,args.account_id,apply=args.apply)
        print(json.dumps(result))
    except Exception:
        print(json.dumps({'status':'failed','code':'retention_not_completed'}))
        raise SystemExit(1)
