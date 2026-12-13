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

ROOT = Path(__file__).resolve().parents[1]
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
    # TLS, dedicated LOGIN role, its memberships and roster completeness must
    # additionally pass the DBA/operator read-only gate before installation.


def run(accounts, *, apply, emit, clock=time.monotonic, child=subprocess.run):
    started = clock()
    failed = completed = attempted = eligible = 0
    for index, account in enumerate(accounts, 1):
        remaining = RUN_SECONDS - (clock() - started)
        if remaining <= 0:
            emit({'event': 'run_deadline', 'code': 'run_timeout'})
            failed += 1
            break
        command = [sys.executable, str(ROOT / 'scripts/purge_recommendation_conversations.py'),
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
    parser.add_argument('--accounts-file', required=True)
    parser.add_argument('--lock-file', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    run_id = str(uuid4())
    def emit(event):
        print(json.dumps({'run_id': run_id, **event}), flush=True)
    try:
        check_environment()
        accounts = accounts_from(args.accounts_file)
        with job_lock(args.lock_file):
            emit({'event': 'run_started', 'mode': 'apply' if args.apply else 'dry_run',
                  'accounts_expected': len(accounts)})
            return run(accounts, apply=args.apply, emit=emit)
    except JobError as error:
        emit({'event': 'run_failed', 'code': str(error)})
        return 75 if str(error) == 'already_running' else 1
    except Exception:
        emit({'event': 'run_failed', 'code': 'scheduler_not_completed'})
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
