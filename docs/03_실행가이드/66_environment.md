# 공통 환경 설정

## ENV-PASTA-SCENARIO-1211 · 개인별 면 대체와 섭취량

상위 OPS-PASTA-SCENARIO-1211·API-MEAL-CONNECT-03~06. 사용자 승인으로 기존 B 서버/환경에서 새우 브로콜리 크림파스타 연결과 개인별 섭취량을 보완한다. 새 환경 변수·키 교체·권한 확대는 없다. 2026-12-12 운영에서 생크림/우유 레시피와 개인 식사2행 저장을 확인했다. 보호 환경 파일은 배포 전 해시와 동일하다. 식품 대표 영양값의 추정 표시·알레르기·분량 확인을 유지한다. 실행/확인/복구는 [배포 기준](../04_작업기록/112_배포_운영_이력.md#ops-pasta-scenario-1211--새우-브로콜리-크림파스타)을 따른다.

## ENV-COMPACT-FOLLOWUP-1211 · 사진·저장 형식 후속 확인

상위 OPS-COMPACT-FOLLOWUP-1211·ENV-FRIDGE-PHOTO-01. 대상 운영 B 서버, 관리 앱/DB 담당, 실제 확인2026-12-11. H2의 잘못된 사진 연결은 승인 후 NULL로 정리했고 사진 API200·빈 목록을 확인했다. 실제 촬영 전 상태이며 키/환경 변경은 없다. compact 가구 식사 시간 목록은 후보 코드에서 아침·점심·저녁 순서로 고정한다. 현재 운영과 추가 후보 배포 상태·복구는 [배포 기준](../04_작업기록/112_배포_운영_이력.md#ops-compact-followup-1211--사진-연결-후속-정리)을 따른다. 시연 최종 점검은 이번 범위에 포함하지 않는다.

## ENV-AI-SHARED-WEIGHTS-1210 · 모델 파일 공유 후보

상위 KPI-AI-SHARED-WEIGHTS-1210, NFR-002·003·007. 관리: 통합 전다정·서버 김재웅, 코드/합성 확인2026-12-10. `KINI_OLLAMA_SHARED_WEIGHTS=0`이 기본이며 기존 요청을 그대로 보낸다. `1`은 모든 로컬 생성/검사/정책 준비의 options에 `use_mmap:true`를 더한다. 0/1 이외 값은 시작 시 거절한다. 모델·정책·입력/출력·context·temperature·시간 제한·동의·예산·실패 시 차단은 바꾸지 않는다. LangChain 구조화 호출은 생성자에서 지원하지 않는 옵션을 넣지 않고 실제 invoke의 전체 options로 전달한다.

공용/검사 Ollama **두 서비스 모두** `deploy/api/ollama-shared-weights.conf`의 `LLAMA_ARG_REPACK=0`을 적용해야 가중치 repack 익명 사본을 남기지 않는다. 앱 후보는 `deploy/api/kini-shared-weights.conf`로 파일 공유와isolated모드를 함께 선택한다. 파일만 추가했으며 설치/enable·운영 전환은 하지 않았다. mmap만 켜거나 일부 호출에서 옵션이 누락되는 혼합 설정은 모델 재로딩/중복 사본을 유발할 수 있어 채택하지 않는다. 공유하는 것은 변경 불가한 모델 가중치 파일이며 사용자 프롬프트/개인정보 검사 승인은 공유하지 않는다. 두 context는 별도 프로세스다.

사람 결정: 운영 적용 보류 유지. 실제 기능/동시·긴 입력/장시간 검수·메모리 보장 후 적용 시점을 정한다. 메모리 절감은 같은 EC2의 시간당 요금을 낮추지 않으며 실제 청구/크레딧은 별도 비공개 자료에서 확인한다. 준비/복구는 [배포 기준](../04_작업기록/112_배포_운영_이력.md#ops-ai-shared-weights-1210--모델-파일-공유-후보)을 따른다.

## ENV-AI-ISOLATION-1210 · 개인정보 검사 전용 로컬 컨텍스트

상위 AI-PREFILL-NEXT-1210, NFR-002·003·007. 관리: 통합/배포 전다정, 서버 연동 김재웅. 코드/후보 확인 2026-12-10; 운영 활성화 기록이 아니다. `KINI_PRIVACY_INSPECTOR_MODE=shared`가 기본이며 기존 `127.0.0.1:11434`를 사용한다. `isolated`는 같은 모델 파일을 읽는 전용 `127.0.0.1:11435`를 사용한다. 다른 값은 오류다. 주소/포트를 사용자 입력·원격 URL·프록시로 바꿀 수 없고 전용 경로 장애 시 shared로 우회하지 않는다.

**KPI-INSPECTOR-READY-1215 · 상위 AI-PREFILL-NEXT-1210, API-DEPLOY-READY-1215.** 배포 전에는 실행 중인 서비스와 후보의 검사 모드, 모델 가중치 공유 옵션, 추천 파이프라인이 일치하는지 확인한다. systemd의 EnvironmentFile 외에 drop-in에서 설정한 값도 대조하며 비밀값은 출력하지 않는다. 읽기 전용 임시 환경에서 합성 추천 한 건으로 기동 준비를 마친 뒤 Ready를 반복 검증한다. DB 조회와 로컬 모델 검사 중 하나라도 실패하면 전환하지 않는다. 최초 응답과 후속 응답을 구분하고 사용자 검사 결과를 캐시하지 않는다. 제한과 실패 대응은 [배포 안내](../../deploy/README.md)를 따른다.

전용 모드는 시작 시 공개 고정 정책을 준비하고, 요청마다 같은 정책/2048 context/temperature 0/최대8 출력 토큰/기존 timeout으로 **전체 입력을 새로 검사**한다. 3인 이상 요청의 중복 정책 준비 호출만 생략한다. 검사 승인·응답을 애플리케이션 캐시로 재사용하지 않는다. 같은 모델 digest를 쓰며 모델 교체·외부 AI 전송·임상 판정 변경은 없다. 입력 프레임은 허용 필드·열 분할·개수·타입·영양값·구간·목표 코드로 재검증하고, 유효한 프레임은 반드시 로컬 모델의 fresh boolean 승인을 받아야 한다. 불완전 응답·문자열 true·잘린 context·접속/시간 초과는 승인으로 처리하지 않는다.

전용 service 후보는 `deploy/api/kini-privacy-inspector.service`, 앱 opt-in 후보는 같은 폴더의 `kini-privacy-inspector.conf`다. 새 프로세스는 기존 모델 경로를 read-only로 사용하며 localhost 외 통신을 차단하고 stdout/stderr를 보관하지 않는다. 모델 파일을 다운로드하거나 기존 Ollama 설정을 바꾸지 않는다. 메모리 상한 3GiB·Tasks128이므로 실제 여유와 OOM/재시작을 먼저 확인한다. 준비/실행/성공·실패 대응은 [서버 기준](../04_작업기록/112_배포_운영_이력.md#ops-ai-isolation-1210--검사-전용-컨텍스트-후보)을 따른다. 사람이 결정해야 할 것: **[먼저 결정] DB 이관 후 실제 추천 종단 확인과 운영 opt-in 시점**. 추가 메모리 사용을 운영에 허용할지도 실측 자원과 함께 결정한다.

**ENV-AI-CAPACITY-1210** — 상위 KPI-AI-CAPACITY-1210. 2026-12-10 메모리/제한 동시 호출 검수 후 기본shared와 운영환경을 유지했다. 가용약1.41GiB·검사기3GiB 상한 도달 및 기존AI 과거 최고치 때문에 현재사양의 상시isolated 전환은 보류 권장이다. 자원 예산/상주 구조와 실제 부하 검수를 먼저 결정한다. 실제 메모리·시험 보호와 영구unit의 차이는 [배포 기준](../../deploy/README.md)의 OPS-AI-CAPACITY-1210을 따른다.

## ENV-PERF-1210 · 조회 프로세스 재사용 후보

> 아래 후보·승인 대기 설명은 최초 측정 시점의 이력이다. 2026-12-10 사용자가 PR #193 검토 후 main 병합·운영 배포를 승인했다. 최신 배포 결과는 후속 운영 기록을 따른다.

상위 NFR-001·003·005·007. 관리: 통합 전다정/DB 김재웅/화면 이원준. 확인 2026-12-10, 운영 환경의 별도 후보 검증이며 운영 활성화 확인일은 아니다. `KINI_PERSISTENT_READS=1`은 B의 LG_KINI 조회 allowlist에만 앱 프로세스 2개를 재사용한다. 기본 미설정/0은 기존 일회용 프로세스다. 세션 복원·가구·재고·카탈로그·식재료 검색·자료 상태·식사 기록·영양 집계·주간/월간 GET을 포함한다. POST AI/저장·음성과 완료 상태를 동기화할 수 있는 알림 GET은 기존 dispatcher를 유지한다. Gunicorn 시작 때 SELECT 1로 앱/연결을 준비하며, 준비 실패 시 다음 요청에 재생성한다. 대기열 시간도 원래 기한에 포함하며 기한 초과 프로세스는 종료한다.

인증·auth_version·가구 RLS·보고서 동의는 매번 재검사한다. 조회 자식은 DB 소켓 재사용을 명시 활성화한다. 별도 `KINI_DB_REUSE=1`은 다른 지속 프로세스에도 스레드별 유휴 소켓 1개를 허용하며 기본은 off다. 반환 전에 rollback으로 미커밋 작업·로컬 가구/로그인 범위·트랜잭션 잠금을 없애고 매 요청 새 어댑터를 만든다. 깨진 소켓/설정 변경/반환 실패는 폐기한다. 개인 응답·쿠키·개인정보 검사 승인은 캐시하지 않는다. LangChain HTTP 연결도 스레드/프로세스별 재사용하고 요청별 키·시간 제한·예산·store=false·추적 비활성은 유지한다. DB URL/스키마/권한/모델/tier/요금 한도는 바꾸지 않는다. 보고서의 기존 Luna/Sol은 추천 클라이언트와 같은 none/low 추론 강도를 명시하며 다른 모델의 기존 설정은 유지한다.

공개 JS/CSS는 gzip, 내용 해시 URL만 장기 캐시한다. 서버 실행 중 정적 파일을 수정하면 다음 페이지 요청부터 새 내용 해시 URL과 gzip 본문을 사용한다. 이전 해시 URL 요청은 재검증하며 API/HTML은 no-store다. 로고는 원본 PNG와 RGBA 픽셀이 같은 무손실 WebP와 PNG fallback을 사용한다. 준비/복구는 [배포 기준](../04_작업기록/112_배포_운영_이력.md#ops-perf-1210--조회-재사용-후보-적용)을 따른다. 사람이 결정해야 할 것: **[먼저 결정] DB 이관 완료 후 실제 레시피 재검수와 운영 활성화 여부**. 69번의 실제 서버/PC 소표본 측정과 한국 Wi-Fi·LTE·5G별 p95 합격 판정은 구분한다.
**ENV-RELEASE-FINAL-1210** — 상위 KPI-RELEASE-FINAL-1210-01, ENV-MEAL-COMPLETE-1210. 확인2026-12-10, 관리: 배포/통합 전다정·DB 김재웅. 완료 main `8db2843`에서 기존 보호 meal-services.env에 `KINI_PERIOD_REPORT_AI_ENABLED=1`, `KINI_REMINDER_VOICE_ENABLED=1`을 추가했다. 기존 모델·비용 정책·DB 신원·추천 대화 동의·나머지 환경은 유지한다. 두 기능은 사용자별 유효한 별도 동의가 있어야 동작하며 브라우저 마이크/재생 권한은 별개다. 성능 개선 브랜치의 조회 재사용·새 프로세스/DB 연결 설정은 적용하지 않았다. 앞선 04:00 영양 보완 계획은 이번 사용자 제외 결정으로 운영 대상에서 뺐으며 관련 정책·예약·과거 기록 보완을 실행하지 않는다. 절차·복구는 [배포 안내](../../deploy/README.md)의 KPI-RELEASE-FINAL-1210-01을 따른다.

**ENV-MEAL-POLICY-1210** — 상위 105번 DEC-MEAL-POLICY-1210, API-LGK-MEMBER-CONSENT-1214. 음성 알림·보고서 AI 동의는 `members.profile.feature_consents`에 구성원별로 각 1년간 저장한다. 구성원 수정 API의 `feature_consents`로 해당 항목을 설정하거나 철회한다. 가구 조회 응답은 각 구성원에 유효 여부·만료일·갱신 필요를 반환한다. 동의는 서비스 설정이고 브라우저 마이크 권한·재생 잠금 해제는 기기 권한이다. 기기별 끄기만 비식별 localStorage 값으로 보존한다. 정기 영양 보완은 04:00 KST·최근 90일로 확정했다. 실제 서버 플래그·예약 설치 여부는 코드 결정과 구분한다.

**ENV-MEAL-COMPLETE-1210** — 상위 105번 ENV-MEAL-COMPLETE-01. 잔여 기능 후보에서 `KINI_PERIOD_REPORT_AI_ENABLED=1`은 별도 보고서 동의 후 기존 예산·모델을 사용하는 AI 해설을 허용하고, `KINI_REMINDER_VOICE_ENABLED=1`은 저장된 이용 동의와 브라우저 권한을 갖춘 음성 식사 알림을 허용한다. 기본값은 모두 off다. `OPENAI_REPORT_MODEL`은 기존 요금표에 있는 모델이어야 하며 미설정이면 `OPENAI_RECOMMENDATION_MODEL`을 따른다. 실제 키·검토 식품 연결 JSON·가구 allowlist는 Git 밖 보호 경로에 둔다. 신규 RLS·컬럼·예약 및 실제 활성 상태는 [확인 필요]. 준비·실행·성공/실패 조건은 [105번](105_식사알림_보고서_연결_검수.md#2026-12-10-잔여-기능-구현-후보)을 따른다.

**현재 운영 예산(2026-12-09 사용자 승인): OpenAI `unlimited` 모드. 앱의 비용·횟수 상한 없음. 아래 API-ENV-UNLIMITED-20261209를 기준으로 하며 이전 limited 기록은 당시 이력이다.**

## ENV-CINT-CONTEXT-01 · 조리 최근 문맥 해석(2026-12-08)

상위: 08번 API-CINT-CONTEXT-01~03, 99번 DEC-CINT-CONTEXT-20261208. 직전 질문의 짧은 답변 연결은 모델 없이 동작한다. 선택적인 복합 문맥 해석은 기존 `KINI_COOKING_LOCAL_AI=1` 설정과 `configured_model()`의 기존 모델 선택을 사용한다. 이번 작업은 실제 환경 설정을 변경하지 않았다.

**ENV-CINT-HELP-1221 · 레시피 표현과 후속 설명** — 상위 API-CINT-HELP-03~04. 조리 표현 해석에 로컬 모델을 사용하려면 해당 환경에 `KINI_COOKING_LOCAL_AI=1`과 로컬 `OLLAMA_BASE_URL`, 준비된 `OLLAMA_MODEL`을 설정한다. 기존 값의 기본 비활성 정책에 따라 설정하지 않거나 모델 연결이 실패하면 준비된 관찰 기준과 설명을 사용한다. 2026-12-21 로컬 CPU 검수에는 `qwen2.5:3b-instruct-q4_K_M`을 사용했다. 음성 질문의 응답 지연 목표 및 실제 운영 모델 설정은 [확인 필요]다.

**ENV-CINT-LATENCY-1221 · 로컬 조리 음성 응답 시간** — 상위 API-CINT-HELP-05, NFR-01. `LOCAL_STT_CPU_THREADS`는 CPU 로컬 Whisper 모델의 처리 스레드 수이며 기본 2, 해당 호스트의 논리 CPU 수 이내로 설정한다. GPU STT의 기존 CPU 스레드 설정은 유지한다. `KINI_COOKING_EXPLANATION_WARMUP=1`과 `KINI_COOKING_LOCAL_AI=1`을 함께 사용하면 B 서버 시작 시 같은 Ollama 조리 설명 모델을 준비한다. 새 사용자 발화나 프로필은 워밍업에 쓰지 않는다. 모델 연결이 실패하더라도 기존 답변 대체 경로로 실행한다. 2026-12-21 개발 PC i7-12700 CPU 합성 WAV 네 건 비교에서는 2스레드 평균 2.83초, 8스레드 2.33초이며 전사문이 동일했다. 다른 장비에서는 기존 기본값과 비교해 설정한다.

`OLLAMA_BASE_URL`은 기본 `http://127.0.0.1:11434`. HTTP localhost/127.0.0.1/::1만 허용하며 사용자정보·경로·쿼리·fragment·redirect·프록시는 허용하지 않는다. `/api/chat`에 `app/prompts/cooking_context.md`와 제한된 입력을 보내며 연결/읽기 timeout은 1초/6초, 자동 재시도는 없다. 입력 JSON은 공백을 줄여 최대 4,000자로 제한하고 초과하면 재질문한다. JSON 스키마, temperature=0, num_ctx=4096, num_predict=220을 사용한다. 외부 클라우드 모델 자동 전환은 없다.

실제 모델 가동 시 합성 재료·가족으로 복합 정정과 불명확 발화의 재질문, 모델 응답 속도를 검수한다. 모델 출력 스키마·근거 검증은 자동 검사로 확인했다. 후속 PC 실제 모델 검사에서 6초 제한 초과와 set/add 오인이 확인됐으므로 활성화 완료·사용 가능 상태로 보지 않는다. 2026-12-08 후속 합성 실측에서도 3B 지연과 1.5B의 복합·정정 누락으로 기본 비활성(0)을 유지한다. 실제 설치 모델이나 공통 모델 선택은 바꾸지 않았다. 상세는 69번 KPI-CINT-LOCAL-MODEL-20261208을 따른다. 서버 활성화는 수행하지 않았다. 운영 배포는 별도 세션 범위다.

유형: 설정 참조 · 관리 역할: 공통·배포 담당 · 정리: 2026-12-03
검증 범위: 기존 문서·저장소 경로 대조. 실제 운영·모델·외부 연결은 재검증하지 않음.

**DOC-ENV-001 · 근거와 범위** — 상위: [문서 안내](../00_문서안내.md)의 DOC-NAV-001·023, [구조 변경](../04_작업기록/68_저장소_구조변경_이력.md)의 DOC-STRUCT-001~003, [운영 반영 기록](../04_작업기록/81_배포_통합_검증기록.md#source-25a0afad63)의 API-DEPLOY-001, 사용자의 2026-12-03 env 통합 요청. 새 제품 정책을 정의하지 않고 기존 설정 항목·실행 계약을 정리한다.

## ENV-CINT-NAMES-1217 · 조리 재료 표기 확인

상위 08번 API-CINT-NAMES-1217. 2026-12-17 이원준/Codex.

- 등록명과 검토된 별칭은 외부 호출 없이 처리한다. 추가 표기 조회는 기존 설정이 `KINI_B_AI_MODE=real`, `KINI_B_EXTERNAL_APPROVED=1`, `KINI_RECOMMENDATION_DIALOGUE_PROVIDER=openai`를 모두 만족할 때만 시도한다.
- 표기 조회에는 공개 재료명 한 개만 사용한다. 대화 내용, 미등록 입력 단어, 가족 정보는 전송하지 않는다. 개인정보 검사 제한은 2초, 외부 모델 요청 제한은 4초이며 기존 호출 예산을 적용한다. 실패하거나 비활성화된 경우 사용자에게 확인을 요청한다.
- 텍스트·모의 음성 전사, 모델 응답 대역을 사용해 검증했다. 운영 환경의 실제 외부 모델 응답은 [확인 필요].

## API-ENV-001 · 하나의 예시와 로컬 파일

상위: DOC-ENV-001. 기존 루트·일반 서버·B 서버·Vision의 설정 예시 네 개를 [루트 `.env.example`](../../.env.example) 한 개로 합쳤다. 기존 45개 변수 이름을 모두 보존하고 공통 항목은 한 번만 정의했다. 서로 달랐던 DB·모델 기본값은 아래 환경별 차이를 따른다. 실제 비밀 설정과 현재 운영 서버는 변경하지 않았다.

저장소 루트에서 `.env.example`을 `.env`로 복사해 필요한 항목을 입력한다. 이미 `.env`가 있으면 덮어쓰지 않는다. 모듈 하위에 별도 `.env`를 만들지 않는다.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

- 기존 웹 앱·로컬 도구는 루트 `.env`를 읽는다. 별도 app.lg_kini 미리보기는 API-ENV-LG-001의 분리된 설정을 따른다. Vision과 촬영 서버도 루트 파일을 읽도록 바꿨다. 실행 작업 디렉터리가 달라도 파일 위치는 같다.
- 루트 bridge는 명령 실행 시 루트 `.env`를 읽는다. 모듈 import만으로 설정을 읽거나 통신하지 않는다.
- 이미 주입된 OS 환경변수가 `.env`보다 우선한다. 모듈별 예전 `.env`를 병행해서 읽지 않는다. 설정을 바꾼 뒤 실행 프로세스를 다시 시작한다.
- B 실행기는 로컬 `.env`를 자동으로 읽지 않는다. 기존 systemd의 `/etc/kini-b/runtime.env` 명시 주입을 유지한다. `.env.example`은 설정 목록이며 운영 배포 완료를 뜻하지 않는다.

## TBL-ENV-001 · 환경별 차이

상위: API-ENV-001.

| 실행 환경 | 실제 설정 위치 | 공통 예시와 다른 점 |
| --- | --- | --- |
| 로컬 웹·Vision·촬영·bridge | 저장소 루트 `.env` | 기본 SQLite, Qwen2.5, 외부 AI·구형 재고 쓰기·사진 전송 비활성 |
| 일반 서버 구성 | `/etc/kini/server.env` | `KINI_DB_BACKEND=postgres`, `KINI_DB_SCHEMA=kini_private`, 검증된 TLS DB URL. 기존 서버 모델은 Qwen3.5였으므로 실제 설치 모델과 일치시킴 |
| B 신규 합성 설치 | `/etc/kini-b/runtime.env` | installer가 DB 파일을 `/var/lib/kini-b/synthetic.sqlite3`, 피드백 옵션을 `/etc/kini-b/meal-feedback-options.v1.json`으로 설정. 기존 파일은 보존 |
| B 실제 운영 | 같은 보호된 서버 경로 | 기존 승인된 AI/storage 모드·DB·모델·호출 예산을 사용. 이번 변경에서 전환하지 않음 |

## API-ENV-LG-001 · LG_KINI 로컬 미리보기

상위: API-ENV-001. 미리보기는 루트의 Git 제외 파일 `.env.supabase.local` 또는 실행 환경에서 `KINI_DB_SCHEMA=kini_private`, `KINI_DATABASE_URL`, `KINI_GREENFIELD_SESSION_SECRET`을 읽는다. DB URL에는 `kini_app` 역할과 신뢰하는 CA를 사용한 `sslmode=verify-full`을 설정한다. 서명 비밀값에는 32자 이상의 임의 값을 사용한다. 포트 기본값은 `5002`다. 공통 예시를 복사했다면 APP_PORT를 5002로 명시한다. 기존 앱·운영 API용 DB 설정을 그대로 복사하지 말고 LG_KINI 대상·역할·키를 확인한다. 공통 예시에는 미리보기 전용 KINI_GREENFIELD_SESSION_SECRET 항목도 포함하며 실제 값은 비워 둔다. [미리보기 실행 절차](64_로컬_실행_및_문제해결.md#lg_kini-로컬-미리보기)

외식 사진 인식은 실행 환경 또는 이 저장소 루트 `.env`의 `OPENAI_API_KEY`를 읽는다. `OPENAI_MEAL_VISION_MODEL`을 지정하면 사진 인식 모델을 바꿀 수 있다. 기본값은 `gpt-4o-mini`다. [외식 기록 API](../02_기술문서/86_LG_KINI_DB_인수인계.md#api-lg-kini-02--앱-외식-기록)

## AI-ENV-001 · 공통 기본값과 연결 이름

상위: TBL-ENV-001. `KINI_USE_OPENAI=0`, `KINI_B_EXTERNAL_APPROVED=0`, `VISION_ALLOW_LEGACY_SUPABASE_WRITE=0`, `UPLOAD_PHOTOS=false`, 외부 tracing 비활성을 유지한다. API 키·비밀번호·토큰은 모두 비어 있다. `SUPABASE_URL`은 연결 주소이며 키 설정만으로 구형 재고 쓰기를 켜지 않는다.

상위: API-ENV-001. Vision 장치 연결의 `KINI_API_URL`·`KINI_ACCESS_TOKEN`·로그인 항목과 bridge의 `KINI_A_API_URL`·`KINI_A_API_TOKEN`은 기존 요청 경계가 달라 변수명을 유지한다. `OPENAI_MODEL`은 선택적 Vision 엔진, `OPENAI_RECOMMENDATION_MODEL`은 추천 설명·순위 경로의 설정이다. (2026-12-04 조민준) `OPENAI_MEAL_ANALYSIS_MODEL`은 먹은 음식(글·사진) 영양 추정 경로의 설정이다(비면 `gpt-5.4-mini`). 이 경로는 사용자 지시로 `KINI_USE_OPENAI`와 관계없이 OpenAI를 기본으로 쓴다. `OPENAI_API_KEY`가 없으면 'AI 분석 설정 없음'으로 표시하고 영양값을 반영 대기로 둔다. `KINI_MEAL_ANALYZER=demo`이면 네트워크 없는 시연용 분석기를 쓴다([95번](../02_기술문서/95_먹은음식_입력_영양분석.md)). (2026-12-07 조민준) 주간·월간 식사 보고서(`app/report`)는 `OPENAI_REPORT_MODEL`(비면 `OPENAI_MEAL_ANALYSIS_MODEL` → `gpt-5.4-mini`)과 `OPENAI_REPORT_REASONING_EFFORT`(비면 `low`)를 쓴다. `KINI_REPORT_ESTIMATES=exclude`이면 AI 추정 영양값을 집계에서 빼고, `KINI_REPORT_WRITER=demo`이면 시연용 문구를 쓴다. 키가 없으면 수치와 정해진 문구로만 보고서를 만든다. 데이터는 `KINI_PRIVATE_DATABASE_URL`로 kini_private을 읽기 전용 조회한다([102번](../02_기술문서/102_주간_월간_식사보고서.md)). 이름이 비슷하다는 이유로 서로 대체하지 않는다.

상위: TBL-ENV-001. (2026-12-03 조민준) Vision의 별도 개수 재고 경로는 LG_KINI `kini_private.stock_event`·`fridge_stock`에 Supabase Session pooler로 **Postgres 직접 연결**한다(supabase-py Data API 미사용). 이를 위해 `DB_HOST`·`DB_PORT`·`DB_NAME`·`DB_USER`·`DB_PASSWORD`·`SUPABASE_ACCOUNT_ID`·`SUPABASE_FRIDGE_ID`를 예시에 빈 값으로 추가했다. `DB_PORT`·`DB_NAME`이 비면 `5432`·`postgres`. 이 경로는 여전히 `VISION_ALLOW_LEGACY_SUPABASE_WRITE=1`이고 `KINI_API_URL`·`KINI_A_API_URL`이 비어 있을 때만 켜지며, 접속 정보만으로는 활성화되지 않는다. `SUPABASE_PUBLISHABLE_KEY`·`SUPABASE_SECRET_KEY`는 이 경로에 필요 없고 사진 업로드(`UPLOAD_PHOTOS=true`)에만 쓴다. 상세는 [90번 6장](../02_기술문서/90_Vision_모듈_참조.md). (2026-12-08 조민준) LG_KINI 재고가 `kini_private.inventory_items`·`inventory_events` 원장으로 합쳐져 `stock_event`·`fridge_stock`이 삭제됐으므로, 같은 접속 설정으로 반영 확인된 변경만 `kini_private.apply_inventory_event`(`source='vision'`, 단위 '개')로 넣는다. 환경 변수 이름은 바뀌지 않았다.

## DOC-ENV-002 · 기존 파일 정리

상위: API-ENV-001. 확인한 원래 작업 폴더의 실제 로컬 비밀 설정은 루트 `.env` 한 개였으며 병합할 하위 파일은 없었다. 해당 파일은 수정·복사·출력하지 않았다. 다른 PC에 하위 `.env`가 있다면 공통 루트 파일에 없는 항목만 옮기고, 같은 키에 다른 값이 있으면 사용할 값을 확인한다. 확인 전 원본 파일을 삭제하거나 덮어쓰지 않는다. 비밀 파일·토큰·서버 자격정보는 Git에 추가하지 않는다. `.env`뿐 아니라 `server.env`·`runtime.env` 같은 서버 설정 이름도 Git 제외에 포함하고, 루트 `.env.example`만 예외로 허용한다.

과거 검증·준비 문서의 `deploy/server.env.example`, `deploy/api/runtime.env.example`, Vision `.env.example` 표기는 당시 위치다. 현재는 공통 예시를 사용하며 환경별 변경은 TBL-ENV-001을 따른다.

## KPI-ENV-001 · 검증

상위: API-ENV-001·AI-ENV-001.

- 공통 예시 중복 키·비밀값 공란·기본 opt-in, 모듈 폴더 실행 시 루트 `.env` 선택, OS 환경변수 우선순위, 하위 `.env` 무시, bridge 로딩, Git 비밀 파일 제외 검사 8개 통과.
- 서버 DB·로컬 모델·추천 Ollama 설정 검사 25개 통과. B 실행기 검사 36개 통과. 독립 Vision 검사 89개 통과, 전용 PostgreSQL 통합 검사 1개는 환경 미준비로 건너뜀.
- installer shell 문법 검사와 임시 예시 파일에 대한 B 서버 경로 두 항목의 변환을 확인했다. 기존 환경 파일을 보존하는 설치 분기를 유지했다. 실제 시스템 설치·서버 재시작은 하지 않았다.
- Step7 배포 묶음에 루트 `.env.example`만 포함되고 실제 `.env`·삭제한 서버별 예시는 포함되지 않음을 확인했다. bridge `--help`와 문서 링크 검사를 통과했다. 원본 보고서의 Git 제외 링크는 기존과 같다.
- 실제 로컬 비밀 파일과 운영 DB·서비스·외부 AI는 변경·호출하지 않았다.

**KPI-ENV-002 · 셀프 리뷰** — 상위 API-ENV-001, AI-ENV-001. 키·비밀번호·토큰은 예시에 비워 두었고 서버 환경 파일 이름도 Git 제외에 추가했다. 입력 검증·AI 타임아웃·실패 처리·API 요청/응답 형식은 변경하지 않았다. 환경 로딩과 배포 변경에 맞춰 README·환경 안내·경로 대조표를 갱신했다. main 직접 push·merge는 하지 않는다.

## 사람이 결정해야 할 것

**DEC-ENV-001** — 상위 DOC-ENV-001. 기본 합성·로컬 모드를 유지하므로 새 제품 정책 결정은 없다. 실제 운영의 DB·모델·키·AI 모드 변경은 이번 통합에 포함하지 않는다. 사용자의 후속 지시에 따라 main 반영은 오늘 마무리 단계까지 보류한다.


## API-ENV-A4000-1216 · 전체 서비스 이전 후보

상위 API-ENV-002, API-DEPLOY-GUIDE-001. 2026-12-16 이원준/Codex. RunPod와 B 담당자는 `deploy/api/runpod.env.example`을 보호 경로에 복사하고 [전체 서버 실행 절차](../../deploy/README.md)의 API-DEPLOY-A4000-1216을 따른다. `KINI_GPU_STT_ENABLED=0`, `LOCAL_STT_DEVICE=cuda`, `LOCAL_STT_COMPUTE_TYPE=float16`으로 같은 GPU 호스트에서 Whisper를 사용한다. `KINI_RUNPOD_STATE_DIR`는 릴리스 외부의 전용 쓰기 경로다. 실제 GPU 실행과 운영 전환은 [확인 필요].

## API-ENV-GPU-CUTOVER-1217 · 예약 작업 보호 환경

상위 API-ENV-A4000-1216, API-DEPLOY-GPU-CUTOVER-1217. 2026-12-17 김재웅 작업 브랜치/Codex. GPU 후보의 식사 알림과 음성 보관 정리는 서로 다른 일반 OS 사용자 및 DB 권한으로 실행한다. 보호 환경은 릴리스 외부에 준비한다.

| 경로 예시 | 설정 |
| --- | --- |
| `/opt/kini-runpod/private/reminders.env` | 알림에 필요한 기존 제한 DB 로그인과 알림 설정, 0600 소유자 전용 |
| `/opt/kini-runpod/private/reminders.accounts` | 운영에서 승인한 알림 대상 목록, 0600 |
| `/opt/kini-runpod/private/retention.env` | 기존 정리 전용 DB 로그인과 보관 설정, 0600 |
| `/opt/kini-runpod/state/reminders`, `/opt/kini-runpod/state/retention` | 해당 작업 사용자 소유 0700 상태 디렉터리. 실행 기록과 잠금 파일 저장 |

두 환경은 `KINI_DB_CONTRACT=lg_kini_v2`, `KINI_DB_BACKEND=postgres`, `KINI_DB_SCHEMA=kini_private`, `KINI_SEED_DEMO=0`과 `sslmode=verify-full` 및 해당 OS 사용자에게 읽기 가능한 CA 경로를 가진 `KINI_DATABASE_URL`이 필요하다. 기존 알림·정리 구성에서 해당 작업에 필요한 KINI 변수만 이전한다. 외부 AI 키와 웹 세션 비밀은 예약 환경에 넣지 않는다. 감시는 정리 상태 파일을 읽으며 별도 DB 환경이 필요 없다. 상태 디렉터리의 0600 `active` 파일은 AWS 예약 작업 종료 및 운영 승인 후에만 생성한다. 재시작에도 보호 설정과 상태를 유지할 영속 경로와 cron의 UTC 시간대를 확인한다. 운영 이전 검증은 [확인 필요].

2026-12-17 영속 GPU 후보는 `/workspace/kini-runpod` 내 `private/runpod.env`, `reminders-private/job.env`, `retention-private/job.env`와 각각의 사용자 소유 상태 디렉터리를 사용한다. 웹 환경에는 기존 운영의 제한 DB 로그인, 기존 세션 서명 비밀, Supabase·외부 AI 설정을 보호된 경로로 이전한다. 웹·알림·정리 사용자는 순서대로 UID 1901·1902·1903을 사용한다. 기존 AWS의 세 타이머가 활성인 동안 GPU의 실제 예약 작업을 비활성 상태로 유지하며 GPU 후보의 별도 검증 예산은 제한 모드로 운영한다. GPU 컨테이너 재시작용 [부팅 절차](../../deploy/README.md#api-deploy-gpu-cutover-1217--gpu-예약-작업-인수-및-복구)를 따른다.

## API-ENV-GPU-STT-1216 · 선택형 GPU 음성 인식

상위 API-ENV-002, API-VOICE-TURN-1216. 2026-12-16 이원준/Codex. B와 별도 RTX 4000 음성 서버를 연결하는 후보 설정이다. 실제 GPU와 서버 간 연결은 [확인 필요].

| 적용 위치 | 변수 | 값 |
| --- | --- | --- |
| 기존 B | `KINI_GPU_STT_ENABLED` | 기본 `0`. 팀이 음성 전송 범위와 서버를 확인한 후 후보에서만 `1` |
| 기존 B | `KINI_GPU_STT_BASE_URL` | 경로 없는 팀 전용 HTTPS 주소 또는 인증된 터널의 `http://127.0.0.1:포트` |
| 기존 B | `KINI_GPU_STT_MODEL` | 기본 `small`. GPU 서버의 모델명과 일치시킨다. |
| B와 GPU | `KINI_GPU_STT_TOKEN` | 전용 난수 32~256자. 영숫자와 `._~-`만 허용한다. 두 서버의 비밀 설정에서 같은 값을 사용하며 브라우저·Git·채팅으로 공유하지 않는다. |
| GPU 전용 | `LOCAL_STT_DEVICE`, `LOCAL_STT_COMPUTE_TYPE` | `cuda`, `float16`. 명시한 연산 설정이 우선한다. CPU 기본값은 `int8`이다. |
| GPU 전용 | `LOCAL_STT_MODEL_DIR`, `LOCAL_STT_MODEL` | 사전 준비한 Whisper 모델의 상위 디렉터리와 하위 이름. 기본 `models/stt`, `small` |

배포와 복구는 [배포 기준](../../deploy/README.md)의 API-DEPLOY-GPU-STT-1216을 따른다. B의 기존 DB·추천 모드·음성 합성·식사 알림 설정은 유지한다. 다른 서버로 음성 데이터를 보내는 범위와 전송 경로, 위탁 환경의 보관 정책은 활성화 전에 팀이 확인한다.

## API-ENV-002 · LG_KINI 계약과 로컬 음성 운영 설정

상위: API-ENV-001, AI-ENV-001, 사용자의 2026-12-03 실제 앱 연결 지시 및 다음 날 비밀번호 확인 결정. `KINI_DB_CONTRACT=lg_kini_v2`, `KINI_DB_BACKEND=postgres`, `KINI_DB_SCHEMA=kini_private`, `KINI_SEED_DEMO=0`을 새 프로젝트에만 함께 적용한다. `KINI_DATABASE_URL`은 rgmtyjsmojsfqzdzawvu 프로젝트의 기존 kini_app 연결과 `sslmode=verify-full`·올바른 `sslrootcert`를 포함해야 한다. 운영 값은 /etc/kini-b/runtime.env에 저장하며 전환 준비 후보는 /etc/kini-b/candidates/<release>/runtime.env에 root:kini-b 0640(부모 0750)으로 보관한다. 실제 값은 서버 밖·저장소·프론트 변수로 가져오지 않는다. Supabase API 키나 기본 postgres 비밀번호를 앱 역할 비밀번호로 대체하지 않는다. `KINI_SESSION_SECRET`은 32자 이상의 보호된 무작위 값이며 변경 시 기존 세션은 재로그인해야 한다. 기본 .env.example은 새 계약을 자동 활성화하지 않는다.

`KINI_PERSISTENT_SPEECH=1`은 로컬 음성 모델을 별도 프로세스에서 재사용한다. `LOCAL_STT_MODEL_DIR`·`LOCAL_TTS_MODEL_DIR`는 사전 준비된 모델의 위치이며 원문 음성 저장 경로가 아니다. 운영 의존성은 deploy/api/requirements.lock.txt를 사용한다. 실제 추천의 `KINI_B_AI_MODE=real`·`KINI_B_STORAGE=postgres`·`KINI_RECOMMENDATION_PIPELINE=langchain`, Ollama·외부 AI 승인·예산은 [서버 배포 절차](../../deploy/README.md)를 함께 따른다. 관련 Linux 합성 검사 328개와 JS 39개는 12월 3일 검증 결과다. 12월 4일 비밀번호 갱신 후 인증·TLS는 통과했고 최초 gate는 권한 부족(42501)으로 실패했다. 이후 DB 담당자 반영 완료 안내를 받고 읽기 전용 gate와 운영 코드의 INSERT/UPDATE 83개 컬럼 권한 대조가 통과했다. 실제 계정 인증·행 격리·쓰기·운영 앱 전환은 아직 검증하지 않았다. 최신 확인 범위는 배포 절차의 KPI-DEPLOY-GUIDE-004를 따른다. 비밀번호·서버 환경·DB 권한을 저장소에 반영하지 않는다.

`KINI_B_DEMO_ACCOUNT_LOGIN=1`은 `KINI_B_STORAGE=synthetic-sqlite`인 B 시연 화면에서 가구 ID 입력란을 숨긴다. 로그인 ID와 비밀번호를 검증한 뒤 계정에 연결된 가구가 하나일 때만 가구 세션을 발급한다. 가구가 없거나 여러 개면 세션 발급을 거부한다. 명시적인 `household_id`를 보내는 기존 API 요청도 지원한다.


**API-ENV-LG-RECIPE-01 · 레시피 출처 전환** — 상위 API-ENV-002, API-LG-KINI-01-07. 대상은 LG_KINI 추천·조리 운영 후보이며 관리 역할은 DB·배포 담당이다. `KINI_RECIPE_SOURCE`의 기본값과 `.env.example`은 `10000recipe`다. `public.recipes` 중 해당 출처의 `approved`·`published` 활성 릴리스만 조회한다. 기존 출처를 사용해야 하는 환경은 `KINI_RECIPE_SOURCE=mfds_recipe`를 명시한다. 승인된 활성 릴리스가 준비된 환경에서 운영 보호 파일에도 `KINI_RECIPE_SOURCE=10000recipe`를 명시하고 서비스를 재시작한다. 출처 전환은 기존 MFDS 릴리스나 과거 추천·조리 기록을 삭제하지 않는다. 출처당 활성 릴리스는 하나이며, 여러 배치의 레시피를 쓰려면 검증한 레시피를 같은 릴리스에 포함한다. 시연 때는 선택 사항인 `KINI_DEMO_RECIPE_IDS`에 검수한 `10000recipe:<ID>`를 쉼표로 구분해 추천 후보를 제한한다. 운영 전환 전에 후보의 `/health/ready`와 [시연 검수](69_시연_및_검수.md#kpi-demo-manre-01--만개의레시피-전환-검수)를 확인한다. 승인된 활성 데이터가 없으면 503이므로 출처 상태와 활성 연결을 점검한다.

`/health/ready`는 가구 세션 없이 공개 카탈로그에서 만개의레시피 활성 릴리스와 해당 릴리스에 연결된 레시피의 존재를 확인한다.

**API-ENV-003 · 2026-12-04 운영 후보 준비** — 상위: API-ENV-002. 404469e 소스의 별도 release와 보호 설정 후보를 준비했다. 기존 runtime.env·cooking-local-ai.env·recommendations.env의 effective 값을 보존하고 새 DB 계약·32자 이상 새 세션 키·서비스 계정용 음성 모델 경로·persistent speech를 후보에만 반영했다. 기존 OpenAI 원장을 유지하며 사용자가 승인한 누적 150회·총 $0.25를 후보 한도로 설정했다. 확인 당시 누적 112회·예약 비용 $0.1305870이었고 이 준비에서 유료 호출은 하지 않았다. 기존 운영 환경·drop-in·current·서비스 상태는 변경하지 않았다. 후보 검수·복구 경로와 실제 전환 전 확인 항목은 deploy/README.md의 KPI-DEPLOY-GUIDE-005를 따른다.


**API-ENV-004 · 2026-12-04 운영 설정 반영** — 상위: API-ENV-003, API-ENV-002. 사용자의 운영 전환 지시에 따라 준비한 보호 설정을 runtime.env에 반영하고 current를 lg-kini-20261204-404469e0b994 release로 전환했다. 90-lg-kini-release.conf에서 이전 EnvironmentFile 목록을 초기화하고 단일 runtime.env와 current/.venv·deploy/api 실행 경로를 적용했다. 실행 중인 프로세스의 환경을 대조해 새 프로젝트의 kini_app·verify-full TLS, lg_kini_v2·real·LangChain·persistent speech, 32자 이상 세션 키와 승인한 누적 150회·총 $0.25를 확인했다. 운영·기존 HTTPS 건강성 검수는 통과했지만 실제 계정 정보 확인 전이므로 앱 로그인·가구 접근·DB 쓰기·외부 AI 실호출·기기 검수는 미완료다. 비밀값은 출력하거나 Git에 추가하지 않았다. 복구 경로와 운영 상태는 deploy/README.md의 KPI-DEPLOY-GUIDE-006을 따른다.

**API-ENV-005 · 기존 검수 자격 증명의 보호 위치** — 상위: API-ENV-004, API-ENV-002. scripts/scenarios/prepare_step2_demo.py는 생성 당시의 비밀번호를 `/etc/kini-b/step2-demo.json`에 보호 저장한다. 2026-12-04 기존 파일의 계정 일치·비밀번호 존재·0600을 확인하고 원래 비밀번호를 서버 메모리에서만 사용해 분리 API 정상 로그인을 확인했다. 비밀번호 값은 Git 문서에 저장하지 않는다. 경로 확인을 위해 계정 생성 스크립트를 재실행하거나 파일을 덮어쓰지 않는다. 같은 이름이라도 다른 DB에 적용되는지는 정상 비밀번호 인증 결과로 확인하며, 이 기록은 DB 비밀번호와 앱 비밀번호를 동일하게 취급하지 않는다. 검수 범위와 현재 서비스 중지 상태는 deploy KPI-DEPLOY-GUIDE-009·008과 50번 KPI-REC-16을 따른다.

**API-ENV-006 · 승인된 호출 한도와 코드 검증 일치** — 상위: API-ENV-003, API-ENV-004. 사용자가 승인한 누적 150회·총 $0.25 설정과 달리 call_budget.reserve는 기존 코드에서 100회 이하만 유효한 설정으로 처리했다. 실제 호출 준비 중 이를 확인해 제한 모드의 설정 검증 상한을 150회로 맞췄다. 원장 초기화·대체·횟수 환불·비용 한도 변경은 하지 않는다. 150회 도달 시 차단, $0.25 초과 예약 차단, 151회 설정 거부를 합성 원장으로 검증한다. 운영 소스의 기존 100회 상한을 우회하기 위해 unlimited 모드를 사용하지 않는다.

## API-ENV-007 · 가구 계정 확인과 RLS 로그인 진단


상위: API-ENV-002, [계정 정의](../02_기술문서/56_테이블정의서.md), FR-001~FR-007. 대상은 새 LG_KINI이며 담당은 DB 관리자와 앱 연결 담당이다. 2026-12-04 관리자 읽기 조회로 기존 계정과 활성 상태, 앱 역할의 컬럼 권한 및 RLS 정책을 확인했다. 실제 계정의 비밀번호 로그인·운영 배포 성공을 검증한 기록은 아니다.

1. **기존 계정 확인:** 관리자는 LG_KINI 대시보드의 SQL Editor에서 아래 읽기 전용 조회를 실행한다. Table Editor의 전체 행이나 비밀번호 해시를 공유하지 않는다. 결과는 필요한 팀원에게만 전달하며 저장소에 실제 로그인 이름을 기록하지 않는다.

   ```sql
   BEGIN READ ONLY;
   SELECT login_name, active
   FROM kini_private.accounts
   ORDER BY login_name;
   ROLLBACK;
   ```

2. **앱 역할의 빈 결과 해석:** `kini_app`은 운영 기준상 RLS 우회 권한이 없어야 하므로 범위를 설정하지 않은 계정 목록이 비어도 계정 부재로 판단하지 않는다. 전체 목록 확인은 관리자 경로에서 수행한다. 목록을 보기 위해 RLS를 끄거나 앱 역할에 전체 계정 접근을 부여하지 않는다.
3. **로그인 경로:** 운영 `lg_kini_v2` API는 입력 이름을 공백 제거·소문자로 정리하고 계정 SELECT 전에 `set_lg_scope(login_name=...)`를 호출한다. 서명을 검증한 세션은 계정 SELECT 전에 `set_lg_scope(account_id=...)`를 호출한다. 이때 반대쪽 범위를 비우고 `set_config(..., true)`로 현재 트랜잭션에만 적용한다. commit/rollback 뒤에는 다음 조회 전에 범위를 재적용한다. 미리보기 `app.lg_kini`와 운영 `app.main`은 서로 다른 인증 어댑터이므로 각 경로를 검증한다.
4. **컬럼 권한:** 계정 SELECT는 필요한 컬럼을 명시한다. `SELECT *`는 `consents`, 생성·수정 일시 등 허용되지 않은 컬럼까지 요청하므로 RLS와 별개로 권한 오류가 난다. 배포 전 검사도 앱에 필요한 컬럼만 검사한다. 가구 로그인 이름·비밀번호, PostgreSQL `kini_app` 접속 비밀번호, Supabase 대시보드 로그인은 서로 다른 인증 정보다.
5. **실패 대응:** 관리자 확인에서도 계정이 없거나 비활성이면 계정 담당자에게 확인한다. 진단 과정에서 자동 생성·재활성화·비밀번호 초기화를 실행하지 않는다. 로그인 실패 응답은 계정 존재 여부를 노출하지 않는 동일한 401을 유지한다.

**KPI-ENV-006 · 재발 검사:** `tests/test_lg_kini_contract.py`는 범위 설정 순서·허용 컬럼·트랜잭션 재적용을 검사한다. `tests/test_lg_kini_account_rls_postgres.py`는 실제 PostgreSQL의 기존 구축/권한 SQL을 사용해 무범위 목록 차단, 이름별 조회, 가구 격리, 비활성·잘못된 비밀번호 거부, 세션 복원을 검사한다. 후자는 `KINI_ACCOUNT_RLS_TEST_ADMIN_URL`이 loopback의 전용 빈 DB `kini_account_rls_test`를 가리킬 때만 실행한다. 운영 DB를 테스트 대상으로 쓰지 않는다. 환경 변수가 없으면 건너뛰므로 skipped를 검증 완료로 세지 않는다.

2026-12-04 검증: 계약·배포 전 검사 40개와 임시 Docker PostgreSQL 17의 RLS 통합 검사 2개 통과. 테스트 DB에는 합성 계정만 만들고 종료 후 컨테이너를 제거했다. 실제 LG_KINI에는 읽기 조회만 수행했다. 수정은 다정님의 미병합 `fix/dajeong/lg-kini-production-followup-20261204`에 있는 인증 범위·컬럼 수정과 동일하게 맞췄으며, 실제 PostgreSQL 재발 검사를 추가했다. 이 절차는 PR #111 작성 당시의 검증 기록이다. 현재 운영·계정 검증 상태는 위 API-ENV-004~006과 배포 기록을 따른다.

**API-ENV-008 · 승인 예산의 실제 강제** — 상위: API-ENV-006, 50번 KPI-REC-19. 2026-12-04 기존 서버 runtime의 KINI_OPENAI_BUDGET_MODE=unlimited를 발견해 변경 전 보호 사본을 보존하고 limited로 수정했다. KINI_OPENAI_TEST_MAX_CALLS=150·KINI_OPENAI_TEST_MAX_USD=0.25와 기존 원장을 유지했다. 별도 real 검수에서도 같은 제한을 강제했다. 누적115회·예약 USD0.1367535이고 원장 초기화·교체는 하지 않았다. 공개 서비스는 중지 상태이며 설정 변경이 운영 재개를 뜻하지 않는다.

**2026-12-04 병합 리허설:** 재웅님의 계정 접근·운영 권한 변경과 다정님의 알레르기 검수 기록 및 회귀 검사를 함께 유지했다. 추천 엔진과 미리보기 API가 알레르기 미확인 사유를 공유하도록 맞춰, 문구가 바뀌어도 확인 안내가 일반 추천 없음으로 내려가지 않게 했다. 격리 PostgreSQL에서 계약·가구 간 접근 차단·운영 최소 권한 SQL·미리보기 통합 검사를 통과했다. 합성 계정만 사용했으며 운영 DB, 운영 역할, 배포 상태는 변경하지 않았다.

**API-ENV-009 · 운영 프로세스의 보호 설정 일치 확인** — 상위: API-ENV-008, API-ENV-004, deploy KPI-DEPLOY-GUIDE-013. 2026-12-04 current를 검토 소스 05ca48f release로 바꾸고 kini-b active를 확인했다. 새 venv의 잠금 의존성 63개와 pip check·읽기 전용 DB gate가 통과했다. 실행 프로세스의 DB 연결·계약·schema·seed0·세션 키·real·LangChain·limited 예산·같은 원장 값이 보호 runtime과 일치함을 값 출력 없이 확인했다. runtime·unit·drop-in 파일은 변경 전 해시 그대로다. HTTPS 정상 로그인·쿠키 복원과 대표 인증 조회가 통과했으며 Android/브라우저 폼 조작은 별도다. 실제 자격 증명·환경 값은 Git에 넣지 않는다.

2026-12-04 검증: 계약·배포 전 검사 40개와 임시 Docker PostgreSQL 17의 RLS 통합 검사 2개 통과. 테스트 DB에는 합성 계정만 만들고 종료 후 컨테이너를 제거했다. 실제 LG_KINI에는 읽기 조회만 수행했다. 수정은 다정님의 미병합 `fix/dajeong/lg-kini-production-followup-20261204`에 있는 인증 범위·컬럼 수정과 동일하게 맞췄으며, 실제 PostgreSQL 재발 검사를 추가했다. main 반영·운영 배포·기존 계정 비밀번호 검증은 별도 확인이 필요하다.


## API-ENV-EXT-001 · 운영 외식 분석 설정

상위: API-ENV-002, API-EXT-001~003(requirements 23). 외식 저장은 기존 lg_kini_v2 인증과 DB 역할을 사용한다. 분석은 기본 비활성이며 보호된 서버 설정의 `KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED=1`과 기존 real 모드·외부 호출 승인·모델·누적 예산이 모두 준비된 경우만 사용한다. 예시 파일은 0으로 둔다. OPENAI_MEAL_ANALYSIS_MODEL은 선택이며 미지정 시 OPENAI_RECOMMENDATION_MODEL을 사용한다. 기존 예산 모듈이 승인한 모델 가격만 허용하며 다른 모델로 자동 대체하지 않는다. 사진 전송은 사용자 analysis_consent 확인 후 수행한다. 검수 중 유료 API·운영 데이터 쓰기·서버 환경 변경은 실행하지 않았다.

B 실행기는 분석/사진 식별 JSON에만 기존 음성과 같은 2MiB 상한을 적용하고 공유 추론 동시 실행 제한을 사용한다. 나머지 JSON의 16KiB 상한과 서버의 전체 요청 제한을 유지한다. 연결·저장·프론트 요청 예시는 [API 계약](../02_기술문서/50_실제_DB_가족맞춤추천_연결_2026-12-01.md#api-ext-001--운영-외식-분석확인-저장-2026-12-04)을 따른다. 운영 활성화 전 대상 가구·검수 범위·보호된 계정 입력·모델/예산·사진 전송 동의를 확인한다.

**API-ENV-LG-EXT-01 · 운영 외식 카탈로그** — 상위는 API-LG-KINI-02-02다. 앱 버전의 외식 영양 저장은 `lg_kini_v2`와 TBL-LGK-EXT-01 스키마를 사용한다. 사진 메뉴명과 1인분 양 추정은 기존 `KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED=1`, real 모드, 외부 호출 승인과 모델별 호출 예산이 갖춰져야 동작한다. 설정이나 예산이 없을 때는 메뉴명과 g·mL 양을 직접 입력해 저장할 수 있다. 후보 조회와 영양 환산은 공개 카탈로그와 저장한 양을 사용한다.

**API-ENV-LG-EXT-01-LOCAL · 로컬 외식 사진과 1인분 추정** — 상위는 API-ENV-LG-EXT-01이다. 로컬 LG_KINI 실행기에서 추천을 `rules-only`로 유지하면서 외식 카탈로그의 사진 식별과 1인분 추정만 쓰려면 `KINI_LOCAL_MEAL_CATALOG_AI=1`, `KINI_EXTERNAL_MEAL_ANALYSIS_ENABLED=1`, `KINI_B_EXTERNAL_APPROVED=1`, 서버 전용 키와 `OPENAI_MEAL_ANALYSIS_MODEL`을 지정한다. 기본값은 비활성이다. 운영 배포에는 로컬 옵션을 넣지 않는다. `KINI_OPENAI_BUDGET_MODE=limited`와 재시작 후에도 유지되는 절대 경로의 예산 파일을 사용한다. 이 PC의 5005 실행기는 누적 100회와 앱의 예상 비용 1달러 중 먼저 도달하는 한도를 적용한다. 사진 식별과 분량 추정은 각각 한 번씩 집계한다. 사진 인식 버튼을 눌러 메뉴 이름을 확인한 뒤 영양 기준이 일치하면 1인분 추정치를 확인한다. 한도에 도달하면 사진 식별은 HTTP 429로 안내하며 메뉴 이름과 인분은 직접 입력할 수 있다. 분량 추정이 없으면 영양값은 기록하지 않는다. 로컬 설정을 끄려면 `KINI_LOCAL_MEAL_CATALOG_AI=0`으로 실행기를 다시 시작한다.

## API-ENV-VOICE-001 · 추천 대화 저장의 명시적 활성화

상위: 96번 API-VOICE-04·DEC-VOICE-03. 공통 .env.example에 `KINI_VOICE_TEXT_STORAGE=0`, `KINI_VOICE_RETENTION_READY=0`을 추가했다. LG_KINI 계약에서 두 값이 모두1일 때만 대화 저장 API·화면 시작 버튼을 활성화한다. 일반 앱/구형 계약은 활성화하지 않는다. runtime.env·DB 접속·세션 키·운영 플래그는 이번 구현에서 변경하지 않았다.

준비: 검토한 대화 DB migration·제한 역할/RLS·기존 기능 회귀, 정리 작업 담당/주기·예약/실패 감시·백업 삭제 기준을 별도로 확정한다. 두 번째 플래그는 운영자가 실제 정리 준비를 확인했다는 배포 조건이며, 코드가 스케줄러 존재를 자동 검증한다는 뜻이 아니다. 준비 전 둘 다0을 유지한다. 실제 설정은 기존 보호 파일에만 두며 값 출력·Git 추가 금지.

정리는 별도 승인된 스케줄러 신원으로 가구 UUID마다 `python scripts/ops/purge_recommendation_conversations.py --account-id <가구_UUID>`를 실행하면 dry-run이다. --apply 때만 물리 삭제한다. 스케줄러 역할 연결은 관리 담당자의 별도 작업이며 앱 프로세스에서 관리자·BYPASSRLS로 우회하지 않는다.


## API-ENV-VOICE-002 · 자동 삭제의 분리 설정안(2026-12-07, 운영 미설치)

상위: API-ENV-VOICE-001, 96번 DEC-VOICE-04·NFR-VOICE-RET-01. 앱의 runtime.env를 정리 프로세스에 통째로 재사용하지 않는다. **제안 경로** `/etc/kini-b/voice-retention.env`는 root 소유, 정리용 OS 그룹만 읽을 수 있는 0640, 부모 디렉터리는 필요한 경로 탐색 권한만 준비한다. 앱 비밀번호·세션 키·OpenAI 키·사용 원장 설정은 복제하지 않는다. 기존 보호 파일의 내용을 출력·명령 인자·Git에 넣지 않는다.

필요한 비밀 아닌 설정은 `KINI_DB_CONTRACT=lg_kini_v2`, `KINI_DB_BACKEND=postgres`, `KINI_DB_SCHEMA=kini_private`, `KINI_SEED_DEMO=0`, `KINI_DB_CONNECT_TIMEOUT=5`다. `KINI_DATABASE_URL`에는 LG_KINI 프로젝트의 정리 전용 제한 LOGIN·기존 PostgreSQL 엔드포인트·verify-full TLS·읽을 수 있는 CA 경로를 담되 실제 값은 보호 파일에만 둔다. generic DATABASE_URL로 우회하지 않는다. 현재 DB 어댑터의 SQL statement_timeout은 15000ms이며 wrapper의 자식 프로세스 상한은 가구당 60초다. PGOPTIONS로 기존 어댑터의 명시 options를 덮어쓸 수 있다고 가정하지 않는다.

가구 목록 `/etc/kini-b/voice-retention.accounts`도 root 소유 0640의 별도 보호 파일로 제안한다. 정리 OS 계정은 환경/목록을 읽기만 하고 수정하지 않는다. 실행 코드·venv는 root가 관리하는 `/opt/kini-voice-retention/current`의 검토한 전용 release를 제안하며 실제 생성되지 않았다. 앱 current의 교체·롤백과 분리해 이미 저장된 대화 정리가 사라지지 않게 한다. 검토 코드와 기존 정리 스크립트, 최소 의존성을 해당 release에 함께 공급해야 한다. 기존 앱 배포·운영 진입점 `app.b_runtime:create_app()`는 변경하지 않는다.

두 저장 플래그 `KINI_VOICE_TEXT_STORAGE`, `KINI_VOICE_RETENTION_READY`는 DB 적용 완료, 가구 목록 완전성, 실제 예약·실패 감시와 백업/로그 기준이 준비되기 전 비활성을 유지한다. 초기 패치 준비 시점에는 운영 값이 미확인이었으며 후속 관측은 아래 항목을 따른다. 정리 도구는 저장 플래그와 독립적으로 기존 만료 데이터를 정리할 수 있어야 한다. 기존 앱·예산·CA 파일의 권한을 넓혀 준비를 해결하지 않는다.

**API-ENV-VOICE-003 · 후속 읽기 확인 통합(2026-12-07)** — 상위 API-ENV-VOICE-002, deploy KPI-DEPLOY-GUIDE-024. 사용자 승인으로 중복 기록을 통합했다. 인계된 승인 SSH 결과에서 정리 OS 계정·전용 환경·가구 목록·release는 없었다. 두 저장 플래그는 runtime 파일과 MainPID 환경 모두 absent였으며 값을 추가·변경하지 않았다. MainPID 확인을 모든 worker 내부 설정 검증으로 확대하지 않는다. `/etc/kini-b` root:root 0755, runtime.env root:root 0600을 관측했으며 보호 본문·DSN을 출력·복제하지 않았다. 기존 앱 신원으로 명시적 READ ONLY 트랜잭션에서 DB 메타데이터만 조회했고, 해당 앱 연결의 verify-full·CA 접근·libpq 클라이언트 TLS 사용을 확인했다. 풀러 뒤 pg_stat_ssl 값으로 클라이언트 구간 TLS를 판정하지 않으며 연결 options만으로 READ ONLY를 가정하지 않는다. 트랜잭션 안에서 명시·확인한다. 대화 3테이블·정리 역할이 없어 전용 LOGIN·멤버십·GRANT·FORCE RLS·전용 TLS 인수 및 최초 운영 dry-run은 미완료다. 담당자·실패 감시·로그/백업 기준은 deploy DEC-DEPLOY-VOICE-002의 답변 대기 상태를 유지한다. 파일 생성·권한 부여·저장 활성화는 하지 않았다. 이 통합은 인계된 관측 기준이며 운영 재접속 기록이 아니다.


## API-ENV-VOICE-004 · 자동 삭제 예약 합의 확정(2026-12-07)

상위: API-ENV-VOICE-003, 96번 DEC-VOICE-05。 근거: 사용자가 이 대화에서 재웅님과 합의했다고 확인한 실행 정책.

매일 한국 표준시 KST(UTC+9) 새벽 3시에 1회 실행한다. 설정은 `OnCalendar=*-*-* 03:00:00 Asia/Seoul`, `Persistent=false`다. 실행을 놓쳐도 서버 복구 직후 보충하지 않는다. 다음 정규 실행 때 각 가구 트랜잭션의 현재 시각을 기준으로 `expires_at <= CURRENT_TIMESTAMP`인 누적 만료 발화를 함께 정리한다. 놓친 날짜별로 별도 실행하지 않는다. 기존 30일(720시간) 만료·조회 차단과 확정 추천·재고·식사 등 업무 기록 보존 정책은 유지한다. 장애 시 물리 삭제는 다음 실행까지 늦어질 수 있다.

이 결정은 앞선 03:00 KST·catch-up 승인 대기 및 `Persistent=true` 제안을 대체한다. 기존 true/false 격리 검증과 실패 이력은 당시 결과로 보존한다. 운영 DB 적용, 전용 신원·권한 인수, 가구 목록·감시 준비, 운영 설치·예약 가동·저장 활성화 완료를 뜻하지 않는다.

**사람이 결정해야 할 것:** 예약 시각·시간대·즉시 보충 여부는 추가 결정 불필요. [먼저 결정] DB·권한 인수, 가구 목록 갱신·실패/누락 감시 담당과 확인 기한. 실행 host, 처리량·자원 상한, 로그·백업 보관 기준은 기존 미확정 사항으로 남긴다.


## API-ENV-PRE-SUB-01 · 조리 전 대체 검색

상위 API-PRE-SUB-01, NFR-PRE-SUB-01. 기존 `OPENAI_RECOMMENDATION_MODEL`·OpenAI 예산·`OLLAMA_MODEL`·`TAVILY_API_KEY`·`KINI_TAVILY_BUDGET_FILE`·Tavily 호출/금액 상한을 재사용한다. 새 API 키·별도 무제한 예산을 만들지 않는다. DB/검증 캐시로 해결되면 외부 모델 설정 없이도 조회할 수 있다. 캐시 파일에는 기존 보호 권한을 유지한다. 후속 실제 호출·출력/지연·후보 상태는 69번 KPI-PREP-FINAL을 따른다. 코드 변경 자체는 설정 파일/비밀값/운영 예산을 수정하지 않는다. 별도 사용자 승인 실측 원장은 아래 ENV-PREP-01~02처럼 구분한다.


**ENV-PREP-01 · 재검증 경계(2026-12-08)** — 상위 API-PREP-01, NFR-PREP-01. 기존 OpenAI/Tavily/루프백 검사/보호 캐시 설정을 재사용한다. 제안 1536·근거 3072 토큰 예약은 기존 호출 원장에 먼저 반영한다. 한도 초과는 재시도/새 원장 자동 생성/안전 검증 우회로 해결하지 않는다. 사용자가 이번 실측에 추가 승인한 최대 30회·예약 USD0.10은 격리된 실측 원장에만 적용했고 운영 환경과 기존 원장을 수정하지 않았다. 예산은 실제 청구액이 아닌 보수적 예약액이다. 활성 식품 release/권리 확인이 실패하면 식품 확인을 보류한다.


**ENV-PREP-02 · 최종 일괄 실측 승인** — 상위 ENV-PREP-01. 사용자가 추가 승인한 최종 20회·예약 USD0.05는 이전 30회·USD0.10 실측과 별도의 격리 원장으로 제한한다. 동일 승인이 별도 대화에서 재전달된 것은 중복 예산으로 추가하지 않는다. 기존 150회/이전 추가 30회 원장과 운영 환경은 유지한다. 최종 원장은 신규 실제 HTTP 시도만 예약하고, 로컬 차단/공개 DB 조회/이전 실측 제안 재사용은 새 OpenAI 호출로 세지 않는다. 69번 최종 결과에서 실제 소비량·완료 범위를 확인한다.

### ENV-PREP-REVIEW-01 · 외부 공개 레시피 검토 (2026-12-08)

상위 API-PREP-RAW-02, TBL-PREP-RAW-01. `python scripts/catalog/review_pre_cooking_recipe.py --help`로 실행 옵션을 확인한다. fetch 모드는 허용 출처의 공개 Recipe JSON-LD 영수증만 만들고 선택/승인하지 않는다. 기본 입력 검증은 파일 등록 없이 수행한다. 등록에는 `--publish --human-reviewed --reviewer-code`와 실제 전체 재료/분량/조리법 확인이 필요하다. 가족 원본·사용자 원문·비밀 키를 파일에 넣지 않는다. 허용 도메인·타임아웃·1MB 상한·redirect 거부·공개 캐시를 적용한다. 새 환경변수나 API 예산을 자동 발급하지 않는다. 운영 등록은 실제 검토 담당자가 사실을 확인한 자료에만 수행한다.

## API-ENV-009 · 추천 호출 누적 한도 확대(2026-12-08)

상위: API-ENV-006, API-ENV-008, 사용자의 2026-12-08 추천 오류 확인·한도 확대 지시. 실행·검증·기록: Codex. 운영 원장을 읽기 전용으로 확인한 결과 누적 150회·예약 USD0.1908944로 기존 150회 한도에 도달했다. 이는 날짜별 초기화 한도가 아니라 기존 원장 전체의 누적 제한이다. 공급자 결제 한도 초과로 단정하지 않는다.

`call_budget.reserve`의 제한 모드 설정 검증 상한과 실제 `/etc/kini-b/runtime.env`의 `KINI_OPENAI_TEST_MAX_CALLS`를 300으로 높였다. `KINI_OPENAI_BUDGET_MODE=limited`, `KINI_OPENAI_TEST_MAX_USD=0.25`, 원장 경로·기존 사용 이력·키·세션·DB 설정은 유지했다. 비용 한도에 먼저 도달하면 300회 이전에도 차단된다. 무제한 모드·원장 초기화·사용 이력 환불은 적용하지 않았다.

로컬 합성 예산 검사 12개 통과. 실제 원장 복사본으로 151번째 예약 가능을 검증했고 운영 반영 전후 원장은 동일했다. 이후 개인정보·업무 데이터 없는 합성 후보 1개로 실제 OpenAI 설명 호출 1회가 성공했다(입력255/출력75 tokens). 검증 후 원장은 151회·예약 USD0.1914342다. 전체 사용자 추천·조리·재고 저장 흐름의 재검수와 구분한다. 운영 준비·복구·미검증 범위는 [배포 기준 문서](../04_작업기록/112_배포_운영_이력.md#kpi-deploy-budget-001--추천-호출-한도-확대2026-12-08)를 따른다. 비용 한도 추가 확대는 이번 작업에 포함하지 않으며 필요 시 사람이 결정한다.


### 2026-12-09 운영 추천 재검증 예산 승인

- ID: NFR-COST-20261209 / 상위: AI-CATALOG-03~05
- 사용자 승인으로 `KINI_OPENAI_TEST_MAX_USD=0.32` 반영·서비스 재시작·실효값 확인. limited 모드와 최대 300회는 유지한다. 기존 사용 장부는 초기화하지 않았다(변경 시점 176회, 예약액 $0.2465217).
- 24조건은 가족 4조합 × 15/30/60분 × 구매 금지/허용이며 요청마다 잔여 예산을 확인한다. 이 문서는 증액 승인·설정 확인 기록이며 24조건 통과 기록은 검수 문서에 별도로 남긴다.
- 운영 준비·복구 기준은 [배포 안내](../../deploy/README.md)를 따른다. 사람이 추가로 결정할 사항 없음.


## API-ENV-UNLIMITED-20261209 · 개발 중 OpenAI 호출 한도 해제

상위: API-ENV-009, NFR-COST-20261209, 사용자의 2026-12-09 개발 기간 무제한 지시. 담당 전다정. 운영 `/etc/kini-b/runtime.env`에서 `KINI_OPENAI_BUDGET_MODE`만 limited→unlimited로 변경하고 서비스를 재시작해 실효값을 확인했다. 현재 운영 모드는 unlimited이며 앱의 OpenAI 누적 비용·호출 횟수 상한을 모두 적용하지 않는다. 공급자 계정의 결제·사용량 정책은 별도다.

`KINI_OPENAI_TEST_MAX_USD=0.32`, `KINI_OPENAI_TEST_MAX_CALLS=300` 값은 limited로 되돌릴 때 쓰도록 남겨 둔 비활성 설정이다. 현재 제한으로 안내하지 않는다. 제한 모드로 복원할 때 원장이 이미 해당 값을 넘었으면 호출이 차단되며 이력을 초기화하지 않는다. 과거 limited/$0.32 기록은 당시 검증 이력이다.

기존 장부는208회·예약USD0.3170530으로 변경 전후 동일했다. 모델·키·DB·세션·요청 기한·개인정보 검사·동시 처리 제한·다른 설정은 유지했다. 변경 전 환경 파일은 root 전용 `/var/backups/kini-b/budget-unlimited-20261209T072147Z/runtime.env.before`에 보존했다. 환경 파일·키는 Git에 포함하지 않는다.

검증: 기존 예산 자동 검사12개 통과. 운영 원장을 격리 복사한 뒤 합성208회 이상의 값(1000회/USD10)을 넣고 unlimited에서1001번째 예약이 성공하며 limited 복원 시 차단됨을 확인했다. 실제 운영 장부는 변경하지 않았고 검증의 유료 공급자 호출은0회다. 재시작 후 ready200, PC HTTPS live200·real/PostgreSQL을 확인했다. 앱 코드는 이미 무제한 모드를 지원하므로 코드 변경·릴리스 교체는 없으며 운영 소스f51665b를 유지한다.

사람이 추가로 결정할 사항 없음. 무제한 전환은 이번 사용자 지시로 승인됐다. 다시 제한할 값과 시점은 추후 사용자 지시를 따른다.

**ENV-ADAPT-20261209-01 · AI 수정 레시피 경계** — 상위 API-PRE-SUB-06~08, NFR-PREP-01. 작업 시작은 12월 8일, 최종 로컬 검증 정리는 12월 9일이다. 신규 키/예산/모델/운영 환경은 만들거나 변경하지 않는다. `adapt`와 AI 작성이 가능한 preview는 기존 단일 추론 admission gate·프로세스 deadline을 공유한다. 공개 DB 근거가 있으면 후보 제안/검색 모델 호출 없이 조정만 수행하고, 같은 조건의 성공한 조정안은 짧은 캐시로 재사용한다. 신규 프롬프트는 기존 LangChainRanker._invoke의 3072 출력 토큰 예약·15초 provider timeout·재시도 0·tracing off·호출 원장을 사용한다. 운영 적용/실기 재검증 날짜는 이번 로컬 정리 날짜로 갱신하지 않는다. 실측 호출/데이터 부족은69번 KPI-ADAPT-20261208을 따른다.


**ENV-ADAPT-20261209-02 · 공개 검사 캐시/격리 재현** — 상위 API-ADAPT-INSPECT-01, TBL-PRE-SUB-03. 선택 환경 변수 `KINI_PUBLIC_EVIDENCE_CACHE_FILE`은 공개 출처/개인정보 승인 캐시만 분리한다. 미설정 시 기존 KINI_TAVILY_BUDGET_FILE을 사용한다. OpenAI/Tavily 호출 예산 원장을 대체하거나 초기화하지 않는다. 검사 캐시는 쓰기 권한이 필요하며 실제 가족 payload를 저장하지 않는다. 격리 검증은 `scripts/scenarios/serve_adaptation_rehearsal.py`와 `scripts/scenarios/verify_adaptation_rehearsal.py`를 사용한다. 전자는 명시적 `KINI_ADAPTATION_TEST_ADMIN_URL`의 loopback/비5432포트/전용DB명/임시data_directory를 확인하며 기설정 데이터 삭제를 거부한다. 운영 접속 문자열을 사용하지 않는다. 실제 kini_app RLS/컬럼 권한을 적용하며 fake 가구/계량 재고만 넣는다. 기존 승인 원장/호출 상한을 그대로 전달한다. `--replay-model-result`는 전체 공개 입력과 SHA가 같은 과거 실제 모델 출력을 수정 없이 재현하는 별도 모드이며 live 성공으로 기록하지 않는다. 책임: 전다정 검토 대상; 확인일2026-12-09. 운영 배포/기기 음성은 미검증이다.


**ENV-ADAPT-20261209-03 · 새 호출 검수 옵션** — 상위 ENV-ADAPT-20261209-02, KPI-ADAPT-LIVE-01~04. 과거 출력 없는 연속 검수에는 verify 스크립트의 `--require-live-model`을 사용한다. 새 별도DB/빈조정안캐시/serve의 `--max-calls 1`로 시작하고 `--replay-model-result`를 지정하지 않는다. 검증기가 모델모드·호출수·재현수를 전후에 검사하며 기존 유료 원장의 증가1회도 별도로 확인한다. 이전DB의 세션을 삭제하여0건으로 위장하지 않는다. 새 임시 source 묶음에는 app/와 modules/의 로컬 도메인 의존성, 실제 greenfield migrations와 serve 스크립트를 포함하고 .env/키를 복제하지 않는다. 성공 후 해당 임시 앱/PG/터널만 종료하고 증거를 보존한다. 확인일2026-12-09이며 운영 적용일이 아니다.


**ENV-ADAPT-20261209-04 · 다중 사례/합성 음성 검수** — 상위 FR-029-SUB-15~16, API-ADAPT-ROLE-01, API-ADAPT-SPEECH-01. serve 검증기에 --source-external-id/--source-ingredient-id/--target-ingredient-id/--food-choices를 추가해 공개 원본과 원하는 후보를 설정한다. 운영 API/공용 원본을 쓰기 변경하는 옵션이 아니다. verify는 state의 source/target으로 후보·프로필·재고를 검사한다. --verify-local-speech는 새 변경 단계1개를 실제 로컬TTS→STT에 통과시키는 합성 음성 검사이며 물리마이크/재생 성공이 아니다. 기존 LOCAL_STT_MODEL_DIR/LOCAL_TTS_MODEL_DIR의 사전 배치 모델을 읽기 사용하고 런타임 다운로드/모델 예산 확대는 하지 않는다. 합성 WAV만 로컬검증 첨부에 보존한다. 단계형 요청의 기존16회×40초 상한에 맞춰 브라우저 검수의 총 대기만 조정했으며 HTTP/provider timeout은 늘리지 않았다. 2026-12-09 격리 확인, 운영 적용은 미확인이다.


**ENV-ADAPT-PRODUCT-20261209-01 · 공개 제품 조사/PC 장치 검수** — 상위 API-ADAPT-PRODUCT-20261209-01, SCR-ADAPT-PRODUCT-20261209-01. 제품 원본은 공식 페이지의 공개 추출문과 URL/조회일/SHA로 보존한다. direct HTTP403이 난 Hikari는 공개 웹 읽기 결과를 보존했으며 원본HTML 해시라고 주장하지 않는다. 원재료 공개 범위/지역/용량별 참조이며 국내 제품/다른 SKU와 자동 동일시하지 않는다. 제조시설 혼입정보가 없다는 것은 혼입 부재의 증거가 아니다. 실제 포장과 제품 일치 확인은 필요하다. 음성 장치 검수는 Windows 실제 Chrome158, loopback 시험 페이지와 이미 생성한 공개 조리안내 WAV, 실제 OS출력으로 진행했다. --mute-audio를 제거하고 가상 미디어 플래그를 쓰지 않았다. 마이크 접근은 NotFoundError였고 음성 입력/휴대폰/냉장고 실기로 대체 성공을 기록하지 않는다. 원본 가정음성 수집/외부 전송/운영 환경 변경은 없으며 시험 Chrome과 임시 HTTP서버는 종료했다.


**ENV-ADAPT-PRODUCT-LIVE-20261209-01 · 제품 포함 연속 검수 옵션** — 상위 KPI-ADAPT-PRODUCT-01~05, API-ADAPT-PRODUCT-20261209-01. serve의 --product-test-allergy는 격리 합성 가족에만 제품 성분 충돌을 추가·복원하는 시험 옵션이다. verify의 --require-product-reference <code>는 해당 제품이 최종 전체 재료와 영양 스냅샷에 존재하고 식사 저장 후에도 유지되는지 강제한다. --require-live-model과 함께 사용해 새 호출1/재현0을 확인한다. 기존 원장/프로세스 단일 호출 상한/타임아웃을 유지하고, 이전 성공 DB를 지우지 않고 새 전용클러스터로 검수한다. 운영 API/사용자 프로필을 완화하는 기능이 아니다.

**ENV-ADAPT-CS-20261209-01 · DB를 보완하지 않는 제품 연결 검수** — 상위 ENV-ADAPT-PRODUCT-LIVE-20261209-01, API-ADAPT-PRODUCT-20261209-01. 사용자 요청에 따라 `--verification-form-bindings`의 기존 식자재ID/표시명/검토된 제품코드/사유 목록을 격리 서버의 메모리 조회에만 적용한다. 새 식자재 행을 만들거나 기존 공용 영양을 갱신하지 않는다. 기존 ID는 재고/FK 식별용이며 일반 된장과 CS492의 영양 동등성을 뜻하지 않는다. 실제 제품 선택 후에만 제조사 참조를 사용하며 제품명·출처·기준량·성분·영양은 해당 조리/식사 스냅샷에 보존한다. 실행 전 loopback/전용DB명/비운영포트/임시 data_directory를 확인한다. 실행 후 원본 snapshot의 공용1889행 여섯 열 해시와 공개 원본 레시피를 대조한다. 운영 DB에 이 옵션을 적용하지 않는다.

**ENV-ADAPT-CS-20261209-02 · 전송 장애와 검수 범위 기록** — 상위 ENV-ADAPT-CS-20261209-01, KPI-ADAPT-CS-20261209-02. SSH 정적자원 전송에 한해 검수기 navigation120초/초기 화면60초/진단 조회60초로 기다린다. 서비스 프론트 API40초·모델15초·privacy·예산은 유지한다. 브라우저 후속 전송 실패 시 같은 서버·계획 토큰·세션의 실제 API로 이어간 결과를 별도 원문으로 남긴다. 계획/모델출력 재생성·DB 직접 업무쓰기·성공응답 대체를 하지 않는다. 브라우저에서 확인하지 못한 시작 버튼 동작을 성공으로 기록하지 않는다.

**ENV-ADAPT-CS-BROWSER-20261209-01 · 터널을 거치지 않는 전체 브라우저 검수** — 상위 ENV-ADAPT-CS-20261209-01~02, API-ADAPT-PRODUCT-20261209-02. 대상은 전용 임시PG/합성가족/공개snapshot이며 Codex가 실행·정리하고 데이터 담당이 영구연결 여부를 관리한다. 2026-12-09 Windows→Tailscale→SSH 경로에서 TCP연결 뒤 SSH banner 시간초과도 관찰했다. 레시피 API만의 지연으로 단정하지 않는다. 브라우저를 임시앱과 같은 서버에서 실행해 화면·API를 모두 loopback으로 연결하고 SSH는 실행지시·증거회수에만 사용한다. 원격 제어가 끊겨도 검수 자식프로세스가 독립적으로 끝나도록 로그/PID를 먼저 보존한다. 서비스 timeout을 늘리거나 API결과를 대신 저장하는 복구로 브라우저 성공을 만들지 않는다.

**ENV-ADAPT-CS-BROWSER-20261209-02 · 준비/성공/실패 기준과 승인 예산** — 상위 ENV-ADAPT-CS-BROWSER-20261209-01. 새 임시경로에만 Playwright/Chromium Headless Shell/필요 공유라이브러리·한글폰트를 준비하고 OS패키지 설치/운영서비스 변경은 하지 않는다. `PYTHONPATH`, `PLAYWRIGHT_BROWSERS_PATH`, `LD_LIBRARY_PATH`, `FONTCONFIG_FILE`은 해당 검수프로세스에만 지정한다. 브라우저 smoke와 loopback 정적파일/상태/DB응답을 유료호출 전에 검사한다. `scripts/scenarios/verify_adaptation_rehearsal.py --base-url http://127.0.0.1:<test-port> --out <test-output> --require-live-model --browser-through-meal --require-product-reference clearspring-brown-rice-miso-soup-4x15g`로 시작·review·eat 최초쓰기 모두 UI클릭에서 발생함을 요구한다. API중복검사는 UI로 저장한 동일 요청만 재전송한다. 화면/요청별 시간·상태/실제DB/모델호출·재현횟수가 모두 근거다. 실패 시 로그·화면을 보존하고 유료실행을 자동 재시작하지 않는다. 사용자의 이번 한도증액 요청에 따라 기존원장 누적값15회/USD0.0333753은 유지하고 검수프로세스 상한만20→25회/USD0.05→0.07로 제한했다. 목적은 Clearspring 전체브라우저검수이며 추가상한5회/USD0.02, 실행별모델상한1이다. 운영예산/설정은 변경하지 않는다.


### ENV-REC-CONTEXT-20261209 — 대화 해석 제공자와 전달 동의
상위 AI-REC-CONTEXT-20261209. 기본 `KINI_RECOMMENDATION_DIALOGUE_PROVIDER=local`은 로컬 처리다. `openai`는 대화 텍스트 전달 범위에 대한 승인 후 설정하고, 각 요청의 명시적 동의를 요구한다. 설정만으로 원문을 자동 전달하지 않는다. `KINI_RECOMMENDATION_DIALOGUE_MODEL` 기본값은gpt-6.2-sol이며 기본 추천의 `OPENAI_RECOMMENDATION_MODEL=gpt-6-luna`와 분리한다. 모델 가격/low reasoning 계약은 공식 문서를 확인했고 기존 예산 원장을 그대로 사용한다. provider/model을 숨겨서 바꾸거나 미승인 외부 fallback을 사용하지 않는다. DB URL/키/권한/텍스트 저장·보관 플래그는 변경하지 않는다. 현재 운영 활성화·실기 검수는[확인 필요]이며 승인 회신 대기다. 실제 적용은 deploy 기준 안내의 백업/후보/회귀/전환/롤백 절차로 한다.


**DEC-REC-CONTEXT-APPROVED-20261209** — 상위 AI-REC-CONTEXT-20261209. 사용자가 OpenAI 맥락 해석과 운영 배포를 승인했다. 원본 음성·DB 가족 프로필은 전송하지 않고, 현재 발화/최근 대화 텍스트는 화면에서 전달 동의를 받은 경우에만 처리한다. 기존 승인 대기 기록은 당시 상태로 보존하며 운영 검증 결과는 후속 기록으로 남긴다. 새로운 사람 결정은 없다.


**ENV-REC-CONTEXT-ACTIVE-20261209** — 상위 ENV-REC-CONTEXT-20261209, DEC-REC-CONTEXT-APPROVED-20261209. 확인 2026-12-09, 담당 전다정. 사용자 승인 후 운영 provider=openai를 `/etc/systemd/system/kini-b.service.d/95-recommendation-dialogue-openai.conf`의 Environment로 활성화했다. runtime.env와 기존 보호 설정은 유지했다. 현재 해석 gpt-6.2-sol/low, 추천 gpt-6-luna, 예산 unlimited/누적 원장 유지, 음성 텍스트 저장·보관 비활성 실효값 확인. 원본 음성·DB 가족 프로필은 맥락 해석 payload에 첨부하지 않으며 현재/최근 대화 텍스트는 화면 동의와 요청의 bool true가 모두 있어야 전달한다. 새로고침은 재동의를 요구한다. 실행·성공 확인·실패 대응은 [배포 기준](../../deploy/README.md), 검증 범위는 [69번](69_시연_및_검수.md)을 따른다. 이후 460e932 경계 수정 배포에서 설정을 재변경하지 않았다.


**AI-REC-CONTEXT-LATENCY-20261209** — 상위 AI-REC-CONTEXT-20261209, KPI-QA-REC-CONTEXT-LIVE-FINAL-20261209. 담당 전다정, 확인2026-12-09. 이전 운영 해석 왕복9~12초를 개선하기 위해 같은 gpt-6.2-sol/low·원문맥/스키마를 유지하고 해석 호출에만 Ultrafast를 지정한다. 기본 추천의 model/tier는 바꾸지 않는다. 공식 [Ultrafast](https://developers.openai.com/api/docs/guides/ultrafast-mode)·[요금](https://developers.openai.com/api/docs/pricing)을 확인했다. 현재Sol단가는Standard의3배이며2027-03-01미국태평양시부터6배다. 기존누적원장을유지하면서해당tier요금으로호출전에예약한다. 사용자승인unlimited모드를유지한다.
실제모델합성16맥락사례(그중1개로컬미지원절차단)는모두기대값통과,고속실호출15건응답의tier=ultrafast확인. 기존표현·상대시간·질문·보류뒤응·취소·재료지시어·오타·보류후적용·의료목표추론금지를포함했다. 교차순서4쌍에서동일입력default/ultrafast기대값유지. 모듈준비포함수치와실호출범위를구분하며장기정확도보장으로사용하지않는다.
같은서버실제DB/인증내부엔드포인트상대5분감소4건에서default5.113/5.140초,ultrafast3.077/2.709초. DB연결약0.56초·인증0.28초·추천조회0.19초,모델호출default3.370/4.113초·ultrafast2.038/1.675초였다. 외부HTTPS/프로세스생성은이측정에포함하지않는다. 기존공개dispatcher는매턴spawn/앱·SDK준비를반복하므로추천조건해석전용프로세스를시작시에준비하고재사용한다. 대화/응답/인증은캐시하지않고매요청DB연결·토큰버전·가구RLS·bool동의를재검사한다. 요청별컨텍스트/쿠키는유지하지않고처리뒤참조를비운다. 인입크기16KB·공유추론잠금·최대20초벽시계제한·초과시프로세스종료/다음요청재기동·SDK15초/재시도0/store=false/추적off를유지한다. 시작준비는라이브러리/앱만준비하고유료호출·사용자대화·프로필을사용하지않는다. 기존보관작업/원본음성로컬처리는유지한다. 운영반영과최종왕복속도는후속검증기록을따른다. 신규사람결정없음.


**ENV-MEAL-CONNECT-20261209** — 상위 105번 ENV-MEAL-CONNECT-01. 알림 기본 off: KINI_MEAL_REMINDERS_ENABLED=1만 명시 활성화한다. 합의 기본값 KINI_REMINDER_DRAFT_POLICY=hold, KINI_REMINDER_AFTER_HOURS=hide, KINI_REMINDER_PRESENTATION=individual; 잘못된 값은 off다. 기간 보고서 기본 off: KINI_PERIOD_REPORTS_ENABLED=1은 읽기 전용 수동 조회만 노출한다. 앱 원문 저장·음성 보관 플래그와 무관하며 선제 음성을 활성화하지 않는다. 운영 적용 확인 날짜가 아니다. DB 정책 후보/allowlist/dry-run/예약·복구는 [105번](105_식사알림_보고서_연결_검수.md), 서버 설치 기준은 [deploy](../../deploy/README.md)를 따른다.

## ENV-MEAL-PROD-1210 · 식사 서비스 활성 설정

상위 API-MEAL-CONNECT-03~06, API-MEAL-RECALC-01. 관리 역할: 통합/배포 전다정, DB 김재웅. 확인일 2026-12-10, 실제 B 서버 프로세스·운영 HTTPS·예약 실행 범위. main `7461e74`의 운영 설정은 root 전용 `/etc/kini-b/meal-services.env`와 `96-meal-services.conf`로 분리한다. 기존 runtime.env·DB 자격 증명·AI 모델/예산은 유지한다. `KINI_MEAL_REMINDERS_ENABLED=1`, `KINI_PERIOD_REPORTS_ENABLED=1`, `KINI_REMINDER_DRAFT_POLICY=hold`, `KINI_REMINDER_PRESENTATION=individual`, `KINI_REMINDER_AFTER_HOURS=hide`다. 예약 allowlist는 `/etc/kini-b/meal-reminders.accounts`의 기존 공유 시연 가구 1곳이며 root:kini-b 0640이다. 다른 가구 추가는 명시적으로 목록을 관리한다. 준비·실행·성공 확인·실패 복구는 [deploy/README.md](../../deploy/README.md)의 KPI-MEAL-DEPLOY-1210-01을 따른다. 영양 재계산에는 활성 플래그/자동 예약이 없고 기존 CLI의 적격 기록 보완만 지원한다. 이 항목은 앞선 과거 off·후보 상태와 최신 운영값을 구분한다.

## ENV-FRIDGE-PHOTO-01 · 앱의 냉장고 최근 사진

**ENV-FRIDGE-PHOTO-LIVE-1210** — 상위 OPS-MAIN-UI-PERF-LIVE-1210·KPI-MAIN-UI-PERF-LIVE-1210. 실제 확인2026-12-10 Codex. 운영a994caa의 DB사진/메타데이터는 정상이나, 실효 환경에 SUPABASE_URL/SECRET_KEY가 없어 사진GET은503안내다. 코드 배포와 실제사진 연결 완료를 구분한다. 기존 제공 작업환경/보호파일에도 키가 없어 새 값을 추측하거나 버킷을 공개하지 않았다. 기존 키를 안전한 서버전용 환경에 준비한 뒤 별도 검수해야 한다. 이번 운영 전환에서 보호 환경은 변경하지 않았다.

상위 API-FRIDGE-PHOTO-01·TBL-LGK-FRIDGE-PHOTO-01. 대상: LG_KINI 앱 서버. 관리: 앱/서버 담당. 작성·코드 확인: 2026-12-10 Codex. 운영 설정 재검증은 [확인 필요].

- 준비: 기존 Vision 사진 migration과 비공개 `fridge-photos` 버킷, 가구에 속한 냉장고의 사진 기록이 필요하다. 앱 서버에 해당 Storage 프로젝트의 `SUPABASE_URL=https://<project>.supabase.co`와 서버 전용 `SUPABASE_SECRET_KEY`를 설정한다. Vision PC에만 설정한 키는 앱 서버에 자동 전달되지 않는다. 프론트 환경변수에는 넣지 않는다.
- 실행: [64번](64_로컬_실행_및_문제해결.md)의 앱 실행 절차를 따른다. 서버 배포·설정 반영은 [deploy/README.md](../../deploy/README.md)의 ENV-FRIDGE-PHOTO-DEPLOY-01을 따른다.
- 성공 확인: 로그인 후 식재료 → 냉장고 보기에서 촬영 시각·사진을 확인한다. 아직 사진이 없으면 빈 상태 안내가 정상이다.
- 실패 대응: 503이면 서버 설정, 기존 migration·조회 권한과 Storage 파일 존재 여부를 점검한다. 이미지가 만료되거나 이전 파일이 교체됐으면 새로고침한다. DB 권한 확대·migration 재적용을 자동 실행하지 않는다. API 계약은 [90번](../02_기술문서/90_Vision_모듈_참조.md)의 API-FRIDGE-PHOTO-01을 따른다.


## ENV-FRIDGE-REVIEW-01 · 미확인 물건 공유 보관

상위 API-INVENTORY-STORAGE-01-03 · SCR-INVENTORY-STORAGE-01-10. 대상은 compact_v2 앱 서버와 DB 담당자다. 2026-12-16 LG_KINI 공용 DB에 `pending_objects` 컬럼과 `kini_fridge_pending_update` 정책을 적용했다. 앱 역할이 `fridges`에서 수정할 수 있는 컬럼은 `pending_objects` 하나이며 로그인한 가구로 범위를 제한한다. demo 가구에서 합성 항목을 저장·조회하고 트랜잭션 취소 후 기존 목록과 일치함을 확인했다. 실제 두 기기 간 사진 공유는 [확인 필요].

- 준비 단계에서 위 비공개 버킷의 읽기·쓰기·삭제 가능 여부와 가구별 RLS를 확인한다. 승인 후 DB 소유자가 `app/db/lg_kini_fridge_pending_objects.sql`을 한 번 실행한다. 컬럼만 이미 있으면 기존 값을 유지하고 앱 역할의 컬럼 권한과 가구별 수정 정책을 설정한다. 동일한 정책이 이미 있다면 재실행하지 않는다. 기존 Vision 컬럼과 재고 이력 검증 규칙은 유지한다.
- `fridges.pending_objects`에는 객체별 처리 상태·촬영 식별자·촬영 시각과 보관 경로만 둔다. 나중에를 누르면 서버가 확인한 JPEG 사본을 `fridge-photos/<냉장고>/pending/<객체키>/<임의값>.jpg`에 저장한다. 서버 키나 서명 URL은 DB에 기록하지 않는다. 대기 건수와 보관 기간에는 별도 제한을 두지 않는다. JPEG 한 장은 최대 1 MiB이며 프로젝트 저장 용량과 전송량 한도는 적용된다.
- 같은 가구의 두 기기에서 나중에 → 새 촬영 → 확인 대기 → 등록 또는 삭제 순으로 검증한다. 다른 가구에는 보이지 않아야 한다. 대기 삭제 시 사본을 제거한다. 등록하면 해당 경로를 재사용하고, 즉시 등록하면 별도 사본을 만든다. `pending_objects`의 `registered` 항목에 `inventory_item_id`를 연결하고 대기 목록에서는 제외한다. 잔량이 없으면 표시하지 않으며 다음 사진 등록 시 같은 냉장고의 소진된 연결을 정리하고 커밋 후 사본만 제거한다. Vision 원본은 삭제하지 않는다.
- 즉시 등록 시 사진 복사에 실패해도 입고는 계속한다. 기존 수동 입고와 사본이 없는 건에는 기본 이미지를 사용한다. 같은 칸에 같은 식재료를 별도로 입고했을 때 최신 촬영 사진이 기존 재고까지 덮어쓰지 않는지 확인한다.
- `shared=false`이면 컬럼과 앱 역할의 권한을 점검한다. 기존 앱에서는 최신 촬영만 표시된다. 복사 실패 시 원래 요청을 다시 시도한다. 사본 삭제 실패 로그가 있으면 DB에 연결된 사본을 보존하고 미참조 파일만 별도 점검한다. 앱에서 자동으로 DB 구조를 변경하지 않는다.

## ENV-FIX106 · 운영 검수 후 수정 통합 · 2026-12-11

상위 KPI-FIX106·ISSUE106-01~11. Codex(전다정 작업 지원). 대상은 기존 kini-b이며 관리 역할은 앱/배포 담당이다. [106번 수정·전후 비교](../04_작업기록/106_운영_전체기능_검수_2026-12-11.md)를 따른다. main 최신 UI·문자열 ID와 운영 compact_v1 저장을 함께 보존한다. 새 환경 변수·키·모델/tier·서버 증설·DB migration/권한·대화 저장 활성화는 필요하지 않다. 준비는 기존 보호 환경·릴리스/원장 백업, 실행은 동일 main 산출물 검수 후 current 원자 전환, 성공은 live/ready·인증/격리·사진·표시 출처·소스 해시 확인, 실패는 이전 current로 코드만 복구한다. 업무 DB와 사용 원장은 되돌리지 않는다. 실제 최종 운영 상태는 배포 완료 기록으로 확정한다.


## ENV-CUTOVER-1214 · 축소 저장 계약

상위 OPS-CUTOVER-1214·NFR-007. 대상 B 서버, 관리 앱/DB 통합 담당, 문서 확인 2026-12-14. `KINI_PRIVATE_STORAGE_VERSION=compact_v2`는 추천 조건·후보와 조리 review의 새 저장 계약을 선택한다. 기존 읽기는 혼합 형식을 복원한다. DB 전환과 코드 설정을 함께 배포해야 하며 운영 적용 전 구버전으로 설정만 바꾸지 않는다. 전환 준비·격리 검증·실행·실패 대응은 [109번](109_로컬_DB_운영전환.md), 대화 보관 작업자의 별도 운영 준비는 [110번](110_대화보관_삭제_운영적용.md)을 따른다. 보관 서비스 설치·키 교체는 이번 통합에서 실행하지 않는다. 운영 검증은 아직 [확인 필요].


### ENV-CUTOVER-LIVE-1214 · 실제 유효 설정 확인

상위 OPS-CUTOVER-LIVE-1214. 실제 확인 2026-12-14. 운영 저장 모드는 compact_v2다. systemd EnvironmentFile 우선순위 때문에 추가 보호 환경 파일을 마지막에 읽도록 구성했고 원래 runtime.env 지문은 보존했다. 설정 파일명만 보고 성공으로 판정하지 않으며 MainPID의 유효 모드·ready·릴리스 경로를 함께 확인한다. 설치와 복구는 [배포 기준](../04_작업기록/112_배포_운영_이력.md#ops-cutover-live-1214--적용-결과와-환경-우선순위)을 따른다.


## ENV-VOICE-AUTO-1214 · 자동 대화 저장 활성화 조건

상위 API-VOICE-AUTO-1214·API-ENV-VOICE-003. 2026-12-14 변경 요청은 사용자 입력마다 시작 버튼을 누르지 않아도 대화를 저장하는 것이다. KINI_DB_CONTRACT=lg_kini_v2 및 KINI_VOICE_TEXT_STORAGE=1·KINI_VOICE_RETENTION_READY=1일 때만 적용한다. 기존 운영 기능 플래그·compact_v2는 유지하고 외부 AI 전송 동의는 별도로 검증한다.

이번 변경 전 실제 운영 PID388730에서는 두 저장 플래그가 없었다. 이전 미저장 검수와 이후 활성화 검수를 구분한다. 앱은 관리자 역할 대신 검증된 제한 직접 LOGIN으로 연결하고, 삭제 worker는 분리한 LOGIN/NOLOGIN 역할과 전용 환경·가구 목록을 사용한다. 접속 문자열·비밀번호는 Git/명령 출력/브라우저 스크립트에 남기지 않는다. 준비·성공 확인·실패 복구와 실제 적용 상태는 [110번](110_대화보관_삭제_운영적용.md) 및 [배포 기준](../../deploy/README.md)을 따른다.


**ENV-ID-SHORT-1214** — 상위 TBL-ID-SHORT-1214. 대화의 KINI_CONVERSATION_IDS=short_v1와 조리 재료의 KINI_COOKING_LINE_IDS=short_v1는 검토된 저장 표현 및 호환 어댑터와 함께 전환한다. 사용자 요청 ID 단축과 재시도 UUID nonce·payload_hash의 역할을 구분한다. 준비 전 플래그만 켜거나 기존 권한 검사를 낮추지 않는다. 재고/냉장고의 최종 호환 설정은 검토 구현과 실제 운영 결과를 따른다.


**ENV-VISION-ID-1214** — 상위 TBL-ID-SHORT-1214. 아래는 미적용 FR/II/IE 계약의 준비 기록이며 현재 F/I/E 운영 설정으로 사용하지 않는다. KINI_INVENTORY_IDS=short_v1는 검토된 FR/II/IE 저장 계약과 wire 뷰2개를 함께 사용한다. Vision의 SUPABASE_FRIDGE_ID는 이 별도 계약의 FR ID, SUPABASE_FRIDGE_WIRE_ID는 변경 불가한 기존 UUID다. 실제 DB 읽기/쓰기 전에 소유 행의 두 값이 일치하는지 검사한다. 누락/불일치에 임의 UUID 생성이나 다른 냉장고 fallback을 하지 않는다. 실제 접속 비밀값은 예시·문서·Git에 넣지 않는다.

**ENV-FRIDGE-F-1214** — 상위 API-FRIDGE-PHOTO-01·TBL-ID-SHORT-1214. 대상 앱 서버·별도 Vision PC, 관리 앱/배포·Vision 담당. 2026-12-14 읽기 확인에서 운영 냉장고는 F+6자리 text, 재고/원장은 I/E text이며 wire 뷰는 없다. 이 계약에 `KINI_INVENTORY_IDS=short_v1`를 켜지 않는다. Vision의 `SUPABASE_FRIDGE_ID`는 해당 가구에 속하는 실제 F ID를 사용한다. 기존 UUID DB도 호환하며 SQL에는 타입을 강제하지 않는 문자열을 전달한다. 보류된 촬영의 이전 hash/queue를 유지하려면 실제 이전 냉장고 대응을 검토한 뒤 `SUPABASE_FRIDGE_WIRE_ID`를 명시한다. 임의 UUID나 다른 냉장고 별칭을 생성하지 않으며 기존 대기열을 삭제·자동 변환하지 않는다. 새 F 사진은 F 객체 경로를 사용하고 재요청 namespace와 분리한다. 이전 사진 경로는 원본을 보존한 검증된 Storage 복사와 DB CAS 연결 검수 전까지 자동 허용하지 않는다. 실제 PC 설정·촬영·사진 복구·운영 코드 배포는 [확인 필요]; 준비 코드를 운영 검수 완료로 해석하지 않는다.


**ENV-ID-PHASE1-1214** — 이전 1단계 계획의 역사 기록이다. 2026-12-14 실제 voice-only 전환은 대화만 short_v1, 조리·재고 모드는 legacy_uuid다. 냉장고·재고 원본은 이미 F/I/E text이며 모드 이름을 UUID 실데이터라고 해석하지 않는다. 별도 Vision PC는 코드·현재 동기화·오프라인 queue 상태를 확인한 뒤 맞추며, 연결 정보/비밀번호는 Git에 넣지 않는다. [deploy의 단계별 기준](../../deploy/README.md)을 따른다.

**API-ENV-VOICE-DYNAMIC-01 · 2026-12-14:** 상위 API-VOICE-RET-DYNAMIC-01. 전용 worker는 정적 H1/H2 파일 대신 매 실행 검증된 `voice_retention_accounts()`로 대화 세션 가구를 찾는다. 새 환경 플래그나 관리자 연결을 추가하지 않는다. `KINI_VOICE_RETENTION_READY`는 동적 범위 gate·실제 TLS·OS dry-run까지 통과한 뒤 별도 운영 전환에서만 켠다. 준비와 실패 대응은 [110번](110_대화보관_삭제_운영적용.md), 배포는 [기준 문서](../../deploy/README.md)를 따른다. 코드 작성은 운영 활성화 증거가 아니다.


**ENV-VOICE-LIVE-1214** — 상위 OPS-VOICE-LIVE-1214. 2026-12-14 실제 kini-b main590d에서 제한 runtime·보관 LOGIN을 검증하고 두 저장 플래그1 및 대화 short_v1을 활성화했다. 앱과 worker는 별도 root 보호 환경 파일을 사용하며 DSN/비밀번호는 공개하지 않는다. 현재 조리·재고 legacy_uuid 라벨과 실제 F/I/E text를 구분한다. 정적 가구 파일 대신 매 실행 동적 발견, 삭제03:00/확인03:30 Asia/Seoul/Persistent=false다. 실제 상태·실패 복구와 다음 정규 예약 확인은 [110번](110_대화보관_삭제_운영적용.md#ops-voice-live-1214--실제-활성화저장만료-삭제-완료)을 따른다.


## ENV-VISION-NONCE-COMPAT-1214 · PC 코드 우선 전환 준비

상위 ENV-ID-PHASE1-1214·TBL-VISION-HANDOFF-001. 2026-12-14 준비, 관리 Vision PC/DB 통합 담당. 신규 환경 플래그·DSN·권한은 추가하지 않는다. Vision은 기존 냉장고 소유 확인 SELECT에 데이터 0건 하위 조회의 pg_typeof만 포함해 원장 request_key의 실제 uuid/text 형식을 같은 트랜잭션에서 관측한다. uuid 열에는 기존 UUID를, text 열에는 같은 128비트의 N23을 바인딩하며 indexed 열을 cast하지 않는다. RPC UUID·요청 namespace/version·hash·queue·F/I/E·사진 경로는 보존한다. 형식 누락/그 외 타입은 queue를 버리지 않고 설정 오류로 중단한다.

준비/실행 순서: ① 검토·main 병합된 정확한 호환 commit을 민준님 PC에 먼저 반영 ② 기존 UUID DB에서 큐/재시도·동일 촬영 중복 방지 확인 및 반영 commit/실기 결과 인계 ③ 그 확인 뒤 별도 승인된 DB N23 전환 ④ 같은 코드에서 text 관측·기존 큐 재전송/재고 조회 확인. 이 코드 준비 자체로 PC 반영·DB 전환·실제 촬영이 완료된 것은 아니며 [확인 필요]다. 실패 시 신규 이벤트를 임의 생성하거나 queue/hash를 재작성하지 않고 설정·스키마를 확인한다. text DB 전환 후 UUID 전용 구코드로 PC만 되돌리지 않는다. 기술·검수 경계는 [90번](../02_기술문서/90_Vision_모듈_참조.md#api-vision-nonce-compat-1214--원장-요청키-타입-호환-준비)을 따른다. 사람이 결정해야 할 것: [먼저 결정] PC 반영 commit과 실기 확인을 받은 뒤 DB 전환 시점을 통합 담당이 확정한다.

## ENV-RECIPE-SEARCH-1215 · 공개 레시피 검색 준비

상위 ENV-RECOMMEND-DEADLINE-20261215, API-RUN-ID-1211. 대상은 LG_KINI PostgreSQL과 만개의레시피를 쓰는 B 런타임이며 앱·DB 담당이 관리한다. 2026-12-15 로컬 검증 기준으로 `KINI_WARM_PUBLIC_RECIPES=1`을 설정하고 재시작하면 승인된 활성 릴리스의 검색용 공개 필드를 읽기 전용으로 미리 준비한다. 기본값은 꺼짐이다. 운영 적용 여부는 [확인 필요]다.

프로세스가 사용하는 임시 디렉터리에 공개 레시피 파일을 만들고 정상 종료 시 지운다. 가구·재고·개인 취향·검색 조건·추천 결과는 파일에 쓰지 않는다. 매 요청에서 DB의 필터와 정렬, 릴리스와 행 버전을 확인하고 변경된 행은 다시 읽는다. 조리 시간만으로 공개 목록을 조회할 때는 DB에서 같은 조건과 순서로 구한 레시피 ID·행 버전의 SHA-256 값을 먼저 비교한다. 불일치하면 DB가 반환한 전체 ID·행 버전 목록으로 다시 검사한다. 준비 중이거나 파일 검증 실패, 릴리스 전환, 변경 행 100개 초과 시에는 기존 DB 조회를 사용한다. 서버 재시작으로 다시 준비할 수 있다. 문제가 지속되면 값을 `0`으로 바꾸고 재시작한다.

**ENV-REC-STOCK-PREFILTER-20261218** · 상위 API-LG-KINI-01-07-STOCK. 일반 만개의레시피 구매 불가 추천은 기존 검색 조건에 재고 선필터를 함께 적용하며, 캐시 사용 시 DB가 해당 조건을 충족한 레시피 ID와 행 버전만 반환한다. 구매 허용 검색에서 조리 시간만 지정하면 기존 시간 해시 경로를 유지한다. 관리 역할은 앱·DB 담당이다. 별도 환경 변수나 DB DDL 적용은 필요하지 않다. 검수 시 구매 불가와 구매 허용, 유효·만료·추정 중량 재고, 냉장·냉동 및 상온 구분, 캐시 유무를 확인하고 최종 추천 및 알레르기 검토 후보가 기존 기준과 일치하는지 검사한다. 격리 PostgreSQL의 회귀 검사로 SQL 및 캐시 경로를 확인했다. 운영 배포·전체 API 응답 시간은 [확인 필요]다.

## ENV-COOK-PREP-20261217 · 조리 시작 자료 준비

상위 ENV-RECIPE-SEARCH-1215, API-CINT-START-01~02. 대상은 LG_KINI PostgreSQL B 런타임이며 앱·DB 담당이 관리한다. 2026-12-17 이원준/Codex가 로컬 합성 가구와 읽기 전용 공개 식재료로 확인했다. 운영 적용은 [확인 필요]다.

`KINI_WARM_PUBLIC_RECIPES=1`이면 공개 레시피와 함께 조리용 공개 식재료 자료를 준비한다. 가구별 재고나 프로필은 미리 저장하지 않는다. 재료 확인 및 조리 시작 요청에서 현재 조회 가능한 식재료 ID와 행 버전의 해시를 대조한다. 파일이 없거나 무결성·버전 확인에 실패하면 DB에서 직접 읽는다. 선택한 가족과 재고는 해당 가구 범위에서 매번 최신값을 읽고 서로 독립적인 조회는 한 번에 보낸다.

**ENV-COOK-PREP-20261218** · 상위 ENV-COOK-PREP-20261217, API-PREP-02·06A. 원본 조리 준비 시 공개 자료를 쓸 수 없으면 전체 식재료의 ID·이름으로 동명 후보를 확인하고 선택한 레시피, 변경 재료, 보유 재고와 연결 후보의 상세 정보만 읽는다. 대체 재료 탐색에는 전체 자료를 유지한다. 두 경로 모두 현재 레시피와 공개 식재료 버전을 검증한다. 설정 추가는 없다. 2026-12-18 이원준/Codex가 로컬에서 demo 추천 1건을 읽기 전용으로 대조해 원본 준비 결과와 검증값이 전체 조회와 같음을 확인했다. GPU 운영 서버 적용은 [확인 필요]다.

새 조리를 시작하고 브라우저 네트워크 탭에서 조리 시작 응답의 `initial_dialogue`를 확인한다. 대화 없이 **조리 완료**를 눌렀을 때 `/dialogue`나 `/review` 요청 없이 사용량 확인 화면이 열려야 한다. 공개 자료를 다시 준비하려면 서버를 재시작한다. 임시 파일 사용을 중단하려면 ENV-RECIPE-SEARCH-1215를 따른다.

## ENV-REC-PREP-20261217 · 맞춤 추천 준비와 확인

상위 ENV-RECIPE-SEARCH-1215, API-REC-PREP-20261217. 대상은 LG_KINI PostgreSQL B 런타임이며 앱·DB 담당이 관리한다. 2026-12-17 합성 가구와 공개 카탈로그 읽기 전용 검증 기준이다. 운영 적용 및 실제 AI 포함 응답 시간은 [확인 필요]다.

- **ENV-REC-PREP-01** `KINI_PERSISTENT_READS=1`과 `KINI_WARM_PUBLIC_RECIPES=1`이 모두 설정되면 사전 조회가 기본으로 켜진다. 만개의레시피 공개 검색 파일과 함께 공개 식재료의 ID·이름·분류·영양·보관 유형을 임시 파일에 준비한다. 영양 조회 대상이 50개 이상이면 DB에서 현재 보이는 ID와 행 버전을 대조한다. 파일 검증 실패나 버전 변경 시 DB에서 직접 조회한다.
- **ENV-REC-PREP-02** 재시작 후 메뉴 추천에서 가족을 선택하고 개발자 도구의 네트워크 탭에서 `/api/recommendations/prepare`를 확인한다. 서버 프로세스마다 준비 작업은 1개로 제한한다. 준비 기한은 최대 10초이며 실제 추천은 준비가 끝날 때까지 대기하지 않는다. `/api/recommendations` 응답의 `Server-Timing`에서 자료 조회, 조건 검사, 재검증, 저장 등 실제 실행된 단계별 시간을 확인한다.
- **ENV-REC-PREP-03** 메모리나 DB 부하가 늘면 `KINI_PREPARE_RECOMMENDATIONS=0`으로 바꾸고 재시작한다. 선택 시 사전 조회가 중지되며 추천 요청 안에서 조회를 묶는 동작은 유지된다. 공개 파일 준비도 중지하려면 ENV-RECIPE-SEARCH-1215 설정을 따른다.
- **ENV-REC-TURN-01** 상위 API-REC-TURN-01~05, ENV-REC-PREP-01~03. 2026-12-18 이원준/Codex. 위 설정이 켜진 LG_KINI 서버에서 같은 가족으로 새 추천을 받은 뒤 다음 준비 요청을 확인한다. 준비 중에는 외부 AI를 호출하지 않는다. 조건만 해석하는 `/api/recommendations/refine`은 이 설정에서 로컬 모드도 전용 프로세스를 재사용한다. OpenAI 모드의 기존 전용 프로세스와 동의 검사는 유지한다.
- **ENV-REC-TURN-02** 상위 ENV-REC-TURN-01. 대화 저장이 켜진 환경에서 조건을 변경하고 확정한다. `/turns`의 `Server-Timing`으로 처리 단계를 확인하고, 확정 응답에 `recommendation`이 있으면 같은 결과를 즉시 GET하지 않는지 확인한다. 준비 실패·만료 시 일반 추천으로 처리하고, 응답이 유실되면 저장 상태를 조회한다. 로컬 합성 검증과 운영 GPU 전체 응답 시간 측정은 구분한다. 운영 반영과 성능은 [확인 필요].

- **ENV-REC-PREP-04** 상위 ENV-REC-PREP-02, API-REC-PREP-04·05. 2026-12-18 이원준/Codex. PostgreSQL 후보 재검증 조회 묶음은 별도 설정 없이 적용된다. `KINI_DEMO_RECIPE_IDS`로 시연 목록을 지정하면 기존 개별 조회 경로를 유지한다. 검수 시 같은 식사 대상과 조건으로 최초 추천과 조건 변경 후 재추천의 `candidate_revalidation` 시간을 구분해 확인한다. `stale_unvalidated`가 나오면 가구 조건·재고·공개 레시피 변경 여부를 확인하고 다시 추천한다.
- **ENV-REC-PREP-05** 상위 ENV-REC-PREP-04. 2026-12-18 로컬에서 demo 가구의 동일 후보 3개를 PostgreSQL 읽기 전용 트랜잭션에서 기존 main(`04b5ef0`)과 수정 코드로 번갈아 각 3회 검증했다. 저장 직전 공개 버전 확인을 포함한 재검증 중앙값은 353ms에서 145ms로 줄었고 결과는 모두 일치했다. DB 연결·첫 후보 검색·외부 AI 호출·저장은 측정에서 제외했다. GPU 서버의 전체 추천 시간은 [확인 필요]다.

## ENV-REC-RANK-20261218 · 메뉴 추천 순위 결정의 추론 설정

상위 AI-RANK-LATENCY-20261209, ENV-REC-PREP-20261217. 2026-12-18 이원준/Codex. 서버 담당은 `KINI_B_AI_MODE=real`, `KINI_RECOMMENDATION_PIPELINE=langchain`, `OPENAI_RECOMMENDATION_MODEL=gpt-6-luna`인 환경에서 확인한다. 별도 환경 변수는 필요 없다.

- **AI-REC-RANK-20261218** · 상위 ENV-REC-RANK-20261218. 최초 추천과 조건 변경 후 재추천에서 후보 메뉴의 순위를 정할 때만 Luna에 `reasoning.effort=none`을 보낸다. Sol은 기존 `low`를 유지한다. 대체 재료 후보 생성·순위 결정에는 Luna 추론 옵션을 생략한다. 음성 조건 해석, 개인정보 검사, 추천 결과 재검증은 그대로 유지한다.
- **KPI-REC-RANK-20261218** · 상위 AI-REC-RANK-20261218. 로컬에서 합성 메뉴 4개로 실제 순위 API를 설정별 3회 비교했다. 기본값의 응답 시간 중앙값은 2.59초, `none`은 1.06초였고, 6건 모두 같은 순서의 후보 3개가 검증을 통과했다. 각 설정의 첫 호출에서 캐시된 입력은 0토큰, 이후에는 2,885토큰 중 2,882토큰이었다. 같은 입력을 반복한 소규모 측정으로 GPU 서버의 전체 추천 시간과 다양한 조건에서의 품질은 [확인 필요]다.
- **KPI-REC-RANK-VERIFY-20261218** · 상위 AI-REC-RANK-20261218. `python -m pytest -q tests/test_langchain_ranker.py tests/test_private_ranking.py`로 실제 외부 호출 없이 요청 본문과 후보 검증을 확인한다. 배포 후 요청이 거부되면 해당 단계의 모델명과 오류 코드만 확인하고, 대체 재료 생성 오류와 구분한다. 인증 정보와 요청 본문은 기록하지 않는다.

## ENV-RECOMMEND-DEADLINE-20261215 · 운영 추천 처리 상한

상위 API-PRE-SUB-10, KPI-PEANUT-SCENARIO-FIX-20261215. 대상은 `POST /api/recommendations` 및 대화 확정 요청이며 관리 책임은 AI·추천 엔진 담당이다. 2026-12-15 Chrome 검수에서 35초 상한을 초과한 요청이 후보 재검증, 이후 결과 저장 단계에서 관측됐다. 2026-12-17 개인 AWS CPU·GPU 실제 음성 요청에서도 대화 확정이 같은 결과 저장 단계에서 HTTP 504를 반환했다. 개인 CPU의 `KINI_B_DEADLINE_SECONDS=60`과 브라우저 대기 70초 설정을 보존했다. GPU 검증 환경은 `KINI_B_DEADLINE_SECONDS=90` 및 서버가 화면에 주입하는 추천·확정 브라우저 대기 100초를 사용한다. RunPod 실행기는 60 또는 90초를 허용한다. 저장된 발화 상태·결과 조회 브라우저 제한은 25초다. GPU의 90초 설정에서는 재료 준비 요청의 서버 상한을 60초, 브라우저 대기를 70초로 조정한다. 일반 API의 서버 상한은 최대 35초, 음성 지정 경로는 최대 15초다. 대화 시작·조건 조회의 전체 후보 복원을 제거한 뒤 실제 GPU 음성 요청의 추천 확정 53.366초와 결과 조회 12.409초를 확인했다. 서버 설정을 바꾼 뒤 서비스 재시작, live/ready 200, 실제 추천 응답과 가족별 메뉴 변경 미리보기를 확인한다. 다시 504가 나오면 응답의 지연 단계와 시각을 기록하고 해당 단계의 DB·외부 호출을 조사한다. 자세한 실측은 [69번 검수](69_시연_및_검수.md#kpi-qa-gpu-only-1217--gpu-단독-운영-이전과-실측)를 참조한다.

## ENV-REC-START-1218 · 원본 조리의 재료 확인

상위 API-REC-START-1218-01~03. 2026-12-18 이원준/Codex. 앱·추천 담당자는 서버와 화면 코드를 함께 적용하고 새로 추천받아 검수한다. 일반 원본의 성분 자료 누락 안내에는 별도 환경 설정이 필요 없다. 아래 12월 15일 시연 옵션은 기본값으로 둔다.

- **ENV-REC-START-1218-01** 새 추천의 `source_preview`가 있는 메뉴를 연다. 별도 재료 조회 없이 버튼과 해당 제품의 성분 확인 안내가 보이는지 확인한다. 실제 충돌은 조리할 수 없어야 한다. 추천 후 재고가 바뀌면 최신 분량을 확인하고 다시 시작한다. 이전 이력이나 정보 부족으로 `source_preview`가 없으면 기존 재료 조회와 재시도 경로를 확인한다.
- **ENV-REC-START-1218-02** 로컬에서 demo의 기존 추천 30건을 PostgreSQL 읽기 전용으로 재검사했다. 변경 전에는 일반 복합 재료 정보 부족으로 22건이 중단됐다. 변경 후에는 30건에서 미리보기 대조와 조리 시작 전 검사를 통과했고 22건에 제품 표시 확인 안내가 포함됐다. 세션 저장 및 조리 완료는 합성 데이터로 검증했다. 운영 GPU의 응답 시간과 실제 제품의 성분은 [확인 필요].

## ENV-DEMO-COMPOSITION-20261215 · 미확인 성분 경고 없는 시연

상위 API-PRE-SUB-DEMO-COMPOSITION-20261215. 대상: 시연용 앱 서버, 관리 역할: AI·추천 엔진/배포 담당, 코드 확인일: 2026-12-15. `KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION=1`을 서버 환경에 명시하고 서비스를 재시작하면 미확인 성분의 `composition_unknown` 차단과 일반 성분표 안내를 숨긴다. 값을 빼거나 `0`으로 두면 기본 차단이다. DB의 빈 검증 필드는 수정하지 않는다. 준비: 시연 인스턴스와 선택 가족·메뉴를 확인한다. 실행: 해당 플래그를 시연 인스턴스에만 설정하고 재시작한다. 성공 확인: 성분 미확인 치즈가 있는 대체안도 미리보기→조리 시작으로 진행하고, 등록 알레르기와 확정 충돌하는 재료는 여전히 차단한다. 실패 시 서버 프로세스의 실효 환경·배포 코드·브라우저 새로고침 후 응답 코드를 확인한다. 실제 운영 배포·실물 제품·교차접촉 검증은 [확인 필요]이며, 시연 결과를 섭취 안전 확인으로 기록하지 않는다. 검수 범위는 [69번](69_시연_및_검수.md)을 따른다. 사람이 결정해야 할 것: [먼저 결정] 데모 인스턴스/사용 기간과 종료 뒤 플래그 제거 책임자를 정한다.

**ENV-DEMO-COMPOSITION-LIVE-20261215 · 상위 ENV-DEMO-COMPOSITION-20261215.** 2026-12-15 `kini-b` 시연 서버에서 전용 systemd drop-in `zzzzzz-demo-composition-20261215.conf`로 플래그를 1로 설정하고 후보 릴리스를 활성화했다. 실효 프로세스 환경에서 값 1을 확인했다. 앞 문단의 운영 배포 미확인은 [실제 배포 기록](../04_작업기록/112_배포_운영_이력.md#ops-demo-composition-live-20261215--미확인-성분-데모-설정-활성화)으로 갱신한다. 실물 제품 성분과 교차접촉, 실제 사용자 조리 시작은 여전히 [확인 필요]다. 시연 종료 시 이 drop-in을 제거하고 daemon-reload·서비스 재시작 후 기본 차단을 확인한다. 다른 보호 환경 파일과 DB 성분 필드는 수정하지 않았다.

**ENV-DEMO-COMPOSITION-FOLLOWUP-20261215 · 상위 ENV-DEMO-COMPOSITION-20261215.** 2026-12-15 현재 구매 가능·불가 참치 메뉴의 실제 조리 화면 진입은 [69번 실기 결과](69_시연_및_검수.md#kpi-cook-start-real-result-1215--상위-kpi-cook-start-real-1215)로 확인됐다. 데모 플래그는 운영 프로세스에서 계속 1이다. 사용자 결정에 따라 데모 플래그는 시연 종료까지 유지하고 이후 운영 담당이 해제·재확인한다. 남은 치즈·간장 재조회와 실제 종료 일정·담당자 지정 및 해제 검증은 [69번 후속 현황](69_시연_및_검수.md#kpi-demo-composition-followups-1215--데모-성분-경고-후속-현황)에서 관리한다. 기존 실물 제품 성분·교차접촉 미검증은 데모 경고 숨김으로 해소되지 않는다.
