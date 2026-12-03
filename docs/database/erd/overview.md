# KINI 데이터베이스 ERD 모음

**TBL-ERD-DOC-01 · 범위와 근거** — 정리일 2026-12-01 KST / 작성 도구 Codex / 기준 main `8b4c600e8edb934bbcbfc19de281c21047b1dabb`. 기존 설계 ERD를 별도 파일로 추출하고, PostgreSQL migration 001~014에서 확인한 서비스 핵심 관계를 보완했다. 아래 그림은 읽기 쉬운 부분 ERD이며 전체 컬럼·전체 테이블 목록은 SQL이 기준이다. 현재 운영 DB를 직접 조회한 결과가 아니다.

**TBL-ERD-DOC-02 · 읽는 순서** — [보완 내역·제약·확인 항목](CHANGES_20261201.md)을 먼저 확인한다. 코드와 최신 요구사항의 차이를 신규 테이블이 구현된 것처럼 표시하지 않았다. 최신 요구사항은 [FR/NFR](../../product/04_기능_비기능요구사항.md)에서 상위 REQ·UC로 추적한다.

| ID | 파일 | 범위·상위 근거 |
| --- | --- | --- |
| TBL-ERD-ORIGINAL | [20261125_original_service.mmd](20261125_original_service.mmd) | 기존 [DB 설계 5장](../../architecture/DB_아키텍처_및_연동_설계.md)의 ERD 원문. 과거 설계 보존 |
| TBL-ERD-01~03 | [service_family_inventory.mmd](service_family_inventory.mmd) | PostgreSQL 인증·가구·프로필·서비스 재고. migration 001~004·011·014 |
| TBL-ERD-04~05 | [service_meals_feedback.mmd](service_meals_feedback.mmd) | 식사·추천·조리·섭취·피드백. migration 001·004~006·010·012 |
| TBL-ERD-06 | [public_catalog_baseline.mmd](public_catalog_baseline.mmd) | 공개 식품·레시피 카탈로그 기본 논리 구조. [기본 SQL](../../../db/supabase_food_catalog.sql) |
| TBL-ERD-07 | [vision_inventory.mmd](vision_inventory.mmd) | [Vision 재고 설계 2장](../../../modules/vision/docs/DB_재고테이블_설계_설명.md)의 ERD 원문 |

**TBL-ERD-DOC-03 · 관계 표기** — 실선은 각 범위 내 선언된 FK를 표시한다. 복합 FK는 하나의 관계선으로 나타낸다. PK/FK 표시는 해당 속성의 키 참여를 의미하고 복합 키는 여러 속성에 표시한다. 필수 FK의 부모는 1, nullable FK의 부모는 0~1로 표시한다. 자식은 0개 이상이며 PK·UNIQUE로 제한된 경우 최대 1개다. 그림에 생략된 속성·테이블·제약은 SQL을 확인한다. Vision·기존 설계 그림은 당시 표기를 그대로 보존한다.

**TBL-ERD-DOC-04 · 저장소 구분** — 서비스 운영 PostgreSQL의 보호된 `kini_private`, 공개 카탈로그 `public`, Vision 시연용 `public.food_item/capture/stock_event/fridge_stock`은 목적과 권한이 다르다. 기본 migration의 스키마 없는 이름은 적용 search_path를 따른다. `local_` 접두어는 호환 이름이며 SQLite 저장 위치를 뜻하지 않는다. 배포 이력은 [서버 PostgreSQL 연결 기록](../../verification/2단계_서버_PostgreSQL_연결완료_2026-11-27.md)을 참고한다.

**TBL-ERD-DOC-05 · 연결 주의** — `public_catalog_ingredient_links`의 release_id/food_id는 승인된 외부 카탈로그 참조이며 public에 대한 물리 FK가 없다. 이름·숫자 ID 일치로 직접 조인하지 않는다. Vision 개수 재고와 서비스 quantity_g를 자동 환산하지 않는다.

## TBL-ERD-01~03 · 서비스 계정·가구·재고

```mermaid
erDiagram
  local_accounts ||--o{ account_households : account_id
  households ||--o{ account_households : household_id
  account_households ||--o{ auth_sessions : account_id_household_id
  local_accounts ||--o{ local_account_sessions : account_id
  households ||--o{ members : household_id
  members ||--o{ member_allergies : member_id
  members ||--o{ member_health_constraints : member_id
  members ||--o{ member_preferences : member_id
  members ||--o{ member_nutrition_targets : member_id
  households ||--o{ inventory_items : household_id
  ingredients |o--o{ inventory_items : ingredient_id
  households ||--o{ inventory_events : household_id
  inventory_items |o--o{ inventory_events : inventory_item_id
  households ||--o| inventory_sync_state : household_id
  inventory_events ||--o| inventory_event_changes : event_id
  inventory_items ||--o{ inventory_event_changes : inventory_item_id
  ingredients ||--o{ inventory_event_changes : ingredient_id
  local_accounts ||--o{ inventory_event_changes : confirmed_by
  local_accounts {
    uuid id PK
    text login_name UK
    text password_hash
    boolean active
  }
  account_households {
    uuid account_id PK,FK
    bigint household_id PK,FK
    text role
  }
  auth_sessions {
    text token_hash PK
    uuid account_id FK
    bigint household_id FK
    bigint expires_at
    bigint revoked_at
  }
  local_account_sessions {
    text token_hash PK
    uuid account_id FK
    bigint expires_at
    bigint revoked_at
  }
  households {
    bigint id PK
    text name
  }
  members {
    bigint id PK
    bigint household_id FK
    text name
    integer age
    double height_cm
    double weight_kg
    text activity_level
    text reference_sex
  }
  member_nutrition_targets {
    bigint member_id PK,FK
    text nutrient PK
    double amount
    text source_type
  }
  ingredients {
    bigint id PK
    text name UK
  }
  inventory_items {
    bigint id PK
    bigint household_id FK
    bigint ingredient_id FK
    double quantity
    text unit
    double quantity_g
    text data_status
    boolean label_confirmed
    text storage_location
    text package_state
  }
  inventory_events {
    bigint id PK
    bigint household_id FK
    uuid client_event_id
    text action
    text status
    bigint inventory_item_id FK
    text payload_sha256
  }
  inventory_event_changes {
    bigint event_id PK,FK
    bigint ingredient_id FK
    bigint inventory_item_id FK
    double quantity_g
    double before_quantity_g
    double after_quantity_g
    uuid confirmed_by FK
  }
  inventory_sync_state {
    bigint household_id PK,FK
    bigint inventory_version
  }
```

## TBL-ERD-04~05 · 서비스 식사·조리·섭취·피드백

```mermaid
erDiagram
  households ||--o{ meal_sessions : household_id
  meal_sessions ||--o{ meal_session_participants : session_id
  members ||--o{ meal_session_participants : member_id
  meal_sessions ||--o{ meal_data_context : meal_session_id
  households |o--o{ recommendation_requests : household_id
  recommendation_requests |o--o{ recommendation_candidates : request_id
  recipes |o--o{ recommendation_candidates : recipe_id
  households ||--o{ cooking_sessions : household_id
  meal_sessions ||--o{ cooking_sessions : meal_session_id
  recommendation_requests ||--o{ cooking_sessions : request_id
  recipes ||--o{ cooking_sessions : recipe_id
  meal_sessions |o--o{ meal_records : session_id
  recipes |o--o{ meal_records : recipe_id
  meal_records |o--o| cooking_sessions : meal_record_id
  meal_records |o--o{ meal_record_items : record_id
  members |o--o{ meal_record_items : member_id
  meal_record_items |o--o{ nutrition_intakes : record_item_id
  cooking_sessions ||--o{ cooking_inventory_event_links : cooking_session_id
  inventory_events ||--o| cooking_inventory_event_links : event_id
  meal_records ||--o| meal_feedback : record_id
  members ||--o{ meal_feedback : member_id
  meal_records ||--o{ meal_account_feedback : record_id
  local_accounts ||--o{ meal_account_feedback : account_id
  meal_sessions {
    bigint id PK
    bigint household_id FK
    text meal_type
    timestamptz created_at
  }
  meal_session_participants {
    bigint session_id PK,FK
    bigint member_id PK,FK
  }
  meal_data_context {
    bigint meal_session_id PK,FK
    text source_code PK
    text release_id
  }
  cooking_sessions {
    bigint id PK
    bigint household_id FK
    bigint meal_session_id FK
    bigint request_id FK
    bigint recipe_id FK
    text ingredients_json
    text status
    bigint meal_record_id FK,UK
    integer planned_servings
  }
  cooking_inventory_event_links {
    bigint event_id PK,FK
    bigint cooking_session_id FK
  }
  meal_records {
    bigint id PK
    bigint session_id FK
    bigint recipe_id FK
    text eaten_at
  }
  meal_record_items {
    bigint id PK
    bigint record_id FK
    bigint member_id FK
    double servings
  }
  nutrition_intakes {
    bigint record_item_id FK
    text nutrient
    double amount
  }
  meal_feedback {
    bigint record_id PK,FK
    bigint member_id FK
    text status
    text taste
    text seasoning
    text difficulty
    bigint revision
  }
  meal_account_feedback {
    bigint record_id PK,FK
    uuid account_id PK,FK
    text taste
    text salt
    text difficulty
    timestamptz updated_at
  }
```

## TBL-ERD-06 · public 카탈로그 기본 논리 구조

```mermaid
erDiagram
  data_sources ||--o{ data_releases : source_code
  data_sources ||--o| active_data_releases : source_code
  data_releases ||--o| active_data_releases : release_id_source_code_status
  data_releases ||--o{ source_records : release_id
  source_records ||--o| catalog_foods : release_id_external_id_kind
  source_records ||--o| catalog_recipes : release_id_external_id_kind
  catalog_foods ||--o{ catalog_food_nutrients : release_id_food_id
  catalog_recipes ||--o{ catalog_recipe_steps : release_id_recipe_id
  catalog_recipes ||--o{ catalog_recipe_ingredients : release_id_recipe_id
  catalog_recipes ||--o{ catalog_recipe_nutrients : release_id_recipe_id
  nutrient_definitions ||--o{ catalog_food_nutrients : nutrient
  nutrient_definitions ||--o{ catalog_recipe_nutrients : nutrient
  data_releases {
    uuid id PK
    text source_code FK
    text source_revision
    text status
  }
  source_records {
    uuid release_id PK,FK
    text external_id PK
    text kind
    jsonb payload_json
    text payload_sha256
  }
  catalog_foods {
    uuid release_id PK,FK
    text external_id PK,FK
    text kind FK
    text name
    numeric basis_amount
    text basis_unit
  }
  catalog_food_nutrients {
    uuid release_id PK,FK
    text food_id PK,FK
    text nutrient PK,FK
    numeric amount
  }
  catalog_recipes {
    uuid release_id PK,FK
    text external_id PK,FK
    text kind FK
    text name
    numeric servings
    integer cook_time_minutes
  }
  active_data_releases {
    text source_code PK,FK
    uuid release_id FK
    text release_status FK
    bigint cache_version
  }
```

## TBL-ERD-07 · Vision 시연 재고 원본

```mermaid
erDiagram
    food_item ||--o{ fridge_stock : "품목"
    food_item ||--o{ stock_event  : "품목"
    capture   |o--o{ stock_event  : "촬영 근거"
    stock_event |o--o{ fridge_stock : "넣은 이벤트 (in_event_id)"
    stock_event |o--o{ fridge_stock : "꺼낸 이벤트 (out_event_id)"

    food_item {
        text food_id PK "milk"
        text food_name "우유"
        text unit "개"
        smallint shelf_days "보관 가능 일수"
        text default_loc_x "L / C / R"
        smallint default_loc_y "1 / 2"
        smallint demo_init_qty "초기화 개수"
        text nutri_code "영양 DB 코드"
        timestamptz created_at
    }
    capture {
        text capture_id PK
        text engine "yolo:yoloe-v8m-seg.pt / openai:... / mock"
        text before_path
        text after_path
        jsonb result_json "AI 결과 원본"
        boolean needs_confirmation
        integer latency_ms
        timestamptz created_at
    }
    stock_event {
        bigint event_id PK
        text capture_id FK "수동이면 NULL"
        text food_id FK
        smallint delta_qty "+2 / -1"
        text loc_x "아는 경우만"
        smallint loc_y "아는 경우만"
        text source "vision / manual"
        text status "pending / confirmed / rejected"
        timestamptz created_at
        timestamptz decided_at
    }
    fridge_stock {
        bigint stock_id PK
        text food_id FK
        timestamptz date_in
        timestamptz date_out "NULL = 냉장고 안"
        date expire_date "소비기한"
        text out_reason "consumed / discarded"
        text loc_x
        smallint loc_y
        bigint in_event_id FK
        bigint out_event_id FK
    }
```

## TBL-ERD-ORIGINAL · 2026-11-25 서비스 설계 원본

```mermaid
erDiagram
  local_accounts ||--o{ account_households : belongs
  households ||--o{ account_households : grants
  account_households ||--o{ auth_sessions : authorizes
  households ||--o{ members : contains
  households ||--o{ meal_sessions : owns
  meal_sessions ||--|{ meal_session_participants : selects
  members ||--o{ meal_session_participants : participates
  meal_sessions ||--o{ cooking_sessions : prepares
  meal_sessions ||--o{ meal_records : records
  meal_records ||--|{ meal_record_items : portions
  members ||--o{ meal_record_items : eats
  meal_record_items ||--o{ nutrition_intakes : snapshots
```

