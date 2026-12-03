# LG_KINI NULL 점검 및 보완 결과

2026-12-03 · 운영 프로젝트 `LG_KINI`

`public`, `kini_private`, `sources`의 업무 테이블 19개와 SQL 컬럼 180개의 NULL을 조회했다. 별도로 두 영양 JSON의 식이섬유 키를 확인했다. 아래 수치는 적용 직후의 스냅샷이다. 변경 근거는 `sources.evidence`에도 저장했다.

## public 적용 결과

| 테이블 | 컬럼 | 적용 전 NULL | 적용 후 NULL | 보완 근거 |
| --- | --- | ---: | ---: | --- |
| `recipe_ingredients` | `ingredient_id` | 4,481 | 3,072 | 카탈로그의 유일한 정식명·별칭과 공식 레시피 표기로 1,409행 연결 |
| `recipe_ingredients` | `quantity` | 519 | 504 | 원문에 단위와 함께 확정 수량이 명시된 15행 복원 |
| `recipe_ingredients` | `unit` | 519 | 495 | 원문에 단위가 명시된 24행 복원 |
| `recipe_ingredients` | `quantity_g` | 1,337 | 1,310 | 원문에서 중량이 확정된 27행 복원 |
| `recipe_ingredients` | `mapping_status` | 43 | 0 | 재료 구분 제목 또는 인분 안내 제목으로 표시 |
| `recipes` | `servings` | 1,150 | 1,090 | 레시피 전체 인분이 원문에 명시된 60행 복원 |

수량·단위·중량은 같은 행에서 함께 보완한 경우가 있어 총 50행을 변경했다. 신규 식자재 108개를 등록해 총 621개가 됐다. 사진의 수삼·계피가루·팥·쑥가루·식혜·검은콩튀밥·쌀튀밥을 연결했다. ‘메닐튀밥’은 같은 레시피의 조리 단계에 적힌 ‘메밀의 튀밥’을 근거로 표준명을 ‘메밀튀밥’으로 교정하고 `original_text`에 원문을 보존했다. [식품안전나라 COOKRCP01](https://www.foodsafetykorea.go.kr/api/newDatasetDetail.do?svc_no=COOKRCP01) · [원재료성식품 표준데이터](https://www.data.go.kr/data/15100065/standard.do)

남은 `ingredient_id` NULL 3,072행 중 43행은 구분 제목이다. 나머지 3,029행에는 여러 재료가 한 줄에 섞인 경우, 형태·제품이 불명확한 경우, 확인 가능한 카탈로그 항목을 찾지 못한 경우가 포함된다. `소금 적당량`은 소금에 연결되어 있다. 원문에 분량이나 단위가 없으므로 세 분량 필드는 NULL이다. 범위만 있는 분량은 단일 수량을 추정하지 않았다. 개수·부피만 적힌 재료에 공인된 환산 근거가 없으면 `quantity_g`도 NULL이다.

`recipes.servings`가 남은 1,090건은 전체 인분을 확인할 수 없었다. `cook_time_minutes`는 원문에 확인 가능한 총 조리시간이 없어 전체 1,152건이 NULL이며, 별도 `estimated_cook_time_minutes`에는 1,152건 모두 추정값이 있다.

`public.foods`에서 남은 영양 NULL은 적재한 공개 원본과 대조했다. 같은 제품 및 기준량으로 확인할 수 있는 대체 값이 없었다. `public.ingredients`의 식이섬유는 식품 형태와 영양 기준량을 함께 확인할 수 없는 경우 비워 뒀다. 두 테이블의 남은 식이섬유를 아래에 포함했다. [음식 영양 표준데이터](https://www.data.go.kr/data/15100070/standard.do) · [이전 영양 보완 내역](./NUTRITION_BACKFILL.md)

## kini_private 적용 결과

`inventory_items.ingredient_id` NULL 17건을 카탈로그 이름·별칭·기준 형태로 연결했다. 소비기한, 실제 보관 위치, 입고일, 개봉일은 개인별 상품·냉장고 기록이 필요하다. 카탈로그의 일반 보관 유형을 실제 보관 위치로 옮기면 기록의 의미가 달라진다.

## sources 확인 결과

`releases.published_at` NULL 5건은 모두 상태가 `validated`인 내부 검증 릴리스다. 게시 절차에서 값이 생기므로 결측으로 보완하지 않았다. 게시된 활성 릴리스는 두 건이다.

## 테이블별 적용 후 NULL

| 테이블 | 행 수 | SQL NULL 컬럼과 건수 및 별도 점검한 JSON 키 |
| --- | ---: | --- |
| `kini_private.accounts` | 1 | 없음 |
| `kini_private.cooking_sessions` | 0 | 데이터 없음 |
| `kini_private.fridges` | 1 | 없음 |
| `kini_private.inventory_events` | 0 | 데이터 없음 |
| `kini_private.inventory_items` | 17 | `expires_on` 14, `storage_location` 9, `received_at` 8, `opened_at` 17 |
| `kini_private.meals` | 0 | 데이터 없음 |
| `kini_private.members` | 4 | 없음 |
| `kini_private.operation_logs` | 0 | 데이터 없음 |
| `kini_private.recommendations` | 0 | 데이터 없음 |
| `public.foods` | 19,769 | `carbohydrate_g` 12,691, `fat_g` 13,233, `sodium_mg` 61, `sugar_g` 149, `nutrition.dietary_fiber_g` 15,209 |
| `public.ingredient_conversions` | 15 | 없음 |
| `public.ingredients` | 621 | `nutrition.식이섬유_g` 466 |
| `public.recipe_ingredients` | 13,040 | `ingredient_id` 3,072, `quantity` 504, `unit` 495, `quantity_g` 1,310 |
| `public.recipes` | 1,152 | `servings` 1,090, `cook_time_minutes` 1,152 |
| `sources.active_data_releases` | 2 | 없음 |
| `sources.evidence` | 1,775 | 없음 |
| `sources.registry` | 7 | 없음 |
| `sources.releases` | 7 | `published_at` 5 |
| `sources.source_records` | 21,705 | 없음 |

`recipe_ingredients` 13,040행의 이름·ID·분량·원문·연결 상태를 `recipes.ingredients`와 대조했으며, 불일치는 0건이다.
