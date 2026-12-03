# KINI — 가족 맞춤 식생활·냉장고 비서

냉장고 재고와 가족 정보를 바탕으로 메뉴를 추천하고, 조리 중 변경과 식사 기록을 연결하는 LG전자 AX 팀 프로젝트입니다. 냉장고 화면·모바일 화면, 공개 식품/레시피 카탈로그, Vision 인식 도구를 함께 관리합니다.

> 문서 정리 기준: 2026-12-03, GitHub main `29e5623`. 아래 기능은 저장소와 기존 검증 기록 기준입니다. 현재 서버 상태를 새로 확인한 결과는 아닙니다. 미커밋 로컬 작업과 아직 병합하지 않은 브랜치는 포함하지 않습니다.

## 먼저 볼 문서

| 목적 | 기준 문서 |
| --- | --- |
| 전체 문서 위치·최신/과거 구분 | [문서 안내](docs/index.md) |
| 서비스 범위·요구사항 | [PRD](docs/product/01_PRD_MVP.md), [기능·비기능 요구사항](docs/product/04_기능_비기능요구사항.md) |
| 실제 공개 DB를 쓰는 가족 추천 | [추천 연결 기록](docs/database/실제_DB_가족맞춤추천_연결_2026-12-01.md) |
| 가족별 조정·대체 재료 | [조정·대체 구현 기록](docs/verification/추천_대체재료_구현검증_2026-12-01.md) |
| 조리 중 자연어 대화 | [음성 조리 API](docs/api/08_음성조리_대화_API_및_팀연결.md), [서버 코드 동기화](docs/verification/10_서버전용_코드_main_동기화_2026-12-01.md) |
| 배포·실행 환경 구분 | [배포 안내](deploy/README.md) |
| DB 구조·정리 검토 | [private DB 검토](docs/database/private-review/overview.md) |
| Vision·휴대폰 촬영 | [Vision 설치/실행](modules/vision/README.md), [휴대폰 카메라](modules/camera/README.md) |

## 현재 구현을 읽는 기준

- **화면:** `/fridge`는 냉장고, `/mobile`은 모바일 화면입니다. `/`는 화면 폭에 따라 선택합니다. 최신 main에는 가족 전체 선택과 추천 조건 간소화가 반영되어 있습니다.
- **추천:** 내부 레시피를 쓰는 로컬 데모와 Supabase 공개 레시피를 쓰는 추천 경로가 있습니다. 공개 후보의 ID·출처·릴리스를 보존하며, 검수된 내부 조리 연결이 없는 메뉴는 원문 가이드로 이어집니다.
- **AI:** 로컬 Ollama와 외부 AI 사용 여부는 실행기·모드·환경 설정에 따라 다릅니다. 외부 AI 경로에는 개인정보 검사와 호출 예산이 있으며, 실패를 정상 추천으로 가장하지 않습니다. 상세 제한은 기능별 문서를 따릅니다.
- **재고:** 기존 JSON 재고, 로컬 SQLite 데모, 운영 PostgreSQL을 구분합니다. Vision 결과는 후보 접수 후 재료·실제 g·lot을 확인하며, 사진 인식만으로 운영 재고를 확정하지 않습니다.
- **운영:** 인증과 가구 권한 검사가 구현되어 있습니다. 로컬 Flask 실행과 B 서버 실행기는 제공 경로·설정이 다르므로 같은 배포로 취급하지 않습니다. 현재 서버의 릴리스·모델·DB 적용 상태는 별도 확인이 필요합니다.

## 로컬 화면 실행 (PowerShell)

저장소 루트에서 실행합니다. 다음은 로컬 개발용이며 운영 DB 연결·마이그레이션·서버 배포를 수행하지 않습니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$env:APP_HOST = "127.0.0.1"
.\.venv\Scripts\python.exe -m app.main
```

[냉장고 화면](http://127.0.0.1:5000/fridge) 또는 [모바일 화면](http://127.0.0.1:5000/mobile)을 엽니다. 화면을 띄우는 것만으로 DB·모델·계정 준비가 완료되지는 않습니다. 기본 예시 설정은 SQLite이며 데모 seed는 꺼져 있습니다. 합성 데이터 준비는 [DB 설계](docs/architecture/DB_아키텍처_및_연동_설계.md)를 참고하세요.

채팅·음성 기능은 Ollama 및 로컬 STT/TTS 모델을 별도로 준비합니다. `.env.example`은 `qwen2.5:3b-instruct-q4_K_M`, 모델 설정이 비었을 때 로컬 실행 도구는 `qwen3.5:4b-q4_K_M`을 사용하므로 **실제 `OLLAMA_MODEL`과 다운로드한 모델을 일치**시키세요. [음성 모델 준비](docs/ai/로컬_음성_모델_준비.md)와 [Qwen3.5 가이드](docs/ai/Qwen3_5_4B_실행가이드.md)를 참고하세요.

환경 설정 예시는 루트 `.env.example` **하나**입니다. 웹·Vision·촬영·bridge는 루트 `.env`를 함께 읽습니다. 서버의 별도 보호 경로와 설정 우선순위는 [환경 설정 안내](docs/operations/environment.md)를 따릅니다.

`.env`, 키, 개인 DB, 모델 가중치는 Git에 올리지 않습니다. 실제 서비스 DB를 로컬 테스트 대상으로 사용하지 않습니다.

## 저장소 구조

| 경로 | 역할 |
| --- | --- |
| `app/` | Flask 웹/API, 공용 화면, 추천·조리·재고 서비스 |
| `db/` | 스키마·마이그레이션·DB 관련 SQL |
| `config/` | 공용 설정 파일 |
| `deploy/` | 서버 설치·서비스·환경 예시, B 실행기 배포 설정 |
| `modules/vision/` | 별도 의존성을 가진 식재료 인식 모듈 |
| `modules/camera/` | Vision을 사용하는 휴대폰 촬영 서버 |
| `scripts/` | 적재·점검·모델 준비·평가 도구 |
| `tests/` | API·추천·DB·화면 테스트와 fixture |
| `docs/` | 기획·화면·API·DB·AI·운영·검증을 주제별로 관리 |
| `team-logs/` | 날짜별 작업 기록·템플릿 |
| `models/`, `samples/`, `output/` | 로컬 모델·샘플·생성 결과. 큰 모델과 개인 자료는 커밋 제외 |

Vision과 촬영 서버는 별도 실행 환경이라 각각의 README를 유지합니다. 배포 안내는 `deploy/README.md` 한 곳에서 시작합니다. 상세 API 예제와 과거 데모 설명은 루트에 반복해서 붙이지 않습니다.

코드 이동: `fridge_vision/` → `modules/vision/`, `phone_live/` → `modules/camera/`. 기존 작업 폴더의 미추적 모델·사진·`.env`는 Git 이동에 포함되지 않습니다. 재사용 방법과 전체 경로 대조는 [구조 변경 안내](docs/operations/repository-structure.md)를 참고하세요.

## 검증·기여

일반 Python 검사는 `python -m pytest`로 실행합니다. DB·브라우저·모델 검사는 각 문서의 준비 조건을 먼저 확인하세요. PostgreSQL 통합 테스트는 전용 일회용 DB를 사용합니다.

브랜치·커밋·PR·셀프 리뷰 규칙은 [AGENTS.md](AGENTS.md) 한 곳에서 관리합니다. 사용하는 AI 도구가 자동으로 읽지 않으면 작업 시작 시 이 파일을 읽도록 명시하세요. 작업 기록 작성법은 [팀 기록 안내](team-logs/README.md)를 따릅니다.
