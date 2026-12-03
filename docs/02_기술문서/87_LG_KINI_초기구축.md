# LG_KINI 초기 DB 적용 기록

2026-12-03 · Supabase 프로젝트 `LG_KINI` · `rgmtyjsmojsfqzdzawvu`
Supabase에 기록된 마이그레이션 `20261203060210 kini_greenfield`

이 문서의 수치는 초기 적용 시점 기준이다. 후속 보완 결과는 [DB 인수인계](86_LG_KINI_DB_인수인계.md)와 [NULL 전수 점검](88_LG_KINI_NULL_점검_2026-12-03.md)에 있다.

## 적용 구조

| 업무 스키마 | 테이블 | 컬럼 | 저장 범위 |
| --- | ---: | ---: | --- |
| `kini_private` | 9 | 101 | 계정, 가족 구성원, 냉장고, 재고, 재고 이벤트, 추천, 조리, 식사, 운영 로그 |
| `public` | 5 | 53 | 식자재, 레시피, 음식 영양, 레시피별 재료, 식자재 환산 |
| `sources` | 5 | 27 | 출처 등록, 릴리스, 원천 레코드, 활성 릴리스, 근거 |

일반 보관 유형은 `public.ingredients.storage_type`에 둔다. 실제 위치는 `kini_private.fridges.zones`와 `inventory_items.fridge_id`·`storage_location`에 둔다. 음식 영양은 릴리스와 식품코드로 식별한다. 레시피와 음식 영양은 원천 레코드를 각각 참조한다.

19개 기본 테이블 모두 RLS를 켰다. `anon`과 `authenticated`의 직접 조회 권한은 0건이다. 팀의 Supabase 대시보드 권한과 앱의 DB 권한은 각각 관리한다.

## 적재 결과

| 테이블 | 행 수 | 실제 데이터 출처 |
| --- | ---: | --- |
| `public.ingredients` | 513 | 기존 KINI `ingredients.items` 사본 |
| `public.recipes` | 1,152 | 기존 KINI가 수집해 정제한 식약처 `COOKRCP01` |
| `public.foods` | 19,769 | 공공데이터포털 음식 영양 CSV 19,669행 및 기존 식약처 API 검증본 100행 |
| `public.recipe_ingredients` | 13,040 | 레시피 1,152건의 재료 원문을 레시피 ID·행 번호 기준으로 펼침 |
| `public.ingredient_conversions` | 15 | 식자재 원본 JSON의 단위별 환산 규칙과 추정 표시 |
| `sources.source_records` | 21,438 | 식자재 513건, 레시피 원천 1,156건, 기존 영양 검증본 100건, CSV 19,669건 |

### 출처와 파일

- 레시피 API는 식품안전나라 식약처 `COOKRCP01`이다. 기존 KINI의 `2026-11-26_full_1156` 릴리스에서 가져왔다. 원천 레코드 1,156건과 공통 레시피 1,152건을 각각 보관했다. [레시피 API 문서](https://www.foodsafetykorea.go.kr/api/newDatasetDetail.do?svc_no=COOKRCP01)
- 음식 영양 API는 공공데이터포털 식약처 `FoodNtrCpntDbInfo03/getFoodNtrCpntDbInq03`이다. 기존 KINI의 검증 릴리스 `2026-11-26_initial_100_of_347324` 100건을 별도로 보관했다. [음식 영양 API 문서](https://www.data.go.kr/data/15127578/openapi.do)
- 직접 받은 파일은 `전국통합식품영양성분정보_음식_표준데이터.csv`다. 데이터셋 ID는 `15100070`, 데이터 기준일은 2026-11-25, 문자 인코딩은 CP949다. SHA-256은 `283ef35a35ea9a6c8bf30756ad1f68323b7cf745eb9bd6440f97dc0c54dc9e23`이다. 기준량 100g과 100mL를 보존했고, 식이섬유 값이 있는 4,460행을 확인했다. 빈 값은 SQL NULL로 저장했다. [공공데이터포털 파일 출처](https://www.data.go.kr/data/15100070/standard.do)

외부 API 데이터는 기존 KINI 수집본을 사용했다. 새 프로젝트의 스키마 적용과 데이터 적재에는 Supabase MCP의 데이터베이스 마이그레이션 및 SQL 도구를 사용했다. 앱 운영 연결과 가족·재고·식사 데이터 이전은 별도 작업이다.

## 검증과 팀 접근

- 실측 대상은 새 `LG_KINI` 프로젝트다. 공개 카탈로그의 행 수와 CSV 원천 행 수가 일치했다.
- 재료 4,481줄은 식자재 FK를 비워 두고 기존 원문을 보존했다. 180분 이상 조리 시간 44건은 추정 시간 컬럼에 있다.
- 격리 PostgreSQL 17에서 백엔드 역할의 재고 차감, 같은 요청 재전송에 대한 중복 차감 방지, 요청 ID를 유지하고 본문을 바꾼 경우의 거부를 확인했다.
- 조직 팀 화면에서 요청한 네 명이 모두 Developer로 등록돼 있었다. 권한은 조직 범위다.
