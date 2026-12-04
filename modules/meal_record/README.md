# 식사 기록 모듈

가족 구성원의 식사 기록을 다룹니다. 이 모듈이 하는 일은 두 가지입니다.

- **기록 안 된 식사 감지:** 설정한 식사 시각에서 1시간이 지나도 기록이 없으면 안내 대상으로 판별합니다.
- **먹은 음식 입력:** 냉장고 재료를 쓰지 않은 식사를 글·사진으로 입력받습니다. 입력한 음식은 OpenAI로 대략적인 영양을 추정하고, 구성원의 건강 정보에 따라 주의할 점을 안내합니다. 저장은 최종 확인을 받은 뒤에만 합니다.

설계·입출력 계약·실행 방법은 아래 문서를 봅니다.
- [미기록 식사 감지](../../docs/02_기술문서/93_미기록_식사감지.md)
- [먹은 음식 입력·영양 추정](../../docs/02_기술문서/95_먹은음식_입력_영양분석.md)

## 파일 구성

| 파일 | 내용 |
| --- | --- |
| `meal_reminders.py` | 미기록 판단 로직, 안내 상태 전환, 평가 진입점 (DB 불필요) |
| `meal_reminder_kini_private.py` | Supabase `kini_private` **조회 전용** 어댑터(구성원 건강 정보 포함), 로컬 안내 상태 저장소, 명령행 진입점. `kini_private.meals` 쓰기 어댑터도 있으나 쓰기 허용 전이라 연결하지 않음(격리 DB 시험만) |
| `fridge_activity.py` | 끼니 구간의 냉장고 재료 변화 판단 (지금은 더미 Vision 결과 사용) |
| `meal_analysis.py` | 글·사진 입력 검증, OpenAI 영양 추정, 건강 주의 안내. 이름·ID·질환명은 외부로 보내지 않음 |
| `meal_intake.py` | 알림 카드(SCR-NOTICE-01)와 기록 초안·최종 확인 저장(SCR-INTAKE-01), 로컬 식사 기록 저장소 |
| `meal_record_service.py` | 위 기능을 잇는 서비스. 화면·API는 이 계층만 호출 |
| `demo_web.py`, `demo/` | 로컬 시연 화면 (`python -m modules.meal_record.demo_web`). `/`는 먹은 음식 기록(글·사진 입력 → 분석 → 저장 한 화면), `/flow`는 알림→기록 단계별 흐름, `/try`는 분석만(저장 없음). `--lan`이면 접속 키로 휴대폰 접속 |
| `try_analysis.py` | 터미널에서 글·사진을 OpenAI로 바로 분석 (`python -m modules.meal_record.try_analysis --text …`) |

## 시험

저장소 루트에서 `python -m pytest modules/meal_record/tests -q`를 실행합니다. 실제 스키마 시험은 pgserver 또는 `KINI_REMINDER_TEST_ADMIN_URL`이 없으면 건너뜁니다. 실제 OpenAI는 호출하지 않습니다.

관리 역할: Vision·식사 기록(조민준). 공통 규칙은 [AGENTS](../../AGENTS.md)를 따릅니다. 실제 DB에는 쓰지 않으며, 접속 정보와 API 키는 루트 `.env`에만 둡니다.
