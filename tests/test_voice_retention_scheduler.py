"""Synthetic scheduler tests. No DB connection, real child purge or paid API."""
from contextlib import contextmanager, nullcontext, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('scheduler', ROOT / 'scripts/ops/run_voice_retention.py')
scheduler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scheduler)


def result(count=2, applied=False, **overrides):
    return subprocess.CompletedProcess([], overrides.get('returncode', 0),
        overrides.get('stdout', json.dumps({'expired_turns': count, 'applied': applied})),
        'SYNTHETIC_SECRET_MUST_NOT_BE_LOGGED')


class SchedulerTests(unittest.TestCase):
    def roster(self, value):
        directory = tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'accounts'; path.write_text(value, encoding='utf-8')
        return path

    def test_complete_roster_is_validated_before_any_child(self):
        account = str(uuid4()); path = self.roster(account + '\ninvalid')
        with self.assertRaises(scheduler.JobError): scheduler.accounts_from(path)

    def test_duplicate_and_empty_roster_are_errors(self):
        account = str(uuid4())
        for value in ['', '# comment\n', account + '\n' + account]:
            with self.subTest(value=value), self.assertRaises(scheduler.JobError):
                scheduler.accounts_from(self.roster(value))

    def test_roster_preserves_order_without_enumerating_accounts_table(self):
        accounts = [str(uuid4()), str(uuid4())]
        self.assertEqual(scheduler.accounts_from(self.roster('# UUID roster\n' + '\n'.join(accounts))), accounts)

    def test_default_dry_run_uses_existing_tool_and_no_apply(self):
        child = Mock(return_value=result()); events = []; account = str(uuid4())
        self.assertEqual(scheduler.run([account], apply=False, emit=events.append, child=child), 0)
        args, kwargs = child.call_args
        self.assertEqual(args[0][-2:], ['--account-id', account])
        self.assertTrue(args[0][1].endswith('purge_recommendation_conversations.py'))
        self.assertNotIn('--apply', args[0]); self.assertLessEqual(kwargs['timeout'], 60)
        self.assertEqual(events[-1]['mode'], 'dry_run')

    def test_apply_is_explicit_and_per_account_children_are_sequential(self):
        accounts = [str(uuid4()), str(uuid4())]; child = Mock(return_value=result(applied=True)); events = []
        self.assertEqual(scheduler.run(accounts, apply=True, emit=events.append, child=child), 0)
        self.assertEqual(child.call_count, 2)
        self.assertEqual([call.args[0][-2] for call in child.call_args_list], accounts)
        self.assertTrue(all(call.args[0][-1] == '--apply' for call in child.call_args_list))
        self.assertEqual(events[-1]['eligible_before_total'], 4)

    def test_failure_continues_other_accounts_but_never_reports_total_success(self):
        child = Mock(side_effect=[result(returncode=1), result()]); events = []
        self.assertEqual(scheduler.run([str(uuid4()), str(uuid4())], apply=False, emit=events.append, child=child), 1)
        self.assertEqual(child.call_count, 2)
        self.assertEqual(events[-1]['accounts_completed'], 1)
        self.assertEqual(events[-1]['status'], 'failed')

    def test_timeout_is_a_failure_and_does_not_retry(self):
        child = Mock(side_effect=subprocess.TimeoutExpired(['synthetic'], 60,
            output='SYNTHETIC_SECRET_MUST_NOT_BE_LOGGED')); events = []
        self.assertEqual(scheduler.run([str(uuid4())], apply=False, emit=events.append, child=child), 1)
        self.assertEqual(child.call_count, 1)
        self.assertEqual(events[0]['code'], 'account_timeout')
        self.assertNotIn('SYNTHETIC_SECRET', json.dumps(events))

    def test_global_deadline_prevents_new_account_child(self):
        child = Mock(return_value=result()); events = []; clock = Mock(side_effect=[0, 0, 1201, 1201])
        self.assertEqual(scheduler.run([str(uuid4()), str(uuid4())], apply=False,
            emit=events.append, child=child, clock=clock), 1)
        self.assertEqual(child.call_count, 1)
        self.assertEqual(events[-1]['accounts_attempted'], 1)

    def test_invalid_child_results_never_count_as_success(self):
        for payload in ['not-json', '{}', '[]', '{"expired_turns":true,"applied":false}',
                        '{"expired_turns":-1,"applied":false}', '{"expired_turns":1,"applied":true}']:
            with self.subTest(payload=payload):
                events = []; child = Mock(return_value=result(stdout=payload))
                self.assertEqual(scheduler.run([str(uuid4())], apply=False, emit=events.append, child=child), 1)
                self.assertEqual(events[-1]['accounts_completed'], 0)

    def test_logs_never_contain_account_or_child_diagnostics(self):
        account = str(uuid4()); events = []
        scheduler.run([account], apply=True, emit=events.append,
                      child=Mock(return_value=result(returncode=1)))
        self.assertNotIn(account, json.dumps(events)); self.assertNotIn('SYNTHETIC_SECRET', json.dumps(events))

    def test_environment_rejects_sqlite_and_missing_url(self):
        good = {'KINI_DB_CONTRACT': 'lg_kini_v2', 'KINI_DB_BACKEND': 'postgres',
                'KINI_DB_SCHEMA': 'kini_private', 'KINI_SEED_DEMO': '0',
                'KINI_DATABASE_URL': 'synthetic-placeholder-not-used'}
        with patch.dict(os.environ, good, clear=True): scheduler.check_environment()
        for changes in [{'KINI_DB_BACKEND': 'sqlite'}, {'KINI_DATABASE_URL': ''}]:
            with patch.dict(os.environ, {**good, **changes}, clear=True), self.assertRaises(scheduler.JobError):
                scheduler.check_environment()

    def test_lock_contention_never_starts_purge(self):
        @contextmanager
        def locked(_):
            raise scheduler.JobError('already_running')
            yield
        child_job = Mock(); output = io.StringIO()
        with patch.object(scheduler, 'check_environment'), patch.object(scheduler, 'accounts_from', return_value=[str(uuid4())]), \
             patch.object(scheduler, 'job_lock', locked), patch.object(scheduler, 'run', child_job), redirect_stdout(output):
            self.assertEqual(scheduler.main(['--accounts-file', 'synthetic', '--legacy-static-review', '--lock-file', 'synthetic']), 75)
        child_job.assert_not_called(); self.assertIn('already_running', output.getvalue())

    @unittest.skipUnless(os.name == 'posix', 'real flock requires Linux/POSIX')
    def test_real_os_lock_refuses_second_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'job.lock')
            with scheduler.job_lock(path):
                with self.assertRaises(scheduler.JobError):
                    with scheduler.job_lock(path): pass

    @unittest.skipUnless(os.name == 'posix', 'cross-process flock requires Linux/POSIX')
    def test_real_other_process_lock_refuses_job_then_releases(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'job.lock')
            code = ('import fcntl,sys,time; f=open(sys.argv[1],"w"); '
                    'fcntl.flock(f,fcntl.LOCK_EX); print("locked",flush=True); time.sleep(30)')
            owner = subprocess.Popen([sys.executable, '-c', code, path], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(owner.stdout.readline().strip(), 'locked')
                with self.assertRaises(scheduler.JobError):
                    with scheduler.job_lock(path): pass
            finally:
                owner.terminate(); owner.wait(timeout=5); owner.stdout.close()
            with scheduler.job_lock(path): pass

    @unittest.skipUnless(os.name == 'posix', 'child liveness check requires Linux/POSIX')
    def test_real_child_timeout_kills_and_waits_for_child(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / 'scripts/ops').mkdir(parents=True)
            pidfile = root / 'pid'
            (root / 'scripts/ops/purge_recommendation_conversations.py').write_text(
                'import os,time\nfrom pathlib import Path\n'
                f'Path({str(pidfile)!r}).write_text(str(os.getpid()))\ntime.sleep(30)\n', encoding='utf-8')
            events = []
            with patch.object(scheduler, 'ROOT', root), patch.object(scheduler, 'PER_ACCOUNT_SECONDS', 1):
                self.assertEqual(scheduler.run([str(uuid4())], apply=False, emit=events.append), 1)
            self.assertEqual(events[0]['code'], 'account_timeout')
            with self.assertRaises(ProcessLookupError): os.kill(int(pidfile.read_text()), 0)

    @unittest.skipUnless(os.name == 'posix', 'real process check requires Linux/POSIX')
    def test_real_timeout_reaps_child_and_continues_next_account(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / 'child.pid'
            calls = []
            def child(command, **kwargs):
                calls.append(command)
                if len(calls) == 1:
                    script = ('import os,pathlib,sys,time; '
                              'pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)')
                    return subprocess.run([sys.executable, '-c', script, str(pid_file)], **kwargs)
                return result()
            events = []
            with patch.object(scheduler, 'PER_ACCOUNT_SECONDS', 1):
                code = scheduler.run([str(uuid4()), str(uuid4())], apply=False,
                                     emit=events.append, child=child)
            self.assertEqual(code, 1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(events[0]['code'], 'account_timeout')
            self.assertEqual(events[-1]['accounts_completed'], 1)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid_file.read_text()), 0)


if __name__ == '__main__': unittest.main()
