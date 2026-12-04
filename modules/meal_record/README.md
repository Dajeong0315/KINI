# 식사 기록 모듈

가족 구성원의 식사 기록을 다룹니다. 지금은 **기록 안 된 식사 감지**(설정 식사 시각 + 1시간이 지나도 기록이 없으면 안내 대상 판별)까지 구현돼 있고, 이후 **무엇을 먹었는지 입력받는 기능**을 이 폴더에 이어서 추가합니다.

- 설계·입출력 계약·실행 방법: [미기록 식사 감지](../../docs/02_기술문서/93_미기록_식사감지.md)
- `meal_reminders.py`: 판단 로직·상태 전환·평가 진입점 (DB 불필요)
- `meal_reminder_kini_private.py`: `kini_private` **읽기 전용** 어댑터, 로컬 안내 상태 저장소, 명령행 진입점 (`python -m modules.meal_record.meal_reminder_kini_private --help`)
- 시험: 저장소 루트에서 `python -m pytest modules/meal_record/tests -q` (실제 스키마 시험은 pgserver 또는 `KINI_REMINDER_TEST_ADMIN_URL`이 없으면 건너뜀)

관리 역할: Vision·식사 기록(조민준). 공통 규칙은 [AGENTS](../../AGENTS.md)를 따릅니다. 실제 DB에는 쓰지 않으며 접속 정보는 루트 `.env`에만 둡니다.
