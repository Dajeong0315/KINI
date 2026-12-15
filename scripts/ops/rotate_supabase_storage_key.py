"""B-server operator tool: hidden terminal input, stage, then verify manual retirement.

No key creation/revocation, business-data writes, credential stdout or CLI arguments.
Run as root in a real interactive terminal for --apply. Linux B server only.
"""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import warnings

import requests

PROJECT = 'rgmtyjsmojsfqzdzawvu'
BASE_URL = f'https://{PROJECT}.supabase.co'
APP_HOST = 'kini-b-20261127.tailacd652.ts.net'
APP_URL = f'https://{APP_HOST}:8443'
ENV_FILE = Path('/etc/kini-b/fridge-storage.env')
RUNTIME = Path('/etc/kini-b/runtime.env')
STATE_DIR = Path('/var/backups/kini-b/key-rotation-20261211')
CURRENT = Path('/opt/kini-b/current')


class RotationError(Exception):
    """Messages are constant control codes, never driver/HTTP exception text."""


def read_env(path):
    result = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            result[key.strip()] = value.strip().strip('"').strip("'")
    return result


def private_write(path, content):
    if path.is_symlink():
        raise RotationError('unexpected_symbolic_link')
    tmp = path.with_name(path.name + '.rotation-tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf8', newline='\n') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def save_state(value):
    value['updated_at_utc'] = datetime.now(timezone.utc).isoformat()
    private_write(STATE_DIR / 'state.json', json.dumps(value, indent=2))


@contextmanager
def tailnet_route():
    original = socket.getaddrinfo
    def lookup(host, port, *args, **kwargs):
        return original('100.81.162.14' if host == APP_HOST else host, port, *args, **kwargs)
    socket.getaddrinfo = lookup
    try:
        yield
    finally:
        socket.getaddrinfo = original


def signing_status(http, path, api_key, bearer=None):
    headers = {'apikey': api_key}
    if bearer:
        headers['Authorization'] = 'Bearer ' + bearer
    response = http.post(BASE_URL + '/storage/v1/object/sign/fridge-photos/' + path,
                         headers=headers, json={'expiresIn': 120}, timeout=(3, 8),
                         allow_redirects=False)
    return response.status_code


def validate_publishable(http, value):
    response = http.get(BASE_URL + '/auth/v1/settings', headers={'apikey': value},
                        timeout=(3, 8), allow_redirects=False)
    if response.status_code != 200:
        raise RotationError('publishable_key_project_validation_failed')


def photo_path():
    import re
    import psycopg
    cfg = read_env(RUNTIME)
    with psycopg.connect(cfg['KINI_DATABASE_URL'], connect_timeout=8,
                         options='-c default_transaction_read_only=on -c statement_timeout=10000') as db:
        db.execute('BEGIN READ ONLY')
        db.execute("select set_config('kini.account_id','H000001',true)")
        row = db.execute("SELECT id,latest_photo FROM kini_private.fridges WHERE account_id='H000001'").fetchone()
        if not row or not isinstance(row[1], dict):
            raise RotationError('known_photo_required')
        photo = row[1]
        capture = photo.get('capture_id', '')
        if (not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', capture) or photo.get('bucket') != 'fridge-photos'
                or photo.get('path') != f'{row[0]}/{capture}.jpg'):
            raise RotationError('known_photo_reference_invalid')
        return photo['path']


def check_application(http):
    with tailnet_route():
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                r = http.get(APP_URL + '/health/ready', timeout=(3, 25), allow_redirects=False)
                if r.status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(2)
        else:
            raise RotationError('application_readiness_failed')
        if http.get(APP_URL + '/health/live', timeout=(3, 8), allow_redirects=False).status_code != 200:
            raise RotationError('application_liveness_failed')
        demo = json.loads(Path('/etc/kini-b/step2-demo.json').read_text())
        login = http.post(APP_URL + '/api/auth/login',
                          json={key: demo[key] for key in ('login_name', 'password')},
                          timeout=(3, 15), allow_redirects=False)
        if login.status_code != 200:
            raise RotationError('existing_password_login_failed')
        authorization = {'Authorization': 'Bearer ' + login.json()['access_token']}
        for endpoint in ('/api/members', '/api/fridges/latest-photos'):
            if http.get(APP_URL + endpoint, headers=authorization, timeout=(3, 15),
                        allow_redirects=False).status_code != 200:
                raise RotationError('authenticated_photo_or_member_check_failed')


def hidden_input(prompt):
    if not sys.stdin.isatty():
        raise RotationError('interactive_terminal_required')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass(prompt).strip()


def ensure_idle(http):
    with tailnet_route():
        response = http.get(APP_URL + '/health/ready', timeout=(3, 25), allow_redirects=False)
    if response.status_code != 200:
        raise RotationError('application_not_idle_no_configuration_changed_retry_after_requests_finish')


def prepared_release():
    plan = json.loads((STATE_DIR / 'compatibility-deployment.json').read_text())
    previous = CURRENT.resolve()
    candidate = Path(plan['new_release'])
    if previous != Path(plan['previous_release']) or candidate.is_symlink():
        raise RotationError('application_release_changed_review_required')
    if candidate != Path('/opt/kini-b/releases/storage-key-compat-20261211'):
        raise RotationError('unexpected_prepared_release')
    source = candidate / 'app/services/fridge_photos.py'
    if hashlib.sha256(source.read_bytes()).hexdigest() != plan['photo_sha256']:
        raise RotationError('prepared_code_hash_mismatch')
    return previous, candidate


def switch_release(target):
    link = CURRENT.with_name('current.key-rotation-operator')
    if link.exists() or link.is_symlink():
        raise RotationError('unexpected_release_link')
    link.symlink_to(target, target_is_directory=True)
    os.replace(link, CURRENT)


def stage(http):
    state_file = STATE_DIR / 'state.json'
    if state_file.exists():
        raise RotationError('rotation_already_staged_use_verify_retired')
    original = ENV_FILE.read_text(encoding='utf-8-sig')
    config = read_env(ENV_FILE)
    if config.get('SUPABASE_URL') != BASE_URL:
        raise RotationError('project_mismatch')
    old = config.get('SUPABASE_SECRET_KEY', '')
    try:
        part = old.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
    except (ValueError, IndexError):
        raise RotationError('expected_existing_legacy_service_key') from None
    if claims.get('ref') != PROJECT or claims.get('role') != 'service_role':
        raise RotationError('expected_existing_legacy_service_key')
    new = hidden_input('New sb_secret key (hidden): ')
    if not new.startswith('sb_secret_') or len(new) < 30 or any(c.isspace() for c in new):
        raise RotationError('new_secret_key_format_required')
    if hidden_input('Confirm new key (hidden): ') != new:
        raise RotationError('new_key_confirmation_mismatch')
    publishable = hidden_input('Project sb_publishable key (hidden): ')
    if not publishable.startswith('sb_publishable_') or any(c.isspace() for c in publishable):
        raise RotationError('publishable_key_required_for_retirement_proof')
    validate_publishable(http, publishable)
    path = photo_path()
    if signing_status(http, path, new) != 200:
        raise RotationError('new_key_photo_validation_failed_no_change')
    previous, candidate = prepared_release()
    ensure_idle(http)
    private_write(STATE_DIR / 'previous-storage.env', original)
    private_write(STATE_DIR / 'publishable.key', publishable + '\n')
    updated = '\n'.join(line for line in original.splitlines()
                        if not line.startswith('SUPABASE_SECRET_KEY='))
    private_write(ENV_FILE, updated + '\nSUPABASE_SECRET_KEY=' + new + '\n')
    try:
        switch_release(candidate)
        subprocess.run(['systemctl', 'restart', 'kini-b.service'], check=True, capture_output=True)
        check_application(http)
    except Exception:
        private_write(ENV_FILE, original)
        switch_release(previous)
        subprocess.run(['systemctl', 'restart', 'kini-b.service'], check=True, capture_output=True)
        raise RotationError('activation_failed_previous_config_restored_before_retirement') from None
    value = {'phase': 'new_key_active_retirement_pending', 'new_photo_signing': 200,
             'existing_login_and_photo_api': 'passed', 'credentials_printed': False,
             'legacy_key_retired': False, 'project': PROJECT}
    save_state(value)
    return value


def verify_retired(http, signing_revoked=False):
    state_file = STATE_DIR / 'state.json'
    if not state_file.exists():
        raise RotationError('stage_new_key_first')
    state = json.loads(state_file.read_text())
    if state.get('phase') == 'complete':
        return state
    if not signing_revoked:
        raise RotationError('manual_legacy_signing_revocation_confirmation_required')
    config = read_env(ENV_FILE)
    if not config.get('SUPABASE_SECRET_KEY', '').startswith('sb_secret_'):
        raise RotationError('new_secret_not_active')
    old = read_env(STATE_DIR / 'previous-storage.env')['SUPABASE_SECRET_KEY']
    public = (STATE_DIR / 'publishable.key').read_text().strip()
    validate_publishable(http, public)
    path = photo_path()
    new_status = signing_status(http, path, config['SUPABASE_SECRET_KEY'])
    old_api = signing_status(http, path, old, old)
    old_bearer = signing_status(http, path, public, old)
    if new_status != 200:
        raise RotationError('new_key_no_longer_valid_do_not_restore_exposed_key')
    state.update(new_photo_signing=new_status, old_api_status=old_api,
                 old_bearer_with_publishable_status=old_bearer)
    if old_api not in (401, 403) or old_bearer not in (401, 403):
        save_state(state)
        raise RotationError('legacy_keys_or_legacy_signing_secret_still_accepted')
    check_application(http)
    state.update(phase='complete', legacy_key_retired=True,
                 manual_legacy_signing_revocation_confirmed=True)
    save_state(state)
    (STATE_DIR / 'previous-storage.env').unlink()
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--verify-retired', action='store_true')
    parser.add_argument('--confirm-legacy-signing-revoked', action='store_true',
                        help='Only after the operator verifies Revoked in the Dashboard JWT Keys page.')
    args = parser.parse_args()
    try:
        if not hasattr(os, 'geteuid') or os.geteuid() != 0:
            raise RotationError('root_required')
        if STATE_DIR.is_symlink():
            raise RotationError('unexpected_symbolic_link')
        STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        if STATE_DIR.stat().st_uid != 0 or STATE_DIR.stat().st_mode & 0o077:
            raise RotationError('private_state_directory_required')
        import fcntl
        with (STATE_DIR / 'rotation.lock').open('a') as lock, requests.Session() as http:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            http.trust_env = False
            result = stage(http) if args.apply else verify_retired(http, args.confirm_legacy_signing_revoked)
        print(json.dumps(result))
        return 0
    except (Exception, KeyboardInterrupt) as error:
        code = str(error) if isinstance(error, RotationError) else 'rotation_not_completed'
        print(json.dumps({'status': 'not_completed', 'code': code}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
