# 저장소 구조 변경 기록

**DOC-STRUCT-001 · 근거와 범위** — 상위: [문서 안내](../index.md)의 DOC-NAV-001~022, [기능 요구사항](../product/04_기능_비기능요구사항.md)의 FR-001~177, 사용자의 2026-12-03 주제별 문서·코드 이동 및 커밋·push 승인. 저장소 위치와 탐색 경로를 정리하며 제품 기능·API 응답·DB 스키마를 변경하지 않는다. 기준 main은 `29e5623`이다.

## DOC-STRUCT-002 · 변경

상위: DOC-STRUCT-001.

- 작성자별 산출물을 `docs/product`, `ui`, `api`, `architecture`, `database`, `ai`, `operations`, `verification`, `history`로 재배치했다. 문서·그림·UC·ERD의 관련 파일을 함께 이동했다. 원본 `docs/00_source`는 보존한다.
- `fridge_vision`은 `modules/vision`, `phone_live`는 `modules/camera`로 이동했다. Python 패키지 경로는 `modules.vision`이다. 인식과 촬영은 각각의 의존성·실행기를 유지한다.
- 루트 README를 최신 기능의 진입점으로 바꾸고 배포 README 두 개를 하나로 합쳤다. 과거 설명은 날짜와 범위를 표시해 보존했다.
- 문서 상대 링크, 경로 표기, Vision bridge·테스트 import, step7 배포 파일 선택과 촬영 서버의 인식 모듈 경로를 갱신했다. AGENTS의 저장 규칙도 주제별로 바꿨다.
- 전체 이전 경로는 [경로 대조표](repository-paths.json)를 따른다. 과거 커밋을 가리키는 GitHub URL은 당시 위치를 유지한다.

## API-STRUCT-001 · 실행·배포 경로

상위: DOC-STRUCT-002. 루트 앱은 계속 `python -m app.main`, bridge는 `python scripts/vision_kini_bridge.py --help`로 실행한다.

```powershell
# 저장소 루트에서 설치. 모듈별 설치 환경은 기존과 같이 별도 관리한다.
python -m pip install -r modules/vision/requirements.txt
python -m pip install -r modules/camera/requirements.txt
# 인식 모듈은 자체 폴더를 작업 디렉터리로 실행한다.
Set-Location modules/vision
python main.py --help
# 촬영 서버도 자체 폴더에서 실행한다.
Set-Location ../camera
python server.py --help
```

상위: API-STRUCT-001. 기존 `run.bat`과 Vision VS Code 설정은 해당 모듈 폴더 기준 실행을 유지한다. `scripts/package_step2_release.py --stage step7`은 `modules/__init__.py`와 `modules/vision`의 bridge 파일을 포함한다. 기존 서버 릴리스의 파일을 바로 이동하거나 실행 중인 서비스를 변경하지 않았다.

## DOC-STRUCT-003 · 기존 로컬 작업 폴더에서 갱신하기

상위: DOC-STRUCT-002. 이번 작업은 별도 worktree에서 수행했다. 원래 작업 폴더의 미커밋 추천 기능·개인 DB·비밀 설정은 수정하지 않았다.

- 기존 미커밋 코드는 먼저 보존하고 이 브랜치를 반영한다. 실제 충돌이 발생하면 AGENTS의 양쪽 내용 확인 절차를 따른다.
- Git이 추적하지 않는 `.env`, 모델·가중치, `captures`, `state`, `gallery`, 사용자 이름표, 인증서 등은 자동 이동하지 않는다. 이 자료가 있는 기존 폴더는 그대로 보존된다.
- 기존 `fridge_vision`의 필요한 모델·사진 자료는 새 `modules/vision` 아래 동일 상대 위치에, `phone_live`의 모델·사진 자료는 `modules/camera` 아래에 복사한 뒤 확인한다. 환경 파일은 후속 [공통 설정 규칙](environment.md)에 따라 루트 `.env` 한 곳에서 관리한다. 목적지에 같은 파일이 있으면 자동 덮어쓰지 않는다. 원본 삭제는 이 작업에 포함하지 않는다.
- 새 경로의 `.gitignore`도 모델·개인 사진·대기열·인증서·환경 파일 제외를 유지한다. 비밀 설정과 실제 데이터는 push하지 않는다.

## DOC-STRUCT-004 · 공통 에이전트 규칙 파일

상위: DOC-STRUCT-001, 사용자의 2026-12-03 규칙 파일 통합 요청. `CLAUDE.md`는 `@AGENTS.md` 한 줄로 공통 파일을 가리켰으며 별도 규칙은 없었다. 이 연결 파일을 삭제하고 `AGENTS.md`만 유지한다. 공통 규칙은 그대로 보존하며 도구가 자동으로 읽지 않는 경우 작업 시작 시 이 파일을 명시하도록 안내한다. `CLAUDE.md` 이름의 연결 파일도 함께 유지하는 구성은 사용하지 않는다.

상위: DOC-STRUCT-004. 삭제 전 연결 파일이 한 줄뿐임을 확인했다. README·규칙 파일·경로 대조표를 갱신하고 남은 파일 참조와 `git diff --check`를 확인한다. 실행 코드·설정·API 변경이 없어 추가 코드 테스트는 수행하지 않는다. main 반영은 계속 보류한다.

## KPI-STRUCT-001 · 검증

상위: API-STRUCT-001, DOC-STRUCT-002.

- Vision API·재고 연결 및 관련 UI 검사: 77개 통과, OpenCV 없는 기본 환경의 촬영 경계 검사 1개 건너뜀. 별도 임시 환경에 OpenCV를 준비해 해당 경계 검사 1개 통과. 그 환경의 브라우저 검사 1개는 Playwright가 없어 건너뛰었으며 기본 환경의 같은 UI 검사는 통과했다.
- 독립 Vision 모듈: 89개 통과, 전용 PostgreSQL 환경이 필요한 통합 검사 1개 건너뜀. 실제 모델·사진·운영 DB를 사용하지 않았다.
- 추천·카탈로그·B 실행기·웹·기기 경로 회귀: 67개 통과, 기존 main의 오래된 화면 스크립트 기대값 1개 실패. 깨끗한 origin/main 추출본에서도 같은 실패를 재현했다. 이미 적용된 `cooking_voice.js`를 기대 순서와 정적 파일 제공 검사에 추가하여 해당 템플릿 검사 2개를 재검증하여 통과했다.
- JavaScript API client: 28개 통과. 전체 Python 테스트 수집: 1,016개, 수집 오류 없음. 전체 1,016개 실행 완료를 의미하지 않는다.
- Markdown 로컬 링크 399개 검사: 이동으로 생긴 누락 없음. Git 제외 원본 `docs/00_source/report.md`를 가리키는 2개 링크만 이 worktree에 대상 파일이 없다.
- 새 모듈·scripts·tests의 Python 문법 검사 통과. Vision bridge·인식·촬영 실행기의 `--help` 확인. Step7 배포 묶음 232개 파일과 새 패키지 포함·격리 추출 후 bridge import 확인.
- 실제 카메라·모델 추론, 운영 서버·DB·외부 AI 호출과 배포는 수행하지 않았다. 원래 작업 폴더의 미커밋 변경을 보존했다.

**KPI-STRUCT-002 · 셀프 리뷰** — 상위 DOC-STRUCT-002, API-STRUCT-001. API 키·비밀번호·개인 DB를 추가하지 않았으며, 원본 보고서는 수정·이동하지 않았다. 코드 변경은 모듈 import·실행·패키징 경로와 오래된 테스트 기대값에 한정한다. 입력 검증, AI 타임아웃과 실패 처리, API 요청·응답 의미를 변경하지 않았다. 관련 문서와 경로표를 함께 갱신했다. GitHub main 직접 push·force push는 하지 않는다.

## 사람이 결정해야 할 것

**DEC-STRUCT-001** — 상위 DOC-STRUCT-001~003. 저장소 재배치와 커밋·push는 승인됨. 추가 제품 정책 결정은 없다. 이 브랜치의 PR 검토·main 병합과 운영 서버 배포는 별도 단계이며 사용자 후속 지시에 따라 오늘 마무리 단계까지 보류한다. 이번 push는 작업 브랜치만 대상으로 한다. 과거 문서는 삭제하지 않고 보존한다.
