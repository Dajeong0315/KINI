"""Create one KST weekday team log, preserving an existing daily document."""
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "docs/04_작업기록"
PERSONAL_TEMPLATE = ROOT / 'docs/03_실행가이드/75_팀기록_개인_템플릿.md'
TEAM_TEMPLATE = ROOT / 'docs/03_실행가이드/77_팀기록_팀_전체_템플릿.md'
NAMES = ("전다정", "김진아", "조민준", "김재웅", "이원준")


def main():
    if len(sys.argv) > 2:
        raise SystemExit("사용법: python scripts/create_team_log.py [YYYY-MM-DD]")
    try:
        day = date.fromisoformat(sys.argv[1]) if len(sys.argv) == 2 else datetime.now(timezone(timedelta(hours=9))).date()
    except ValueError:
        raise SystemExit("날짜는 YYYY-MM-DD 형식이어야 합니다.")
    if day.weekday() >= 5:
        raise SystemExit("주말에는 기본 기록을 만들지 않습니다. 평일 날짜를 지정해 주세요.")
    day_text = day.isoformat()
    sections = [f"# {day_text} 팀 작업 기록", ""]
    for name in (*NAMES, "팀 전체"):
        template = TEAM_TEMPLATE if name == "팀 전체" else PERSONAL_TEMPLATE
        content = template.read_text(encoding="utf-8").replace("{{DATE}}", day_text).replace("{{NAME}}", name)
        sections.extend([f"## {name}", "", content, "", "---", ""])
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    destination = LOG_DIR / f"{day_text}_팀작업기록.md"
    try:
        with destination.open("x", encoding="utf-8", newline="\n") as output:
            output.write("\n".join(sections))
        print(f"생성: {destination}")
    except FileExistsError:
        print(f"유지: {destination}")


if __name__ == "__main__":
    main()
