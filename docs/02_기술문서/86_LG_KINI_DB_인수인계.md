# LG_KINI DB 인수인계

**TBL-LGK-014-REF-20261208 · 상위 TBL-LGK-014 / FR-018~FR-025, FR-042.** 2026-12-08 식자재 4,063종을 점검하고 단위 환산을 15건에서 120건(46종)으로 보완했다. 기존 규칙은 유지했고 추가 105건은 출처·조건을 기록한 추정값이다. 기본 단위 환산 미확보 18종과 레시피의 다른 단위 미확보 목록은 [작업 기록·전수 CSV·복구 검증](../team-logs/2026-12-08/김재웅.md)에 있다. 이 데이터 보완은 앱의 추정 규칙 자동 확정 정책 변경이나 서버 배포를 포함하지 않는다. 아래 초기 건수는 당시 기록으로 보존한다.

**TBL-LGK-013-GRAM-DISPLAY · 상위 TBL-LGK-011, TBL-LGK-013, TBL-LGK-014.** 같은 날 후속 적용으로 환산표는 식자재 46종·46행이다. 단위별 환산과 출처는 대표 행의 JSON에서 조회한다. 레시피 1,385건에는 `cooking.재료_g_표시`가 있으며, 사용자에게 보여 주는 재료 합계는 여기에서 읽는다. 레시피 상세 API는 `ingredients_display_text`에 g 표시 목록을 추가한다. 추정값은 `약`, 총량을 계산할 수 없는 항목은 `분량 확인 필요`로 표시한다. 원문의 양과 조리 구분은 기존 필드에 남아 영양·재고 계산에서 쓰인다. 상세 API와 화면 코드는 로컬에서 검증했다. 운영 서버는 이 작업에서 배포하지 않았다. [후속 작업 기록](../team-logs/2026-12-08/김재웅.md#log-conversion-007--환산-중복과-레시피-g-표시)을 따른다.

2026-12-03 · 담당 김재웅 · 새 Supabase `LG_KINI` · 기준 브랜치 `feat/jaewoong/lg-kini-db-handoff`

스키마와 테이블의 역할·용도는 [스키마·테이블 정리 PDF](86_LG_KINI_스키마_테이블_정리_2026-12-03.pdf)에 정리했다. 새 `LG_KINI`의 12개 스키마와 63개 기본 테이블 및 재고 조회 뷰을 다루며, 데이터 건수는 2026-12-03 NULL 점검 문서의 스냅샷이다.

**TBL-LGK-011-SERVINGS-02 · 2026-12-07 인분 보완** — 상위: TBL-LGK-011 / FR-029~FR-040.
사용자 요청에 따라 원문 1건을 복원하고 1,310건에 재료량 기반 추정 인분을 저장했다. 후속 원본 사이트 재조사로 수박비빔국수 1건의 1인분을 추가 확인했다. 이후 사용자의 명시 요청으로 인분 미정 레시피 16행과 연결 재료 142행을 삭제했다. 현재 레시피 1,385건이며 인분 NULL은 0건이다. `servings` 칼럼은 유지했다. 수박비빔국수의 재료 목록 불일치는 미해결로 별도 표시했다.
`servings`가 비어 있지 않아도 원문 확정값이라고 단정하지 않는다. `cooking.인분추정.status`와 `sources.evidence`로 추정·보류를 구분한다.
**KPI-LGK-SERVINGS-REVIEW-01 · 후속 타당성 점검(2026-12-07)** — 상위: TBL-LGK-011-SERVINGS-02. 추정 1,310건 전수 자동 대조와 경고 항목 원문 검토에서 단위 환산·부분 문자열 분류·분량 근거 문제 26건이 미해결로 남았다. 누락 0건을 타당성 통과로 해석하지 않는다. “이상 없으면 main 반영” 조건을 충족하지 못해 이번 점검에서는 DB 수정과 Git 반영을 진행하지 않았다. 상세 사례와 범위는 작업 기록 LOG-SERVINGS-006을 따른다.
**KPI-LGK-WEIGHT-01 · 후속 표시 구현·실제 DB 반영(2026-12-07)** — 상위: KPI-LGK-SERVINGS-REVIEW-01 / TBL-LGK-011-WEIGHT-01. 사용자가 예측 중량 표시를 요청하여 환산·분류 결함을 수정하고 추정 인분 33건을 보완했다. 전체 1,385건에 `cooking.중량추정`을 저장했고 이 중 225건은 메뉴 유형 기준 참고 예측이다. 원문·분량 재검토가 필요한 42건은 별도 상태로 남겨 자동 추천에서 제외한다. API·모바일·냉장고 화면 코드와 합성 검증을 포함하며, 운영 서버의 새 코드 배포 여부는 별도 확인이 필요하다. 상세 방법과 검증은 LOG-SERVINGS-007을 따른다.
[판단 기준·실제 DB 검증·보류 목록·복구 방법](../team-logs/2026-12-07/김재웅.md)을 확인한다. 아래 2026-12-03의 수치는 당시 기록으로 보존한다.

현재 핵심 ERD와 178개 컬럼 정의는 [데이터 설계](85_LG_KINI_데이터설계.md)를 기준으로 한다. 실제 역할 권한은 [Supabase 구현 대조](34_Supabase_구현대조.md)에 있으며, `service_role`은 `public` 카탈로그의 쓰기 권한도 보유한다.

## 다음 창에서 이어가기

- 팀 저장소는 `Dajeong0315/KINI`, 개인 포크는 `brian180099/KINI`다. 두 저장소의 `feat/jaewoong/lg-kini-db-handoff`는 같은 변경을 가리킨다. 팀 기준점은 `29e5623`이다.
- Supabase에서 조회할 프로젝트는 `LG_KINI` (`rgmtyjsmojsfqzdzawvu`)다. 이전 프로젝트는 `zyjrwychceuxxfdproev`다. 새 창에서 DB 도구의 대상 프로젝트를 확인한 뒤 작업한다. [LG_KINI 대시보드](https://supabase.com/dashboard/project/rgmtyjsmojsfqzdzawvu)
- 이 문서는 작업 재개용이다. 초기 구조와 수집 이력은 [초기 구축 기록](87_LG_KINI_초기구축.md), 영양 원본과 보완 기준은 [영양 보완 기록](89_LG_KINI_영양보완.md), 최종 결측 건수와 이유는 [NULL 전수 점검](88_LG_KINI_NULL_점검_2026-12-03.md)에 있다. 이 중 현재 집계는 NULL 점검을 기준으로 한다.

## 적용된 구조와 데이터

| 스키마 | 테이블 | 역할 |
| --- | ---: | --- |
| `kini_private` | 9 | 계정·가족·냉장고·실재고·재고 이벤트·추천·조리·식사·로그 |
| `public` | 5 | 식자재·레시피·음식 영양·레시피 재료·환산 규칙 |
| `sources` | 5 | 출처·릴리스·활성 릴리스·원천 응답·보완 근거 |

초기 핵심 업무 테이블은 19개, 핵심 SQL 컬럼은 178개다(별도 재고 연동 영역 제외). Supabase 관리 스키마는 서비스에서 계속 쓰인다. 새 업무 테이블의 RLS와 직접 조회 권한은 초기 구축 기록에 있다. 조직의 대시보드 Developer 역할과 앱 DB 접속 권한은 각각 관리한다.

- 레시피 1,152건은 식품안전나라 `COOKRCP01`의 기존 KINI 수집본을 사용했다. 음식 영양 19,769건은 공식 음식 CSV 19,669건과 기존 식약처 음식 영양 API 검증본 100건이다. 서로 다른 릴리스와 원천 레코드로 보존했다. 음식의 `basis_amount`와 `basis_unit`을 합쳐 읽는다. 예를 들어 `100`과 `g`는 영양값이 100g 기준이라는 뜻이다. [레시피 API](https://www.foodsafetykorea.go.kr/api/newDatasetDetail.do?svc_no=COOKRCP01) · [음식 영양 API](https://www.data.go.kr/data/15127578/openapi.do) · [음식 영양 CSV](https://www.data.go.kr/data/15100070/standard.do)
- 식이섬유는 `public.foods.nutrition.dietary_fiber_g`, `public.ingredients.nutrition.식이섬유_g`로 옮겼다. 식자재의 `storage_type`은 일반 보관 유형이다. 실제 냉장고 칸은 재고 위치로 기록한다. 기준량과 형태가 일치한 영양 수치만 보완하고 추적 근거는 `sources.evidence`에 저장했다. [원재료성식품 표준데이터](https://www.data.go.kr/data/15100065/standard.do)
- 레시피 재료 13,040행 중 식자재 ID 1,409행을 연결하고 카탈로그 항목 108개를 추가해 총 621개를 확인했다. 원문에서 분량 50행과 전체 인분 60건을 복원했고, 재고 17건의 식자재 ID도 연결했다. 식자재 ID NULL 3,072행 중 43행은 구분 제목이다. 원문에 수량이 없는 재료, 동일 제품의 공개 영양값이 없는 품목, 기록되지 않은 소비기한·보관 위치·입고일·개봉일은 NULL로 남겼다.
- 재고 이벤트의 같은 요청 재전송과 본문 불일치를 격리 DB에서 확인했다. 새 프로젝트와 팀 앱 사이의 실운영 접속 전환 및 로그인·가족·조리·식사 흐름 전체 검증은 아직 남아 있다.

## DB 충돌을 피하는 작업 순서

1. 새 창에서 팀 `main`을 먼저 가져오고 작업 브랜치를 연다. 개인 포크 `main`은 인수인계 기준으로 삼지 않는다. 작업 브랜치를 최신 팀 `main`에 맞춘 뒤 변경 파일 및 병합 결과를 확인한다.
2. 기존 팀 앱 마이그레이션은 [db/migrations](../../app/db/migrations), 새 프로젝트에 이미 적용된 SQL은 [deploy/lg-kini-greenfield](../../deploy/lg-kini-greenfield)에서 확인한다. 새 SQL은 운영 앱의 마이그레이션 실행기가 검색하는 디렉터리 밖에 있다. 같은 `kini_private` 이름이 있어도 두 DB의 테이블·함수 계약은 각각 검사한다. 새 프로젝트의 적용 이력에는 `20261203060210`, `20261203063927`이 이미 들어 있다.
3. 다음 스키마 변경은 대상 프로젝트와 적용 이력을 확인한 뒤 새 버전 파일로 준비한다. 운영 적용 전 별도 PostgreSQL 또는 스테이징에서 테스트하고, 직전 백업 및 복원 방법을 확인한다. 앱을 새 프로젝트에 연결하는 변경은 테이블·역할·호출 로직 검증 후 별도로 진행한다.
4. 이 브랜치의 SQL로 구조를 재현할 수 있다. 카탈로그 본데이터, 수동 보완값, 사용자 재고의 스냅샷은 Git에 포함하지 않았다. 다른 DB로 옮길 때는 승인된 DB 연결을 통해 별도 백업·이관하고, 행 수·원천 ID·연결 일치 여부를 확인한다.

## 확인한 병합 범위

팀 `main`과 이 브랜치의 병합을 시뮬레이션했고 충돌이 없었다. 카탈로그 아키텍처, 음식 적재 개편, 저장소 구조 개편 브랜치와도 새 충돌이 없었다. 이전 `feat/jaewoong/db-requirements-normalization`은 이미 팀 `main`과 앱 파일 4개에서 충돌한다. 이 브랜치를 합칠 때도 같은 목록이어서 인수인계의 기준 브랜치에서 제외했다. 충돌 위치는 `app/b_runtime.py`, `app/services/inventory_events.py`, `app/services/recommendation_api.py`, `app/services/recommendation_repository.py`다.

격리 PostgreSQL 17에서 두 SQL을 순서대로 적용해 19개 테이블, 180개 컬럼, RLS와 역할 권한, 식이섬유 0g 보존 및 영양의 동일 기준량·단위 매칭을 확인했다.

## 팀이 결정할 항목

- **[먼저 결정] 운영 DB 전환 시점과 범위**를 합의한다. 현재 팀 앱이 쓰는 DB와 새 `LG_KINI`의 호출 계약, 이전할 개인 데이터를 먼저 확정한다.
- 인증·가족·냉장고·재고 이벤트·식사 저장에서 필요한 테이블, 역할, 함수 매핑을 정한 뒤 앱 연결을 바꾼다.
- 식자재 미연결 행은 원문을 재분해하거나 정확한 제품·형태를 확인한 뒤 보완한다. 개인 재고의 일시·위치는 해당 기록으로 채운다.

## SCR-LG-KINI-01 · 로컬 미리보기 (이원준, 2026-12-03)

[데이터 설계](85_LG_KINI_데이터설계.md)와 [화면설계서](../01_제출문서/07_화면설계서.md)를 기준으로 가구 로그인, 가족 조회·편집, 재고 입출고, 레시피 및 확정 식사·영양 조회를 연결했다. [로컬 실행 절차](../03_실행가이드/64_로컬_실행_및_문제해결.md#lg_kini-로컬-미리보기)를 따른다. 운영 서버 전환과 조리·식사 저장 전체 연동은 위 팀 결정 항목을 따른다.

### API-LG-KINI-01 · 연결과 권한

상위 ID는 SCR-LG-KINI-01이다. [환경 설정](../03_실행가이드/66_environment.md#api-env-lg-001--lg_kini-로컬-미리보기)은 별도 로컬 파일 또는 OS 환경변수를 사용한다. 앱 전용 [권한 SQL](../../deploy/lg-kini-greenfield/20261203120000_kini_app_access.sql)은 새 DB에 적용한 권한을 기록한다.

재고 API는 `inventory_items.received_at`을 한국 시간 기준 `YYYY-MM-DD`로 반환한다. 화면은 이 입고일로 보관 경과일을 계산한다. `inventory_events`는 계정별 요청 번호로 중복 반영을 막고 재고 수량과 이력을 한 트랜잭션에서 기록한다.

재고 기준 레시피는 레시피 재료의 식자재 ID로 `public.ingredients.storage_type`을 읽는다. 확정 연결된 `ambient` 재료는 **상온 재료**에 표시하고 보유량 비교에서 제외한다. `refrigerated`와 `frozen`은 보유량과 레시피 필요량을 g으로 합산해 비교하고, 부족한 경우 **냉장 재료 부족** 또는 **냉동 재료 부족**으로 표시한다. 재료 연결·보관 유형·필요량·보유 중량이 확인되지 않은 항목은 **확인 필요 재료**에 이름과 이유를 표시한다. 조리법에는 전체 재료를 표시하며, 재고 비교 결과를 가족별 알레르기 판정에 사용하지 않는다.

아래 API-LG-KINI-01-07-MASS 기준으로 필요한 양을 모두 충족하는 레시피는 **냉장고 속 재료로 만들 수 있는 메뉴**에 표시한다. 재료가 부족하거나 분량·연결 확인이 필요한 레시피는 별도 **재료가 부족하거나 확인이 필요한 메뉴** 목록에 표시한다.

**API-LG-KINI-INV-ORDER-01 · 재고 메뉴 표시 순서** (상위 API-LG-KINI-01·SCR-LG-KINI-01, 이원준, 2026-12-17)

`GET /api/data/inventory/recipes`는 `ready`와 `needs_review` 모두 표시 개수를 제한하기 전에 디저트를 뒤로 보낸다. 후식·디저트·과자 분류와 메뉴 이름으로 구분하며, 빵으로 등록된 파운드·머핀·만주도 후순위다. 샌드위치와 토스트는 식사 메뉴로 유지한다. 디저트만 있으면 그대로 보여 준다. 개인 맞춤 추천 순서는 바꾸지 않는다.

`needs_review`는 식사 메뉴와 디저트 각 그룹에서 부족한 재료 수와 확인할 항목 수의 합이 적은 순서로 정렬한다. 합이 같으면 필요한 양을 충족한 보유 재료 종류가 많은 메뉴가 먼저 나온다. 동점이면 기존 순서를 유지한다.

LG_KINI의 만개의레시피 조회는 재고와 일치하는 앞 1,200개의 ID와 분류를 확인한다. 기존 80개 이후의 식사 후보는 필요한 냉장·냉동 재료를 모두 보유한 그룹과 일부만 보유한 그룹에서 각각 최대 20개씩 보충한다. 분량과 재료 연결을 검사한 결과에 따라 두 목록으로 나누고 `full`과 `summary` 모두 목록별 최대 10개를 같은 순서로 반환한다.

두 목록은 메뉴 추천 화면에 들어갈 때 접혀 있다. 처음 펼치면 재고 기준 레시피를 조회하고 같은 응답에서 각 목록을 표시한다. 사진은 목록 너비에 맞는 썸네일 영역에 원본 비율로 표시하고, 사진을 가져오지 못하면 요리 아이콘을 표시한다. 재료 정보는 분류명과 재료·수량을 같은 행에 맞춘다. 화면 너비가 같으면 분류 열과 재료 열은 두 목록의 모든 항목에서 같은 위치에 배치한다. 부족하거나 확인이 필요한 항목은 분류명에 강조색을 적용한다. 조리법 보기 버튼은 각 항목의 오른쪽에 배치한다. 공개 레시피 상세는 맞춤 추천·재고 기준 후보 또는 공유 링크에서 연다. [팀 요구사항 17·18번](42_requirements.csv)

레시피 상세 API는 `recipes.nutrition`의 영양값과 기준량·기준단위를 항목별 `amount`, `basis_amount`, `basis_unit`으로 반환한다. 화면에는 저장된 기준으로 값을 표시하고, 누락된 영양 항목은 미제공으로 표기한다.

로컬 맞춤 메뉴의 `POST /api/recommendations`는 현재 공개된 식약처 레시피, 가구의 가족·재고·확정 식사 기록을 조회해 규칙 모드로 검색한다. 조리 시간, 알레르기 확인 상태와 섭취 제한, 1인분 영양 및 구매 가능 여부를 검사하고 취향과 기록으로 정렬한다. 상온 제외는 보유량 판단에 적용된다. 로컬 실행은 OpenAI 호출과 추천 결과 DB 저장을 사용하지 않는다.

선택된 가족의 `members.allergies`를 레시피 원문·구조화 재료명과 연결 식자재명에 대조해 명시된 알레르기 재료가 일치하는 메뉴를 제외한다. 등록 알레르기가 있는 가족에게는 남은 후보를 `allergy_review_candidates`로 반환한다. 화면은 성분표 확인이 필요한 후보의 재료와 조리법만 보여 주며, 실제 제품의 성분이나 교차접촉이 확인된 것으로 표시하지 않는다. 알레르기 상태 미확인은 후보 표시를 보류한다.

로컬 미리보기에서는 맞춤 메뉴 또는 성분표 확인 후보가 표시될 때 **음성으로 메뉴 변경** 버튼을 함께 보여 준다. 음성 서비스 연결 대기 중에는 버튼을 비활성화한다.

맞춤 메뉴 목록에서는 조리 시간과 영양 정보를 표시하며, 데이터 품질 배지와 추정 시간·식이섬유·분량에 관한 반복 경고는 생략한다. 성분표 확인이 필요한 경우의 안내와 조리법 상세의 확인 절차는 해당 화면에서 제공한다.

새 맞춤 메뉴 요청은 메뉴 추천 화면에서 시작한다. 영양 관리의 가족 맞춤 영양 보완 메뉴는 가족 전체를 대상으로 받은 추천 후보가 있을 때 첫 메뉴와 영양 요약을 표시한다.

영양 관리의 저장 기록은 화면 진입, 조회 대상·기간 변경, 외식 저장 시 조회한다. 조회 오류가 발생하면 **조회 재시도**를 제공한다.

**API-LG-KINI-01-01 · 가족 프로필 영양 기준** — 상위 ID는 API-LG-KINI-01이다. 로컬과 운영의 `POST /api/households/{household_id}/nutrition-targets/preview`는 해당 가구 세션으로 입력 중인 `age`, `reference_sex`, `height_cm`, `weight_kg`, `activity_level`을 받고 `targets`, `target_sources`, `target_ranges`를 반환한다. 가족 정보에서 입력을 바꾸면 계산 결과가 갱신된다. 영양 기준 성별과 만 나이로 기준표를 적용하며 만 19세 이상은 키·체중·활동단계가 유효하면 열량을 개인 프로필로 계산한다. 탄수화물과 지방은 열량에 따른 범위로 제공한다. 가구·식사 영양 조회 시 저장된 최신 프로필로 계산하고, 직접 설정한 기준을 우선한다. [영양 목표 적용 기준](13_AI_영양_레시피_추천_기준.md#6-영양-계산-규칙)

**API-LG-KINI-01-02 · 기록한 끼니별 영양 비교** — 상위 ID는 API-LG-KINI-01-01이다. `GET /api/reports/nutrition`의 최근 7일과 최근 한 달(30일) 집계는 영양소마다 값이 있는 음식만 더한다. 0은 유효한 값이며, 해당 영양소의 값이 하나도 없을 때만 `nutrition_totals`에 null을 반환한다. 가족·개인·일별 집계에 같은 규칙을 적용한다. 식사 기록, 음식 목록, 상세 정보와 `members[].meal_comparison.meal_count`는 그대로 보존한다.

**API-LG-KINI-01-02-A · 영양소별 비교 끼니 수** · 상위 API-LG-KINI-01-02. `meal_comparison.nutrient_meal_counts`는 각 영양소의 값이 있는 음식을 포함한 끼니 수다. 한 끼에 여러 음식의 영양값을 더해도 비교 기준은 한 번만 적용한다. `targets`와 `target_ranges`는 해당 끼니 수에 하루 기준의 1/3을 곱해 계산하며 값이 없는 영양소의 기준은 생략한다. 예를 들어 세 끼 중 두 끼에만 열량이 있으면 식사 기록은 세 건으로 표시하고 열량은 두 끼 합계와 하루 기준의 2/3을 비교한다.

**API-LG-KINI-01-03 · 조리 식사 평가** — 상위 ID는 API-LG-KINI-01이다. 홈의 최근 조리 기록과 영양 관리의 조리 식사 상세에서 **식후 평가**를 연다. 로컬과 운영의 `GET/POST /api/meal-records/{record_id}/feedback`은 현재 가구의 확정 조리 식사를 대상으로 맛(`taste`), 간(`salt`), 난이도(`difficulty`)를 조회·저장한다. 평가 수정은 `kini_private.meals.feedback`에 반영한다. 외식 기록에는 평가 버튼이 없으며 평가 요청은 404를 반환한다.

**API-LG-KINI-01-04 · 보유 식재료 삭제** — 상위 ID는 API-LG-KINI-01이다. 운영 모드 식재료 목록에서 **삭제**를 누르면 해당 입고 항목의 이름·수량·보관일을 확인할 수 있다. 확인 후 `DELETE /api/data/inventory/items/{item_id}`를 호출한다. 가구의 해당 항목 잔량을 0으로 반영하고 `inventory_events`에 수동 조정 이력을 남긴다. 성공 응답은 `status: removed`와 `inventory_item_id`를 반환한다. 수량이 이미 0인 항목에 같은 요청을 보내면 이력을 추가하지 않는다. 보유 재고 조회와 이후 재고 기준 추천은 잔량이 양수인 항목을 사용한다.

**API-LG-KINI-01-05 · 보유 수량 수정** — 상위 ID는 API-LG-KINI-01이다. 운영 모드 식재료 목록에서 **수정**을 열어 선택한 입고 항목의 수량을 기존 단위로 저장한다. `PATCH /api/data/inventory/items/{item_id}`는 양수인 `quantity`를 받고 `status: saved`와 `inventory_item_id`를 반환한다. 바뀐 수량은 `inventory_events`에 수동 조정 이력으로 남긴다. 화면은 입고 항목별로 이름·보관일과 수량을 조회하며, 같은 식재료를 여러 번 입고하면 항목별로 수량을 관리한다.

**API-LG-KINI-01-06 · 수동 입고 확정** — 상위 ID는 API-LG-KINI-01이다. 운영 모드에서 등록된 식재료와 정확한 중량을 확인하고 **입고 확정**을 누르면 `POST /api/data/inventory/stock-in`을 호출한다. `client_event_id`, `ingredient_id`, `quantity_g`와 선택 항목인 `expiry_date`를 받는다. 새 재고 행과 확정 이력을 한 트랜잭션에서 저장하며, 보관일은 서버의 입고 확정일을 한국 시간 기준으로 표시한다. 냉장고가 한 대면 그 냉장고에 연결한다. 동일한 요청을 재전송하면 기존 `inventory_item_id`와 `event_id`를 반환하고, 같은 요청 키에 다른 내용이 들어오면 409로 안내한다.

**API-LG-KINI-01-07 · 추천용 식자재 조회** · 상위 API-LG-KINI-01, SCR-RECOMMEND-01. 추천은 식자재의 ID·이름·분류·영양·상세·보관 유형을 읽고 같은 계산의 재고 판정에 재사용한다. 추천 확정 직전에는 새 조회로 후보를 다시 검증한다. 식재료 화면과 레시피 카드의 사진 표시는 각 화면의 조회 경로를 사용한다.

**API-LG-KINI-01-07-STOCK · 맞춤 추천의 재고 선필터** · 상위 API-LG-KINI-01-07, SCR-RECOMMEND-01. 2026-12-18 구현. 일반 만개의레시피 맞춤 추천에서 구매 불가이면 아래 API-LG-KINI-01-07-MASS 기준으로 사용 가능한 중량이 양수인 재고 ID를 준비하고 활성 릴리스의 SQL 검색에서 필요 중량이 양수인 냉장·냉동 재료 중 미보유 ID가 있는 레시피를 제외한다. 비교 기준은 조리 검증과 동일한 구조화 레시피 재료 및 공개 식자재의 보관 유형이다. 상온 기본 보유, 0g 재료, 연결·중량 확인 필요 항목, 인분 환산, 부족 중량, 알레르기와 섭취 제한은 기존 검증 기준을 유지한다. 구매 허용, 지정 레시피 재검증, 제한된 시연 목록과 제외 상세를 제공하는 로컬 미리보기는 기존 조회 경로를 사용한다. 일반 추천의 제외 상세는 이후 Python 검증 대상으로 읽은 후보에 대해 반환된다. SQL 필터링으로 후보가 줄어도 최종 추천 및 알레르기 검토 기준은 동일하다. 변경 검증은 [환경 및 캐시 기준](../03_실행가이드/66_environment.md)과 격리 PostgreSQL의 추천 재고 회귀 검사에 따른다. 운영 적용 여부는 [확인 필요].

**API-LG-KINI-01-07-MASS · 추천에 쓰는 재고 중량 (2026-12-21)** — 상위 FR-032-STORAGE-01, API-LG-KINI-01-07-STOCK, TBL-LGK-014-REF-20261208. 맞춤 추천의 SQL 후보 조회·인분별 판정·최종 재검증과 재고 기준 메뉴 모두 같은 입고별 중량을 쓴다. 직접 등록한 g·kg, 실측 중량, 확인한 포장 중량을 우선한다. 개수 등으로 등록한 재고는 서버가 재료와 단위에 맞춰 계산한 `quantity_g`도 반영한다. 허용하는 환산 출처는 재료별 단일 기준(`ingredient_reference`)과 기존 두부 1팩 300g 기본값(`tofu_pack_default`)이다. 만료·수량 0 이하·환산 근거 누락 또는 충돌·`weight_info.status=estimated`인 중량은 합산하지 않는다. 확인한 포장 중량은 기존 우선순위를 유지한다.

예를 들어 달걀 1개당 50g 기준이면 4개는 약 200g이다. 1인분에 100g이 필요하면 2명까지 충족하고 3명은 100g 부족하다. 이 계산은 원래 수량과 단위, 실측 여부, 조리 차감 및 영양 계산 기준을 변경하지 않는다. 배포 후 검증은 [확인 필요]다.

**API-LG-KINI-01-08 · 재고 화면의 식자재 조회** — 상위 API-LG-KINI-01, SCR-INVENTORY-01. 재고 목록은 해당 가구의 수량이 남은 재고에 연결된 식자재만 조회해 분류·보관 정보와 이미지 주소를 표시한다. 재고 기반 레시피 목록은 이름과 보관 정보를 읽을 때 사진을 제외한 카탈로그를 한 번 조회해 재고 판정에 공유한다.

**API-LG-KINI-01-09 · 재고 화면의 영양 조회** — 상위 API-LG-KINI-01-08, SCR-INVENTORY-01. `lg_kini_v2`의 인증된 `GET /api/nutrition`은 `ingredient_id`로 `public.ingredients`의 `id`, `name`, `nutrition`만 조회한다. ID가 비어 있으면 `food_name`과 정확히 일치하는 항목을 최대 두 건 조회한다. 일치하는 항목이 한 건이면 기존 영양값과 기준량을 반환하며, 해당 항목이 없거나 이름이 중복되면 404를 반환한다.

#### API-LG-KINI-01-10 · 집 설정 조회와 저장

상위 API-LG-KINI-01, SCR-FAMILY-01-HOUSEHOLD-SETUP. 인증된 `PUT /api/households/{household_id}/settings`는 자기 가구의 표시 이름 `name`과 `meal_times`를 받는다. `meal_times`에는 `breakfast`, `lunch`, `dinner`를 모두 보내며 각 항목에 `enabled`와 `time`을 지정한다. 시간은 `HH:MM` 형식을 쓰며 먹지 않는 끼니에는 `null`을 허용한다. 잘못된 입력은 400, 다른 가구 요청은 403을 반환한다.

기존 `kini_private.accounts.settings`의 `household_setup` 키에 저장한다. `GET /api/households/{household_id}`는 해당 표시 이름과 `meal_times`를 반환한다. 첫 설정 전에는 가구의 기존 이름과 빈 식사 시간 객체를 반환한다. 가구 식사 시간의 식사 알림 적용 정책은 SCR-FAMILY-01-ONBOARDING의 미결정 사항을 따른다.

### API-LG-KINI-02 · 앱 외식 기록

상위 ID는 SCR-LG-KINI-01이다. 앱 버전의 영양 관리 화면에서 카메라 촬영 또는 메뉴 이름 입력을 선택한다. 외식은 날짜·메뉴명·먹은 가족으로 기록한다. `POST /api/external-meals`는 요청 ID와 입력 내용을 대조해 재시도 중복을 막고, [외식 전용 테이블](../../deploy/lg-kini-greenfield/20261204120000_kini_external_meals.sql)에 가구 단위로 저장한다. `GET /api/meal-records`에서 조리 기록과 함께 조회한다. 외식 기록의 이름과 참석자는 이력에 표시되며, 확인된 영양 기록으로 영양 합계를 계산한다.

외식 추가 버튼은 앱 버전의 영양 관리에 표시되며, 같은 영양 관리 화면에서 냉장고 버전으로 전환하면 즉시 숨겨진다. 두 버전에서 저장된 외식 기록을 조회할 수 있다.

`POST /api/external-meals/identify`는 사용자가 선택한 JPEG를 OpenAI Responses API에 보내 메뉴명 후보 하나를 얻는다. 서버의 `OPENAI_API_KEY`와 `OPENAI_MEAL_VISION_MODEL`을 사용하며, 모델 기본값은 `gpt-4o-mini`다. 브라우저는 전송 전 사진을 JPEG로 다시 인코딩한다.

**API-LG-KINI-02-01 · 외식 영양 조회·저장** — 상위 ID는 API-LG-KINI-02다. 사진 인식 또는 이름 입력 뒤 `POST /api/external-meals/nutrition`에 `menu_name`을 보낸다. 활성 공개 음식 릴리스에서 `foods` 후보와 기준 중량·영양값을 조회한다. 사용자가 후보를 바꾸면 `food_ref`에 `release_id`와 `food_id`를 함께 전달한다. 양 제안에는 공개 카탈로그 이름과 기준 단위만 전송한다. AI 연결이 없거나 양 응답을 검증할 수 없으면 사용자가 직접 먹은 양을 입력할 수 있다.

저장 시 `POST /api/external-meals`에 기존 필드와 선택한 `food_ref`, 구성원별 `portions`의 `member_id`·`amount`·`unit`·`source`를 전달한다. 서버는 같은 단위에서 기준량 대비 먹은 양으로 환산하고, 확인 가능한 영양값과 사용한 기준을 [외식 영양 저장 컬럼](../../deploy/lg-kini-greenfield/20261204173000_kini_external_meal_nutrition.sql)에 보존한다. `GET /api/reports/nutrition`은 저장된 외식 값을 해당 구성원과 조회 기간의 합계에 반영한다. 먹은 양을 비워 둔 구성원은 식사 이력에 남고, 영양값이 없는 항목은 집계에서 미제공 상태로 유지한다.

**API-LG-KINI-02-02 · 운영 앱 외식 기록** — 상위 ID는 API-LG-KINI-02-01과 요구사항 22번이다. `lg_kini_v2`의 앱 화면은 `POST /api/external-meals/catalog/nutrition`으로 카탈로그를 찾고, `POST /api/external-meals/catalog/identify`에 사용자가 ‘사진으로 메뉴 찾기’를 누른 뒤 900KiB 이하 JPEG를 보낸다. `POST /api/external-meals/catalog/records`는 API-LG-KINI-02-01의 날짜·참여자·g 또는 mL 계약을 적용한다. 기존 끼니 단위 분석·저장 요청은 PR #120의 경로로 처리한다. 두 기록은 운영 식사 이력과 영양 리포트에서 함께 읽으며, 외식은 정규 끼니 수 계산에 포함하지 않는다. 운영 분석 설정과 예산은 66번 실행 환경 문서를 따른다.

### KPI-LG-KINI-01 · 검증

상위 ID는 API-LG-KINI-01이다. `tests/test_lg_kini_connection.py`는 격리 PostgreSQL에서 로그인, 가구 간 접근 차단, 가족 수정, 입출고 재시도, 보관일, 레시피, 식사·영양 조회를 확인한다. 테스트에는 전용 격리 DB의 `KINI_GREENFIELD_TEST_ADMIN_URL`과 `KINI_GREENFIELD_TEST_APP_URL`이 필요하다.

## 레시피 조리시간 후속 보완 (2026-12-03)

마이그레이션 `20261203080228 kini_recipe_time_details`를 새 LG_KINI에 적용했다. total_cook_time_minutes 생성열과 근거·단계 시간합·규칙 버전 4컬럼을 추가했다. 1,152건 모두 예상 시간이 있고, 403건은 시간 단서를 활용했다. 검토 표시 292건과 최초 시간 상태를 sources.evidence에 보관했다. evidence는 2,927건, mfds_recipe 캐시 버전은 4다. [조리시간 보완 기록](49_식약처_조리시간.md)을 최신 기준으로 본다. 기존 NULL 전수 점검과 초기 구축 기록은 보완 전 스냅샷이다.

## 레시피 실용 시간 단일화 (2026-12-03 최신)

`20261203083039 kini_recipe_practical_time`으로 레시피 시간은 estimated_cook_time_minutes 하나로 통일했다. 일반적인 준비 재료를 기준으로 1,152건을 재산정했고 팥빙수315→10분, 씨앗죽365→35분이다. 기존 시간 칼럼6개·JSON 중복2키를 정리하고 이전 값/근거는 sources.evidence에 보존했다. 레시피 캐시는5다. [최신 시간 문서](49_식약처_조리시간.md)를 기준으로 한다. 병행 작업에서 추가된 fridge_stock·stock_event 및 current_stock 뷰는 별도 영역이다.

## TBL-LG-KINI-02 · 운영 권한·RLS 보완 (김재웅, 2026-12-04)

상위: API-LG-KINI-01, [PR #105](https://github.com/Dajeong0315/KINI/pull/105)의 TBL-REC-01.
실제 DB 진단에서 미리보기용 GRANT가 운영 컬럼과 추천·조리·식사 저장을 포함하지 않았고,
recommendations·cooking_sessions·출처 4테이블에는 kini_app 정책이 없었다.
또한 추천·조리 검증 트리거가 호출하는 member_belongs·valid_recipe_ref의 실행 권한도 없었다.
DB 인증/TLS와 별개로 SQL 권한 거부 또는 RLS에 따른 0행 조회가 발생하는 원인이다.

[운영 권한 SQL](../../deploy/lg-kini-greenfield/20261204005957_kini_app_runtime_permissions.sql)을
`rgmtyjsmojsfqzdzawvu`에 적용했다(서버 이력 20261204005957).
accounts는 SELECT settings와 UPDATE settings/auth_version/updated_at만 추가했다.
recommendations·cooking_sessions의 SELECT와 명시 INSERT 컬럼, TBL-REC-01의 UPDATE 컬럼,
meals의 명시 INSERT 컬럼과 지정 UPDATE 컬럼, inventory_events의 지정 UPDATE 4컬럼,
inventory_items.updated_at 권한을 추가했다. 비밀번호·consents 권한 확대나 DELETE 권한 추가는 없다.
비공개 INSERT/UPDATE는 요청 kini.account_id와 account_id 일치를 검사하며 accounts는 id를 비교한다.
SELECT와 이미 있던 정책은 보존한다. 함수 2개는 RLS를 우회하지 않는 SECURITY INVOKER다.

출처 조회 조건은 기존 카탈로그 계약을 따른다. registry.rights_status='approved'이며
active_data_releases가 가리키는 releases.status='published'인 릴리스만 공개한다.
source_records는 그 릴리스만, evidence는 그 원본에 연결된 행만 허용한다.
기존 active_data_releases의 무조건 허용 정책도 승인 출처로 제한했다.

**KPI-LG-KINI-02 · 검증 범위** — 상위: TBL-LG-KINI-02.
격리 PostgreSQL 17에서 같은 가구의 설정·세션 버전 갱신, 추천 생성·선택, 조리 생성·완료,
식사 생성·평가 수정, 재고·이벤트 확정(수량 트리거 포함)을 확인했다.
다른 가구의 조회·UPDATE·INSERT, 가구 이동, 비밀번호 수정·consents 조회·DELETE를 차단했다.
범위 없는 요청·로그인명만 있는 쓰기 차단과 트랜잭션 종료 시 범위 제거,
비승인·비공개·비활성 출처 원본/근거 차단도 확인했다.
실제 DB는 적용 후 최소 컬럼·함수 권한, 추천/조리 정책 6개, 출처 정책 5개를 확인했다.
보안 advisor의 정책 없음 항목은 8개에서 2개로 줄었다. 남은 fridge_stock·stock_event는 별도 영역이다.
MCP의 postgres는 kini_app SET ROLE이 거부되어 실제 제한 역할의 조회·가구 격리 gate는 [확인 필요]다.
비밀번호를 읽거나 공유하지 않았고 실제 업무 행·서버 환경·앱 연결은 변경하지 않았다.

**DEC-LG-KINI-02 · 사람이 결정할 것** — 상위: KPI-LG-KINI-02.
[먼저 결정] PR #105의 범위 전달 코드로 실제 kini_app 읽기 전용 gate와 계정별 조회를 재검사한 뒤
운영 전환 여부를 결정한다. 동시 쓰기·앱 조리/식사 종단 동작은 별도 검증한다.
커밋·push는 변경 요약에 대한 사용자 확인 후 진행한다.


## TBL-LGK-CATALOG-ID-20261214 · 서비스 카탈로그 식별자 단축 초안

상위: TBL-LG-KINI-02, TBL-LGK-011, TBL-LGK-014. 2026-12-14 사용자 요청에 따른 구현·격리 검증 기록이다. **운영 DB에는 적용하지 않았다.** 권리 승인·활성 릴리스·게시 상태·캐시 버전 조건은 유지한다.

`RL`(릴리스), `EV`(근거), `R`(UUID를 포함한 레시피 canonical ID)와 6자리 번호를 사용한다. 기존 `10000recipe:...` 등 원천 자연키와 이미 짧은 ID는 유지한다. 단축은 검토한 일대일 대응표로만 수행하며, 다른 레시피로의 매칭·대체나 누락 행 복원은 하지 않는다. 현재 카탈로그에 없는 과거 recipe 참조는 새 조리에 사용할 수 있는 레시피로 취급하지 않는다.

- [격리 DDL 초안](../../app/db/catalog_short_ids.sql)은 기본 실행 차단이다. 호출자가 동일 트랜잭션에서 검토한 임시 대응표, 전체 관리자 사전이미지·백업 지문, private 참조 호환 검토 증거를 제공해야 한다. `pg_temp.catalog_short_expected_tables`에는 registry를 포함한 10개 관계의 행수·행 SHA256 multiset 지문을 제공하며, 잠금 직후 실제 값 및 source manifest 지문과 일치하지 않으면 중단한다. 새 영구 alias 테이블은 만들지 않는다.
- PK/FK·타입·기본값과 소유한 구조화 JSON 참조를 함께 바꾼다. 원문 `payload_json`·`source_payload`, 원문 SHA256, 원천 `import_reference`, 동결 `plan`·승인 해시는 보존한다. 공개 값의 음식명·영양·재료량·시간·상태·권리·캐시 버전은 전체 행 multiset 대조로 검증한다.
- `release_id` 비교를 포함한 public/sources RLS 정책은 같은 트랜잭션과 테이블 잠금 안에서 원래 역할·조건·permissive 정의로 재생성하고 논리 정의 전체가 같은지 검사한다. RLS/FORCE 플래그·ACL과 private 정책·트리거는 변경하지 않는다. 정책의 UUID cast, 미검토 release 컬럼·외부 FK, 대응표 누락·중복·충돌은 중단한다.
- [소비 경계](../../app/services/catalog_identities.py)는 RL과 기존 UUID를 정확히 검증한다. [공개 카탈로그 캐시](../../app/services/public_catalog.py)는 새 RL 값도 source·version·kind·external_id로 분리하며 매 조회에 기존 권리·활성·게시 조건을 재검사한다. runtime 조회에 alias나 자동 매칭을 추가하지 않았다.
- 요청 nonce·claim·dedupe·payload hash는 이 묶음의 변경 대상이 아니다. 활성 preview/확인 토큰은 릴리스 식별자가 바뀌면 안전한 stale 응답과 재확인이 필요하며 자동 승인하지 않는다. 완료 요청의 같은 nonce 재시도는 저장 결과를 복원하고 재고를 다시 차감하지 않는지 통합 검증해야 한다.

**KPI-LGK-CATALOG-ID-20261214 · 상위 TBL-LGK-CATALOG-ID-20261214.** 순수 identity/cache/ref 검사와 별도 소유한 network-none PostgreSQL 17에서 실제 DDL·기본값·FK·출처 RLS·원문 보존·F 냉장고 canary 불변·오류 rollback을 검사한다. 테스트는 [단위/캐시 검사](../../tests/test_catalog_identities.py), [격리 PostgreSQL 검사](../../tests/test_catalog_short_ids_postgres.py)에 있다. 신규 identity/cache/외식 필드 검사 24개, network-none PostgreSQL 17 검사 13개와 기존 관련 회귀를 묶어 총 112개가 통과했다. 실제 운영 적용·전체 관리자 최신 데이터 리허설·완료 재시도 종단 검증은 아직 미실시다.

**DEC-LGK-CATALOG-ID-20261214 · 상위 KPI-LGK-CATALOG-ID-20261214.** [먼저 결정] 운영 실행 전 최신 관리자 전체 백업과 JSON canonical 참조 전수 대조를 완료하고, immutable 과거 원천 참조 예외 목록·private stale/완료 재시도 검증을 승인해야 한다. 문서의 초안이 운영 실행 승인을 대신하지 않는다.


### TBL-LGK-CATALOG-WRITER-20261214 · 후속 신규 발급 경계 검토

상위: TBL-LGK-CATALOG-ID-20261214. 위 112개 검사는 최초 초안의 기록으로 보존한다. 후속 writer 권한·호출 경계 변경은 별도 소유 network-none PostgreSQL 17의 native 2개 검사만 추가 실행해 2개 통과했다(기존 13개 선택 제외). 운영 DB·서버 변경은 없었다.

| 소비 경로 | 실제 대상과 처리 |
| --- | --- |
| `scripts/db-explorer/collect_catalog.py` | 현재 public/sources의 SELECT-only export. 신규 식별자를 발급하거나 INSERT하지 않는다. |
| `catalog_repository.stage` | unqualified legacy SQLite `data_releases` 경로. 기본 UUID 생성은 현재 서비스26의 sources가 아니므로 유지한다. 명시 RL 입력 호환만 추가했다. |
| `data_import/cloud_plan.prepare` | 구형 `public.data_releases`/`public.active_data_releases`용 별도 offline SQL manifest. 현재 sources 릴리스 번호를 오프라인에서 추정하도록 바꾸지 않았다. 현재 서비스에 직접 적용할 import 도구로 안내하지 않는다. |
| `serve_adaptation_rehearsal.prepare` | loopback·빈 disposable DB만 허용하는 과거 fixture 복제. 원본 릴리스 UUID를 보존하는 격리 초기 스키마 적재이며 현재 운영 source writer가 아니다. |
| 기존 source evidence backfill SQL 5종 | `id`를 생략하므로 새 EV DEFAULT를 그대로 사용한다. 기존 원문·보완 사실과 소스 검토 조건을 바꾸지 않았다. |
| `scripts/catalog/build_pasta_recipe_sql.py` | 현재 sources 활성 릴리스를 읽어 source_records/public.recipes를 쓰는 실제 SQL 생성 경계. `r uuid`를 `sources.releases.id%TYPE`으로 바꿔 UUID/RL 양쪽 스키마를 따른다. 번호 추정이나 원문 변경은 없다. |
| `catalog_writes.create_release/add_evidence` | 현재 PostgreSQL 전용 관리자 import 경계. ID를 직접 만들지 않고 RL/EV DEFAULT+RETURNING을 사용한다. release는 staging으로 시작하며, psycopg savepoint로 호출자의 바깥 트랜잭션을 먼저 commit하지 않는다. 미전환 스키마가 UUID를 반환하면 해당 저장을 rollback한다. |

최신 보호 metadata의 sources.releases/evidence INSERT 권한은 postgres에만 있고 service_role에는 SELECT만 있다. public.recipes의 실제 INSERT 역할은 postgres와 BYPASSRLS service_role이다. 따라서 allocator는 단순 table ACL로 전체 EXEC 권한을 늘리지 않는다. 호출 역할은 PostgreSQL의 보호된 role 설정/직접 로그인으로 식별하고, 요청 prefix별 기존 INSERT·schema USAGE 및 RLS bypass/owner 능력을 재검사한다. service_role의 R 발급은 유지하되 RL/EV는 거부하며, 다른 namespace의 카운터도 증가시키지 않는다. anon/authenticated가 INSERT table ACL만 있고 RLS 쓰기가 막힌 경우에는 allocator EXEC를 부여하지 않는다. app·retention의 allocator 권한과 모든 비소유자의 sequence USAGE도 추가하지 않는다. 알 수 없는 비우회 역할의 INSERT policy나 app의 실제 쓰기 능력이 발견되면 최신 DBA 검토가 필요하다는 오류로 중단한다.

**DEC-LGK-CATALOG-WRITER-20261214 · 상위 TBL-LGK-CATALOG-WRITER-20261214.** [먼저 결정] 운영 전에는 최신 전체 역할/ACL/RLS와 외부 관리자 import 호출자를 재확인한다. `R`을 기존 `historical_references`·카탈로그 KEY SHARE·조리 validator의 정확한 namespace 검사에 포함하는 private 통합 검증이 필요하다. 이를 해결하기 전 catalog 초안만 단독 적용하지 않는다.


**TBL-LGK-CATALOG-R-DEFAULT-20261214 · 상위 TBL-LGK-CATALOG-WRITER-20261214.** 후속 검토에서 레시피 `id` 기본값 누락을 보완했다. `public.recipes.id DEFAULT sources.next_catalog_id('R')`는 ID를 생략한 기존 유효 writer에게만 R을 발급하며, 명시한 원천 자연키는 유지한다. 이미 있던 releases RL/evidence EV/recipes UUID-token 금지 CHECK도 유지한다. native 권한 2개 검사에 실제 service_role의 누락 ID INSERT→R, 명시 UUID의 CHECK 거절, 기존 자연키 보존을 추가해 2개 통과했다. 기존 112개 검사는 반복하지 않았다. 운영 DB 적용은 여전히 미실시다.


**TBL-LGK-CATALOG-DONOR-20261214 · 상위 TBL-LGK-CATALOG-ID-20261214.** 마스킹된 부분 조회본에서 영양 근거의 `dish_reference` 292곳(고유 70개)은 모두 `recipe:<release UUID>:<external key>`였고, 현재 `public.recipes` PK와 일치하는 항목은 0개였다. 해당 릴리스는 모두 sources에 존재했다. 이는 관리자 전체 원본을 검사한 결과가 아니다. 현재 PK의 명시적인 R 대응표를 먼저 적용하며, 대응표에 없는 과거 참조는 정확한 문법과 릴리스 대응표가 모두 맞는 경우에만 `recipe:<같은 릴리스의 RL>:<기존 external key>`로 바꾼다. 다른 레시피를 매칭하거나 레시피 행·존재하지 않는 R 식별자를 만들지 않으며, 과거 카탈로그 미존재 상태는 유지한다. 알 수 없는 릴리스와 다른 복합 식품 형식은 그대로 두어 최종 관리자 검토에서 차단한다.

`new/previous_nutrition_evidence`와 `new/previous_nutrition_proof` 안의 typed `dish_reference`는 서비스가 관리하는 출처 연결로 취급한다. 수치·이전/새 근거의 비교 사실·자연 원천키를 바꾸지 않는다. `raw`, `payload_json`, `source_payload`, `source_metadata`, `original_payload`, `original_ingredient`, `provenance`, `plan` 하위 원문은 기존 그대로 보존한다. 자유문 문자열을 일괄 치환하지 않는다.

**KPI-LGK-CATALOG-DONOR-20261214 · 상위 TBL-LGK-CATALOG-DONOR-20261214.** 후속 Python/소유 network-none PostgreSQL 17 검사 2개가 통과했다(39개 선택 제외). 정확한 R 대응표 우선, 과거 donor의 RL 구간만 변환, 원문·frozen 경계 불변, 미존재 레시피 행 생성 0을 검사했다. 최초 시도는 disposable PG 초기 서버 전환 순간 소켓 준비 실패로 실행되지 않았고, 재실행에서 통과했다. 기존 112개 검사는 반복하지 않았다. 운영 적용과 최신 관리자 전체 검사·조합 리허설은 별도 단계다.

**DEC-LGK-CATALOG-DONOR-20261214 · 상위 KPI-LGK-CATALOG-DONOR-20261214.** [먼저 결정] 실제 실행본의 R 대응표는 현재 레시피 PK에서만 만들고, 과거 참조에 R을 발급하지 않는다. 최신 관리자 트랜잭션에서 릴리스 대응표 누락·미지원 UUID 포함 복합 참조가 없음을 검사하기 전 실행하지 않는다.


**NFR-LGK-CATALOG-REWRITE-FASTPATH-20261214 · 상위 TBL-LGK-CATALOG-DONOR-20261214.** 전건 사실 대조의 재귀 비용을 줄이기 위해 immutable key를 먼저 그대로 반환한 뒤, 하위 JSON 전체에 UUID 정규 패턴이 없으면 원래 값을 즉시 반환한다. 검토된 대응표의 old_id는 모두 이 패턴을 포함해야 하며, jsonb 문자열화는 UUID의 ASCII hex·하이픈을 숨기지 않는다. 따라서 exact R 대응표·과거 recipe의 RL 구간·candidate_key 변환 대상을 건너뛰지 않는다. 대응표가 없는 문자열을 추정해 매칭하지 않는다. 모든 행의 원본/예상/실제 사실 대조, 행수, 암호화 백업, 권한·출처 검증은 그대로 유지한다.

**KPI-LGK-CATALOG-REWRITE-FASTPATH-20261214 · 상위 NFR-LGK-CATALOG-REWRITE-FASTPATH-20261214.** UUID 없는 하위 JSON의 불변성 단위 검사와 기존 과거 참조 회귀 2개가 통과했다. 같은 소유 disk 기반 PostgreSQL 17 cluster의 작은 별도 DB에서 fastpath와 기존 전체 재귀 oracle의 84사례(대문자 UUID 포함) 및 SQL NULL 결과가 일치했다. 정확한 R 매핑 우선, 과거 RL 구간, 후보/제외 목록, 한글 key, escaped literal, raw·plan, 숫자와 UUID 없는 중첩을 포함한다. 당시 main 2ef1f49 기반 원판 전건 강제 rollback은 305.990초에 끝났고 26관계 digest가 원복됐다. 두번째 commit pass는 지정한 해당 query 하나만 취소해 QueryCanceled(57014)로 끝났으므로 원판의 commit 성공으로 기록하지 않는다. 같은 disk fixture의 fastpath 전건 강제 rollback은 285.184초, commit은 246.157초에 통과했다. 강제 rollback끼리 비교한 감소는 6.8%이며 각 1회 측정·캐시 차이를 포함한다. 암호화 백업은 전체 235,938행·1,850개 chunk를 보존했다. 운영 잠금 시간은 여전히 수분이므로 예상 전체행 재사용 최적화와 최종 native·최신 관리자 입력 검증은 별도 보호 receipt로 확인한다. 기존 부분 복사본을 현재 관리자 전체 원본이라고 표시하지 않는다.

**DEC-LGK-CATALOG-REWRITE-FASTPATH-20261214 · 상위 KPI-LGK-CATALOG-REWRITE-FASTPATH-20261214.** [먼저 결정] 최종 운영 실행 전 최신 cooking·프로필·metadata와 같은 트랜잭션의 전체 source preimage를 다시 확인한다. 격리 테스트 통과는 운영 DDL 실행 승인을 대체하지 않으며, 남은 검증을 생략하거나 샘플링으로 줄이지 않는다.


**NFR-LGK-CATALOG-EXPECTED-ONCE-20261214 · 상위 NFR-LGK-CATALOG-REWRITE-FASTPATH-20261214.** 원본 전체행의 canonical 예상 결과를 데이터 변경 전에 기존 TEMP TABLE에 한 번 고정한다. ingredients.details·recipes.cooking·evidence.evidence UPDATE는 새 canonical PK로 그 body를 찾아 적용하고, 최종 양방향 EXCEPT ALL도 같은 전체행을 대조한다. 해당 PK의 부분 UNIQUE index와 ANALYZE로 JOIN 통계를 준비한다. SQL NULL과 JSON null은 원래 값과 비교해 변환할 필요가 없으면 UPDATE하지 않아 저장 표현을 보존한다. 원본 행수·필드·해시·권한·FK·암호화 백업과 전체 사실 대조 범위는 줄이지 않는다.

**KPI-LGK-CATALOG-EXPECTED-ONCE-20261214 · 상위 NFR-LGK-CATALOG-EXPECTED-ONCE-20261214.** 실제 SQL의 예상행 생성·3개 UPDATE·최종 proof 조각을 소유 PostgreSQL 17의 작은 DB에서 실행해 5행 동등 검사를 0.057초에 통과했다. SQL NULL/JSON null, 변경된 PK, 수량·식이섬유·원문 보존을 검사했다. 동일 원입력의 새 disk DB에서 전건 강제 rollback 211.420초·commit 208.848초에 통과했다. fastpath만 적용한 285.184초·246.157초 대비 각각 25.9%·15.2% 감소했다. 각 1회 측정이며 캐시·시점 변동을 포함한다. 전체 235,938행·암호화 1,850개 chunk, 전26관계 rollback digest, registry와 관련 없는 private·대화 행 불변을 유지했다. 운영 최신 관리자 전체 원본을 검증한 결과가 아니며 실행본은 기본 차단 상태다. 운영 DB 변경은 없다.
