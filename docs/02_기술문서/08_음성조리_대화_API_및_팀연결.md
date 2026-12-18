# 음성 조리 대화 API 및 팀 연결

## API-GPU-STT-1216 · B 서버와 전용 음성 인식 서버 연결

상위 API-VOICE-TURN-1216, API-ENV-GPU-STT-1216. 2026-12-16 이원준/Codex. 별도 GPU 서버를 사용하는 선택 설정이다. 실제 팀 서버 연결은 [확인 필요].

- 브라우저는 기존 B의 `POST /api/recommendations/transcribe`를 호출한다. B는 계정과 추천 요청의 접근 권한을 먼저 확인한다. 메뉴 추천과 조리 중 발화가 대상이며 식사 알림과 음성 합성은 기존 경로를 사용한다.
- GPU 서비스는 모델을 불러오고 합성 무음으로 추론한 다음 `GET /health/ready`에서 `status`, `device`, `model`, `compute_type`을 반환한다.
- B는 `POST /v1/audio/transcriptions`에 서버 전용 `Authorization: Bearer <token>`과 `multipart/form-data`를 보낸다. 항목은 `file`(최대 2 MiB, WebM·MP4·Ogg·WAV·MPEG 음성), `language=ko`, `model=small`, `response_format=json`이다. 사용자 인증값, 원본 파일명, 가구·추천 ID는 보내지 않는다.
- 성공하면 GPU는 `{"text":"계란 빼줘"}`를 응답한다. B에서 전사 검증을 거쳐 기존 `source_request_id`, `transcript` 형식으로 반환한다. GPU 서비스는 음성 파일을 메모리에서 처리하며 별도로 기록하지 않는다.
- GPU 서비스는 형식·인증·크기·미디어 유형·인식 오류에 각각 400·401·413·415·422를 반환한다. 음성 인식 두 건이 처리 중이면 추가 요청은 503으로 응답한다. B는 GPU 통신 시간 초과 시 504, 기타 인식 실패 시 503을 반환한다. 같은 발화를 자동 재전송하지 않는다.

## API-VOICE-TURN-1216 · 메뉴 추천과 조리 중 음성 처리

상위 API-CINT-ENTRY-1216, API-REFINE-1216, SCR-MOBILE-THINQ-01-VOICE-REPLY. 2026-12-16 이원준/Codex.

- 메뉴 추천과 조리 중 대화는 같은 브라우저 녹음·전사·재생 코드를 쓴다. 발화당 한 번 `/api/recommendations/transcribe`로 전송한다. 녹음은 최대 2MB이며, 원래 요청과 현재 화면을 확인한 뒤 빈 전사나 길이 초과 입력을 거부한다. 메뉴는 1,000자, 조리 대화는 500자까지 받는다.
- 각 기능에서 발화를 처리하면 결과와 답변을 먼저 표시한다. 이후 재생기가 답변을 최대 450자씩 나누어 `/api/recommendations/speech`에 순차 요청한다. 재생을 중단하면 남은 부분은 요청하지 않는다. 소리를 만들지 못해도 조건 변경이나 조리 기록을 재실행하지 않는다.
- 입력창 잠금과 마이크 표시는 같은 진행 상태를 참조한다. 한 번에 하나의 발화만 처리하고, 중지 후 도착한 결과와 이전 발화의 타이머는 다음 발화에 적용하지 않는다. 동의·권한 확인, 명시적 추천 및 저장 확인, 원음 보관 정책은 유지한다.

## API-REFINE-1216 · 추천 대화의 재료 제외와 구매 조건

상위 SCR-RECOMMEND-01, API-PRE-SUB-10. 2026-12-16 이원준/Codex.

- `/api/recommendations/refine` 및 추천 대화의 텍스트·음성 조건 변경은 “계란을 빼 줘”처럼 조사가 있거나 띄어 쓴 요청을 처리한다. 필수·주재료·우선 활용 조건에서 계란과 달걀을 함께 해제하고 제외 목록에 한 번만 넣는다. 후보의 재료명과 원문 재료에서 두 표기를 확인한다. 구성원의 알레르기 설정은 바꾸지 않는다.
- “부족한 재료 구매 못 해”, “부족한 재료 구매 가능 못해”, “계란 빼고 구매 못 해”는 `purchase_allowed=false`로 제안한다. “구매 가능해”는 구매를 허용하는 변경안이다. 앞서 지정한 다른 조건은 유지한다. 미해석 조건이 남으면 일부만 적용하지 않는다.
- 사용자가 변경안을 확인하고 다시 추천할 때 적용한다. 구매 불가 시 상온 재료는 보유로 간주하며 냉장·냉동 재료의 양이 부족하거나 보유 여부를 검증할 수 없는 후보를 제외한다.

## API-CINT-ENTRY-1216 · 조리 중 재료 입력

상위 AI-CINT-01~11, API-CINT-STABILITY-20261209. 2026-12-16 이원준/Codex.

- `purpose=change_tracking`에서 텍스트와 음성 인식 결과를 같은 규칙으로 처리한다. 현재 레시피의 재료 이름과 등록된 별칭을 사용한다. “소금 3g”은 사용량, “소금 3g 추가해 줘”는 추가량으로 구분한다. 같은 단위로 다시 추가하면 앞서 기록한 양에 더한다.
- 답변에 반영한 재료와 확인된 양을 표시한다. 질문과 추가 취소 표현은 새로 추가하지 않는다. 스푼·모 등은 입력 단위를 보존하고 환산 근거가 없으면 임의의 무게를 부여하지 않는다. 인식되지 않은 양은 완료 단계에서 다시 확인한다.
- 대화 중 반영되는 값은 조리 초안이다. 조리 화면에서 변경을 확인하고 완료하면 조리 기록을 저장한다. 섭취량은 식사 후 영양 관리에서 저장한다. 화면의 최근 대화 표시 개수로 초안의 변경 내역을 제한하지 않는다.

## API-CINT-NAMES-1217 · 조리 중 재료 이름 인식

상위 API-CINT-ENTRY-1216, AI-CINT-01~11. 2026-12-17 이원준/Codex.

- 입력한 글과 음성 전사문에 같은 규칙을 적용한다. 등록명을 우선하고, 같은 뜻으로 검토된 표기 중 등록명이 하나일 때 해당 ID로 연결한다. “소세지 50g 넣을게”는 소시지 50g 사용 예정으로 기록한다. “비엔나 소세지”와 “닭가슴살 소세지”는 각각 해당 제품 ID를 사용한다. 등록명과 재료 ID는 변경하지 않는다.
- 이름과 별칭이 모두 일치하지 않으면 양이 명시된 단일 재료 입력에서 한글 자모 하나가 다른 후보를 찾는다. 후보가 여러 개면 이름과 양을 다시 묻는다. 후보가 하나일 때만 ENV-CINT-NAMES-1217 설정에 따라 공개 등록명의 다른 표기를 조회할 수 있다. 서버가 입력한 단어와 반환된 표기를 대조하고 일치할 때만 기존 알레르기·사용 제한 검사를 거쳐 처리한다.
- 표기가 불분명하거나 조회에 실패하면 해당 재료를 기록하지 않는다. “소세지 50g 넣어도 돼?”와 “소세지 50g 넣지 마”도 새 사용량으로 기록하지 않는다. 확인되지 않은 양은 조리 완료 화면에서 수정할 수 있다.

## API-REC-PREP-20261217 · 맞춤 메뉴 추천 사전 조회

상위 API-QUERY-PERF-FREE-02, NFR-001·003·005·007. 2026-12-17 이원준 작업분. LG_KINI PostgreSQL 기준이며 실행 설정은 [66번 환경 설정](../03_실행가이드/66_environment.md)의 ENV-REC-PREP-20261217을 따른다.

- **API-REC-PREP-01** 메뉴 추천에서 식사 대상을 선택하고 350ms 동안 선택이 유지되면 활성화된 화면은 Bearer 인증으로 `POST /api/recommendations/prepare`를 호출한다. 요청 필드는 `household_id`와 중복 없는 `participant_ids` 1~8개다. 응답은 준비 여부 `prepared`만 포함한다. 잘못된 입력은 400, 로그인 실패는 401, 다른 가구 접근은 403으로 처리한다. 준비할 수 없는 경우 `prepared=false` 또는 오류가 반환되어도 일반 추천은 계속 진행한다.
- **API-REC-PREP-02** 준비 요청은 읽기 전용 트랜잭션에서 선택한 구성원의 식사 이력과 선호를 집계한다. AI 호출이나 추천 저장을 실행하지 않는다. 실제 추천은 별도로 인증하고 최대 45초 이내 같은 세션의 다음 추천 한 번에만 준비된 프로세스를 사용한다. 가구·구성원 집합·한국 날짜·공개 릴리스와 구성원·식사·선호 분석·참조 레시피의 행 버전이 모두 같을 때만 집계값을 사용한다. 변경 시 다시 계산한다.
- **API-REC-PREP-03** `POST /api/recommendations`는 선택한 구성원, 가구 재고와 설정, 공개 릴리스 등 독립 조회를 PostgreSQL 파이프라인으로 묶는다. 개인 정보와 식사 원본은 공개 파일에 보관하지 않는다. 추천 직전 알레르기와 재고 등 안전 조건을 다시 조회하고, 저장 전 가구 상태와 구성원 소속을 확인한다. 응답 본문 형식은 유지한다. 단계 정보가 있는 응답은 `Server-Timing`에 고정된 단계명과 경과 시간(ms)만 담는다.

## API-QUERY-PERF-FREE-1210 · 추가 비용 없는 후속 개선 후보

상위 API-QUERY-PERF-V2-01~04, NFR-001·003·007. 작성 Codex(전다정 작업 지원), 2026-12-10. 사용자가 추가 비용 없이 최대한 개선하도록 지시한 후속 변경이다. 아래 V2 최초 후보의 GET 전용 설명은 이 항목의 로그인 예외로 보완한다. 운영 배포 완료가 아니다.

- **API-QUERY-PERF-FREE-01:** 재고 조회의 식재료 메타데이터 조회와 재고 조회를 가구 조건이 있는 LEFT JOIN 하나로 합친다. 원본 이미지 바이트는 조회하지 않고, 미연결 재고·중량 미상·보관 분류 override·별도 재료 목록을 전달하는 기존 경로의 표시 결과를 유지한다.
- **API-QUERY-PERF-FREE-02:** 목록 count/page와 보고서 구성원/식사/외식 스키마 확인은 서로 독립인 SELECT를 PostgreSQL pipeline으로 전송한다. 결과는 sync 후 사용하며, 인증 성공 뒤 현재 가구/요청 안에서만 처리한다. 인증·개인 데이터·동의·공개 릴리스 승인 결과를 요청 간 캐시하지 않는다. 별도 신원/DB권한/마이그레이션은 없다.
- **API-QUERY-PERF-FREE-03:** `GET /api/reports/nutrition?include_history=1`은 기존 영양 응답에 `history`를 추가한다. history는 기존 `/api/meal-records`와 같은 `household_id`, `records`, `total`, `offset`, `limit`, `has_more`를 제공한다. `period`, `start_date`, `end_date`, `member_id`를 공통 적용하며 limit은1~100, offset은0이상으로 기존처럼 제한한다. 기본 응답은 유지하며 include_history의 다른 값과 `/needs`에서의 요청은400이다. LG 클라이언트의 보고서 화면만 한 번에 조회한다. legacy/미리보기의 기존 두 요청은 유지한다. 식사 저장/프로필 변경/로그아웃 뒤 기존 epoch 무효화도 유지한다.
- **API-QUERY-PERF-FREE-04:** 기존 `KINI_PERSISTENT_READS=1`의 2개 프로세스에서 `/api/auth/login`, `/api/auth/account-login`의 POST만 명시 예외로 처리한다. login opt-in 인자 없이 GET allowlist를 검사할 때는 여전히 제외한다. 빈 query·16KiB 이하 body만 허용하고 기존 JSON/필드/비밀번호 검증을 매번 실행한다. 가구 RLS와 로그인 SELECT를 pipeline으로 묶으며 매 요청 새 client/context/DB어댑터 및 rollback 반환을 유지한다. 비밀번호/hash/토큰 응답 캐시·새 worker 증설·쓰기 API 재사용·보안 강도 완화는 없다.

실측과 무비용 범위는 [69번 KPI-QUERY-PERF-FREE-1210](../03_실행가이드/69_시연_및_검수.md#kpi-query-perf-free-1210--추가-비용-없는-후속-후보)을 따른다.

## API-QUERY-PERF-V2-1210 · 목록 경량화와 조회 왕복 감소 후보

상위 NFR-001·003·007, KPI-PERF-LIVE-1210. 작성 Codex(전다정 작업 지원), 2026-12-10. 운영 배포 완료가 아닌 `fix/codex/server-query-performance` 후보 계약이다.

- **API-QUERY-PERF-V2-01:** `GET /api/data/catalog/recipes`, `GET /api/data/inventory/recipes`에 선택적 `view=summary`를 추가한다. 기본 `full` 응답은 유지한다. summary는 목록의 ID·이름·출처·시간·인분/중량 추정 표시와 재고 일치 결과를 유지하고 `ingredients`, `role_ingredients`, `ingredients_text`, `steps`, `nutrition`, `nutrition_basis`를 생략한다. 상세 화면은 기존 `/api/data/catalog/recipes/<id>`를 새로 조회한다. 잘못된 view는 400이다. 운영 LG 클라이언트의 목록 두 경로만 summary를 요청한다.
- **API-QUERY-PERF-V2-02:** PostgreSQL의 RLS 설정과 최초 계정 조회를 pipeline으로 묶되 동기화가 성공한 뒤에만 결과를 사용한다. 매 요청 active/auth_version·가구 범위·동의를 다시 확인하며, 반환 rollback과 기존 timeout/실패 안내는 유지한다. GET 요청 안에서 이미 읽은 settings만 재고 표시에서 재사용한다. 쓰기는 기존 fresh settings 정책이다.
- **API-QUERY-PERF-V2-03:** 기존 opt-in 조회 풀을 알림·구성원·가구·구매 제안·영양 조회와 UUID 식사/추천/조리 상세 등 명시한 GET 경로로 확장한다. POST/PUT/PATCH/DELETE는 이 풀에 넣지 않는다. 풀 크기2·기한·프로세스 폐기·요청별 새 Flask client는 유지한다.
- **API-QUERY-PERF-V2-04:** 성공한 비스트리밍 GET JSON은 gzip 협상 시 1KiB~1MiB 범위에서 요청별 압축한다. 인증 경로·Set-Cookie·이미 압축된 응답·범위 응답은 제외하고 `Vary: Accept-Encoding` 및 API `no-store`를 유지한다. 개인 응답을 압축 캐시나 디스크에 보관하지 않는다.

실측·실패 수정·90% 목표의 한계는 [69번 KPI-QUERY-PERF-V2-1210](../03_실행가이드/69_시연_및_검수.md#kpi-query-perf-v2-1210--운영-db-조회-성능-후보)을 따른다. 신규 DB DDL·권한·모델/tier 변경은 없다.

## API-CINT-REMAIN-20261209 · 명확한 복합·정정 발화의 모델 대기 제거

상위 FR-047, FR-061~063, API-CINT-CONTEXT-01~04. 사용자 잔여 업무 처리 요청으로 전다정/Codex가 origin/main2b0256e 기준으로 보완했다. API 필드·저장 확인·AI timeout/활성 설정은 변경하지 않는다.

- **API-CINT-REMAIN-01:** `아까 소금 2g 넣고 설탕 3g 넣었어`처럼 이름·수량·사용 절이 명확한 복합 입력은 선두 시간 부사만 분리해 기존 로컬 처리를 사용한다. 시간 부사 뒤 첫 재료 전에 미해석 표현이 남으면 처리하지 않는다. 다른 대명사/가족/정정·불명확 수량은 단축 처리하지 않는다.
- **API-CINT-REMAIN-02:** `아까 소금 2g이라고 했는데 설탕 3g 추가한 거야` 형태는 원래 공통 기록의 재료·수량·단위가 정확히 일치하고 새 재료의 공통 기록과 충돌하지 않을 때만 바꾼다. 제외·가족 대상 미상·교체 원재료·불명확 분량은 적용하지 않으며 기존 예정 상태를 보존한다. 원래 수량이 불일치하면 모델 제안도 이를 덮어쓸 수 없다.
- **API-CINT-REMAIN-03:** `아까 그거 민수 것은 3g으로 수정해줘`는 유일한 직전 대상·등록 가족 이름/별칭·명시 수량/단위·정정 문구가 모두 있을 때만 해당 기록을 옮긴다. 다른 대기 질문·제외/교체 기록·기존 가족 기록 충돌은 차단하고, 다른 재료·추가/전체량 기준·예정 상태는 유지한다.
- **API-CINT-REMAIN-04:** 등록 이름/별칭으로 연결되지 않는 가족 호칭의 소유 표현은 모델로 추정하지 않고 로컬에서 이름 확인을 요청한다. 식품명 안 문자열을 가족 호칭으로 잘라 이 단축 거부를 적용하지 않는다. 기존 모델 검증은 독립적으로 유지한다.
- **API-CINT-REMAIN-05:** `scripts/evaluation/benchmark_cooking_context.py --pipeline`은 실제 reducer→필요 시 모델→검증/대체까지 합성 사례로 검사한다. 기본 모드는 이전 model-only probe다. pipeline의 accepted는 실제 draft_updated일 때만 true이고 질문/안전/미등록 가족 거부를 변경 성공으로 세지 않는다. 모델 선택기 자체의 품질 개선이나 마이크/STT/TTS 지연 측정으로 표현하지 않는다.

실제 녹음·격리 PostgreSQL 결과 및 Android 실기 미확인 범위는 [69번 잔여 검수](../03_실행가이드/69_시연_및_검수.md#kpi-cint-remain-20261209--잔여-해석db-검수)를 따른다.

## API-CINT-STABILITY-20261209 · 총사용량 정정과 음성 중단 처리

상위: FR-047, FR-061~063, API-CINT-CONTEXT-01~04. 작성·변경 책임: 전다정 요청에 따른 Codex 구현, 2026-12-09. 기준 소스는 origin/main `463bc19`이며 이번 변경은 로컬 작업 브랜치에 있다.

- **API-CINT-STABILITY-01:** 직전 변경이 `소금 2g 더 넣었어`일 때 `아니, 총 50g이야`, `그거 총 50g으로 고쳐줘`, `총 오십 그램`은 해당 변경을 `operation=set, quantity=50, unit=g`로 정정한다. `그거 3g으로 고쳐줘`처럼 총량을 명시하지 않은 정정은 기존 추가/사용량 기준을 유지한다. 직전 대상이 유일할 때만 처리하고, 다른 재료의 질문이 대기 중이거나 가족 대상/교체 원재료 확인이 필요하면 이 단축 정정을 적용하지 않는다. 질문·음수·단위 누락·복수 수량·제외 기록에는 자동 적용하지 않는다. 개인 대상·다른 변경·사용 예정 상태는 유지한다. 모델 호출을 추가하지 않는다.
- **API-CINT-STABILITY-02:** 브라우저 오디오 track의 mute/ended 또는 취득 시 muted/ended 상태는 수신 중단으로 처리해 마이크·재생·타이머를 정리한다. 기존 화면의 중단 안내·누락 구간·초안 보존 경로를 사용하며 실패한 발화나 저장을 자동 재전송하지 않는다. 일시적인 mute에도 재연결이 필요할 수 있으므로 실제 기기 검수를 남긴다.
- **API-CINT-STABILITY-03:** 기존 연속 발화 제한 9초에 도달해 아직 침묵 경계가 없으면 잘린 녹음을 전사/조리 API에 보내지 않는다. 기존 초안을 유지하고 짧게 나눠 다시 말하도록 안내한다. 정상적인 침묵 대기는 제한 시간으로 종료하지 않는다. 이는 자동 요약·부분 발화 확정 기능이 아니다.
- **API-CINT-STABILITY-04:** 음성 요청별 타임아웃을 각각 소유한다. 요약 재생 중 끼어들기 후 이전 요청의 finally가 실행돼도 다음 요청의 타임아웃을 해제하지 않는다. 컨트롤러 종료 때는 남은 요청 타이머를 모두 정리한다. API 필드·인증·AI 1/6초 제한·모델/환경·최종 저장 확인 계약은 그대로다.

합성 및 실제 Chrome/합성 API 결과와 실기기 미검증 범위는 [69번 2026-12-09 검수](../03_실행가이드/69_시연_및_검수.md#kpi-cint-stability-20261209--음성-조리-로컬-수정검수)를 따른다.

## API-CINT-CONTEXT-01 · 직전 질문과 최근 문맥 연결(2026-12-08)

상위: AI-CINT-01~11, RET-CINT-03~04, 사용자 2026-12-08 보강 요청. `purpose: "change_tracking"` 전용 보강이며 아래 기존 guidance 계약과 구분한다.

| 필드 | 범위와 동작 |
| --- | --- |
| `state.conversation_context.pending_question` | `kind: quantity/member/replacement_source`와 재료·가족 ID. 종료 요약에서 한 번에 한 질문을 묻고 `3g`, 가족 이름, 원래 재료 이름을 이어 받는다. |
| `last_target` | 마지막 변경 대상의 재료·가족 ID. `그거 3g으로 고쳐줘`, `그건 취소해`를 해당 초안에만 적용한다. |
| `recent_turns` | 최근 사용자·안내 발화 합계 최대 6개, 항목당 최대 500자. 전체 대화 이력이 아니다. |
| `quantity_skipped` | 사용자가 양을 모른다고 답한 대상. 양은 null로 두고 반복 질문을 피한다. |

클라이언트는 반환된 state 전체를 다음 `/dialogue` 요청에 전달한다. `api_client.js`의 기존 왕복을 사용하므로 새 endpoint/DB 컬럼은 필요 없다. 문맥은 브라우저 메모리와 현재 요청에서만 사용하며 `/review`에는 capture만 전송한다. 확인 완료·대화 종료 때 문맥을 제거하고, 화면에서 수량·단위·재료별 적용 대상·대체 원재료를 수정하거나 변경을 삭제하면 문맥을 비운다. 로그아웃·가구 전환은 기존 전체 state 정리를 따른다. 새로고침 복구·원문 이력 조회는 제공하지 않는다.

**AI-CINT-CONTEXT-02 · 규칙 우선, 로컬 모델 선택 보강** — 명확한 발화와 직전 질문 답변은 로컬 규칙으로 처리한다. 달걀/계란은 별도 카탈로그 항목이 없을 때만 동의어로 연결한다. 여러 재료·수량, 생략·복합 정정 등은 `KINI_COOKING_LOCAL_AI=1`일 때 loopback Ollama에 제한된 JSON 해석을 요청한다. 입력은 현재 발화, 후보 재료, 이름·명시 별칭만 있는 참여자, 직전 질문·대상, 제한된 초안과 최근 6개 발화다. 건강 프로필·영양값은 넣지 않는다. 프롬프트는 `app/prompts/cooking_context.md`, 해석/검증은 `cooking_context_ai.py`, 문맥 관리는 `cooking_context.py`다.

모델 출력은 최대 4개 변경 제안이며 식별자는 서버 후보 참조만 허용한다. 수량은 해당 재료 구절의 실제 발화 숫자·단위와 일치해야 한다. 가족·정정 원대상·추가/제외·취소 근거를 재검증하고 알레르기/제한은 기존 로컬 규칙으로 다시 판단한다. 모델은 저장·식사 완료·영양·안전 결정을 실행하지 않는다. 불명확/오류/시간 초과는 기존 변경을 유지하고 재질문한다. 로컬 모델 미활성 상태에서도 직전 질문 기억은 동작하나 복잡한 문맥은 재질문한다.

**API-CINT-CONTEXT-04 · 실제 녹음에서 확인된 처리 오류 보완(2026-12-08)** — 상위 KPI-CINT-AUDIO19-01~03. `조리 끝났어`를 종료 요약 명령에 추가했다. 명시 단위와 함께 쓰인 한국어 수량을 해석하고, 단위 없는 수량은 재질문한다. 명확한 여러 재료·수량·사용 절과 직전 변경의 명시 가족 정정은 `cooking_context_parse.py`/`cooking_context.py`에서 로컬 처리한다. `아니, 소금 말고 설탕이었어`는 기존 수량을 유지하는 정정이다. 질문·대상 충돌·불명확한 단위·복수 수량 후보를 추정하지 않는다. 후속 보완은 `민수 거에만/것만`의 표준 구어체와 달걀·계란의 명시 개수 `하나/둘/셋/넷`도 처리한다. 미확인 재료의 단위나 질량을 추정하지 않는다. 현재 실제 음성 부분 결과·어휘 힌트 보완의 미검증 범위·사용자의 telemetry 연결 거절은 69번 KPI-CINT-AUDIO19-05~06을 따른다.

**API-CINT-CONTEXT-03 · 검증 구분** — 질문은 capture를 수정하지 않지만 최근 발화 문맥은 갱신한다. 원문 미포함 계약은 영속 capture/DB에 적용하며 change_tracking state에는 위 제한된 임시 발화가 포함된다. 최초 검사는 합성 응답 기준이며 실제 로컬 모델·브라우저 후속 결과와 실패 항목은 69번 KPI-CINT-CONTEXT-LIVE-01을 따른다. 운영 활성화는 수행하지 않았다.

**API-CINT-STATUS-01 · 최신 기준(2026-12-07)** — 상위 PRD USER-86~USER-94, REQ-04~REQ-06·REQ-09·REQ-20. 제품 동작·보관 경계는 [99번 인터뷰 확정 명세](99_조리음성_인터뷰_확정명세_2026-12-07.md)를 따른다. 아래 API-CINT-IMPL-01~04는 이번 코드 구현 계약이다. 기존 AI-COOK-001 이후 절의 기본 `guidance` 계약·당시 시험 결과는 이력과 호환 경로로 보존한다. 운영 배포·PostgreSQL 실제 함수·냉장고 실기 검증 완료를 뜻하지 않는다.

## API-CINT-IMPL-01 · 변경 기록 대화

상위: AI-CINT-01~11, UC-CINT-01, FR-043~FR-065. LG_KINI v2의 `POST /api/cooking-sessions/{uuid}/dialogue`에 `purpose: "change_tracking"`을 보낸다. 기본값 `guidance`는 기존 경로다. 가구 Bearer 인증과 세션 소속 검증을 공유하며 원문은 DB에 저장하지 않는다.

```json
{"request_id":"cook-start-1","purpose":"change_tracking","action":"start"}
```

이후에는 바로 앞 응답의 `state` 전체를 보낸다. `action`에는 기존 명령 외에 `confirm_review`, `connection_gap`을 추가했다. `utterance`에만 `text` 1~500자를 받는다. `state.mode`는 `listening/paused/reviewing/ended`, `state.capture`는 아래 구조다. 식별자는 v2의 불투명 ID이며 사용자가 보낸 재료·가족·참여자 ID는 서버가 현재 카탈로그와 추천 참여자로 재검증한다.

```json
{
  "phase":"review",
  "changes":[{
    "ingredient_id":"ingredient:salt","member_id":null,"operation":"add",
    "quantity":null,"unit":null,"planned":false,"target_unknown":false,
    "replacement_source_id":null,"replacement_source_unknown":false
  }],
  "participant_ids":["11111111-1111-4111-8111-111111111111"],
  "leftover_ratio":0,"leftover_declared":false,
  "missing_segments":0,"unresolved_ingredient":false
}
```

`phase`는 `cooking/review/confirmed`, `operation`은 `set/add/exclude`다. 변경은 최대 100개, 가족은 최대 8명, 수량은 0~10000이며 단위 없는 수량·NaN·중복 대상은 거절한다. 수량 미상은 `null`이다. `kg/L` 등 원입력 단위를 보존하고 근거 있는 환산만 사용한다. 사용 예정은 `planned`로 표시하며 조리 완료 시 확정한다. 교체할 원래 재료가 불분명하면 `replacement_source_unknown`으로 표시하고 저장 전에 확인한다.

응답은 기존 `answer/state/audio`와 `review_rows/ingredient_labels/requires_confirmation`을 반환한다. `complete`는 `effect: "review_usage"`, 명시 확인은 `effect: "save_cooking_review"`이며 **둘 다 대화 endpoint 자체의 저장 성공이 아니다**(`persisted:false`). 질문·제안은 변경 초안(capture)을 변경하지 않고, 변경에는 짧게 답한다. 최근 발화 문맥은 API-CINT-CONTEXT-01에 따라 갱신할 수 있다. 알레르기 판단은 `known_food_conflict` 로컬 규칙을 사용한다. 답변 근거가 부족하면 조리법 확인을 안내하며, guidance의 LLM은 기존 승인 단계 선택 범위를 사용하고, change_tracking의 추가 의미 해석은 AI-CINT-CONTEXT-02의 제한을 따른다.

**API-CINT-HELP-01 · 재료 변경 후 조리 질문** (상위 AI-CINT-03, AI-COOK-002-06, FR-046~FR-048. 2026-12-16 이원준/Codex)

조리 중 음성·텍스트 질문은 `change_tracking`에서 같은 경로로 처리한다. 알레르기·제한 및 식품 상태 확인을 우선한다. 변경한 분량을 물으면 현재 초안을 조회하고, 포장 두부 손질이나 간·농도에 관한 일반적인 질문에는 서버에 준비한 안내를 사용한다. 순서·불 세기 등은 레시피에서 근거를 찾고 변경 이력이 있으면 변경 전 단계임을 밝힌다. 근거가 모호하면 재료나 단계를 되묻는다. 선택적 로컬 모델은 조리 단계만 선택한다. 질문으로 변경 초안이나 대기 중인 수량 질문을 덮어쓰지 않으며 외부 AI 요청과 DB 저장을 추가하지 않는다.

변경 기록 대화의 재고 단위와 재료 이름은 사진을 제외한 동일한 재료 카탈로그를 참조한다. 조리 화면에서 대화 요청이 시간 초과되면 다시 시도할 수 있도록 안내하고, 마지막으로 받은 변경 초안은 유지한다.

## API-CINT-IMPL-02 · 조리 요약 저장

상위: UC-CINT-01-C/F/G, AI-CINT-09~10, NFR-032. `POST /api/cooking-sessions/{uuid}/review`:

```javascript
{
  request_id: crypto.randomUUID(),
  context_version: previousResponse.state.context_version,
  confirmed: true,
  capture: previousResponse.state.capture
}
```

`capture.phase`가 `review/confirmed`일 때만 허용한다. 현재 프로필·레시피·세션 revision으로 문맥 버전을 다시 계산한다. 가족별 사용 재료와 영양값은 서버가 다시 계산한다. 양 미상은 저장할 수 있지만 영향받는 영양과 재고 반영은 대기로 남긴다. 프로필의 평소 식사량 미설정·대상 미상·미해결 재료는 저장 전에 수정해야 한다. 예정 재료의 실제 사용 여부는 완료 전에 확인한다.

영양 계산은 추천 시점의 원본 레시피 1인분 영양과 가족별 배식량을 사용한다. 조리 전에 실제 재료·분량을 확인했거나 대체안을 확정한 세션은 당시 확정한 조리안의 1인분 영양을 사용한다. 재료 추가·제외·사용량 변경이 있으면 해당 재료의 확인된 중량 차이와 영양 기준을 반영한다. 남긴 비율은 조정 뒤 적용한다. 변경량이나 영양 근거가 부족한 항목은 계산 대기로 유지한다. 원문부터 ‘적당량’인 재료를 그대로 사용한 경우에는 원본 레시피 영양값에 포함된 것으로 처리하고 재고 차감은 사용량 확인을 기다린다.

선택한 가족의 평소 식사량이 비어 있으면 400 `cooking_review_servings_required`를 반환한다. 프로필·레시피·조리 세션이 바뀌어 문맥 버전이 달라지면 409 `cooking_review_context_changed`와 최신 요약을 확인하라는 안내를 반환한다.

200 응답은 `{status:"cooking_saved",review:{...},replayed:false}`다. `review`에는 참여자·가중치 스냅샷, `portions`, `usage`, `changes`, 잔량·누락 구간, `inventory_event_ids/inventory_pending`, 원요청 `request_key/payload_hash`가 있다. 같은 요청 ID와 본문 재전송은 기존 결과를 반환하며 다른 본문으로 덮어쓰지 않는다. 확인된 질량 또는 아래의 동일 단위 수량을 A의 기존 `kini_private.apply_inventory_event`로 한 번 처리한다. 이미 연결된 A 이벤트나 조리 시작 뒤 관련 미연결 출고가 있으면 재차 차감하지 않고 대조 대기로 표시한다. 식사 행은 아직 생성하지 않는다.

## API-CINT-IMPL-03 · 식사 완료와 결과 조회

상위: AI-CINT-12~14, AI-CINT-CALC-01~03. `POST /api/cooking-sessions/{uuid}/eat`:

```javascript
{request_id: crypto.randomUUID(), confirmed:true, eaten_at:new Date().toISOString()}
```

기존 방식(`defer_intake` 생략)은 조리 요약이 먼저 저장되어야 한다. 확인 당시 가중치·개인 재료·남긴 음식 기준으로 가족별 식사 행을 저장하고 `status:"completed"`로 전환한다. 식사 항목 UUID·6종 기본 영양 상태·단위·산출 근거는 기존 운영 `meal_snapshot` 계약을 공유하고, 식이섬유는 `additional_nutrition.fiber_g`에 보존한다. 201 응답은 `{status:"saved",record_ids:[...],replayed:false}`다. 같은 원요청 재전송은 기존 결과이며 재고 함수는 호출하지 않는다. 같은 날짜·끼니의 기존 식사와 충돌하면 새 중복 기록을 만들지 않는다. 수량·영양은 실측이 아닌 **프로필 기준 추정 섭취량**으로 표시한다.

기존 조리 식사의 목록·상세·영양 집계에서는 당시 레시피와 사용 재료가 일치하는 기록의 영양 대기 항목을 원본 레시피와 기록된 인분으로 추정한다. 현재 카탈로그 값 대신 당시 추천에 저장된 영양값을 사용하며 기존 저장값과 재고 원장은 보존한다. 식사 상세에 원본 기준 추정 또는 재료 변경 반영 근거를 표시한다.

`GET /api/cooking-sessions/{uuid}`는 `cooking_review/effective_ingredients`를 추가 반환한다. 응답 유실 뒤에는 `review.request_key` 또는 `review.meal_request_key/meal_record_ids`로 원요청 결과를 확인한다. 클라이언트는 결과 불명 요청의 본문·키를 고정하고, 사용자가 결과 확인·재시도를 눌렀을 때 GET을 먼저 수행한다. 자동 모델 재호출·쓰기 재전송은 없다. 저장한 요약은 기존 재료 수정·대체 적용·통합 `complete`로 덮어쓸 수 없다.

## API-CINT-IMPL-04 · 프로필·음성·보관

상위: AI-CINT-CALC-01, RET-CINT-01~06. 가족 생성 POST·수정 PATCH는 `habitual_servings`에 `0 < 값 <= 10`인 숫자를 받아 기존 `members.profile` JSON에 저장한다. **2026-12-08 사용자 결정 반영:** 기본값은 1인분이며 가족 관리의 추가·수정 화면에서 소수 인분까지 직접 설정한다. 신규 생성 시 필드 생략 또는 `null`은 1로 저장한다. PATCH에서 생략하면 기존 값을 보존하고, 기존 값도 누락·`null`이면 1을 저장한다. 명시적 `null`은 기본 1로 초기화한다. 기존 누락·`null`은 조회·조리 배분에도 1을 적용하되 조회만으로 DB를 쓰지 않는다. 이미 저장한 0.5 등 사용자 지정값과 과거 확정 스냅샷은 유지한다. 숫자가 아닌 값·0 이하·10 초과는 400으로 거절하고 화면에 오류를 안내한다. 별도 컬럼·테이블·권한 변경은 없다. 상세 JSON 매핑은 [56번](56_테이블정의서.md#tbl-cint-json-01--기존-json-필드-매핑)을 따른다.

냉장고 v2 화면은 `cooking_review.js`와 기존 `cooking_voice.js`를 연결한다. 버튼을 누를 때마다 한 번 듣기·음성/화면 수정·조리 완료와 이후 식사 기록을 지원한다. 전사/합성은 기존 인증된 로컬 음성 endpoint를 사용하며 긴 요약은 450자 이하로 분할한다. 외부 제공업체로 자동 전환하지 않는다. 오디오는 일시 처리하고 구조화 capture와 API-CINT-CONTEXT-01의 제한된 최근 발화 문맥을 같은 페이지 메모리에 유지한다. 로그아웃·종료는 마이크와 요청을 정리한다. 새로고침 후 미확정 초안 내구 복구는 제공하지 않는다. 추천 대화의 30일 보관·03:00 KST 삭제 예약 정책은 변경하지 않는다. 시험 결과와 실기 미검증 범위는 [69번](../03_실행가이드/69_시연_및_검수.md#kpi-cint-impl-01--2026-12-07-구현-검증)에 구분한다.

**SCR-CINT-REVIEW-01 · 조리 완료와 식사 기록 분리 (2026-12-17, 이원준/Codex)** — 상위 API-CINT-IMPL-02~04, SCR-COOK-01, SCR-INTAKE-01. v2 화면은 조리 시작 때의 참여자를 유지한다. 조리 중 음성·텍스트로 재료를 추가·제외·교체한다. **조리 완료** 버튼과 완료 발화는 마이크를 중지하고 같은 세션의 `review` 화면을 연다. 조리 시작 때 받은 초안이나 대화 중 수정한 초안을 사용한다. 이때 조리 기록 저장과 재고 차감은 발생하지 않는다.

**API-CINT-START-01 · 조리 시작 응답과 완료 화면** — 상위 SCR-CINT-REVIEW-01, API-CINT-IMPL-02~04. `POST /api/cooking-sessions`가 새 세션을 만들면 저장된 행과 해당 요청에서 검증한 자료로 `initial_dialogue`를 만든다. 응답에는 `cooking_session_id`, `context_version`, `mode=listening`, 참여자 ID와 빈 변경 내역을 담은 `capture`가 들어간다. 브라우저는 같은 활성 세션의 초안만 메모리에 유지한다. 완료 화면을 열거나 다시 열 때 추가 요청이 없다. 기존 세션 재조회나 이전 서버 응답에 초안이 없으면 기존 `/dialogue`의 `start`를 사용한다. 마이크는 사용자가 켤 때만 작동한다.

**API-CINT-START-02 · 재검증** — 상위 API-CINT-START-01, API-CINT-INTAKE-01. 식재료 전체 이름은 발화를 해석할 때 읽고 기존 변경 내역을 확인할 때는 연결된 재료만 조회한다. `/review`는 가구 권한과 조리 상태를 검사하고 최신 레시피·참여자·재고 단위로 버전을 다시 계산한다. 버전이 달라지면 저장과 재고 차감 전에 HTTP 409 `cooking_review_context_changed`를 반환한다. 화면에서 최신 정보로 다시 확인한 뒤 저장한다.

조리 완료 화면에는 시작 시 재료와 변경 내역을 표시한다. ‘소시지 2개 넣을게’라고 말했으면 수량 2와 단위 개를 채운다. 사용량과 재료별 적용 대상을 수정할 수 있다. **조리로 돌아가기**는 수정한 초안과 대화를 유지한다. **조리 기록 저장**에서만 `/review`를 호출한다. 서버는 `planned`를 해제하고 차감 가능 여부를 검사한다. 원래 수량을 모르는 재료에 추가량만 입력했다면 총량으로 간주하지 않는다. 응답 유실 시 같은 요청 키로 저장 결과를 확인한다. 저장 성공 시 홈으로 이동하며, 가족별 섭취 비율은 영양 관리에서 입력한다.

**SCR-CINT-AMOUNT-01 · 재료 사용량 비교 (2026-12-17)** — 상위 SCR-CINT-REVIEW-01, SCR-COOK-01. 같은 재료의 조리 시작 중량을 합산한 값이 비교 기준이다. 재료 선택만으로 변경을 저장하지 않는다. 총사용량을 입력하면 기존 중량과의 차이를, 추가량을 입력하면 기존 중량에 더한 결과와 증가량을 표시한다. g과 kg은 환산하지만 개수와 무게, 개인 몫과 전체 조리량은 직접 비교하지 않는다. 중량이 없는 항목은 미확인으로 표시한다. 비교 표시를 위해 서버에 새 요청을 보내지 않는다.

**API-CINT-INTAKE-01 · 조리 확정** — 상위 SCR-CINT-REVIEW-01, API-CINT-IMPL-02. `POST /api/cooking-sessions/{id}/review`의 기존 확인 본문에 `defer_intake:true`를 더한다. 조리 시점의 참여자와 전체 조리량을 보존하고 섭취량과 잔량은 확정하지 않는다. 추천 참여자 일부를 누락한 요청은 재고 차감 전에 400 `cooking_participants_changed`로 거절한다. 먹지 않은 가족은 식사 기록에서 0%로 입력한다. 기존 재고 이벤트와 중복되지 않고 잔량이 충분할 때, 공통 총사용량 또는 새 재료의 추가량은 입력한 개수 단위가 재고와 같으면 해당 단위로 한 번만 차감한다. 개인별 변경이 겹치거나 단위·총량이 불확실하면 임의 환산 차감을 하지 않는다.

**API-CINT-INTAKE-02 · 대기 조회와 식사 저장** — 상위 API-CINT-INTAKE-01, API-CINT-IMPL-03. `GET /api/reports/nutrition?period=week&include_history=1&include_pending=1`은 해당 가구의 미기록 조리를 `pending_cooking`에 최신순으로 반환한다. 날짜 필터는 확정 식사에 적용한다. 구성원 조회 시 그 사람이 참여한 요리만 반환한다. 대기 목록에는 세션 ID, 메뉴명, 조리일·끼니, 조리 인분, 가족별 배분 기준과 재료 변경을 포함한다. 조리 시작 시 재료(미계량 포함)와 비교해 새로 추가한 재료에는 `changes[].is_new=true`를 표시한다. 교체는 `replaces`로 구분한다. 확정 사용량을 g으로 알 수 없는 변경에는 `weight_unknown=true`를 표시한다. 모든 참여자의 확정 열량이 없을 때만 `energy_unavailable=true`를 반환한다. 이 표시값은 원래 `operation`이나 재고·영양 계산을 바꾸지 않는다. 대화 원문과 저장 요청 키는 반환하지 않는다.

`POST /api/cooking-sessions/{id}/eat`에 `request_id`, `confirmed:true`, `percentages`만 보낸다. 서버는 조리 확정 시 저장한 한국 날짜(`cooked_on`)와 추천 끼니(`meal_slot`)를 사용한다. 구버전 요청에 `eaten_at`이나 `meal_slot`이 포함되면 한국 날짜와 끼니가 일치하는지 확인하고, 다르면 400 `intake_schedule_locked`로 거절한다. 각 참여자의 `{member_id,percent}`를 한 번씩 전달하며 0~100 정수, 합계 1~100%를 허용한다. 공통 요리는 전체의 30%, 50%를 입력하면 각각 해당 비율만큼 재료와 영양을 기록하고 20%를 남긴다. 개인별 재료가 다르면 각자 배분량을 넘지 않는다. 0%인 사람은 식사 행을 만들지 않는다. 저장 후 대기에서 빠지고 재고는 다시 차감하지 않는다. 실제 운영 DB 및 물리 기기 검수는 [확인 필요].

**API-CINT-INTAKE-03 · 한 끼에 조리한 음식 추가 (2026-12-17, 이원준/Codex)** — 상위 API-CINT-INTAKE-01·02, SCR-INTAKE-01, FR-066~FR-077. 섭취량 입력 대기에서 0%를 초과한 구성원마다 가구·구성원·조리일·끼니가 일치하는 개인 식사 행을 확인한다. 없으면 생성하고, 확정한 끼니에는 조리 세션별로 `items`에 음식을 추가한다. 식사 ID와 기존 음식·식후 평가는 유지하고 `revision`과 저장 요청 키를 갱신한다. 결식으로 표시했던 끼니는 실제 섭취 입력 시 확정으로 바뀐다. 작성 중인 초안과 충돌하면 409로 전체 저장을 취소한다. 다른 끼니와 0%인 구성원의 기록은 변경하지 않는다.

음식별로 입력한 비율을 적용하고, 영양소별로 값이 있는 음식만 합산한다. 한 끼에 여러 음식이 있어도 해당 영양소의 비교 기준은 한 번만 적용한다. 이전 저장 요청의 결과는 조리 세션에 보존한 요청 키, `meal_payload_hash`, `meal_record_ids`와 실제 연결 상태로 확인한다. 동일한 조리 세션은 중복 추가하지 않는다. `/eat`에서는 재고를 추가로 차감하지 않는다. 외식 입력 및 기존 `defer_intake` 생략 경로의 중복 처리 규칙은 유지한다.

**API-CINT-MASS-01 · 조리 변경량과 영양 조회 (2026-12-17, 이원준/Codex)** — 상위 API-CINT-INTAKE-01·02, FR-067~068, FR-085~087. 조리 기록 저장 시 서버는 원래 레시피와 변경 재료의 ID로 영양 정보를 조회한다. 개수 등이 있으면 같은 질의에서 `public.ingredient_conversions`를 읽는다. 복합 식품의 하위 성분 검사가 필요한 경우 전체 성분 연결을 추가로 확인한다. 외부 AI를 호출하지 않는다.

- g·kg은 직접 입력량을 사용한다. 개수는 동일 재료·단위에 적용할 수 있는 단일 중량 기준이 있을 때 환산한다. 달걀의 ‘알’ 기준이 없으면 ‘개’를 조회한다. 부피를 임의로 g으로 바꾸지 않는다. 조건부 근거나 서로 다른 환산값만 있으면 보류한다.
- 소시지의 개당 DB 기준이 없을 때만 [Health Canada 식품 분량표 9](https://www.canada.ca/en/health-canada/services/food-nutrition/healthy-eating/nutrient-data/table-9-meat-poultry-nutrient-value-some-common-foods-2008.html)의 프랑크 1개 38g, 비엔나 3개 48g을 참고한다. 일반 소시지에는 프랑크의 분량을 가정해 화면에 기준을 밝힌다. 영양값은 선택된 재료 자체의 DB 값을 쓴다. 사용자가 총 g을 입력하면 해당 무게를 우선한다. 재고는 원래 확인된 단위로만 처리한다.
- `pending_cooking[].changes[].input_facts`는 사용자가 입력한 양에 대한 정보다. 환산 중량 `input_g`, 근거 `conversion_source`, 개수 등의 단위당 중량 `grams_per_unit`, 참고 품목 `reference_name`, 계산 가능한 `nutrition`만 제공한다. 변경 전후 차이와 개인별 섭취 영양은 별도로 계산한다. 화면에서 영양을 펼칠 때는 추가 조회가 없다.
- 새 조리는 확정 당시의 값을 보관한다. 이전 버전의 섭취 대기 건 중 원본 조리안과 수량이 남고 미확인 중량이 공통 신규 재료의 개수에만 해당하는 경우에 한해 대기 조회·식사 저장 시 누락값을 보완한다. 대기 조회는 읽기 전용이다. 완료된 식사와 재고 이력은 소급 변경하지 않는다.

## AI-COOK-001 · 근거와 구현 범위

상위 ID: REQ-04~REQ-05, REQ-08~REQ-10, REQ-20, REQ-25; UC-04; FR-043~FR-065, FR-156~FR-160, FR-166; SCR-COOK-01. 근거 문서는 `01_PRD_MVP.md`, `04_기능_비기능요구사항.md`, `03_유스케이스/유스케이스명세서.md`, `07_화면설계서.md`이다. 작성자 dajeong, 작성일 2026-12-01.

사용자 합의는 PRD의 USER-01~USER-08, USER-19, USER-31~USER-33, USER-47, USER-53을 따른다. 원본 보고서 파일은 현재 작업 폴더에서 확인하지 못했으므로 새로운 PP나 보고서 사실은 만들지 않는다. 이 문서는 선행 산출물에 따른 구현 계약이다.

구현 상태: 텍스트로 들어온 음성 전사문/화면 조작의 대화 처리 기반을 작성했다. STT·TTS 서버 설치, 마이크·재생 UI, 실기기 검수, 실제 운영 배포는 완료되지 않았다. 코드가 존재하는 것과 MC-03·MC-07 통과를 구분한다.

## API-COOK-001 · 인증 및 요청 계약

상위 ID: AI-COOK-001; FR-043~FR-048, FR-051, FR-137.

`POST /api/cooking-sessions/{session_id}/dialogue`

가구 Bearer 토큰이 필수다. 서버는 SQLite/ PostgreSQL 모드 모두 토큰의 가구와 조리 세션 소속을 확인한다. 계정 전용 토큰을 가구 토큰으로 사용하지 않는다. 완료된 조리 세션은 거절한다. 레시피·원본 단계·참여자·제한 조건은 요청으로 받지 않고 DB와 기존 승인 원본 연결에서 읽는다. 요청/응답을 로그나 공유 캐시에 저장하지 않으며 응답은 `Cache-Control: no-store`이다.

최초 사용자 시작 요청 예:

```json
{"request_id":"cook-start-1","action":"start"}
```

이후 요청 예 (`state`는 바로 앞 응답의 객체 전체):

```javascript
const body = {
  request_id: crypto.randomUUID(),
  action: "utterance",
  text: "두부 반 모만 쓸게",
  state: previousResponse.state,
};
```

`request_id`는 영문/숫자/밑줄/하이픈 1~80자다. `action`은 아래 값만 허용한다. `text`는 `utterance`일 때만 받으며 공백 제외 최소 1자, 최대 500자다. 불필요한 필드·원문 대화 이력·오디오·다른 가구 ID는 받지 않는다.

| ID | action | 처리 |
| --- | --- | --- |
| API-COOK-001-01 | start | 최초 시작. 새 대화는 state 없이 시작한다. 이미 종료한 state를 보내 자동으로 재개할 수 없다. |
| API-COOK-001-02 | utterance | STT 결과 또는 텍스트 보조 입력 한 건을 처리한다. 원문을 다음 state에 넣지 않는다. |
| API-COOK-001-03 | next / previous / repeat / details | 단계 이동·현재 단계 반복·현재 원본 단계 전체 표시. details가 원본보다 새로운 설명을 생성하지는 않는다. |
| API-COOK-001-04 | pause / resume / end | 일시정지·재개·종료를 구분한다. 종료는 조리 완료가 아니다. |
| API-COOK-001-05 | interrupt / silence | 출력 중단/침묵 이벤트. 단계·초안을 바꾸거나 모델을 호출하지 않는다. 침묵 응답은 비어 있다. |
| API-COOK-001-06 | complete | 실제 사용량 확인 패널을 열라는 effect만 반환한다. 차감·식사 저장은 하지 않는다. |

## API-COOK-002 · 응답과 임시 상태

상위 ID: API-COOK-001; FR-047, FR-051~FR-052, FR-056~FR-065, FR-073.

| ID | 필드 | 의미 |
| --- | --- | --- |
| API-COOK-002-01 | request_id / intent / answer | 요청 식별자·처리 의도·음성으로 읽을 안내. 빈 answer는 음성 합성을 호출하지 않는다. |
| API-COOK-002-02 | state | cooking_session_id, context_version, mode, step_index, draft, pending_ingredient_id만 포함한다. 원문 없음. |
| API-COOK-002-03 | state.mode | listening / paused / ended. 처리 중·말하는 중은 브라우저의 네트워크/재생 상태로 따로 표시한다. |
| API-COOK-002-04 | state.draft | ingredient_id, quantity, unit의 최종 사용 수량 초안. 개·모·통·봉·팩·장·알·송이·줄기·쪽 형식만 받으며 질량으로 환산하지 않는다. quantity=0은 제외 초안이다. 품목별 단위 적합성과 재고량 검증 완료를 뜻하지 않는다. |
| API-COOK-002-05 | state.context_version | 현재 조리 내용·원본 연결·대화에 필요한 제한 조건의 지문. 바뀌면 409이며 기존 초안은 화면에서 보존·대조하고 최신 문맥으로 명시적으로 다시 시작한다. |
| API-COOK-002-06 | effect | none / draft_updated / review_usage. 어떤 값도 이 API의 DB 저장 성공을 뜻하지 않는다. |
| API-COOK-002-07 | audio | stop_previous, listen, resume_commands_only, speak. paused도 재개 명령을 듣기 위해 listen=true이고 ended는 false다. |
| API-COOK-002-08 | sources / instructions_status | 서버가 승인 연결에서 조회한 원본 단계·출처. linked / unlinked / unavailable을 구분한다. 원본이 없으면 단계·숫자·순서를 지어내지 않는다. |
| API-COOK-002-09 | reason_code / requires_confirmation | 모호한 입력·안전 제한·사용량 확인 등 다음 행동이 필요한 상태. |
| API-COOK-002-10 | nutrition_status / persisted | 변경 후 pending이며 기존 확정 영양값을 재사용하지 않는다. persisted는 항상 false다. unchanged도 영양값 자체의 검증 완료를 뜻하지 않는다. |

state는 **브라우저 메모리의 미확정 초안**이다. 신뢰할 수 있는 저장 데이터·서명된 권한 증명으로 사용하지 않는다. 서버는 매 요청의 세션 소속과 초안 재료 ID·범위를 다시 검사한다. 기존 DB에 쓰지 않으며, 실제 저장/차감 API는 모든 값과 단위를 자체 재검증해야 한다. 가구 로그아웃·전환 시 메모리의 state와 원문을 지운다. 대화 종료 시 전사문·진행 중 요청과 마이크를 정리하되 구조화 변경 초안은 확인 화면에서 유지할 수 있다. 원문을 localStorage·IndexedDB 등에 저장하지 않는다.

이 API는 서버에 대화 세션을 영구 생성하거나 원문 이력을 저장하지 않는다. 같은 입력 state와 같은 명령의 재전송은 다음 단계 누적이나 사용량 누적을 일으키지 않는 순수 계산이다. request_id를 DB에 보관해 전역 중복 제거하는 기능은 아니다. 화면은 한 조리 대화당 요청을 직렬 처리하고 중단·종료·새 요청 이전의 늦은 응답을 적용하지 않아야 한다. 미확정 상태의 세션 간 이식은 session_id 검사로 거절한다.

## AI-COOK-002 · 해석·안전 경계

상위 ID: AI-COOK-001; FR-046~FR-048, FR-053~FR-055, FR-062~FR-065.

| ID | 지원/제한 | 동작 |
| --- | --- | --- |
| AI-COOK-002-01 | 명시적 제어 | 다음 단계·다시 설명·자세히·일시정지·다시 시작·대화 종료·조리 완료를 정확한 지원 표현으로 해석한다. ‘종료하지 마’ 같은 부분 문자열로 명령을 실행하지 않는다. |
| AI-COOK-002-02 | 사용량 초안 | ‘두부 반 모만 쓸게’, ‘버섯 두 개 넣을게’, ‘두부 빼줘’를 처리한다. 최종 수량을 대입하며 기존 수량에 더하지 않는다. ‘한 모 더’, 여러 재료/수량, 부정·조건·질문·g 입력은 임의 반영하지 않는다. |
| AI-COOK-002-03 | 부분 재질문 | ‘두부 줄일게’ → 두부의 최종 수량/단위만 질문 → ‘반 모요’로 해당 항목을 채운다. ‘변경 취소’는 확인 중 대상만 지운다. 이미 반영한 초안의 되돌리기는 화면 수정으로 연결한다. |
| AI-COOK-002-04 | 가족 제한 | 기존 참여자 알레르기·제외 재료와 충돌하는 사용량 변경은 거절한다. 개수 초안으로 검증할 수 없는 나트륨 제한이나 미지원 건강 제한은 보수적으로 변경을 보류한다. 이는 사용 가능·알레르기 안전 판정 기능 전체의 완료가 아니다. |
| AI-COOK-002-05 | 대체안 | 검토·가족 조건 검증이 연결된 대체안 저장소가 없어 현재 후보 없음으로 안내한다. LLM이 대체 재료를 생성·선택·적용하지 않는다. FR-053~FR-054 완료는 후속 연결 작업이다. |
| AI-COOK-002-06 | 원본 조리법 | 변경 전 원본은 단계 안내·반복·상세에서 출처를 함께 제공한다. 이미 DB 재료량/종류가 원본 인분 기준과 다르거나 변경 초안이 있으면 ‘변경 전 원본’으로 표시하고 변경 후 질문의 적용 가능성을 확정하지 않는다. |
| AI-COOK-002-07 | 선택적 로컬 AI | `KINI_COOKING_LOCAL_AI=1`일 때만 기존 loopback Ollama에 질문과 승인 원본 단계를 보내 답이 있는 단계 번호를 고르게 한다. 모델 자유 응답은 사용하지 않고 선택된 원본 텍스트만 반환한다. 기본은 꺼짐이며 명시적 제어·초안 해석은 AI 없이도 동작한다. |
| AI-COOK-002-08 | AI 실패 | 로컬 AI 접속 1초·읽기 3초 제한, HTTP redirect·환경 프록시 사용 금지, loopback 외 전송 금지, 자동 재시도 없음. 실패·잘못된 인덱스는 근거 없음으로 안내하고 초안을 유지한다. B 실행기의 전체 요청 deadline도 적용된다. requests의 읽기 제한을 STT부터 TTS까지 전체 5초 달성 증거로 해석하지 않는다. |

자유 질문의 모든 표현을 이해하는 범용 조리 비서는 아니다. 모델은 원본 근거 선택에만 사용하므로 실제 선택 정확도는 최종 검수 대상이다. 안전·상태·변경·대체 판단은 모델에 위임하지 않는다. 기존 추천 OpenAI 경로·개인정보 allowlist·비용 설정은 변경하지 않았으며 이 구현은 외부 유료 AI를 호출하지 않는다.

## API-COOK-003 · 오류 계약

상위 ID: API-COOK-001~API-COOK-002; FR-062~FR-063, FR-137.

| ID | HTTP / code | 다음 동작 |
| --- | --- | --- |
| API-COOK-003-01 | 400 / invalid_dialogue_request | 잘못된 action·state·단위·숫자·필드를 수정한다. 원문을 오류에 그대로 반사하지 않는다. |
| API-COOK-003-02 | 401 | 로그인 만료. 마이크 수신을 중단하고 같은 가구로 재로그인한다. |
| API-COOK-003-03 | 403 | 다른 가구/없는 세션 접근 거절. 타 가구 초안을 노출하지 않는다. |
| API-COOK-003-04 | 409 / dialogue_context_changed | 화면에서 기존 초안과 최신 조리 내용을 확인한 뒤 state 없는 start로 새 문맥을 시작한다. 자동 병합·자동 재시작하지 않는다. |
| API-COOK-003-05 | 409 / cooking_not_active | 완료된 조리에 대화를 적용하지 않는다. |
| API-COOK-003-06 | B 실행기 503/504 | 기존 실행기의 busy/deadline 계약을 따른다. 상태 보존·화면 보조 입력·사용자 선택 재시도이며 자동 반복하지 않는다. |

## SCR-COOK-002 · 원준 님 연결 작업

상위 ID: SCR-COOK-01; API-COOK-001~API-COOK-003; FR-043~FR-045, FR-050~FR-052, FR-056~FR-062.

| ID | 작업 | 완료 확인 |
| --- | --- | --- |
| SCR-COOK-002-01 | 마이크 한 번 누르기→권한 확인→한 번 녹음→마이크 닫기→전사문 처리 | 다음 발화에도 버튼을 누른다. 조리 대화가 준비되지 않은 경우에만 start로 초기화한다. 권한 거부 시 보조 입력을 안내한다. |
| SCR-COOK-002-02 | 듣기·처리·말하기·재개 대기·종료 표시 및 answer의 TTS 재생 | 빈 answer는 합성하지 않음. 자막/화면 안내 병행. |
| SCR-COOK-002-03 | 재생 중 마이크 버튼을 누르면 로컬 재생 중단 후 한 번 듣기 | 주변 소리나 기기의 안내 음성으로 재생이 끊기거나 녹음이 시작되지 않는지 검수한다. |
| SCR-COOK-002-04 | 상태 보존·요청 직렬화·늦은 응답 무시 | 새로 시작/종료 후 과거 응답으로 마이크 재개·단계/초안 덮어쓰기 없음. 종료는 API 응답을 기다리지 않고 로컬에서 수신/재생/대기 요청을 정리하며 서버 오류·409여도 마이크를 계속 켜 두지 않음. |
| SCR-COOK-002-05 | review_usage→개수 사용량 확인 패널 | 기존 g 기반 complete API에 개수를 quantity_g로 보내지 않음. 최종 차감 API 연결은 재웅 님과 조율. |

## API-COOK-004 · 재웅 님 연결 작업

상위 ID: API-COOK-001~API-COOK-003; WORK-02, WORK-04~WORK-08 (`데이터_코드_확인결과.md`); FR-049, FR-053~FR-055, FR-156~FR-160.

| ID | 작업 | 완료 확인 |
| --- | --- | --- |
| API-COOK-004-01 | STT·TTS 설치/분리 실행·인증·음성 임시 파일 정리 | 이 대화 API의 text/answer를 연결. 기존 `app.main`의 무인증 레거시 음성 경로를 운영용으로 그대로 노출하지 않음. |
| API-COOK-004-02 | 음성 파일 형식·길이·용량 제한, 합성 결과 수명·접근권한, 취소/오류 계약 | 원준 님과 합의 후 음성 endpoint 확정. 이 문서는 새 STT/TTS URL을 확정한 것이 아님. |
| API-COOK-004-03 | 서버의 개수·부분 수량 저장/최종 확인 차감과 기존 g 경로 분리 | 초안의 품목별 단위 적합성·재고량·중복 방지 재검증. quantity_g 환산 금지. |
| API-COOK-004-04 | 초기 지원 메뉴의 승인 조리법·인분·단위 연결과 대체 후보 근거 제공 | 원본 미연결일 때 빈 근거 유지. 대체안은 가족 조건 재검증 전 적용하지 않음. |
| API-COOK-004-05 | PostgreSQL·기존 서비스 영향·별도 preview 배포 검증 | 단계별 메모리·지연·인증·가구 격리·실제 음성 왕복 확인. 운영 반영 및 복구 절차 기록. |

## KPI-COOK-001 · 검증과 한계

상위 ID: AI-COOK-001~AI-COOK-002; API-COOK-001~API-COOK-004; KPI-03, KPI-08~KPI-09; NFR-001, NFR-016, NFR-021, NFR-024.

검사 파일: `tests/test_cooking_dialogue.py`, `tests/test_cooking_dialogue_ai.py`. 모델 응답은 모의이며 실제 Ollama·유료 AI·운영 DB에 호출하지 않는다. Flask 테스트 클라이언트와 B 실행기 자식 프로세스 경계를 검사하며 브라우저·실제 음성·PostgreSQL·실제 네트워크 검증과 구분한다.

2026-12-01 실행 기록:

- 새 대화·로컬 AI 선택기와 기존 조리·잔여 기능·B 실행기 회귀 검사 73개 통과. 이후 셀프 리뷰에서 프록시 차단 검사와 초안 미저장·문맥 변경 거절 검사를 보완하고 새 기능 검사 33개가 통과했다. 이 수치는 서로 중복되므로 합산하지 않는다.
- 최종 질문 표현 회귀를 추가한 후 새 기능 검사 34개 통과(4.53초). 위 33개를 포함하며 최종 상태의 신규 기능 검사 결과다. 모델 호출/실기기 성능 수치가 아니다.
- 셀프 리뷰: 키/비밀번호 추가 없음, 외부 AI 전송 없음, 입력 길이·형식·세션 소속 검사, 원본 미연결·AI 실패 대안, 개수→g 변환/재고·섭취 저장 없음, 관련 API/팀 연결 문서 동시 작성 확인. `git diff --check` 통과, 새 코드·검사·문서의 충돌 표식 없음. 독립 동료 리뷰와 실제 PostgreSQL 검증은 미실시다.

아직 완료되지 않은 범위: STT/TTS 설치·음성 전체 응답 p95 5초·끼어들기 p95 0.5초·지원 발화 해석 정확도·자유 질문 원본 선택 정확도·원본 미연결 메뉴 보완·검토 대체안·개수 차감/섭취 분리·실기기 통합. 숫자는 선행 문서의 목표이며 이번 코드 검사 통과를 목표 달성으로 표시하지 않는다.

## AI-COOK-003 · 사람이 결정/조율할 것

상위 ID: API-COOK-004; PRD USER-16, UNC-10~UNC-12. 기존 제품 정책을 재질문하는 항목이 아니라 이번 사용자 요청에 따른 구현 역할·연결 준비다.

| ID | 항목 |
| --- | --- |
| AI-COOK-003-01 | [먼저 결정] 재웅·원준 님이 STT/TTS 요청·응답·오디오 형식·취소·결과 수명을 맞춘다. 대화 text/answer/state 계약과 별도다. |
| AI-COOK-003-02 | [먼저 결정] 재웅 님이 실제 품목별 지원 개수 단위와 최종 차감 API 계약을 연결한다. 현재 대화 초안은 실제 저장/차감 경로가 아니다. |
| AI-COOK-003-03 | 초기 메뉴의 조리법 승인 연결·대체 후보 근거는 데이터 담당과 확인한다. 이름 유사성이나 LLM 생성으로 채우지 않는다. |
| AI-COOK-003-04 | 다정 님은 지원 발화·안전 경계·실제 통합 검수를 주도한다. 로컬 AI 옵션의 운영 활성화는 자원/선택 정확도 확인 후 진행한다. |
| AI-COOK-003-05 | AGENTS.md에 따라 변경 요약 확인 후 커밋·push한다. 현재 서버 배포·커밋·push는 이 구현만으로 수행하지 않는다. |

## API-COOK-005 · 실제 서버 배포 기록 — 2026-12-01

상위 ID: API-COOK-001~API-COOK-004, KPI-COOK-001. 이 절은 앞의 구현 시점 상태보다 나중의 실행 기록이다. 앞의 ‘PostgreSQL·실제 네트워크 미검증’은 아래 확인 범위에 한해 갱신하며, 음성·마이크·실기기 미검증은 유지한다. 사용자 후속 요청으로 PR 생성·main 병합·서버 배포를 수행했다.

| ID | 실행 항목 | 확인 결과 |
| --- | --- | --- |
| API-COOK-005-01 | GitHub | PR #58을 템플릿에 맞춰 작성하고 셀프 리뷰·충돌 없음·GitHub mergeable=clean을 확인했다. 등록된 check run·workflow·commit status는 0개라 자동 CI 통과로 표현하지 않는다. main 병합 커밋은 `aa53362e6383bcda4b163110269cabe728d3df75`, 기능 원본은 `c518347e26699e9da9cf5614dce75a8d2f64a884`다. |
| API-COOK-005-02 | 배포 원본 | 기존 `test-unlimited-20261201-005000`을 복사하고, 검토된 대화 모듈 3개와 app/main.py·app/b_runtime.py를 반영했다. 운영 두 파일은 정규화한 소스 비교에서 이번 기능 외 차이가 없었다. 기존 설정·추가 파일·DB를 main 전체 파일로 덮어쓰지 않았다. |
| API-COOK-005-03 | 서버 릴리스 | `/opt/kini-b/releases/cooking-dialogue-20261201-aa53362`. `DEPLOYMENT_MANIFEST.json`에 부모 릴리스·병합 커밋·실제 파일 SHA256을 기록하고 운영 전 전부 대조했다. Git main 전체와 바이트가 같다는 뜻은 아니며 아래 이미 적용된 migration 원본을 포함한다. |
| API-COOK-005-04 | 이미 적용된 DB 이력 | 최초 미리보기 시작 검사가 `015_mvp_data_foundation` 이력 불일치로 거절됐다. DB에는 이미 적용돼 있으나 기존 배포 파일에는 없었다. `feat/jaewoong/mvp-data-foundation`의 `6fda84a`에서 원본 SQL을 가져와 새 릴리스·복구용 릴리스에 포함하고 출처·지문을 manifest에 기록했다. SQL 재실행·migration 이력 수정·스키마/권한 변경은 하지 않았다. 정확한 15개 이력 대조·TLS·제한 역할 검사가 통과했다. 이 조치는 해당 팀원 브랜치 전체의 main 병합을 뜻하지 않는다. |
| API-COOK-005-05 | 미리보기 | 기존 운영 서비스는 유지하고 별도 `kini-dialogue-preview`, loopback 5102에서 실제 제한 앱 역할·PostgreSQL로 검증했다. 로컬 대화 AI 옵션은 꺼 두었고 유료 외부 AI 호출은 0회다. readiness의 기존 로컬 개인정보 검사만 사용했다. |
| API-COOK-005-06 | 배포·복구 | 첫 교체 직후 readiness가 전체 deadline을 초과해 자동 복구했다. 이전 코드에서도 동일 504가 재현됐고 DB 시작 검사는 통과했다. 기존 로컬 개인정보 검사 모델을 합성 payload로 한 번 예열한 뒤 이전 코드 readiness 200을 확인하고 재교체했다. 새 코드도 live·ready 200이다. 검사 생략·fake 전환·제한 시간 변경은 하지 않았다. 이후 모델 cold 상태의 시간 초과 가능성까지 해결했다고 주장하지 않는다. |
| API-COOK-005-07 | 복구 위치 | 실제 교체 전 원본은 `test-unlimited-20261201-005000`으로 보존했다. 현재 DB 이력으로 시작 가능한 복구 대상은 `/opt/kini-b/releases/pre-dialogue-20261201-db015`이며 시작 검사를 통과했다. 관리자 전용 `/etc/kini-b/cooking-dialogue-20261201-rollback.json`에 경로·시도·결과를 기록했다. DB rollback은 없다. |

## KPI-COOK-002 · 실제 PostgreSQL·HTTPS 확인

상위 ID: API-COOK-005; KPI-COOK-001; NFR-003, NFR-007, NFR-024. 앞 절의 로컬 검사 수와 아래 HTTP 요청 수는 서로 다른 단위이며 합산하지 않는다.

- 미리보기 실제 HTTP 검사 20건 통과: live/ready, 가구 로그인·로그아웃, 시작, 일시정지 중 변경 무시, 재개, 침묵, 끼어들기, 모호 수량 재질문, 사용량 질문의 오반영 방지, 한글 재료 제외 초안, 사용량 확인으로 이동, 종료 후 음성 재개 방지, 클라이언트 원본 주입 거절, 다른 세션 state 거절, 완료 조리 거절을 확인했다. 기존 보호된 합성 가구의 활성/완료 조리만 사용했고 추천·신규 조리·실제 사용자 데이터를 생성하지 않았다.
- 검사 전후 합성 가구 재고·조리 내용/상태·식사 기록의 지문이 동일했다. 로그인/로그아웃으로 인증 세션 이력은 생성·무효화되며 이를 ‘DB 쓰기 전체 0회’로 표현하지 않는다. 원문은 응답 state에 없고 외부 유료 AI는 0회다.
- Windows 표준입력 파이프에서 한글 검증 문구가 물음표로 바뀐 실패를 확인하고, UTF-8 파일 전송으로 바로잡아 같은 검사를 통과했다. 이 실패를 앱의 한글 해석 오류로 집계하지 않는다.
- 다정 PC의 실제 Tailscale HTTPS에서 `/fridge` 200과 새 대화 API의 무인증 401을 확인했다. 서버 자체는 해당 MagicDNS 이름을 조회하지 못해, 서버 내부 HTTPS 검사에는 검증 프로세스에서만 알려진 Tailscale IP를 지정한다. 원래 HTTPS 호스트명과 TLS 인증서 검증은 유지하며 시스템 DNS나 인증 검증을 변경하지 않는다.
- 운영 HTTPS에서도 동일한 인증 시나리오 20건 통과, 합성 재고·조리·식사 지문 동일을 확인했다. 앞의 미리보기 요청과 중복된 시나리오이며 고유 검수 사례 40개로 합산하지 않는다. 서버 내부 검사는 검증 프로세스의 DNS 지정과 정상 TLS 검증을 사용했다. 결과는 관리자 전용 `/etc/kini-b/cooking-dialogue-preview-result.json`, `/etc/kini-b/cooking-dialogue-live-result.json`에 저장했다. 유료 외부 AI 호출은 0회다.
- 마이크·STT·TTS·재생 중 끼어들기·화면 대화 상태 연결은 이번 서버 API 배포에 포함하지 않는다. 냉장고 화면이 200이라는 사실을 해당 음성 UI 구현 완료로 표시하지 않는다. 실제 기기·음성 응답 성능·대체안·개수 최종 차감은 기존 담당별 후속 작업이다.

**AI-COOK-003-06 · 사람이 결정/조율할 것 갱신** — 상위 ID: AI-COOK-003-01~05. PR·main 병합과 대화 API 배포는 승인받아 수행했으며, 새 제품 정책 결정은 없다. 재웅·원준 님의 STT/TTS 형식·취소·결과 수명과 품목별 단위/최종 차감 계약은 계속 [먼저 결정] 연결 항목이다. 모델 cold 상태·실제 음성 성능은 운영·최종 검수 대상으로 유지한다.

**API-COOK-006 · 자연어 후속 확장** — 상위 ID: API-COOK-001~005. 사용자의 AI 재활성화·자연어 확장 요청에 따른 최신 계약은 [09_자연어대화_운영연결_및_추천데이터_확인.md](../04_작업기록/78_AI_추천_검증기록.md#source-0dbd7d5207)를 따른다. 새 state.pending_ai_change와 confirm_change/reject_change, 확인된 품목 단위 검사, 기존 질문 화면의 dialogue 연결을 추가한다. 이 문서 앞부분의 ‘기본 비활성·원본 단계 선택만’은 최초 구현 시점 기록이며 최신 운영 활성화/해석 범위는 후속 문서에서 구분한다. 공개 레시피 전체의 추천 연결과 실제 음성 UI 완성은 별개다.

## API-CINT-INT-01 · 후속 계약과 보관 대조

상위: API-COOK-001~006, 99번 API-CINT-GAP-01·NFR-CINT-RET-01, FR-043~FR-049·FR-060~FR-074·FR-166.

| ID | 영역 | 인터뷰 기준 후속 계약 |
| --- | --- | --- |
| API-CINT-INT-01-A | 발화 | 질문/제안과 사용/사용예정/정정을 구분한다. 사용예정은 실제 사용 확인 전이며 양 미상·가족 대상 미상은 종료 확인 항목으로 유지한다. 재료 인식 실패는 즉시 질문, 등록 알레르기는 즉시 로컬 규칙 경고다. |
| API-CINT-INT-01-B | 상태 | 조리 완료는 전체 요약·정정·확정용 청취로 전환한다. 조리 저장과 ‘먹었어’/식사 완료를 분리한다. 기존 ended/listening/paused만으로 새 상태 계약이 충족됐다고 보지 않는다. |
| API-CINT-INT-01-C | 쓰기 | 미확정 변경으로 차감/섭취를 쓰지 않는다. 확정 수량은 A에서 한 번만 차감하고 B는 연결 소비 내역을 사용한다. 양 미상은 조리 기록을 저장하되 해당 자동 차감/영양은 대기로 둔다. 동일 요청·정정 버전·결과 조회·재시도를 멱등 처리한다. |
| API-CINT-INT-01-D | 추정량 | 집밥에 한해 추천 참여자의 당시 프로필 가중치·총량·남긴 양·개인별 재료 차이를 사용한다. 식사 완료 때 프로필 기준 추정량으로 표시/저장하고 매번 실제 개인량을 묻지 않는다. |
| API-CINT-INT-01-E | 수신 복구 | 같은 화면/세션 초안을 보존하고 연결/마이크 중단을 즉시 알린다. 권한·연결 회복 후 청취를 이어가되 누락 구간을 표시하고 실패 쓰기/모델을 자동 재전송하지 않는다. 새로고침 뒤 초안 내구 복구는 추가하지 않는다. |
| API-CINT-INT-01-F | 보관 | 조리 원문은 종료 요약 확인까지 메모리 임시 사용하고 확인 완료·취소·로그아웃·가구 전환 때 정리한다. 추천 원문 30일은 96번 전용이며 purpose=recommendation에 조리 발화를 넣지 않는다. 원음·프롬프트·본문은 로그/공유 캐시에 남기지 않는다. |

**API-CINT-INT-02 · 미변경·인수 범위** — 상위 API-CINT-INT-01-A~F, NFR-032. 이번 커밋은 기존 API 경로·Pydantic·SQL·권한·배포 설정을 변경하지 않는다. 새로운 요청 필드·상태·DB 스냅샷·동시성 계약은 99번 GAP-CINT-01~05에 따라 구현 시 담당별 대조가 필요하다. 기존 시간 제한·검증 레시피/보조 입력 대안·가구 권한 검사는 유지한다. 과거 코드/HTTP 테스트 통과를 이번 인터뷰 기능 통과로 재사용하지 않는다.


## API-CINT-ASR-GUARD-01 — 반복 전사·검토된 재료 표기 처리

근거: KPI-CINT-AUDIO19-20. 로컬 STT는 기존 신뢰도 검사에 더해 깨진 문자와 지배적인 연속 반복 패턴을 발화 전체 거부로 처리한다. 일부 단어를 제거하고 나머지를 실행하지 않으며 사용자에게 재발화를 요청한다. 검토된 단어 경계의 식재료 오인식 표기1개는 정규화하되 숫자·부정·복합명을 보존한다. 이 보정으로 카탈로그ID·알레르기·양·저장 여부를 결정하지 않는다. 기존 입력 길이·로컬 모델·VAD·시간 제한은 유지한다. 세부 검수·제한은69번 KPI-CINT-AUDIO19-20을 따른다. 원문 대화의 보관 범위 확장은 없다.


## API-CINT-CONTEXT-04 · 모델 실패의 원자적 보류(2026-12-08)

상위: API-CINT-CONTEXT-01~03, 99번 DEC-CINT-CONTEXT-20261208. 다중 재료 record 제안이 명시한 재료 일부만 포함하거나, 더/추가 발언을 set으로 바꾸면 전체 제안을 거부한다. 수량·단위·ID·가족·안전 검증과 1/6초 timeout은 유지한다. 입력 4,000자·num_ctx4096·num_predict220으로 범위를 줄이고 초과·불완전 출력은 기존 초안을 보존하며 재질문한다. 인터페이스 변경은 없으며 임시 conversation_context는 확정 capture나 DB에 저장하지 않는다. 최신 main의 식사량 입력·요약 편집 화면에서도 수동 편집 때 임시 문맥을 초기화한다. 실제 모델의 활성화 판단과 검증 한계는 69번 KPI-CINT-LOCAL-MODEL-20261208을 따른다.

## API-PRE-SUB-01 · 조리 전 대체 확정 API (2026-12-08)

상위: FR-029-SUB-01~09, SCR-PRE-SUB-01~07, REQ-03·REQ-04. 운영 `lg_kini_v2` 계약에 추가한다. 일반/미리보기 모두 알려진 알레르기 가족이라는 이유로 전체 메뉴를 차단하지 않으며, 실제 충돌 메뉴의 원본 시작만 차단한다.

| ID | 경로/입력 | 결과 |
| --- | --- | --- |
| API-PRE-SUB-02 | `POST /api/recommendations/{request_id}/pre-cooking-substitutions`; `recipe_id`, `source_ingredient_id`, 선택 `stage`·`work_token`·`planned_servings` | cache → suggest → verify → inspect → assess(세부 API-PREP-07). cache는 검토 목록/검증 캐시를 먼저 조회한다. 진행 중은 `research_required`·`next_stage`·`work_token`, 외부 전용 문서는 별도 `review_materials`이며 선택 불가다. 완료는 `substitutions_available` 또는 `no_verified_substitution`, 외부/검사/캐시 실패는 `substitution_unavailable`이다. 후보는 `{name, selection_token}`만 반환한다. |
| API-PRE-SUB-03 | 위 경로에 `/preview`; `recipe_id`, `selection_token`, 선택 `planned_servings` | 확인 미완료는 API-PREP-05의 `preparation_required`; 확인 완료는 `substitution_preview`, `ingredients`, `planned_servings`, `steps`, `nutrition_per_serving`, `confirmation_token`. 변경 전체 구성을 다시 검사한다. |
| API-PRE-SUB-04 | 기존 `POST /api/cooking-sessions`; `recommendation_request_id`, `recipe_id`, `confirmed:true`, `confirmation_token` | 계정 잠금 안에서 확인 토큰·최신 조건·최종 구성을 검사하고 단일 세션 생성. 같은 토큰 재요청은 기존 세션을 반환한다. 브라우저가 재료·영양·단계를 지정하는 입력은 받지 않는다. |
| API-PRE-SUB-05 | 기존 조리 세션 조회 및 dialogue | 변경안 세션은 확정한 `steps`를 제공한다. 클라이언트 조리 순서와 서버 음성 문맥이 같은 스냅샷을 사용한다. 이후 재료/중량이 달라져 단계의 근거를 잃으면 이전 단계를 검증된 변경안으로 재사용하지 않는다. |

**API-PRE-SUB-09 · 가족별 원본 대상 (2026-12-15)** — 상위 API-PRE-SUB-04, SCR-PRE-SUB-08. 조리 시작 요청에 선택 `original_member_ids`를 허용한다. 확인된 대체안 토큰과 함께 전달하며 선택 가족의 진부분집합만 지정할 수 있다. 지정 가족에게는 원본 재료·조리법을, 나머지에는 확인된 대체안을 배정한다. 서버는 원본 대상의 알레르기·섭취 제한과 전체 재고를 다시 검사하고, 구성원 선택을 재전송 식별자에 묶는다. 응답 `family_plans`에는 가족별 재료 g·조리 단계가 포함된다. 종료 요약은 서버 보관 확정안을 적용해 가족별 식사 재료와 영양을 저장한다. 원본 대상 없이 요청하면 기존 단일 변경 레시피 계약이다.

**API-PRE-SUB-10 · 원본 재료 조건이 있는 가족별 메뉴 변경 (2026-12-15)** — 상위 API-PRE-SUB-09, FR-029-SUB-01~08. 검증된 `menu_alternative`가 원본의 필수·주재료를 제거한 경우, 미리보기의 `requires_original_member`가 참이다. 이때 원본을 먹을 가족을 최소 한 명 지정해야 조리 시작을 허용한다. 서버는 원본 대상의 알레르기·섭취 제한을 별도로 검사하고 나머지 가족의 변경안도 다시 검사한다. 일반 대체안의 필수 재료 검사는 완화하지 않는다. 추천 대화의 메뉴명 끝에 붙은 ‘메뉴로/요리로’는 조리법 검색 전에 제거하고, 재료 조건 ‘땅콩’은 명시된 ‘땅콩버터’ 재료와 연결한다. 다른 재료의 부분 문자열 일치는 허용하지 않는다.

**API-PRE-SUB-11 · 알레르기 검토 전용 추천의 대체 조회 (2026-12-15)** — 상위 API-PRE-SUB-02, API-PRE-SUB-10. 안전 원본 메뉴가 없는 `no_safe_recommendation` 결과에도 저장된 알레르기 검토 후보가 있다면 조리 전 대체 조회·미리보기에 진입한다. 후보가 현재 추천의 구성원·공개 레시피 참조와 일치하는지 다시 확인한다. 원본 조리 시작 제한과 가족별 최종 안전 검사는 그대로 적용한다.

**AI-PRE-SUB-01 · 역할 분리:** OpenAI는 요리 역할·조리 방식·식감의 후보/비교 의견과 정확한 근거 인용만 제안한다. 새 `StrictModel` 허용 필드, 기존 `inspect_payload`와 로컬 Ollama 검사를 통과한 공개 요리명·재료명·단계·검색 발췌만 전송한다. 가족 원본·개인 ID·질환·알레르기 목록·자유 입력은 전송하지 않는다. Tavily 검색어는 공개 요리/원재료/후보와 고정 조리 검색 문구뿐이다. 서버가 실제 제한 검사·영양 계산·최종 허용을 담당한다.

**AI-PRE-SUB-01-A · 공개 조리 단계 검사 지침 (2026-12-15)** — 상위 AI-PRE-SUB-01. 공개 레시피의 `pre-cooking-public-v1` 프레임만 조리 명령문을 데이터로 분류하는 전용 개인정보 검사 지침을 사용한다. 실제 단계의 원문 전체와 검색 발췌는 필수 로컬 검사에 계속 전달하며 개인정보·비밀값·개인 질환·주소는 거부한다. 일반 추천·가족 프로필 검사의 기존 지침은 유지한다. 공개 프레임 승인만으로 대체재·영양·알레르기 최종 승인을 내리지 않는다.

**AI-PRE-SUB-02 · 재사용과 검증:** 기존 `reviewed_pairs`, `PublicEvidenceCache`, Tavily `_search`, `reserve_search`, LangChain `_invoke` 및 OpenAI 호출 예산을 재사용한다. 검토 목록의 선택 `pre_cooking` 필드는 `variant_recipe_id`, `assessment`, `sources`다. 기존 필드만 있는 항목을 조리 전 적용 가능한 검토 근거로 승격하지 않는다. 검색 결과/AI 출력은 목록에 자동 추가하지 않는다. 검증 캐시는 공개 원본 레시피·변경 레시피·검증 코드/스키마/모델 정책 해시와 묶고, 읽을 때 인용·URL·현재 조건을 재검사한다. 토큰 기록은 난수·상황 해시·공개 구성 식별자·조리 인분을 보관하며 원본 프로필은 저장하지 않는다.

**AI-PRE-SUB-03 · 근거 종류:** 같은 요리 종류, 남기는 재료와의 동시 사용, 원재료→후보의 직접 대체 인용, 명시적 유사 식감 인용을 분리한다. 직접 대체 방향·부정 표현·실제 발췌 포함 여부를 검사한다. 최종 분량/단계는 현재 승인된 공개 DB의 유사 레시피를 근거로 한다. 원래 레시피의 일부 문구만 바꾸거나 검색/AI가 추정한 g을 쓰지 않는다. URL의 추적 매개변수·같은 경로·동일 발췌·동일 제목은 중복을 제거한다. `distinct_recipe_documents`는 보수적 문서 수이며 `independent_authors_verified:false`, `popularity:not_measured`를 기록한다. 재게시 변형/저자 동일성을 완전히 증명하지 못하므로 검색 결과 수/순위를 사용 빈도로 해석하지 않는다.

**AI-PRE-SUB-04 · 순위/정책:** 공개 DB의 실제 원재료/후보 1인분 사용량으로 5개 영양 성분 차이를 계산하고, 다른 후보보다 모든 차이가 작거나 같고 하나 이상 작은 후보를 우선하는 Pareto 비교를 사용한다. 영양값 누락은 유사성 근거가 아니다. 2026-12-08 사용자 정정 후 역할/방식 및 실제 변경 레시피의 같은 요리/핵심 재료 근거를 검증하되 직접 대체·동일 식감 문장은 필수 승인 조건으로 사용하지 않는다. 검증된 식감 유사성 인용이 있으면 우선하고 나머지는 기존 DB 영양 비교 순서를 유지한다. 모델 different/unknown을 단독 차단 사유로 사용하지 않는다. 종합 가중치·통과 점수·임상 동등성 임계값은 만들지 않는다.

**NFR-PRE-SUB-01 · 실패/수명:** OpenAI 단계별 10초, Tavily의 기존 연결 2초/응답 10초 및 기존 통합 예산을 유지한다. 클라이언트는 cache 1회·제안 1회·최대 후보 3개의 검증 요청을 순차 수행하고 실패 호출은 재시도하지 않는다. 3개는 기존 제안 출력/호출 상한이며 레시피 근거 충분성의 수치가 아니다. 확인 토큰은 기존 관례의 300초, 공개 근거 캐시는 86400초이며 안전 승인 기간을 뜻하지 않는다. 캐시가 없어도 이미 저장한 같은 시작 요청의 결과는 조회할 수 있다.

**KPI-PRE-SUB-01 · 후보 부족 관측:** 후속 확정 NFR-PREP-01·KPI-PREP-01에 따라 데이터 준비·정상 무후보·기술 실패·사용자 평가를 분리한다. 기존 complete 전체 분모는 모델 무후보율에 사용하지 않는다. 개인정보는 로그에 남기지 않는다.

**NFR-PRE-SUB-02 · 운영 경계:** B runtime은 새 suggest/verify/inspect/assess 요청을 기존 추론 동시 실행 gate와 전체 요청 deadline 안에서 처리한다. cache/preview는 외부 추론 없이 처리한다. 최종 시작은 계정·프로필 행 잠금 안에서 재검사하며, 단계와 확정 영양값을 세션 JSON에 함께 보존한다. 운영 DB 동시 쓰기·권한 검수는 KPI-PRE-SUB-03의 미검증 범위다.


## API-PREP-01 · 조리 전 실제 사용량 확인 API

상위 FR-PREP-01~02, API-PRE-SUB-02~04. 인증·가구 범위는 기존 경계를 유지한다.

| ID | 요청 | 응답/검증 |
| --- | --- | --- |
| API-PREP-02 | `POST /api/recommendations/{request_id}/preparation`, `recipe_id`, `action=inspect`, `target=source/alternative`, 대체 시 `selection_token`, 선택 `preparation_token` | `preparation_required`, `preparation`: snapshot·전체 재료 행/정확 이름 연결 후보·g 초안·기준/조리 인분·단계. |
| API-PREP-03 | 같은 경로 `action=foods`, `line_index`, `ingredient_id` | 현재 행 연결 후보에 한해 기존 활성 MFDS 식품 조회를 재사용. 실제 `food_id`, `release_id`, 기준량/단위와 영양 사실. 조회 실패는 임의 수치로 대체하지 않음. |
| API-PREP-04 | 같은 경로 `action=confirm`, `confirmation={snapshot,confirmed:true,recipe_servings,planned_servings,lines:[{line_index,ingredient_id,quantity_g,food_id?,food_release_id?}]}` | 모든 행의 양수 g·연결 허용 목록·활성 식품을 검증. `preparation_confirmed`, `preparation_token`, 준비한 레시피, 확정 분량의 `nutrition_per_serving`과 `planned_servings`를 반환한다. 상세 화면은 확정한 1인분 영양과 여러 인분의 합계를 표시한다. 조리 세션과 공용 마스터에는 쓰지 않는다. |
| API-PREP-05 | 후보 API에 선택 `preparation_token`; preview에 선택 `preparation_token`, `alternative_preparation_token` | 미확정이면 `preparation_required`, `source_preparation`/`alternative_preparation`. 확인 완료일 때만 최종 구성·알레르기·조건·영양을 재검증해 confirmation token 발급. |
| API-PREP-06 | 기존 조리 생성: `recommendation_request_id`, `recipe_id`, `confirmed:true`, `preparation_token` 또는 `confirmation_token` 하나 | 전자는 원본 메뉴 시작, 후자는 검증된 대체안 시작. 두 토큰 동시 입력 거부. 프로필/레시피/재고/release 변경 무효화. 동일 토큰 재요청은 기존 세션 반환. |
| API-PREP-06A | 상위 API-PREP-02·04·06. 원본 메뉴는 `POST /api/cooking-sessions`에 `recommendation_request_id`, `recipe_id`, `confirmed:true`와 `preparation`(API-PREP-04의 `confirmation` 객체)을 함께 보낼 수 있다. | 가구·구성원 잠금 후 선택한 메뉴의 최신 정보로 스냅샷, 분량, 재고, 알레르기와 영양 조건을 검증하고 세션과 조리 순서를 반환한다. 다른 토큰이나 가족별 대체 옵션과 혼합할 수 없다. 동일 요청은 기존 세션을 반환한다. 대체안은 API-PREP-06을 유지한다. |
| API-PREP-06B | 상위 API-PREP-06·06A. 로그인한 가구의 진행 중이거나 일시 정지된 조리를 `POST /api/cooking-sessions/{session_id}/cancel`로 취소한다. 본문은 `{"confirmed":true}`만 허용한다. | 성공하면 `200`과 `id`, `status=cancelled`를 반환한다. 재시도 시 같은 결과를 반환하며 기존 시작 요청으로 취소된 세션을 재개하지 않는다. 조리 요약·식사 저장 또는 재고 처리 대기·반영 후에는 `409`로 거절한다. 식사·재고 이력은 변경하지 않는다. |

API-PREP-02의 확인 스냅샷은 식자재 연결과 영양값을 포함한다. 식자재 조회는 사진 원본을 읽는 대신 판단에 필요한 항목을 읽어 같은 요청의 재고 판정에 재사용한다. 재료·인분 요청이 제한 시간을 넘으면 해당 단계의 재시도 안내를 표시한다.

API-PREP-02의 원본 확인은 선택한 레시피와 확인에 필요한 식자재·가구 정보를 조회한다. 대체 레시피 후보 목록은 대체안 확인에서 사용한다. `KINI_PERSISTENT_READS=1`인 LG_KINI 서버는 원본 `inspect` 요청을 조회 프로세스에서 처리하며 기존 인증과 스냅샷 검증을 적용한다.

API-PREP-02에서 원본 확인 화면을 다시 열면 현재 데이터로 새 확인 양식을 만든다. 화면은 이전 인분을 표시하고 스냅샷이 일치하면 이전 사용량과 식품 선택을 복원한다. 다시 확인하면 새 토큰이 발급되며, 대체안 검증과 조리 시작에는 유효한 확인 토큰을 사용한다.

API-PREP-02·04·06은 원본 레시피의 재료를 그대로 쓰는 경우 추천에 저장된 공개 1인분 영양값에 사용량 변경분을 반영한다. 공개 원본의 필수 영양값이 모두 있고 조리법·알레르기·가족 제한 검증을 통과해야 한다. 재료를 바꾸거나 개별 식품 영양 항목을 선택하면 확인된 재료 영양값으로 다시 계산한다. 원본 재료로 등록된 무첨가 물은 중량을 확인한다. 무첨가 물의 사용량을 바꾸고 나트륨 근거가 없으면 조리안의 나트륨은 확인 대기로 표시하며, 나트륨 상한을 적용하는 가족이 있으면 확인 후 시작해야 한다.

**AI-PREP-01 · 역할/개인정보 경계** — 상위 NFR-PREP-01. OpenAI는 공개 요리 정보의 후보/비교만, Tavily는 공개 요리/재료/조리 검색만 담당한다. 가족 ID·원본 프로필·알레르기 목록·원문은 외부 payload에 없다. 공개 문서에서 작성자/연락처/불필요 건강 표현을 최소화하고, 각각 로컬 검사 통과한 문서만 모델에 보낸다. typed public food 필드의 강낭콩/오렌지 이름 오탐, 단위가 붙은 ‘중불로 10분’ 주소 오탐만 구분한다. 실제 원문은 필수 로컬 검사에 그대로 전달하며 거부/장애는 승인하지 않는다. 공개 frame hash+boolean만 기존 보호 캐시에 300초 보관한다. 출력 상한은 제안 1536, 근거 3072 토큰으로 조정하고 기존 전역 예산/10초 모델 timeout/재시도 0을 유지한다.

**KPI-PREP-01 · 측정 분리** — 상위 NFR-PREP-01. `technical_failure=1`과 정상 종료 무후보 `shortage=1`을 분리한다. 완료 단계 중복 집계 없이 request/case별 최종 상태를 외부 검수 원장에서 집계한다. 모델 제안, 외부 검토 자료, 인용 검증 후보, 실제 사용량까지 최종 승인된 후보를 구분한다. `complete` 전체를 모델 성능 분모로 사용하지 않는다. 사용자 납득 칸은 사람 입력 전 빈칸이다.


**API-PREP-07 · 단계별 deadline** — 상위 API-PRE-SUB-02, NFR-PRE-SUB-02. 적용할 DB 레시피가 있는 후보는 cache → suggest → verify(검색 및 공개 레시피 검사) → inspect(각 출처 검사) → assess(OpenAI 근거 평가)로 분리한다. 후보별 다음 단계를 `next_stage`로 안내하며 동일 work token으로 중간 단계를 건너뛸 수 없다. 마지막 검사 후 가족·recipe·policy가 바뀌면 평가를 진행하지 않는다. 최대 3개 제안의 유한 큐를 클라이언트에서 최대 12단계까지 진행하며 실패 HTTP를 자동 재시도하지 않는다. suggest/verify/inspect/assess 모두 기존 추론 gate와 deadline을 적용하고 클라이언트 대기는 40초로 맞춘다. 외부 전용 자료는 검토용이며 승인 경로에 진입하지 않는다.

**API-PREP-08 · 재료 영양 동일성** — 상위 API-PREP-03~06. 기존 활성 source·rights·release 조회와 식품 영양 reader를 재사용하되, 재료 확인에서는 메뉴 부분 문자열 검색을 사용하지 않는다. 식품명의 첫 재료명 구성요소와 식품 분류가 현재 재료와 일치해야 하며 이 필터를 LIMIT보다 먼저 적용한다. `새우전`·`볶음밥_새우`를 새우 재료의 영양값으로 선택할 수 없다. 재료/분류 표기가 일치하지 않는 항목은 검토 전 자동 연결하지 않는다. 추정 인분인 원본도 preparation token 없이 기존 조리 API로 시작할 수 없다.

**AI-PREP-02 · 알레르기 별칭 적용 범위** — 상위 FR-029-SUB-06, API-PREP-06. 기존 단순 문자열 검사에서 놓친 대두/두부·템페, 생선/동태·민어·코다리, 참깨/참기름, 우유/치즈, 달걀/계란에 양성 차단 별칭을 적용한다. 식품의 기원/표시를 검사하는 초기 서버 규칙이며 임상적 교차반응·정제유 섭취 허용·제품 성분 부재를 확정하지 않는다. 공식 급식 안내의 대두/유제품 주의 식품 분류를 참조하되, 전체 제품/어종/복합 소스의 알레르기 태그를 완성했다고 주장하지 않는다. 참고: https://info.childcare.go.kr/info/pnis/search/PnisFileDownload.jsp?STCODE=11590000410&flag=DNLL&wkyymm=202503 (3쪽). [먼저 결정][확인 필요] 공용 식자재별 검증 태그·별칭 관리/검토 책임과 식품 분류 간 승인된 연결을 정한다. 이름이 비슷하다는 이유로 영양 동일성을 인정하지 않는다.

### API-PREP-RAW-01 · 원재료 식품 확인 확장 (2026-12-08)

상위 API-PRE-SUB-01~05, FR-029-SUB-09. 기존 preparation `foods` 응답에 활성 `mfds_raw_nutrition` 선택지를 포함한다. 선택지의 `identity_confirmation_required`, `ingredient_reference_id`, `identity_relation=catalog_group_choice_not_equivalence`는 종/형태 동등성 자동 판정이 아님을 나타낸다. confirm의 각 line에 `food_identity_confirmed: true`를 요구하며, 기존 food_id/food_release_id·실제 g·인분·snapshot 검사는 유지한다. 미확인/비활성 release는 거부한다. 이 확인 자체가 알레르기 통과를 뜻하지 않는다.

**API-PREP-RAW-02** — 상위 API-PREP-RAW-01. 외부 검토안은 운영자 파일로만 등록하며 공개/가족 사용자 self-approval API를 만들지 않는다. 승인 후 기존 후보→preview→사용자 최종 확인→cooking-sessions 계약을 재사용한다. 실제 원본 recipe FK와 외부 변경안 출처를 분리하고 조리 스냅샷의 재료·분량·단계·영양을 화면/음성에서 공유한다. 파일 내용/원본/프로필/인분이 변경되면 기존 토큰을 무효화한다.

**AI-PREP-RECIPE-01 · 실제 대체 레시피 기준 (2026-12-08 사용자 정정)** — 상위 최신 FR-029-SUB-09, AI-PRE-SUB-03~04. proof의 `application_basis=verified_alternative_recipe`는 실제 변경 레시피를 기준으로 함을 표시한다. `comparison_evidence.direct_substitution_verified`, `texture_similarity_verified`, `model_texture_opinion`을 분리한다. 역방향/부정문/없는 인용은 해당 비교 사실로 저장하지 않는다. 같은 요리·남길 핵심 재료의 실제 인용, 역할·조리 방식 부합을 요구하며, 전체 분량·영양·제한 검사는 기존대로 남긴다. 외부 미검토 문서는 계속 선택 불가다. 허용 필드 검증·로컬 개인정보 검사·출처 허용 목록·타임아웃·예산은 유지한다. 정책 파일 해시 변경으로 이전 후보/확인 토큰을 재검증한다.

**AI-PREP-RECIPE-02 · 검색 구분** — 상위 AI-PREP-RECIPE-01. overview/same_dish/retained_core는 대체 재료 중심으로 실제 레시피를 검색한다. 새우와 오징어를 동시에 넣도록 검색하지 않는다. direct_substitution/texture 비교 검색에만 두 재료를 함께 사용한다. 검색 결과 개수나 순위를 사용 빈도로 저장하지 않는다. 실제 반영 전 전체 레시피 출처·분량·식품 정체성을 검토한다.

**API-PREP-MERGE-01 · 최신 main 호출 호환 (2026-12-08)** — 상위 API-PRE-SUB-02~05, FR-032-STORAGE-01. 조리 시작 클라이언트의 기존 네 번째 중량 객체는 missing_weights_g로, 대체 확인 문자열은 confirmation_token으로 전송하며 서로 혼합하지 않는다. 명시 중량 객체가 있으면 이전 preparation_token을 자동 병합하지 않는다. 서버는 토큰 경로를 별도 검증하고 일반 조리의 누락 중량 입력·미계량 재료 기록·음성 문맥을 보존한다. 대체안은 전체 분량·제한·영양 검사를 통과한 스냅샷만 적용한다. 구버전 미리보기의 ignore_ambient_stock 키워드는 호환 인자로 유지하며 현재 확정된 상온 재료 정책을 일반/미리보기/대체 검증에 동일하게 적용한다.


## API-PRE-SUB-06~08 · AI 변경안 계약

상위 FR-029-SUB-10~14. 2026-12-08 Codex 구현, 전다정 검토 대상.

**API-ADAPT-FOOD-01 · 실제 식품 확인(2026-12-09)** — 상위 API-PRE-SUB-06~08. 후보/preview의 `food_identity_required`는 재료별 `clarifications`(ingredient_id/name/question/options)를 반환한다. 사용자는 종류·제품 code만 `food_choices`로 선택하며 g/조리법은 AI가 작성한다. 원본 단계에만 나온 물도 작성 전에 확인한다. 등록된 USDA 수돗물/무첨가 생수 참조를 구분하며 임의 영양값 입력을 받지 않는다. 제조사 소스/육수의 전체 기원 미확인과 혼입 표시를 통과로 취급하지 않는다.

**API-ADAPT-INSPECT-01 · 분할 개인정보 검사** — 상위 API-PRE-SUB-06, NFR-PREP-01. preview의 `stage=inspect`는 요청당 최대2개 미캐시 공개 프레임을 기존 로컬 inspector로 검사하고 `recipe_inspection_pending` 또는 `recipe_inspection_ready`를 반환한다. 다음 `stage=generate`에서만 모델을 호출한다. 클라이언트는 최대16회로 제한하고 실패를 자동 재시도하지 않는다. 정확한 payload/model/policy 승인 캐시를 요구하며 검사 중간 응답은 승인이 아니다. 캐시 저장 불가 시 `privacy_cache_unavailable`로 종료한다. 기존 provider15초/클라이언트40초 timeout·호출 예산을 늘리지 않는다.

**API-PRE-SUB-06**: 기존 `pre-cooking-substitutions` 단계에 `adapt`를 추가한다. `cache → suggest → verify → inspect → assess → adapt`는 외부 근거 경로이며, 활성 공식 DB 근거가 있으면 cache 응답 후 후보 선택/preview에서 조정만 수행한다. 클라이언트는 최대 16개 HTTP 단계 안에서 기존 deadline·예산·privacy guard를 재사용한다. AI 입력은 공개 요리/식품명·분량·조리법·식품 코드·근거뿐이며 실제 가족 ID/원문 조건을 포함하지 않는다.

**API-PRE-SUB-07**: preview는 서버 연결된 food 코드로 생성한 전체 `ingredients`·`steps`·`planned_servings`·`nutrition_per_serving`·`nutrition_comparison.before/after.{per_serving,total}`·`changes`·`adaptation`과 `confirmation_token`을 반환한다. 각 변경 재료에는 `quantity_basis`(original_recipe/ai_adjustment), 원본 이름/g, 손질, 변경 이유, 실제 `nutrition_reference` 이름·형태·출처를 포함한다. AI 조리법·시간·추정 인분은 원문 사실과 구분한다. `requires_confirmation:false`는 추가 체크박스를 요구하지 않는다는 뜻이며, 시작 요청의 `confirmed:true`·서버 재검사는 유지한다.

**API-PRE-SUB-08**: `POST /api/cooking-sessions`의 confirmation_token은 화면의 ‘조리 시작’에서 제출한다. 원본 공개 참조는 유지하고, 조리 전용 AI 버전·출처/DB 근거·영양 비교 스냅샷을 저장한다. 최신 프로필/카탈로그/공개 근거가 바뀌면 시작을 거부한다. 동일 토큰 재전송은 캐시 만료 후에도 저장된 세션을 반환한다. 미확인 성분(`composition_unknown`), 가족 충돌(`family_condition_conflict`), 식품 형태(`food_identity_required`), 영양 연결(`nutrition_mapping_missing`), 조리 근거(`recipe_basis_missing`), 검색/모델/예산 실패를 구분하며 미확인 결과에는 세션이 없다.


**API-ADAPT-ROLE-01 · 요리 역할 코드** — 상위 FR-029-SUB-15, API-PRE-SUB-06~08. typed public payload의 source_role/replacement_roles에 blended_body를 추가했다. 라떼의 과일·곡류·견과를 갈아 넣는 역할이며 알레르기/영양 동등성 코드가 아니다. 새 역할의 schema 누락으로 개인정보 검사 전에400이 난 것을 격리 검증에서 발견해 수정했다(당시 유료호출0). 모델/검색의 실제 사용 시에는 동일한 strict public schema·로컬privacy·최종 제한/영양 검사를 유지한다.

**API-ADAPT-SPEECH-01 · 조리 단위 발음** — 상위 FR-029-SUB-16. 기존 local_tts의 바이트/파일 합성 공통 경로에서 명시적 SI 수량·섭씨 숫자를 한국어로 발음한다. 예:100g→백 그램,200°C→이백 도. 단위 없는 숫자·시간·사용자 STT를 다시 쓰지 않으며 밀도/양을 추정하지 않는다. API text/저장 스냅샷은 원문을 유지하고 모델 호출/새 외부 음성 서비스는 추가하지 않는다.


**API-ADAPT-PRODUCT-20261209-01 · 공식 제품 참조 확장** — 상위 API-ADAPT-FOOD-01, FR-029-SUB-12~14. reviewed_food_references에 Hikari Red Miso 캐나다용500g과 Clearspring CS492 영국용4×15g의 공식 표시 정보를 추가했다. 원래18g당 영양표를100g으로 강제 바꾸지 않고 양수g기준을 허용한다. nutrition_reference에 nutrition_evidence·사용법usage·출처스냅샷 종류를 보존한다. Clearspring의 제조사15g+물200ml 사용법은 공개 모델 입력의 최대3개 source프레임에 요약해 전달하고, AI 조정 분량과 구분한다. 표시 소금13.8g에서 계산한 나트륨5520mg/100g은 EU1169/2011 Annex I.11의 salt=sodium×2.5에 따른 파생값이며 직접 측정값으로 표시하지 않는다. 레시피에서 제거할 원재료는 제품 확인/최종 성분 검사 대상으로 다시 요구하지 않아, 제거할 된장의 대두 때문에 대체 작성 자체가 막히지 않는다. 유지/추가할 제품은 모든 가족의 조건을 검사한다. 원본 레시피/업무DB 갱신은 없다.

**API-ADAPT-PRODUCT-20261209-02 · 제품 형태 변경의 분량 출처** — 상위 API-ADAPT-PRODUCT-20261209-01, FR-029-SUB-12~14. 선택한 제품 참조가 있고 기존 재료명과 최종 식품명이 달라지면 같은 식자재ID·같은 g이더라도 `quantity_basis=ai_adjustment`, `quantity_status=ai_proposed`로 표시한다. 원본 된장1g을 농축 미소 수프1g으로 작성한 값은 AI가 요리 간을 위해 제안한 수치다. 제조사 표준1봉15g+뜨거운물 약200ml의 원문 수치를 준수한 완성 수프나 원본에 게시된 제품량으로 표현하지 않는다. 영양은 실제 선택 제품의100g기준에 최종1g을 곱해 계산하고 제조사 사용법/출처를 별도 보존한다. 검수 전용 메모리 연결은 공용 DB 등록·운영 연결 완료를 뜻하지 않는다.


## API-PURCHASE-01 · 구매 제안 조회 · 2026-12-10

상위: FR-PURCHASE-01~03, SCR-PURCHASE-01. 작성: Codex, 사용자 인터뷰 반영. `GET /api/purchase-suggestions`를 기존 정수형 저장소와 LG_KINI v2 UUID/JSON 저장소에 연결한다. Bearer 세션 인증 후 서버가 가구를 결정한다. 쿼리 인자는 받지 않는다(400); 미인증은 401, 다른 가구 요청은 403이다. 외부 호출·쓰기·스키마 변경은 없다.

**AI-PURCHASE-01 · 상위 API-PURCHASE-01:** 규칙 계산이며 LLM을 호출하지 않는다. LG_KINI는 현재 가구의 `kini_private.inventory_events`에서 KST 30일의 applied stock_out/cooking을 읽고 음수 delta만 센다. 각 줄의 inventory_item_id를 같은 가구 lot와 연결하여 식자재 ID를 확인한다. 식자재 ID가 명시되어 있으면 lot와 일치해야 한다. 한 이벤트의 같은 재료는 한 번만 집계한다. 전체 lot 중 원단위 잔량이 양수 또는 미확인이면 소진으로 보지 않는다. 공개 식자재 카탈로그의 ID·이름을 사용하며 `storage_type`이 `refrigerated` 또는 `frozen`인 재료만 제안한다. 기존 저장소는 applied stock_out와 inventory_event_changes의 양수 출고량을 이벤트별로 집계하며 해당 lot의 `storage_location`이 `refrigerator` 또는 `freezer`인 경우를 센다. 양쪽 모두 보관 분류 미확인·상온을 제외한 뒤 횟수·최근 시각·ID 순 최대 20개를 반환한다.

**API-PURCHASE-02 · 상위 API-PURCHASE-01:** 응답은 policy_version(`purchase-cold-stock-30d-v2`), window_days(30), start_date/end_date(KST 날짜), items, automatic_ordering(false), notice다. items는 ingredient_id(기존 저장소 정수/LG_KINI 문자열), name, use_count(이벤트 수), last_used_at(KST ISO 시각), current_quantity_g(0), suggested_purchase_quantity_g(null), reason을 가진다. 빈 결과도 동일 형태의 items=[]이며 오류를 빈 정상 결과로 바꾸지 않는다. 프론트는 매 조회 전 이전 결과를 비우고 세션 변경 후 늦게 도착한 결과를 폐기한다. 업체·상품·결제 관련 필드는 없다. 사용자 화면·reason·notice에는 ‘자주 사용한 재료’와 ‘사용’ 표현을 사용한다.

## API-OWNED-RECIPE-1214 · 기존 조리의 보존 MFDS 참조

상위: API-CINT-IMPL-02, NFR-007. 작성: 2026-12-14 Codex(전다정 작업 지원). 원본 보존 자료와 이전 참조 검토를 근거로, 복원한 MFDS 객체를 기존 조리에서 조회하는 경계를 정의한다. 운영 적용·화면 검수는 별도 기록이며 이 절의 작성만으로 완료되지 않는다.

- **API-OWNED-RECIPE-1214-01:** PostgreSQL `compact_v2`·canonical short 모드에서 기본 활성 카탈로그 조회가 실패했을 때만 현재 가구의 저장된 CS ID로 조회한다. [전용 함수](../../app/db/owned_cooking_recipe.sql)는 호출 인자 가구와 세션 가구 범위가 같아야 하며, 실제 조리의 `recipe_ref.id`에 연결된 canonical R 객체 한 건만 반환한다. 출처는 `mfds_recipe`, 릴리스는 `published`, registry 권한은 `approved`여야 한다. 비공개 조리 행이나 다른 레시피를 열거하지 않는다.
- **API-OWNED-RECIPE-1214-02:** 전용 함수는 읽기 전용 `STABLE SECURITY DEFINER`, 소유자 `postgres`, `search_path=pg_catalog`다. `PUBLIC`·`anon`·`authenticated`에는 실행을 허용하지 않는다. `kini_app`·`kini_voice_runtime`에는 이 함수의 실행만 부여하며 공개 테이블의 RLS와 권한을 넓히지 않는다. 실제 관리자 세션의 점검 외에는 `kini.account_id`와 다른 가구 인자를 거부한다.
- **API-OWNED-RECIPE-1214-03:** 런타임 참조의 version은 `published:<릴리스 ID>:<객체 본문 SHA256>`의 불투명 문자열이다. 현재 가족 정보·저장 재료·원본 조리 순서와 함께 새 context 해시를 계산한다. 기존 조리·식사에 저장된 UNKNOWN 영양과 미계량 재료는 보존한다. 복원한 객체의 영양값으로 과거 개인 기록을 채우지 않는다. 일반 추천·새 조리 시작의 활성 릴리스 검사는 유지하고 active pointer는 변경하지 않는다.
- **API-OWNED-RECIPE-1214-04:** H1 복사는 원본 메뉴·인분·재료/중량·소금 NULL과 복원 객체 및 현재 출처 행의 전체 일치를 검증한 명시적 교정 증빙만 받는다. 잘못 연결된 외부 ID나 원래 MFDS 논리 ID를 새 R에 연결하는 것은 복사되는 H1의 선언된 참조 역할에만 적용한다. 기존 H1 항목·H2 원본·동결 증빙은 바꾸지 않으며, 실제 SQL은 원본 행 및 복원 객체/출처의 CAS를 확인한다.

**OPS-OWNED-RECIPE-1214 · 적용 경계:** canonical DB 계약과 정확한 원본 객체 복원 뒤, 검토된 단일 트랜잭션에서 전용 SQL 조각을 적용한다. 기본 설치 gate는 실패하며 앱 시작 시 실행하지 않는다. 제한 runtime에서 같은 가구 조회·타가구 거부·가구 인자 위조 거부·PUBLIC 실행 회수·UNKNOWN 보존·완료 재시도 및 새 context를 검증한 뒤 코드와 DB 계약을 함께 배포한다. 실제 운영 적용은 [확인 필요]. 실행·복구 기준은 [서버 배포 문서](../../deploy/README.md), 검수 결과는 [69번](../03_실행가이드/69_시연_및_검수.md)을 따른다. 사람이 결정해야 할 것: 추가 제품 결정은 없으며 운영 적용·후검수 완료 여부는 실제 결과로 기록한다.

**KPI-OWNED-RECIPE-1214 · 상위 API-OWNED-RECIPE-1214-01~04, OPS-OWNED-RECIPE-1214:** 2026-12-14 전용 폐기 가능 clone `kini_h1_transfer_native_1214`에서 원래 MFDS 레시피 13필드(새 R·현재 RL 및 내부 인분 증빙 ID 역할만 대응)·재료 연결 6행·보존된 출처 행을 대조했다. H1 복사 INSERT/UPDATE, source CAS 재실행 거부, H2 원본과 기존 H1 항목 보존, 정상 취향 무효화, 완료 조리 재시도 및 UNKNOWN 보존을 통과했다. 실제 제한 `kini_voice_runtime` 세션의 owner/bypass 권한 부재, 같은 가구의 조리·원본 순서·새 context 조회, 타가구 거부와 위조 가구 인자 SQLSTATE `42501`, 일반 활성 카탈로그 조회 차단을 확인했다. session 응답의 원본 `steps`는 기존 클라이언트의 조리별 순서 분기로 전달한다. 전송 트랜잭션은 전체 rollback하고 private 15표의 행 수·해시 동일 및 MFDS active pointer 없음도 확인했다. clone의 ID 할당 sequence 소모는 rollback 대상이 아니며 원래 fixture·운영 DB에는 쓰지 않았다. 원출처의 빈 `payload_json`과 보존된 ingestion hash는 그대로 유지하므로 새 외부 원문 수집·재검증으로 해석하지 않는다. 이 결과는 격리 DB·런타임 검증이며 실제 운영 적용이나 Chrome·물리 음성 검수 완료를 뜻하지 않는다.

**AI-PRE-SUB-01-B · 모델 요청 옵션 (2026-12-15)** — 상위 AI-PRE-SUB-01. 조리 전 후보 생성에 사용하는 `gpt-6-luna` Responses 요청은 `reasoning` 필드를 보내지 않는다. 운영 모델의 최소 실호출에서 필드 없는 요청은 완료됐고, 기존 후보 생성 요청의 `reasoning: none`은 HTTP 400으로 거부됐다. `gpt-6.2-sol`의 검토된 `low` 설정은 유지한다.

**AI-PRE-SUB-04-A · 땅콩 포함 볶음우동의 공개 메뉴 변경안 (2026-12-15)** — 상위 AI-PRE-SUB-01, AI-PRE-SUB-03. 동일 우동면을 쓰는 게시된 땅콩 제외 볶음우동(`10000recipe:6934543`)을 현재 공개 릴리스에서 다시 읽어 검증한다. 원본과 다른 재료·조리법이므로 `menu_alternative`로 표시하고 땅콩버터의 동등 대체재나 동일한 영양·맛이라고 주장하지 않는다. 가족 알레르기·제품 성분·영양·조리 시간·구매/재고 조건을 현재 프로필에 대해 재검사하며 실패하면 후보를 표시하지 않는다. 미리보기와 조리 시작에서는 엄마의 원본과 아들의 땅콩 제외 조리안을 가족별로 분리하고, 식사 평가에 반영할 때도 가족별 전체 재료량을 사용한다. 공개 후보가 삭제되거나 검증에 실패하면 검색 기반의 기존 경로로 진행한다.

**AI-PRE-SUB-04-B · 고추참치 제품별 표시 확인 (2026-12-15)** — 상위 AI-PRE-SUB-04-A, API-ADAPT-FOOD-01. 일반 식자재 `고추참치통조림`에는 특정 브랜드의 성분을 기록하지 않는다. `reviewed_food_references.json`에 [사조 고추참치 안심따개 100g 포장](https://emile.emarteveryday.co.kr/product/ProductView?skuCode=8801075011654&strCode=4006)과 [동원 고추참치 150g 제조사 표시](https://m.dongwonmall.com/product/detail.do?productId=000002179)를 제품별로 기록한다. 사조 100g 표기의 원재료는 가다랑어·고추소스SJ(양파·마늘·토마토페이스트·고추장·고춧가루 등)·감자·당근·카놀라유·정제수, 알레르기 표시는 토마토·밀·대두, 같은 시설 사용 표시는 닭고기·쇠고기·우유·조개류(홍합)다. 동원 150g 표기의 알레르기 표시는 토마토·대두·밀·조개류(굴)이고 같은 시설 사용 목록에 땅콩이 있다. 100g 영양 표시도 각 제품 자료에서 분리해 저장한다. 선택 메뉴에는 실제 사용할 제품을 묻고, 땅콩 알레르기 가족이 동원 제품을 선택하면 최종 검증에서 거부한다. 사조 제품의 표시 목록에 땅콩이 없다는 사실은 안전 보증이 아니므로 실제 캔의 표시 확인을 안내한다. 공개 레시피의 고추참치 `1캔=140g`은 추정치라 사조 100g 제품을 140g 사용하려면 2캔이 필요하다. 후보 검증에서 제품 하나의 통과 가능성만 확인하며 최종 제품을 자동 선택하지 않는다. 제품 표시와 가족별 제한이 변경되면 미리보기 및 조리 시작에서 재검사한다.

**API-PRE-SUB-DEMO-COMPOSITION-20261215 · 성분 미확인 데모 경로** — 상위 API-PRE-SUB-04, API-PRE-SUB-08, FR-029-SUB-10~14. `KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION=1`을 명시한 서버에서만 `composition_unknown`에 해당하는 미확인 제품/복합 재료를 후보·미리보기·조리 시작·조리 검토에서 통과시킨다. 화면의 일반 제품 성분표 안내도 이 모드에서 숨긴다. 확인된 원재료·알레르기·혼입 표시와 가족 제한/제외 재료의 `family_condition_conflict`는 계속 차단한다. `public.ingredients.details`의 빈 `composition_status`·`component_ingredient_ids`·`composition_source`를 검증 완료로 바꾸거나 성분을 생성하지 않는다. 기본값은 기존 차단이며, 이 경로로 생성된 세션은 실제 제품의 알레르기 안전성이 확인된 세션으로 해석하지 않는다. 기존 API-PRE-SUB-08의 미확인 성분 차단 서술에는 데모 플래그가 꺼진 기본 경로를 적용한다.
