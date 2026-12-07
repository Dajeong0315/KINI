# report — 주간·월간 식사 보고서

담당: 조민준 · 기술 문서: [102_주간_월간_식사보고서](../../docs/02_기술문서/102_주간_월간_식사보고서.md)

구성원별로 확정된 식사 기록(`kini_private.meals`)을 집계하고, OpenAI가 보고서 문장을 씁니다.
수치 계산과 늘리기/줄이기 판정은 이 모듈이 로컬에서 하고, AI는 문장만 씁니다. AI가 실패해도 정해진 문구로 같은 구성의 보고서를 만듭니다.

| 보고서 | 기간 | 내용 |
| --- | --- | --- |
| 주간 | 지난 월~일(KST) 완료 주 | 먹은 음식을 근거로 **채워 나갈 영양소·음식**, **줄여 갈 영양소·음식**, 다음 주 식단 팁 |
| 월간 | 지난달(완료 월) | 자주 먹은 음식, **좋아하는 음식·피하는 음식**, 끼니 패턴, 영양 상태·주차별 추이, **다음 달 영양 관리 계획** |

## 파일

| 파일 | 역할 |
| --- | --- |
| `report_data.py` | 기간 계산, 끼니·영양 집계, 목표 비교, 늘리기/줄이기 판정, 식습관(반복·선호·비선호) |
| `report_ai.py` | OpenAI Responses API 호출(15초·재시도 없음), 외부 전송 최소화, AI 문장 검사 |
| `meal_report_service.py` | 집계 + AI 문장 → 보고서. AI 실패 시 정해진 문구 |
| `render.py` | 보고서 → Markdown |
| `sources.py` | kini_private 읽기 전용 조회 / JSON 자료 |
| `sample_data.py` | 합성 시연 가구(실제 사용자 아님) |
| `make_report.py` | 실행 명령 |

## 실행 (저장소 루트에서)

```powershell
# 네트워크·DB 없이: 합성 가구 + 정해진 문구
python -m modules.report.make_report weekly  --sample --no-ai
# 합성 가구 + OpenAI 해설 (.env의 OPENAI_API_KEY)
python -m modules.report.make_report monthly --sample
# 운영 kini_private 읽기 전용 (.env의 KINI_PRIVATE_DATABASE_URL)
python -m modules.report.make_report accounts
python -m modules.report.make_report weekly  --account <가구 UUID> [--member <구성원 UUID>] [--week-of 2026-11-30]
python -m modules.report.make_report monthly --account <가구 UUID> [--member <구성원 UUID>] [--month 2026-11]
```

주요 옵션: `--estimates reference|exclude`(AI 추정 영양값을 참고로 포함할지), `--no-ai`, `--out reports`, `--format md|json|both`, `--today YYYY-MM-DD`.
결과는 `reports/`(git 제외)에 `.md`·`.json`으로 저장됩니다.

## 환경 변수

| 이름 | 기본 | 설명 |
| --- | --- | --- |
| `OPENAI_API_KEY` | (필수) | 없으면 AI 해설 없이 정해진 문구로 작성 |
| `OPENAI_REPORT_MODEL` | `OPENAI_MEAL_ANALYSIS_MODEL` → `gpt-5.4-mini` | 보고서 문장 모델 |
| `OPENAI_REPORT_REASONING_EFFORT` | `low` | gpt-5·o 계열에만 전달 |
| `KINI_REPORT_ESTIMATES` | `reference` | `exclude`면 확정 계산값만 집계 |
| `KINI_REPORT_WRITER` | (없음) | `demo`면 네트워크 없는 시연용 문장 |
| `KINI_PRIVATE_DATABASE_URL` | (없음) | kini_private 읽기 전용 접속 문자열 |

## 시험

```powershell
python -m pytest modules/report/tests -q
```
