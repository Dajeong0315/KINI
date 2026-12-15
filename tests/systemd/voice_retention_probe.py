"""Synthetic probe, run ONLY as root inside the owned network-none PID 1 container.

Stage the two .example units beside this file. Never copy production settings,
the real purge script, credentials or accounts into this environment.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
UNIT = 'kini-voice-retention'
RUNTIME = Path('/run/kini-voice-retention')
CURRENT = Path('/opt/kini-voice-retention/current')
TICKS = RUNTIME / 'synthetic-ticks'


def command(*args, check=True):
    return subprocess.run(args, text=True, capture_output=True, timeout=20, check=check)


def show(unit, key):
    return command('systemctl', 'show', unit, '-p', key, '--value').stdout.strip()


def wait_for(predicate, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.05)
    raise AssertionError('probe deadline exceeded')


def count():
    return len(TICKS.read_text().splitlines()) if TICKS.exists() else 0


WORKLOAD = '''import json,os,signal,subprocess,sys,time
from pathlib import Path
root=Path('/run/kini-voice-retention')
if os.environ['SYNTHETIC_MODE']=='tick':
    with (root/'synthetic-ticks').open('a') as f: f.write(str(time.time())+'\\n')
else:
    signal.signal(signal.SIGTERM,signal.SIG_IGN)
    role=sys.argv[1] if len(sys.argv)>1 and sys.argv[1].startswith('--synthetic-') else '--synthetic-parent'
    (root/(role+'.json')).write_text(json.dumps({'pid':os.getpid(),'cgroup':Path('/proc/self/cgroup').read_text()}))
    if role!='--synthetic-grandchild':
        next_role='--synthetic-child' if role=='--synthetic-parent' else '--synthetic-grandchild'
        subprocess.Popen([sys.executable,__file__,next_role])
    while True: time.sleep(.1)
'''


def main():
    assert sys.argv[1:] == ['--allow-disposable-container']
    assert os.geteuid() == 0
    assert Path('/proc/1/comm').read_text().strip() == 'systemd'
    assert os.environ.get('container') == 'docker'
    assert {p.name for p in Path('/sys/class/net').iterdir()} == {'lo'}
    assert not Path('/opt/kini-b').exists()
    assert not any(k in os.environ for k in ('KINI_DATABASE_URL', 'OPENAI_API_KEY'))
    command('useradd', '--system', '--user-group', '--no-create-home',
            '--shell', '/usr/sbin/nologin', UNIT)
    (CURRENT / '.venv/bin').mkdir(parents=True)
    (CURRENT / 'scripts').mkdir()
    (CURRENT / '.venv/bin/python').symlink_to(sys.executable)
    (CURRENT / 'scripts/ops/run_voice_retention.py').write_text(WORKLOAD)
    # Lifecycle probe only: synthetic preflight never contacts a DB or copies credentials.
    (CURRENT / 'scripts/ops/check_voice_retention.py').write_text('raise SystemExit(0)\n')
    Path('/etc/kini-b').mkdir()
    env = Path('/etc/kini-b/voice-retention.env')
    env.write_text('SYNTHETIC_MODE=hang\n')
    env.chmod(0o600)
    original = (HERE / (UNIT + '.service.example')).read_text()
    service = original.replace('TimeoutStartSec=21min', 'TimeoutStartSec=3s').replace(
        'TimeoutStopSec=20s', 'TimeoutStopSec=1s')
    assert service != original and 'KillMode=control-group' in service
    unit_path = Path('/etc/systemd/system')
    (unit_path / (UNIT + '.service')).write_text(service)
    command('systemctl', 'daemon-reload')
    assert show(UNIT + '.service', 'KillMode') == 'control-group'
    started = time.monotonic()
    outcome = command('systemctl', 'start', UNIT + '.service', check=False)
    elapsed = time.monotonic() - started
    assert outcome.returncode != 0
    assert show(UNIT + '.service', 'Result') == 'timeout'
    assert show(UNIT + '.service', 'ExecMainStatus') == '9'
    records = [json.loads(p.read_text()) for p in RUNTIME.glob('--synthetic-*.json')]
    assert len(records) == 3
    assert all('/' + UNIT + '.service' in r['cgroup'] for r in records)
    wait_for(lambda: all(not Path('/proc/' + str(r['pid'])).exists() for r in records), 5)
    assert 3 <= elapsed < 12
    print(json.dumps({'test': 'timeout_control_group', 'passed': True,
                      'result': 'timeout', 'exit_signal': 9, 'processes_reaped': 3,
                      'elapsed_seconds': round(elapsed, 3)}), flush=True)
    command('systemctl', 'reset-failed', UNIT + '.service')
    env.write_text('SYNTHETIC_MODE=tick\n')
    timer_original = (HERE / (UNIT + '.timer.example')).read_text()
    results = []
    try:
        for persistent in (True, False):
            timer = timer_original.replace('03:00:00 Asia/Seoul', '*:*:0/6 Asia/Seoul').replace(
                'AccuracySec=1min', 'AccuracySec=10ms')
            if persistent:
                timer = timer.replace('Persistent=false', 'Persistent=true')
            else:
                timer = timer.replace('Persistent=true', 'Persistent=false')
            (unit_path / (UNIT + '.timer')).write_text(timer)
            command('systemctl', 'daemon-reload')
            assert show(UNIT + '.timer', 'Persistent') == ('yes' if persistent else 'no')
            baseline = count()
            command('systemctl', 'start', UNIT + '.timer')
            wait_for(lambda: count() > baseline, 10)
            command('systemctl', 'stop', UNIT + '.timer')
            wait_for(lambda: show(UNIT + '.service', 'ActiveState') == 'inactive', 3)
            stopped_count = count()
            stamp = Path('/var/lib/systemd/timers/stamp-' + UNIT + '.timer')
            if persistent:
                assert stamp.exists()
            # Miss at least two 6-second events without changing the shared clock.
            time.sleep(13)
            wait_for(lambda: 1 < time.time() % 6 < 2, 7)
            assert count() == stopped_count
            # Next calendar event is >4s away: a tick in 1.5s proves catch-up.
            start = time.monotonic()
            command('systemctl', 'start', UNIT + '.timer')
            if persistent:
                wait_for(lambda: count() > stopped_count, 1.5)
                latency = time.monotonic() - start
                time.sleep(.6)
                assert count() == stopped_count + 1  # no replay per missed event
            else:
                time.sleep(1.5)
                assert count() == stopped_count
                latency = None
            wait_for(lambda: count() > stopped_count + (1 if persistent else 0), 8)
            command('systemctl', 'stop', UNIT + '.timer')
            result = {'test': 'persistent_catch_up' if persistent else 'nonpersistent_control',
                      'passed': True, 'missed_events_at_least': 2,
                      'immediate_runs': 1 if persistent else 0,
                      'regular_schedule_resumed': True,
                      'catch_up_seconds': round(latency, 3) if latency is not None else None}
            results.append(result)
            print(json.dumps(result), flush=True)
    finally:
        command('systemctl', 'stop', UNIT + '.timer', check=False)
        command('systemctl', 'stop', UNIT + '.service', check=False)
    print(json.dumps({'passed': True, 'checks': 3,
                      'systemd': command('systemctl', '--version').stdout.splitlines()[0],
                      'scope': 'synthetic container, timer stop/start; no host clock change or reboot'}), flush=True)


if __name__ == '__main__':
    main()
