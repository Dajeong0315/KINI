# 식자재·음식·레시피 데이터 조회

KINI 서버는 `kini_app` 역할로 세 조회 뷰를 읽습니다. 식약처 조회에는 이용 승인된 활성 릴리스를 사용합니다.

**API-LGK-PORTION-01 · 레시피 표시용 인분·예상 중량(2026-12-07)** — 상위: TBL-LGK-011-WEIGHT-01 / SCR-RECOMMEND-01, SCR-COOK-01.
LG_KINI의 인증된 레시피 목록·상세와 추천 후보는 기존 필드에 아래 선택적 필드를 추가한다. 운영 어댑터와 로컬 미리보기는 동일한 표시 계약을 사용한다.

| 필드 | 의미 |
|---|---|
| `servings` | 레시피 전체 인분; 확정 또는 추정 |
| `servings_status` | `published`, `source_confirmed`, `estimated`, `needs_review` |
| `estimated_weight_per_serving_g` | 양수인 1인분 예상 완성 중량(g); 없거나 잘못된 저장값이면 NULL |
| `weight_estimate_status` | `estimated` 또는 `unavailable` |
| `weight_estimate_confidence` | `medium`, `low`, NULL |
| `weight_estimate_basis` | `ingredients_and_cooking_assumptions`, `menu_type_assumption`, NULL |

예상 중량은 실측·공식 제공 중량이 아니며 식사 영양·재고 차감·공식 영양 기준량 환산에 사용하지 않는다. `needs_review`는 공개 상세에서 표시하되 자동 추천에서는 제외한다. `cooking`의 전체 근거·복구 스냅샷은 응답에 노출하지 않는다.
예측 가정과 실제 반영·검증 범위는 [작업 기록 LOG-SERVINGS-007](../team-logs/2026-12-07/김재웅.md)을 따른다.

| 용도 | 조회 뷰 | 데이터와 기준 |
|---|---|---|
| 식자재의 재고·섭취 영양 계산 | `kini_private.ingredient_nutrition_lookup` | 식약처 원재료 3,602건과 USDA 개당 분량 43건. `portion_kind`, `basis_amount`, `basis_unit`으로 기준을 구분합니다. USDA 행의 `edible_grams`는 가식부 추정 중량입니다. |
| 음식 사진에서 인식한 음식명 조회 | `kini_private.food_photo_lookup` | 식약처 음식 항목 19,792건. 사진 인식이 반환한 이름으로 후보를 찾고 사용자 확인과 섭취량을 받습니다. |
| 레시피 추천 후보 검색 | `kini_private.recipe_recommendation_lookup` | 식약처 COOKRCP01 중 재료 설명과 조리 단계가 있는 1,152건. 상세는 기존 레시피 제공자에서 `release_id`, `recipe_id`로 조회합니다. |

원본은 [식약처 식품영양성분 API](https://www.data.go.kr/data/15127578/openapi.do), [식품안전나라 COOKRCP01](https://www.foodsafetykorea.go.kr/api/newDatasetDetail.do?svc_no=COOKRCP01), [USDA FoodData Central](https://fdc.nal.usda.gov/api-guide/)입니다. 원본 영양값의 `NULL`은 미확인으로 유지합니다.

**SCR-INVENTORY-01/식재료명 · 표시 기준** — 상위 근거는 [메뉴 구조도](../01_제출문서/06_메뉴구조도.md)의 SCR-INVENTORY-01과 [화면 설계서](../01_제출문서/07_화면설계서.md)의 SCR-DETECTION-01, SCR-RECOMMEND-01, SCR-COOK-01입니다. 화면의 식재료 이름에서는 기본 생재료 표기인 ‘생것’을 생략하고, 부위·품종·조리 상태처럼 품목을 구분하는 정보는 읽기 쉬운 표현으로 표시합니다. 예를 들어 `닭고기, 가슴(껍질 제거), 생것`은 `닭가슴살 (껍질 제거)`로 표시합니다. 표시 이름이 같은 품목은 상태 또는 품목 정보로 구분합니다. 재고 목록은 표시 이름과 원본 이름을 모두 검색하며, 영양 조회·재고 반영에는 기존 식재료 ID와 원본 이름을 사용합니다.

**API-LGK-INGREDIENT-IMAGE-01 · 재고 사진** — 상위 근거는 SCR-INVENTORY-01입니다. LG_KINI 운영 어댑터와 로컬 미리보기의 인증된 `GET /api/data/inventory`는 `items[].image_url`을 반환합니다. 운영 어댑터의 `GET /api/ingredients/search`도 `ingredients[].image_url`을 반환합니다. 값은 식재료 ID로 연결된 `public.ingredients.image_url`의 앱 내부 URL 또는 `null`입니다. **간단히 보기**는 카드에 대표 사진을 표시하고, URL이 비어 있거나 사진을 불러오지 못하면 식재료 아이콘을 사용합니다.

추천·재고·식재료 검색의 카탈로그 조회는 필요한 항목을 열 단위로 선택합니다. 사진 표시가 필요한 재고와 검색 결과는 `image_url`을 반환합니다. `/static/images/ingredients/<이름>.webp` 요청을 받으면 `kini_app`은 번들 파일의 SHA-256을 DB에 보내고, DB는 같은 URL에 저장한 사진의 해시와 비교합니다. 두 해시가 일치하면 앱이 번들 파일로 응답합니다. 번들에서 빠졌거나 DB 사진이 갱신된 경우에는 기존 URL에서 최신 DB 사진을 제공합니다. 응답은 `image/webp`이며 ETag는 응답 바이트의 SHA-256입니다. DB에 사진이 없거나 조회할 수 없는 경우 번들 파일로 응답합니다. 원본·저작자·라이선스 정보는 [사진 출처 문서](../../app/static/images/ingredients/credits.html)에서 관리합니다.

**API-LGK-INGREDIENT-EGRESS-01 · 식재료 조회 범위** — 상위 근거는 SCR-INVENTORY-01, SCR-RECOMMEND-01, SCR-COOK-01입니다. 추천·재고 메뉴·식사 저장·조리 영양 문맥·데이터 준비도는 레시피에 연결된 ID와 각 기능에 필요한 재고 ID의 식재료를 조회합니다. 재고 사용량 미리보기는 선택한 식재료의 영양만 읽습니다. 재료명 정규화와 조리 중 재료 변경은 전체 이름 검색을 위해 ID와 이름만 읽습니다. 조리 안내의 허용 단위는 해당 가구의 조리 재료에 연결된 양수 재고에서 조회합니다.

**API-LGK-INGREDIENT-NAME-1215 · 정확한 재료명 우선** — 상위 SCR-INVENTORY-01, API-LGK-INGREDIENT-EGRESS-01. 2026-12-15 Codex. `POST /api/inventory/normalize`는 입력한 이름이 카탈로그 원본 이름과 정확히 하나 일치하면 해당 ID를 선택한다. 정확한 이름이 없을 때만 기존 정규화 이름으로 찾고, 여러 ID가 일치하면 자동 선택하지 않는다. `양파`와 `양파 (건조)`처럼 조리 상태가 다른 품목을 합치지 않으며 기존 수량 환산·입고 확인 조건을 유지한다. 실제 운영 DB에서 이름 충돌을 확인했으나 수정 코드의 운영 배포·실제 입고 재검수는 [확인 필요]다.

## 적용과 확인

기존 Supabase 식약처 데이터와 `kini_private`, `kini_app` 설정을 전제로 합니다. 새 환경에서는 DB 관리자 역할로 [USDA 적재 SQL](../../app/db/supabase_usda_portions.sql)을 먼저 실행하고, [조회 SQL](../../app/db/supabase_food_lookups.sql)을 한 번 적용합니다. 운영 프로젝트에는 두 단계가 적용되어 있습니다. 뷰는 서버의 제한된 DB 역할에서 조회합니다.

```sql
-- 예시. 실제 입력은 서버에서 바인딩합니다.
SELECT name, size_label, edible_grams, energy_kcal
FROM kini_private.ingredient_nutrition_lookup
WHERE name = '사과' AND portion_kind = 'piece'
ORDER BY edible_grams;

SELECT food_id, name, basis_amount, basis_unit, energy_kcal
FROM kini_private.food_photo_lookup
WHERE name = '김밥'
ORDER BY food_id
LIMIT 10;

SELECT recipe_id, name, ingredients_text
FROM kini_private.recipe_recommendation_lookup
WHERE name LIKE '%두부%'
ORDER BY name, recipe_id
LIMIT 10;
```

2026년 11월 30일 `kini_app` 권한으로 중간 사과 182g, 김밥 후보 3건, 추천 후보 1,152건을 확인했습니다. 익명 역할에 음식 조회 권한이 없고, 앱 역할에는 USDA 영양 테이블의 쓰기 권한이 없습니다.

## 앱 연동 결정

- [먼저 결정] 사진 인식 후 후보 선택 및 실제 섭취량 확인을 어떤 화면에서 처리할지 정합니다. 사진만으로 중량을 확정할 수 없습니다.
- USDA 식품·분량을 재고의 식자재 ID에 연결할 때는 품종과 생것·조리 상태, 가식부 기준을 확인합니다.
- 레시피 후보의 원문 재료 목록을 바탕으로 재고·알레르기를 확정하려면 검토된 식자재 연결이 필요합니다. 현재 조회 뷰는 후보 조회까지 담당합니다.

## public 테이블 이름 전환

Supabase Table Editor의 식품·레시피 객체 9개에서 `catalog_`를 제거합니다. 예를 들어 `public.catalog_foods`는 `public.foods`, `public.catalog_recipes`는 `public.recipes`가 됩니다. 앱 전용 스키마의 객체 이름은 이 전환 범위 밖입니다.

기존 배포와 적재 배치는 이전 테이블명을 호출합니다. 전환 작업은 DB와 서버를 함께 다룹니다.

1. 새 서버 버전을 준비하고 기존 조회 앱과 식약처 적재 작업을 일시 중지합니다.
2. DB 관리자 권한으로 [이름 전환 SQL](../../app/db/supabase_rename_food_tables.sql)을 실행합니다. 기존 객체를 이름 변경하므로 데이터, FK, RLS 정책이 보존되며 용량 확인 함수도 새 이름을 사용합니다.
3. 새 서버 버전을 시작해 음식 검색과 레시피 조회를 확인합니다. 전환 전에 생성해 둔 미실행 적재 SQL은 새 버전으로 다시 생성하세요.
4. Table Editor를 새로고침해 `foods`, `recipes` 등 새 이름을 확인합니다.

2026년 11월 30일 운영 DB 트랜잭션에서 이름 변경, 용량 확인 함수, `kini_app`의 기존 조회 뷰를 검증하고 롤백했습니다. 실제 전환은 서버 배포와 함께 진행합니다.
