# A 데이터 플랫폼 API 명세서

**API-LGK-MEMBER-TASTE-1215 · 구성원 맛 취향과 식사 스타일** — 상위 SCR-FAMILY-01, CODEBOOK-MEMBERS-01. LG_KINI 구성원 추가·수정·조회 API는 `spiciness`, `saltiness`, `sweetness`, `meal_styles`를 구성원 객체의 필드로 주고받는다. DB는 `kini_private.members.preferences` JSONB에 같은 키로 보관한다. 매운맛은 `mild/medium/hot`, 간은 `light/normal/salty`, 단맛은 `low/normal/sweet` 중 하나를 선택한다. 식사 스타일은 구성원 코드북의 여덟 코드 중 여러 개를 선택할 수 있다. PATCH에서 생략한 값은 유지하며 맛은 null, 스타일은 빈 배열로 해제한다. 잘못된 코드나 중복 스타일은 400을 반환한다. 좋아하는 음식과 비선호 음식은 기존 `likes`와 `dislikes`로 주고받으며 compact DB에서는 같은 JSONB의 `food_preferences`에 저장한다.

맞춤 메뉴는 알레르기·요청 조건을 통과한 후보에서 선택한 참여자의 취향을 비교한다. 메뉴명의 맛 표현, 음식 분류, 재료의 분류와 주재료·제목 근거를 사용한다. 맛을 판단할 단서가 없으면 해당 항목 점수는 0이다. 식사 스타일은 선택한 스타일 중 하나 이상에 맞을 때 한 번 가점한다. 참여자별로 선택한 항목의 점수를 평균한 다음, 취향을 설정한 참여자끼리 평균한다. 로컬 정렬에서는 영양 목표·주간 영양 적합도를 먼저 비교하며, 외부 순위 요청에는 이 취향 비교의 후보별 합산 점수 `taste_fit_score`만 추가한다.

**API-LGK-MEMBER-HEALTH-1215 · 구성원 건강 상태** — 상위 SCR-FAMILY-01, CODEBOOK-MEMBERS-01. 구성원 추가(POST)·수정(PATCH)에서 건강 상태를 변경할 때 `health_status`와 `health_conditions`를 함께 보낸다. 미선택은 `unknown`, ‘해당 없음’은 `none`이며 두 경우 모두 빈 배열이다. `declared`에는 하나 이상의 항목이 필요하다. 서버는 구성원 코드북의 `condition_code`에 맞춰 `condition_name`을 저장한다. `other`는 직접 입력한 `other_text`를 포함하며 다른 항목에서는 이 값이 null이다. 구성원 수정 시 두 필드를 생략하면 기존 값을 보존한다. 이전 스키마에 두 컬럼이 없다면 [호환 SQL](../../app/db/lg_kini_member_health.sql)을 적용한다.

추천은 참여자의 `diabetes`를 탄수화물 비교, `hypertension`을 나트륨 비교에 연결한다. 비교는 같은 열량에서의 영양소 양을 기준으로 후보 순서에 반영한다. 질환별 섭취 상한은 설정하지 않는다. 그 밖의 코드와 직접 입력한 문구에는 별도 비교 규칙이 없다. 외부 순위 요청에는 기존의 비교 관심 코드만 전달한다.

**API-LGK-LOGIN-ID-1215 · 가구 가입 ID 중복 확인** — 상위 SCR-FAMILY-SIGNUP-1214, API-LGK-SIGNUP-1214. 가입 첫 화면에서 **다음**을 누르면 LG_KINI의 `POST /api/auth/login-name-availability`에 `{"login_name":"입력한 ID"}`를 보낸다. 앞뒤 공백을 제거한 1~100자 ID를 대소문자 구분 없이 조회해 `200`과 `{"available":true}` 또는 `{"available":false}`를 반환한다. 이 확인은 계정을 생성하거나 ID를 예약하지 않는다. 확인 이후 다른 가입이 먼저 완료되면 최종 가입 API는 `409`와 `code: login_name_taken`을 반환한다.

**API-REC-MEAL-1215 · 식사 목적에 맞는 후보** — 상위 FR-032-MEAL-01·API-RECOMMEND-PAGE-1211. `POST /api/recommendations`의 요청 형식과 `result_limit` 3~30 계약은 유지한다. 저장된 가족 목표를 현재 추천 코드에 연결하고, 일반 식사는 적격 주식·메인 요리를 먼저 추천한다. 해당 후보가 없으면 국·반찬, 다음으로 미분류 후보를 검토하며 디저트·과자·음료·양념으로 일반 식사 개수를 채우지 않는다. 간식·아침 빵·명시 메뉴·개별 레시피 선택의 의도를 구분하되 모든 안전·재고·시간 조건과 개인정보 검사는 유지한다. 식사 후보가 없으면 `no_safe_recommendation`과 조건 확인 안내를 반환한다. 활성 릴리스 전체 검색 자료에서 후보를 평가하며 외부 익명 AI 후보 전송량은 기존 4개다. 내부 `menu_role`은 `main/side/soup/other/dessert/bread/drink/condiment`를 구분한다. 구현 근거는 [50번](50_실제_DB_가족맞춤추천_연결_2026-12-01.md#ai-rec-meal-1215--가족-목표식사-분류전체-후보-검색), 검증 범위는 [69번](../03_실행가이드/69_시연_및_검수.md#kpi-rec-meal-1215--가족-목표식사-우선-추천-검수)을 따른다. 운영 반영은 아직 [확인 필요]다.

**API-LGK-SIGNUP-1214 · 가구 계정 가입** — 상위 SCR-FAMILY-SIGNUP-1214, SCR-CONSENT-01. LG_KINI의 `POST /api/auth/register`는 `login_name`, `household_name`, `password`와 선택 필드 `meal_times`를 받는다. `meal_times`를 보내는 경우 집 설정과 같이 `breakfast`, `lunch`, `dinner`의 `enabled`와 `time`을 보낸다. 켜진 끼니는 24시간제 `HH:MM`이 필요하고, 끈 끼니는 `null` 시간을 허용한다. 식사 시간은 가구 계정 생성과 같은 트랜잭션에서 저장한다. `201`과 식사 시간이 포함된 가구·세션을 반환한다. 입력 오류는 `400`, 사용할 수 없는 로그인 ID는 `409`, 등록 함수 또는 쓰기 권한이 없는 연결은 `503`이다. [가입 DB 함수](../../app/db/lg_kini_household_signup.sql)

**API-LGK-MEMBER-CONSENT-1214 · 구성원 선택 동의** — 상위 SCR-CONSENT-1210-01, API-REPORT-COMPLETE-01, API-REMINDER-VOICE-01. `PATCH /api/households/{household_id}/members/{member_id}`의 선택 필드 `feature_consents`는 `voice_reminders`, `report_ai`에 JSON 불리언을 받는다. 전달한 항목만 `members.profile.feature_consents`에 저장한다. 구성원 수정 응답과 가구·구성원 조회의 각 구성원에서 유효한 동의 여부, 버전, 만료일, 갱신 필요 여부를 제공한다. 음성 알림과 보고서 AI는 대상 `member_id`의 유효한 동의를 확인한다. 가구 단위로 과거에 받은 동의와 구성원 동의는 별도로 기록한다.

**API-CUTOVER-1214 · 축소 저장과 외식 섭취** — 상위 TBL-CUTOVER-1214·API-MEAL-CONNECT-03~06. 내부 compact_v2 저장은 어댑터로 기존 추천/조리 화면 응답을 복원한다. 현재 카탈로그에서 사라진 연결은 `catalog_reference_status: archived_unavailable`로 표시하고 후보 시작을 허용하지 않는다. 해당 조리의 변경·완료 POST는 재고 쓰기 전에 409 `historical_recipe_unavailable`을 반환한다. 기존 확정 요청은 원래 hash 기반 재요청 검증을 유지한다. 과거 식사의 영양·섭취 자료를 바꾸지 않는 개인 평가 갱신과 개인정보 삭제는 허용한다.

`POST /api/external-meals/catalog/records`는 선택적 `servings:[{member_id,quantity}]`로 개인의 실제 먹은 인분을 받는다(양수, 최대100). 음식 영양 기준이 없으면 인분을 직접 입력해야 한다. 기준 음식과 g/ml 측정량이 있으면 인분을 모르는 상태도 보존한다. 끼니·참여자·가구를 검증하며 같은 사람/날짜/끼니에 이미 식사가 있으면 409로 전체 저장을 취소한다. 동일 요청은 같은 외식과 개인 식사를 반환하며, 삭제된 요청은 다시 생성하지 않는다. 세부 전환/검증 범위는 [109번](../03_실행가이드/109_로컬_DB_운영전환.md)을 따른다. 운영 배포 결과는 아직 [확인 필요].

**API-RECOMMEND-PAGE-1211 · 맞춤 메뉴 일괄 조회** — 상위 SCR-RECOMMEND-CARDS-01, SCR-RECOMMEND-01. `POST /api/recommendations`의 `result_limit`은 생략하거나 3~30 사이 정수로 보낼 수 있다. LG_KINI 앱과 냉장고는 한 번에 최대 30개를 요청한다. 상위 AI 순위와 기존의 외부 후보 전송량을 유지하며, 나머지는 같은 조건을 통과한 로컬 순위로 채운다. 후보가 적으면 확인된 수만 반환한다. 추천을 저장하기 전 전체 선택 후보를 같은 데이터와 조건으로 재검증한다. 알레르기 대체 검토 대상은 기존 배열에 유지한다. 각 후보의 조리법과 사진 주소는 기존 응답 형식을 사용한다.

**API-LGK-ID-1211 · 가구·구성원·식사 기록 ID** — 상위 API-DELETE-1210-01, SCR-MEAL-CONNECT-02, API-FRIDGE-PHOTO-01. 2026-12-11 읽기 전용 DB 대조에서 `accounts.id`, `members.id`, `meals.id` 및 해당 참조 열은 `text`로 확인했다. `lg_kini_v2` 로그인 응답과 세션 복원은 `household_id`를 문자열로 유지하며 가구·구성원·식사 URL 및 요청 본문에서도 같은 값을 사용한다. ID의 대소문자를 보존한다. `external_meals.id`, 냉장고, 재고, 추천, 조리 세션 및 중복 방지용 요청 키는 UUID다. 새 구성원·개인 식사 레코드의 ID는 DB 기본값으로 발급한다. 서버는 기존 UUID 데이터도 읽고, 저장된 가구 ID를 기준으로 범위를 검사한다.

**API-LGK-PERF-1211 · 세션 복원과 식사 알림 조회** — 상위 API-LGK-ID-1211, SCR-MEAL-CONNECT-02. LG_KINI의 `GET /api/auth/session?include_household=1`은 기존 세션 필드와 `GET /api/households/{household_id}`와 같은 형태의 `household`를 반환한다. 세션 쿠키 확인과 가구 범위 설정을 거친 뒤 구성원을 조회한다. 화면은 기존 응답 형식도 계속 처리한다. 식사 알림 창은 `GET /api/meal-reminders`에서 저장된 목록을 먼저 표시하고, 기존 `POST /api/meal-reminders` 결과로 갱신한다. POST 판정은 가구 범위에서 오늘의 식사 시간·식사 상태·알림 상태를 함께 읽고 기존 중복 방지와 revision 검사를 적용한다. 냉장고 사진 응답은 기존 가구 인증과 `Cache-Control: no-store`를 유지한다.

**API-LGK-FRIDGE-CROP-1216 · 식재료 대표 사진** — 상위 SCR-INVENTORY-STORAGE-01-09~10, API-LGK-ID-1211. `GET /api/fridges/inventory-photos?items=I000001,I000002`는 재고 ID를 1~10개 받는다. 로그인 가구의 잔량이 있는 재고에 대해 같은 냉장고의 `registered` 사진 사본을 입고 ID로 찾는다. 사본이 없는 과거 수동 입고에는 사진을 소급 연결하지 않는다. 자동 인식은 가구 내 해당 재고의 적용 완료된 Vision 입고 이력과 최신 촬영 ID가 같아야 한다. 같은 냉장고·칸·식재료 ID의 `unknown=false`인 `added`·`kept` 사진이 한 장으로 좁혀질 때만 사용하며 양쪽 모두 식재료 ID가 없으면 이름까지 같아야 한다. 응답의 `photos`는 재고 ID별 120초 서명 URL이며 `Cache-Control: no-store`를 적용한다. 누락·불일치·서명 실패 항목은 생략한다. 잘못된 요청은 400, 미인증은 401이다. [화면 동작](58_화면_구현상세.md)과 [Vision 객체 형식](../team-logs/2026-12-15/조민준.md)을 참고한다.

**API-LGK-FRIDGE-NAME-1221 · 새 미확인 물건의 이름 입력** — 상위 SCR-INVENTORY-STORAGE-01-10, API-INVENTORY-STORAGE-01-03. 2026-12-21 이원준/Codex. `GET /api/fridges/unknown-objects`는 로그인 가구의 확인 대기 키 목록 `objects`와 함께 객체 키별 불리언 맵 `needs_name`을 반환한다. [Vision 촬영 정보](90_Vision_모듈_참조.md)의 `needs_name`이 불리언 `true`인 미확인 물건만 자동 표시한다. 키가 없거나 ‘나중에’로 보관한 물건은 `false`다. `is_new`나 `track_id`로 자동 표시 여부를 추정하지 않는다. `new_unknown_count`는 등록·삭제·보관한 물건을 제외하고 응답에서 `true`인 건수를 합산한다. 사진 조회와 직접 등록에는 기존 객체 키를 사용한다.

**API-INVENTORY-VOICE-1221 · 현재 가구 재고 음성 질의** — 상위 SCR-INVENTORY-STORAGE-01-03, API-INVENTORY-STORAGE-01-01. LG_KINI v2의 로그인 세션에 적용한다.

| 요청 | 계약 |
| --- | --- |
| `POST /api/recommendations/transcribe?scope=inventory` | 기존 음성 MIME 및 2MB 제한을 적용하고 `scope`, `transcript`를 반환한다. 별도 추천 ID가 필요 없다. |
| `POST /api/inventory/questions` | `{"question":"두부 남아 있어?"}` (1~500자). 현재 가구의 양수 잔량을 조회하고 `household_id`, `answer`, `answer_source`, `selected_items`, `model:null`을 반환한다. |
| `POST /api/recommendations/speech` | `{"scope":"inventory","text":"두부가 남아 있어요."}` (1~500자). 기존 WAV 합성 경로에서 `scope`, `audio_base64`, `mime_type`을 반환한다. |

`selected_items`에는 입고별 `id`, `name`, `quantity`, `unit`, `quantity_g`, `mass_basis_source`, `received_at`, `storage_days`, `expiry_date`, `expiry_days`, `location`이 포함된다. 경과일과 잔여일은 한국 시간의 날짜 차이이며 미확인 날짜·중량은 null이다. 기록된 소비기한이 지나면 경과일을 안내한다. 카탈로그 중량 환산은 추정임을 표시하고, 냉장고 또는 실제 보관 위치 정보가 기록된 경우에만 위치를 안내한다. 질문, 응답 및 오디오는 기존 음성 모델의 일시 처리 경로를 사용하며 질문별 재고 변경·외부 LLM 호출·추천 대화 저장을 수행하지 않는다. 인증 실패 401, 형식 오류 400, 초과 음성 413과 기존 음성 처리 시간 제한을 적용한다. 이 응답의 재고는 확인된 DB 기록이며 실제 제품 상태와 섭취 안전은 사용자 확인이 필요하다.

**API-INVENTORY-VOICE-1221-01 · 잔량 표시 정밀도** (상위 API-INVENTORY-VOICE-1221). `answer`의 수량은 합산 후 소수점 둘째 자리까지 반올림하고 값이 달라지면 '약'을 붙인다. 0보다 크고 0.01단위보다 적은 양은 '0.01단위 미만'으로 안내한다. 예를 들어 0.416666666667팩은 '약 0.42팩'으로 표시하며 125g의 환산 중량과 `selected_items`의 원래 수량·중량은 유지한다.

## API-DELETE-1210 · LG_KINI 개인 데이터 삭제 후보

**DOC-DELETE-1210** — 상위 REQ-22~REQ-26, REQ-20·REQ-CHANGE-04. 2026-12-10 전다정 작업을 지원하는 Codex 작성. `feat/dajeong/deletion-dialogue-completion` 코드 계약이며 운영 활성화 기록이 아니다. 기존 `kini_private` 테이블·settings·재고 journal만 사용하며 컬럼·권한·정책·운영 설정을 변경하지 않는다. 현재 운영 앱 신원은 accounts/members/meals DELETE 권한이 없어 삭제 요청이 503으로 거부된다. 새 관리자 접속이나 권한 우회는 없다.

| ID | 요청·결과 | 상위 |
| --- | --- | --- |
| API-DELETE-1210-01 | `POST /api/private-data/deletion-preview`의 JSON은 `kind:account/member/meal`, `target_id`, 선택 `member_id`다. 공동 외식은 삭제할 member_id를 반드시 지정한다. 자기 가구 대상·현재 권한을 확인하고 건수·범위·5분 유효 confirmation_token을 반환한다. 토큰에는 원문/프로필 대신 계정·인증 버전·대상·지문만 담는다. | REQ-22~24 |
| API-DELETE-1210-02 | `POST /api/private-data/delete`는 `confirmation_token`, 엄격한 bool `confirmed:true`, 계정 전체 삭제 시 현재 `password`를 받는다. 계정 잠금 후 인증 버전·현재 대상·연결 범위를 다시 확인한다. 만료/변경409·오인증403·대상없음404·권한/RLS/제약 실패503, 미인증401이다. 실패 시 트랜잭션 전체를 롤백한다. 계정 삭제는 FK 연결 데이터와 세션 접근을 제거한다. 구성원 삭제는 해당 개인 식사/외식 참여/관련 대화·알림·파생 분석을 정리하고 공유 추천을 무효화하며 다른 사람의 식사 스냅샷과 공동 재고를 유지한다. | REQ-22~24 |
| API-DELETE-1210-03 | 개인 식사 삭제는 해당 기록과 연결 영양 보완의 이전 스냅샷/알림을 정리한다. 집계는 남은 기록에서 다시 계산한다. settings의 `private_deletion_v1`에는 재실행 차단용 저장 키·조리 ID·삭제 슬롯의 hash·확인 토큰 지문과 복구 알림 상태만 남기고 삭제한 프로필/영양/음식 원문을 복사하지 않는다. 저장된 동일 요청·옛 조리 완료 재생성과 삭제 슬롯의 자동 재안내를 차단하며 삭제를 먹지 않음/영양0으로 바꾸지 않는다. 확인 응답 손실 시 유효한 동일 토큰은 중복 삭제 없이 결과를 반환한다. | REQ-24, REQ-08 |
| API-DELETE-1210-04 | `GET /api/inventory/restoration-offers`로 비차단 알림을 조회한다. 공동 조리의 마지막 연결 식사를 **개별 삭제**했고 실제 cooking 차감 journal이 있을 때만 생성한다. `POST /api/inventory/restoration-offers/<cooking UUID>`는 `action:restore/dismiss`, `confirmed:true`, restore의 `items:[{event_id,item_id}]`를 받는다. 선택한 원래 차감 수량만 같은 단위의 현재 재고에 더하고 기존 restore journal의 중복 방지를 사용한다. 레시피 수량 추정·과거 재고 스냅샷 복원은 하지 않는다. 구성원/계정 일괄 삭제에는 새 복구 알림을 만들지 않는다. | REQ-25~26 |

**NFR-DELETE-1210** — 상위 위 API ID. 전 API는 Bearer/가구 범위와 no-store를 사용한다. 삭제·복구 전에 RLS로 보이는 대상과 실제 반영 건수를 대조하고 거부되면 원래 기록을 유지한다. 운영 활성화에는 DB 담당이 전체 삭제 범위의 SELECT/DELETE 및 필요한 컬럼 UPDATE·FK cascade·관련 RLS를 검토해야 하나, 사용자의 **DB 변경 보류**에 따라 이번에는 수행하지 않는다. 백업/외부 제공업체의 사본을 이 API가 지웠다고 보장하지 않는다. 준비·실행·성공/실패 대응은 [배포 안내](../../deploy/README.md), 실제 합성 검사 결과는 [12월 10일 기록](../team-logs/2026-12-10/전다정.md)을 따른다.

## API-INV-DETAIL-20261209 · LG_KINI 원단위 수동 출고·수정 재요청

상위 FR-019~026, FR-173~177. 2026-12-09 전다정/Codex, `fix/dajeong/inventory-detail-completion`. 아래는 `lg_kini_v2` 코드 계약이며 운영 배포 완료를 뜻하지 않는다.

- **API-INV-DETAIL-01:** `POST /api/data/inventory/events`는 기존 `source=manual`, `action=stock_out`, `client_event_id`, `detected_label`, `ingredient_id`, `inventory_item_id`에 중량 `quantity_g` 또는 원단위 `quantity`·`unit` 중 한 형식만 받는다. 원단위는 선택 재고의 저장 단위와 같아야 하며 0 초과·보유량 이하·최대 1,000,000의 유한 수량만 허용한다. 예: 달걀 `quantity=0.5, unit=개`, 우유 `quantity=12.5, unit=ml`. 질량을 임의 추정하지 않는다. 생성은 201/pending이며 재고는 그대로다.
- **API-INV-DETAIL-02:** `POST /api/data/inventory/events/{event_id}/confirm`은 생성 시 선택한 재고·재료·수량 형식을 그대로 확인한다. 현재 잔량을 다시 검사하고 확정 시 기존 journal trigger로 한 번 차감한다. 같은 확정의 재요청·동시 요청은 같은 이벤트를 반환한다. 단위 불일치·초과·음수·미확인값은 400, 다른 가구 재고는 403이다. 원단위 확정이 g 영양·무구매 보장을 새로 확정하지는 않는다.
- **API-INV-DETAIL-03:** `PATCH /api/data/inventory/items/{item_id}`는 같은 단위 수정 및 단위 생략에도 `client_event_id`를 허용한다. 동일 키·동일 본문은 기존 결과를 반환하며 그 뒤 변경된 잔량을 덮어쓰지 않는다. 같은 키의 다른 수량·단위는 409다. 값이 같은 수정도 요청 키를 기록한다. 단위 변경의 새 lot·기존 출처 보존 계약은 유지한다.
- **API-INV-DETAIL-04:** 화면 수동 출고는 원래 수량·단위를 표시하고 확인 체크 뒤 요청한다. 응답 유실에는 같은 요청 키를 유지하며 성공 후 재고 및 재고 기반 메뉴 캐시를 무효화한다. 구형 중량 출고 계약은 유지한다. 자동 조리 차감은 만료·0 이하·추정 재고를 사용하지 않고 근거 부족 시 `inventory_pending`을 유지한다.
- **API-INV-DETAIL-05** (상위 API-INV-DETAIL-03, API-INVENTORY-STORAGE-01-05) `PATCH /api/data/inventory/items/{item_id}`에 `quantity`, `client_event_id`와 선택 항목인 `name`, `unit`을 보낸다. 이름 수정은 요청 키가 필요하며 앞뒤 공백을 뺀 1~150자의 표시 가능한 이름만 허용한다. `unknown`은 대소문자와 무관하게 거절한다. 이름 또는 단위 변경 시 기존 이력의 이름과 단위를 유지하고 한 트랜잭션에서 원래 입고 건의 잔량을 0으로 조정한 뒤 새 입고 건에 반영한다. 응답의 `inventory_item_id`가 수정 후 식별자다. 같은 요청 키로 이름을 다르게 보내면 409를 반환한다.

검증·한계는 [69번 KPI-INV-DETAIL-20261209](../03_실행가이드/69_시연_및_검수.md#kpi-inv-detail-20261209--재고-세부-동작-검수)를 따른다. 추가 사람 결정은 없으며 커밋·push는 팀 확인 절차를 따른다.

## API-RECOMMEND-SPLIT-01 · LG_KINI 추천 응답 분리 (2026-12-09)

상위 FR-029-SPLIT-01, SCR-RECOMMEND-SPLIT-01. LG_KINI `POST /api/recommendations`와 `GET /api/recommendations/<request_id>`는 일반 후보를 `recommendations`, 충돌 후보를 `allergy_review_candidates`로 반환한다. 일반 후보만 기존 AI 순위 입력 최대4개·최종 최대3개에 포함하고 검토 후보는 같은 하드 조건 검증 후 최대4개로 제한한다. 검토 목록은 `can_start_cooking=false`·`allergen_conflicts`를 유지하며 일반 후보와 중복하지 않는다. 일반 후보가 없으면 `status=no_safe_recommendation`이며 검토 목록만 남을 수 있다. 이 경우에도 확인된 대체안의 준비·미리보기·확인 토큰 흐름은 가능하며 원본 조리 요청은 거부한다. GET은 저장 목록을 같은 기준으로 분리하고 공개 release가 달라지면 두 목록을 모두 비운다. AI 실패는 일반 추천 성공으로 바꾸지 않는다. API 외부 호출·timeout·자동 재시도 정책 변경은 없다.

- 버전: v1 / 작성일: 2026-11-25 / 담당: A
- 기준 코드: `app/services/data_status_api.py`, `inventory_events.py`, `local_identity.py`
- 범위: 로컬 데이터 상태·인식 이벤트·재고 API 및 A 내부 연동 인터페이스
- 추천·조리·섭취·AI handler는 B 담당이며 이 문서에서 신규 구현으로 취급하지 않는다.
- 공통 문서 진입점: [API 계약서](14_API_공통계약_및_추천체인_제안.md#source-73fa29c9e0)

## 1. 공통 규칙

| 항목 | 계약 |
|---|---|
| 서버 | 로컬 Flask, 기본 개발 주소 `http://127.0.0.1:5000` |
| 본문 | 요청/응답 JSON, 요청 `Content-Type: application/json` |
| 인증 | 상태 조회 외 `Authorization: Bearer <LOCAL_SESSION_TOKEN>` |
| 토큰 발급 | 현재 `local_identity.login()` 내부 함수. HTTP 로그인 endpoint는 미구현 |
| 권한 | 가구는 서버가 세션에서 결정. viewer는 조회만, owner/editor는 변경 가능 |
| 식별자 | event_id·inventory_item_id·ingredient_id는 로컬 DB 정수 ID. 외부 식품 ID와 혼용 금지 |
| 재전송 | client_event_id UUID를 같은 논리 이벤트의 모든 재시도에 유지 |
| 시각 | last_applied_at은 SQLite UTC 문자열. 화면에서 Asia/Seoul로 변환 |
| 수량 | 확인 수량은 JSON number의 g 단위. 단위 추정·g/mL 자동 혼용 없음 |
| 추가 필드 | 이벤트 수신/확인 본문은 정의되지 않은 필드 거절 |

예시 토큰은 실제 비밀값이 아닌 자리표시자다. 토큰·가족 데이터는 Supabase·OpenAI·로그에 넣지 않는다.
JSON의 ID·시각·재고 수치는 합성 예시이며 DB의 실제 행 존재를 뜻하지 않는다.
Bearer는 현재 구현 계약이다. 향후 쿠키 인증으로 변경하면 C와 CSRF 처리까지 합의해 계약 버전을 올린다.

## 2. 구현된 HTTP API

추가된 공개 카탈로그/cache endpoint는 [Redis 실행 가이드](../04_작업기록/79_DB_검증기록.md#source-a660b00135)의 HTTP API 절을 따른다.
아래 5개 기존 API의 본문/응답은 유지한다.

| ID | Method | 경로 | 인증 | 성공 |
|---|---|---|---|---|
| A-API-01 | GET | `/api/data/status` | 없음 | 200 |
| A-API-02 | POST | `/api/data/inventory/events` | 로컬 세션·쓰기 | 200 |
| A-API-03 | POST | `/api/data/inventory/events/{event_id}/confirm` | 로컬 세션·쓰기 | 200 |
| A-API-04 | POST | `/api/data/inventory/events/{event_id}/reject` | 로컬 세션·쓰기 | 200 |
| A-API-05 | GET | `/api/data/inventory` | 로컬 세션·조회 | 200 |

### A-API-01 데이터 상태

요청 body와 query parameter 없음. 서버가 읽는 것은 **로컬** release pointer다.

```json
{
  "dataset_mode": "private",
  "releases": [],
  "catalog_projection": "not_connected_to_recommendation_engine",
  "supabase": {
    "purpose": "public_food_catalog_and_daily_metrics",
    "automatic_export_enabled": false,
    "catalog_sync_enabled": false
  },
  "authentication": {
    "repository_available": true,
    "http_enforced": false,
    "inventory_events_http_enforced": true
  }
}
```

| 필드 | 의미 |
|---|---|
| dataset_mode | private 또는 demo. 인증·암호화 완료 여부가 아님 |
| releases[] | 각 행은 source_code, release_id(UUID 문자열), cache_version(양의 정수) |
| catalog_projection | 현재 외부 카탈로그→추천 엔진 반영이 연결되지 않았음을 표시 |
| automatic_export_enabled | 자동 운영 지표 전송 비활성 |
| catalog_sync_enabled | Supabase→로컬 자동 카탈로그 동기화 비활성 |
| http_enforced | 기존 API 전체에는 아직 인증이 적용되지 않음 |
| inventory_events_http_enforced | 이 문서의 보호된 A API에는 인증 적용 |

이 응답은 ThinQ 연결 상태·실시간 Supabase ping·재고 최신성 보증이 아니다.
DB 오류는 현재 별도 JSON 래핑 없는 500일 수 있다. C는 일반 상태 조회 실패를 표시한다.

### A-API-02 인식 이벤트 수신

```json
{
  "client_event_id": "550e8400-e29b-41d4-a716-446655440000",
  "source": "mock",
  "action": "stock_in",
  "detected_label": "두부",
  "confidence": 0.99
}
```

| 필드 | 필수 | 형식·제약 |
|---|---|---|
| client_event_id | 예 | UUID. 프레임마다 새 ID를 만드는 방식은 금지하고 출입 이벤트 단위로 유지 |
| source | 아니오 | mock/yolo/manual. 기본 mock. 모델 실행 여부를 서버가 증명하는 값은 아님 |
| action | 예 | stock_in/stock_out. 검출→추적→방향 판정은 인식 모듈 책임 |
| detected_label | 예 | 문자열 길이 1~100. 로컬 전용이며 표준 재료 ID로 자동 확정하지 않음 |
| confidence | 아니오 | null 또는 유한한 0~1 숫자. 기본 null. 자동 반영 기준으로 사용하지 않음 |

household_id, quantity_g, 이미지·영상·파일 경로 등 추가 필드는 400으로 거절한다.

```json
{
  "event_id": 1,
  "client_event_id": "550e8400-e29b-41d4-a716-446655440000",
  "source": "mock",
  "is_demo": true,
  "action": "stock_in",
  "detected_label": "두부",
  "confidence": 0.99,
  "status": "pending_confirmation",
  "requires_confirmation": true,
  "inventory_item_id": null
}
```

status는 pending_confirmation/applied/rejected. is_demo는 source=mock 여부다.
신규 수신은 pending이며 재고를 변경하지 않는다. 동일 UUID·동일 정규화 본문은 저장된 이벤트의
**현재 상태**를 반환한다. 이미 applied라면 재수신 응답도 applied일 수 있다. 다른 본문은 409.

### A-API-03 재고 반영 확인

path event_id는 A-API-02가 반환한 ID다. 입고와 출고 모두 표준 ingredient_id를 사용한다.

입고 예:

```json
{"ingredient_id":4,"quantity_g":200,"expiry_date":"2027-01-01"}
```

출고 예:

```json
{"ingredient_id":4,"quantity_g":100,"inventory_item_id":12}
```

| 필드 | 필수 | 형식·제약 |
|---|---|---|
| ingredient_id | 예 | 양의 JSON 정수, 문자열·bool 불가. 활성 재료 ID여야 함 |
| quantity_g | 예 | 0 초과~1,000,000 이하의 유한한 JSON number. 문자열·bool 불가 |
| inventory_item_id | 출고만 예 | 양의 JSON 정수. 같은 가구·재료의 재고여야 함. 입고는 생략 또는 null |
| expiry_date | 아니오 | YYYY-MM-DD 또는 null. 출고에는 생략/null만 허용 |

성공은 A-API-02의 이벤트 응답 형식으로 status=applied, requires_confirmation=false,
inventory_item_id가 채워진다. 입고는 매번 새 lot를 만들며 기존 lot에 자동 합산하지 않는다.
출고 잔량 초과는 400이며 이벤트·수량·버전·감사 기록이 모두 롤백된다.
같은 확인 본문 재시도는 중복 반영하지 않고 200, 다른 본문은 409.

**requires_confirmation=false는 재고 변경 승인만 의미한다.** 새 입고의 data_status는
needs_confirmation이며 라벨·알레르기·영양·신선도 안전 판정을 대신하지 않는다.
expiry_date의 날짜 형식은 검사하지만 과거 날짜를 입고에서 자동 거절하지 않는다.
보관/섭취 적합성은 B의 기존 정책과 별도로 확인해야 한다.

### A-API-04 이벤트 거절

body 없음. 현재 서버는 body를 사용하지 않는다.

```json
{"event_id":1,"status":"rejected","requires_confirmation":false}
```

pending→rejected, rejected 재요청은 200. applied 거절은 409.
이미 반영한 재고를 보정하려면 별도 stock_in/stock_out 이벤트를 생성한다.

### A-API-05 가구 재고 스냅샷

body/query 없음. 자신의 세션 가구만 조회한다.

```json
{
  "items": [{"id":12,"ingredient_id":4,"name":"두부","quantity_g":200,"expiry_date":"2027-01-01","data_status":"needs_confirmation"}],
  "inventory_version": 1,
  "last_applied_at": "2026-11-25 03:00:00",
  "pending_event_count": 0,
  "source": "local_sqlite",
  "cloud_inventory_export_enabled": false
}
```

expiry_date/last_applied_at은 null일 수 있다. 현재 목록은 페이지 나눔 없이 0g 재고도 포함한다.
inventory_version은 **A 확인 API로 적용한 변경만** 센다. 기존 재고 추가 handler나 수동 SQL의
수정까지 추적하는 전역 버전이 아니다. 목록·버전·대기 수의 조회를 하나의 read transaction으로
고정하는 기능도 아직 없으므로 동시 변경 중 일관된 특정 시점 스냅샷을 보장하지 않는다.
버전은 UI 갱신 힌트로 쓰고 추천의 안전성·최신성 보증으로 쓰지 않는다.
데모 구분은 데이터 상태 API의 dataset_mode 및 인식 이벤트의 is_demo와 함께 표시한다.

## 3. 공통 오류와 C 처리

| HTTP | 실제 error 값 | C 처리 |
|---|---|---|
| 400 | 재료·수량·이벤트 형식을 확인하세요. | 입력 수정, 재고 변경 성공 표시 금지 |
| 401 | 로컬 로그인 세션이 필요합니다. | 로그인/세션 확보 안내 |
| 403 | 세션 또는 가구 권한을 확인하세요. | 재인증 또는 권한 안내. 다른 가구 ID로 재시도 금지 |
| 404 | 이벤트를 찾을 수 없습니다. | 가구/화면 상태 재조회. 타 가구 이벤트 존재도 노출하지 않음 |
| 409 | 이벤트 ID 또는 반영 상태가 충돌합니다. | 성공으로 덮지 말고 상태 재확인 |
| 500 | JSON error 보장 없음 | 일반 실패 안내. 무제한 자동 재시도 금지 |

```json
{"error":"이벤트 ID 또는 반영 상태가 충돌합니다."}
```

현재 별도 기계용 error_code는 없다. 입력 형식 검증이 DB 세션 조회보다 먼저인 경로에서는
잘못된 토큰과 잘못된 본문을 함께 보내면 400이 먼저 반환될 수 있다.
네트워크 응답 유실 시 동일 UUID와 동일 확인 본문으로 재시도한다.
event_id별 상세 GET·대기 이벤트 목록 API는 아직 없으므로 이미 만든 ID를 C가 화면 상태에서 보존해야 한다.

## 4. A 내부 인터페이스 — HTTP endpoint가 아님

| 모듈/함수 | 입력·결과 | 구현 상태 |
|---|---|---|
| local_identity.create_account | 가구·계정명·비밀번호 → 계정 UUID | 구현. 로컬 관리/테스트 전용, HTTP 가입 없음 |
| local_identity.login/authorize/revoke | 로컬 토큰 발급·가구/역할 확인·폐기 | 구현. 기본 1시간/최대 24시간, 토큰 해시 저장 |
| create_meal_for_session | 토큰·참여자·식사 종류 → 식사 ID | 구현. B handler에는 미연결 |
| catalog_repository.stage/validate | source·정규화 rows·revision → release/검증 결과 | 로컬 구현 |
| catalog_repository.publish/rollback | 검증/권리 승인 후 pointer 변경, cache version 증가 | 로컬 구현. 원격 writer는 예정 |
| SupabaseMetricsRepository.write_daily_snapshot | 고정 4필드 일별 절대 합계 → REST upsert | adapter 구현. 실제 키 연결/자동 집계 미실행 |

지표 allowlist: metric_date, metric_code, sample_count, total_value.
metric_code: recommendation_latency/recommendation_success/api_error/cache_hit/cache_miss/import_success/import_failure.
sample_count는 1 이상 정수, total_value는 0 이상 유한값. 지연 total_value 단위는 ms 합계다.
단일 writer가 절대 합계를 보내야 하며, 증분 count를 같은 날짜에 덮어쓰면 안 된다.
추가 개인정보 필드는 네트워크 호출 전에 차단한다.

## 5. CLI 운영 명세

`scripts/database/init_database.py [--path PATH] [--demo]`: 새 DB만 생성. 기본은 빈 private DB.
기존 파일 덮어쓰기는 거절한다. DB 파일·백업은 Git에서 제외한다.

```powershell
python scripts/catalog/import_catalog.py --db app/data/kini.sqlite3 stage --source mfds_nutrition --revision 2026-11-25 --input public-foods.json
python scripts/catalog/import_catalog.py --db app/data/kini.sqlite3 validate --release RELEASE_UUID
python scripts/catalog/import_catalog.py --db app/data/kini.sqlite3 publish --release RELEASE_UUID
python scripts/catalog/import_catalog.py --db app/data/kini.sqlite3 rollback --source mfds_nutrition --release PREVIOUS_RELEASE_UUID
```

stage source: mfds_nutrition/mfds_recipe/10000recipe. format 기본 normalized,
mfds_recipe는 `--format cookrcp01`로 저장한 공식 응답 JSON 정규화 지원.
validate는 통과 시 exit 0, 격리 시 exit 1. 이용 조건 승인 UI/CLI는 없고 운영자가 근거 확인 후 별도 관리한다.
이 CLI는 SQLite용이며 Supabase 자동 upload/download 기능이 아니다.

## 6. 후속 계약 — 현재 호출 금지

반복 조회·cache provider의 내부 계약과 TTL/무효화/공개 데이터 allowlist는
[반복 패턴 및 캐시 설계](18_A_반복패턴_및_캐시_설계.md)에 추가했다.
공개 food/recipe 조회와 인증된 cache 상태 endpoint가 추가됐다. 이들의 cache.status만 hit를 표시하며
기존 추천 응답이 cache hit를 제공한다고 가정하지 않는다. FAQ/RAG 캐시는 아직 후속 계약이다.

가상 기기 목록/상태, 로그인 HTTP, 대기 이벤트 목록/상세, 카탈로그 검색·원격 동기화,
Redis 상태/TTL·무효화 API는 예정이다. 경로·schema는 아직 확정하지 않았으므로
C는 기존 설명의 `/api/devices` 등을 구현된 API로 가정하지 않는다.
B 상태 recommendations_available/no_safe_recommendation/privacy_blocked/api_error/stale_unvalidated는
추천 계약에서 유지하고 A 이벤트 상태 pending_confirmation/applied/rejected와 혼용하지 않는다.

## 7. 검증 근거

tests/test_inventory_events.py, tests/test_data_platform.py.
확인 항목: 인증, 가구 격리, 추가 필드 차단, 형식/수량 검사, 재시도, 거절, 원자성,
동시 잔량 초과 차단, release/누락값, 지표 개인정보 차단.
전체 실행 결과는 [개발 현황](../04_작업기록/60_A_개발현황_이력.md)에 기록한다.
C의 화면 mock은 `tests/fixtures/api_contract/a_*.json`을 사용한다. 실제 API 연결 성공 증거로 취급하지 않는다.


## API-CUISINE-1213 · 음식 유형 조건과 compact 조건 호환

**API-CUISINE-1213-01** — 상위 API-RECOMMEND-PAGE-1211, SCR-RECOMMEND-01. 2026-12-13 전다정 작업을 지원하는 Codex 작성. 요청 `cuisine`은 `korean`(한식), `western`(양식), `chinese`(중식), `japanese`(일식), `other`(기타), `null`이다. 기존 평면 요청을 유지하며, LG_KINI HTTP 경계에서 `menu:{name:null,cuisine:"japanese"}`를 `desired_menu/cuisine`으로 변환한다. 음식 유형은 후보 조회의 LIMIT 이전과 최종 후보 검증에서 같은 이름 근거를 사용하며, `public.recipes.cuisine`이 채워진 운영 데이터에서는 저장 분류를 우선한다. 중식은 마파·짬뽕·짜장·탕수 등, 일식은 초밥·우동·소바·규동·라멘 등 명시적 이름 근거로 제한한다. 일반 볶음밥·카레·라면만으로는 분류하지 않는다. `category`는 식사 용도, `cuisine`은 음식 계열로 분리하며, 2026-12-15 운영 DB의 읽기 전용 조회에서 `public.recipes.cuisine` 컬럼·검증 제약·조회 인덱스와 분류 데이터가 확인됐다. 런타임 역할로는 Supabase 마이그레이션 이력 등록 여부를 확인할 수 없었다. 새 DB에는 `deploy/lg-kini-greenfield/20261215090000_kini_recipe_cuisine.sql`을 승인된 마이그레이션 역할로 적용한다. 누락 가능성이 있는 보수적 규칙이며 완전한 음식 문화 분류를 보장하지 않는다.

**API-CUISINE-1213-02** — 상위 API-CUISINE-1213-01. compact 조건의 8개 항목은 `meal_type`, `cook_time_limit_minutes`, `menu`, `purchase_allowed`, `nutrition_focus`, `ingredient_rules`, `excluded_catalog_recipe_ids`, `target_recipe_id`다. 가구·참여자는 기존 인증·요청 범위로 따로 유지한다. `target_recipe_id`는 기존 `inventory_recipe_external_id`로 변환한다. `ingredient_rules`의 `exclude/required/main`은 기존 제외/필수/주재료로 변환하며 main은 필수 포함이다. `optional`과 `priority`는 내부 `ingredient_preferences`에 보존하여 로컬 후보 순위에만 반영하고 필수 조건으로 승격하지 않는다. 우선 활용은 `reason:user_priority/user_confirmed_storage_age`, `use_within_days:null 또는 0~365`를 받는다. 이름·역할이 중복되거나 제외와 우선 활용이 충돌하면 400이다. 평면 값과 compact 값이 충돌해도 400이며, 내부 저장·대화 응답은 기존 정규화 형식을 사용한다. 기존 저장 행의 일괄 변환은 수행하지 않는다.

**API-CUISINE-1213-03** — 상위 API-CUISINE-1213-01~02. 새 요청에서 구매 허용을 생략하면 false다. 화면의 초기 체크도 해제한다. 명시적 true와 기존 저장 값은 유지한다. 기존 상온 기본 재료 취급은 변경하지 않으며, 냉장 재료의 중량·보유량을 확인할 수 없는 경우 구매 불가 조건을 통과시키지 않는다. 조건에 맞는 추천이 없으면 `no_safe_recommendation`과 조건 완화 확인 안내를 반환한다. 다른 음식 유형으로 자동 대체하지 않는다. 알레르기 대체 검토 후보는 기존 정책에 따른 별도 목록이다.

**API-CUISINE-1213-04** — 상위 API-CUISINE-1213-01. 텍스트·음성의 양식/중식/일식 변경은 제안→명시적 확인→재추천 순서를 유지한다. 저장 대화와 일반 대화 모두 음식 유형을 요약에 표시하고 재요청·이후 요청에 보존한다. 다른 미지원 조건이 섞인 발화는 일부만 반영하지 않고 확인 질문을 한다. 외부 AI로 전달하는 프로필·대화 동의 정책은 기존과 같다. 새 재료 선택·우선 활용의 이름과 ID는 로컬에서 소비하고 외부 순위 payload에 추가하지 않는다.

**NFR-CUISINE-1213** — 상위 위 API ID. 운영 DB 데이터·DDL·권한 변경 없음. 운영 적용은 [배포 기준](../../deploy/README.md)을 따르며 이 문서는 배포 완료 기록이 아니다. 운영 서버 적용·실제 마이크 검증은 [확인 필요]. 격리 검증은 [시연·검수](../03_실행가이드/69_시연_및_검수.md)의 CUISINE-1213 항목을 따른다.
