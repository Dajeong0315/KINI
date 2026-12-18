"""Run the existing maintenance jobs on a GPU host without systemd."""
from __future__ import annotations

import argparse
from datetime import datetime, time, timezone
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.ops.check_voice_retention_run import evaluate_completion
from scripts.ops.run_voice_retention import JobError, job_lock

KST = ZoneInfo("Asia/Seoul")


def protected(path, *, directory=False):
    mode = 0o700 if directory else 0o600
    info = path.lstat()
    valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (not path.is_absolute() or path.resolve().is_relative_to(ROOT) or not valid_type
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != mode):
        raise JobError("protected_path_required")
    return path


def job_environment(path):
    from dotenv import dotenv_values
    from psycopg.conninfo import conninfo_to_dict

    values = dotenv_values(protected(path), interpolate=False)
    if any(not k.startswith("KINI_") or v is None for k, v in values.items()):
        raise JobError("job_environment_invalid")
    required = {"KINI_DB_CONTRACT": "lg_kini_v2", "KINI_DB_BACKEND": "postgres",
                "KINI_DB_SCHEMA": "kini_private", "KINI_SEED_DEMO": "0"}
    if any(values.get(k) != v for k, v in required.items()):
        raise JobError("job_environment_invalid")
    info = conninfo_to_dict(values.get("KINI_DATABASE_URL", ""))
    if info.get("sslmode") != "verify-full" or not info.get("sslrootcert"):
        raise JobError("verified_tls_required")
    # Do not inherit the web app's credentials, external AI keys or tracing options.
    return {**{k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TZ") if k in os.environ},
            **values, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}


def run_child(command, env, timeout):
    process = subprocess.Popen([sys.executable, *command], cwd=ROOT, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, start_new_session=True)
    try:
        stdout, _ = process.communicate(timeout=timeout)
    except BaseException:
        # The retention worker starts per-account children; stop the whole group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise
    if process.returncode:
        raise JobError("job_child_failed")
    return stdout


def write_status(path, message):
    data = {"time": datetime.now(timezone.utc).isoformat(), "message": message}
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        pending = Path(temp.name)
        try:
            temp.write(json.dumps(data).encode())
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def reminders(env, accounts, apply):
    output = run_child(["-m", "scripts.ops.run_meal_maintenance", "reminders",
                        "--accounts-file", str(protected(accounts)),
                        *(["--apply"] if apply else [])], env, timeout=60)
    value = json.loads(output)
    if (value.get("status") != "completed" or value.get("applied") is not apply
            or type(value.get("changed")) is not int or value["changed"] < 0):
        raise JobError("reminder_result_invalid")
    return {"status": "succeeded", "applied": apply, "changed": value["changed"]}


def retention(env, state, apply):
    run_child(["scripts/ops/check_voice_retention.py", "--mode", "retention"], env, timeout=30)
    output = run_child(["scripts/ops/run_voice_retention.py", "--discover-accounts",
                        "--lock-file", str(state / "retention-child.lock"),
                        *(["--apply"] if apply else [])], env, timeout=1260)
    value = json.loads(output.splitlines()[-1])
    # Only the existing aggregate outcome fields cross into the monitor's state.
    fields = ("event", "status", "mode", "accounts_expected", "accounts_attempted",
              "accounts_completed", "failures", "discovery_source", "discovery_completed")
    result = {key: value.get(key) for key in fields}
    expected_mode = "apply" if apply else "dry_run"
    if result["mode"] != expected_mode:
        raise JobError("retention_result_invalid")
    if evaluate_completion(result, expected_mode=expected_mode)["status"] != "succeeded":
        raise JobError("retention_result_invalid")
    return result


def monitor(state, *, now=None):
    now = now or datetime.now(timezone.utc)
    boundary = datetime.combine(now.astimezone(KST).date(), time(3), tzinfo=KST)
    if boundary > now:
        return {"status": "failed", "code": "before_retention_boundary"}
    path = state / "retention-apply.json"
    if not path.exists():
        return evaluate_completion(None)
    try:
        record = json.loads(protected(path).read_text(encoding="utf-8"))
        timestamp = datetime.fromisoformat(record["time"])
        if timestamp > now:
            raise ValueError()
        return evaluate_completion(record["message"] if timestamp >= boundary else None)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, JobError):
        return {"status": "failed", "code": "retention_status_invalid"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=("reminders", "retention", "monitor"))
    parser.add_argument("--env", type=Path)
    parser.add_argument("--accounts-file", type=Path)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        state = protected(args.state_dir, directory=True)
        if args.job == "monitor":
            if args.env or args.accounts_file or args.apply:
                raise JobError("monitor_is_read_only")
            result = monitor(state)
            write_status(state / "monitor.json", result)
        else:
            if args.env is None or (args.accounts_file is not None) != (args.job == "reminders"):
                raise JobError("job_arguments_required")
            env = job_environment(args.env)
            mode = "apply" if args.apply else "dry-run"
            record = state / f"{args.job}-{mode}.json"
            with job_lock(state / f"{args.job}.lock"):
                if args.apply:
                    # Check inside the job lock so rollback can revoke activation
                    # and drain all already-started work before AWS resumes.
                    marker = protected(state / "active")
                    if marker.read_text(encoding="utf-8").strip() != "enabled":
                        raise JobError("activation_required")
                write_status(record, {"event": "run_started", "mode": mode})
                try:
                    result = (reminders(env, args.accounts_file, args.apply) if args.job == "reminders"
                              else retention(env, state, args.apply))
                except Exception:
                    write_status(record, {"event": "run_failed", "mode": mode})
                    raise
                write_status(record, result)
        print(json.dumps(result))
        return 0 if result["status"] == "succeeded" else 1
    except Exception as error:
        code = str(error) if isinstance(error, JobError) else "job_not_completed"
        print(json.dumps({"status": "failed", "code": code}))
        return 1


if __name__ == "__main__":
    def interrupted(*_):
        raise InterruptedError()

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    raise SystemExit(main())
