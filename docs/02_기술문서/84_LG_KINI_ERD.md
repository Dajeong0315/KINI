# LG_KINI ERD

2026-12-03 · 새 Supabase `LG_KINI` (`rgmtyjsmojsfqzdzawvu`) · 실제 적용 구조 기준

## SRC-LGK-001 근거와 범위

- 상위 요구사항: [기능·비기능 요구사항](../01_제출문서/04_기능_비기능요구사항.md). 아래 FR 연결은 데이터가 지원하는 요구사항이며 앱 구현 완료를 뜻하지 않는다.
- 구조 근거: [초기 구축 SQL](../../deploy/lg-kini-greenfield/20261203060210_kini_greenfield.sql), [식이섬유 JSON 이관 SQL](../../deploy/lg-kini-greenfield/20261203063927_kini_nutrition_fiber_jsonb.sql).
- 후속 구조 근거: [총 조리시간 보완 SQL](../../deploy/lg-kini-greenfield/20261203080228_kini_recipe_time_details.sql).
- 대조 근거: 2026-12-03 새 LG_KINI의 컬럼·제약·인덱스·함수·RLS·테이블 권한·마이그레이션 이력을 읽기 전용 조회했다.
- 초기 구축의 핵심 업무 범위는 `kini_private` 9개·101컬럼, `public` 5개·50컬럼, `sources` 5개·27컬럼으로 총 19개·178컬럼이다. 외래키는 복합키를 포함해 24개다.
- 이전 39테이블 설계와 기존 운영 DB의 015 마이그레이션 설명을 이 폴더에서 교체했다. 과거 내용은 Git 이력에 남는다. 운영 앱의 기존 DB·마이그레이션·연결 설정은 변경하지 않는다.

## ERD-LGK-001 가구·재고·추천·조리·식사

확대·다운로드: [가구·재고 관계도 SVG](84_erd_household.svg).

실선은 실제 외래키다. 엔터티 이름의 `kini_private_`·`public_`·`sources_`는 스키마를 구분한다. 그림은 키 중심 요약이며 전체 178컬럼과 제약은 [DBML](37_erd.dbml)·[테이블 정의서](56_테이블정의서.md)에 있다.

```mermaid
erDiagram
  kini_private_accounts {
    uuid id PK
  }
  kini_private_members {
    uuid id PK
    uuid account_id FK
    text name
  }
  kini_private_fridges {
    uuid id PK
    uuid account_id FK
    text name
  }
  kini_private_inventory_items {
    uuid id PK
    uuid account_id FK
    text ingredient_id FK
    text name
    numeric quantity
    uuid fridge_id FK
  }
  kini_private_inventory_events {
    uuid id PK
    uuid account_id FK
    text status
    uuid cooking_session_id FK
  }
  kini_private_recommendations {
    uuid id PK
    uuid account_id FK
    text status
  }
  kini_private_cooking_sessions {
    uuid id PK
    uuid account_id FK
    uuid recommendation_id FK
    text status
  }
  kini_private_meals {
    uuid id PK
    uuid account_id FK
    uuid member_id FK
    date meal_date
    text meal_slot
    text status
  }
  kini_private_operation_logs {
    uuid id PK
    uuid account_id FK
    uuid member_id FK
    text status
  }
  public_ingredients {
    text id PK
    text name
  }
  kini_private_accounts ||--o{ kini_private_cooking_sessions : "account_id"
  kini_private_recommendations |o--o{ kini_private_cooking_sessions : "account_id, recommendation_id"
  kini_private_accounts ||--o{ kini_private_fridges : "account_id"
  kini_private_cooking_sessions |o--o{ kini_private_inventory_events : "account_id, cooking_session_id"
  kini_private_accounts ||--o{ kini_private_inventory_events : "account_id"
  kini_private_accounts ||--o{ kini_private_inventory_items : "account_id"
  kini_private_fridges |o--o{ kini_private_inventory_items : "account_id, fridge_id"
  public_ingredients |o--o{ kini_private_inventory_items : "ingredient_id"
  kini_private_accounts ||--o{ kini_private_meals : "account_id"
  kini_private_members ||--o{ kini_private_meals : "account_id, member_id"
  kini_private_accounts ||--o{ kini_private_members : "account_id"
  kini_private_accounts |o--o{ kini_private_operation_logs : "account_id"
  kini_private_members |o--o{ kini_private_operation_logs : "account_id, member_id"
  kini_private_accounts ||--o{ kini_private_recommendations : "account_id"
```

## ERD-LGK-002 카탈로그·출처·릴리스

확대·다운로드: [카탈로그·출처 관계도 SVG](84_erd_catalog.svg).

```mermaid
erDiagram
  public_ingredients {
    text id PK
    text name
  }
  public_recipes {
    text id PK
    text name
    int4 estimated_cook_time_minutes
    uuid release_id FK
    text external_id FK
  }
  public_foods {
    uuid release_id PK, FK
    text external_id PK, FK
    text name
  }
  public_recipe_ingredients {
    text recipe_id PK, FK
    int8 line_no PK
    text ingredient_id FK
    numeric quantity
  }
  public_ingredient_conversions {
    text ingredient_id PK, FK
    int8 rule_no PK
    text ingredient_name
  }
  sources_registry {
    text code PK
    text name
  }
  sources_releases {
    uuid id PK
    text source_code FK
    text status
  }
  sources_active_data_releases {
    text source_code PK, FK
    uuid release_id FK
    text release_status FK
  }
  sources_source_records {
    uuid release_id PK, FK
    text external_id PK
  }
  sources_evidence {
    uuid id PK
    uuid release_id FK
    text external_id FK
  }
  sources_source_records ||--o| public_foods : "release_id, external_id"
  public_ingredients ||--o{ public_ingredient_conversions : "ingredient_id"
  public_ingredients |o--o{ public_recipe_ingredients : "ingredient_id"
  public_recipes ||--o{ public_recipe_ingredients : "recipe_id"
  sources_source_records |o--o| public_recipes : "release_id, external_id"
  sources_releases ||--o| sources_active_data_releases : "release_id, source_code, release_status"
  sources_registry ||--o| sources_active_data_releases : "source_code"
  sources_source_records ||--o{ sources_evidence : "release_id, external_id"
  sources_registry ||--o{ sources_releases : "source_code"
  sources_releases ||--o{ sources_source_records : "release_id"
```

물리 FK의 NULL 허용 여부와 PK·UNIQUE를 반영해 관계를 표시했다. 복합키의 각 컬럼과 삭제 동작은 DBML·정의서를 기준으로 한다.

## ERD-LGK-003 JSON 내부 참조와 검증

| 저장 위치 | 논리적 참조 | 검증 범위 |
|---|---|---|
| recommendations.participant_ids | members.id | 같은 가구의 구성원 |
| recommendations.candidates / selected_candidate_id | 후보 JSON 내부 ID와 recipe_ref | 후보 형식·중복·선택 후보 존재 |
| cooking_sessions.recipe_ref | 공통 레시피 source / id / version | 참조 형식 및 연결 추천 후보와 일치 |
| inventory_events.items | inventory_items 및 복구 원본 이벤트·항목 | 가구·단위·잔량·복구 원본·중복 검증 |
| meals.items | 조리 세션 및 레시피 참조 | 같은 가구 조리·레시피 참조 형식·영양 상태 |
| meals.feedback.member_id | members.id | 같은 가구의 피드백 작성자 |

위 참조는 SQL 외래키 24개에 포함하지 않는다. JSON 상세 계약과 갱신·삭제 제약은 정의서의 TBL-LGK-JSON과 적용 SQL을 기준으로 한다.

## ERD-LGK-004 읽기 기준

- 핵심 흐름: 계정 → 구성원·냉장고·재고 → 추천 → 실제 조리 → 재고 이벤트 및 구성원별 식사.
- 카탈로그: 레시피 → 재료 행 → 식자재 → 단위 환산. 음식 영양 foods는 레시피와 별도 데이터다.
- 출처: registry → releases → source_records → evidence. active_data_releases는 사용할 게시 버전을 가리킨다.
- 운영 앱 DB의 BIGINT 가구·구성원 계약과 새 DB의 UUID account_id 계약은 같지 않다. 이번 문서 병합으로 앱이 전환되지는 않는다.

## DEC-LGK-001 사람이 결정해야 할 것

1. **[먼저 결정] 새 DB로 전환할 시점과 범위.** 팀 앱의 기존 DB와 새 LG_KINI는 별도 프로젝트다. 이번 문서 병합은 앱 연결 전환이 아니다.
2. 인증 방식과 `accounts` / Supabase Auth 매핑, 서버 역할·호출 계약, 사용자 데이터 이전 범위를 확정한다.
3. 추천·조리·재고·식사·알림 및 영양 재계산의 JSON 계약과 전체 앱 흐름을 검증한다. 테이블 존재만으로 요구사항 구현 완료로 보지 않는다.
4. 미연결 재료·확인되지 않은 인분·수량·개인 소비기한 등의 NULL을 어떤 원천으로 보완할지 결정한다. 확인되지 않은 값은 임의 추정하지 않는다.

## ERD-LGK-005 조리시간 단일화

레시피 시간은 `estimated_cook_time_minutes` 하나다. 상태·근거·이전 값은 `sources.evidence`에서 관리하고, cooking JSON의 중복 시간 키는 제거했다.

## SRC-LGK-002 실용 조리시간 후속 변경

마이그레이션 `20261203083039`로 레시피 시간은 estimated_cook_time_minutes 하나로 통일했다. [최신 시간 기준과 전후 분석](49_식약처_조리시간.md)을 따른다. 이 문서의 핵심 ERD는 기존 19개 테이블·178컬럼·24외래키 범위다. 별도 재고 연동 작업의 fridge_stock·stock_event 테이블과 current_stock 조회 뷰는 이 ERD 범위에 포함하지 않는다. 병행 작업 영역의 권한·함수·앱 전환 상태는 별도 적용 이력을 확인한다.
