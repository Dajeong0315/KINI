# TBL-READ-01 · 일반 조회컬럼과 목록 뷰

상위: [기능 요구사항](../../dajeong/04_기능_비기능요구사항.md)의 FR-001~014·018~025·027~046·066~105 및 사용자 요청 “일반 컬럼 처리랑 뷰도 만들어둬”. 테이블 수를 늘리지 않고 읽기 편한 컬럼과 뷰를 추가한다. 기존 JSON을 제거하거나 PK/FK를 바꾸는 작업은 포함하지 않는다.

**TBL-READ-02 · 컬럼** — 상위 TBL-READ-01. [실행 SQL](../../../db/private_v2/readable_columns_and_views.sql)은 members에 키·몸무게·활동량·기준 성별과 7종 영양 목표/출처, inventory_items에 중량·확인 상태·출처, cooking_sessions에 레시피 ID·출처·버전을 추가한다. 모두 NUMERIC/TEXT 타입의 STORED GENERATED 조회컬럼이다. 원본 JSON을 변경하면 자동 갱신되므로 중복 값이 어긋나지 않는다. 직접 쓰는 일반 입력 컬럼으로 전환한 것은 아니며 원본 입력 경로는 유지한다. 나이는 기존 일반 컬럼을 그대로 사용한다. 8개 핵심 테이블에는 안정적인 짧은 display_no 번호를 추가하고 UUID/관계 키를 보존한다.

**TBL-READ-03 · 읽는 창** — 상위 TBL-READ-01~02. member_profiles_view는 프로필·알레르기·선호/기피·영양 목표를, recommendation_candidates_view는 추천 후보별 메뉴·이유·선택을, cooking_ingredients_view는 재료별 사용량·단위를, meal_nutrition_view는 메뉴별 섭취량·6종 영양·대기 이유를 보여준다. 한국어 컬럼명·자료구분·짧은 번호·가족 이름을 표시하고 JSON/UUID 타입 컬럼을 출력하지 않는다. 원본이 수정되면 조회 결과도 바로 바뀌며 사본은 저장하지 않는다. 미확인 영양은 NULL, 확인한 0은 0으로 유지한다.

**TBL-READ-04 · 보존과 권한** — 상위 TBL-READ-01~03. 실제 변경 전후 기존 9개 테이블의 행 수와 새 컬럼을 제외한 행 지문을 같은 트랜잭션에서 대조한다. 원본 JSON·사용자 값·타임스탬프·가짜 표시·기존 냉장고 표/뷰를 바꾸지 않는다. 기존 테이블의 RLS와 앱 접근 제한을 유지하고 새 뷰는 security_invoker/security_barrier로 생성한다. 익명·일반 로그인·service_role·kini_app에 새 접근 권한을 주지 않는다. 관리자 Table Editor에서 조회한다.

**KPI-READ-01 · 격리 검증** — 상위 TBL-READ-02~04. PostgreSQL 16의 tests/test_private_readable_views_postgres.py 5개 통과. 자동 반영·숫자/출처·표시 번호 안정성·뷰 펼침·가짜 표시·미확인 NULL과 확인한 0·잘못된 수치 거부·기존 냉장고 표/뷰 유지·권한/행 수준 정책을 확인했다. 기존 8개 전환과 시드 시험에서 만든 가상 자료에 별도 소유 냉장고 표/기존 뷰를 더해 현재 구성과의 공존도 시험했다.

**KPI-READ-02 · 실제 적용** — 상위 TBL-READ-02~04·KPI-READ-01. 2026-12-02 KST, 실제 Supabase 관리자 SQL Editor에서 전체 ROLLBACK 사전 실행 후 같은 SQL을 COMMIT으로 적용했다. 전후 9개 테이블의 기존 행 수/지문 검사가 일치했다. [확인 SQL](../../../db/private_v2/verify_readable_views.sql) 별도 READ ONLY 조회에서 저장 테이블 9개 유지, 새 뷰 4개, 뷰의 JSON/UUID 타입 컬럼 0개, invoker 설정 4개를 확인했다. 가족 뷰 6행, 추천/조리재료/식사영양 뷰 각 1행을 조회했다. 기존 냉장고 관련 표/뷰·원본 아카이브·접근 권한을 변경하지 않았다. Git 커밋·push는 하지 않았다.

**TBL-READ-05 · 사람이 결정할 것** — 상위 TBL-READ-01~04. 일반 조회컬럼과 뷰 추가는 사용자 요청으로 확정됐다. 원본 JSON을 완전히 제거하고 해당 컬럼을 직접 수정 가능한 입력 컬럼으로 바꾸려면 기존 API/검증/쓰기 경로의 전환 범위를 별도로 정해야 한다. 이번 변경으로 앱을 재시작하거나 DB 권한을 개방하지 않는다. 커밋·push는 별도 사용자 확인 전 수행하지 않는다.
