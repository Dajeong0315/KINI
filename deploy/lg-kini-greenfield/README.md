# LG_KINI DB 배포 SQL

**TBL-LGK-DEPLOY-1215 · 상위 TBL-LGK-014, API-DEPLOY-GUIDE-001.** 대상: LG_KINI DB 담당자. 관리: DB 변경 PR 작성자. 구조 확인: 2026-12-15 저장소와 당시 운영 기록 기준이며, 폴더 정리 자체는 DB 적용이나 운영 재검증이 아니다.

## TBL-LGK-RECIPE-1000-1218 · 레시피 1000개 운영 적용

상위 TBL-LGK-DEPLOY-1215, TBL-LGK-014. 2026-12-18 실제 LG_KINI 데이터 변경. 작성 김재웅 작업 지원 Codex. 사용자 승인 배분은 메인반찬 400, 밥/죽/떡 180, 국/탕 140, 면/만두 120, 양식 100, 샐러드 60이다. 활성 10000recipe 릴리스는 `RL000010`(published, rights approved, cache_version 7)이며 총 1,000건이다.

### 읽기 전용 배포 검증

운영 DB의 현재 세 카탈로그 관계를 확인한다. 기존 레시피의 재료별 원문·수량·역할을 보존하므로 같은 식재료가 다른 재료 줄에 존재할 수 있다.

```sql
SELECT category, count(*) FROM public.recipes GROUP BY category ORDER BY count(*) DESC;
SELECT count(*) AS links, count(DISTINCT recipe_id) AS recipes,
       count(DISTINCT ingredient_id) AS ingredient_types
FROM public.recipe_ingredients;
SELECT count(*) AS orphan_links
FROM public.recipe_ingredients i LEFT JOIN public.recipes r ON r.id=i.recipe_id
WHERE r.id IS NULL;
```

2026-12-18 실제 결과는 레시피 1,000개, 연결 9,875건, 연결된 레시피 1,000개, 식재료 406종, 고아 연결 0건이다. 레시피 내부 JSON 재료 ID 쌍과 연결 테이블의 ID 쌍을 전수 비교하여 차이 0건을 확인했다.

### 백업 및 승인 후 복구

동일 DB의 비공개 스키마 `kini_recipe_archive_20261218`에 `recipes` 14,256건, `recipe_ingredients` 123,924건, `retained_recipes` 1,000개 ID 및 `manifest`를 저장했다. 백업 생성과 삭제는 각 트랜잭션에서 전수 원본 비교를 통과한 뒤 커밋했다. 관리자 검증에서 삭제분 13,256개와 연결 114,049건, 복원에 필요한 출처·식재료 FK 누락 0건, 출처 UNIQUE 충돌 0건을 확인했다. 비공개 스키마와 테이블의 앱/익명 역할 접근은 차단되어 있다.

복구가 승인되면 관리자는 `manifest`와 현재 테이블의 컬럼·PK·출처 및 식재료 FK를 다시 대조한다. `retained_recipes`에 없는 삭제분만 원본 ID와 명시적 전체 컬럼으로 `public.recipes`에 먼저 복원하고, 해당 `recipe_id`의 `recipe_ingredients` 행을 다음에 복원한다. 이후 새로 생성하거나 수정한 레시피와 기존 ID·출처·재료 줄 충돌이 있는 경우 자동 덮어쓰기를 중단하고 담당자 결정을 받는다. 트랜잭션에서 복원된 원본 행과 연결 관계를 비교하며, 실패 시 롤백한다. 복구를 실제 실행한 기록은 [확인 필요]다. 편집·수정이나 신규 적재가 없던 상태라면 복구 후 14,256개 및 123,924건이 되어야 한다.

**DEC-LGK-RECIPE-1000-1218 · 상위 TBL-LGK-RECIPE-1000-1218.** 추후 레시피 재적재 또는 복구 범위는 사용자가 결정한다. 작업 당시 진행 중인 후식 조리 세션 2건은 사용자의 별도 승인을 받아 해당 레시피를 제외했다. 상세 검증과 배포 상태는 [2026-12-18 작업 기록](../../docs/team-logs/2026-12-18/김재웅.md)을 따른다.

## 식사 기록의 최초 조리 출처 보존 후보

상위 TBL-LGK-008-ORIGIN. LG_KINI PostgreSQL의 업무 범위이며 통합 및 DB 담당은 전다정·김재웅이다. 2026-12-15 작성. [출처 보존 SQL](../../app/db/meal_cooking_origin.sql)은 준비된 후보이며 승인된 별도 트랜잭션에서 적용한다. 적용 전 격리 DB에서 가구별 권한 및 조리 확정·직접 입력·수정·삭제를 대조한다. 운영에서는 앱 전환 전에 적용하고, 식사 상세를 조회해 최초 ID와 현재 항목이 분리되는지 확인한다. 기존 기록을 일괄 업데이트하지 않고 처음 수정할 때 수정 전 항목의 출처를 보존한다. 앱 롤백 시 추가 컬럼과 출처를 유지한다. 트리거 설치에 실패하면 트랜잭션을 종료하고 원인을 확인한다.

| 위치 | 상태와 실행 조건 |
| --- | --- |
| 이 폴더의 날짜·버전명 SQL | 초기 구축·후속 마이그레이션의 보관본이다. 새 DB 또는 누락된 버전만 DB 담당자가 적용 이력·현재 스키마·선행 버전을 확인한 뒤 승인된 마이그레이션 역할로 실행한다. 현재 DB에 일괄 재실행하지 않는다. |
| [manual/](manual/) | 자동 실행 대상이 아닌 데이터 보완·전용 역할 준비·재계산 SQL이다. 파일별 전제 조건, 기존 적용 기록, 대상 데이터와 원복 계획을 확인한다. |
| [rollback/](rollback/) | 해당 변경의 보상 원복 자료다. 대상 변경이 실제 적용됐고 이후 수정과 참조를 검토했을 때만 사용한다. 배포 시 자동 실행하지 않는다. |
| [candidate/](candidate/) | 이전 검토안이다. 운영 DB에 파일 전체를 그대로 실행하지 않는다. 아래 적용 현황과 남은 결정을 먼저 확인한다. |
| [history/](history/) | 이미 실행된 시연 재고 초기화 SQL과 fixture다. 재실행 금지; [101번 기록](../../docs/03_실행가이드/101_시연_재고_초기화.md)을 따른다. |

## 파일별 위치와 실행 상태

이 표는 파일의 운영 재실행 허가가 아니다. 버전 SQL의 실제 이력과 수동 SQL의 후속 수정 여부는 실행 시점에 다시 확인한다.

| 파일 | 현재 취급 |
| --- | --- |
| [20261203060210_kini_greenfield.sql](20261203060210_kini_greenfield.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261203063927_kini_nutrition_fiber_jsonb.sql](20261203063927_kini_nutrition_fiber_jsonb.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261203080228_kini_recipe_time_details.sql](20261203080228_kini_recipe_time_details.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261203083039_kini_recipe_practical_time.sql](20261203083039_kini_recipe_practical_time.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261203120000_kini_app_access.sql](20261203120000_kini_app_access.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261204005957_kini_app_runtime_permissions.sql](20261204005957_kini_app_runtime_permissions.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261204080908_kini_ingredient_images.sql](20261204080908_kini_ingredient_images.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261204081120_kini_stock_ingredient_images.sql](20261204081120_kini_stock_ingredient_images.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261204120000_kini_external_meals.sql](20261204120000_kini_external_meals.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261204173000_kini_external_meal_nutrition.sql](20261204173000_kini_external_meal_nutrition.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261208010449_kini_ingredient_conversion_name.sql](20261208010449_kini_ingredient_conversion_name.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261210072407_kini_fridge_latest_photo.sql](20261210072407_kini_fridge_latest_photo.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261211130000_app_write_access.sql](20261211130000_app_write_access.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261211131000_restore_stock_out.sql](20261211131000_restore_stock_out.sql) | 버전 SQL · 적용 이력·선행 버전 확인 |
| [20261215090000_kini_recipe_cuisine.sql](20261215090000_kini_recipe_cuisine.sql) | 운영 스키마 확인 · 마이그레이션 이력은 권한상 미확인 |
| [manual/harden_voice_runtime_login.sql](manual/harden_voice_runtime_login.sql) | 수동 실행 · 전제 조건·백업 확인 |
| [manual/ingredient_grams_display.sql](manual/ingredient_grams_display.sql) | 수동 실행 · 전제 조건·백업 확인 |
| [manual/ingredient_reference_expansion.sql](manual/ingredient_reference_expansion.sql) | 수동 실행 · 전제 조건·백업 확인 |
| [manual/provision_voice_retention_worker.sql](manual/provision_voice_retention_worker.sql) | 수동 실행 · 전제 조건·백업 확인 |
| [manual/recipe_time_practical_v3_backfill.sql](manual/recipe_time_practical_v3_backfill.sql) | 수동 실행 · 전제 조건·백업 확인 |
| [rollback/20261210072407_kini_fridge_latest_photo_rollback.sql](rollback/20261210072407_kini_fridge_latest_photo_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/20261211130000_app_write_access_rollback.sql](rollback/20261211130000_app_write_access_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/20261211131000_restore_stock_out_rollback.sql](rollback/20261211131000_restore_stock_out_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/20261215090000_kini_recipe_cuisine_rollback.sql](rollback/20261215090000_kini_recipe_cuisine_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/ingredient_conversion_rollback.sql](rollback/ingredient_conversion_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/ingredient_grams_display_rollback.sql](rollback/ingredient_grams_display_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/ingredient_reference_expansion_rollback.sql](rollback/ingredient_reference_expansion_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/recipe_portion_weight_rollback.sql](rollback/recipe_portion_weight_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/recipe_servings_estimate_rollback.sql](rollback/recipe_servings_estimate_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/recipe_servings_original_review_rollback.sql](rollback/recipe_servings_original_review_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [rollback/recipe_time_practical_v3_rollback.sql](rollback/recipe_time_practical_v3_rollback.sql) | 보상 원복 · 대상 변경·후속 수정 확인 |
| [candidate/meal_completion_access.candidate.sql](candidate/meal_completion_access.candidate.sql) | 일부 적용·감사 정책 제외 · 전체 실행 금지 |
| [candidate/meal_reminder_access.candidate.sql](candidate/meal_reminder_access.candidate.sql) | 알림 정책 적용 확인 · 재실행 금지 |
| [history/reset_demo_inventory_20261207.sql](history/reset_demo_inventory_20261207.sql) | 과거 시연 · 재실행 금지 |
| [history/reset_demo_inventory_20261207.sql.fixture.json](history/reset_demo_inventory_20261207.sql.fixture.json) | 과거 시연 · 재실행 금지 |

**TBL-LGK-DEPLOY-CANDIDATE-1215 · 상위 TBL-LGK-DEPLOY-1215.** `candidate/meal_reminder_access.candidate.sql`의 `lg_kini_meal_reminders` 정책은 2026-12-15 운영 DB 읽기 전용 조회에서 확인됐고 알림 timer도 활성 상태였다. `candidate/meal_completion_access.candidate.sql`의 `meal_slot` 컬럼·UPDATE 권한·`external_meals_assign_slot` 정책도 확인됐다. 같은 파일의 `nutrition_completion_audit` 정책은 없으며 [12월 10일 제외 결정](../../docs/03_실행가이드/105_식사알림_보고서_연결_검수.md)에 따라 영양 보완 예약도 운영하지 않는다. 두 후보 파일은 기존 정책 생성문을 포함하므로 현재 DB에 통째로 실행하지 않는다. 새 환경에는 필요한 변경만 새 마이그레이션으로 분리해 검토한다.

**TBL-LGK-DEPLOY-MANUAL-1215 · 상위 TBL-LGK-DEPLOY-1215.** `manual/ingredient_grams_display.sql`과 `manual/ingredient_reference_expansion.sql`은 식재료 환산 보완, `manual/recipe_time_practical_v3_backfill.sql`은 현행 시간 모델의 명시적 재계산, `manual/provision_voice_retention_worker.sql`과 `manual/harden_voice_runtime_login.sql`은 대화 보관용 권한 준비다. 대화 보관 작업은 [운영 적용 기록](../../docs/03_실행가이드/110_대화보관_삭제_운영적용.md)을 먼저 대조한다. 같은 이름의 파일이 있다는 사실만으로 현재 DB에 재적용하지 않는다.

**TBL-LGK-014-REF-20261208 · 상위 TBL-LGK-014.** 2026-12-08 식자재 환산 참고 규칙 105건을 직접 SQL 트랜잭션으로 보완했다(DDL·마이그레이션 이력 변경 없음). [계획 생성기](../../scripts/catalog/build_ingredient_conversions.py)는 읽기 전용 카탈로그 스냅샷과 공식 USDA ZIP으로 적용 SQL을 생성하며 DB에 직접 연결하지 않는다. [배치 전용 보상 원복](rollback/ingredient_conversion_rollback.sql)은 자동 실행 대상이 아니다. 실제 적용·원복 시험과 미해결 범위는 [작업 기록](../../docs/team-logs/2026-12-08/김재웅.md)을 따른다.

**TBL-LGK-014-GRAM-DISPLAY · 상위 TBL-LGK-014.** 후속 [대표 환산·레시피 g 표시 SQL](manual/ingredient_grams_display.sql)과 [원복 SQL](rollback/ingredient_grams_display_rollback.sql)은 LG_KINI용 명시 실행 파일이다. 105건 보완 배치를 되돌릴 때는 먼저 후속 정리를 원복해야 이전 형태의 120행과 식자재 JSON을 복원할 수 있다. [적용·복구 검증](../../docs/team-logs/2026-12-08/김재웅.md#log-conversion-007--환산-중복과-레시피-g-표시)을 따른다.

**TBL-LGK-014-NAME-01 · 상위 TBL-LGK-014.** [식재료 이름 열 추가](20261208010449_kini_ingredient_conversion_name.sql)는 실제 LG_KINI 마이그레이션 `20261208010449`의 보관본이다. `public.ingredients.name`을 환산표 이름 열에 자동 동기화한다. 마이그레이션 적용 후 추가 적재와 기존 배치 원복은 명시한 열 목록을 사용하며 표시명은 DB에서 채운다.

**TBL-LGK-014-REF-02 · 상위 TBL-LGK-014.** [생성기](../../scripts/catalog/ingredient_reference_expansion.py)에 공식 USDA ZIP과 출력 SQL 경로를 줘 [확장 템플릿](manual/ingredient_reference_expansion.sql)의 실행본을 만든다. 이전에 단위 기준을 식자재별 한 행으로 정리한 LG_KINI 데이터를 대상으로 하고, 추가 이후 원복이 필요하면 [확장분 원복](rollback/ingredient_reference_expansion_rollback.sql)부터 검토한다. 적용 및 원복 시험 결과는 [작업 기록](../../docs/team-logs/2026-12-08/김재웅.md#log-conversion-009--공식-근거가-있는-환산-기준-추가)에 있다.

**TBL-VOICE-REF-02 · 추천 음성 대화 후속 설계(2026-12-04)** — 상위 USER-85, FR-166·FR-191. [96 설계·SQL·검증](../../docs/02_기술문서/96_추천_음성대화_DB_설계.md)은 3개 대화 테이블·가구 RLS·30일 보관을 정의한 미적용 참조다. 아래 적용 이력과 구분한다. 운영 적용자는 새 migration을 생성·검토하고 정리 작업을 준비한 뒤 별도 적용하며, 기존 앱 실행기나 installer가 자동 실행하지 않는다.

이 디렉터리는 새 Supabase 프로젝트 `LG_KINI`의 배포 SQL과 검토·원복 자료를 구분해 보관한다. 기존 팀 앱은 `scripts/database/run_migrations.py`에서 `app/db/migrations/*.sql`을 읽는다. 새 프로젝트용 파일은 그 경로와 Supabase CLI 기본 마이그레이션 경로 밖에 둔다.

| 적용 순서 | 파일 | 내용 |
| --- | --- | --- |
| 1 | [20261203060210_kini_greenfield.sql](20261203060210_kini_greenfield.sql) | 업무 스키마·카탈로그·가족과 재고·출처 관리, RLS와 역할 권한 |
| 2 | [20261203063927_kini_nutrition_fiber_jsonb.sql](20261203063927_kini_nutrition_fiber_jsonb.sql) | 식이섬유를 영양 JSON으로 이관하고 조건이 맞는 기존 음식 영양을 보완 |
| 3 | [20261203080228_kini_recipe_time_details.sql](20261203080228_kini_recipe_time_details.sql) | 총 시간 생성열·근거 3컬럼 추가 및 레시피 1,152건 예상시간 보완 |
| 5 | [20261215090000_kini_recipe_cuisine.sql](20261215090000_kini_recipe_cuisine.sql) | `public.recipes.cuisine` 독립 분류 컬럼·검증 제약·조회 인덱스와 보수적 기존값 보완 |

5번 SQL은 `kini_app` 런타임 역할로 실행하지 않는다. 2026-12-15 운영 `kini_app` 읽기 전용 조회에서 `public.recipes.cuisine` 컬럼, `recipes_cuisine_check` 제약, `recipes_release_cuisine_idx` 인덱스와 분류 데이터가 확인됐다. Supabase 마이그레이션 이력 스키마는 런타임 역할에 접근 권한이 없어 이력 등록 여부는 확인하지 못했다. 새 DB에 적용할 때는 `public.recipes` 소유자 또는 승인된 DB 마이그레이션 역할을 사용하고 `information_schema`, 제약, 인덱스와 분류별 건수를 읽기 전용으로 확인한다. 앱 역할에 DDL 권한을 부여하거나 승격하지 않는다.

최초 세 버전과 아래 4번 버전 모두 실제 `LG_KINI`의 Supabase 마이그레이션 이력에 등록돼 있다. 적용된 DB의 이력을 다시 확인하고 필요한 후속 변경만 새 버전으로 작성한다.

빈 PostgreSQL 17 검증 DB에서 Supabase 호환 역할 `anon`, `authenticated`, `service_role`을 만든 뒤 적용 순서대로 검증할 수 있다. 첫 SQL은 `public`의 테이블 권한과 RLS에 영향을 주므로 기존 객체가 없는 격리 환경을 사용한다. 두 번째 SQL의 영양 보완은 일치하는 원천 데이터가 적재되어 있을 때 작동한다. 데이터 출처, 현재 상태 및 앱 전환 조건은 [DB 인수인계](../../docs/02_기술문서/86_LG_KINI_DB_인수인계.md)에 있다.

## 조리시간 검증과 복원

[산정·검증 기록](../../docs/02_기술문서/49_식약처_조리시간.md)을 따른다. 이전 v2 스키마 전용 재계산·검증·원복 SQL은 현재 단일 칼럼 모델과 맞지 않아 배포 폴더에서 제거했다. 당시 실행 파일은 Git 이력에서 확인할 수 있다. 최초 두 SQL 후 3번을 적용했을 때 19테이블·184컬럼이었던 수치는 당시 검증 기록이다.

## 현재 시간 모델 (4번 후속 적용)

[20261203083039_kini_recipe_practical_time.sql](20261203083039_kini_recipe_practical_time.sql)을 적용해 레시피 시간은 estimated_cook_time_minutes 하나다. 이전 v2 보완 컬럼은 제거됐으며 v2 전용 재계산/검증 파일은 현재 DB에 실행하지 않는다. 현재용 파일은 [v3 재계산 계획](manual/recipe_time_practical_v3_backfill.sql)과 [v3 보상 원복 템플릿](rollback/recipe_time_practical_v3_rollback.sql)이다. 반드시 한 트랜잭션에서 실행하며 실제 적용 이력은 별도 앱 접근 작업의 마이그레이션과 함께 확인한다.

## 로컬 미리보기 접속 권한

[20261204120000_kini_external_meals.sql](20261204120000_kini_external_meals.sql)은 날짜 기준 외식 기록과 참여자 테이블을 생성하고 `kini_app`에 가구별 조회·등록 권한을 부여한다. LG_KINI의 Supabase 마이그레이션 이력에는 `20261204120000`으로 등록했다. [외식 기록 API](../../docs/02_기술문서/86_LG_KINI_DB_인수인계.md#api-lg-kini-02--앱-외식-기록)

**TBL-LGK-EXT-01 · 외식 섭취 영양**은 [외식 기록 API](../../docs/02_기술문서/86_LG_KINI_DB_인수인계.md#api-lg-kini-02--앱-외식-기록)의 후속 항목이다. [20261204173000_kini_external_meal_nutrition.sql](20261204173000_kini_external_meal_nutrition.sql)은 부모 기록에 선택한 음식 영양 기준을, 구성원 행에 먹은 양·입력 근거·환산 영양값을 보존할 수 있도록 두 선택 컬럼을 추가한다. 기존 행은 유지되며 같은 가구 범위의 SELECT·INSERT 정책을 사용한다. 2026-12-04 공유 LG_KINI의 SQL Editor에서 두 컬럼을 추가하고 정보 스키마로 확인했다.

[20261203120000_kini_app_access.sql](20261203120000_kini_app_access.sql)은 이미 생성된 `kini_app` 역할의 로그인 조회, 가구별 가족·재고 접근, 카탈로그와 기록 조회 권한을 정의한다. 새 LG_KINI에 등록한 이력 `20261203120000`을 확인한다. 실행 설정은 [로컬 미리보기 인수인계](../../docs/02_기술문서/86_LG_KINI_DB_인수인계.md#scr-lg-kini-01--로컬-미리보기-이원준-2026-12-03)에 있다.

## TBL-LGK-INGREDIENT-IMAGE-01 · 식재료 사진 URL

상위 근거는 [재고 사진 API](../../docs/02_기술문서/38_food-data-lookups.md)의 API-LGK-INGREDIENT-IMAGE-01이다. [사진 URL 마이그레이션](20261204080908_kini_ingredient_images.sql)은 `public.ingredients`에 비워 둘 수 있는 `image_url`을 추가한다. 사진은 앱의 `/static/images/ingredients/` 아래 WebP로 제공한다. 초도 등록은 사진의 실제 품목과 사용 조건을 확인하고 기존 식재료 이름을 정확히 대조한 51개 항목에만 적용했다.

2026-12-04 LG_KINI 적용 이력 `20261204080908`에서 초도 등록과 기존 `kini_app`의 조회 전용 권한을 확인했다. [보유 재고 사진 보완](20261204081120_kini_stock_ingredient_images.sql)으로 버섯·치즈에 사진을 추가했다. 최종 등록은 사진 50장·식재료 53개이며, 확인 시점에 보유 수량이 양수인 카탈로그 식재료 14종 모두 URL이 있었다.

운영 화면 배포 상태는 [확인 필요]다. DB가 이미 적용된 환경은 기존 SQL을 다시 실행할 필요가 없으며, 새 환경은 카탈로그를 적재한 뒤 두 마이그레이션을 순서대로 적용한다. 앱 릴리스에는 [사진 파일과 출처](../../app/static/images/ingredients/)를 함께 포함한다. 성공 확인은 보유 식재료 응답의 URL과 화면의 이미지 로드다. 사진이 없거나 오류가 나면 재고 이름만 표시하고 파일과 URL이 같은 릴리스에 있는지 확인한다.

## API-LG-KINI-02 · 운영 어댑터 최소 권한 (2026-12-04)

상위: API-LG-KINI-01, 50번 TBL-REC-01(PR #105). DB 담당 김재웅의 변경 범위는
[운영 권한 SQL](20261204005957_kini_app_runtime_permissions.sql)과 기존 `kini_app` 역할이다.
대상 `rgmtyjsmojsfqzdzawvu`에 `20261204005957 kini_app_runtime_permissions`로 적용했다.
CLI로 생성한 SQL의 파일명은 실제 서버가 기록한 버전으로 맞췄다. 기존 적용 SQL은 다시 실행하지 않는다.

설정·세션 버전, 추천·조리·식사, 입출고 확정의 누락 컬럼 권한과 가구 정책을 추가한다.
INSERT는 어댑터가 명시하는 컬럼만 허용한다. 기존 검증 트리거가 호출하는
`member_belongs(uuid,uuid)`·`valid_recipe_ref(jsonb)` 실행 권한도 필요하며 두 함수는 SECURITY INVOKER를 유지한다.
출처는 approved registry → published 활성 릴리스 → 원본 → 근거 순으로 조회를 제한한다.
로그인 SELECT 예외는 유지하고 UPDATE는 계정 범위만 허용한다. 가구 UPDATE에는 USING과 WITH CHECK를 모두 둔다.

검증 범위: 격리 PostgreSQL 17의 실제 트리거·DML·가구 격리·컬럼 거부·출처 상태 차단은 통과했다.
재현은 빈 일회용 `kini_permissions_test` DB에 초기 구축 SQL을 한 트랜잭션으로 적용하고,
미리보기 권한 SQL → 운영 권한 SQL → [합성 SQL 검사](../../tests/sql/lg_kini_runtime_permissions.sql)를
`psql -v ON_ERROR_STOP=1`로 실행한다. 테스트는 합성 행을 만든 뒤 전부 ROLLBACK하며 운영 DB에서는 실행하지 않는다.

실제 DB는 적용 이력·권한·정책·보안 advisor를 확인했다. 연결된 관리자 `postgres`가 `kini_app`으로
SET ROLE할 권한은 없어 실제 제한 역할 gate를 대신 통과했다고 보고하지 않는다.
당시 준비·실행·성공 확인·실패 대응은 [배포 운영 이력](../../docs/04_작업기록/112_배포_운영_이력.md#api-deploy-lg-002--권한-반영-후-읽기-전용-gate)을 따른다. 현재 배포 gate는 [배포 안내](../README.md#준비-조건)를 따른다.

## TBL-LGK-FRIDGE-PHOTO-01 · 냉장고 최근 내부 사진 (원격 보기, 2026-12-10)

[최근 사진 위치 마이그레이션](20261210072407_kini_fridge_latest_photo.sql)은 `kini_private.fridges`에 NULL 허용 `latest_photo` jsonb 열(`{bucket, path, capture_id, captured_at}`, CHECK로 네 키 필수)을 추가하고, Storage 비공개 버킷 `fridge-photos`(JPEG만, 5MB 이하)를 만든다. 기존 행은 바꾸지 않는다. Vision 모듈이 문 닫힘 분석 때마다 원본 사진을 `<fridge_id>/<capture_id>.jpg`로 올리고 이 열을 갱신하며, 이전 사진 파일은 지운다. 상세는 [Vision 모듈 참조 6장](../../docs/02_기술문서/90_Vision_모듈_참조.md#6-고내-재고-db-연동-lg_kini--kini_private-재고-원장).

2026-12-10 조민준이 LG_KINI에 Vision 연결(Session pooler)로 한 트랜잭션에 적용하고 마이그레이션 이력 `20261210072407 kini_fridge_latest_photo`로 등록했다. 정보 스키마로 열·CHECK·버킷(비공개)·이력을 확인했고, `kini_app`은 이 열을 SELECT만 할 수 있다(UPDATE 없음). 앱은 기존 가구 정책으로 열을 읽고, 버킷이 비공개이므로 서버가 Secret 키로 짧은 만료의 서명 URL을 만들어 화면에 준다. [원복 SQL](rollback/20261210072407_kini_fridge_latest_photo_rollback.sql)은 열만 지우며, 버킷과 사진은 Storage에서 먼저 비운 뒤 따로 지운다.
