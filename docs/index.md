# 저장소 문서 안내

**DOC-NAV-001 · 범위와 근거** — 상위: [기능·비기능 요구사항](product/04_기능_비기능요구사항.md)의 FR-001~177, [운영 반영 기록](verification/09_브랜치_통합_검증_2026-12-01.md)의 API-DEPLOY-001·TBL-DEPLOY-001~003, [서버 코드 동기화](verification/10_서버전용_코드_main_동기화_2026-12-01.md)의 API-SYNC-001. 2026-12-03, main `29e5623` 기준의 탐색 안내다. 새로운 제품 요구사항·성능·운영 완료를 정의하지 않는다. 보고서에 없는 신규 정책은 [확인 필요]로 남긴다.

## DOC-NAV-002 · 읽는 순서

상위: DOC-NAV-001. 설계 문서는 의도, 구현 검증 문서는 해당 시점의 관측을 설명한다. 날짜가 최신이라는 이유만으로 다른 분야의 명세를 대체하지 않는다.

| ID | 목적 | 읽을 문서 | 적용 범위 |
| --- | --- | --- | --- |
| DOC-NAV-010 | 프로젝트 개요·로컬 실행 | [루트 README](../README.md) | 저장소 진입점 |
| DOC-NAV-011 | 요구사항 추적 | [PRD](product/01_PRD_MVP.md), [요구사항](product/02_요구사항정의서.md), [UC](product/use-cases/index.md), [FR/NFR](product/04_기능_비기능요구사항.md) | PP→REQ→UC→FR/NFR 연결 |
| DOC-NAV-012 | 화면·메뉴 | [메뉴 구조](ui/06_메뉴구조도.md), [화면 설계](ui/07_화면설계서.md), [추천 조건 화면](ui/메뉴_추천_조건_화면.md) | 설계와 후속 화면 변경을 함께 확인 |
| DOC-NAV-013 | 가족 추천·공개 카탈로그 | [실제 DB 추천 연결](database/실제_DB_가족맞춤추천_연결_2026-12-01.md), [Supabase 구조 확인](verification/Supabase_구조_추천연결_확인_2026-12-01.md) | AI-CATALOG-01~05·API-CATALOG-01; 관측 당시 자료 |
| DOC-NAV-014 | 가족 조정·대체 | [대체재료 구현 검증](verification/추천_대체재료_구현검증_2026-12-01.md), [반복 조합 검증](verification/가족별_조정_반복조합_검증_2026-12-01.md) | 제안·미확인 근거·실패 처리를 함께 확인 |
| DOC-NAV-015 | 조리 대화 | [음성조리 API](api/08_음성조리_대화_API_및_팀연결.md), [자연어 운영 연결](verification/09_자연어대화_운영연결_및_추천데이터_확인.md), [서버 동기화](verification/10_서버전용_코드_main_동기화_2026-12-01.md) | API-COOK-006·AI-NLU-001~002·API-SYNC-001 |
| DOC-NAV-016 | DB 현황·정리 검토 | [private DB 검토](database/private-review/overview.md), [DB 구현 대조](database/schema/Supabase_구현대조.md) | 목표 ERD·현재 호환 구조·적용 기록 구분 |
| DOC-NAV-017 | 배포·복구 | [배포 안내](../deploy/README.md), [운영 반영](verification/09_브랜치_통합_검증_2026-12-01.md) | 과거 절차와 실제 배포 기록 구분 |
| DOC-NAV-018 | Vision·촬영 | [Vision](../modules/vision/README.md), [촬영 서버](../modules/camera/README.md) | 별도 의존성·모델·실행기. 인식 후보와 g 재고 확정 구분 |
| DOC-NAV-019 | 팀 규칙·작업 기록 | [AGENTS](../AGENTS.md), [기록 안내](../team-logs/README.md) | 커밋 전 확인·담당자 폴더·일자별 이력 |

## DOC-NAV-003 · 주제별 위치

상위: DOC-NAV-001~002. 담당자별 폴더를 다음 주제 폴더로 통합했다. 작성자는 Git 이력과 기존 문서의 작성 기록으로 확인한다.

| 경로 | 내용 |
| --- | --- |
| `product/` | PRD, 요구사항, 유스케이스, 서비스 흐름, 로드맵 |
| `ui/` | 메뉴·화면 설계, 프론트 변경 설명 |
| `api/` | API 계약, 요청·응답, 팀 연결 안내 |
| `architecture/` | 시스템·DB·AI 경계와 아키텍처 결정 |
| `database/` | ERD, 테이블 정의, 적재·조회·캐시, private DB 검토 |
| `ai/` | 추천 기준, 모델·음성 준비, 추천 과정 자료 |
| `operations/` | 배포·실행·운영 절차와 저장소 구조 관리 |
| `verification/` | 날짜별 시험·적용·동기화 관측 기록 |
| `history/` | 이전 README, 초기 준비 기록, 과거 패치 |
| `00_source/` | 원본 보고서 보관. 수정·이동·커밋 제외 규칙 유지 |

**DOC-NAV-020** — 상위 DOC-NAV-001. 루트 README는 현재 진입점이다. [초기 데모 설명](history/이전_README_초기데모_이력.md)과 [초기 DB 준비](history/서버_DB_연결준비_2026-11-27_이력.md)는 역사 자료이며 현재 운영값이 아니다.

**DOC-NAV-021** — 상위 DOC-NAV-020. 배포 안내는 [한 파일](../deploy/README.md)로 통합했다. ERD·private 검토·유스케이스 묶음의 중복 README 이름은 `overview.md`·`index.md`로 정리했다. 독립 실행 모듈·fixture·팀 기록·원본 안내의 README는 해당 진입점에 유지한다.

**DOC-NAV-023** — 상위 DOC-NAV-001. 공통 설정 예시는 루트 `.env.example` 한 개다. 로컬 로딩·서버별 차이는 [환경 설정 안내](operations/environment.md)를 따른다.

**DOC-NAV-022** — 상위 DOC-NAV-001. 문서·코드 이전의 상세 범위와 검사 결과는 [구조 변경 안내](operations/repository-structure.md), 이전→현재 위치는 [경로 대조표](operations/repository-paths.json)를 따른다.

## 사람이 결정해야 할 것

**DEC-NAV-001** — 상위 DOC-NAV-022. 사용자가 2026-12-03 주제별 문서 재배치, 코드 폴더 이동, 커밋·push를 승인했다. 추가 제품 정책 결정은 없다. 과거 기록은 삭제하지 않고 보존한다. 현재 운영 서버의 배포 반영은 이번 저장소 정리와 별개이며 [확인 필요]다.
