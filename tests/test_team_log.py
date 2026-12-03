"""Daily log creation is local, weekday-only and never overwrites work."""
from pathlib import Path
import sys
import pytest
from scripts import create_team_log as logs


def test_one_daily_file_contains_all_authors_and_shared_result(tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(sys, "argv", ["create_team_log.py", "2026-12-03"])
    logs.main()
    files = list(logs.LOG_DIR.iterdir())
    assert [f.name for f in files] == ["2026-12-03_팀작업기록.md"]
    content = files[0].read_text(encoding="utf-8")
    for author in (*logs.NAMES, "팀 전체"):
        assert f"## {author}" in content
    assert "{{DATE}}" not in content and "{{NAME}}" not in content


def test_existing_daily_work_is_never_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["create_team_log.py", "2026-12-03"])
    file = tmp_path / "2026-12-03_팀작업기록.md"
    file.write_text("existing team work", encoding="utf-8")
    logs.main()
    assert file.read_text(encoding="utf-8") == "existing team work"


@pytest.mark.parametrize("day", ["2026-12-05", "2026-99-01"])
def test_invalid_or_weekend_dates_do_not_create_any_files(tmp_path, monkeypatch, day):
    monkeypatch.setattr(logs, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(sys, "argv", ["create_team_log.py", day])
    with pytest.raises(SystemExit):
        logs.main()
    assert not logs.LOG_DIR.exists()
