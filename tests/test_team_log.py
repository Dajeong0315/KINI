"""Original dated folders and author files are preserved; existing work is kept."""
import importlib.util
from pathlib import Path
import shutil
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]
LOG_ROOT = ROOT / "docs/team-logs"


@pytest.fixture
def logs(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("team_log_generator", LOG_ROOT / "새_날짜_만들기.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    destination = tmp_path / "team-logs"
    shutil.copytree(LOG_ROOT / "templates", destination / "templates")
    monkeypatch.setattr(module, "ROOT", destination)
    return module


def test_dated_folder_contains_separate_author_files(logs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["새_날짜_만들기.py", "2026-12-03"])
    logs.main()
    day = logs.ROOT / "2026-12-03"
    assert {f.name for f in day.iterdir()} == {f"{name}.md" for name in (*logs.NAMES, "팀 전체")}
    for author in logs.NAMES:
        content = (day / f"{author}.md").read_text(encoding="utf-8")
        assert f"2026-12-03 | {author}" in content
        assert "{{DATE}}" not in content and "{{NAME}}" not in content


def test_existing_author_work_is_kept_while_missing_files_are_created(logs, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["새_날짜_만들기.py", "2026-12-03"])
    day = logs.ROOT / "2026-12-03"
    day.mkdir()
    file = day / "전다정.md"
    file.write_text("existing author work", encoding="utf-8")
    logs.main()
    assert file.read_text(encoding="utf-8") == "existing author work"
    assert len(list(day.glob("*.md"))) == 6


@pytest.mark.parametrize("day", ["2026-12-05", "2026-99-01"])
def test_invalid_or_weekend_dates_do_not_create_records(logs, monkeypatch, day):
    monkeypatch.setattr(sys, "argv", ["새_날짜_만들기.py", day])
    with pytest.raises(SystemExit):
        logs.main()
    assert not list(logs.ROOT.glob("20*"))
