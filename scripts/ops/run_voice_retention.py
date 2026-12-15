"""Proposed scheduler wrapper. Dry-run unless --apply; no role/DDL creation."""
import argparse
from contextlib import contextmanager
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
PER_ACCOUNT_SECONDS = 60
RUN_SECONDS = 1200


class JobError(Exception):
    pass


def accounts_from(path):
    # All input is validated before the first child is started.
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise JobError('accounts_file_invalid')
    values = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        try:
            value = line if re.fullmatch(r'H[0-9]{6}', line) else str(UUID(line))
        except ValueError:
            raise JobError('accounts_file_invalid') from None
        if value != line or value in values:
            raise JobError('accounts_file_invalid')
        values.append(value)
    if not values:
        raise JobError('accounts_file_empty')
    return values


def discover_accounts():
    """Validate the direct restricted login before entering the discovery role."""
    import psycopg
    sys.path.insert(0, str(ROOT))
    from scripts.ops.check_voice_retention import check_connection, DISCOVERY_SIGNATURE
    with psycopg.connect(os.environ['KINI_DATABASE_URL'], connect_timeout=8,
            options='-c default_transaction_read_only=on -c statement_timeout=10000') as db:
        check_connection(db, mode='retention')
        with db.transaction():
            db.execute('SET TRANSACTION READ ONLY')
            db.execute('SET LOCAL ROLE kini_voice_retention')
            rows = db.execute('SELECT * FROM ' + DISCOVERY_SIGNATURE).fetchall()
    values = [row[0] for row in rows]
    # Empty is a successful run: there is no conversation-bearing household yet.
    if (len(set(values)) != len(values) or any(not isinstance(v, str) or
            not (re.fullmatch(r'H[0-9]{6}', v) or _canonical_uuid(v)) for v in values)):
        raise JobError('discovery_result_invalid')
    return values


def _canonical_uuid(value):
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


@contextmanager
def job_lock(path):
    import fcntl  # Linux deployment only. This is an OS lock, not a DB lock.
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobError('already_running') from None
        yield
    finally:
        os.close(fd)  # The shared lock file is never unlinked.


def check_environment():
    required = {'KINI_DB_CONTRACT': 'lg_kini_v2', 'KINI_DB_BACKEND': 'postgres',
                'KINI_DB_SCHEMA': 'kini_private', 'KINI_SEED_DEMO': '0'}
    if any(os.environ.get(key) != value for key, value in required.items()):
        raise JobError('environment_invalid')
    if not os.environ.get('KINI_DATABASE_URL'):
        raise JobError('environment_invalid')
    # Dynamic discovery validates TLS, dedicated LOGIN, exact function/ACL and
    # memberships each run. Static review never proves production coverage.


def run(accounts, *, apply, emit, clock=time.monotonic, child=subprocess.run, started=None):
    started = clock() if started is None else started
    failed = completed = attempted = eligible = 0
    for index, account in enumerate(accounts, 1):
        remaining = RUN_SECONDS - (clock() - started)
        if remaining <= 0:
            emit({'event': 'run_deadline', 'code': 'run_timeout'})
            failed += 1
            break
        command = [sys.executable, str(ROOT / 'scripts/ops/purge_recommendation_conversations.py'),
                   '--account-id', account]
        if apply:
            command.append('--apply')
        attempted += 1
        code = 'child_failed'
        try:
            result = child(command, timeout=min(PER_ACCOUNT_SECONDS, remaining),
                           capture_output=True, text=True, check=False)
            if result.returncode == 0:
                payload = json.loads(result.stdout)
                count = payload.get('expired_turns')
                if type(count) is not int or count < 0 or payload.get('applied') is not apply:
                    raise ValueError()
                eligible += count
                completed += 1
                emit({'event': 'account_completed', 'index': index, 'eligible_before': count})
                continue
        except subprocess.TimeoutExpired:
            code = 'account_timeout'
        except (OSError, ValueError, TypeError, AttributeError):
            code = 'child_result_invalid'
        # Never print child stderr/stdout, raw exceptions, account UUID or DSN.
        failed += 1
        emit({'event': 'account_failed', 'index': index, 'code': code})
    emit({'event': 'run_completed', 'status': 'failed' if failed else 'succeeded',
          'mode': 'apply' if apply else 'dry_run', 'accounts_expected': len(accounts),
          'accounts_attempted': attempted, 'accounts_completed': completed,
          'failures': failed, 'eligible_before_total': eligible,
          'duration_seconds': round(clock() - started, 3)})
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--discover-accounts', action='store_true',
                        help='Production default: discover conversation accounts each run')
    source.add_argument('--accounts-file', help='Legacy review only; cannot apply deletion')
    parser.add_argument('--legacy-static-review', action='store_true')
    parser.add_argument('--lock-file', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    run_id = str(uuid4())
    def emit(event):
        print(json.dumps({'run_id': run_id, **event}), flush=True)
    try:
        check_environment()
        if args.accounts_file and (not args.legacy_static_review or args.apply):
            raise JobError('static_roster_review_only')
        if args.legacy_static_review and not args.accounts_file:
            raise JobError('static_roster_review_only')
        with job_lock(args.lock_file):
            started = time.monotonic()
            accounts = accounts_from(args.accounts_file) if args.accounts_file else discover_accounts()
            if time.monotonic() - started >= RUN_SECONDS:
                raise JobError('run_timeout')
            emit({'event': 'run_started', 'mode': 'apply' if args.apply else 'dry_run',
                  'accounts_expected': len(accounts),
                  'discovery_source': 'legacy_static_review' if args.accounts_file else 'database_function',
                  'discovery_completed': not bool(args.accounts_file)})
            def emit_scoped(event):
                emit({'discovery_source': 'legacy_static_review' if args.accounts_file else 'database_function',
                      'discovery_completed': not bool(args.accounts_file), **event})
            return run(accounts, apply=args.apply, emit=emit_scoped, started=started)
    except JobError as error:
        emit({'event': 'run_failed', 'code': str(error)})
        return 75 if str(error) == 'already_running' else 1
    except Exception:
        emit({'event': 'run_failed', 'code': 'scheduler_not_completed'})
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
