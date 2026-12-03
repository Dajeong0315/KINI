# LG_KINI Supabase 구현 대조

2026-12-03 · 새 Supabase `LG_KINI` (`rgmtyjsmojsfqzdzawvu`) · 실제 적용 구조 기준

## SRC-LGK-001 근거와 범위

- 상위 요구사항: [기능·비기능 요구사항](../../dajeong/04_기능_비기능요구사항.md). 아래 FR 연결은 데이터가 지원하는 요구사항이며 앱 구현 완료를 뜻하지 않는다.
- 구조 근거: [초기 구축 SQL](../../../deploy/lg-kini-greenfield/20261203060210_kini_greenfield.sql), [식이섬유 JSON 이관 SQL](../../../deploy/lg-kini-greenfield/20261203063927_kini_nutrition_fiber_jsonb.sql).
- 후속 구조 근거: [총 조리시간 보완 SQL](../../../deploy/lg-kini-greenfield/20261203080228_kini_recipe_time_details.sql).
- 대조 근거: 2026-12-03 새 LG_KINI의 컬럼·제약·인덱스·함수·RLS·테이블 권한·마이그레이션 이력을 읽기 전용 조회했다.
- 업무 범위는 `kini_private` 9개·101컬럼, `public` 5개·56컬럼, `sources` 5개·27컬럼으로 총 19개·184컬럼이다. 외래키는 복합키를 포함해 24개다.
- 이전 39테이블 설계와 기존 운영 DB의 015 마이그레이션 설명을 이 폴더에서 교체했다. 과거 내용은 Git 이력에 남는다. 운영 앱의 기존 DB·마이그레이션·연결 설정은 변경하지 않는다.


## IMP-LGK-001 적용 이력

| 버전 | 이름 | 상태 |
|---|---|---|
| 20261203060210 | kini_greenfield | 새 프로젝트에 적용됨 |
| 20261203063927 | kini_nutrition_fiber_jsonb | 새 프로젝트에 적용됨 |
| 20261203080228 | kini_recipe_time_details | 총 조리시간·근거 4컬럼 및 1,152건 보완 |

업무 테이블 19개·184컬럼·24외래키·8개 내부 함수를 확인했다. SQL은 [deploy/lg-kini-greenfield](../../../deploy/lg-kini-greenfield)에 보관하며 기존 운영 앱의 `db/migrations` 실행 대상 밖에 있다. 이미 적용된 초기 SQL을 기존 DB에 재실행하지 않는다.

## IMP-LGK-002 스키마별 역할과 실제 권한

| 스키마 | 역할 | RLS | anon / authenticated 직접 테이블 권한 | service_role 실제 테이블 권한 |
|---|---|---|---|---|
| kini_private | 가구별 개인 업무 데이터 9개 | 9개 모두 ON | 없음 | SELECT·INSERT·UPDATE·DELETE |
| public | 공통 카탈로그 5개 | 5개 모두 ON | 없음 | SELECT·INSERT·UPDATE·DELETE·TRUNCATE·REFERENCES·TRIGGER |
| sources | 출처·버전·원문·근거 5개 | 5개 모두 ON | 없음 | SELECT |

이는 2026-12-03 `information_schema.role_table_grants`를 조회한 실제 상태다. 초기 SQL의 명시적 GRANT는 public에 SELECT를 추가하지만, 기존 기본 권한까지 회수하지 않으므로 public의 service_role 쓰기 권한이 남아 있다. service_role을 읽기 전용 역할로 해석하지 않는다. 이번 작업은 권한을 변경하지 않았다.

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

총 시간 컬럼은 확인 시간 우선·없으면 예상 시간의 생성열이다. 단계 분석 함수는 pg_temp에만 생성되어 영구 업무 함수는 8개로 유지된다. 원문·영양·재료의 보존 해시와 전체 1,152개 예상값의 격리/실제 DB 일치를 확인했다. recipe_time_estimate_v2 근거가 1,152건 추가돼 evidence는 2,927건이며 레시피 캐시 버전은 3에서 4로 올랐다. 신규 security·performance·health 경고는 없었다. 자세한 기준은 [조리시간 문서](식약처_조리시간.md)를 따른다.
