import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from deploy.api import runpod_full, runpod_jobs


pytestmark = pytest.mark.skipif(os.name != "posix", reason="RunPod job runtime requires Linux permissions and locks")


def private_file(path, value):
    path.write_text(value, encoding="utf-8")
    path.chmod(0o600)
    return path


def completed(mode="apply"):
    return {
        "event": "run_completed", "status": "succeeded", "mode": mode,
        "accounts_expected": 1, "accounts_attempted": 1, "accounts_completed": 1,
        "failures": 0, "discovery_source": "database_function", "discovery_completed": True,
    }


def test_gpu_prewarm_precedes_normal_readiness(monkeypatch):
    from app import b_runtime

    calls = []
    monkeypatch.setattr(b_runtime, "inspect_readiness", lambda **kw: calls.append(("prewarm", kw["timeout"])))
    monkeypatch.setattr(b_runtime, "prime_inspector_at_startup", lambda: calls.append(("ready",)))
    monkeypatch.setenv("OLLAMA_MODEL", "model")

    class Client:
        def post(self, url, **kw):
            calls.append(("cooking", kw["timeout"][1]))
            return SimpleNamespace(status_code=200, json=lambda: {"done": True})

        def get(self, url, **kw):
            calls.append(("gpu", url))
            return SimpleNamespace(status_code=200, json=lambda: {"models": [{"name": "model", "size_vram": 100}]})

    runpod_full.ollama_check(Client())
    assert calls[:3] == [("prewarm", 180), ("ready",), ("cooking", 180)]
    assert calls[3:] == [("gpu", "http://127.0.0.1:11434/api/ps"),
                         ("gpu", "http://127.0.0.1:11435/api/ps")]
    assert b_runtime.INSPECTOR_SETUP_SECONDS == 25


def test_job_environment_does_not_inherit_app_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-maintenance")
    env = private_file(tmp_path / "job.env",
        "KINI_DB_CONTRACT=lg_kini_v2\nKINI_DB_BACKEND=postgres\nKINI_DB_SCHEMA=kini_private\n"
        "KINI_SEED_DEMO=0\nKINI_DATABASE_URL=postgresql://localhost/db?sslmode=verify-full&sslrootcert=/tmp/ca\n")
    settings = runpod_jobs.job_environment(env)
    assert "OPENAI_API_KEY" not in settings
    assert settings["KINI_DB_BACKEND"] == "postgres"
    env.chmod(0o644)
    with pytest.raises(runpod_jobs.JobError):
        runpod_jobs.job_environment(env)


def test_reminders_require_activation_for_apply(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    env = private_file(tmp_path / "reminders.env", "")
    accounts = private_file(tmp_path / "accounts", "H000001")
    calls = []
    monkeypatch.setattr(runpod_jobs, "job_environment", lambda _: {})

    def child(command, settings, timeout):
        calls.append(command)
        return json.dumps({"status": "completed", "applied": "--apply" in command, "changed": 0})

    monkeypatch.setattr(runpod_jobs, "run_child", child)
    args = ["reminders", "--env", str(env), "--accounts-file", str(accounts), "--state-dir", str(state)]
    assert runpod_jobs.main(args) == 0
    assert "--apply" not in calls[0]
    assert runpod_jobs.main([*args, "--apply"]) == 1
    assert len(calls) == 1
    private_file(state / "active", "enabled\n")
    assert runpod_jobs.main([*args, "--apply"]) == 0
    assert "--apply" in calls[1]


def test_retention_keeps_dry_run_outside_apply_monitor(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    env = private_file(tmp_path / "retention.env", "")
    monkeypatch.setattr(runpod_jobs, "job_environment", lambda _: {})
    calls = []

    def child(command, settings, timeout):
        calls.append(command)
        if "check_voice_retention.py" in command[0]:
            return "{}"
        return json.dumps(completed("apply" if "--apply" in command else "dry_run"))

    monkeypatch.setattr(runpod_jobs, "run_child", child)
    args = ["retention", "--env", str(env), "--state-dir", str(state)]
    assert runpod_jobs.main(args) == 0
    assert (state / "retention-dry-run.json").is_file()
    assert not (state / "retention-apply.json").exists()
    assert "--discover-accounts" in calls[1] and "--apply" not in calls[1]
    private_file(state / "active", "enabled")
    assert runpod_jobs.main([*args, "--apply"]) == 0
    assert "--apply" in calls[3]
    assert json.loads((state / "retention-apply.json").read_text())["message"]["mode"] == "apply"


def test_monitor_checks_same_day_complete_apply(tmp_path):
    now = datetime(2026, 12, 16, 18, 30, tzinfo=timezone.utc)  # 03:30 KST
    state = tmp_path
    path = state / "retention-apply.json"
    assert runpod_jobs.monitor(state, now=now)["status"] == "missing"
    for timestamp, message, outcome in (
            ("2026-12-16T18:01:00+00:00", completed(), "succeeded"),
            ("2026-12-16T18:01:00+00:00", completed("dry_run"), "failed"),
            ("2026-12-16T17:59:59+00:00", completed(), "missing"),
            ("2026-12-16T18:01:00+00:00", {"event": "run_started"}, "failed")):
        private_file(path, json.dumps({"time": timestamp, "message": message}))
        assert runpod_jobs.monitor(state, now=now)["status"] == outcome
