import base64
import json

import pytest

from scripts.ops import rotate_supabase_storage_key as rotation


@pytest.fixture
def environment(tmp_path, monkeypatch):
    state = tmp_path / 'state'; state.mkdir()
    cfg = tmp_path / 'storage.env'
    payload = base64.urlsafe_b64encode(json.dumps({'ref': rotation.PROJECT, 'role': 'service_role'}).encode()).decode().rstrip('=')
    old = 'synthetic.' + payload + '.not_a_real_signature'
    new = 'sb_secret_synthetic_test_only_not_a_real_key'
    public = 'sb_publishable_synthetic_test_only'
    cfg.write_text('SUPABASE_URL=' + rotation.BASE_URL + '\nSUPABASE_SECRET_KEY=' + old + '\n')
    monkeypatch.setattr(rotation, 'ENV_FILE', cfg)
    monkeypatch.setattr(rotation, 'STATE_DIR', state)
    monkeypatch.setattr(rotation, 'photo_path', lambda: 'fridge/capture.jpg')
    monkeypatch.setattr(rotation, 'check_application', lambda http: None)
    monkeypatch.setattr(rotation, 'ensure_idle', lambda http: None)
    monkeypatch.setattr(rotation, 'prepared_release', lambda: ('old-release','new-release'))
    monkeypatch.setattr(rotation, 'switch_release', lambda target: None)
    monkeypatch.setattr(rotation.subprocess, 'run', lambda *a, **kw: None)
    answers = iter([new, new, public])
    monkeypatch.setattr(rotation, 'hidden_input', lambda prompt: next(answers))
    return state, cfg, old, new, public


class Http:
    def __init__(self, *, public_status=200, new_status=200, old_api=401, old_bearer=401):
        self.public_status = public_status; self.new_status = new_status
        self.old_api = old_api; self.old_bearer = old_bearer
        self.calls = []
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return type('Response', (), {'status_code': self.public_status})()
    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        key = kwargs['headers']['apikey']
        status = self.new_status if key.startswith('sb_secret_') else self.old_bearer if key.startswith('sb_publishable_') else self.old_api
        return type('Response', (), {'status_code': status})()


def test_stage_validates_before_replacing_and_does_not_serialize_keys(environment):
    state, cfg, old, new, public = environment
    http = Http()
    result = rotation.stage(http)
    assert result['phase'] == 'new_key_active_retirement_pending'
    assert new in cfg.read_text()
    assert old in (state / 'previous-storage.env').read_text()
    assert old not in (state / 'state.json').read_text() and new not in (state / 'state.json').read_text()
    assert http.calls[-1][1]['headers'] == {'apikey': new}
    assert all(call[1]['allow_redirects'] is False for call in http.calls)


@pytest.mark.parametrize('http,code',[(Http(public_status=401),'publishable_key_project_validation_failed'),
                                   (Http(new_status=403),'new_key_photo_validation_failed_no_change')])
def test_invalid_new_key_never_changes_live_configuration(environment,http,code):
    state, cfg, old, new, public = environment
    original = cfg.read_text()
    with pytest.raises(rotation.RotationError, match=code):rotation.stage(http)
    assert cfg.read_text() == original
    assert not (state / 'state.json').exists()


def test_partial_retirement_keeps_pending_state_and_evidence(environment):
    state, cfg, old, new, public = environment
    rotation.stage(Http())
    with pytest.raises(rotation.RotationError, match='still_accepted'):
        rotation.verify_retired(Http(old_api=401, old_bearer=200), True)
    assert (state / 'previous-storage.env').exists()
    assert json.loads((state / 'state.json').read_text())['legacy_key_retired'] is False


def test_invalid_publishable_key_cannot_prove_old_jwt_is_revoked(environment):
    state, cfg, old, new, public = environment
    rotation.stage(Http())
    with pytest.raises(rotation.RotationError, match='publishable_key_project_validation_failed'):
        rotation.verify_retired(Http(public_status=401), True)
    assert (state / 'previous-storage.env').exists()


def test_retirement_requires_manual_signing_key_confirmation(environment):
    rotation.stage(Http())
    with pytest.raises(rotation.RotationError, match='manual_legacy_signing_revocation_confirmation_required'):
        rotation.verify_retired(Http())


def test_complete_only_when_old_api_and_old_bearer_are_rejected(environment):
    state, cfg, old, new, public = environment
    rotation.stage(Http())
    result = rotation.verify_retired(Http(), True)
    assert result['phase'] == 'complete' and result['legacy_key_retired'] is True
    assert not (state / 'previous-storage.env').exists()
    assert new in cfg.read_text()


def test_noninteractive_secret_entry_never_falls_back_to_echo(monkeypatch):
    monkeypatch.setattr(rotation.sys.stdin, 'isatty', lambda: False)
    with pytest.raises(rotation.RotationError, match='interactive_terminal_required'):
        rotation.hidden_input('hidden')


def test_busy_application_is_left_unchanged(environment,monkeypatch):
    state,cfg,old,new,public=environment
    def busy(http):raise rotation.RotationError('application_not_idle_no_configuration_changed_retry_after_requests_finish')
    monkeypatch.setattr(rotation,'ensure_idle',busy)
    before=cfg.read_text()
    with pytest.raises(rotation.RotationError,match='application_not_idle'):
        rotation.stage(Http())
    assert cfg.read_text()==before and not (state/'previous-storage.env').exists()
