# API 공통계약 및 추천체인 제안

각 절은 원문 작성 시점의 설계·제안·검증이다. 원문의 ID·날짜·환경·한계·복구 근거를 유지하며 현재 운영 상태와 구분한다.

<a id="source-73fa29c9e0"></a>
## API_계약서

원문: [API_계약서](https://github.com/Dajeong0315/KINI/blob/8327222b2a45a1fe100e1f177cae4ec6eec9e843/docs/api/API_%EA%B3%84%EC%95%BD%EC%84%9C.md)

<a id="source-73fa29c9e0-api-계약서--a-데이터-상태-v1"></a>
### API 계약서 — A 데이터 상태 v1

2026-11-25. 이 문서는 공통 계약 진입점과 A 데이터 API 요약이다.
A의 상세 필드·권한·예외·현재 한계는 [A API 명세서](15_A_API_명세서.md)를 기준으로 한다.
B의 추천/조리 API와 C의 UI 계약은 담당자가 별도로 추가한다.

`GET /api/data/status` — 읽기 전용, 요청 body 없음, 로컬 DB만 조회한다.

성공 HTTP 200 예:

```json
{
  "dataset_mode": "private",
  "releases": [],
  "catalog_projection": "not_connected_to_recommendation_engine",
  "supabase": {"purpose": "public_food_catalog_and_daily_metrics", "automatic_export_enabled": false, "catalog_sync_enabled": false},
  "authentication": {"repository_available": true, "http_enforced": false, "inventory_events_http_enforced": true}
}
```

releases의 각 항목: source_code, release_id(UUID), cache_version(양의 정수).
private는 빈 개인용 DB 모드이며 인증 완료나 암호화 완료를 의미하지 않는다.
demo는 기존 데모 seed DB를 의미한다. 공식 catalog가 있다고 demo 가족이 실제 데이터가 되지 않는다.
Supabase 항목은 목적과 자동 업로드 활성 여부만 알리며 연결 성공을 주장하지 않는다.
기기 동기화 상태는 아직 구현하지 않아 이 응답에 포함하지 않는다.

금지 필드: 사용자/가구/기기 ID, 이름, 알레르기, 영양 목표, 대화, 경로, 토큰, 키.
warnings/requires_confirmation/data_quality는 추천 품질 필드라 이 상태 API에서 생성하지 않는다.
실패: DB 접근/스키마 초기화 실패 시 HTTP 500. C는 상태 확인 실패를 표시하고 기존 추천의 유효성을 추정하지 않는다.
이 endpoint 실패로 재고가 최신이라고 표시하면 안 된다.

인증 API는 아직 제공하지 않는다. local_identity.py는 HTTP endpoint가 아닌 repository 계약이다.
실제 개인정보를 다루는 기존 추천/조리 endpoint 인증 연결은 B와 협의 후 진행한다.

<a id="source-73fa29c9e0-a-재료-인식재고-이벤트-api-v1"></a>
#### A 재료 인식·재고 이벤트 API v1

다음 endpoint는 모두 `Authorization: Bearer <로컬 세션 토큰>`을 요구한다.
이 토큰은 Supabase/OpenAI/ThinQ 토큰이 아니다. HTTP 로그인 발급 endpoint는 아직 없으며
local_identity.login() repository에서 발급한 토큰을 사용한다. 브라우저 토큰 보관 방식은 로그인 통합 때 확정한다.
요청에 household_id를 받지 않는다. 세션에서 서버가 가구를 결정한다.
가구별 이력·재고는 로컬 전용이며 외부 클라우드에 전송하지 않는다.

<a id="source-73fa29c9e0-post-apidatainventoryevents"></a>
##### POST /api/data/inventory/events

```json
{"client_event_id":"550e8400-e29b-41d4-a716-446655440000","source":"mock","action":"stock_in","detected_label":"두부","confidence":0.99}
```

source: mock/yolo/manual. action: stock_in/stock_out. UUID는 출입 이벤트마다 하나를 생성하고
같은 이벤트 재시도 시 유지한다. 새 프레임마다 새 UUID를 만드는 방식은 중복 방지가 아니다.
YOLO가 단순 검출한 프레임을 입출고 이벤트로 바꾸는 tracking/방향 판정은 인식 모듈 담당이다.
quantity_g, household_id, 이미지/영상/파일 경로 등 정의되지 않은 필드는 거절한다.

성공 HTTP 200:

```json
{"event_id":1,"client_event_id":"550e8400-e29b-41d4-a716-446655440000","source":"mock","is_demo":true,"action":"stock_in","detected_label":"두부","confidence":0.99,"status":"pending_confirmation","requires_confirmation":true,"inventory_item_id":null}
```

이 응답은 재고 변경 성공이 아니라 확인 대기 성공이다. confidence가 높아도 무게·소비기한을 추정하지 않는다.
같은 UUID·내용 재전송은 같은 결과, 같은 UUID·다른 내용은 409.

<a id="source-73fa29c9e0-post-apidatainventoryeventsevent_idconfirm"></a>
##### POST /api/data/inventory/events/{event_id}/confirm

입고 예:
```json
{"ingredient_id":4,"quantity_g":200,"expiry_date":"2027-01-01"}
```
출고 예:
```json
{"ingredient_id":4,"quantity_g":100,"inventory_item_id":12}
```

성공 HTTP 200, 위 이벤트 응답에서 status=applied, requires_confirmation=false, inventory_item_id가 채워진다.
이 requires_confirmation은 **이벤트 반영 확인**이며 재료의 알레르기·라벨·신선도 검증을 뜻하지 않는다.
새 입고 재고의 data_status는 needs_confirmation으로 남는다. 기존 B의 품질 검사를 우회하지 않는다.
입고는 lot별 새 재고를 만들며 item ID를 받지 않는다. 출고는 가구·재료·재고 ID와 잔량을 검사한다.
잔량 초과는 전체 롤백. 같은 확인 내용 재시도는 추가 반영 없음, 다른 확인 내용은 409.
재고 변경·이벤트 완료·inventory_version 증가는 하나의 BEGIN IMMEDIATE 트랜잭션이다.

<a id="source-73fa29c9e0-post-apidatainventoryeventsevent_idreject"></a>
##### POST /api/data/inventory/events/{event_id}/reject

body 없음. pending 이벤트를 rejected로 바꾸며 재고는 변경하지 않는다.
이미 applied인 이벤트는 거절할 수 없고 별도 보정 이벤트를 사용한다.

<a id="source-73fa29c9e0-get-apidatainventory"></a>
##### GET /api/data/inventory

```json
{"items":[],"inventory_version":0,"last_applied_at":null,"pending_event_count":0,"source":"local_sqlite","cloud_inventory_export_enabled":false}
```

items 각 항목은 id, ingredient_id, name, quantity_g, expiry_date, data_status다.
last_applied_at은 SQLite UTC 시각이며 C가 Asia/Seoul로 변환한다.
이 API는 기존 /api/inventory(JSON 파일)를 변경하지 않는다. C는 새 경로로 전환하고 B와 재고 기준을 통일한다.

공통 실패: 토큰 없음 401, 세션/가구/쓰기 권한 오류 403, 가구 소속 이벤트 없음 404,
잘못된 입력/잔량 부족 400, 멱등 ID·상태 충돌 409. C는 실패 시 재고를 성공으로 표시하지 않는다.


---

<a id="source-eff3c7f25a"></a>
## API_계약서_v1_초안

원문: [API_계약서_v1_초안](https://github.com/Dajeong0315/KINI/blob/8327222b2a45a1fe100e1f177cae4ec6eec9e843/docs/api/API_%EA%B3%84%EC%95%BD%EC%84%9C_v1_%EC%B4%88%EC%95%88.md)

<a id="source-eff3c7f25a-api-계약-v1-초안--ai-추천-안전-체인"></a>
### API 계약 v1 초안 — AI 추천 안전 체인

> `docs/02_기술문서/14_API_공통계약_및_추천체인_제안.md`가 현재 없으므로, 기존 Flask handler와 `tests/fixtures/api_contract/recommendation_ai_v1.json`를 바탕으로 역할 B가 제안하는 초안이다. 팀 합의 전에는 canonical 계약으로 간주하지 않는다.

<a id="source-eff3c7f25a-post-apirecommendations"></a>
#### `POST /api/recommendations`

기존 구조화 요청을 유지한다. `household_id`와 `participant_ids`는 로컬 규칙 엔진 전용이며 OpenAI로 전송하지 않는다. `desired_menu` 같은 자유 텍스트가 있으면 외부 AI 체인은 `privacy_blocked`로 종료한다.

`excluded_ingredients`도 외부 전송용 원문 필드가 아니다. 로컬 `ingredients`의 활성 canonical 항목과 정확히 일치할 때만 로컬 규칙 엔진이 내부 코드로 정규화한다. 외부 payload에는 해당 내부 ID 대신 요청 범위의 `constraint_1` 같은 임시 코드만 보낸다. 일치하지 않는 값은 외부 payload에서 제거하며, 민감정보 패턴이면 `privacy_blocked`로 종료한다.

```json
{
  "household_id": 1,
  "participant_ids": [1, 3],
  "meal_type": "dinner",
  "cook_time_limit_minutes": 30,
  "purchase_allowed": false,
  "excluded_ingredients": ["shrimp"]
}
```

모든 응답은 기존의 `data_quality`, `warnings`, `requires_confirmation`을 유지한다. 상태는 다음 중 하나다.

| status | recommendations | 의미 |
| --- | --- | --- |
| `recommendations_available` | 검증 후보만 포함 | 규칙 엔진 통과 후 AI 설명이 검증됨 |
| `no_safe_recommendation` | 빈 배열 | 로컬 규칙 엔진이 안전 후보를 찾지 못함 |
| `privacy_blocked` | 빈 배열 | 자유 텍스트 또는 식별·상세 건강 정보가 안전하게 최소화되지 않음 |
| `api_error` | 빈 배열 | timeout, API 오류, malformed AI response |
| `stale_unvalidated` | 기존 저장 결과 | published reference 변경 뒤 재검증 필요 |

`api_error`의 `message`는 반드시 다음 의미를 유지한다: `AI 연결 오류로 추천을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.`

`ai_explanation`은 `recommendations_available`일 때만 추가되며, API 응답에서는 로컬 recipe ID와 고정된 로컬 설명만 포함한다. OpenAI에는 recipe ID가 아닌 `candidate_1` 같은 요청 범위 임시 코드만 전송하고, 응답 코드는 로컬에서 다시 매핑한다. 모델의 요약·후보별 자유 문장은 사용자에게 표시하지 않는다. 메뉴, 영양값, 알레르기·안전 판정은 이 필드로 변경할 수 없다. 후보 코드가 하나라도 누락·중복·추가되면 `api_error`로 종료한다.

OpenAI payload의 후보 사실에는 임시 후보 코드, 유효 범위의 조리 시간, 수치형 영양 요약, 명시 허용된 코드만 포함한다. 후보명·경고 원문·제외 사유 원문·로컬 DB ID는 포함하지 않는다.

외부 전송 예시(가상 데이터):

```json
{
  "schema_version": "ai-recommendation-v1",
  "participant_count": 2,
  "meal_type": "dinner",
  "cook_time_limit_minutes": 20,
  "purchase_allowed": false,
  "constraint_codes": ["constraint_1"],
  "validated_candidates": [{
    "candidate_code": "candidate_1",
    "cook_time_minutes": 18,
    "nutrition_per_serving": {"energy_kcal": 310, "protein_g": 18, "sodium_mg": 420},
    "recommendation_reason_codes": ["PERSONALIZED"]
  }],
  "excluded_reason_codes": ["allergen_conflict"]
}
```

<a id="source-eff3c7f25a-역할-c-전달-사항"></a>
#### 역할 C 전달 사항

`app/templates/index.html`에는 추천 뷰 바깥에 고정 `reason-card`가 남아 있다. `privacy_blocked`, `api_error`, `no_safe_recommendation`일 때도 정적 메뉴·영양·개인 이름이 표시될 수 있으므로, 역할 C는 해당 카드를 추천 결과 상태에 종속시키거나 제거해야 한다. 역할 B는 C 소유 HTML/CSS/JS를 수정하지 않는다.

<a id="source-eff3c7f25a-post-apivoicerecommendations"></a>
#### `POST /api/voice/recommendations`

기존 multipart contract를 유지한다. 음성 원본과 전사 원문은 로컬 STT/파싱에만 사용하고 OpenAI payload에는 넣지 않는다. AI 체인 실패 시 위와 동일한 `api_error` 응답이며 추천 후보를 포함하지 않는다.

<a id="source-eff3c7f25a-저장과-재조회"></a>
#### 저장과 재조회

추천 및 음성 추천은 AI 체인 최종 상태를 확정한 뒤 결과와 표시된 후보를 함께 저장한다. `api_error`, `privacy_blocked`, `no_safe_recommendation`에는 후보 및 후보 표시 기록을 저장하지 않는다. `GET /api/recommendations/<request_id>`는 저장된 최종 상태를 반환한다. 이전 버전에서 AI 체인 검증 기록 없이 저장된 추천은 `stale_unvalidated`로 처리하고 후보를 표시하지 않는다. 해당 이전 결과로 후보 피드백이나 조리 세션을 시작할 수 없으며 다시 추천을 요청해야 한다.


---
