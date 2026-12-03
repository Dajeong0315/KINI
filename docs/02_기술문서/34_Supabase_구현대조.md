# LG_KINI Supabase 구현 대조

2026-12-03 · 새 Supabase `LG_KINI` (`rgmtyjsmojsfqzdzawvu`) · 실제 적용 구조 기준

## SRC-LGK-001 근거와 범위

- 상위 요구사항: [기능·비기능 요구사항](../01_제출문서/04_기능_비기능요구사항.md). 아래 FR 연결은 데이터가 지원하는 요구사항이며 앱 구현 완료를 뜻하지 않는다.
- 구조 근거: [초기 구축 SQL](../../deploy/lg-kini-greenfield/20261203060210_kini_greenfield.sql), [식이섬유 JSON 이관 SQL](../../deploy/lg-kini-greenfield/20261203063927_kini_nutrition_fiber_jsonb.sql).
- 후속 구조 근거: [총 조리시간 보완 SQL](../../deploy/lg-kini-greenfield/20261203080228_kini_recipe_time_details.sql).
- 대조 근거: 2026-12-03 새 LG_KINI의 컬럼·제약·인덱스·함수·RLS·테이블 권한·마이그레이션 이력을 읽기 전용 조회했다.
- 초기 구축의 핵심 업무 범위는 `kini_private` 9개·101컬럼, `public` 5개·50컬럼, `sources` 5개·27컬럼으로 총 19개·178컬럼이다. 외래키는 복합키를 포함해 24개다.
- 이전 39테이블 설계와 기존 운영 DB의 015 마이그레이션 설명을 이 폴더에서 교체했다. 과거 내용은 Git 이력에 남는다. 운영 앱의 기존 DB·마이그레이션·연결 설정은 변경하지 않는다.


## IMP-LGK-001 적용 이력

| 버전 | 이름 | 상태 |
|---|---|---|
| 20261203060210 | kini_greenfield | 새 프로젝트에 적용됨 |
| 20261203063927 | kini_nutrition_fiber_jsonb | 새 프로젝트에 적용됨 |
| 20261203080228 | kini_recipe_time_details | 당시 총 시간·근거 4컬럼 추가(후속 버전에서 정리) |
| 20261203083039 | kini_recipe_practical_time | 예상 시간 단일 칼럼 및 준비 재료 기준 재산정 |

업무 테이블 19개·178컬럼·24외래키·초기 업무 함수 8개를 확인했던 범위다. 별도 앱 접근 함수의 후속 추가는 해당 적용 이력을 확인한다. SQL은 [deploy/lg-kini-greenfield](../../deploy/lg-kini-greenfield)에 보관하며 기존 운영 앱의 `db/migrations` 실행 대상 밖에 있다. 이미 적용된 초기 SQL을 기존 DB에 재실행하지 않는다.

## IMP-LGK-002 스키마별 역할과 실제 권한

| 스키마 | 역할 | RLS | anon / authenticated 직접 테이블 권한 | service_role 실제 테이블 권한 |
|---|---|---|---|---|
| kini_private | 가구별 개인 업무 데이터 9개 | 9개 모두 ON | 없음 | SELECT·INSERT·UPDATE·DELETE |
| public | 공통 카탈로그 5개 | 5개 모두 ON | 없음 | SELECT·INSERT·UPDATE·DELETE·TRUNCATE·REFERENCES·TRIGGER |
| sources | 출처·버전·원문·근거 5개 | 5개 모두 ON | 없음 | SELECT |

이는 초기 인수인계 당시 `information_schema.role_table_grants`를 조회한 스냅샷이다. 별도 앱 접근 작업 이후의 권한은 해당 적용 이력과 현재 DB에서 확인한다. 초기 SQL의 명시적 GRANT는 public에 SELECT를 추가하지만, 기존 기본 권한까지 회수하지 않으므로 public의 service_role 쓰기 권한이 남아 있다. service_role을 읽기 전용 역할로 해석하지 않는다. 이번 작업은 권한을 변경하지 않았다.

## IMP-LGK-003 함수와 검증

| 함수 (kini_private) | 용도 |
|---|---|
| apply_inventory_event | 요청 키·해시를 확인하고 재고 이벤트를 한 번 적용 |
| validate_private_row | JSON 형태·가구 소유·수량·상태·영양 계약 검증 트리거 |
| protect_embedded_references | JSON 참조와 재고 이력을 고려한 부모 삭제 제한 |
| member_belongs | 구성원이 해당 가구 소속인지 검사 |
| valid_recipe_ref | source / id / version 레시피 참조 형태 검사 |
| json_shape | JSON 객체·배열 형태 검사 |
| finite_nonnegative | 유한한 0 이상 수치 검사 |
| assert_json | 검증 실패 시 예외 발생 |

## IMP-LGK-004 기존 운영 DB와의 경계

| 항목 | 새 LG_KINI의 상태 | 남은 검증 |
|---|---|---|
| 인증·가족 | accounts UUID와 members UUID, 계정=가구 | 기존 앱 로그인·권한·Auth 매핑 |
| 냉장고·재고 | fridges / inventory_items / inventory_events | 기존 이벤트 호출·단위·백엔드 역할 매핑 |
| 카탈로그 | public.ingredients / recipes / foods 등 | 기존 catalog_* 뷰·릴리스 선택·API 응답 계약 |
| 추천·조리 | recommendations / cooking_sessions | 후보 JSON·진행 상태·재고 차감 전체 흐름 |
| 식사·영양 | meals.items의 개인별 섭취량·영양 스냅샷 | 저장 요청·날짜/끼니·집계·재계산 로직 |
| 알림·로그 | reminder_settings와 operation_logs 저장 구조 | 스케줄러·전달 억제·계측·보관 정책 |

별도 운영 DB에서 사용한 households·household_accounts·기존 영양/식사 테이블과 015_mvp_data_foundation의 추가 테이블·함수는 이 새 DB의 ERD가 아니다. 기존 운영 파일은 저장소에 유지하며 이번 문서 교체에서 삭제하지 않는다.

## DEC-LGK-001 사람이 결정해야 할 것

1. **[먼저 결정] 새 DB로 전환할 시점과 범위.** 팀 앱의 기존 DB와 새 LG_KINI는 별도 프로젝트다. 이번 문서 병합은 앱 연결 전환이 아니다.
2. 인증 방식과 `accounts` / Supabase Auth 매핑, 서버 역할·호출 계약, 사용자 데이터 이전 범위를 확정한다.
3. 추천·조리·재고·식사·알림 및 영양 재계산의 JSON 계약과 전체 앱 흐름을 검증한다. 테이블 존재만으로 요구사항 구현 완료로 보지 않는다.
4. 미연결 재료·확인되지 않은 인분·수량·개인 소비기한 등의 NULL을 어떤 원천으로 보완할지 결정한다. 확인되지 않은 값은 임의 추정하지 않는다.

## IMP-LGK-005 조리시간 후속 보완

레시피에는 estimated_cook_time_minutes 하나만 남겼다. 1,152건의 새 예상 시간과 기존 6개 시간 칼럼·JSON 시간값의 백업을 sources.evidence의 recipe_time_practical_v3에 기록했다. 레시피 캐시 버전은 5다. 신규 점검 경고는 없고, 적용 전부터 존재한 별도 재고 영역의 RLS 성능 경고는 이 작업에서 변경하지 않았다. [시간 기준](49_식약처_조리시간.md)을 따른다.

## SRC-LGK-002 실용 조리시간 후속 변경

마이그레이션 `20261203083039`로 레시피 시간은 estimated_cook_time_minutes 하나로 통일했다. [최신 시간 기준과 전후 분석](49_식약처_조리시간.md)을 따른다. 이 문서의 핵심 ERD는 기존 19개 테이블·178컬럼·24외래키 범위다. 별도 재고 연동 작업의 fridge_stock·stock_event 테이블과 current_stock 조회 뷰는 이 ERD 범위에 포함하지 않는다. 병행 작업 영역의 권한·함수·앱 전환 상태는 별도 적용 이력을 확인한다.
