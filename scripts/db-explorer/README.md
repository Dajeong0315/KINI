# LG_KINI 전체 스키마 조회 화면

현재 대상은 LG_KINI `rgmtyjsmojsfqzdzawvu` 하나다. 사용자의 후속 지시로 accounts 단독 제안 편집기를 제거하고, 실제 스키마·컬럼·행만 탐색하는 읽기 전용 화면으로 전환했다. PostgreSQL 내부 카탈로그 `pg_*`와 `information_schema`를 제외한 모든 12개 스키마, 73개 테이블·뷰, 757개 컬럼, 79,721행(뷰 포함)을 수집했다. 이 수치는 2026-12-09의 스냅샷이다.

## 로컬 실행

저장소 루트에서 `python scripts/db-explorer/server.py --port 8880`을 실행하고 `http://127.0.0.1:8880/`을 연다. Python 표준 라이브러리만 필요하다. 서버는 loopback에만 바인딩하며 Supabase·SSH·외부 API에 접속하지 않는다. 화면은 SQLite를 `mode=ro`·`query_only=ON`으로 열고 GET만 지원한다. POST·PUT·PATCH·DELETE는 405로 거절한다. 검색·페이지 이동·JSON/이미지 상세보기만 제공한다. 편집·제안·동의·로그아웃·스케줄러 기능은 없다.

생성된 DB와 바이너리는 Git 제외 `output/db-explorer/snapshot.sqlite3`, `binary/`에 있다. 이 두 경로를 임의로 이동하지 않는다. 브라우저에서 데이터는 페이지 단위로 읽고 큰 JSON은 선택했을 때 펼치며, 이미지 바이트는 선택 시 로컬 파일에서만 미리보기한다. 이미지 URL을 통해 외부 사이트를 요청하지 않는다.

## accounts 로컬 변경본

사용자의 추가 지시로 `python scripts/db-explorer/apply_accounts_local.py`를 실행해 수집 원본을 유지한 파생 파일 `output/db-explorer/snapshot.accounts-local.sqlite3`를 생성했다. 이 파일이 있으면 조회기의 기본값은 로컬 변경본이다. 상단 버튼이나 `?source=original`로 원본을 볼 수 있다. `?table=kini_private.accounts`로 accounts를 바로 연다. 서버는 두 파일 모두 읽기 전용으로 열며, 어느 화면에서도 값을 편집하지 않는다. 기존 변경본을 재생성하려면 기존 변경을 버린다는 의미의 명시적 `--rebuild`가 필요하다.

로컬 논리 스키마에서 accounts.id를 text의 H000001/H000002로 바꾸고 모든 kini_private.account_id 컬럼의 자료형과 정확히 일치하는 구조화 가구 ID 값을 함께 바꿨다. accounts.consents는 제거하고 members.consents JSONB 기본 []를 추가했다. 실제 의사 확인 전 개인 동의를 생성하지 않았다. legacy_household_id와 빈 inventory_storage_classes를 제거하고 공통 food_preferences·health_goals·meal_reminders를 추가했다. auth_version·로그인명·가구명·활성·비밀번호 보호 표식·생성일은 유지했다. 변경 사실에 맞춰 accounts/members의 로컬 updated_at만 갱신했다.

H 코드 형식·공통 알림 enabled=true·공통 선호/목표 JSON 이름과 건강 전략 선택지는 검토용 구현값이다. 선호 배열은 []·목표는 null이며 선택한 것으로 조작하지 않았다. 두 가구의 기존 재고 분류 지정과 개인 알림은 전부 비어 있어 충돌 없이 반영했고, 값이 있으면 스크립트는 자동 합치지 않고 중단한다. members.reminder_settings는 현재 {}를 유지하며 최종 제거는 해당 테이블 검토로 남긴다. 과거 원문 텍스트·해시·요청 키는 새 값으로 재작성하지 않았다.

이것은 탐색기에 저장된 논리 테이블 정의·행 데이터의 변경이다. PostgreSQL 운영 마이그레이션·API UUID/인증 토큰 계약·실제 공통 설정 추천 적용·알림 스케줄러·기기별 로그아웃은 구현하지 않았다. 재고 분류의 최종 저장 구조도 이번에 확정하지 않았다. 변경 보고서 `accounts-local-changes.json`에는 ID 대응·기본 구조·선택지·수정 범위·보류 사항이 들어 있다. `python scripts/db-explorer/test_accounts_local.py`는 원본 해시·행 수·개인 동의 미생성·식별자 연결과 원본/변경본 화면 전환을 검증한다.

## 로컬 식재료·영양 보완

2026-12-09 사용자 지시로 기존 accounts 변경본에 영양 보완을 추가했다. 원본 `snapshot.sqlite3`는 수정하지 않고 변경 직전 사본도 `snapshot.before-nutrition-*.sqlite3`로 보존한다. 로컬 변경본에 형태/제품별42개 식품 참조와 출처·근거,15개 재료 연결 및 물/된장 제품 선택지를 추가한다. 영양이 비어 있던 일반재료13개의 수치는 명시한 형태를 참고한 값이며 실제 보유품 확인값으로 간주하지 않는다. 제품의 원래 전성분·시설경고·알레르기 판정은 이 값으로 완화하지 않는다.

식이섬유 미확인8개(이전7개와 기존 Clearspring 참조1개)는 유사 식품/제품의 보완값을 사용하되 원래null·방법·출처·한계는 source_records/evidence에 보존한다. 후속 사용자 요청으로 당류 결측3개(재래종 부추/참나무재배 생표고/말린표고)도 각각 호부추2.86g/배지재배 생표고0.43g/말린표고3.37g을100g 기준 대리값으로 보완했다. 실제 제품/품종의 분석값으로 승격하지 않는다. 새42개 참조의7영양항목은 모두 숫자이며 원문자료의null은 보존한다.

DB 원자료 탐색이라는 화면 목적에 맞춰 표/JSON 상세는 숫자만 표시한다. 이전 숫자접두어는 후속 요청으로 제거했고, 관리정보도 nutrition에서 sources.evidence의 nutrition_metadata 및 ingredient_reference_bindings로 옮겼다. 기존13개 보완재료의 nutrition에는 기준량/단위/형태·7영양만,42개 보완식품의 nutrition에는 dietary_fiber_g만 남는다. 숫자는 바꾸지 않았으며 보완방법/상태/출처/원래미확인값은 sources에 보존한다. 고정 문구 배너는 추가하지 않는다. 새 출처는 internal, 릴리스는staging이며 활성 릴리스는 변경하지 않는다. 기존 개인·가구·식사·조리·재고 행은 그대로다. 이는 일반 사용자용 조리·영양 화면에서 불확실성을 숨기는 정책으로 확대하지 않는다.

실행·검증 증거는 `output/db-explorer/nutrition-local-changes.json`에 기록한다. 이 스냅샷 반영은 운영 PostgreSQL 마이그레이션이나 KINI 조리·식사 저장 동작의 검증이 아니다. 현재 변경본은 기존 영양 보완도 포함하므로 accounts 스크립트의 `--rebuild`는 이 변경을 버린다. 복원이 필요하면 서버 사용을 멈추고 명시적으로 선택한 백업을 복사해야 한다.

## 수집·재생성

- `metadata.json`: LG_KINI 대시보드의 기존 postgres 조회 신원으로 BEGIN TRANSACTION READ ONLY / SELECT / ROLLBACK을 실행해 전체 스키마·테이블·컬럼·기본값·주석·제약을 JSON으로 수집했다. 스키마·권한·데이터는 수정하지 않았다. 대시보드 SQL 편집기는 조회문을 개인 snippet으로 자동 저장할 수 있으나 쿼리는 DB 쓰기 문장이 아니다.
- 보조 스키마 CSV: public/sources를 제외한 63개 테이블·뷰는 테이블별 전체 행 JSON을 한 결과 행으로 묶어 CSV로 내려받았다. SQL 결과 1,000행 제한을 데이터 샘플링으로 오인하지 않도록 했다. 민감 컬럼은 SELECT 단계에서 `[보호값 생략]` 문자열로 대체했다. 비밀번호·토큰·비밀값·인증 관련 값과 SQL 텍스트·예약 명령 값은 로컬로 가져오지 않았다.
- `python scripts/db-explorer/collect_catalog.py`: 서버의 기존 보호 환경에서 연결한 kini_app 신원으로 public/sources를 REPEATABLE READ·READ ONLY·verify-full TLS·종료 rollback으로 스트리밍 수집한다. 원격 자격정보는 로컬에 복사하지 않는다. binary bytea도 전부 포함한 gzip NDJSON을 만든다. 이 역할의 RLS 때문에 sources가 일부일 수 있으므로 이것만으로 전수 수집을 선언하지 않는다.
- 전체 건수 CSV: 대시보드 postgres 신원으로 public/sources 각 테이블의 실제 count를 읽는다.
- 보완 CSV: sources.registry/releases는 전체, evidence/source_records는 앱 역할에서 보이지 않던 release의 행을 같은 LG_KINI 대시보드에서 읽기 전용으로 내려받아 보완했다. 중복 없이 합친 뒤 전체 건수와 일치하는지 검사했다.
- `python scripts/db-explorer/import_snapshot.py --aux-csv <보조.csv> --counts-csv <전체건수.csv> --supplement-csv <보완.csv>`: 로컬에서만 SQLite를 생성한다. metadata.json·catalog.ndjson.gz도 필요하다. 프로젝트·read_only 표식·테이블 수집 완료·행 수를 검사하고 실패 시 최종 DB를 교체하지 않는다. 이미지 bytea는 SHA-256 이름의 로컬 파일로 분리하고 JSON 안에 경로 참조를 둔다.

재수집은 대상 프로젝트를 먼저 확인해야 하며, 메타데이터와 보완 CSV도 현재 스냅샷 기준으로 다시 만들어야 한다. 기존 CSV를 새로운 덤프와 무조건 혼합하지 않는다. 수집은 여러 읽기 트랜잭션으로 이루어져 테이블 간 완전한 동일 시점 백업은 아니다. 실행 가능한 PostgreSQL 복제·재해복구 백업이 아닌 조회용 로컬 사본이다. Storage 외부 객체 본문은 DB 테이블 행이 아니므로 이 수집 범위에 포함하지 않는다.

## 검증

`node --check scripts/db-explorer/app.js`, `python -m py_compile scripts/db-explorer/server.py scripts/db-explorer/collect_catalog.py scripts/db-explorer/import_snapshot.py`, 서버 실행 후 `python scripts/db-explorer/test_explorer.py`로 확인한다. 테스트에는 Python Playwright와 Chrome이 필요하다. 73개 테이블 API의 실제 저장 건수·컬럼 수·페이지 길이, 수정 메서드 거절, 경로/조회값 검증, 전체 12스키마 화면, 컬럼 보기·JSON 상세·검색·페이지 이동·빈 스키마·악성 문자열·모바일 너비를 검증한다. 로컬 DB 해시가 전후 같은지, 브라우저 오류·외부 네트워크 요청이 없는지도 확인한다.

성공 확인: `manifest.json`과 화면의 수집 수치가 일치하고 모든 relation이 완료 상태여야 한다. 실패 대응: 대상·TLS·권한·건수 불일치면 수집/생성을 멈추고 기존 최종 SQLite를 유지한다. 외부 권한을 수정하거나 다른 Supabase 프로젝트로 우회하지 않는다.

생성된 데이터는 개인 프로필·식사·대화 등을 포함하므로 Git·공개 배포에 넣지 않는다. 팀원에게 자동 전송하지 않는다. 운영 기준 문서는 [64번](../../docs/03_실행가이드/64_로컬_실행_및_문제해결.md), 검증·범위 기록은 [당일 팀 기록](../../docs/team-logs/2026-12-09/전다정.md#log-db-explorer-01--전체-스키마-조회로-범위-정정)을 따른다.

## members local ID follow-up

`apply_member_ids_local.py` updates the existing local logical snapshot once and backs it up. Member IDs use M000001-style text. Related member_id/speaker_member_id definitions and exact structured values/keys are remapped. Embedded historical text/hashes and profile values are preserved. Report: output/db-explorer/members-local-changes.json. No production PostgreSQL or API changes.

## Household meals latest revision

Current local accounts.settings contains household_meals only. Removed empty members.reminder_settings (12 member columns). Earlier common preferences/goals notes above are historical and superseded. Notification grace is 60 minutes; enabled denotes an expected meal, not a global notification switch. Policy: output/db-explorer/household-meals-notification-policy.md. Original snapshot and timestamped backups remain intact. No notification engine or Supabase changes.

## Current codebooks and member structure

Canonical choices: app/config/codebooks/accounts.json and members.json; see their README for defaults, selection rules and migration boundaries. Latest local members has 15 columns, structured health conditions, one diet_goal, and taste preferences. Unknown health confirmation stays unknown; unsupported goals stay null with original inputs archived. Column tab reads the same codebooks via the read-only server. Run python scripts/db-explorer/test_members_codebook_local.py (also test_accounts_local.py for accounts preservation). Earlier 12/13-column notes and old shared-settings examples above are historical.


## 2026-12-14 최종 운영 조회본

상위 KPI-CUTOVER-FINAL-1214. 현재 Desktop main의 포트 8880 기본 사본은 운영 서비스의 26개 관계만 담은 `output/db-explorer/snapshot.accounts-local.sqlite3`다. 계정 비밀번호는 마스킹했으며, 배포할 수 없는 조회용 사본으로 표시한다. 공개 카탈로그 14,255건·식사 310건·추천 98건, PK·FK, 조회 전용 동작과 원본 전환을 검사했다. `source_records`는 앱 조회 범위에 식품 FK 부모 146건을 보충한 것이고, `evidence`는 앱 조회 범위이므로 관리자 전체 원본이 아니다.

`?source=original`의 `snapshot.sqlite3`는 이전 불변 원본이며 현재 운영값으로 해석하지 않는다. 원래 원본의 SHA256은 `2c38257992a0cf25ea5a4b8ebe5ab7e9d8bbda9fb618121a6ebf08d4e29af155`, 최종 마스킹본은 `de9101ee35ad60141ce22cac9b6a1c712758e4a0874c77405355364415181af5`다. 이전 apply 스크립트를 이 조회본에 재실행하지 않는다. 실제 운영 전환 근거는 [109번](../../docs/03_실행가이드/109_로컬_DB_운영전환.md)을 따른다.


### 조회 응답 메타데이터 호환

상위 FIX-VIEWER-METADATA-1214. `/api/catalog`는 요약이 없는 최종 사본의 스키마·관계·컬럼·행 합계를 현재 관계 목록에서 계산하고, 빈 스키마 목록과 문자열 `notes`를 화면이 읽는 형식으로 반환한다. 기존 원본의 `summary`·스키마 목록·설명 배열은 보존한다. 응답만 변환하며 SQLite 파일을 다시 쓰지 않는다. 최종 사본의 배너는 '현재 운영 조회본 · 마스킹 · 출처 일부'이며 `local_revision`을 추가하지 않는다.

회귀 검증은 `python -m pytest -q tests/test_db_explorer_metadata_contract.py`로 실행한다. 합성 DB를 사용하는 HTTP 검사와 실제 Chrome 렌더러 검사를 포함하며, 운영 DB나 실제 조회 사본을 수정하지 않는다. 실제 조회기를 재시작한 뒤 요약·스키마·설명·테이블을 열어 확인한다. JSON API 성공만으로 화면 검수를 완료했다고 판정하지 않는다.
