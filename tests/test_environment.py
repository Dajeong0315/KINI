"""Shared configuration boundaries; synthetic files only, no model/network calls."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from dotenv import dotenv_values
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_common_example_has_unique_keys_and_safe_opt_in_defaults():
    source = (ROOT / ".env.example").read_text(encoding="utf-8")
    names = re.findall(r"^([A-Z][A-Z0-9_]*)=", source, re.MULTILINE)
    assert len(names) == len(set(names))
    values = dotenv_values(ROOT / ".env.example", interpolate=False)
    for key in ("KINI_USE_OPENAI", "KINI_B_EXTERNAL_APPROVED", "VISION_ALLOW_LEGACY_SUPABASE_WRITE"):
        assert values[key] == "0"
    assert values["UPLOAD_PHOTOS"] == "false"
    for key, value in values.items():
        if key.endswith(("_KEY", "_TOKEN", "_PASSWORD")):
            assert value == "", key
    assert not (ROOT / "deploy/server.env.example").exists()
    assert not (ROOT / "deploy/api/runtime.env.example").exists()
    assert not (ROOT / "modules/vision/.env.example").exists()


@pytest.mark.parametrize("os_value", [None, "synthetic-os"])
@pytest.mark.parametrize("has_root_env", [False, True])
def test_vision_uses_root_env_from_its_module_directory(tmp_path, os_value, has_root_env):
    module = tmp_path / "modules/vision"
    module.mkdir(parents=True)
    shutil.copyfile(ROOT / "modules/vision/config.py", module / "config.py")
    key = "KINI_CONFIG_TEST_SENTINEL"
    (module / ".env").write_text(f"{key}=synthetic-module\n", encoding="utf-8")
    if has_root_env:
        (tmp_path / ".env").write_text(f"{key}=synthetic-root\n", encoding="utf-8")
    env = dict(os.environ)
    env.pop(key, None)
    if os_value:
        env[key] = os_value
    expected = os_value or ("synthetic-root" if has_root_env else None)
    code = f"import config, os; assert os.environ.get({key!r}) == {expected!r}"
    result = subprocess.run([sys.executable, "-c", code], cwd=module, env=env,
                            text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("os_value", [None, "synthetic-os"])
def test_bridge_command_uses_root_env_without_overriding_os(tmp_path, monkeypatch, capsys, os_value):
    from scripts import vision_kini_bridge as bridge
    key = "KINI_CONFIG_TEST_SENTINEL"
    monkeypatch.delenv(key, raising=False)
    if os_value:
        monkeypatch.setenv(key, os_value)
    (tmp_path / ".env").write_text(f"{key}=synthetic-root\n", encoding="utf-8")
    monkeypatch.setattr(bridge, "__file__", str(tmp_path / "scripts/vision_kini_bridge.py"))
    monkeypatch.setattr(sys, "argv", ["vision_kini_bridge.py", "--help"])
    # monkeypatch also restores the dotenv addition after the command.
    monkeypatch.setenv(key, os_value or "")
    if not os_value:
        monkeypatch.delenv(key)
    with pytest.raises(SystemExit) as exit_info:
        bridge.main()
    assert exit_info.value.code == 0
    assert os.environ[key] == (os_value or "synthetic-root")
    assert "synthetic-root" not in capsys.readouterr().out


def test_local_and_server_secret_files_are_ignored_but_shared_example_is_allowed():
    paths = [".env", "modules/vision/.env", "deploy/server.env", "deploy/api/runtime.env", "deploy/runtime.env.local"]
    result = subprocess.run(["git", "check-ignore", "--no-index", "-z", "--stdin"],
                            input=("\0".join(paths) + "\0").encode(), cwd=ROOT,
                            capture_output=True, check=True)
    assert set(result.stdout.decode().rstrip("\0").split("\0")) == set(paths)
    example = subprocess.run(["git", "check-ignore", "--no-index", ".env.example"],
                             cwd=ROOT, text=True, capture_output=True)
    assert example.returncode == 1
