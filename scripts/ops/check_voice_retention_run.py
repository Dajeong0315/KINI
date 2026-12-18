"""Read local systemd journal for a successful apply after an explicit deadline.

Exit 0 only for a complete run; 1 for missing, failed, incomplete or dry-run-only.
No notifications are sent. No DB or environment file is opened.
"""
import argparse
from datetime import datetime, timezone
import json
import subprocess


def evaluate(lines, *, not_before):
    latest = None
    last_timestamp = 0
    for line in lines:
        try:
            entry = json.loads(line)
            timestamp = int(entry['__REALTIME_TIMESTAMP']) / 1_000_000
            # Restrict the input to our service; never accept arbitrary journal JSON.
            if entry.get('_SYSTEMD_UNIT') != 'kini-voice-retention.service' or timestamp < not_before.timestamp():
                continue
            message = json.loads(entry['MESSAGE'])
            if (not isinstance(message, dict) or not isinstance(message.get('run_id'), str)
                    or message.get('event') not in {'run_started', 'run_completed', 'run_failed'}):
                continue
            if timestamp >= last_timestamp:
                latest, last_timestamp = message, timestamp
        except (ValueError, TypeError, KeyError):
            continue
    return evaluate_completion(latest)


def evaluate_completion(latest, *, expected_mode='apply'):
    if latest is None:
        return {'status': 'missing', 'code': 'no_retention_run_after_deadline'}
    expected = latest.get('accounts_expected')
    ok = (latest.get('event') == 'run_completed' and latest.get('status') == 'succeeded'
          and latest.get('mode') == expected_mode and type(expected) is int and expected >= 0
          and latest.get('discovery_source') == 'database_function'
          and latest.get('discovery_completed') is True
          and type(latest.get('failures')) is int and latest['failures'] == 0
          and type(latest.get('accounts_attempted')) is int and latest['accounts_attempted'] == expected
          and type(latest.get('accounts_completed')) is int and latest['accounts_completed'] == expected)
    # A proven empty discovery is a valid no-op. Missing/failed/static discovery
    # never proves production coverage. These are not physical deletion counts.
    return {'status': 'succeeded' if ok else 'failed',
            'code': 'complete_apply_observed' if ok else 'latest_run_not_complete_apply'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--not-before', required=True, help='ISO timestamp with timezone, e.g. 2026-12-09T03:00:00+09:00')
    args = parser.parse_args(argv)
    try:
        boundary = datetime.fromisoformat(args.not_before)
        if boundary.tzinfo is None or boundary > datetime.now(timezone.utc):
            raise ValueError()
        # Query one service, bounded output and time; timestamps use UTC epoch.
        output = subprocess.run(['journalctl', '--unit=kini-voice-retention.service',
            '--namespace=kini-voice-retention',
            '--since=@' + str(int(boundary.timestamp())), '--output=json', '--no-pager', '-n', '10000'],
            capture_output=True, text=True, check=True, timeout=10)
        result = evaluate(output.stdout.splitlines(), not_before=boundary)
    except Exception:
        result = {'status': 'failed', 'code': 'retention_journal_check_failed'}
    print(json.dumps(result))
    return 0 if result['status'] == 'succeeded' else 1


if __name__ == '__main__':
    raise SystemExit(main())
