# kini_private 구조 조사와 정리 초안

**TBL-KP-STATUS-01 · 2026-12-03 진행 상태** — 상위 TBL-KP-01 및 사용자의 후속 설명. DB 개편은 진행 중이며 김재웅의 스키마 정리 후 앱 연결을 다시 진행한다. 이 폴더는 조사 당시 구조와 [12월 2일 전환 기록](PRIVATE_V2_CUTOVER.md), [조회 컬럼·뷰 기록](READABLE_COLUMNS_AND_VIEWS.md)을 함께 보관한다. 아래 “DB에 접속하지 않았다”는 최초 조사 범위이고, 후속 적용 이력은 각 문서를 따른다. 이번 Git 반영은 최종 DB 계약 확정·운영 재적용·앱 재연결을 의미하지 않는다. 12월 3일에는 실제 DB를 재조회하지 않았다.

**TBL-KP-00 · 조사 기준** — 2026-12-02 KST, 작성 도구 Codex. GitHub KINI main `d86c82c`의 문서·migration 001~019·앱 소스와 PR #74·#81·#82를 조사했다. 이번 작업은 운영 DB에 접속하지 않았다. 아래 “코드 관측”은 저장소 확인이며 현재 DB 실측이 아니다. 운영 적용·사용 빈도·미사용 여부는 [확인 필요]다.

**TBL-KP-01 · 상위 근거** — 제품 정책은 [PRD](../../dajeong/01_PRD_MVP.md)의 DOC-01~03, [UC 명세](../../dajeong/03_유스케이스/유스케이스명세서.md), [FR/NFR](../../dajeong/04_기능_비기능요구사항.md)를 따른다. PP→REQ→UC→FR/NFR 추적은 이 문서들을 재사용한다. 보고서 페이지별 사실은 [원문 정리](../../00_source/report.md)에 있다. SQL·코드에서 추가 확인한 구현 상태는 보고서의 사실이나 새 요구사항으로 바꾸지 않는다. 정리 방향은 제안이며 [확인 필요]다.

## TBL-KP-02 · 먼저 읽을 자료

상위: TBL-KP-01, UC-01~07.

| 자료 ID | 자료 | 읽는 목적과 한계 |
|---|---|---|
| TBL-KP-S01 | [테이블 정의서](../../jaewoong/09_데이터/테이블정의서.md), [ERD](../../jaewoong/09_데이터/erd.dbml) | 목표 설계 39개. 현재 물리 구조 목록으로 사용하지 않는다. |
| TBL-KP-S02 | [Supabase 구현 대조](../../jaewoong/09_데이터/Supabase_구현대조.md) | 015에서 운영 구조를 재사용하며 18개를 추가한 이유. 이후 019와 함께 읽는다. |
| TBL-KP-S03 | [기존 ERD 모음](../database-erd/README.md) | 핵심 관계를 익히는 입문 자료. 기준은 001~014라 최신 전체 구조가 아니다. |
| TBL-KP-S04 | [private 최초 적용 기록](../../Supabase_private_적용결과_2026-11-27.md) | kini_app/kini_migrator, RLS와 서버 인증 경계. 당시 001~009 기록. |
| TBL-KP-S05 | [최신 배포·019 대조 기록](../../dajeong/실제_DB_가족맞춤추천_연결_2026-12-01.md) | TBL-QUANTITY-02~03, KPI-QUANTITY-03~05: 018 미적용·019 출처·호환 뷰. |
| TBL-KP-S06 | [옛 DB 아키텍처](../../DB_아키텍처_및_연동_설계.md) | SQLite 중심이었던 초기 설계의 역사. 현재 운영 설명으로 그대로 인용하지 않는다. |
| TBL-KP-S07 | [PR #74](https://github.com/Dajeong0315/KINI/pull/74), [PR #81](https://github.com/Dajeong0315/KINI/pull/81), [PR #82](https://github.com/Dajeong0315/KINI/pull/82) | 운영 적용과 main 파일 동기화가 다른 시점에 일어났다는 근거. 최신 PR #82 기록은 019 적용·018 미적용을 보고한다. 이번 조사에서 재검증하지 않았다. |

## TBL-KP-03 · 담당 범위와 구조 지도

상위: TBL-KP-S01~05, UC-01~07, FR-001~177.

`kini_private`는 로그인·가구·재고·추천·조리·식사·영양 등 앱 데이터를 담는 보호된 스키마다. 공개 식품 원천을 담는 `public`, Vision 데모의 별도 재고 구조와 구분한다. private 안에도 과거 카탈로그 및 공식 식품 적재 구조가 있어 “private = 개인정보 테이블만”으로 이해하면 안 된다.

| 영역 ID | 영역 / 핵심 객체 | 사용자 흐름과 정리 관점 |
|---|---|---|
| TBL-KP-G01 | 계정·가구: local_accounts, account_households, households, members, auth_sessions, local_account_sessions | UC-01 / FR-136~143. 계정과 가족 구성원은 다른 개념. 가구 가입 전 계정 세션과 가구 권한 세션도 다르다. |
| TBL-KP-G02 | 프로필·동의: member_allergies, member_preferences, member_health_constraints, member_nutrition_targets, consent_records | UC-01 / FR-001~014·126·140~142. 알레르기 목록과 없음/미확인 상태를 구별한다. |
| TBL-KP-G03 | 식자재·영양: ingredients, ingredient_aliases, unit_conversions, ingredient_nutrition, ingredient_allergen_tags | UC-02~03 / FR-016~025·029~033. 원래 단위, 질량, 추정 여부, 영양 출처의 역할을 구별한다. ingredient_nutrition은 019 이후 뷰. |
| TBL-KP-G04 | 재고·이력: inventory_items, inventory_events, inventory_event_changes, inventory_sync_state | UC-02·04 / FR-018~026·147~160. 현재 잔량, 반영 이력, 중복 방지는 각각 다른 역할이다. |
| TBL-KP-G05 | 추천·조리: recipes, recipe_ingredients, recommendation_requests, recommendation_candidates, cooking_sessions, cooking_ingredient_changes, cooking_inventory_event_links | UC-03~04 / FR-027~065. 추천 후보·조리 초안·실제 차감을 구별한다. |
| TBL-KP-G06 | 식사·영양: meal_sessions, meal_session_participants, meal_records, meal_record_items, nutrition_intakes | UC-05~06 / FR-066~105. 현재 구현의 개인 섭취는 meal_record_items에 연결된다. 목표 ERD의 개인별 meal_records와 다르다. |
| TBL-KP-G07 | 확정·재계산·복구: meal_drafts, meal_draft_items, meal_save_requests, meal_save_results, nutrition_intake_status, nutrition_recalc_jobs, inventory_restore_offers, inventory_restore_items | UC-05~06 / FR-072~105·147~160·173~177. 응답 유실·중복 저장·최신 버전·복구 원본을 보장하는 구조. 행 수가 적다는 이유로 삭제하지 않는다. |
| TBL-KP-G08 | 안내·측정: member_meal_skips, meal_reminder_settings, meal_reminders, meal_reminder_deliveries, evaluation_runs, event_log, ai_call_log | UC-07 / FR-106~128·161~170. 설정·안내 상태·접점별 전달, 행동과 AI 호출은 수명이 다르다. |
| TBL-KP-G09 | 원천·개인화·운영 보조: catalog_*, official_*, data_* 계열, preference_evidence, inferred_preferences, recommendation_feedback, meal_feedback, meal_account_feedback, metadata, schema_migrations 등 | UC-03·05~06 / FR-029~042·078~105·121~128. 이관·조회 경로와 정책을 확인한 뒤 통폐합 판단. 전체 객체명은 TBL-KP-08 참조. |

```mermaid
flowchart LR
  A[계정과 가구] --> B[구성원과 프로필]
  C[식자재와 원천 영양] --> D[재고]
  B --> E[식사 참여자와 추천]
  D --> E
  E --> F[조리 세션]
  F --> G[재고 차감 이력]
  F --> H[식사 기록]
  H --> I[개인 섭취 항목]
  I --> J[당시 섭취 영양]
```

**TBL-KP-03-A · 그림의 의미** — 상위: TBL-KP-G01~07. 업무 흐름의 축약 지도이며 물리 FK 전체를 표시한 ERD가 아니다. 조리 완료와 실제 섭취 확정은 별도 의미로 유지한다.

## TBL-KP-04 · 이미 진행된 단순화

상위: TBL-KP-S02·05·07, FR-003·074~105, [019 SQL](../../../db/migrations/019_phase_one_state_and_ingredients.sql).

| ID | 이전 객체 | 019의 변경 | 조사 결론 |
|---|---|---|---|
| TBL-KP-C01 | member_profile_state | allergy_status·allergy_confirmed_at을 members로 이관하고 별도 테이블 제거 | 이미 합친 구조를 다시 통합 대상으로 잡지 않는다. |
| TBL-KP-C02 | meal_intake_state | 날짜·끼니·revision·갱신 시각을 meal_record_items로 이관하고 별도 테이블 제거 | 재계산 FK·함수도 함께 바뀌었다. 컬럼만 합친 변경이 아니다. |
| TBL-KP-C03 | ingredient_nutrition | 영양 컬럼을 ingredients로 이관하고 같은 이름의 security_invoker 뷰 제공 | 앱은 여전히 기존 이름을 조회한다. INSERT/DELETE 변환 트리거와 삭제 보호도 있어 뷰 삭제는 별도 호환성 작업이다. |

**TBL-KP-04-A · 접근 권한 주의** — 상위: TBL-KP-C01~03, NFR-007·010~012. 019는 kini_app의 members·meal_record_items 권한을 기존 열로 제한한다. 부모 테이블에 컬럼이 존재해도 앱 역할이 새 상태를 사용할 수 있다는 뜻은 아니다. 최초 private RLS 정책도 서버 역할 경계이며 가구별 격리는 서버 인증·소유권 검사와 함께 검증해야 한다.

## TBL-KP-05 · 정리 후보와 유지할 구분

상위: TBL-KP-G01~09. 아래는 실행 결정이 아닌 제안 [확인 필요].

| 후보 ID | 대상 | 판단 / 다음 확인 |
|---|---|---|
| TBL-KP-R01 | 초기 SQLite 문서·39개 목표 ERD·001~014 ERD·019 이후 물리 구조 | 최우선은 문서에 설계/적용 이력/현재 코드 기준을 명시하고 019 기준으로 다시 대조하는 것. 서로 다른 버전의 테이블을 합산하지 않는다. |
| TBL-KP-R02 | private catalog_* / official_* / public 원천과 각 링크 | 정리 우선 후보. 출처·릴리스·승인 매핑·읽기/쓰기 경로가 겹치는지 조사한다. 이름 유사성만으로 복제나 미사용이라고 결론내리지 않는다. public_catalog_ingredient_links는 public에 물리 FK가 없어 ID 숫자만으로 조인하면 안 된다. |
| TBL-KP-R03 | nutrition_intakes / nutrition_intake_status / nutrition_recalc_jobs | 값·계산 상태·실행 예약의 차이를 먼저 보존한다. 하나로 합치려면 버전 검사·확인된 0/미확인 NULL·삭제 후 재생성 방지 조건을 유지해야 한다. |
| TBL-KP-R04 | auth_sessions / local_account_sessions | 둘 다 local_identity.py에서 읽고 쓴다. 가구 연결 전/후 권한 차이가 있어 단순 중복으로 판단하지 않는다. |
| TBL-KP-R05 | meal_feedback / meal_account_feedback / recommendation_feedback | 공유 식후 평가·계정별 평가·추천 행동 신호라는 구분부터 확인한다. 작성 주체·수정 정책·소비 API가 같아야 통합을 검토할 수 있다. |
| TBL-KP-R06 | 015 저장 함수·안내·로그 등 추가 기반 | 구현 대조 문서에는 앱 연결이 후속으로 기록돼 있다. 이번 app/*.py 정적 검색에서도 begin_meal_save 호출을 찾지 못했다. SQL·외부 작업자·동적 호출은 별도 확인하며 미사용으로 확정하지 않는다. |
| TBL-KP-R07 | TEXT 날짜·JSON과 정형 컬럼 혼재 | 타입 정리를 제안하되 정렬·타임존·기존 API 직렬화·백필 실패·롤백을 먼저 검증한다. 테이블 수 감소와 별도 작업이다. |

## TBL-KP-06 · 다음 실제 DB 점검 순서

상위: TBL-KP-04~05. 운영 실측은 후속 [확인 필요].

1. **TBL-KP-V01**: READ ONLY 트랜잭션에서 current_schema/current_user, schema_migrations와 Supabase migration 이력을 대조한다. 파일 존재를 적용 완료로 보지 않는다. 018 미적용·019 적용을 재확인한다.
2. **TBL-KP-V02**: pg_class/pg_namespace에서 일반·분할 테이블, 뷰·구체화 뷰를 구분하고 FK·인덱스·트리거·함수·권한·RLS 의존성을 수집한다. 행 데이터·개인정보는 출력하지 않는다.
3. **TBL-KP-V03**: 객체별 크기·추정 행 수·활성 읽기/쓰기 경로와 담당 기능을 붙인다. 통계 초기화 시점과 외부 적재 작업을 함께 확인한다. 정적 참조 0건이나 현재 0행만으로 삭제하지 않는다.
4. **TBL-KP-V04**: 유지/호환용 유지/통합 후보/미연결 기반으로 분류하고, 삭제 후보마다 선행 데이터 이관·호출 교체·권한·복구 조건을 적는다.
5. **TBL-KP-V05**: 격리 DB에서 로그인→가구→재고 확인→추천→조리→섭취 저장·삭제→재계산·복구의 의미 보존을 검증한 뒤 변경안을 검토한다.

## TBL-KP-07 · 사람이 결정해야 할 것

상위: TBL-KP-R01~07·V01~05. 이 문서 작성으로 담당이나 변경 정책이 확정되지는 않는다.

| 결정 ID | 우선순위 | 결정 사항 |
|---|---|---|
| TBL-KP-D01 | [먼저 결정] | 이번 정리의 1차 범위를 구조 이해·현황 문서화로 둘지, 실제 migration 설계까지 포함할지. 현재는 조사 문서만 작성했다. |
| TBL-KP-D02 | [먼저 결정] | public 원천/적재 영역과 private 참조 구조의 정리 경계 및 담당자 협의 범위. 다른 담당 폴더나 원천 스키마는 이번에 수정하지 않았다. |
| TBL-KP-D03 | 다음 단계 | 실제 통합 후보를 정한 뒤 과거 데이터 보존·호환 뷰 유지 기간·배포/복구 조건. 수치와 일정을 임의로 정하지 않는다. |

## TBL-KP-08 · migration에서 추출한 물리 테이블 목록

상위: TBL-KP-03~04. 001~019를 모두 적용했을 때의 CREATE/DROP 문 정적 집계는 **일반 테이블 77개와 ingredient_nutrition 호환 뷰 1개**다. 운영 실측 총수가 아니다. public 객체, SQL 밖에서 생성한 객체, rollback SQL은 집계하지 않았다. 번호는 이 조사 목록의 식별자이며 기존 TBL-001~039와 별개다. 아래 분류는 최초 생성 migration이며 최신 컬럼 정의를 의미하지 않는다.

| 목록 ID | 테이블 | 최초 생성 migration |
|---|---|---|
| TBL-KP-I001 | `households` | 001_step1_postgresql.sql |
| TBL-KP-I002 | `members` | 001_step1_postgresql.sql |
| TBL-KP-I003 | `local_accounts` | 001_step1_postgresql.sql |
| TBL-KP-I004 | `account_households` | 001_step1_postgresql.sql |
| TBL-KP-I005 | `auth_sessions` | 001_step1_postgresql.sql |
| TBL-KP-I006 | `ingredients` | 001_step1_postgresql.sql |
| TBL-KP-I007 | `ingredient_aliases` | 001_step1_postgresql.sql |
| TBL-KP-I008 | `unit_conversions` | 001_step1_postgresql.sql |
| TBL-KP-I009 | `inventory_items` | 001_step1_postgresql.sql |
| TBL-KP-I010 | `inventory_events` | 001_step1_postgresql.sql |
| TBL-KP-I011 | `inventory_sync_state` | 001_step1_postgresql.sql |
| TBL-KP-I012 | `inventory_event_changes` | 001_step1_postgresql.sql |
| TBL-KP-I013 | `meal_sessions` | 001_step1_postgresql.sql |
| TBL-KP-I014 | `meal_session_participants` | 001_step1_postgresql.sql |
| TBL-KP-I015 | `active_data_releases` | 001_step1_postgresql.sql |
| TBL-KP-I016 | `meal_data_context` | 001_step1_postgresql.sql |
| TBL-KP-I017 | `schema_migrations` | 001_step1_postgresql.sql |
| TBL-KP-I018 | `local_account_sessions` | 002_family_profiles.sql |
| TBL-KP-I019 | `member_preferences` | 002_family_profiles.sql |
| TBL-KP-I020 | `member_allergies` | 002_family_profiles.sql |
| TBL-KP-I021 | `member_health_constraints` | 002_family_profiles.sql |
| TBL-KP-I022 | `member_nutrition_targets` | 002_family_profiles.sql |
| TBL-KP-I023 | `recipes` | 003_recommendation_read.sql |
| TBL-KP-I024 | `recipe_ingredients` | 003_recommendation_read.sql |
| TBL-KP-I025 | `catalog_data_sources` | 003_recommendation_read.sql |
| TBL-KP-I026 | `data_releases` | 003_recommendation_read.sql |
| TBL-KP-I027 | `source_records` | 003_recommendation_read.sql |
| TBL-KP-I028 | `catalog_foods` | 003_recommendation_read.sql |
| TBL-KP-I029 | `catalog_food_nutrients` | 003_recommendation_read.sql |
| TBL-KP-I030 | `catalog_recipes` | 003_recommendation_read.sql |
| TBL-KP-I031 | `catalog_recipe_steps` | 003_recommendation_read.sql |
| TBL-KP-I032 | `catalog_recipe_nutrients` | 003_recommendation_read.sql |
| TBL-KP-I033 | `catalog_ingredient_links` | 003_recommendation_read.sql |
| TBL-KP-I034 | `catalog_recipe_links` | 003_recommendation_read.sql |
| TBL-KP-I035 | `ingredient_allergen_tags` | 004_recommendation_dependencies.sql |
| TBL-KP-I036 | `allergen_aliases` | 004_recommendation_dependencies.sql |
| TBL-KP-I037 | `ingredient_storage_guidelines` | 004_recommendation_dependencies.sql |
| TBL-KP-I038 | `meal_records` | 004_recommendation_dependencies.sql |
| TBL-KP-I039 | `meal_record_items` | 004_recommendation_dependencies.sql |
| TBL-KP-I040 | `nutrition_intakes` | 004_recommendation_dependencies.sql |
| TBL-KP-I041 | `recommendation_requests` | 004_recommendation_dependencies.sql |
| TBL-KP-I042 | `recommendation_candidates` | 004_recommendation_dependencies.sql |
| TBL-KP-I043 | `metadata` | 004_recommendation_dependencies.sql |
| TBL-KP-I044 | `recommendation_feedback` | 004_recommendation_dependencies.sql |
| TBL-KP-I045 | `preference_evidence` | 004_recommendation_dependencies.sql |
| TBL-KP-I046 | `inferred_preferences` | 004_recommendation_dependencies.sql |
| TBL-KP-I047 | `household_behavior_summary` | 004_recommendation_dependencies.sql |
| TBL-KP-I048 | `data_sources` | 004_recommendation_dependencies.sql |
| TBL-KP-I049 | `dataset_releases` | 004_recommendation_dependencies.sql |
| TBL-KP-I050 | `official_food_items` | 004_recommendation_dependencies.sql |
| TBL-KP-I051 | `official_nutrient_values` | 004_recommendation_dependencies.sql |
| TBL-KP-I052 | `ingredient_official_food_mappings` | 004_recommendation_dependencies.sql |
| TBL-KP-I053 | `allergen_reference_versions` | 004_recommendation_dependencies.sql |
| TBL-KP-I054 | `allergen_reference_items` | 004_recommendation_dependencies.sql |
| TBL-KP-I055 | `data_release_pointers` | 004_recommendation_dependencies.sql |
| TBL-KP-I056 | `cooking_sessions` | 005_cooking_sessions.sql |
| TBL-KP-I057 | `cooking_inventory_event_links` | 006_cooking_completion.sql |
| TBL-KP-I058 | `public_catalog_ingredient_links` | 009_public_catalog_links.sql |
| TBL-KP-I059 | `meal_feedback` | 010_meal_feedback.sql |
| TBL-KP-I060 | `meal_account_feedback` | 012_meal_account_feedback.sql |
| TBL-KP-I061 | `consent_records` | 015_mvp_data_foundation.sql |
| TBL-KP-I062 | `evaluation_runs` | 015_mvp_data_foundation.sql |
| TBL-KP-I063 | `event_log` | 015_mvp_data_foundation.sql |
| TBL-KP-I064 | `ai_call_log` | 015_mvp_data_foundation.sql |
| TBL-KP-I065 | `meal_drafts` | 015_mvp_data_foundation.sql |
| TBL-KP-I066 | `meal_draft_items` | 015_mvp_data_foundation.sql |
| TBL-KP-I067 | `meal_save_requests` | 015_mvp_data_foundation.sql |
| TBL-KP-I068 | `meal_save_results` | 015_mvp_data_foundation.sql |
| TBL-KP-I069 | `nutrition_intake_status` | 015_mvp_data_foundation.sql |
| TBL-KP-I070 | `nutrition_recalc_jobs` | 015_mvp_data_foundation.sql |
| TBL-KP-I071 | `member_meal_skips` | 015_mvp_data_foundation.sql |
| TBL-KP-I072 | `meal_reminder_settings` | 015_mvp_data_foundation.sql |
| TBL-KP-I073 | `meal_reminders` | 015_mvp_data_foundation.sql |
| TBL-KP-I074 | `meal_reminder_deliveries` | 015_mvp_data_foundation.sql |
| TBL-KP-I075 | `inventory_restore_offers` | 015_mvp_data_foundation.sql |
| TBL-KP-I076 | `inventory_restore_items` | 015_mvp_data_foundation.sql |
| TBL-KP-I077 | `cooking_ingredient_changes` | 016_db_requirements.sql |
