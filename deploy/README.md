# API 서버 배포·점검·복구

## OPS-PASTA-SCENARIO-1211 · 새우 브로콜리 크림파스타

상위 OPS-COMPACT-FOLLOWUP-1211·API-MEAL-CONNECT-03~06. 대상 B 서버, 관리 앱/DB 담당. 작성2026-12-11 Codex. 사용자 요청은 실제 추천→엄마만 두부면→개인별 섭취 저장의 운영 반영·검증이며 키 교체는 제외한다.

- 준비: 기존 main/current·보호 설정을 보존하고 후보에서 추천/조리/섭취 회귀를 검사한다. `scripts/data/shrimp_broccoli_cream_pasta.json`은 [공개 우유·생크림 파스타](https://www.10000recipe.com/recipe/6913880)를 참고한 KINI 조정 구성이다. 원문의 범위·조각·적당량을 원문 g값으로 주장하지 않는다. 2인분 파스타160g·새우160g·브로콜리120g·우유200g·생크림80g 등 명시한 시연 구성량과 DB 대표 영양값으로 추정한다.
- 데이터 실행: `python scripts/build_pasta_recipe_sql.py output/scenario/recipe.sql`로 SQL을 생성한다. 승인된 LG_KINI 관리자 SQL에서 실행하며 기존 레시피를 수정하지 않는다. 원본 근거1·레시피1·재료 연결8행을 추가하고 같은 구성해시는 중복 삽입하지 않는다. 영양7항목 중 하나라도 없으면 전체 트랜잭션을 중단한다. recipe ID는 `kini:shrimp-broccoli-cream-pasta-v1`이며 공개 원본의 ID로 위장하지 않는다.
- 코드 실행: 현재 릴리스를 복사한 후보에 승인된 변경만 적용하고 기존 소스 해시·설정 불변을 확인한다. current가 바뀌면 중단해 동시 배포를 덮어쓰지 않는다. ready 확인 후 원자 전환·앱 재시작을 수행하고 실패 시 이전 코드로 복귀한다. DB·원장을 되돌리지 않는다.
- 성공 확인: H1 엄마·아들, 새우/브로콜리 주재료, 양식 조건에서 대상 메뉴 추천. 조리 전 재료/중량·인분 확인 후 엄마 파스타면만 두부면100g으로 변경한다. 실제 섭취는 엄마0.8·아들1인분을 `/eat`의 선택적 `portions=[{member_id,servings}]`로 확인한다. 지정 시 모든 참여자를 한 번씩 포함하고 배분량 이내여야 한다. 미지정은 기존 저장 방식을 유지한다. 재고 사용은 조리 확인 때 한 번, 식사 저장은 재고를 다시 변경하지 않는다.
- 실패 대응: 후보/원본·알레르기/식품·분량 확인 실패를 우회하지 않는다. 운영 전환 복구 상태는 `/var/backups/kini-b/pasta-scenario-20261211`에 보관한다. 새 레시피를 제거할 경우 먼저 참조 여부를 확인하며 저장된 조리/식사 연결을 끊지 않는다. 검수 기록은 [69번](../docs/03_실행가이드/69_시연_및_검수.md)의 KPI-PASTA-SCENARIO-1211을 따른다. 실제 운영 전체 흐름 결과는 아래 2026-12-12 확인을 따른다.


### OPS-PASTA-SCENARIO-1212 · 운영 실제 저장 확인

상위 OPS-PASTA-SCENARIO-1211·KPI-PASTA-SCENARIO-1211. 실제 확인일 2026-12-12, Codex(전다정 작업 지원), 대상 운영 B 서버/H1. 일반 치즈의 성분 미확인으로 아들의 땅콩 알레르기 검사가 조리 시작을 차단했다. 사용자가 치즈 제외·생크림/우유 사용을 승인한 뒤 새로 추가한 KINI 레시피만 수정했다. 다른 공개 레시피/알레르기 프로필/안전 게이트는 그대로다.

- 데이터: 앞선 구성해시 `308c9cfca2b9bc529688c8ddc58e94c963ffd8f60efdb9be89472eba5508d6b3`를 `--replace-hash`로 명시해야 기존 시연 레시피를 갱신한다. 새 구성해시는 `c4b8f503316f1219bf413e5f094ed7c1af0e0a5bc37a23d4625a436f24750f7b`. source_records·recipes 각1행과 재료 연결8행을 원자적으로 맞추고 영양7항목을 재계산했다. 이전 데이터는 관리자 전용 복구본에 보관한다.
- 실제 API 확인: H1 엄마/아들·저녁·새우/브로콜리·양식·구매 없이 조건의 실제 `langchain_openai` 추천에 메뉴가 포함됐다. 재료/중량·2인분 확인→조리 시작→`엄마는 파스타면 대신 두부면 100g 사용할게`→조리 확인→개인 섭취 저장이 성공했다. 물리 마이크/STT 인식률은 검증하지 않았다.
- 저장 결과: 2026-12-12 저녁 아들 `ME001314`(일반 파스타면,1인분), 엄마 `ME001315`(두부면,0.8인분). 7개 영양값이 모두 저장되고 재시도는 같은2행을 반환한다. 식사 저장 전후 재고 동일. 영양은 재료 DB 대표값에 따른 추정이며 제품 실측값이 아니다.
- 시연 재준비: 생크림200g을 정상 입고 API로 추가했다. 검증 조리에서 사용한6개 재고 lot만 해당 차감 이벤트의 before/after와 현재 값을 대조한 뒤 정상 수량 조정 API로 복원했다. 개인 식사2행·차감/조정 이력은 보존했다. 12/12 저녁은 이미 기록됐으므로 다시 시연할 때 빈 끼니를 선택한다.
- 코드: 운영 current는 `pasta-scenario-20261211`이며 main21f8daa 기반8개 런타임 파일의 해시를 배포 manifest와 대조한다. 키/보호 환경은 바꾸지 않았다. 관련 Python378·JS80, 실제 Chrome 화면3개 크기 검사는 통과했다. 최종 생크림 구성/섭취 화면 집중 검사8개도 통과했다(앞선 검사와 중복 합산하지 않음). 사용자가 커밋·push·PR 검사 후 병합을 승인했다. Git 반영 결과는 PR 기록으로 남기며 운영 적용과 구분한다.

## OPS-COMPACT-FOLLOWUP-1211 · 사진 연결 후속 정리

상위 OPS-FIX106-COMPLETE·KPI-COMPACT-FOLLOWUP-1211. 대상 운영 B 서버, 관리 앱/DB 담당, 실제 확인일 2026-12-11 Codex. H2 사진 prefix에 객체가 없고 경로가 유효하지 않음을 확인한 뒤 사용자 승인으로 해당 냉장고 latest_photo 1건을 NULL로 정리했다. 진단 인증 사진 API는 HTTP200·빈 목록이며 촬영 전 상태다. 이전 메타데이터는 `/var/backups/kini-b/local-db-cutover-20261210/h2-photo-before-clear-20261211.json`에 root0600으로 보존했다. 복구 시 현재 값이 여전히 NULL인지 확인하고 새 사진을 덮어쓰지 않는다. 원본 객체가 없으므로 이전 연결만 복원하면 조회 오류가 재발한다.

현재 운영 코드는 PR220/main a1331e7이다. 추가 후보의 compact 식사 시간 순서 보완은 준비/회귀 검수 대상이며 재배포 완료로 기록하지 않는다. 배포 시 기존 후보 검수·원자적 current 전환·실패 시 코드 복구 절차를 따르고 업무 DB를 다시 이관하지 않는다. 키 교체는 사용자가 취소했으며 사진 설정·DB 접속·인증 키는 유지한다. 이번 작업의 종료 범위는 시연 최종 점검 직전이다.

## OPS-MAIN-UI-PERF-LIVE-1210 · 최종 main 운영 전환 완료

상위 OPS-MAIN-UI-PERF-1210·KPI-MAIN-UI-PERF-LIVE-1210. 작성/실제 확인 Codex(전다정 작업 지원), 2026-12-10. 사용자가 남은 작업 처리를 재지시해, 확보되지 않은 Storage 키에 의존하는 사진503 안내는 유지하고 최종main `a994caa424e379e184deac1e3ec12356e695d12d`의 UI/성능 코드를 운영에 전환했다. 아래 준비/설정 선택 대기는 당시 이력이며 현재 상태는 이 항목을 따른다.

- 운영 current는 `/opt/kini-b/releases/main-20261210-a994caa`다. 후보/제한 DB gate·회귀·원자적 링크 전환/앱 재시작 뒤 live/ready200, PC·mobile·fridge200, 정적8파일 바이트 일치, 미인증401·음성시험404를 확인했다. 실제 인증조회16경로200·묶음/목록 동등성·gzip/no-store·잘못된토큰401·타가구403도 통과했다. 실제 로그인1회377.7ms는 장기 SLA 수치가 아니다.
- **남은 제한:** `/api/fridges/latest-photos`는 서버의 SUPABASE_URL/SECRET_KEY 누락으로 기존503/code=fridge_photo_unavailable 안내를 유지한다. 사진 연결 성공으로 계산하지 않는다. DB사진/권한/메타데이터는 정상이다. 키 확보 후 [66번 ENV-FRIDGE-PHOTO-01](../docs/03_실행가이드/66_environment.md)에 따라 서버 전용 설정·별도 검수가 필요하다. 키/버킷 공개·권한 확대·대체 인증 우회는 하지 않았다.
- 서버 자체 MagicDNS 이름 조회가 실패해 서버 HTTPS 검수에는 `curl --resolve`로 기존 Tailscale IP만 지정했다. TLS 인증서·호스트명 검증은 유지했고 시스템 DNS/네트워크 설정은 바꾸지 않았다. 실제 PC의 정상 DNS/HTTPS로 세 화면·live와 정적5파일의 배포artifact 해시 일치·미인증401을 따로 통과했다. 최초 PC 검사의 Git blob 대조는 CRLF/LF 차이로 실패했으며, Git archive artifact 원바이트 해시로 재검수했다.
- 사후 Git파일2787개 해시를 다시 확인했고 기존 보호 파일·실효 환경 해시가 동일하다. SQLite3개(OpenAI/Tavily 원장·합성DB)는 일관 사본과 논리값이 같고 신규 유료호출은 없다. 앱 active/NRestarts0·약765MiB/Tasks13, 기존 두 모델 서비스 active다. 임시후보는 정지했고 후보용 `/run` 환경/읽기전용 hook을 제거했다. 운영 DB/권한·동의·모델/tier·예산·보관/예약 설정은 그대로다.
- 복구: `/var/backups/kini-b/main-20261210-a994caa`에 이전release4a5f852·보호 설정·SQLite사본·manifest·검수 결과·배포 helper를 보존했다. `sudo python3 /var/backups/kini-b/main-20261210-a994caa/rollback.py`로 dry-run, `--apply`로 코드 링크/앱만 복귀한다. DB·원장·모델/기존 설정은 되돌리지 않는다. 이번 배포는 코드 전환이므로 과거 모델 전환용 activate_shared rollback을 사용하지 않는다.

사람이 결정해야 할 것: 코드 운영 반영은 완료했다. **사진 연결을 완료하려면 기존 Storage 서버 전용 연결 정보의 안전한 제공/설정이 필요**하며 키는 채팅·커밋·프론트 설정에 넣지 않는다. 물리 기기 음성·실제AI·대규모 부하/장기 SLA는 이번 배포 검수 범위 밖이다.

## OPS-MAIN-UI-PERF-1210 · 최종 main 운영 배포 검수

상위 OPS-QUERY-PERF-FREE-1210, API-FRIDGE-PHOTO-01, NFR-001·003·007. 작성/검수 Codex(전다정 작업 지원), 2026-12-10. 사용자가 병합된 브랜치 정리와 최신main 기준 운영 배포를 승인했다. UI PR215와 성능 PR214를 포함한 `a994caa424e379e184deac1e3ec12356e695d12d`가 대상이다. 준비/후보 검수와 운영 전환은 구분한다.

- **OPS-MAIN-UI-PERF-PREPARE:** 새 릴리스 `/opt/kini-b/releases/main-20261210-a994caa`, 복구본 `/var/backups/kini-b/main-20261210-a994caa`. 기존 current4a5f852·보호 설정/unit/drop-in·일관 SQLite 사본·실효 환경 해시를 보존했다. 원본/실제.env를 제외한 Git 추적2,787파일 전체SHA256과 delta SHA256 `5608467a049447f2130809965264521fc20bb4bcdac03ca301d1670625e9b7ca`를 대조했고 기존 불변venv/lock·pip check를 유지했다. 신규 패키지·DB DDL/DML·권한·모델/tier·예산 변경은 없다.
- **OPS-MAIN-UI-PERF-CANDIDATE:** 임시 `kini-preflight-a994caa`/loopback5102는 기존 실행 환경을 보호된 `/run/kini-deploy-a994caa`에서 읽고 기존 startup hook으로 준비한다. 별도 sitecustomize는 후보에만 적용해 spawn 자식의 PostgreSQL 연결도 read_only=True로 강제한다. 운영 소스/venv/env에는 hook을 설치하지 않는다. User/Group kini-b·MemoryMax2GiB·TasksMax64·RuntimeMaxSec1200·기존 sandbox를 유지한다. 종료 시 임시unit을 정지한다.
- **OPS-MAIN-UI-PERF-GATE:** 로컬 Python196·UI로직132·Chrome 합성8개, 서버Python145·DB gate·실제 로그인/조회·summary/보고서 묶음 동등성·gzip·401/403·화면/정적8파일 검수 통과. Chrome8개는 사진창390/1280·구매 제안·냉장고 사진 팝업·알림 묶음·추천 사진 배치이며 실제 운영 Storage 연결 검증과 구분한다. Aside 필수업데이트의 Windows 판별 오류로 저장소 Chrome/Playwright 검사를 사용했다.
- **OPS-MAIN-UI-PERF-PHOTO:** 최초 후보의 `/api/fridges/latest-photos`는503이다. 기존 DB에는 해당 검수가구 냉장고1개·사진1개가 있고 형식/소유 범위가 정상이나, 운영 실효 환경에 SUPABASE_URL/SECRET_KEY가 없다. `/etc/kini-b`의 기존 보호 설정과 현재 제공된 로컬 환경에서도 확인되지 않았다. Vision PC의 키는 서버에 자동 전달되지 않는다. 키를 로그/채팅/프론트로 노출하거나 버킷을 공개하지 않는다. 원인은 [66번 ENV-FRIDGE-PHOTO-01](../docs/03_실행가이드/66_environment.md)의 준비 조건이다.
- **OPS-MAIN-UI-PERF-ROLLBACK:** `sudo python3 /var/backups/kini-b/main-20261210-a994caa/rollback.py`는 기본 dry-run이다. `--apply`는 기존current로 코드만 복귀·앱 재시작·ready 확인을 수행한다. DB·예산 원장·모델/검사 서비스·기존 설정을 되돌리지 않는다. 현재 준비 단계에서 기존 운영은 유지됐다. 실제 전환과 HTTPS 사후 검증은 후속 기록을 따른다.

사람이 결정해야 할 것: **[먼저 결정] Storage의 서버 전용 연결 설정을 준비해 전체 기능을 검수할지, 사진 조회의 기존503 안내를 유지하는 현재 main 배포를 허용할지**. 선택을 요청했고 응답 전 운영을 전환하지 않았다.

## OPS-QUERY-PERF-FREE-1210 · 무비용 후속 변경과 main 반영

상위 API-QUERY-PERF-FREE-01~04, KPI-QUERY-PERF-FREE-1210. 작성/확인 Codex(전다정 작업 지원), 2026-12-10. 사용자는 추가 비용 없는 보완과 완료 후 커밋·push·main 반영을 승인했다. 이전 V2의 커밋 승인 대기 문구는 당시 이력이다. 대상 B API, 관리 앱/통합·배포 담당이며 운영 재배포 상태는 [확인 필요]다.

1. 준비: V2의 release/current·보호 설정·의존성·복구본 보존 절차를 유지한다. 신규 패키지·서버/DB 증설·유료모델 호출·DDL·권한 변경은 없다. 로그인 재사용도 기존 KINI_PERSISTENT_READS 플래그와 크기2 풀 안에서 동작한다.
2. 후보 검증: 기존 격리 소스를 후속 변경으로 갱신하고 `kini-query-perf-free-1210` 임시unit/loopback5103·강제read-only·RuntimeMaxSec1200·MemoryMax768MiB·TasksMax64로 검사했다. 운영 서비스를 재시작하지 않는다. 보고서 기본 응답과 묶음 응답, 일반/잘못된 로그인, 토큰 폐기·가구 격리·JSON 동등성을 구분 검수한다.
3. 성공 확인: 새 클라이언트는 include_history=1을 사용하므로 서버와 정적 파일을 함께 전환하고 내용 해시/새로고침·기록 페이지/기간/구성원 필터·로그아웃 뒤 늦은 응답 폐기를 검사한다. 본서버 환경/동의·원장·가구DB는 유지한다. 운영 쓰기/실제AI 검증은 이번 읽기 후보 결과와 구분한다.
4. 실패 대응: 묶음/배치/RLS/로그인 문제가 있으면 전환하지 않는다. 기존 release/current로 클라이언트와 API를 함께 복귀하고 앱만 재시작한다. 플래그0은 프로세스 재사용만 끄므로 JOIN/배치/묶음/gzip 전체 복구를 대신하지 않는다. DB·원장·모델/검사 서비스는 되돌리지 않는다. 임시unit은 검수 후 정지한다.

사람이 결정해야 할 것: 이번 무비용 코드 변경과 커밋·push/main 반영은 승인됨. 추가 비용·DB이관·모델 변경은 범위 밖으로 보류하며 새 결정을 요구하지 않는다. 실제 운영 배포 여부는 코드의 main 반영과 구분한다.

## OPS-QUERY-PERF-V2-1210 · 조회 성능 후보

상위 API-QUERY-PERF-V2-01~04, KPI-QUERY-PERF-V2-1210. 작성 Codex(전다정 작업 지원), 확인2026-12-10은 별도 후보 검증일이며 운영 재배포 날짜가 아니다. 대상 B API, 관리 앱/통합·배포 담당이다. 현재 운영 current·보호 환경·DB 권한/스키마·모델·예산·예약은 유지했다.

1. 준비: 최신 main 기반 변경을 검토하고 기존 release/current·보호 설정·의존성/복구본을 보존한다. 신규 의존성·DDL은 없다. 목록 기본 응답과 상세 응답은 유지하고 새 LG 클라이언트만 `view=summary`를 요청한다. 기존 `KINI_PERSISTENT_READS=1`에서 추가 GET 경로를 재사용한다.
2. 후보: loopback5103의 임시 unit `kini-query-perf-1210-v2`를 사용했다. RuntimeMaxSec1200·MemoryMax768MiB·TasksMax64이며 각 DB 연결은 강제read-only다. 운영 venv는 수정하지 않고 참조한다. 운영 로그인 쿠키/토큰/프로필/원문은 결과 파일에 출력하지 않는다. 후보가 준비되기 전 요청은 콜드 지연과 구분한다.
3. 성공 확인: 동일 계정으로 두 서버의 목록/상세/재고/알림 JSON 동등성·summary 필드 보존·gzip 전송 바이트·401/403·auth_version 폐기·반환 rollback을 검사한다. `scripts/benchmark_service_latency.py --base <후보> --mode http --runs 3`은 게시 목록의 실제 ID로 상세를 검수하고 비200을 valid=false로 표시한다. 실제 데이터/합성 회귀·최초/반복·서버 내부/모바일 종단을 구분한다. 90% 전체 응답 시간 개선은 입증되지 않았다.
4. 실패 대응: 경량 목록 실패/가구 혼합/압축 오류가 있으면 전환하지 않는다. 운영 적용 후 문제 시 보존한 이전 code release/current로 복귀하고 재시작한다. 클라이언트/서버는 함께 복구하며 DB·예산 원장을 되돌리지 않는다. 단순 `KINI_PERSISTENT_READS=0`만으로 압축/목록 변경 전체가 복구되는 것은 아니다. 임시 후보는 검수 후 정지하며 운영 service를 재시작하지 않는다.

사람이 결정해야 할 것: **[먼저 결정] 변경 요약 확인 후 커밋·push 승인**(AGENTS.md 필수). 이후 PR/운영 반영을 진행한다. 전체 응답 시간90% 목표를 계속 추진하려면 **[먼저 결정] 앱↔DB 통신 지연 축소의 구성/이관 범위**가 필요하며 신규 비용·권한·안전 검사 절충은 이번 후보에 포함하지 않는다. 실제 운영 배포 결과는 [확인 필요].

## OPS-MAIN-SHARED-DEPLOY-1210 · 최신 main 운영 전환

상위 OPS-AI-SHARED-WEIGHTS-1210·OPS-AI-ISOLATION-1210, KPI-AI-SHARING-SOAK-1210. 담당 전다정, 확인 2026-12-10. 사용자가 전체 브랜치 정리와 main 운영 배포를 명시 요청해 이전 운영 보류를 해제했다. 아래 보류 문구는 후보 검증 당시 이력이며 이번 승인 이후 상태는 이 항목을 따른다.

- 소스: PR #207을 병합한 main `a5d0550140b4619a1575f10d66f37b2e5babe656`, 운영 `/opt/kini-b/releases/main-20261210-a5d0550`. 원본 자료·실제 .env 없이 Git archive 2,768파일 해시를 대조했고 기존 잠금/불변 venv와 pip check를 유지했다.
- 준비/검사: 기존 `10000recipe-20261210-455549f`와 보호 파일·일관 SQLite 사본을 `/var/backups/kini-b/main-20261210-a5d0550`에 보존했다. Linux 합성 Python 412개/JS 129개와 별도 5102 후보의 DB gate·화면·정적 8파일·인증/가구 격리·압축 응답·합성 TTS/STT를 통과했다. 최초 Linux 검사는 선택적 langchain-ollama 부재로 2개 실패했고, 운영 venv 대신 별도 검사 경로에만 langchain-ollama 1.2.0/ollama 0.6.3을 준비한 후 전체 재검사했다.
- 적용: 검토한 privacy inspector unit과 양쪽 모델 서비스의 `LLAMA_ARG_REPACK=0`, 앱의 `KINI_PRIVACY_INSPECTOR_MODE=isolated`/`KINI_OLLAMA_SHARED_WEIGHTS=1`을 99번 drop-in으로 명시했다. 두 모델을 공개 입력으로 준비하고 current 원자 전환·서비스 재시작·실제 ready를 확인했다. 기존 보호 파일과 나머지 실효 환경은 동일하다. 모델/정책·전체 개인정보 검사·기존 실패 차단/기한은 유지했다.
- 복구: `sudo python3 /var/backups/kini-b/main-20261210-a5d0550/activate_shared.py --rollback`은 신규 drop-in/unit을 이전 상태로 복원하고 이전 current·모델/앱 서비스를 복귀한 뒤 ready를 확인한다. 기존 설정을 함께 복구해야 하므로 이 전환에는 일반 코드 전용 rollback.py 대신 위 절차를 쓴다. DB·예산 원장은 복구 대상이 아니다. 새 unit은 앱 Wants로 기동되며 기존 타이머·네트워크·DB 권한·서버 사양·결제/정지 예약은 변경하지 않았다.

운영 전환 후 운영 HTTPS/TLS·로그인/가구격리·읽기7경로·정적8파일 일치를 통과했다. 서로 다른 합성 입력6건의 전체 개인정보 검사와 공용8K 생성6회를 동시 실행해 모두 성공했고 검사2.732~8.098초, health51/51 HTTP200·최대7.8ms·최저가용5485MiB였다. 두 runner는 같은 모델 inode305993을 mmap하며 repack 비활성, 합산PSS2489462KiB(약2.37GiB), 모델 OOM/OOM kill0을 확인했다. 운영 합성TTS→STT도200/200(13.26초, 동시 검수 구간)이며 물리음성 정확도를 뜻하지 않는다. 앱/공용Ollama/검사서비스 모두active·NRestarts0이다. 추가 상세는 KPI-MAIN-SHARED-DEPLOY-1210을 따른다. 물리 마이크/스피커와 수일 운영 SLA는 이번 배포 검증에 포함하지 않는다. 사람 결정: 이번 배포는 사용자 승인 완료이며 추가 결정 없음.


## OPS-AI-SHARED-WEIGHTS-1210 · 모델 파일 공유 후보

상위 ENV-AI-SHARED-WEIGHTS-1210, KPI-AI-SHARED-WEIGHTS-1210. 대상: B 로컬 생성·개인정보 검사. 담당: 전다정(통합)/김재웅(서버). 확인2026-12-10은 임시 후보의 합성 실측이고 운영 활성화가 아니다. **운영 적용 보류 유지.**

1. 준비: 기존 release/current·보호 설정·두 서비스 unit/drop-in·모델 digest와 파일 inode·가용 메모리를 보존한다. 설치된 llama-server가 LLAMA_ARG_REPACK을 지원하는지 확인한다. 동일한 모델 파일을 read-only로 공유하며 다운로드/모델 교체를 하지 않는다. 기존 서비스는 후보 검증 때문에 재시작하지 않는다.
2. 후보: 검토 소스/venv로 `scripts/benchmark_shared_weights.py --root <후보> --samples 30`을 실행한다. 이 도구는 고정 이름의 임시unit 두 개/11435·11436만 사용한다. 이미 실행 중인 검증unit은 거절하고, 임시unit RuntimeMaxSec30분·Restart=no·메모리 상한3GiB·가용1GiB 정지 보호를 둔다. 원본 Ollama/앱·DB·외부AI는 변경하지 않는다. 실제 앱 코드가 보내는 mmap 옵션을 검증하며 벤치마크가 대신 주입하지 않는다.
   추가 기능/지속부하 검수는 `--samples 6 --workflows --soak-seconds 600`으로 명시한다. 기본 실행은 로컬 모델만 사용하고, `--workflows`는 기존 승인 예산/호출 원장을 지키며 합성 추천·주간/월간 AI 보고서의 유료 시도를 최대8회로 제한한다. 보호된 기존 시연 계정으로 운영 카탈로그·상세·재고 GET만 확인하고 재고/식사/조리 업무행을 저장하지 않는다. 지속구간은 로컬 개인정보 검사·조리 reducer·TTS/STT·합성 수치 보고서/간헐적 GET을 함께 실행하며 유료 AI를 매 주기 호출하지 않는다. 입력 문장은 합성이며 실제 사용자 원음/개인 보고서를 외부로 보내지 않는다.
3. 성공 판정: 공용/검사 후보의 모든 로딩/생성 호출에서 use_mmap=true와 자식의 LLAMA_ARG_REPACK=0, 같은 모델 파일 inode를 확인한다. RSS 단순 합산이나 한 cgroup의 청구값만 보지 않고 합산PSS/익명/공유파일·호스트가용·상한/OOM·모델별2048/8192·전체 입력 검사·장시간/재시작을 함께 본다. 기존앱 MainPID/시작시각 전후와 health 실패를 기록해 별도 배포/재시작이 섞이면 안정 구간을 재검수한다. 유효 입력은 매번 전체 모델 검사, 비정상 입력/실패는 기존 차단을 유지한다.
4. 운영 후보 구성: 승인을 받은 후에만 공용 ollama.service와 전용 kini-privacy-inspector.service 양쪽의 선택 drop-in으로 `ollama-shared-weights.conf`를 검토하고, 앱의 `kini-shared-weights.conf`와 함께 공개 모델/정책 준비·실제 readiness를 확인한다. 일부 서비스만 repack을 끄거나 mmap 옵션을 누락한 상태로 승인하지 않는다. 이 문서는 설치/서비스 재시작 승인이 아니다.
5. 실패/복구: 오류·상한/OOM·기존서비스 영향이 있으면 후보를 정지한다. 운영 적용 후 복구가 필요하면 보존한 설정/릴리스와 기본shared·공유옵션0을 유지보수창에 복원하고, 모델서비스의 원래 로딩 설정·공개 준비·readiness를 확인한 뒤 앱을 복귀한다. 업무DB/동의/비용 원장은 되돌리지 않는다. 임시units는 finally에서 정지한다.

## OPS-AI-ISOLATION-1210 · 검사 전용 컨텍스트 후보

상위 ENV-AI-ISOLATION-1210, AI-PREFILL-NEXT-1210, NFR-002·003·007. 대상은 기존 B 서버의 로컬 개인정보 검사이며 담당은 통합/배포 전다정·서버 연동 김재웅이다. 확인 2026-12-10은 별도 후보 검증이며 운영 활성화 확인 날짜가 아니다. 앱/기존 Ollama의 current·환경·모델·DB 권한은 바꾸지 않는다.

1. **준비:** 기존 서비스/환경/current를 보존한다. `/usr/local/bin/ollama`, 전용 OS 사용자 `ollama`, 기존 `/usr/share/ollama/.ollama/models`와 승인 모델 파일의 존재/읽기 권한을 확인한다. 주소/경로를 추측해 설치하거나 모델을 자동 다운로드하지 않는다. localhost11435가 비어 있는지, 기존 모델 digest·context2048·가용 메모리와 GPU/CPU 배치를 확인한다. 별도 프로세스가 약 2.5GiB를 추가 사용할 수 있다. `systemd-analyze verify deploy/api/kini-privacy-inspector.service`로 단위 문법을 확인한다.
2. **후보 실행:** `kini-privacy-inspector.service`는 기존 모델 파일을 read-only 공유하고 11435에만 바인딩한다. localhost 외 IP를 차단하고 cloud 기능을 끄며 로그를 보관하지 않는다. MemoryHigh/Max3GiB·Tasks128이다. 검증에는 임시 `kini-privacy-isolation-check-1210` unit을 사용하고 기존 Ollama unit은 재시작하지 않는다. 앱은 별도 후보 환경에서만 `KINI_PRIVACY_INSPECTOR_MODE=isolated`를 지정한다. 선택 drop-in `deploy/api/kini-privacy-inspector.conf`는 전용 service의 공개 모델 로딩·정책 준비를 완료하고 실제 readiness가 성공한 후에만 검토/설치한다. 콜드 로딩은 15초를 넘을 수 있으며 미준비 상태에서 앱을 전환하면 기존 시작 gate가 실패한다. 사용자 검사 timeout은 늘리지 않는다. 이 문서가 자동 설치 승인은 아니다.
3. **성공 확인:** 준비 전후 모델 digest·context·GPU/CPU 배치가 같고 11435가 loopback에만 열리는지 검사한다. `scripts/benchmark_isolated_inspector.py --root <검토 소스> --samples 30 --failure-check`는 합성 입력을 매번 바꾸고 다른 기능의 11434 호출을 끼워 넣어 두 경로를 비교한다. 유효 입력의 전체 모델 검사/샘플별 동일 프레임 hash, 입력별 중앙값·p95·최댓값·실패율·메모리/OOM을 함께 확인한다. 미지정 필드·잘못된 타입/구간과 금지 정보는 규칙·스키마/모델 중 어느 단계에서 막혔는지 구분한다. `--failure-check`는 고정 이름의 검증 unit만 pause/resume/restart하므로 운영 unit명으로 바꿔 실행하지 않는다. 실제 레시피 추천 종단과 한국 실기 지연은 DB 이관 완료 후 재검수한다.
4. **실패 대응:** 전용 경로가 중지/지연되면 해당 요청은 오류/보류로 끝나며 검사 생략·shared 자동 fallback·외부 전송을 하지 않는다. 후보에서 더 느림·차단 누락·OOM·기존 서비스 영향이 확인되면 전환하지 않는다. 복구는 앱의 mode를 shared로 되돌리고 해당 앱을 재시작해 기존 경로를 명시 복원한 뒤 전용 service를 정지한다. 기존 Ollama·모델·DB·예산 원장은 변경하지 않는다. 검증용 unit은 끝나면 정지하고 RuntimeDirectory의 임시 키/상태는 systemd가 제거한다.

사람이 결정해야 할 것: **[먼저 결정] 실제 데이터 재검수 뒤 운영 opt-in 여부와 추가 메모리 허용**. 실측·검사 품질 및 기존 모델 단독 판정의 한계는 [69번](../docs/03_실행가이드/69_시연_및_검수.md)을 따른다.

**OPS-AI-CAPACITY-1210 · 운영 판정(2026-12-10)** — 상위 KPI-AI-CAPACITY-1210. 현재 약7.59GiB/스왑0 서버에서 전용 검사와 기존AI 동시 합성8건·health/live240회는 통과했지만, 최저 가용약1.41GiB와 후보3GiB 상한 도달이 관측됐다. 기존AI 과거 최고4.77GiB까지 겹치는 여유는 확인되지 않아 **상시 운영 opt-in은 보류 권장**이다. 시험의1GiB 잔여 보호는 임시 관측 스크립트에만 있고 이unit의 호스트 보호 기능이 아니다. 추가 자원 예산 또는 상주 구조 개선과 실제 기능/동시·장시간/재시작 검수 후 전환을 결정한다. 임시unit은 정지했고 운영shared/current·기존서비스·DB는 유지했다. 수치와 한계는 [69번의 자원 검수](../docs/03_실행가이드/69_시연_및_검수.md#kpi-ai-capacity-1210--서버-메모리와-운영-적용-판정)를 따른다.

## OPS-PERF-1210 · 조회 재사용 후보 적용

> 아래 후보·승인 대기 설명은 최초 측정 시점의 이력이다. 2026-12-10 사용자가 PR #193 검토 후 main 병합·운영 배포를 승인했다. 최신 배포 결과는 후속 운영 기록을 따른다.

상위 ENV-PERF-1210, NFR-001·003·007. 대상: B LG_KINI API. 관리: 전다정(통합/배포), 김재웅(DB), 이원준(기기). 확인 2026-12-10은 로컬 합성 코드 검사이며 운영 재검증 날짜가 아니다. 운영은 아직 변경하지 않았다. 이번 개선 후보는 main `49bb32f` 기반이다. 기존 운영 release와 차이가 있으므로 이 브랜치 전체를 바로 운영으로 전환하지 말고, 운영 보류 중인 다른 변경과 구분해 검토한다.

1. **준비:** 기존 release/current·보호 설정·unit·복구본을 보존하고 새 후보에 변경을 반영한다. DB/기존 SQLite 파일을 초기화하지 않는다. 새 의존성·DB DDL은 없다. 기존 DB 보류 조건은 그대로 따른다.
2. **실행:** 격리 후보에서 `KINI_PERSISTENT_READS=1`을 지정한다. 조회 자식 내부만 DB 소켓을 재사용하며, 별도 `KINI_DB_REUSE=1`은 지속 대화 프로세스에도 적용할 수 있다. Gunicorn 1 worker/8 threads와 공유 AI gate를 유지한다. 시작 hook에서 공개 SELECT 1로 조회 자식 2개를 준비한다. 준비 실패 시 첫 요청에 재시도하므로 콜드 시간도 별도 확인한다. 실제 unit의 메모리·TasksMax·최대 동시 요청과 DB 세션 한도를 검사한다. 자원/세션 여유가 없으면 플래그를 0으로 유지한다.
3. **성공 확인:** 동일 계정으로 재고·식사·영양·기간 보고서 GET을 반복해 콜드/반복 조회를 구분한다. 다른 가구/무효 토큰 401·403과 no-store, 프로필 수정 후 새 값 조회, 기한 초과 종료/재생성, AI 실행 중 조회를 검수한다. 한국의 실제 Wi-Fi/모바일 환경에서 조작→화면 표시를 작업별 30회 측정하고 p95를 NFR-001 기준과 비교한다. AI·보고서는 DB 준비/개인정보 검사/외부 호출/렌더링을 구분해 측정한다. 유료 호출은 기존 동의·예산을 따른다. 운영 측정 결과는 [확인 필요].
4. **실패 대응:** 후보에서 오류·가구 혼합·메모리 증가를 발견하면 전환하지 않는다. 활성화 이후에는 `KINI_PERSISTENT_READS=0`, `KINI_DB_REUSE=0`과 서비스 재시작으로 기존 dispatcher/연결 정책으로 복구한다. 파일/환경 전체 복구가 필요하면 보존한 release/current·설정을 사용한다. 실패 요청을 자동 재전송하지 않는다. 공개 파일 캐시는 내용 해시가 바뀌면 교체되며 API/HTML에는 적용하지 않는다.

**OPS-PERF-LIVE-1210** — 상위 KPI-PERF-LIVE-1210. 기존 운영 `26044a9`는 유지하고 `/var/tmp/kini-perf-candidate-1210`·loopback 5103의 별도 후보를 사용했다. 후보는 psycopg 연결을 서버 강제 read-only로 설정해 업무 DB 쓰기를 차단했다. 후보는 약 191MiB/Tasks 6, 실제 DB 소켓 재사용·rollback 뒤 가구 범위 제거를 확인했다. 운영 전환/current·보호 설정·DB DDL·모델/tier·동의 활성화는 하지 않았다. 모델 속도 검사는 합성 데이터와 기존 승인 예산을 사용했다. 측정 중 DB 신규 연결의 일시 timeout이 있었고 이후 로그인 회복을 확인했다. 사용자가 DB 이관·정리 중임을 확인했으므로 빈 레시피/404를 성능 성공으로 계산하지 않는다. 후보/터널은 검증 후 종료하며 운영 전환 승인을 의미하지 않는다. 재현은 `scripts/benchmark_service_latency.py`의 http/profile/dependencies/dialogue 모드와 `scripts/benchmark_browser_latency.py`를 따른다.

사람이 결정해야 할 것: **[먼저 결정] 조회 재사용 운영 활성화 여부**. 커밋·push는 AGENTS의 변경 요약 확인 후 진행한다. 검증 근거는 [69번](../docs/03_실행가이드/69_시연_및_검수.md#kpi-perf-1210--응답-속도-개선의-합성-검증)을 따른다.
**KPI-RELEASE-FINAL-1210-01 · 완료된 main 운영 전환(2026-12-10)** — 상위 API-MEAL-CONNECT-03~06, API-REPORT-COMPLETE-01, API-REMINDER-VOICE-01. 사용자가 성능 개선은 다음 작업으로 제외하고 완료된 main만 먼저 배포하도록 선택했다. PR #190~192를 포함한 `8db2843499c1411359faecaaab0e18b26ceac0d9`을 `/opt/kini-b/releases/main-20261210-8db2843`로 전환했다. 보고서 AI·음성 알림의 서버 플래그는 활성화하되 이용자별 유효한 저장 동의와 요청/기기 확인을 유지하며 동의를 대신 저장하지 않았다. 기존 외식 meal_slot·권한·RLS는 읽기 전용 확인만 했다. 과거 영양 보완용 nutrition_completion_audit 정책·자동 예약·실행은 사용자 지시로 제외했다. 삭제 기능은 기존 DB DELETE 권한 부재 시 안내 후 차단하며 권한을 확대하지 않았다. 검사·복구·초기 실패/재검사 범위는 [당일 기록](../docs/team-logs/2026-12-10/전다정.md#log-release-final-1210--완료-main-우선-배포)을 따른다. 이하 기록은 각각 작성 시점의 상태다.

**KPI-INGREDIENT-IMAGE-1210 · 식재료 낱개 사진 로드 확인(2026-12-10)** — 상위 API-LGK-INGREDIENT-IMAGE-01. 대상은 `lg_kini_v2` 운영 재고 화면이며 배포 PR 담당자가 확인합니다. 운영 HTTPS에서 양파 등 7종이 이전 정적 파일을 반환하고 두부면은 404인 것을 확인했습니다. LG_KINI의 카탈로그 1,889행에는 개별 WebP가 저장되어 있습니다. 배포 전 `kini_app`의 `public.ingredients.image_bytes` 조회 권한을 확인합니다. 배포 뒤 양파·두부면 URL이 모두 200 `image/webp`로 응답하는지 확인하고 응답의 SHA-256을 `image_source`의 `sha256` 값과 대조합니다. 로그인한 재고 화면의 **간단히 보기**에서 두 사진이 표시되는지 확인합니다. 검사가 실패하면 현재 릴리스의 이미지 라우팅과 DB 읽기 권한을 점검합니다. 새 라우팅의 운영 적용과 화면 검수는 [확인 필요]입니다. [재고 사진 API](../docs/02_기술문서/38_food-data-lookups.md)

**KPI-LGK-EGRESS-1210 · 식재료 조회 전송량 확인** — 상위 API-LGK-INGREDIENT-IMAGE-01, API-LGK-INGREDIENT-EGRESS-01. 대상은 `lg_kini_v2` 운영 앱이며 배포 PR 담당자가 확인합니다. 2026-12-10 운영 DB 읽기 전용 조회에서 번들 WebP 1,889장의 URL과 SHA-256이 DB와 일치했습니다. 양파 사진의 DB 응답 열은 번들 해시가 맞을 때 본문 0바이트이며 번들이 없을 때 16,034바이트입니다. 조리 재료명 조회의 선택 열을 텍스트로 직렬화한 크기는 5,340,167바이트에서 108,034바이트입니다.

1. 배포 후보에 `app/static/images/ingredients/`의 WebP를 포함하고, `kini_app`의 사진 열 조회 및 `pg_catalog.sha256(bytea)` 실행 권한을 확인합니다.
2. 배포 뒤 재고의 양파·두부면 사진을 위 방식으로 확인하고, 같은 ETag를 보낸 요청이 304인지 확인합니다. 조리 재료 검색과 재고 기준 추천이 정상 응답하는지 확인합니다. 실패하면 정적 파일 포함 여부와 앱의 이미지 라우트까지 요청이 도달하는지 점검합니다.
3. Supabase Usage에서 `LG_KINI`를 고르고 배포 전후 일별 Shared Pooler Egress를 비교합니다. 서비스별 비중과 배포 후 실제 절감량은 [확인 필요]입니다.

**DEPLOY-DELETE-1210 · 삭제·조건 해석 코드 후보** — 상위 API-DELETE-1210-01~04, AI-REFINE-1210. 삭제 기능은 기존 테이블/설정을 사용하는 코드 후보이며 운영의 accounts/members/meals DELETE 권한 부재에서 503으로 전체 거부한다. 이번 작업은 SQL·컬럼·GRANT·RLS·운영 설정·current를 변경하지 않는다. DB 보류 해제 전 삭제 활성화 또는 상위 권한 접속으로 우회하지 않는다. 추후 담당자는 자기 가구의 전체 관련 행 가시성/삭제·공유 추천/조리 문맥 정리 권한·FK cascade를 먼저 확인하고 합성 가구에서 삭제 취소/확인·권한 실패 롤백·타가구 차단·알림/보완 재생성 금지·선택 복구 중복 방지를 확인한다. 실패 시 새 코드 전환을 중지하고 업무행을 임의 복원/삭제하지 않는다. 백업 삭제는 별도 운영 정책이며 본 코드 검사로 완료를 주장하지 않는다. 계약은 [15번](../docs/02_기술문서/15_A_API_명세서.md#api-delete-1210--lg_kini-개인-데이터-삭제-후보), 결과는 [12월 10일 기록](../docs/team-logs/2026-12-10/전다정.md)을 따른다.

**OPS-MEAL-STAGE-1210 · main 통합·배포 후보 검사 완료, 운영 전환 보류** — 상위 DEPLOY-MEAL-COMPLETE-1210, ENV-MEAL-COMPLETE-01. PR #187/main `4eec6fd`에 잔여 기능을 통합했다. `/opt/kini-b/releases/main-20261210-4eec6fd` 후보·보호 설정/SQLite 복구본·복구 dry-run을 준비하고, 외부망과 운영 자격 증명을 제외한 서버 Python492 passed/31 skipped·JS125 passed, 5102 후보의 ready/인증/정적7파일을 확인했다. 사용자가 신규 DB 변경을 명시 보류해 컬럼·권한·정책·신규 플래그·재계산 예약·운영 current는 변경하지 않았다. 실제 운영은 `main-20261210-26044a9`, active/NRestarts=0이다. 기존 승인 시연 가구 업무 데이터·SQLite3개·보호 설정·보관 예약 해시가 동일하다. 실행 근거와 후속 조건은 [작업 기록](../docs/team-logs/2026-12-10/전다정.md#log-meal-stage-1210--main-통합과-운영-후보-검사)을 따른다. DB 보류 해제와 검토된 식품/중량 연결 목록 확인 전 이 후보를 운영으로 전환하지 않는다.

**KPI-MEAL-DEPLOY-1210-01 · 식사 알림·기간 보고서 운영 활성화(2026-12-10)** — 상위 API-MEAL-CONNECT-03~06, API-MEAL-RECALC-01. PR #185/main `7461e746e3adcc853d88f02305df6c783ad61cf7`을 `/opt/kini-b/releases/main-20261210-7461e74`로 배포했다. `lg_kini_meal_reminders` 정책은 기존 제한 `kini_app`의 자기 가구·reminder/meal_record_reminder 행에만 적용했다. 보고서·웹 알림 활성화 및 기존 공유 시연 가구 1곳의 1분 평가 timer를 설치했다. 선제 음성·OS push·보고서 외부 AI는 활성화하지 않았다. 적격 legacy 영양 재계산은 보호 스냅샷 후 실행했으나 대상 0건이었다. 서버 합성 Python473/31생략·JS120, 운영 TLS/인증·가구격리·정적6파일·보고서8건·알림4건 및 중복 방지를 확인했다. 복구 기준은 `/var/backups/kini-b/main-20261210-7461e74/rollback_features.py`(기본 dry-run, 명시 `--apply`에서만 코드·추가 설정/예약 복구)다. DB 행·정책·사용 원장은 자동 되돌리지 않는다. 자세한 준비·범위·실패 이력은 [12월 10일 배포 기록](../docs/team-logs/2026-12-10/전다정.md#log-meal-deploy-1210-01--운영-배포와-기능-활성화)을 따른다. 아래 배포 기록은 각 작성 시점의 이력이다.

**DEPLOY-MEAL-COMPLETE-1210 · 잔여 기능 배포 후보** — 상위 105번 ENV-MEAL-COMPLETE-01. 별도 브랜치의 보고서 AI 동의·외식 끼니·선제 음성·감사 가능한 영양 재계산 코드는 운영 적용 기록이 아니다. `meal_completion_access.candidate.sql`은 별도 검토가 필요한 컬럼/정책 후보다. 신규 플래그는 기본 off이며 기존 runtime 키/예산을 보존한다. 재계산의 04:00 KST·최근 90일 및 선택 동의의 1년 주기는 사용자 확정이다. 실제 연결 JSON·가구 범위·감사/복구·설치를 검토한 뒤 활성화하며 [105번](../docs/03_실행가이드/105_식사알림_보고서_연결_검수.md#2026-12-10-잔여-기능-구현-후보)의 준비·실패 대응을 따른다.

**현재 OpenAI 예산(2026-12-09): 사용자 승인으로 `unlimited` 반영·재시작·실효값 확인. 비용·횟수 상한 없음, 누적 장부 유지. 상세는 아래 API-ENV-UNLIMITED-20261209를 따른다.**

**KPI-REC-DEADLINE-DEPLOY-02 · 추천 로컬 검사 지연 개선 운영 반영(2026-12-09)** — 상위 API-REC-DEADLINE-01~02, KPI-REC-DEADLINE-PROD-01. PR #159의 main `21589ad2af9b08ac488ac75a24cc609f7fea5a6e`를 `/opt/kini-b/releases/main-20261209-21589ad`로 전환했다. 같은 참여2명/30분/구매 허용에서 실추천3회201·메뉴3개,25.753/11.482/9.487초(가운데 식사유형 변경)를 확인했다. 로컬 검사3회→1회, 고정 처리 단계 안내를 적용했다. 서버Python493 passed/4 skipped·JS78 passed, 후보·DB gate·서버HTTPS/인증·설정/승인 범위 데이터 보존을 확인했다. PC 연결 손실로 PC 정적파일 전체 검사는 미통과이며 별도 관측을 남겼다. 모델/예산 한도/DB 권한/예약은 유지한다. 준비·실제/합성 구분·복구·남은 통신 검수는 [당일 지연 개선 기록](../docs/team-logs/2026-12-09/전다정.md#log-rec-deadline-20261209-01--운영-추천-지연-실측과-수정)을 따른다. 아래 기록은 각 시점 이력이다.

**KPI-INTEGRATE-DEPLOY-20261209-03 · 열린 PR 통합 운영 배포 완료** — 상위 LOG-INTEGRATE-DEPLOY-20261209-01, KPI-INTEGRATE-DEPLOY-20261209-01~02. 사용자 승인으로 #150을 최신 main과 충돌 해결·병합하고 `1d1dd2d375c8df4008508ea1a4c34d8e4d354c2a`를 `/opt/kini-b/releases/main-20261209-1d1dd2d`로 전환했다. #157 조회 지연 개선도 포함한다. 서버 격리 Python488 passed/4 skipped·JS78 passed, 읽기 전용 gate·후보·운영/PC HTTPS·정적6개·로그인/가구 경계·설정/승인 범위 데이터 보존 검사를 통과했다. 이전 b602793/venv·보호 복구본을 유지하며 DB/권한/환경/예산/예약 변경과 유료 모델 실호출은 없다. 실제 기기·운영 쓰기·추천 시간 초과의 실측 원인은 미검증이다. 준비·검사·실패 대응·복구는 [당일 통합 배포 기록](../docs/team-logs/2026-12-09/전다정.md#log-integrate-deploy-20261209-01--열린-pr과-브랜치-정리운영-배포)을 따른다. 아래 기록은 각 시점 이력이다.

**KPI-CINT-REMAIN-DEPLOY-20261209 · 명확한 복합·정정 발화 보완 운영 반영** — 상위 API-CINT-REMAIN-01~05, LOG-CINT-REMAIN-DEPLOY-20261209. PR #155 병합 main `b602793a8595368690703ee2e891c6d5cefdcab2`를 `/opt/kini-b/releases/main-20261209-b602793`로 전환했다. 서버 격리 Python505/3제외·JS102, 읽기 전용 gate·후보·운영/PC HTTPS·정적6개·인증/가구 경계·설정/데이터 보존 검수를 통과했다. 서버에서 제외한 PostgreSQL3개는 별도 일회용 DB에서3개 통과했으며 운영 쓰기 검수와 구분한다. 기존65a372a/venv·복구본을 보존했고 DB·환경·예산·예약·모델 설정 변경/유료 AI 호출은 없다. 실제/합성 범위·A13 및 모델 품질 한계·복구는 [당일 후속 기록](../docs/team-logs/2026-12-09/전다정.md#log-cint-remain-deploy-20261209--잔여-보완-운영-반영android-일괄-검수표)을 따른다. Android 실제 결과는 아직 미수신이며 [일괄 검수표](../docs/03_실행가이드/69_시연_및_검수.md#qa-android-batch-20261209--android-한-번에-검수하기)를 사용한다.

**KPI-CINT-DEPLOY-20261209 · 음성 조리 안정화 운영 배포 완료(2026-12-09)** — 상위 API-DEPLOY-GUIDE-001~002, API-CINT-STABILITY-01~04. 사용자 요청으로 [PR #153](https://github.com/Dajeong0315/KINI/pull/153)을 검사·충돌 확인 후 병합한 main `65a372a50767668cf946a8134ba6404e64b6e656`을 `/opt/kini-b/releases/main-20261209-65a372a`로 전환했다. 서버 격리 Python488 passed/3 skipped·JS102 passed, 읽기 전용 DB gate·후보·운영/PC HTTPS 화면·정적6개·로그인/가구 경계·보존 검증을 통과했다. 업무 DB/환경/예산/예약 변경·유료 AI 호출은 없었다. 실제 기기 및 A13 자동 수량 추출 한계는 남는다. 기존 release와 venv를 보존하고 복구 dry-run을 확인했다. 준비·실패 대응·실제/합성 범위·한계·복구 명령은 [12월9일 배포 기록](../docs/team-logs/2026-12-09/전다정.md)을 따른다. 아래 배포 기록은 각 시점 이력이다.

**KPI-DEPLOY-MAIN-6AEEA3F-01 · 통합 main 운영 배포 완료(2026-12-08)** — 상위 KPI-BRANCH-INTEGRATE-01~04, KPI-STORAGE-01. 사용자 요청으로 열린 브랜치 통합 PR #147의 main `6aeea3f0adfd97935930fe7ca025ed1acae2bf39`을 `/opt/kini-b/releases/main-20261208-6aeea3f`로 전환했다. 로컬/서버 Python279 passed·3 skipped, JS97 passed, 로컬 Chrome8 passed; 읽기 전용 DB gate·후보·운영 HTTPS 화면/정적6개·로그인/가구 경계·보호 설정/환경 및 승인 범위 데이터 보존 검사를 통과했다. 기존 call-limit release와 복구본을 보존했고 운영 DB 쓰기·migration·유료 AI 호출·환경/예산/예약 변경은 하지 않았다. 실제 기기 음성·운영 쓰기/추천 품질은 미검증이다. 준비·성공·실패 이력·보존 범위·복구는 [당일 배포 기록](../docs/04_작업기록/104_운영배포_검증기록_2026-12-08.md#kpi-deploy-main-6aeea3f-01--열린-브랜치-통합-main-운영-배포)을 따른다. 아래 기록은 각 시점 이력이다.

**KPI-DEPLOY-MAIN-20261208-02 · main 63affe5 운영 반영 완료** — 상위: API-DEPLOY-GUIDE-001~002, KPI-CINT-INTEGRATE-20261208. 사용자의 현재 main 배포 요청으로 `63affe5cac169bd46ecce82e2807f55ed67d6fc6`을 `/opt/kini-b/releases/main-20261208-63affe5`로 실제 전환했다. 서버 격리 합성 Python391 passed/1 skipped·추가7 passed·JS91 passed, 읽기 전용 DB gate·5102 후보 후 kini-b active/running·NRestarts0·HTTPS live/ready·화면200·정적6개 바이트 일치·인증/가구 경계를 확인했다. 기존 환경·DB·예산·삭제 예약을 보존했다. **운영에 이미 있던 KINI_COOKING_LOCAL_AI=1·Qwen2.5 3B를 그대로 유지**했으므로 코드의 기본0과 운영의 실제 활성값을 구분한다. 신규 문맥 LLM의 운영 정확도는 검증하지 않았고 timeout/근거 거부·재질문이 대체 동작이다. 이전 release와 보호 백업·dry-run rollback을 보존했다. 상세·복구·미검증은 [당일 배포 기록의 후속 배포](../docs/04_작업기록/104_운영배포_검증기록_2026-12-08.md#kpi-deploy-20261208-06--현재-main-63affe5-후속-운영-배포)를 따른다. 아래 다른 release 기록은 해당 시점 이력이다.

**KPI-DEPLOY-GUIDE-022 · 2026-12-08 운영 배포 완료** — 상위 API-DEPLOY-GUIDE-001~002, KPI-INTEGRATE-01~05. 최신 main `6452da2962d00c8dd06c52d5f9ab6ad788dbb267`을 `/opt/kini-b/releases/main-20261208-6452da2`로 실제 전환했다. 기존 flowfix release·보호 설정·SQLite/예산 복구본을 보존하고 540개 소스 해시·lock·pip check, Linux 합성 Python 266 passed/1 skipped·JS 64 passed, 읽기 전용 DB gate와 5102 후보 검증 후 활성화했다. kini-b active/running·HTTPS live/ready/PC·모바일·냉장고 경로 200, cooking_review.js 포함 정적 파일 5개 바이트 일치, 정상 로그인/읽기 200·무효 인증 401·가구 경계 403을 확인했다. 인증서 검증·보호 설정·유효 환경·로컬 SQLite 해시와 조회 가능한 승인 가구 데이터를 유지했다. DB 쓰기·권한·예산·삭제 예약·초기화 SQL은 변경하지 않았다. 물리 기기 음성·실제 PostgreSQL 쓰기는 미검증이다. 상세 보존 범위·서버 증거·복구 명령은 [당일 배포 기록](../docs/04_작업기록/104_운영배포_검증기록_2026-12-08.md)을 따른다. 아래 이전 current·미배포 설명은 당시 이력이다.

**KPI-DEPLOY-PORTION-01 · 인분·예상 중량 표시 코드(2026-12-07)** — 상위: API-LGK-PORTION-01 / SCR-PORTION-01. DB에는 표시용 중량 JSON 1,385건이 반영됐고 신규 SQL 마이그레이션은 필요 없다. API 어댑터와 `app/static/app.js`를 함께 배포해야 목록·상세·추천에 표시된다. 실제 서비스 재배포는 이번 변경의 검증 범위 밖이며 배포 후 인증된 레시피 상세의 `estimated_weight_per_serving_g` 응답과 모바일·냉장고 화면의 예상 중량 문구를 확인한다. 영양값은 이 예측 g로 환산하지 않는다. 복구는 [중량 보완 복구 SQL](lg-kini-greenfield/recipe_portion_weight_rollback.sql)을 선택적으로 사용하며 이후 변경된 행은 건너뛴다.

**KPI-DEPLOY-GUIDE-021 · 음성·주재료 수정 최신 main 운영 배포(2026-12-04)** — 상위: KPI-DEPLOY-GUIDE-020, 50번 API-REC-16, 69번 KPI-QA-USER-016~017. 사용자 승인으로 PR #122를 셀프 리뷰하고 최신 main0baf4bd 포함·충돌 없음·기존 검사 결과를 확인한 뒤 병합했다. 병합 main `c4d6b07f5b8bbc3edbf54c043a931abf68f8aec7`의 app·deploy/api·scripts·tests·modules·requirements를 git archive로 준비했다. 실제 .env·원본 자료·사용자 음성은 포함하지 않았다. SHA256은 `7ae8e02a4bad51f7462d760fd43dfd042c1c3694806f3fa9300ef7206031d77e`다.

별도 release `/opt/kini-b/releases/lg-kini-20261204-c4d6b07`에서 Linux 관련 Python191개·실제 verify-full 읽기 전용 DB gate가 통과했다. 기존0869ad6과 잠금 의존성 일치를 확인하고 불변 venv 링크를 재사용했다. 별도5102 후보의 ready·live·모바일·냉장고·JS/CSS·재료 이름 스크립트·브로콜리 이미지200와 바이트 일치, 비인증401·로컬 전용 /voice-test 운영404를 확인하고 후보를 종료했다. 보호 파일 해시와 이전 active current를 재대조한 뒤 원자 전환·서비스 재시작을 수행했다. kini-b active·운영 ready·MemoryMax2GB 및 보호 설정 유지 확인. 운영 HTTPS 화면·정적 파일200와 release 바이트 일치, 정상 로그인·쿠키 복원·본인 가구/구성원/재고/자료 상태/식사 조회200, 다른 가구403·무인증/무효 bearer401을 확인했다. PC HTTPS 모바일200도 인증서 검증을 유지해 확인했다.

실제 LG_KINI·lg_kini_v2·kini_private·seed0·real/LangChain/Ollama와 기존 세션 키·제한 예산을 유지했다. 기존 원장은 배포 전후125회·예약USD0.1563261로 동일하다(limited150회·총USD0.25, 잔여25회·USD0.0936739). 지난123회 이후 증가분은 이번 배포 호출로 계산하지 않는다. 업무 데이터 쓰기·실제 추천·유료 AI·로그아웃·마이그레이션·GRANT·대화 DB 설계 적용은 하지 않았다. 96번 대화 DB는 참조 설계이며 운영 저장 API 연결 완료로 표시하지 않는다.

이전 active0869ad6과 보호 설정 사본·manifest·activation-result.json·기본 dry-run rollback.py는 `/var/backups/kini-b/lg-kini-20261204-c4d6b07`에 보존했다. `rollback.py --apply` 때만 이전 active release로 복구하며 DB·예산은 되돌리지 않는다. venv 체인 c4d6b07→0869ad6→5b65095→b47ef62→05ca48f의 이전 release를 삭제하지 않는다. Android 실제 발화·주재료 추천 품질·음성 안내 재검수는 **미실행**이며, 이전18개 녹음 보정 검사는 독립 정확도나 운영 Android 전체 통과를 뜻하지 않는다.

**KPI-DEPLOY-GUIDE-020 · 재료·영양 조건 누적 수정 운영 반영(2026-12-04)** — 상위: KPI-DEPLOY-GUIDE-019, 50번 API-REC-12, 69번 KPI-QA-USER-005~006. 사용자 순차 진행 지시로 PR #116을 셀프 리뷰·최신 main 충돌 없음·로컬 Python98개/JS45개 통과 확인 후 병합했다. 병합 소스0869ad6을 git archive로 준비하고 실제 .env·원본 자료 미포함과 SHA256을 확인했다. 현재 current는 `/opt/kini-b/releases/lg-kini-20261204-0869ad6`, kini-b active/running·MemoryMax2GB다. 원래 real/LangChain/Ollama·lg_kini_v2·기존 보호 설정과 세션 키를 유지했다.

기존 의존성 잠금 일치를 확인하고 이전5b65095의 불변 venv를 링크로 재사용했다. Linux 관련 Python118개와 verify-full 읽기 전용 DB gate가 통과했다. 로컬98개와 Linux118개는 범위가 겹치므로 합산하지 않는다. 별도5102 후보에서 ready·live·모바일·냉장고·정적 파일200, 정적 파일 바이트 일치·비인증401·로컬 전용 /voice-test의 운영404를 확인하고 후보를 종료했다. 보호 설정 해시·기존 active current를 재대조한 뒤 원자 전환·서비스 재시작과 운영 ready를 확인했다. HTTPS의 live·모바일·냉장고·정적 파일200 및 파일 일치, 정상 로그인·쿠키 복원·본인 가구/구성원/재고/자료 상태/식사 조회200, 불일치 가구403·무인증/무효 bearer401을 확인했다. PC에서도 /mobile?voice_test=1을 TLS 검증 유지 상태로200 확인했다. ready는 배포 점검에서만 호출했으며 사용자 Android 검수 중 반복 호출하지 않는다.

배포 전후 기존 OpenAI 원장은123회·예약USD0.1518707로 동일했다(limited150회·총USD0.25, 잔여27회·USD0.0981293). 이전119회 기록 이후 증가분을 이번 배포 호출로 계산하지 않는다. DB 업무 데이터 쓰기·추천 실행·로그아웃·유료 AI 호출·마이그레이션·권한 변경은 하지 않았다. 이전 active5b65095·보호 설정 사본·manifest·activation-result.json·rollback.py는 `/var/backups/kini-b/lg-kini-20261204-0869ad6`에 보존했다. rollback.py는 기본 dry-run이며 --apply에서만 이전 current와 active 서비스를 복구한다. DB·사용 원장은 되돌리지 않는다. venv 연결0869ad6→5b65095→b47ef62→05ca48f의 이전 release를 삭제하지 않는다. 수정 후 Android 실기는 미실행이며 기존 반복 질문 실패를 해결 완료로 표시하지 않는다. 아래 이전 current·검수 대기 설명은 각 시점의 이력이다.

**KPI-DEPLOY-GUIDE-019 · 최신 UX/UI 운영 반영 완료(2026-12-04)** — 상위: KPI-DEPLOY-GUIDE-018. 현재 운영 current는 `/opt/kini-b/releases/lg-kini-20261204-5b65095`, kini-b는 active다. 최신 main78c6534를 포함한 통합 커밋5b65095를 별도 release로 설치했다. 서버에서도 관련 Python99개와 verify-full 읽기 전용 DB gate가 통과했다. 런타임 venv는 변경하지 않고 검사 도구만 별도 임시 경로에 준비했다. 기존 불변 venv는 b47ef62→05ca48f 링크를 통해 재사용하므로 두 이전 release를 삭제하면 안 된다.

5102 후보의 ready·화면·정적 파일 점검 후 current를 원자 전환했다. 실제 운영 ready와 HTTPS live·모바일·냉장고200, JS/CSS4개와 release 파일의 바이트 일치를 확인했다. 보호 runtime·서비스·drop-in 해시와 MemoryMax2GB를 유지했다. 정상 로그인·쿠키 복원·본인 가구/구성원/재고/자료 상태/식사 조회200, 불일치 가구403, 무인증·무효 bearer401을 확인했다. 실제 DB 데이터 쓰기·유료 추천·로그아웃 요청은 하지 않았고 기존 원장은 검수 전후119회·예약USD0.1454424로 같았다. 이전117회 기록 이후 다른 검수에서 늘어난 수치를 이번 배포 호출로 계산하지 않는다.

이전 active b47ef62와 보호 설정 사본·manifest·rollback.py·activation-result.json은 `/var/backups/kini-b/lg-kini-20261204-5b65095`에 보존한다. rollback.py는 기본 사전 점검이며 `--apply` 때만 이전 current와 active 서비스로 복구한다. DB·예산 원장을 되돌리지 않는다. 서버의 자체 MagicDNS 문제는 HTTPS 검사 프로세스에서만 기존 자기 Tailscale IP로 해석했고 원래 호스트명·TLS/SNI 검증을 유지했다. Android 실기 재검수는 별도 세션에서 이어가며 이번 합성/HTTPS 검증으로 대신하지 않는다. 아래 이전 current·inactive·배포 대기 설명은 각 시점의 이력이다.

**KPI-DEPLOY-GUIDE-018 · 최신 UX/UI 통합(2026-12-04)** — 상위: KPI-DEPLOY-GUIDE-017, PR #115·#105. 사용자가 main78c6534와의 충돌 양쪽을 확인하고 기능·검사 모두 보존하는 안을 승인했다. app.js는 인식 문장 보존과 AudioPlaybackError 안내를 함께 유지하며, 음성 검사는 Android 재생 복구 3개와 main의 인식 문장 전달 2개를 모두 보존했다. JS API/음성45개, Python 관련99개 및 기기 경로5개, Chrome 화면26개와 병합 지점 추가 화면1개를 확인했다. 추가 화면 검사는 인식 문장·기존 메뉴가 오디오 오류 뒤에도 남는지 확인한다. 합성 브라우저 검사이며 Android 실기 결과를 대신하지 않는다.

운영은 app.b_runtime:create_app()·lg_kini_v2를 유지하고 로컬 미리보기와 서명 방식을 합치지 않는다. main의 /voice-test는 로컬 app.main 전용이며 운영에 새 업로드 경로를 공개하지 않는다. 운영에서도 /mobile?voice_test=1로 인식 문장을 화면에서 확인할 수 있고 원문을 서버 로그·파일로 저장하지 않는다. 기존 조건 해석 빠른 문법·Android 오디오 재개·예산과 DB 범위를 유지한다. 이 항목 작성 시 통합 소스 배포는 대기 상태이며, 실제 전환 결과는 후속 기록으로 구분한다. 다른 세션이 작성 중인 69번 실기 결과는 이번 통합 커밋에 포함하지 않는다.

유형: 운영 절차 · 대상: 서버 배포 담당자 · 관리 역할: 배포 PR 담당 · 확인: 2026-12-04
검증 범위: 새 DB gate·보호 환경·복구 준비, 후보 검수와 운영 전환, 운영 5101·기존 HTTPS live/ready·화면·비인증 접근. 실제 계정·가구 행 격리·DB 쓰기·유료 AI·Android 검수는 미완료.

**당시 상태(2026-12-04 10:58 KST):** 추가 접근 허용 후 운영 kini_app의 BYPASSRLS=true가 확인되어 DB gate가 restricted_runtime_role_required로 실패했다. 서비스는 inactive로 중지했으며 새 release·환경·current·복구본은 유지했다. 이 시점의 전환·건강성 성공은 권한 변경 전의 검증 이력이다. 이후 복구·재배포와 현재 운영 상태는 위 KPI-DEPLOY-GUIDE-019를 따른다.

**API-DEPLOY-GUIDE-001 · 근거:** 기존 배포 안내·systemd·installer·Gunicorn을 정리한다. 배포 절차는 이 파일, 변수·보호 경로는 [66번](../docs/03_실행가이드/66_environment.md), 당시 전환·측정은 [검증 기록](../docs/04_작업기록/81_배포_통합_검증기록.md)과 [초기 도입 이력](../docs/04_작업기록/92_초기_시연_및_배포계획_이력.md#history-deploy)을 따른다.

## 준비 조건

승인된 Linux 서버·검토한 release·Python 환경·DB·모델을 확인한다. 배포 자산은 deploy/api/다. 기존 서비스명 kini-b와 /opt/kini-b·/etc/kini-b·/var/lib/kini-b 경로를 유지한다. 실제 환경 파일을 저장소로 가져오지 않는다.

DB 변경·마이그레이션·실데이터 이전은 별도 검토한 작업으로 실행한다. installer가 이를 자동 수행하지 않는다. 운영 DB에서 TRUNCATE 통합 테스트를 실행하지 않는다.

**API-DEPLOY-ROOT-1215 · 상위 API-DEPLOY-GUIDE-001.** 배포 루트에는 이 안내 문서만 둔다. 운영 API 실행 자산은 `deploy/api/`, LG_KINI DB 변경 SQL은 `deploy/lg-kini-greenfield/`, 네트워크 설정은 `deploy/network/`을 따른다. 선택적 로컬 Redis 설정은 `deploy/local/compose.redis.yaml`에 있다. 이전 A/단계별 구성인 `kini.service`, 루트 `requirements.txt`, `kini_private_setup.sql`, `step3_app_grant.sql`, `step6_app_migration.sql`은 현재 배포 경로에서 참조되지 않아 제거했다. 시연 참조 SQL은 운영 설치물이 아닌 테스트 입력으로 `tests/sql/step2_demo_references.sql`에 보관한다. 과거 적용 사실과 명령은 작업 기록의 당시 조건으로 읽고, 현재 서버에 재실행하지 않는다.

**API-DEPLOY-GUIDE-002 · LG_KINI 새 계약 전환** — 상위: API-DEPLOY-GUIDE-001, [환경 설정](../docs/03_실행가이드/66_environment.md)의 API-ENV-002, [검증 기록](../docs/02_기술문서/50_실제_DB_가족맞춤추천_연결_2026-12-01.md)의 API-REC-05~06·KPI-REC-07. 새 프로젝트 rgmtyjsmojsfqzdzawvu는 `KINI_DB_CONTRACT=lg_kini_v2`를 명시해야 한다. 제한된 기존 앱 역할·`verify-full` TLS와 CA·`KINI_DB_SCHEMA=kini_private`·seed 비활성을 준비하고 `python scripts/check_server_db.py`의 읽기 전용 검사를 먼저 통과한다. 구 계약 마이그레이션을 새 DB에 실행하거나 관리자 역할로 권한 검사를 우회하지 않는다. `KINI_SESSION_SECRET`은 보호된 서버 환경에서 32자 이상으로 준비한다. 실제 추천은 승인된 real 모드와 LangChain·로컬 Ollama·외부 호출 예산을 요구하며 기존 절차의 외부 AI 승인 범위를 유지한다.

로컬 음성은 이 release의 Linux 잠금 파일에 Whisper·Piper를 포함한다. 공개 모델 파일을 별도로 준비하고 `LOCAL_STT_MODEL_DIR`·`LOCAL_TTS_MODEL_DIR`를 지정한다. `KINI_PERSISTENT_SPEECH=1`이면 메모리 모델을 재사용하며 인증·요청 크기·작업자 시간 제한은 유지한다. STT/TTS 사용자 원문을 파일이나 외부 음성 서비스로 보내지 않는다. 모델 준비만으로 실제 마이크 검수를 완료한 것으로 보지 않는다.

**KPI-DEPLOY-GUIDE-002 · 2026-12-03 준비 검증** — 상위: API-DEPLOY-GUIDE-002. 운영과 분리한 Linux 환경에서 관련 합성 검사 328개와 의존성 검사, 로컬 음성 모델 로딩·메모리 WAV 생성을 확인했다. 새 DB의 기존 kini_app 역할은 조회했지만 입력된 비밀번호 인증은 거부되어 사용자 확인을 다음 날로 미뤘다. 운영 환경·current 링크·서비스·실제 앱은 전환하지 않았다. DB 스키마·데이터·권한도 변경하지 않았다. 다음 전환에서는 비밀번호 확인→읽기 전용 gate→release·보호 환경 백업/설치→ready·인증 범위 확인→기기 검수 순서를 따른다.

## 새 release 설치

**KPI-DEPLOY-GUIDE-006 · 2026-12-04 운영 전환과 건강성 검수** — 상위: KPI-DEPLOY-GUIDE-005, KPI-DEPLOY-GUIDE-004. 사용자의 다음 단계 진행 지시에 따라 10:26(KST) 운영 전환을 수행했다. 복구 manifest의 보호 파일 6개 해시·기존 current·inactive 상태, 후보 환경 해시와 archive의 소스 파일 630개를 대조하고, 후보 설정으로 새 DB 읽기 전용 gate를 다시 통과한 뒤 적용했다. `/etc/kini-b/runtime.env`를 후보로 원자 교체하면서 기존 보호 권한을 유지했고, `90-lg-kini-release.conf`를 설치해 기존 drop-in 뒤에서 EnvironmentFile을 단일 runtime.env로 재지정했다. 기존 3개 파일의 effective 값은 준비 단계에서 합쳐 보존했다. ExecStart는 current/.venv의 Gunicorn·deploy/api/gunicorn.conf.py를 사용한다. current는 `/opt/kini-b/releases/lg-kini-20261204-404469e0b994`로 원자 전환하고 kini-b를 시작했다.

운영 loopback 5101에서 live/ready 200, 웹·모바일·냉장고 200과 lg_kini_v2 표식, 비인증 구성원·가구 접근 401을 확인했다. 기존 HTTPS 프록시(8443→5101)는 변경하지 않았으며 사용자 PC에서도 인증서 검증을 유지한 HTTPS로 live/ready·모바일·냉장고 200과 비인증 구성원 401을 확인했다. 실행 중인 main process의 환경을 비밀값 없이 대조해 새 DB의 기존 kini_app·verify-full TLS, lg_kini_v2·real·LangChain, 32자 이상 세션 키, persistent speech와 누적 150회·총 $0.25를 확인했다.

준비 manifest는 prepared_only=false, deployed=true, live_db_reconnected=true로 갱신했고 activation-result.json에 전환 결과를 보관한다. 원래 quantity release·보호 설정 복구본은 `/var/backups/kini-b/lg-kini-20261204-404469e0b994`에 유지한다. 복구는 해당 rollback.py의 `--apply` 절차이며 원래 서비스 상태가 inactive였으므로 복구 시 자동 시작하지 않는다. DB·예산 원장을 되돌리는 절차가 아니다.

**아직 미검증:** 사용자는 기존 LG_KINI 앱 가구 계정 정보를 확인 중이므로 실제 로그인·본인 가구 조회·다른 가구 접근 차단은 수행하지 않았다. 앱 계정과 DB의 kini_app 계정을 혼용하거나 새 계정을 만들지 않았다. 검수에서 DB 쓰기·유료 AI 호출·스키마/데이터/역할/권한 변경은 하지 않았다. 실제 추천·식사 저장·동시성·Android 마이크/반향/말 끊기 검수는 남아 있다. 운영 전환·건강성 성공과 사용자 흐름 검수 완료를 구분한다.

**KPI-DEPLOY-GUIDE-007 · 계정 확인·로그인 거부 경로** — 상위: KPI-DEPLOY-GUIDE-006, 50번 KPI-REC-14. 운영 앱 역할의 로그인 범위 없는 계정 조회는 RLS로 0건이었으며 전체 계정 부재로 해석하지 않는다. 정상 자격 증명 없이 세션을 만들거나 DB 역할을 바꾸지 않았다. 비인증 API 5개·무효 bearer는 401, 로그인 필수 항목 오류 3개는 400, 존재하지 않는 무작위 계정 1회는 401로 거부하고 토큰·세션 cookie를 발급하지 않음을 확인했다. 기존 앱 login_name·정상 자격 증명 확인 전까지 성공 로그인·가구별 데이터 조회 검수는 보류한다. 계정 생성·초기화·DB 쓰기·유료 호출은 하지 않았다.

**KPI-DEPLOY-GUIDE-008 · 운영 역할의 RLS 우회 설정 감지** — 상위: KPI-DEPLOY-GUIDE-007, API-DEPLOY-GUIDE-002. 사용자가 추가 접근 허용을 알린 뒤 READ ONLY 조회에서 활성 기존 앱 계정 2개가 보였고 운영 kini_app의 rolsuper=false·rolbypassrls=true를 확인했다. gate를 재실행해 restricted_runtime_role_required 실패를 확인한 뒤 운영 선행 조건을 유지하기 위해 kini-b를 중지했다. DB 역할·권한은 이 작업에서 바꾸지 않았고 이전 DB로 자동 대체하지 않았다. 별도 관리용 읽기 접근과 기존 계정 자격 증명을 확인하되 운영 앱 역할은 NOBYPASSRLS이어야 한다. 실제 계정명·비밀번호·해시는 저장소에 기록하지 않는다. 상세 이력은 50번 KPI-REC-15를 따른다.

**KPI-DEPLOY-GUIDE-009 · 보호된 기존 자격 증명으로 분리 검수** — 상위: KPI-DEPLOY-GUIDE-008, 50번 KPI-REC-16. 계정 생성 스크립트가 지정한 서버 보호 파일 `/etc/kini-b/step2-demo.json`(0600)에 선택한 기존 검수 계정의 자격 증명이 있음을 확인했다. 생성 스크립트는 실행하지 않았으며 기존 파일의 비밀번호로 정상 로그인에 성공했다. 사용자 요청에 따라 RLS 복구를 제한 검수 기간의 보류 항목으로 두고, 운영 서비스·gate를 변경하지 않은 별도 프로세스의 내부 API 테스트 클라이언트로 검수했다. DB 연결은 READ ONLY와 SELECT/SET 필터를 적용했다.

비밀번호 로그인·세션 복원·가구·구성원·재고·식사·영양·자료 상태 조회가 200이었다. 구성원 4명·재고 17개를 확인했고 실제 다른 가구 ID를 지정한 가구·구성원·query scope 3개 요청은 403, 무효 토큰은 401이었다. 이는 앱 접근 제어 검수이며 현재 BYPASSRLS 역할의 DB 행 격리 검증은 아니다. 운영 HTTPS 서비스를 다시 시작하지 않았고 DB 쓰기·로그아웃·유료 호출·비밀번호 초기화·계정 생성은 하지 않았다. 프로필의 알레르기 미확인 상태를 임의로 변경하지 않았으며 실제 추천·저장 검수는 승인 범위 확인 후 진행한다.

**KPI-DEPLOY-GUIDE-010 · 승인된 프로필 수정과 문구 배포 대기** — 상위: KPI-DEPLOY-GUIDE-009, 50번 API-REC-08·KPI-REC-17. 이후 사용자가 지정한 검수 가구 4명의 알레르기 수정을 명시 승인해 정상 인증된 앱 API로 반영했다. 아이 1명은 지정 알레르기 등록, 나머지 3명은 없음 확인이며 다른 프로필 값은 보존됐다. 추천·식사 저장·재고 수정·유료 호출은 하지 않았다. 안내와 가족 화면의 none/unknown 표시 소스·회귀 검사는 완료했지만 기존 404469e 운영 release는 수정하지 않았다. 서비스 재개 시 이 문구 변경을 포함한 검토 소스를 새 release로 준비해야 한다. RLS 복구·운영 HTTPS·기기 검수는 별도 보류 사항이다.

**KPI-DEPLOY-GUIDE-005 · 2026-12-04 release·환경·복구 준비** — 상위: KPI-DEPLOY-GUIDE-004, API-DEPLOY-GUIDE-003. 검토 소스 404469e0b994314fc8f9bb133d481216ce06fecc를 git archive로 묶고 실제 .env·원본 보고서가 포함되지 않았음을 확인했다. `/opt/kini-b/releases/lg-kini-20261204-404469e0b994`에 별도 venv를 만들고 Linux 잠금 의존성 64개 일치와 pip check를 확인했다. 공개 음성 모델은 서비스 계정이 읽을 수 있는 `/opt/kini-b/models/lg-kini-20261203`에 복사했으며 원본 준비 모델은 유지했다.

| 준비물 | 서버 경로·검증 범위 |
| --- | --- |
| 설정 후보 | `/etc/kini-b/candidates/lg-kini-20261204-404469e0b994/runtime.env` — 기존 3개 환경 파일의 effective 값을 보존하고 새 DB·세션 키·음성 경로를 반영. root:kini-b 0640, 부모 0750 |
| 서비스 override 후보 | 같은 후보 폴더의 `90-lg-kini-release.conf` — 기존 drop-in 뒤에 EnvironmentFile과 ExecStart를 재지정하여 current/.venv와 deploy/api/gunicorn.conf.py 사용. 아직 설치하지 않음 |
| 복구본 | `/var/backups/kini-b/lg-kini-20261204-404469e0b994` — 기존 환경·unit·drop-in 6개 보호 파일과 해시, 이전 current·서비스 상태 보존 |
| 복구 점검 | 위 복구 폴더의 `rollback.py` — 인자 없이 입력·경로 사전 점검, `--apply`일 때만 복구. DB·예산 원장은 복구 대상이 아님. 실제 복구는 실행하지 않음 |
| 준비 상태 | `/var/tmp/kini-lg-prod-20261204-404469e0b994/prepared-release.json` — prepared_only=true, deployed=false, live_db_reconnected=false |

서비스 계정·MemoryMax=1G·TasksMax=64와 기존 보호 설정을 적용한 별도 transient unit에서 후보를 점검했다. loopback 5102의 실제 Gunicorn·deploy/api 실행으로 live/ready 200(ready 단일 검사 약 2.87초), 웹·모바일·냉장고 200과 새 계약 표식, 비인증 구성원·가구 접근 401을 확인하고 검수 unit을 종료했다. unit 문법 검증과 복구 스크립트 사전 점검도 통과했다. 별도 서비스 계정 검사에서 Whisper 로딩 약 1.10초와 Piper 메모리 WAV 생성 약 0.38초를 확인했다. 사용자 발화 종단 성능을 뜻하지 않으며 실제 음성 파일·DB 테스트 행을 만들지 않았다.

기존 외부 AI 원장은 누적 112회·예약 비용 $0.1305870으로 현재 100회 한도를 넘었다. 사용자의 명시 승인으로 **후보 설정만 누적 150회·총 $0.25**로 준비했다(확인 당시 잔여 38회·$0.1194130). 기존 원장·키·모델·real 모드·LangChain·Ollama·외부 승인 설정은 유지했고 유료 호출은 하지 않았다. 환경값은 서버 밖이나 Git으로 가져오지 않았다.

**운영 전환은 하지 않았다.** 기존 환경·서비스·drop-in 6개 파일 해시, current의 quantity-20261202-63d02c2e4286 대상과 kini-b inactive 상태가 유지됨을 확인했다. 전환 직전에 복구 manifest와 현재 파일 해시를 다시 대조하고 override·runtime.env·current를 반영한 뒤 운영 5101의 live/ready·실제 로그인·가구 범위를 검수한다. 후보 검수 성공은 운영 배포·실제 계정 인증·가구 행 격리·쓰기·OpenAI 실호출·Android 검수 완료가 아니다.

**KPI-DEPLOY-GUIDE-004 · 담당자 권한 반영 후 gate 통과** — 상위: API-DEPLOY-GUIDE-003, KPI-DEPLOY-GUIDE-003. 2026-12-04 DB 담당자 처리 완료 안내 후 새 LG_KINI의 기존 kini_app·Supabase CA verify-full TLS로 수정한 읽기 전용 gate가 통과했다. 운영 INSERT/UPDATE에 필요한 83개 컬럼 권한도 카탈로그 조회로 확인했고, 비공개 가구별 정책과 승인·활성 published 출처 정책을 대조했다. 이 작업은 DB 변경이나 실제 저장 요청을 하지 않았다. 상세 범위는 [50번](../docs/02_기술문서/50_실제_DB_가족맞춤추천_연결_2026-12-01.md)의 KPI-REC-11을 따른다. 앞선 권한 부족 기록은 담당자 반영 전 이력이다. 운영 환경·current·서비스·앱은 아직 전환하지 않았으며 실제 인증·행 격리·쓰기·기기 검수는 남아 있다.

**API-DEPLOY-GUIDE-003 · 운영 RLS 사전 조건** — 상위: API-DEPLOY-GUIDE-002, KPI-DEPLOY-GUIDE-003. 2026-12-04 권한·정책 대조에서 운영 어댑터의 트랜잭션별 가구 범위 전달 누락을 확인하고 코드에서 보완했다. 실제 pooler의 읽기 전용 current_setting 검사로 scope 제거·재적용을 확인했지만 실제 계정의 행 격리·쓰기 검증은 하지 않았다. 로그인/가구 범위 전달과 DB 담당자의 최소 권한·RLS 정책 검토를 모두 마친 뒤 gate와 실제 접근 범위를 확인해야 한다. 상세 검토 대상은 [50번 기술 기록](../docs/02_기술문서/50_실제_DB_가족맞춤추천_연결_2026-12-01.md)의 API-REC-07·TBL-REC-01·KPI-REC-10을 따른다. 이 작업에서 GRANT·정책·마이그레이션을 실행하거나 운영 서비스를 전환하지 않는다.

**KPI-DEPLOY-GUIDE-003 · 2026-12-04 실제 DB 읽기 전용 확인** — 상위: API-DEPLOY-GUIDE-002. 사용자가 보호 파일의 기존 kini_app 비밀번호를 갱신한 뒤 새 프로젝트 rgmtyjsmojsfqzdzawvu의 Session pooler에서 Supabase CA를 이용한 `verify-full` TLS와 kini_app 인증을 통과했다. 비밀번호는 SSH 표준입력으로 메모리에서만 전달했으며 서버 파일로 저장하지 않았다. `scripts/check_server_db.py`는 `InsufficientPrivilege`(42501)로 실패했다. 추가 메타데이터 조회에서 recommendations·cooking_sessions의 SELECT/INSERT/UPDATE, meals의 INSERT/UPDATE, accounts.settings의 SELECT, sources.registry·releases·evidence·source_records의 SELECT가 없음을 확인했다. 당시 accounts에는 일부 로그인 컬럼만 SELECT가 허용되어 gate와 운영 로그인 코드의 SELECT *도 실패했다. 이후 API-DEPLOY-GUIDE-003에서 필요한 컬럼만 조회하도록 보완했으나 settings 등 부족 권한은 남아 있다. 추가 확인 트랜잭션은 `SET TRANSACTION READ ONLY` 후 read_only=on을 확인했고 행 데이터는 조회하지 않았다. 스키마·데이터·역할·권한은 변경하지 않았다. gate 통과·실제 로그인·쓰기 검증·운영 전환 완료를 의미하지 않는다.

동일 날짜의 서버 조회에서 kini-b는 inactive, current는 `/opt/kini-b/releases/quantity-20261202-63d02c2e4286`, 운영 환경은 이전 DB 연결이었다. 서비스는 release 내부 `.venv`와 `deploy/b/gunicorn.conf.py`, runtime.env·cooking-local-ai.env·recommendations.env를 사용한다. 새 계약 값과 32자 이상 KINI_SESSION_SECRET은 준비되지 않았다. 준비 venv의 pip check는 통과했으며 Ollama는 active였다. 운영 파일·서비스·current·실제 앱 연결은 변경하지 않았다. 권한 조정은 현재 작업 범위에서 금지되어 있으며 DB 담당자의 별도 검토가 필요하다.

검토한 release 루트에서 다음을 실행한다. 적용 전 현재 서비스·환경·DB 상태를 확인한다.

```sh
sudo sh deploy/api/install.sh
```

installer는 전용 계정·venv·서비스·피드백 옵션을 준비한다. 환경 파일이 없을 때만 공통 예시를 보호된 경로에 복사하고 합성 DB·옵션 파일 경로를 설정한다. 기존 파일은 보존한다. 설치 완료는 DB·모델·계정 준비나 운영 전환 완료가 아니다.

합성 검증은 새 fixture를 사용한다. 운영 PostgreSQL 모드는 제한 역할·TLS·schema·migration 검사와 승인된 AI 모드·예산을 요구한다. 실제 키·승인 여부를 예시 값으로 채우지 않는다. 이전 release·환경을 보존한 뒤 검토한 release로 current를 전환한다.

## 시작과 성공 확인

```sh
sudo systemctl start kini-b
sudo systemctl is-active kini-b
curl --fail http://127.0.0.1:5101/health/live
curl --fail http://127.0.0.1:5101/health/ready
```

성공 기준은 프로세스 활성, live·ready 확인, 합성 계정의 인증·가구 격리·대표 조회다. live 200만으로 DB·모델 준비를 판단하지 않는다. ready 실패 시 환경·DB·모델 준비를 해결하고 재검사한다. 현재 Gunicorn 파일은 loopback 5101·1 worker·8 threads·timeout 40초다. 개별 AI/요청 제한과 같은 값으로 해석하지 않는다. 변경 시 소스 설정과 이 절을 함께 갱신한다.

원격 접근은 승인된 팀 네트워크·HTTPS 설정을 사용한다. 기존 Serve·프록시를 확인한 뒤 변경한다. 서버 검수가 끝나면 [69번 검수](../docs/03_실행가이드/69_시연_및_검수.md)를 수행한다. 모델 원문·헤더·토큰의 비기록 설정을 유지한다.

## 실패 시 중지·복구

```sh
sudo systemctl stop kini-b
```

이전 검증 release로 current를 되돌리고 시작·ready·인증 조회를 확인한다. DB schema를 이 절차로 자동 rollback하지 않는다. timeout·응답 유실이 생긴 쓰기는 기존 세션·요청의 저장 상태를 GET으로 확인한 뒤 재시도를 판단한다. 조리 완료를 새 요청으로 임의 재생성하지 않는다. DB 이름·함수와 연결된 복구는 해당 전환 기록을 따른다.

**KPI-DEPLOY-GUIDE-001 · 기록:** 배포/복구 release, 환경 변경 항목명, DB 이력, 점검 결과·실제/합성 범위를 남긴다. 비밀값은 기록하지 않는다.

**DEC-DEPLOY-GUIDE-001 · 사람이 결정해야 할 것:** 대상 서버·릴리스·DB 변경·권한·외부 AI 활성화는 배포 시 확인한다. 이번 문서 정리는 실제 설치·서버 재시작을 실행하지 않는다.

**KPI-DEPLOY-GUIDE-011 · 지정 계정 추천·조리 저장 검수** — 상위: KPI-DEPLOY-GUIDE-010, 50번 API-REC-09/10·KPI-REC-19. 2026-12-04 별도 서버 소스 851b7e8의 real 내부 API에서 Ollama·LangChain/OpenAI 추천 저장과 조리 생성·중복 방지·중량 수정·잘못된 수정 후 보존을 확인했다. 사용자 허용 범위는 지정 계정의 추천·조리 초안이며 재고·식사·평가·기존 기록은 보존했다. Linux 회귀 67개·JS 40개 통과, 별도 RLS DB 검사 2개 skipped. 기존 보호 runtime에서 OpenAI 예산 모드만 unlimited→limited로 맞추고 같은 원장·누적 150회·총 USD0.25를 보존했다. 변경 전 설정은 서버 root 전용으로 보존했다. 누적115회·예약 USD0.1367535이며 진단 실패 호출도 포함한다. current는 404469e, 서비스 inactive로 유지했다. 새 소스의 운영 설치·RLS/gate 재통과·HTTPS 정상 로그인·Android 검수는 미완료이며 준비/내부 검사 성공을 공개 운영 완료로 보고하지 않는다.

## API-DEPLOY-LG-002 · 권한 반영 후 읽기 전용 gate

상위: TBL-LG-KINI-02, API-REC-07(PR #105). 대상은 새 LG_KINI 운영 어댑터,
관리 역할은 DB 김재웅·앱 전환 담당자다. 2026-12-04 DB 권한·정책과 격리 SQL을 검증했다.
운영 앱 실행·쓰기 검증 날짜를 의미하지 않는다.

준비: [권한 적용 기록](../docs/02_기술문서/86_LG_KINI_DB_인수인계.md#tbl-lg-kini-02--운영-권한rls-보완-김재웅-2026-12-04)의
20261204005957 이력을 확인한다. 로그인명/계정 범위 전달과 accounts 7컬럼만 검사하는
PR #105 코드를 사용한다. 보완 전 main의 예전 SELECT * gate는 불필요한 계정 컬럼 권한을 요구하므로
DB 전체 SELECT 권한으로 맞추지 않는다.

실행: 보호된 기존 kini_app 연결·verify-full TLS와 KINI_DB_CONTRACT=lg_kini_v2 설정으로
`python scripts/check_server_db.py`를 실행한다. 성공은 status=ok와 contract=lg_kini_v2다.
다음으로 계정 로그인과 다른 가구 조회 차단을 확인한다. 별도 합성 PostgreSQL DML 검증과 실제 앱 쓰기는 구분한다.

실패 대응: 42501이면 해당 컬럼·호출 함수 권한을 확인하고, 0행이면 트랜잭션의 kini.login_name/
kini.account_id 설정과 RLS 조건을 확인한다. 쓰기 시 23514/23503이면 트리거·참조 계약 문제로 분리한다.
GRANT ALL, RLS 우회, 관리자 앱 연결로 gate를 통과시키지 않는다. 통과 전 운영 전환은 보류한다.

**KPI-DEPLOY-GUIDE-012 · RLS 우회 해제 후 gate 재통과** — 상위: KPI-DEPLOY-GUIDE-011, 50번 KPI-REC-20. 2026-12-04 사용자의 관리자 해결 지시로 LG_KINI SQL Editor에서 기존 kini_app에 NOBYPASSRLS만 적용했다. 서버 실제 역할 false와 CA verify-full 읽기 전용 gate status=ok를 확인했다. 본인 가구 정상 로그인/조회 200·무인증/무효 세션 401·불일치 가구 요청 403, DB의 무범위/본인 외 행 차단과 transaction-local 범위 제거·재적용도 확인했다. 다른 실제 계정 로그인·쓰기·HTTPS·Android 검수로 확대해 보고하지 않는다. current=404469e와 서비스 inactive를 유지했다. 최신 소스 운영 설치와 공개 경로 검수는 다음 단계다.

**KPI-DEPLOY-GUIDE-013 · 최신 운영 release 전환과 HTTPS 로그인 검수(2026-12-04)** — 상위: KPI-DEPLOY-GUIDE-012, 50번 KPI-REC-20, 사용자 운영 배포·로그인 검수 지시. 최신 main 7117dd7을 포함한 검토 커밋 05ca48f를 git archive로 배포했다. 실제 .env·원본 자료가 없는 것을 확인하고 `/opt/kini-b/releases/lg-kini-20261204-05ca48f`에 별도 venv를 만들었다. 잠금 의존성 63개 일치·pip check·CA verify-full 읽기 전용 DB gate 통과, 서비스 계정·운영 보호 조건을 적용한 별도 5102 preflight에서 live/ready와 웹·모바일·냉장고 화면 200·비인증 401을 확인한 뒤 종료했다.

전환 직전 current·inactive 상태와 보호 파일 해시를 재대조했다. `/var/backups/kini-b/lg-kini-20261204-05ca48f`에 기존 runtime·unit·drop-in·current 대상·원래 inactive 상태를 보호 보존했다. rollback.py는 기본 사전 점검만 하며 --apply 때만 기존 release·파일·중지 상태로 복구한다. DB·역할·사용 원장은 복구하지 않는다. 사전 점검 통과 후 current를 새 release로 원자 전환하고 kini-b를 시작했다. 기존 단일 runtime.env와 current/.venv·deploy/api override, CA·DB 연결·세션 키·real·LangChain·Ollama·limited 150회/총 USD0.25·음성 모델 설정은 유지했다. 실행 프로세스의 보호 값 일치와 기존 설정/서비스 파일 해시 보존을 확인했다.

**실제 운영 반영 완료:** kini-b active, current=lg-kini-20261204-05ca48f. 운영 5101과 기존 tailnet HTTPS에서 live/ready 200, 웹·모바일·냉장고 200을 확인했다. 정상 비밀번호 로그인 200, Secure·HttpOnly·SameSite=Strict 쿠키 및 세션 복원 200, 본인 가구·구성원·재고·식사·자료 상태 GET 200, 잘못된 비밀번호·무인증·무효 bearer 401, 임의 불일치 가구 및 query 범위 요청 403을 확인했다. Windows PC에서도 같은 HTTPS 이름으로 live 200을 확인했다. 서버는 자신의 MagicDNS 이름을 해석하지 못해 검수 프로세스에서만 해당 이름을 기존 자기 Tailscale IP로 해석했고 원래 이름의 TLS/SNI·인증서 검증을 유지했다. 시스템 DNS·Serve·포트 공개 설정은 변경하지 않았다.

검수 전후 지정 계정의 모든 조회 가능한 행 해시가 동일했고 추천/조리/재고/식사/평가 쓰기 요청·로그아웃·유료 AI 호출은 하지 않았다. 원장은 누적115회·예약 USD0.1367535로 동일했다. 운영 소스는 최종 병합 코드 2a0b1e0과 동일한 코드이며 해당 Linux 회귀 81개 통과·전용 RLS 2개 skipped, 선행 JS 40개 통과 결과를 유지한다. Android 마이크·반향·안내 중 끊기·음성 확인 재추천 및 운영 HTTPS에서의 추천/조리 저장 재검수는 이번 로그인 검사에 포함되지 않는다. 활성 상태·검수 결과는 서버 `/var/tmp/kini-deploy-05ca48f/activation-result.json`·https-verification.json(보호 파일)에 보존했다.

**KPI-DEPLOY-GUIDE-014 · 운영 브라우저 로그인 폼 검수** — 상위: KPI-DEPLOY-GUIDE-013, 69번 KPI-QA-BROWSER-001. 2026-12-04 실제 Windows Chrome의 운영 /mobile 로그인 폼으로 빈 입력 차단·잘못된 비밀번호 안내·정상 로그인 후 홈 진입·새로고침 세션 복원을 확인했다. 현재 사용자 전용 ACL의 일회성 비밀번호 입력 파일은 삭제했고, Android용 기존 비밀번호는 저장소 밖 개인 전용 보호 입력 파일에 준비했다. 값은 출력·명령 인자·Git에 넣지 않았다. 로그아웃·계정 변경·추천/조리/재고/식사/평가 쓰기·유료 AI 호출은 하지 않았다. 기존 검수 계정의 추천6·조리1·입출고0·식사0과 호출115회/예약 USD0.1367535가 유지됐다. current=05ca48f·운영 active를 유지하며 Android 실기 검수는 미완료다. 절차·화면 문구 보완 사항은 기존 69번 문서에 기록했다.

**KPI-DEPLOY-GUIDE-015 · Android 음성 실패 진단과 자원 여유 확보** — 상위: KPI-DEPLOY-GUIDE-014, 69번 KPI-QA-VOICE-002. 2026-12-04 Android 실기에서 음성 입력 응답 실패가 보고됐다. 서비스·Ollama는 active, service 재시작0이며 cgroup 메모리 1GB 상한 도달(max173) 이력은 있으나 oom/oom_kill은0이었다. 합성 WAV/WebM 및 긴 음성 요청은 200이므로 메모리를 확정 원인으로 기록하지 않는다. 시스템 여유를 확인한 뒤 기존 서비스의 95-speech-memory.conf와 runtime property로 MemoryMax만2GB로 높여 재시작 없이 적용했다. 이전값과 기본 dry-run인 rollback-memory.py를 /var/backups/kini-b/android-voice-20261204에 보호 보존했다. DB·키·예산·current는 바꾸지 않았다. 사용자 재검수가 남았으며 해결 완료로 표시하지 않는다.

**KPI-DEPLOY-GUIDE-016 · Android 음성 재생 보완 운영 반영** — 상위: KPI-DEPLOY-GUIDE-015, 69번 KPI-QA-VOICE-003. 2026-12-04 수정 소스 ff341a5를 별도 release로 준비했다. 잠금 의존성이 05ca48f와 동일함을 확인하고 변경 없는 이전 release의 보호된 .venv를 심볼릭 링크로 재사용했다. 이전 release/의존성 경로는 삭제하면 안 된다. 2GB 및 기존 보호 조건의 5102 preflight ready·새 스크립트 제공을 확인하고 종료했다. 이전 active current와 복구 스크립트를 /var/backups/kini-b/lg-kini-20261204-ff341a5에 보존하고 사전 점검을 통과했다. current를 lg-kini-20261204-ff341a5로 전환해 서비스를 재시작했고 active·ready200·새 스크립트 제공을 확인했다. 기존 runtime/DB/세션 키/예산·2GB 상한은 유지했다. JS43개 통과와 별도로 사용자 Android의 실제 소리 재검수가 남아 있으며 완료로 표시하지 않는다.

**KPI-DEPLOY-GUIDE-017 · 조건 해석 지연 보완 운영 반영** — 상위: KPI-DEPLOY-GUIDE-016, 50번 API-REC-11, 69번 KPI-QA-VOICE-004. 코드74aea1c·요청 초안 포함 소스b47ef62를 별도 release로 준비했다. 의존성 잠금 일치를 확인하고 기존05ca48f의 불변 .venv를 재사용하며 이전 release/venv를 보존한다. 로컬·서버 관련 Python79개와 JS43개가 통과했다. 5102 preflight ready와 복구 사전 점검 뒤 current를 lg-kini-20261204-b47ef62로 원자 전환하고 서비스 재시작·active·ready200을 확인했다. runtime·unit/drop-in 해시는 모두 유지했고 2GB·세션 키·새DB·real/LangChain·제한 예산도 유지했다. 이전 active ff341a5와 기본 dry-run 복구 스크립트는 /var/backups/kini-b/lg-kini-20261204-b47ef62에 보존했다.


**KPI-DEPLOY-GUIDE-022 · 대화 저장 API 연결 준비(운영 미반영)** — 상위: KPI-DEPLOY-GUIDE-021, 96번 API-VOICE-04·DEC-VOICE-03, 66번 API-ENV-VOICE-001. 로컬 코드에 추천 대화 세션·발화·이력·삭제 API와 화면 저장 시작/조회, request_key를 이용한 명시 확인 실행을 연결했다. 기본 비활성이며 최신 배포 c4d6b07을 바꾸지 않았다. 실제 DB/역할/권한/마이그레이션·운영 환경·예산·업무 기록을 변경하지 않았다. 원본 음성은 DB·release로 보내지 않았다.

후속 적용은 담당자 검토한 DB migration·RLS·최소 권한 적용과 실제 물리 정리 예약/감시 준비가 선행한다. 96번 참조 SQL을 installer·앱 시작에서 실행하지 않는다. 기존 보호 환경의 `KINI_VOICE_TEXT_STORAGE`와 `KINI_VOICE_RETENTION_READY`를 모두1로 두기 전에 준비를 확인해야 하며, 이번 구현 검증 성공이 운영 저장 승인은 아니다. operation_logs의 음성 단계 기록과 백업 삭제 절차는 별도 보류다. 장애 시 두 플래그로 저장을 비활성화하되 이미 저장된 대화 정리는 별도 유지하고 기존 업무 테이블·사용 예산을 되돌리지 않는다. 운영 배포와 Android 실제 대화 저장 검수는 미실행이다.


## KPI-DEPLOY-GUIDE-023 · 추천 대화 자동 삭제 예약안(2026-12-07, 미설치)

상위: KPI-DEPLOY-GUIDE-022, 96번 DEC-VOICE-04·API-VOICE-06·NFR-VOICE-RET-01, 66번 API-ENV-VOICE-002, 69번 KPI-QA-USER-021~022. 대상은 기존 AWS B 서버이며 DB 담당은 재웅님, 예약 운영 담당·실패 알림 담당은 아직 미확정이다. 준비 코드가 존재하는 것과 서버에 실제 설치·예약·감시가 동작하는 것을 구분한다. 현재 세션은 SSH 별칭/설정 접근과 Docker, 지정 worktree 쓰기 제한 때문에 운영 상태 재확인 및 DB 재검증을 완료하지 못했다.

### API-DEPLOY-VOICE-001 · 구체적인 제안

| 항목 | 제안 / 미확정 사항 |
| --- | --- |
| 주기·시각 | **2026-12-07 다정·재웅 합의 확정:** 매일 한국 시간 03:00, `OnCalendar=*-*-* 03:00:00 Asia/Seoul`. AccuracySec=1min, RandomizedDelaySec=0. 운영 설치·가동은 별도. |
| 실행 위치 | 기존 B 서버의 systemd oneshot + timer. 새 클라우드/DB 테이블/외부 유료 서비스 없음. 실제 host·기존 scheduler와 충돌 여부는 미확인. |
| 실행 신원 | 제안 OS 계정 `kini-voice-retention`, 앱 OS 계정과 분리. DB는 전용 제한 LOGIN으로 접속해 기존 `SET LOCAL ROLE kini_voice_retention` 수행. 역할 생성·멤버십·GRANT는 DB 담당 별도 작업. |
| 실행 코드 | `scripts/run_voice_retention.py` 후보는 기존 purge CLI를 가구 UUID마다 새 프로세스로 순차 호출. 기본 dry-run이며 승인한 서비스 예시의 `--apply`만 물리 삭제. 삭제 SQL 재구현 없음. |
| 코드 고정 | `/opt/kini-voice-retention/current`의 검토한 전용 release·venv 경로는 제안이며 아직 없다. 앱 current나 보호 runtime은 변경하지 않음. 기존 purge 파일도 함께 공급. |
| 대상 가구 | root 소유 0640의 UUID 목록. 전체 검증 후 순서대로 실행. 신규·비활성 가구 누락 방지/목록 갱신은 [먼저 결정]. 앱 역할의 accounts 전체 조회·BYPASSRLS 우회 없음. |
| 중복 방지 | 동일 oneshot은 systemd에서 중첩 시작하지 않으며 모든 예약·수동 실행은 wrapper의 동일 `/run/kini-voice-retention/job.lock` 비차단 flock을 사용. 충돌은 exit75로 실패 기록, 무시·성공 처리하지 않음. 파일을 unlink하지 않음. OS/다중 서버 전역 잠금이 아니므로 예약 실행 host는 1개로 고정. |
| 실행 상한 | 현재 DB SQL 15초 제한 유지, 가구별 자식 60초, wrapper 전체 20분, systemd TimeoutStartSec=21min·TimeoutStopSec=20s·KillMode=control-group. 대규모 목록은 후반 가구가 기아 상태가 될 수 있으므로 전량 완료 소요시간을 검증해 상한/분할 계획을 결정. |
| 일부 실패 | 실패한 가구는 자동 재시도하지 않고 나머지 가구를 계속 처리. 전체 종료는 실패(1), 경합75, 전부 성공0. 가구별 commit이므로 앞선 성공을 되돌리거나 전체 원자 완료로 안내하지 않음. |
| 놓친 예약 | **합의 확정:** `Persistent=false`. 복구 직후 보충하지 않고 다음 정규 새벽 3시 실행에서 그 시점까지 만료된 대화를 함께 정리한다. 놓친 횟수만큼 반복 실행하지 않는다. |
| 자원 | MemoryMax=256M, CPUQuota=25%, TasksMax=16은 신규 정리 unit의 제안 한도. 기존 kini-b 2GB 설정을 수정하지 않음. 합성 Linux에서 적정성 재검증 필요. |

예시는 `deploy/api/kini-voice-retention.service.example`, `.timer.example`에 준비한다. 기본 installer·앱 시작·배포 자동 실행 경로에는 연결하지 않는다. `.example`을 설치 이름으로 복사하거나 timer enable/start하는 것은 이번 준비 범위가 아니다. 앱 진입점 app.b_runtime:create_app(), lg_kini_v2·PostgreSQL·verify-full·real/LangChain/Ollama·기존 예산 원장은 유지 대상이며 미리보기 app.lg_kini로 전환하지 않는다.

### API-DEPLOY-VOICE-002 · 접근 복구 후 읽기 전용 점검

보호 파일 내용·전체 환경·unit 원문·journal 원문을 출력하지 않는다. SSH 접근 가능 환경에서 다음 메타데이터만 확인한다. ready를 반복 호출하지 않는다.

```sh
readlink -f /opt/kini-b/current
systemctl show kini-b -p ActiveState -p User -p Group -p WorkingDirectory -p MemoryMax
systemctl list-timers --all --no-pager
systemctl show kini-voice-retention.service -p LoadState -p User -p Group -p Result -p ExecMainStatus
systemctl show kini-voice-retention.timer -p LoadState -p ActiveState -p NextElapseUSecRealtime -p LastTriggerUSec
```

기존 cron·system timer·user timer에 같은 정리 명령이 있는지도 관리자 메모리 안에서 검색하고 존재 여부/파일명만 보고한다. cron 전체 본문이나 명령 인자에 있는 비밀값을 복사하지 않는다. 파일의 소유자·모드, 정리 OS 계정/코드/venv/CA 읽기 가능 여부와 전용 설정 존재 여부를 확인한다. 실행 프로세스의 대화 저장 두 플래그는 값 자체가 아닌 비활성/활성/누락 여부만 허용 목록으로 추출한다. runtime 파일과 실행 프로세스 일치는 별도 확인하며 파일만 읽고 effective 설정이라고 하지 않는다.

DB 담당 적용 완료 안내 뒤 전용 연결로 `BEGIN READ ONLY`에서 current_user의 제한 신원 여부, retention 역할 존재·NOBYPASSRLS·NOLOGIN·비소유, LOGIN의 승인 멤버십, kini_app의 비멤버십, 대화 3테이블 FORCE RLS·필요 SELECT/DELETE, schema/함수 권한·업무 테이블 쓰기 없음과 verify-full 적용을 확인한다. 결과는 통과/실패/미확인만 출력하며 비밀번호·연결 문자열·실제 가구 목록을 남기지 않는다. 일반 앱 역할은 만료 행이 RLS로 가려지므로 0행을 물리 정리 완료 증거로 사용하지 않는다.

### API-DEPLOY-VOICE-003 · 준비·실행·성공 확인·실패 대응

1. **준비:** DB 적용 완료·권한 인수, 승인한 전체 가구 목록과 갱신 절차, 정확한 시각/시간대/host, 운영 담당·감시 담당·확인 기한, 백업·운영 로그 보관/삭제 기준을 확인한다. root가 전용 환경·목록·코드/venv를 보호 준비한다. 후보 systemd 문법 및 calendar는 격리 Linux의 `systemd-analyze verify`, `systemd-analyze calendar '*-*-* 03:00:00 Asia/Seoul'`로 검사한다. 아직 이 검사는 미실행이다.
2. **격리 검증:** 69번 KPI-QA-USER-022를 먼저 수행한다. PostgreSQL 합성 삭제/CASCADE·업무 보존, Linux 실제 잠금과 서비스 deadline 종료를 통과하기 전 설치·활성화하지 않는다.
3. **최초 운영 dry-run:** 준비된 정리 OS/DB 신원과 보호 환경을 사용하고 wrapper의 `--apply`를 생략한다. `python scripts/run_voice_retention.py --accounts-file /etc/kini-b/voice-retention.accounts --lock-file /run/kini-voice-retention/job.lock`은 코드 release의 venv 및 필요한 보호 환경 안에서만 실행하는 예시다. 환경 값을 명령 인자에 붙이거나 앱/관리자 DB 자격 증명으로 대체하지 않는다. 이 명령은 이번 세션에서 실행하지 않았다.
4. **성공 확인:** root 관리 목록의 예상 가구 수=시도 수=완료 수, failures=0, exit0, dry_run/apply 모드 일치를 함께 확인한다. wrapper의 `eligible_before_total`은 정리 전 조회 건수의 합이며 실제 DELETE 행수·사후 0건 보증이 아니다. 기존 도구는 빈 세션 삭제 건수도 반환하지 않는다. 최초 적용/표본 검수는 전용 가구 범위 dry-run이나 DBA 읽기로 기존 만료 잔량을 별도로 확인하고, 작업 도중 새 만료 건이 생길 수 있음을 구분한다. 이후 적정 표본/확인 주기도 운영 결정 대상이다.
5. **관찰:** unit Result=success·ExecMainStatus=0, 새 run_id의 run_completed 성공, 예상/완료 수 일치, 다음 KST 예약 존재를 함께 확인한다. 가구별 성공만으로 전체 성공이라고 하지 않는다. 로그는 실행 ID·가구 순번·모드·통제 코드·건수·소요 시간만 출력하며 전사문·답변·스냅샷·가구 UUID·자식 stdout/stderr/예외 본문·DSN을 출력하지 않는다. 가구 순번을 다시 찾을 수 있도록 해당 실행의 보호 목록 버전 식별 방법도 확정해야 한다.
6. **실패 대응 후보:** 당일 실행 누락 또는 실패 시 사람이 보호 로그의 통제 코드로 원인과 미처리 범위를 확인하고 권한·TLS·네트워크·목록을 복구한 뒤 동일 wrapper로 dry-run→필요 범위 재실행하는 안을 제안한다. 재실행은 이미 정리된 만료 행을 다시 삭제하지 않지만 매번 새로운 시점에 만료된 행이 추가될 수 있다. 예산 원장·업무 DB를 복원/초기화하지 않는다. `OnFailure`의 지정 알림 서비스, 기존 모니터의 실패/누락 감시, 담당자의 일일 확인 중 선택할 수 있으며 담당자·채널·확인 기한은 답변 대기다. 이번 작업에서 메시지를 보내지 않는다.

실패 로그는 제안된 journal 경로일 뿐 운영 로그 보관기간이나 백업 삭제를 확정한 것이 아니다. journald 전체 보관 설정을 바꾸거나 실패 대응용 DB 테이블을 추가하지 않는다. 아직 감시가 준비되지 않았다면 저장 플래그를 켜지 않는다. 저장 장애 시 새 저장 비활성화와 이미 저장된 대화의 정리 유지 필요성을 나눠 판단한다. 단순 장애를 이유로 정리 역할을 관리자화하거나 앱 역할에 정리 멤버십을 부여하지 않는다.

**DEC-DEPLOY-VOICE-001 · 사람이 결정할 것** — 상위 DEC-VOICE-04. [먼저 결정] DB 완료·정리 LOGIN/권한 인수, 가구 목록 완전성과 갱신 담당, 실패/누락 확인 담당·방법·기한. 다음으로 03:00 KST·기존 B 서버·catch-up 1회 제안 승인, 전량 처리 시간/메모리 적정성, 원문 없는 로그와 백업의 보관/삭제 기준을 확정한다. 이번 초안은 그 답변을 받은 것으로 기록하지 않는다.

## KPI-DEPLOY-GUIDE-024 · 자동 삭제 준비 후속 점검 통합(2026-12-07)

상위: KPI-DEPLOY-GUIDE-023, API-DEPLOY-VOICE-002~003, DEC-DEPLOY-VOICE-001, 69번 KPI-QA-USER-023. 작성: Codex / 다정 작업 범위. 사용자 승인으로 중복 기록을 통합했다. 지정 후속 세션 시작 시 패치 8파일은 이미 반영되어 있었으며 `git apply --reverse --check` exit0으로 확인해 중복 적용하지 않았다. 초기 clean·신규 적용 기록과 후속 세션 관측을 혼동하지 않는다. 이 통합은 인계된 실행 결과·기존 문서 기준이며 운영/컨테이너를 다시 점검한 기록은 아니다.

- **운영 관측:** 승인받은 SSH 읽기에서 kini-b active, OS User/Group=kini-b, WorkingDirectory=/opt/kini-b/current, MemoryMax=2147483648(2GB), current=`/opt/kini-b/releases/lg-kini-20261204-c4d6b07`을 확인했다. 정리 service/timer는 not-found, 정리 OS 계정·전용 환경·가구 목록·release·런타임 디렉터리는 없었다. `/etc/kini-b`는 root:root 0755, runtime.env는 root:root 0600이었다. 두 저장 플래그는 runtime 파일과 MainPID 환경에서 absent였으며 worker 전체 내부 설정 검증으로 확대 해석하지 않는다. 보호 파일·플래그를 변경하지 않았다.
- **예약 점검 범위:** system timer 및 `/etc/crontab`, cron.d·daily·hourly·weekly·monthly, 사용자 crontab spool, `/etc/systemd/system`, `/etc/systemd/user`, `/usr/lib/systemd/user`, ubuntu/kini-b 사용자 unit 경로에서 파일 187개를 확인했다. 정리 명령 일치 없음, 읽기 오류 0. 다른 사용자 홈·외부 scheduler·다른 명령 이름을 쓰는 예약까지 부재를 보증하지 않는다.
- **DB 메타데이터:** 기존 앱 신원으로 명시적 READ ONLY 트랜잭션을 확인한 후 메타데이터만 조회했다. 정리 역할 kini_voice_retention과 대화 3테이블은 없었다. 기존 앱 연결의 verify-full·CA 접근·libpq 클라이언트 TLS 사용을 확인했다. 이는 전용 정리 LOGIN·멤버십·GRANT·FORCE RLS 인수 완료가 아니다. 풀러 뒤 pg_stat_ssl로 클라이언트 구간 TLS를 판정하지 않으며 연결 options만으로 READ ONLY를 가정하지 않는다. 트랜잭션 안에서 SET TRANSACTION READ ONLY 및 SHOW transaction_read_only로 확인한다. 보호 값·DSN·업무 행을 출력하지 않았다.
- **격리 최종 결과:** 소유한 일회용 PostgreSQL **17개**, 네트워크 없는 Linux wrapper **16개** 통과. 운영 파일은 연결하지 않고 worktree를 읽기 전용으로 연결했다. 임시 unit의 Python 경로만 검증 이미지 경로로 치환한 systemd-analyze verify와 03:00 Asia/Seoul → UTC 전날 18:00 해석은 통과했다. 운영 파일·계정·경로 준비 완료를 검증한 것은 아니다. 실패 및 이전 검사 수 이력은 69번 KPI-QA-USER-024에 보존한다.
- **통합 시점의 남은 검증:** systemd PID 1 종료·Persistent catch-up은 당시 미검증이었으며 후속 결과는 아래 025를 따른다. 자원 한도·전체 가구 처리량과 TTS 실동작의 보관기한 불변은 여전히 미검증이다. wrapper 자식 timeout/reap 검사와 실제 systemd 검사를 구분한다. 전용 운영 dry-run·운영 설치·예약 가동·실제 삭제·저장 활성화·유료 AI 호출·커밋·push는 하지 않았다.

**DEC-DEPLOY-VOICE-002 · 후속 결정** — 상위 DEC-DEPLOY-VOICE-001, 96번 DEC-VOICE-04. [먼저 결정] 재웅님의 검토된 migration·전용 LOGIN/최소 권한 적용 및 인수 시점, 전용 OS/파일 준비 담당, 전체 가구 목록 갱신·실패/누락 감시 담당과 확인 기한. 이어 03:00 KST·단일 host·catch-up 승인, 처리량/자원 상한, 로그·백업 보관 기준을 확정한다. 운영 준비·실행·성공 확인·실패 대응 후보는 API-DEPLOY-VOICE-003을 유지하며 담당자·채널·보관 기준은 임의 확정하지 않는다. 이번 점검은 운영 가동 승인이 아니다.

## KPI-DEPLOY-GUIDE-025 · 격리 systemd PID 1 동작 검증(2026-12-07)

상위: KPI-DEPLOY-GUIDE-024, API-DEPLOY-VOICE-003, 69번 KPI-QA-USER-025, 96번 KPI-VOICE-RET-02. 작성: Codex. 사용자 승인 문서 통합 패치는 현재 변경에 `git apply --check` 후 적용하고 reverse-check exit0을 확인했다. 이번 후속은 운영 서버에 접속하지 않고 소유한 일회용 Docker 컨테이너에서 수행했다.

- **준비·격리:** 기존 검증 이미지에 systemd/systemd-sysv/tzdata만 설치한 `kini-retention-systemd-probe:20261207`을 만들었다. 동일 빌드 정의를 `tests/systemd/Dockerfile`에 보존했으며 재현 빌드는 `docker build -t kini-retention-systemd-probe:20261207 tests/systemd`다. 실행은 승인된 privileged 모드, private cgroup/PID namespace, network none, host bind mount·Docker socket·운영 파일 연결 없음이다. PID 1은 systemd 257.13이었다. 계정·환경·unit·timer 생성은 컨테이너 내부 합성 시험에만 한정했다.
- **실행:** 재현 probe는 `tests/systemd/voice_retention_probe.py`다. 같은 디렉터리에 service/timer `.example` 두 파일을 복사한 뒤 컨테이너 안에서 `python /opt/kini-probe/voice_retention_probe.py --allow-disposable-container`로 실행했다. probe는 root·PID 1·container 환경·외부 네트워크 인터페이스 부재 등을 확인한다. 실제 purge 코드는 복사하지 않고 같은 실행 경로에 DB/AI 호출·삭제가 없는 합성 workload를 썼다. 예시의 User/Group·KillMode·보호 설정·자원 상한은 유지했다.
- **성공 확인:** 최종 3개 동작 검사 통과, 전체 exit0. TimeoutStartSec/TimeoutStopSec만 3초/1초로 줄인 service가 4.262초 후 timeout·SIGKILL로 종료됐고 같은 cgroup의 부모/자식/손자 PID 3개가 모두 사라졌다. Persistent=true는 6초 간격 시험에서 2회 이상 놓친 뒤 재활성화 약 0.16초 내 1회만 보충했다. false 대조군은 즉시 실행하지 않았고 양쪽 모두 다음 정규 예약이 실행됐다.
- **범위·실패 대응:** timer의 OnCalendar만 6초 간격(KST), AccuracySec만 10ms로 줄였다. 일일 시각 해석은 024의 정적 검사와 구분한다. 이번 catch-up은 같은 PID 1에서 timer stop/start를 시험했으며 재부팅·호스트 시계 변경·전량 DB 처리량 검사가 아니다. 이 최소 컨테이너는 systemd-modules-load 실패로 degraded였으나 시험 unit의 timeout 결과와 정규 실행 성공을 각각 확인했다. 시험 실패 시 운영 설정을 고치지 않고 이 컨테이너의 합성 workload와 unit부터 점검한다. 최초 버전 출력 PATH 오류 등 이력은 69번 025에 보존했다.

실험 컨테이너는 소유 label 확인 후 종료·제거했고 이번 검증 이미지 태그도 정리했다. 해당 label의 컨테이너 잔존은 없었다. 운영 설치·예약 시작·삭제·저장 활성화는 수행하지 않았다. [먼저 결정] 항목과 운영 dry-run/권한 인수·감시 준비는 DEC-DEPLOY-VOICE-002 그대로 남아 있다. 이 검증을 운영 가동 승인으로 사용하지 않는다.


## DEC-DEPLOY-VOICE-003 · 자동 삭제 예약 합의 확정(2026-12-07)

상위: DEC-DEPLOY-VOICE-002, 96번 DEC-VOICE-04。 근거: 사용자가 이 대화에서 재웅님과 합의했다고 확인한 실행 정책.

매일 한국 표준시 KST(UTC+9) 새벽 3시에 1회 실행한다. 설정은 `OnCalendar=*-*-* 03:00:00 Asia/Seoul`, `Persistent=false`다. 실행을 놓쳐도 서버 복구 직후 보충하지 않는다. 다음 정규 실행 때 각 가구 트랜잭션의 현재 시각을 기준으로 `expires_at <= CURRENT_TIMESTAMP`인 누적 만료 발화를 함께 정리한다. 놓친 날짜별로 별도 실행하지 않는다. 기존 30일(720시간) 만료·조회 차단과 확정 추천·재고·식사 등 업무 기록 보존 정책은 유지한다. 장애 시 물리 삭제는 다음 실행까지 늦어질 수 있다.

이 결정은 앞선 03:00 KST·catch-up 승인 대기 및 `Persistent=true` 제안을 대체한다. 기존 true/false 격리 검증과 실패 이력은 당시 결과로 보존한다. 운영 DB 적용, 전용 신원·권한 인수, 가구 목록·감시 준비, 운영 설치·예약 가동·저장 활성화 완료를 뜻하지 않는다.

**사람이 결정해야 할 것:** 예약 시각·시간대·즉시 보충 여부는 추가 결정 불필요. [먼저 결정] DB·권한 인수, 가구 목록 갱신·실패/누락 감시 담당과 확인 기한. 실행 host, 처리량·자원 상한, 로그·백업 보관 기준은 기존 미확정 사항으로 남긴다.


## KPI-DEPLOY-BUDGET-001 · 추천 호출 한도 확대(2026-12-08)

상위: API-DEPLOY-GUIDE-001~002, 66번 API-ENV-009, 사용자 한도 확대 지시. 대상: 운영 B 서버 kini-b. 실행·검증·기록: Codex. 확인 날짜: 2026-12-08. 담당 역할: 기존 운영 담당자가 아래 보호 백업과 실행 상태를 관리한다.

- 준비: 실제 current `main-20261208-63affe5`와 limited150회·USD0.25, 원장150회·USD0.1908944를 확인했다. 원본 작업 폴더의 미커밋 변경은 보존하고 최신 origin/main fa6d339의 별도 `fix/dajeong/recommendation-call-limit-20261208` 브랜치에서 코드·검사를 준비했다.
- 실행: 기존 release를 복제한 `/opt/kini-b/releases/call-limit-300-20261208T073056Z`에서 `app/services/ai/call_budget.py`의 검증 상한만150→300으로 변경했다. 기존 venv의 동일한 실제 경로를 확인했다. runtime의 누적 호출 한도를300으로 바꾼 후 current 원자 전환·서비스 재시작을 수행했다. 이 release는 미커밋 한 줄 hotfix이며 main 배포 완료로 표시하지 않는다.
- 성공 확인: 로컬 합성 예산 검사12개 통과, 실제 원장 복사본의 다음 예약 가능, active 및 live/ready200, 실행 MainPID의300회·limited·USD0.25 및 나머지 보호 환경값 동일을 확인했다. 전환 전후 원장150회·USD0.1908944 동일. 후속 실제 AI 설명 연결 검사1회 성공으로151회·USD0.1914342가 됐다. 합성 후보만 전송했고 사용자 업무 데이터 쓰기·전체 추천 API 실행은 하지 않았다. 비용 한도에 먼저 도달할 수 있다.
- 실패 대응: `/var/backups/kini-b/call-limit-20261208T073056Z`에 이전 runtime.env·원장 백업·manifest.json·result.json을 보호 보존했다. 복구가 필요하면 기존 release의 존재·보호 runtime 사본을 확인한 뒤 runtime 복원, current를 `/opt/kini-b/releases/main-20261208-63affe5`로 원자 전환하고 kini-b 재시작·live/ready를 확인한다. 사용 원장은 되돌리지 않는다. 이전150회로 복구하면 이미 누적151회이므로 유료 호출은 다시 차단된다.

Code Review Rules 셀프 리뷰: 비밀값·원본 파일 추가 없음, 요청·응답 계약·사용자 입력·AI timeout/fallback 변경 없음, 제한 모드와 비용 한도 유지,150회 이후 재개·300회 경계 차단·301회 설정 거부·비용 상한·실패 예약 유지 검증, 관련66번 환경 문서 동시 갱신. 실제 사용자의 재추천과 이후 비용 한도 도달 여부는 후속 확인 대상이다. 2026-12-08 사용자가 변경 4개 파일의 커밋·push를 승인했다. 운영 release는 위 hotfix 경로이며 Git 브랜치 반영과 구분한다.


## OPS-TS-NAT-01 · 불안정한 PC 회선의 Tailscale 중계 우회

상위 KPI-REC-DEADLINE-NET-01, FR-121/NFR-002. 대상은 KINI B 서버의 Tailscale UDP 직접 연결, 관리 역할은 서버/네트워크 담당, 확인 날짜는 2026-12-09 KST다. PC의 live STUN에서 공인 IPv4 세 개·MappingVariesByDestIP=true, 서버는 false, 양쪽 MTU 1280을 확인했다. 작은 ping도 손실이 반복됐고 소켓 재연결은 일시적으로만 회복했다. WAN 장비의 세부 정책은 확인하지 못했으나 직접 UDP 경로의 실패와 중계 경로의 성공을 비교했다. [공식 NAT 진단](https://tailscale.com/docs/reference/device-connectivity)과 [hard NAT 안내](https://tailscale.com/docs/reference/troubleshooting/network-configuration/hard-nat-issues)를 참고한다.

**OPS-TS-NAT-02 · 적용 범위와 준비:** [관리 도구](network/tailscale_nat_bypass.py), [systemd unit](network/kini-tailscale-nat-bypass.service), [빈 설정 예시](network/tailscale-nat-bypass.example.json)를 사용한다. 실제 WAN IP는 Git에 넣지 않고 root 전용 `/etc/kini-network/tailscale-nat-bypass.json`에 둔다. `wan_ipv4`에는 netcheck/상태/패킷 헤더로 확인한 해당 회선의 공인 IPv4만 넣고 `udp_source_port`는 현재 tailscaled의 41641이다. 빈 목록·사설주소·비IPv4·8개 초과·다른 포트는 적용 전에 거부한다. 예전 주소나 tailnet 100.x 주소를 추측해 추가하지 않는다. 새 WAN으로 바뀌면 목록을 자동 확대하지 않고 다시 진단한다.

현재 운영은 공인 IP 3개만 대상으로 OUTPUT의 UDP source 41641을 전용 KINI_TS_NAT_BYPASS 체인에 보내 해당 목적지의 직접 UDP만 DROP한다. Tailscale의 기존 암호화 DERP 중계로 통신하며 다른 목적지의 직결, TCP/HTTPS/SSH, 인증/ACL, MTU, 앱/DB 설정은 변경하지 않는다. 같은 WAN 주소를 공유하는 다른 장치도 이 서버와는 중계를 사용할 수 있다. 서버 전체 UDP나 전체 peer의 직결을 끄지 않는다.

**OPS-TS-NAT-03 · 설치·실행:** 기존 설정은 덮어쓰지 않는다. 최초 준비는 root가 템플릿에 실측 주소를 입력해 `/etc/kini-network/tailscale-nat-bypass.json`으로 설치한다. 디렉터리는 root:root 0700, JSON은 0600, 관리 도구는 `/etc/kini-network/tailscale-nat-bypass.py`에 0700으로 설치한다. unit은 `/etc/systemd/system/kini-tailscale-nat-bypass.service`에 0644로 설치한다. DB/앱 환경 파일은 읽거나 바꾸지 않는다.

```sh
sudo python3 /etc/kini-network/tailscale-nat-bypass.py check
sudo systemd-analyze verify /etc/systemd/system/kini-tailscale-nat-bypass.service
sudo systemctl daemon-reload
sudo systemctl enable --now kini-tailscale-nat-bypass.service
sudo systemctl is-enabled kini-tailscale-nat-bypass.service
sudo systemctl is-active kini-tailscale-nat-bypass.service tailscaled kini-b
```

unit은 tailscaled.service에 WantedBy/After/PartOf로 연결돼 daemon 시작 시 적용하고 재시작을 따른다. 실제 재부팅 시험은 하지 않았고 enable/의존성/문법/현재 active를 확인했다. apply는 중복 규칙을 추가하지 않고 check는 검증만 한다. 설정을 바꾸려면 check 후 해당 unit을 restart한다. 잘못된 실행 모드는 규칙 추가 전에 거부한다.

**KPI-TS-NAT-01 · 성공 확인:** 직접 연결에서 5회 연속 timeout과 파일 전송 중단을 재현했다. 임시 규칙과 3분 자동 복구 예약으로 비교한 중계 경로는 ping 20/20회·약192~216ms, app.js 209,946바이트 10/10회·1.469~1.547초·배포본 바이트 일치였다. 정식 unit 적용 후 PC에서 CA/SNI 검증을 유지한 live/ready·화면3개 200·정적6개 전체 바이트 일치를 확인했다. 전용 체인 DROP 3개와 OUTPUT 분기 1개를 확인했고 임시 복구 예약은 정식 unit 기동 후 해제했다. 세부 실측과 한계는 [당일 기록](../docs/team-logs/2026-12-09/전다정.md#log-ts-nat-20261209-01--tailscale-통신-손실-진단과-중계-우회)을 따른다. 소표본이며 장시간/다른 회선/물리 기기 품질 보장으로 확대하지 않는다.

**OPS-TS-NAT-04 · 실패 대응·복구:** PC에서 전체 파일 다운로드와 해시를 확인한다. ping 성공만으로 전송 통과를 판정하지 않는다. unit 상태, 현재 tailscaled UDP 포트, 공인 WAN 주소 변경 여부를 대조한다. 원문 패킷 수집이나 보안 설정 해제는 하지 않는다. 아래 명령은 이전 직결 선택 동작으로 돌리므로 기존 손실이 다시 발생할 수 있다.

```sh
sudo systemctl disable --now kini-tailscale-nat-bypass.service
sudo python3 /etc/kini-network/tailscale-nat-bypass.py rollback
```

복구는 이 도구의 OUTPUT 분기와 전용 체인만 제거한다. 이전 방화벽 전체 dump를 복원하거나 다른 사람의 규칙을 덮어쓰지 않는다. 인증/키/노드 등록·Serve 설정·기존 앱 release/SQLite/예산은 유지한다. 추가 제품 결정은 없다. [먼저 결정] 라우터에서 송신 NAT를 고정하려면 해당 회선 담당과 장비 관리 권한이 필요하며 이번에는 수정하지 않았다. 공인 주소 변경·중계 장애·다른 기기의 장시간 검수 담당은 확인 필요다.


### 2026-12-09 4명 검사 수정·재검증 준비

- ID: NFR-DEPLOY-INSPECT-20261209 / 상위: AI-CATALOG-03~05
- 대상·관리: 운영 B 서버, 전다정. 예산 $0.32는 사용자 승인 후 실효값을 확인했으며 limited/300회·기존 장부를 유지했다. 보호 설정 백업: `/var/backups/kini-b/budget-four-person-20261209T054104Z`.
- 로컬 검사 입력의 손실 없는 압축, JSON boolean 응답, 3명 이상 고정 지침 준비를 적용한다. 지침 준비에는 사용자 입력을 넣지 않으며 실제 검사 승인을 대체하지 않는다. 검사 15초·전체 35초 제한은 유지한다.
- 배포는 기존 소스 검증·서버 회귀·읽기 전용 DB 게이트·후보 서버 검증 후 원자적 릴리스 전환과 준비 상태 검증 절차를 따른다. 실패 시 코드 릴리스만 롤백하고 예산 장부를 초기화하지 않는다. 배포·24조건 성공 여부는 실행 후 검수·팀 기록에 남긴다.
- 사람이 추가로 결정할 사항 없음.

- 2026-12-09 후속 실제 확인: 683e9c7 운영 배포·PC HTTPS·데이터 보존 검사 통과. 수정 후 24조건 모두 통과, 추천 시간 초과/통신 오류 0건, 응답 10.8~26.9초. 검증 도구 인증 만료·중복 실행 관측과 예산 상세는 [검수 기준 문서](../docs/03_실행가이드/69_시연_및_검수.md)의 KPI-QA-MATRIX-20261209에 보존한다. 누적 예약액 $0.3012693/$0.32(201/300회), 원장 초기화 없음.


### NFR-DEPLOY-LATENCY-20261209 · 4명 추천 응답 단축

상위: AI-RANK-LATENCY-20261209. 검사 전송의 고정 스키마 접두부와 사용자 값을 분리해 준비하고, 로컬 모델의 논리 CPU 사용을 최대 2개로 제한한다(가용 CPU 1개면 1개). 새 환경변수·모델·의존성 변경은 없다. 준비에는 공개된 고정 필드명만 사용하고 매번 실제 입력 검사 승인을 받아야 한다. 검사 15초·준비 8초·전체 35초 제한은 유지한다. 기존 소스 해시·격리 회귀·후보 서버·DB 읽기 전용 게이트·보호 데이터 보존·롤백 절차를 적용한다. 배포 후 실제 HTTPS 비교와 남은 예산은 검수 기록에 남긴다. 사용자 예산 상한 $0.32는 유지하며 추가 증액·장부 초기화하지 않는다. 담당 전다정, 2026-12-09; 사람이 추가로 결정할 사항 없음.

- 후속 실제 확인(2026-12-09): 운영 262ddc6 배포·Linux Python518개/UI78개·PC HTTPS·데이터/설정 보존 검사 통과. 4명 동일 조건 4건이 모두 통과했고 평균24.949→19.895초(약20.3% 단축), 시간 초과/통신 오류0. 초기 준비 비용·비교 범위·예산 상세는 [검수 기록](../docs/03_실행가이드/69_시연_및_검수.md)의 KPI-QA-LATENCY-20261209를 따른다. 예산 예약액 $0.3147974/$0.32, 207/300회, 장부 초기화 없음.


### NFR-DEPLOY-STARTUP-20261209 · 고정 검사 접두부 사전 준비

상위: AI-RANK-STARTUP-20261209. 대상 운영 B, 담당 전다정, 2026-12-09. Gunicorn 작업자 초기화가 real/langchain 모드의 로컬 검사 지침·공개 스키마 준비를 마친 뒤 요청을 처리한다. 준비 실패 시 작업자 기동 실패로 차단한다. 가구/후보 데이터·외부 AI·예산 장부를 사용하지 않으며 준비 완료를 실제 사용자 입력 승인으로 쓰지 않는다. ready는 기존 실제 wire 검사 후 접두부를 복원하고 복원 실패 시 성공을 반환하지 않는다. 준비 비용은 기동 시간으로 이동하며 작업자 재생성 때 다시 준비한다.

준비·실행·성공 확인: 기존 소스 해시·격리 회귀·읽기 전용 DB 게이트·후보 서버 검증·보호 데이터 보존 절차 후 전환한다. 실제 첫 추천 확인은 서비스를 멈춘 상태에서 개인정보 없는 다른 고정 입력으로 로컬 모델의 접두부 캐시를 바꾸고 재기동한다. live만 확인하고 준비/ready를 수동 호출하지 않은 상태에서 첫 4명 추천을 보낸다. 요청 전 모델 호출은 시작 훅만 수행하도록 관측한다. 실패 시 기존 릴리스로 롤백하고 장부는 초기화하지 않는다. 실제 결과는 검수/팀 기록에 별도 보존한다. 새 환경변수·모델·의존성·예산 증액 없음. 사람이 추가로 결정할 사항 없음.

- 실제 확인(2026-12-09): 운영f51665b 배포·Python526개/UI79개·PC HTTPS·데이터/설정 보존 검사 통과. 서비스를 멈춘 상태에서 공개 고정 입력으로 접두부 캐시를 바꾼 뒤 재시작했고 시작→live4.044초였다. 수동prime/ready 없이 보낸 첫4명·15분·구매허용 추천은20.891초(이전24.063초), 정상201·조건/저장/안전 검사 통과. 모델 가중치 비상주·모든24조건 재검증과 구분한다. 개별 모델 호출 지연은 로그 비활성으로 분리 측정하지 못했으며 전체 첫HTTP로 비교했다. 상세는 검수문서 KPI-QA-STARTUP-20261209. 예산 예약액$0.3170530/$0.32, 208/300회, 원장 초기화 없음.


## API-ENV-UNLIMITED-20261209 · 개발 중 OpenAI 호출 한도 해제

상위: API-ENV-009, NFR-COST-20261209, 사용자의 2026-12-09 개발 기간 무제한 지시. 담당 전다정. 운영 `/etc/kini-b/runtime.env`에서 `KINI_OPENAI_BUDGET_MODE`만 limited→unlimited로 변경하고 서비스를 재시작해 실효값을 확인했다. 현재 운영 모드는 unlimited이며 앱의 OpenAI 누적 비용·호출 횟수 상한을 모두 적용하지 않는다. 공급자 계정의 결제·사용량 정책은 별도다.

`KINI_OPENAI_TEST_MAX_USD=0.32`, `KINI_OPENAI_TEST_MAX_CALLS=300` 값은 limited로 되돌릴 때 쓰도록 남겨 둔 비활성 설정이다. 현재 제한으로 안내하지 않는다. 제한 모드로 복원할 때 원장이 이미 해당 값을 넘었으면 호출이 차단되며 이력을 초기화하지 않는다. 과거 limited/$0.32 기록은 당시 검증 이력이다.

기존 장부는208회·예약USD0.3170530으로 변경 전후 동일했다. 모델·키·DB·세션·요청 기한·개인정보 검사·동시 처리 제한·다른 설정은 유지했다. 변경 전 환경 파일은 root 전용 `/var/backups/kini-b/budget-unlimited-20261209T072147Z/runtime.env.before`에 보존했다. 환경 파일·키는 Git에 포함하지 않는다.

검증: 기존 예산 자동 검사12개 통과. 운영 원장을 격리 복사한 뒤 합성208회 이상의 값(1000회/USD10)을 넣고 unlimited에서1001번째 예약이 성공하며 limited 복원 시 차단됨을 확인했다. 실제 운영 장부는 변경하지 않았고 검증의 유료 공급자 호출은0회다. 재시작 후 ready200, PC HTTPS live200·real/PostgreSQL을 확인했다. 앱 코드는 이미 무제한 모드를 지원하므로 코드 변경·릴리스 교체는 없으며 운영 소스f51665b를 유지한다.

사람이 추가로 결정할 사항 없음. 무제한 전환은 이번 사용자 지시로 승인됐다. 다시 제한할 값과 시점은 추후 사용자 지시를 따른다.


### NFR-DEPLOY-CONTEXT-RECOVERY-20261209 · 다른 AI 작업 후 검사 복구

상위: AI-RANK-CONTEXT-RECOVERY-20261209. 담당 전다정. 같은 모델이4096 컨텍스트로 상주하면 개인정보 없는 로딩 호출로2048/최대2스레드를 먼저 복구하고 고정 지침 준비와 실제 검사를 따로 진행한다. 로딩/복구15초·접두부8초·입력15초·전체35초 제한 유지. 변경된 앱 코드와 서버 회귀·읽기전용DB게이트·후보/운영 확인·보호 데이터 비교·기존 코드 롤백을 함께 검증한다. 무제한 예산 및 기존 원장은 유지한다. 저장된 오류 코드/단계는 고정 진단값이며 공급자 원문·대화·프로필을 새로 저장하지 않는다. 초기 기동·음성 후20분 확인·전체24조건은 배포 뒤 구분 기록한다. 사람이 추가로 결정할 사항 없음.


### API-DEPLOY-VOICE-CONFIRM-20261209 · 자연스러운 확인 문구

상위: API-VOICE-CONFIRM-20261209. 브라우저 api_client와 서버의 저장 대화 확인 규칙에 사용자가 확인한 긍정 문구를 함께 반영한다. 변경안·재질문·revision·단1회 실행 검증을 유지한다. 데이터 저장·보관 플래그를 켜거나 DB 스키마·권한·과거 대화를 바꾸지 않는다. Supabase에서 승인 가구의 대화3테이블0행과 운영 저장 플래그 미설정을 확인했다. 기존 회귀/후보/운영/정적파일검증·보호 데이터 비교·롤백 절차 후 새로고침한 휴대폰에서20분 변경안→해당 확인 문구→재추천을 별도 확인한다. 기본 추천 API24조건 결과와 추가 확인 문구의 결과를 구분 기록한다.

- 최종실제확인(2026-12-09): 운영d551b45·Python537개/UI81개·HTTPS/접근차단·정적8파일·보호데이터검사 통과. 기본추천코드9파일동일해시를확인한2864933에서새24조건24/24(13.297~22.437초,평균16.650초)통과. 최종코드의모델가중치미상주기동11.896초·첫4명30분추천19.840초·합성전사로추가확인문구적용20분추천18.874초가통과했다. 실제Android에서도두확인문구의화면/음성/20분재추천정상으로사용자회신을받았다. Supabase 대화3테이블은현재검수가구0행·저장플래그미설정으로확인했고대화저장을켜지않았다. 상세·실제/합성·기본API/추가문구·사용자회신구분은69번 KPI-QA-REMAIN-FINAL/ANDROID-FINAL-20261209를따른다. 무제한예산/원장유지, 추천이력외데이터/보호설정/보관단위동일.


- AI-VOICE-FLEX-20261209: 지속 음성 프로세스(`KINI_PERSISTENT_SPEECH=1`)는 Gunicorn worker 시작 시 설치된 Whisper/Piper 가중치를 최대 15초 동안 미리 로드한다. 음성 준비 실패는 추천 API를 중단시키지 않으며 이후 요청은 기존 15초 제한을 따른다. 실제 발화/합성/외부 호출 없이 로드하며 원음·대화 저장을 활성화하지 않는다. 신규 운영 기동 및 지연 검증은 [확인 필요]; 검수 절차는 [69번](../docs/03_실행가이드/69_시연_및_검수.md)을 따른다.

- KPI-QA-VOICE-FLEX-RESULT-20261209: 2026-12-09 PR #174/main3451d9c 운영 기동·ready/TLS·접근제어·소스/정적파일 및 보호설정/업무DB 보존 검증 통과. Python717 passed/4 skipped, UI85 passed. 롤백은 `/var/backups/kini-b/main-20261209-3451d9c/rollback.py`이며 DB·예산 복원 없이 코드/서비스만 되돌린다. 시작 시 음성 준비를 포함한 후보와 본 서비스 기동을 확인했다. 실제 음성 통합/청취 결과는69번 후속 기록을 따른다.


- ENV-REC-CONTEXT-20261209: 추천 대화의 OpenAI 해석은 원문 텍스트 전송 범위 승인과 화면/요청의 전달 동의를 함께 요구한다. 기본local을 유지하며 승인 전 `KINI_RECOMMENDATION_DIALOGUE_PROVIDER=openai`를 활성화하지 않는다. 해석 전용gpt-6.2-sol/low/15초/재시도0/store=false이며 기본 추천gpt-6-luna·개인정보 검사·무제한 예산/기존 원장은 유지한다. 설정 변경 시 보호 환경을 별도600권한 백업하고 승인한 provider 차이만 검증한다. 실제 운영 전환은[확인 필요]; 66/69번의 전송 범위와 검수 절차를 따른다.


**KPI-QA-REC-CONTEXT-DEPLOY-20261209** — 상위 DEC-REC-CONTEXT-APPROVED-20261209, AI-REC-CONTEXT-20261209. 담당 전다정, 확인 2026-12-09. 사용자 승인 뒤 PR178/main 7cf4637을 운영에 배포했다. 최종 Linux 회귀753통과/4건너뜀·UI91통과, 후보/운영의 로그인·가구격리·정적파일·HTTPS 검사 통과. 보호 runtime.env는 유지하고 승인한 provider=openai 전용 systemd drop-in만 추가했다. 해석 gpt-6.2-sol/low, 추천 gpt-6-luna, 무제한 예산/누적 원장·텍스트 저장/보관 비활성 유지. 동의 누락/false/문자열true는403이며 유료 호출 증가0. 별도 실제 Chrome 합성 가구 검수에서 동의 전 입력/마이크 차단·동의 후 요청·새로고침 후 동의 초기화 통과.
실제 운영 4명·30분·구매허용 연속 검사에서 스무분→20분·상대5분감소→15분·질문/보류/보류후응은 정상이다. 다만 명시적 ‘변경안 적용’은 모델이 confirm으로 정확히 해석한 뒤 서버의 부정어 검사에서 명사 끝 ‘안 적용’을 잘못 잡아 확인 질문으로 돌아왔다. 첫2회 실패를 성공으로 합산하지 않는다. 부정어 시작에 한글 단어 경계를 추가하고 실제 ‘안 적용/추천하지 말고’ 차단은 유지하는 회귀5건을 추가했다. 후속 배포·운영 재검증은 완료 기록으로 별도 남긴다. 원본 음성/DB 가족 프로필 외부 전송·DB권한/보관 정책 변경 없음. 신규 사람 결정 없음.


**KPI-DEPLOY-REC-CONTEXT-460E932-20261209** — 상위 KPI-QA-REC-CONTEXT-DEPLOY-20261209. 확인 2026-12-09, 담당 전다정. PR180/main460e932를 `/opt/kini-b/releases/main-20261209-460e932`에 설치하고 후보 검수 후 원자 전환했다. 595파일 전체 해시·변경3파일 delta·lock/pip check 통과, delta SHA256 `0d2c21bb184d891698540cf7376a9bd4627efd6d420f8ef90072e7599ba3c853`. Linux758통과/4건너뜀·UI로직91통과, 후보/운영 동의 차단·TLS/로그인/가구격리·PC 정적8파일 일치 통과. runtime.env/provider drop-in/무제한 원장/저장·보관 비활성은 그대로 유지했다. 이전7cf4637과 보호 설정·일관 SQLite 사본·manifest·기본dry-run rollback.py는 `/var/backups/kini-b/main-20261209-460e932`에 보존했다. rollback.py --apply는 코드 symlink만 이전 릴리스로 복구하고 DB/원장/기존 provider 설정을 되돌리지 않는다. 별도 Chrome 합성 가구 전체53검사 통과(무음 대체 문구/마이크 유지에 맞춰 기존 테스트 기대값 갱신). 실제 모델 대화·음성 최종 결과와 실기 한계는69번의 후속 검증 기록을 따른다.


**AI-REC-CONTEXT-LATENCY-20261209** — 상위 AI-REC-CONTEXT-20261209, KPI-QA-REC-CONTEXT-LIVE-FINAL-20261209. 담당 전다정, 확인2026-12-09. 이전 운영 해석 왕복9~12초를 개선하기 위해 같은 gpt-6.2-sol/low·원문맥/스키마를 유지하고 해석 호출에만 Ultrafast를 지정한다. 기본 추천의 model/tier는 바꾸지 않는다. 공식 [Ultrafast](https://developers.openai.com/api/docs/guides/ultrafast-mode)·[요금](https://developers.openai.com/api/docs/pricing)을 확인했다. 현재Sol단가는Standard의3배이며2027-03-01미국태평양시부터6배다. 기존누적원장을유지하면서해당tier요금으로호출전에예약한다. 사용자승인unlimited모드를유지한다.
실제모델합성16맥락사례(그중1개로컬미지원절차단)는모두기대값통과,고속실호출15건응답의tier=ultrafast확인. 기존표현·상대시간·질문·보류뒤응·취소·재료지시어·오타·보류후적용·의료목표추론금지를포함했다. 교차순서4쌍에서동일입력default/ultrafast기대값유지. 모듈준비포함수치와실호출범위를구분하며장기정확도보장으로사용하지않는다.
같은서버실제DB/인증내부엔드포인트상대5분감소4건에서default5.113/5.140초,ultrafast3.077/2.709초. DB연결약0.56초·인증0.28초·추천조회0.19초,모델호출default3.370/4.113초·ultrafast2.038/1.675초였다. 외부HTTPS/프로세스생성은이측정에포함하지않는다. 기존공개dispatcher는매턴spawn/앱·SDK준비를반복하므로추천조건해석전용프로세스를시작시에준비하고재사용한다. 대화/응답/인증은캐시하지않고매요청DB연결·토큰버전·가구RLS·bool동의를재검사한다. 요청별컨텍스트/쿠키는유지하지않고처리뒤참조를비운다. 인입크기16KB·공유추론잠금·최대20초벽시계제한·초과시프로세스종료/다음요청재기동·SDK15초/재시도0/store=false/추적off를유지한다. 시작준비는라이브러리/앱만준비하고유료호출·사용자대화·프로필을사용하지않는다. 기존보관작업/원본음성로컬처리는유지한다. 운영반영과최종왕복속도는후속검증기록을따른다. 신규사람결정없음.


**KPI-DEPLOY-REC-CONTEXT-LATENCY-20261209** — 상위 AI-REC-CONTEXT-LATENCY-20261209, KPI-QA-REC-CONTEXT-LATENCY-LIVE-20261209. 확인2026-12-09,담당전다정.current `/opt/kini-b/releases/main-20261209-84b87fe`,전운영460e932.597파일전체해시·delta SHA256 `4d9732752d80d0b8bacb993623c519e160ca4163bd062e7bc0c818c0b9da57d8`·불변venv/lock/pip check·읽기전용DB gate·후보/운영인증/동의/정적파일검사후원자전환했다.Linux767통과/4건너뜀·UI91통과PR소스와병합main파일해시가모두동일하다.보호설정/실효환경해시는변경없음,준비후SQLite장부논리값동일로기동유료호출0확인.기존설정/일관SQLite사본/manifest/검증결과/기본dry-run rollback.py는 `/var/backups/kini-b/main-20261209-84b87fe`에보존했다.rollback.py --apply는서비스중지·전current코드복구/재시작만수행하고DB/원장/provider설정을되돌리지않는다.운영대화속도/정확도/음성검증범위는69번상기항목을따른다.

- KPI-QA-REC-CONTEXT-LATENCY-PRESERVE-20261209(상위KPI-QA-REC-CONTEXT-LATENCY-LIVE-20261209): 사후승인가구해시검사에서추천테이블외업무행·DB권한/RLS/함수·보관작업·보호설정·기타SQLite유지통과. 원장은실제호출만누적하고초기화/복구하지않았다. TLS·정상/부정인증·가구격리·PC정적8파일바이트일치통과. 이번소스24조건/실물휴대폰청취재검수는미실행이며이전성공을재사용하지않는다.


**API-DEPLOY-MEAL-CONNECT-20261209** — 상위 105번 ENV-MEAL-CONNECT-01·DEC-MEAL-CONNECT-04. 알림/기간 보고서 후보는 [105번](../docs/03_실행가이드/105_식사알림_보고서_연결_검수.md)을 따른다. meal_reminder_access.candidate.sql은 자동 migration이 아니고 operation_logs의 가구/category/event_name 제한 정책 추가만 제안한다. unit/timer .example은 기본 dry-run이며 설치/enable하지 않았다. 운영 RLS 적용·보호 환경·시험 가구·예약 활성화는 별도 검토 대상이다. 비활성화→timer 중지→이전 code release 복구→필요 시 해당 정책만 rollback하며 업무 행/예산 원장은 되돌리지 않는다. 영양 재계산도 기본 dry-run이다. 대화 저장·보관은 기존 03:00 KST/Persistent=false 합의를 유지하되 DB/전용 신원/감시/백업 삭제 인수 전 활성화하지 않는다. 이번 작업에서 운영 접속/업무 쓰기/권한 변경을 수행하지 않았다.


**OPS-BOTTOM-VOICE-1210** — 상위 SCR-BOTTOM-VOICE-1210, KPI-BOTTOM-VOICE-1210. 하단 음성 연결은 기존 app.js/cooking_review.js와 CSS의 코드 변경이며 신규 서버 플래그·API·DB 정책·모델·동의·예약을 요구하지 않는다. 배포 시 정적 내용 해시와 캐시 교체, HTTPS 로그인 후 시작/중지 상태·화면 이탈 정리를 확인한다. 기존 보호 설정·DB/SQLite 원장·권한·영양 보완 제외 범위를 유지한다. 오류 시 이전 release/current로 복구하며 운영 동의나 업무 기록을 되돌리지 않는다. 로컬 합성 검수와 실제 기기 검수 범위는 [69번](../docs/03_실행가이드/69_시연_및_검수.md#kpi-bottom-voice-1210--하단-음성-시작중지-검수)에서 구분한다. 실제 운영 배포 결과는 후속 증거를 따른다.


## API-DEPLOY-RECIPE-SOURCE-01 · 만개의레시피 운영 조회 전환(2026-12-10)

상위: 66번 API-ENV-LG-RECIPE-01, 69번 KPI-DEMO-MANRE-01. 대상은 기존 kini-b 운영 서비스이며 관리 역할은 앱·배포 담당이다. 사용자 요청에 따라 실제 운영 설정·인증 HTTP 읽기를 확인했다. 작성·변경: Codex(전다정 작업 브랜치), 2026-12-10.

준비·원인 확인: 기존 main `455549f`는 만개의레시피 어댑터를 포함하지만 출처 기본값이 `mfds_recipe`였고 운영 보호 환경에는 `KINI_RECIPE_SOURCE`가 없었다. 기존 MFDS 활성 릴리스의 레시피는 0개, 승인·게시된 `10000recipe` 활성 릴리스 `c525d5d0-295d-4468-b3e0-1423120d7c9c`에는 15,000개가 있었다. DB 데이터·릴리스 연결은 변경하지 않았다.

실행: `/etc/kini-b/runtime.env`를 root 전용 `/var/backups/kini-b/recipe-source-20261210/runtime.env.before`로 보존하고 `KINI_RECIPE_SOURCE=10000recipe`를 명시했다. 새 출처에서만 실행되는 readiness 코드의 `Repository(db, None)`은 UUID 변환에 실패했으므로 공개 조회용 `LGPublicCatalog.pointer`로 수정했다. main `455549f`의 기존 release를 바탕으로 해당 수정과 레시피 기본값 변경 두 Python 파일만 반영한 `/opt/kini-b/releases/10000recipe-20261210-455549f`를 별도로 만들었다. 기존 불변 `.venv` 심볼릭 링크를 재사용하고 current를 원자 전환한 뒤 재시작했다. 이 release 이름은 두 파일의 미커밋 수정 배포를 의미한다. 이후 갱신된 main `2e0d3a0`에도 같은 공개 readiness 수정이 포함된 것을 확인해 작업 브랜치에 충돌 없이 반영했다. 레시피 기본값 변경은 사용자 승인 후 별도 브랜치에서 커밋·push하고 PR로 반영한다.

성공 확인: 운영 서비스 active, `/health/live`·`/health/ready` 200. 기존 보호 자격 증명으로 정상 로그인 후 목록 total=15000·source=10000recipe, `10000recipe:1003235`(콩나물 대하찜)의 상세·조리 단계 10개, 제목 검색, offset=14998 마지막 2개·has_more=false를 실제 HTTP로 확인했다. 무인증 목록은 401이다. 추천·조리·재고·식사 쓰기와 유료 AI 호출은 실행하지 않았다. Android·브라우저 화면의 직접 조작 검수는 [확인 필요]다. 기존 `/etc/kini-b/smoke.env` 자격 증명은 401이었으며, 해당 파일은 변경하지 않고 기존 step2 보호 파일의 정상 자격 증명으로 검수했다.

실패 대응: 만개의레시피 승인·활성 연결·행 존재를 우선 확인한다. 이번 변경 전체를 복구해야 하면 보호된 `runtime.env.before`를 기존 runtime.env의 소유자·권한을 유지해 복원하고 current를 `/opt/kini-b/releases/main-20261210-455549f`로 원자 복귀한 뒤 kini-b를 재시작한다. 이전 MFDS 데이터는 0개이므로 복구 시 새 레시피 조회도 돌아가지 않는다는 점을 고려한다. 기존 release와 재사용 `.venv`는 삭제하지 않는다. DB 복구·권한 변경은 이 절차에 포함하지 않는다. 이전 release 경로와 실제 검수 결과는 같은 백업 폴더의 `previous-release`·`result.json`에 보존했다.

## ENV-FRIDGE-PHOTO-DEPLOY-01 · 앱 최근 사진 조회

상위 API-FRIDGE-PHOTO-01·ENV-FRIDGE-PHOTO-01. 대상: LG_KINI 앱 서버. 관리: 서버 배포 담당. 작성·코드 확인 2026-12-10 Codex, 실제 운영 적용은 [확인 필요].

- 준비: 기존 `fridges.latest_photo` migration·읽기 권한과 비공개 `fridge-photos`의 사진이 있어야 한다. 앱 서버의 보호 환경에 해당 Storage 프로젝트의 `SUPABASE_URL`·`SUPABASE_SECRET_KEY`가 있는지 확인한다. 키를 소스·프론트 설정·로그에 넣지 않는다.
- 실행: 이 문서의 기존 후보 검사·릴리스 전환 절차로 코드와 서버 환경을 함께 반영한다. 이 기능은 DDL·GRANT·사진 쓰기·공개 버킷 전환을 실행하지 않는다.
- 성공 확인: 로그인 후 식재료의 ‘냉장고 보기’에서 사진과 촬영 시각 확인, `GET /api/fridges/latest-photos`의 no-store·미인증401 확인. 촬영 전에는 빈 목록이 정상이다.
- 실패 대응: 503이면 [66번 환경 안내](../docs/03_실행가이드/66_environment.md)의 ENV-FRIDGE-PHOTO-01을 점검한다. 이미지 만료/교체는 새로고침한다. 기존 복구 절차로 이전 릴리스를 복구할 수 있으며 사진 DB/Storage 원본은 앱 조회 작업으로 변경되지 않는다.


## OPS-FIX106 · 운영 검수 후 수정 통합 · 2026-12-11

상위 KPI-FIX106·ISSUE106-01~11. Codex(전다정 작업 지원). 대상은 기존 kini-b이며 관리 역할은 앱/배포 담당이다. [106번 수정·전후 비교](../docs/04_작업기록/106_운영_전체기능_검수_2026-12-11.md)를 따른다. main 최신 UI·문자열 ID와 운영 compact_v1 저장을 함께 보존한다. 새 환경 변수·키·모델/tier·서버 증설·DB migration/권한·대화 저장 활성화는 필요하지 않다. 준비는 기존 보호 환경·릴리스/원장 백업, 실행은 동일 main 산출물 검수 후 current 원자 전환, 성공은 live/ready·인증/격리·사진·표시 출처·소스 해시 확인, 실패는 이전 current로 코드만 복구한다. 업무 DB와 사용 원장은 되돌리지 않는다. 실제 최종 운영 상태는 배포 완료 기록으로 확정한다.


**OPS-FIX106-COMPLETE · 2026-12-11:** PR220/main a1331e7 운영 배포 완료. main2799파일/lock·후보27/운영30검수·보호 설정/실효 환경·SQLite3개 논리값 유지 확인. POST알림 중앙값9.49→1.61초(83.0% 단축), 전/후 각3회 모두200. 실제 Chrome은 세션 만료로 로그인 후 화면 검수 대기다. 실패 시 root 백업의 rollback.py --apply로 이전 코드만 복구하며 DB/원장은 되돌리지 않는다. 상세·한계·비식별 원자료와 복구 경로는 [106번 완료 기록](../docs/04_작업기록/106_운영_전체기능_검수_2026-12-11.md)을 따른다.


## OPS-WRITE107 · 저장·수정·삭제 수정 배포 · 2026-12-11

상위 ISSUE-WRITE107-01~03·KPI-WRITE107-CHECK, 작성 Codex(전다정 작업 지원). 대상 kini-b·LG_KINI compact_v1, 관리 앱/DB 배포 담당. [107번 검수 기록](../docs/04_작업기록/107_저장_수정_삭제_검수_2026-12-11.md)의 합성 결과와 운영 결과를 구분한다.

준비: schema-only 별도 PostgreSQL에서 실제 kini_app 권한으로 14개 쓰기 시나리오·가구 격리·재전송·복구를 통과하고 기존 함수/ACL/정책과 릴리스·보호 환경을 보관한다. 실제 행을 복사하지 않으며 유료 AI 호출·증설을 하지 않는다.

실행: 운영 권한 확대의 적용 시점 확인 후 DB 소유자 세션으로 [권한 SQL](lg-kini-greenfield/20261211130000_app_write_access.sql) → [복구 계약 SQL](lg-kini-greenfield/20261211131000_restore_stock_out.sql)을 적용한다. 검증 함수의 한 조건만 변경하며 나머지 검증/속성은 보존한다. 앱 역할을 owner/superuser/bypass로 승격하지 않는다. 이어 검증된 main 산출물로 후보 검사와 current 전환을 진행한다.

성공 확인: 별도 DB 14개·일반 회귀 통과, 실제 운영 ACL/정책/함수 read-only 대조, live/ready·인증/가구 격리·기존 사진 조회·정적 파일/소스 해시·보호 설정 유지. 운영 실제 완료 상태는 107번에 후속 기록한다.

실패 대응: 앱 코드는 기존 릴리스로 원자 복귀한다. DB 권한/함수는 후속 의존 변경 검토 후 각 rollback SQL을 사용한다. rollback은 삭제된 업무 행이나 이미 복구된 재고를 되살리거나 되돌리지 않는다. 적용 전에는 운영 미반영으로 표시한다.


**OPS-WRITE107-REPLAY · 2026-12-11:** 사용자 승인으로 권한·복구 SQL을 운영 적용했고 main c2df311 후보27/전환30검수를 통과했다. 실제 쓰기에서 식사 수정 전 키로 삭제 기록이 재생성되는 ISSUE-WRITE107-04를 추가 재현해, 가구 잠금 트랜잭션에서 교체 키를 기존 차단 설정에 보존하도록 보정한다. 새 권한/DDL은 없으며 같은 후보·전환 절차로 배포하고 실제 API의 저장→수정→삭제→이전 키 재전송409를 재검수한다. 재고 감사 원장은 지우지 않고 검수 재고 수량0을 확인한다. 상세와 최종 상태는 [107번](../docs/04_작업기록/107_저장_수정_삭제_검수_2026-12-11.md)을 따른다.


**OPS-WRITE107-COMPLETE · 2026-12-11:** 승인된 권한/복구 SQL 운영 적용 및 PR229/main6e4a7be 배포 완료. 서버194·후보27·전환30·실제 운영 API37요청의 기대 상태 검수 통과. 2,812소스 해시·보호 환경 유지·active/NRestarts0 확인. 새 검수 구성원/식사 제거와 기존 구성원/재고 보존, 검수 재고수량0·감사 원장 유지 확인. 실제 수정 전 저장 키 재전송은201 오류에서409 차단으로 보정했다. 브라우저 폼 클릭은 세션 만료로 제외했고 실제 계정 삭제·조리 재고 복구는 별도 PG 합성 검사다. 기록·처리시간·직전c2df311 코드 복귀의 한계는 [107번 완료 기록](../docs/04_작업기록/107_저장_수정_삭제_검수_2026-12-11.md#ops-write107-complete--실제-운영-배포쓰기-완료--2026-12-11)을 따른다.


**OPS-WRITE107-SCREEN · 2026-12-11:** 실제 로그인 UI에서 목표 표시명과 compact 코드 불일치로 구성원 추가400, 외식 상세 삭제 버튼 누락을 재현했다. 다섯 표시명의 canonical 변환과 기존 개인별 삭제 UI 재사용으로 보정한다. 새 SQL/키/모델/예산 변경은 없다. 같은 소스 검증·후보/전환·코드 복귀 절차를 사용하며, 실제 화면 재검수와 최종 정리 상태는 [107번 SCREEN 기록](../docs/04_작업기록/107_저장_수정_삭제_검수_2026-12-11.md#kpi-write107-screen--로그인-후-실제-화면-검수--2026-12-11)을 따른다.


**OPS-WRITE107-SCREEN-COMPLETE · 2026-12-11:** PR231/main21f8daa 운영 배포 완료. 소스2813·서버199·후보27·전환30검수 통과. 로그인된 실제 Chrome에서 목표 선택 구성원 추가201·새로고침 유지·목표/식사량 수정, 외식 저장/조회/범위 확인/취소/동의 삭제, 새 재고17→19g→삭제·검수 구성원2명 삭제를 확인했다. 새로고침 후 원래 가족4명·재고12개와 검수 카드0개를 확인했고 유료호출/추가DDL은 없다. 상세 구간·처리시간·한계는 [107번 실화면 완료 기록](../docs/04_작업기록/107_저장_수정_삭제_검수_2026-12-11.md#kpi-write107-screen-complete--실제-화면-재검수-완료--2026-12-11)을 따른다. 코드 복귀는21f8daa 복구본 rollback.py로 직전6e4a7be에 돌아가며, 이전 UI 문제도 재발한다. DB와 감사 원장은 되돌리지 않는다.

## OPS-SPEED108 · 저장·수정·삭제 성능 개선 · 2026-12-12

상위: KPI-SPEED108-META → NFR-001. 대상/관리: kini-b·기존 Supabase, 기존 운영 담당. 확인 날짜: 2026-12-12(합성 PG/개선 전 운영 API까지). 준비: 코드/문서 PR 병합, 기존 lock/환경·권한 유지, 신규 합성 데이터만으로 측정. 실행: main 추적 파일 해시 검증 → Linux 회귀 → root 보호 백업/코드 복귀 dry-run → 후보5102 읽기 검수 → current 원자 전환/서비스 재시작 → 운영 CRUD 전후 각3회. 새 DDL/GRANT/인덱스/요금제 변경 없음.

성공 확인: 권한·명시적 삭제 확인·타 가구 거부·재전송 차단·롤백/공유 기록 보존 검사, 서비스/소스/보호 환경 유지, 새 검수 구성원/식사 제거와 검수 재고0·감사 원장 보존. 다른 사용자의 동시 재고 변화는 별도 관찰하며 임의 복원하지 않는다. 실패 대응: 해당 릴리스 root 백업의 rollback.py로 직전 코드 복귀; 업무 행/감사 원장/이미 완료된 쓰기는 되돌리지 않는다. 실제 main/배포 결과·비교 원자료는 [108번](../docs/04_작업기록/108_저장_수정_삭제_성능개선_2026-12-12.md)에 후속 기록한다([확인 필요]).


**OPS-SPEED108-COMPLETE · 2026-12-13:** PR234/main ec374e1 운영 코드 배포 완료. 기존 파스타 기능 보존, Linux213·소스2820·후보27·전환30·보호 파일/실효 환경 불변·active/NRestarts0 확인. 후보 후 다른 main7e044bb 배포를 감지해 첫 전환을 중단하고, 새 운영본과 런타임을 대조한 뒤 r2의 복구 기준을 main7e044bb으로 갱신했다. 복구 위치는 `/var/backups/kini-b/main-20261213-ec374e1-r2/rollback.py`이며 코드만 되돌린다. 실제 합성 신규 데이터 CRUD 전후 각3회 결과·시간·한계와 비식별 원자료는 [108번 완료 기록](../docs/04_작업기록/108_저장_수정_삭제_성능개선_2026-12-12.md#ops-speed108-complete--main운영-반영--2026-12-13)에 보존한다. 운영 DB/권한/요금제 변경은 없다.


## OPS-CUTOVER-1214 · 로컬 DB 정리본 통합

상위 TBL-CUTOVER-1214·NFR-007. 대상 B 서버/LG_KINI, 관리 앱·DB 통합 담당, 작성 2026-12-14. [109번 전환 절차](../docs/03_실행가이드/109_로컬_DB_운영전환.md)의 최신 운영 사본 비교·격리 PostgreSQL·DDL/DML 리허설을 통과한 후보만 main으로 병합한다. 운영 쓰기를 중지하고 관리자 전용 복구본을 만든 뒤 구조·데이터·가드를 원자적으로 전환한다. 같은 main 릴리스에서 `KINI_PRIVATE_STORAGE_VERSION=compact_v2`를 적용하며 계정 인증·동의와 Vision 원장은 보존한다. 구조 변경 후 코드만 과거 버전으로 되돌리지 않는다. 운영 실행/Chrome/음성 결과는 아직 [확인 필요].


### OPS-CUTOVER-LIVE-1214 · 적용 결과와 환경 우선순위

상위 OPS-CUTOVER-1214. 2026-12-14 PR #236/main e5999e6을 Supabase와 B 서버에 적용했다. 실제 프로세스 compact_v2·ready200과 운영 HTTP42건·가구 권한4건을 확인했다. 세부 근거와 한계는 [109번](../docs/03_실행가이드/109_로컬_DB_운영전환.md#kpi-cutover-live-1214--실제-운영-반영과-화면-검수)을 따른다.

systemd의 `EnvironmentFile` 값이 `Environment=`보다 우선하므로 단순 `Environment=KINI_PRIVATE_STORAGE_VERSION=compact_v2`만 추가하면 기존 파일의 compact_v1이 남을 수 있다. 실제로 이를 검출하고 쓰기를 중지한 상태에서 수정했다. `/etc/kini-b/compact-v2.env`에는 저장 모드 한 줄만 두고 마지막 drop-in `zz-compact-v2.conf`에 `EnvironmentFile=/etc/kini-b/compact-v2.env`를 추가한다. 기존 보호 runtime.env는 변경하지 않는다. daemon-reload·재시작 후 실제 MainPID의 환경을 프로세스 내부에서 확인하며 비밀값을 출력하지 않는다. 새 코드는 기존 v2 DB와 호환되는 릴리스끼리만 되돌린다. 새 기록이 생긴 뒤 초기 DB 복구본 전체를 복원하지 않는다.


### OPS-CUTOVER-FINAL-1214 · 호환 릴리스 재배포

상위 OPS-CUTOVER-LIVE-1214. PR #237의 main `5cbac1f` 후속 코드를 compact_v2 상태에서 재배포했다. 새 배포 아카이브의 지문, 이전 current 커밋, 실제 MainPID의 릴리스 경로, 유효 모드, ready 응답과 보호 설정 지문을 검사했다. DB는 변경하지 않았다. 이후 기록 문서만 병합한 main도 같은 방식으로 배포한다. 기능 검증 범위와 장치 한계는 [109번](../docs/03_실행가이드/109_로컬_DB_운영전환.md)·[69번](../docs/03_실행가이드/69_시연_및_검수.md), 실제 성능은 [111번 최종 결과](../docs/04_작업기록/111_로컬DB전환_성능검증_2026-12-14.md#kpi-cutover-perf-final-1214--실제-운영-재배포-후-결과)를 따른다. 실패 시 DB를 과거 값으로 덮어쓰지 않고 호환되는 v2 코드로 되돌린다.


### OPS-VOICE-AUTO-1214 · 첫 조건 입력부터 대화 자동 저장

상위 API-VOICE-AUTO-1214·KPI-VOICE-RET-TEST-09. 사용자 승인 변경은 저장 gate가 켜진 화면에서 첫 텍스트 조건/성공한 음성 인식부터 기존 대화 API를 자동으로 시작하는 것이다. 화면 조회만으로 세션을 만들지 않고, 미확인 시작/발화는 동일 ID로 복구하며 무음 미저장 fallback을 사용하지 않는다. 외부 AI 전송 동의와 명시 확인 후 1회 재추천은 유지한다.

운영 순서: 이전 main/설정 지문 및 보관 상태 고정 → 코드/API/격리 DB 검증 → 제한 앱 LOGIN과 전용 삭제 LOGIN의 실제 TLS·권한 gate 통과 → 전체 가구 목록·삭제/업무 보존·예약/실패 감시·30일 집계 로그·백업 기준 확인 → 최신 main 코드 배포 → 준비가 확인된 설정에서 두 저장 플래그 활성화 → 실제 버튼 없는 텍스트 조건/확인과 가능한 음성 경로 검수. 각 단계의 미완료를 코드 배포 성공으로 덮지 않는다. 설정은 systemd EnvironmentFile 우선순위를 포함해 실제 MainPID에서 검증한다.

실패 시 새 대화 저장은 두 플래그로 중지할 수 있지만 기존 대화 삭제 작업은 유지한다. 신규 저장 이력이 있으면 DB 전체를 이전 사본으로 덮지 않는다. 보호된 이전 설정/호환 코드로 복구하고 권한 검사 실패를 회피하기 위해 고권한 LOGIN으로 대체하지 않는다. 원문과 자격증명은 로그·Git에서 제외한다. 실제 준비/이력 이관/활성화 결과와 제한은 [110번](../docs/03_실행가이드/110_대화보관_삭제_운영적용.md), 화면 검수는 [69번](../docs/03_실행가이드/69_시연_및_검수.md)을 따른다.


### OPS-ID-SHORT-1214 · 저장 식별값 전환 배포 경계

상위 TBL-ID-SHORT-1214·ENV-VISION-ID-1214. 검토된 대화/조리/재고 계약 SQL과 데이터별 조리 연결 전환은 역할/H1 역사 import 뒤 하나의 DBA 트랜잭션으로 적용한다. 실제 row fingerprint·소유권·전체 FK/RLS/트리거·요청 nonce/hash·원장/섭취/사진 보존을 격리 PostgreSQL에서 확인한다. 소스 파일 byte SHA를 고정하고 조리 fresh-row guard는 FR 값 변경 전에 검사한다. 신규 LOGIN의 자격증명은 DB 내부 난수로 만들고 서버 공개키 암호문만 전달하며, 평문을 SQL 결과/로그/Git에 쓰지 않는다.

DB의 짧은 저장 계약과 세 코드 플래그 KINI_CONVERSATION_IDS/KINI_COOKING_LINE_IDS/KINI_INVENTORY_IDS=short_v1를 맞춘다. Vision FR canonical+wire alias도 함께 설정한다. 기존 app runtime/env와 보호된 새 연결·설정의 지문을 구분하고, DB 전환 후 UUID-only 코드/설정으로 복구하지 않는다. 보관 readiness 확인 전 자동 저장 플래그는 꺼 둔다. 실제 활성화와 정리 예약 검수 뒤 최신 main/운영/로컬 조회본을 대조하고 추가 브랜치를 정리한다.


**OPS-ID-PHASE1-1214 · 실제 배포 순서** — 상위 OPS-ID-SHORT-1214. 별도 Vision PC는 Git의 실제 시연 기록에서 DB 직접 연결을 사용했으며 현재 기기/실행 상태는 Git에 보관돼 있지 않다. 재고 쓰기 연속성을 위해 1단계는 자동 대화 저장·최소권한 보관·H1 시연 이력·CV/CT·조리 L 및 취향 분석 연결을 배포한다. 이때 KINI_CONVERSATION_IDS=short_v1, KINI_COOKING_LINE_IDS=short_v1, **KINI_INVENTORY_IDS=legacy_uuid**이며 fridges/inventory_items/inventory_events/current_stock의 실제 UUID 계약은 그대로다.

2단계는 Vision PC 동기화를 멈추고 코드·설정을 맞춘 뒤 FR/II/IE를 전환한다. 기존 queue/state/갤러리·촬영 파일은 삭제하지 않는다. 최신 main은 두 계약을 지원하며 실제 ID DDL 전 flag만 short_v1로 바꾸지 않는다. DB 전환 뒤 실제 소유 FR ID와 기존 wire UUID를 함께 설정해 재개하고 읽기 점검·실제 촬영·재전송 중복 차감을 확인한다. PC에 미커밋 변경이 있으면 덮어쓰지 않고 보존한다. 전체 동시 합본 검증은 별도 보관하고 운영 1단계 artifact/지문을 구분한다.


### OPS-SIGNUP-REDEPLOY-1214 · 회원가입 SQL 호환과 main 재배포

상위 API-LGK-SIGNUP-1214·KPI-SIGNUP-REDEPLOY-1214·NFR-007. 대상 운영 B 서버/LG_KINI, 관리 앱·DB 담당, 실제 확인일 2026-12-14 11:25 KST, Codex(전다정 작업 지원). 사용자가 최신 main 검수·가입 함수/권한 적용·재배포와 기존 데이터/환경 보존을 승인했다. 검수 시작 시 고정한 main은 `c0e12c3be16a8257f4edce61cb8cf71f73cc9346`이며, 진행 중 후속 PR242가 병합된 `df3de44`는 이 배포 완료 범위가 아니다.

- 준비: 기존 current `24199c0156ca`, 보호 파일·실효 환경·SQLite 원장 3개 일관 사본·두 가구의 앱 조회 가능 30개 범위 지문을 `/var/backups/kini-b/redeploy-c0e12c3-20261214`에 root 전용으로 보관했다. 로컬 기존 미커밋 작업은 보존하고 별도 브랜치에서 검수했다.
- DB 실행: [회원가입 SQL](../app/db/lg_kini_household_signup.sql)의 동일 5인자 함수 계약을 사용한다. 운영 compact_v2의 `accounts.id`는 text이며 기본값이 없으므로, 가입 함수 내부에서 계정 INSERT를 `SHARE ROW EXCLUSIVE` 잠금으로 직렬화하고 기존 H 번호 최댓값+1을 6자리로 생성한다. 999999를 넘으면 자르지 않고 실패한다. UUID 기본값이 있는 기존 구조는 기존 INSERT를 유지한다. 기존 행·ID·기본값·환경을 바꾸지 않는다. 함수는 스키마 소유자 SECURITY DEFINER/search_path=pg_catalog이며 PUBLIC 실행을 회수하고 kini_app에 EXECUTE만 부여한다. 계정 테이블 직접 INSERT 권한은 추가하지 않는다.
- 운영 검증: DDL/가입 호출 전체 롤백 리허설 뒤 같은 함수·권한을 적용했다. 15개 private 테이블의 기존 행 수/내용 해시는 동일했다. 실제 kini_app LOGIN/TLS로 main HTTP 가입 어댑터의 201·H ID·식사시간·선택 동의를 검증하고 전체 검수 트랜잭션을 롤백했다. 신규 검수 계정은 남지 않았다. 관리자 postgres가 kini_app으로 SET ROLE할 권한은 없으므로 역할 승격으로 우회하지 않았다.
- 코드 전환/성공: 같은 main 아카이브를 새 릴리스에 풀고 기존 venv를 재사용했다. 후보 14건 뒤 current 원자 전환·kini-b 재시작·운영 14건, 전체 2,873개 파일 해시, SQLite 3개 논리값/무결성, 업무 지문·보호 파일·실효 환경 동일, active/NRestarts0를 확인했다. HTTPS ready200과 기존 세션 복원·홈·가족4명·집 설정 식사시간 표시를 실제 Chrome에서 조회했고 저장하지 않고 닫았다. 실제 운영 신규 가입의 영구 저장/물리 음성 E2E 검사는 아니다.
- 실패 대응: 위 복구 폴더의 `deploy_main.py rollback`은 기본 dry-run이며 `--apply` 시 current가 이 릴리스일 때만 직전 호환 v2 코드로 복귀·앱 재시작·ready를 확인한다. DB·원장·환경을 되돌리지 않는다. 가입 함수는 직전 코드에도 영향을 주지 않으므로 코드 복귀 때 임의 삭제하지 않는다. 후속 current 변경 뒤 이 복구 명령을 재사용하지 않는다.

운영 함수 `prosrc` SHA256은 `9a7a6069579fd4f83139fe2d14a929bd927600b7220a652a7decab6a30e5ed9c`이다. 운영 입력 SQL과 저장소 보완 SQL 본문은 공백·주석을 제외해 일치 확인했다. 배포 아카이브의 SQL 파일은 c0e12c3 원본이며 DB에 적용한 보완본과 구분한다. 보완 SQL·동시가입 회귀 검사를 후속 통합 채팅에 인계했으며 Git 반영은 별도 확인 대상이다. 상세 검사 결과·실패한 기존 테스트의 범위는 [69번](../docs/03_실행가이드/69_시연_및_검수.md#kpi-signup-redeploy-1214--main-가입운영-검수)을 따른다.

## API-DEPLOY-VOICE-DYNAMIC-01 · 동적 보관 범위 (2026-12-14)

상위: API-DEPLOY-VOICE-003, API-VOICE-RET-DYNAMIC-01. 기존 정적 UUID 목록 기반 제안은 [110번 동적 범위 절](../docs/03_실행가이드/110_대화보관_삭제_운영적용.md)의 절차로 대체한다. DBA가 `app/db/voice_retention_scope.sql`을 검토 트랜잭션에 포함하고 전용 worker에 전체 코드 archive(app/scripts/vision)를 고정 공급한 뒤 실제 TLS gate·동적 dry-run을 통과해야 한다. 서비스 예시는 `--discover-accounts`를 사용하며 일반 앱의 accounts 전역 권한을 늘리지 않는다. 함수의 정확한 정의·소유자 BYPASS·ACL/역할 경계가 달라지면 실패한다. journal namespace는 전용 `kini-voice-retention`이고 성공한 동적 조회의 0건만 정상 완료로 인정한다. 보관 SQL·예약·설정·서비스 교체는 이 문서 작성으로 운영 실행된 것이 아니다. 실패 시 새 저장을 켜지 않고 110번 복구 절차를 따른다. 운영 DB·실제 OS/TLS·정규 예약 결과는 [확인 필요]. 신규 정책 결정 없음.

## OPS-FRIDGE-F-1214 · 현재 F 냉장고 호환 준비

상위 API-VISION-F-1214·KPI-FRIDGE-F-1214. 대상 기존 kini-b·별도 Vision PC, 관리 앱/배포·Vision 담당. 2026-12-14 실제 읽기 확인으로 운영 F/I/E 저장 형식을 기준으로 한다. 미적용 FR/II/IE DDL·wire 뷰를 적용하거나 예전 UUID DB로 복원하지 않는다.

준비: 최신 운영 구조/객체/기존 대응을 고정하고 보호된 원본 메타데이터를 보존한다. 실행: 같은 비공개 버킷의 이전 사진을 F 경로로 복사·바이트 검증한 뒤, 그동안 새 촬영이 없음을 exact CAS로 확인하여 경로 한 필드만 연결한다. 복사본이 다르거나 소유·프로젝트·원본이 달라지면 중단한다. 현재 앱 역할에 UPDATE 권한이 없으면 권한을 넓히지 않고 별도 검토한 DBA CAS로 처리한다. Storage 원본은 삭제하지 않는다.

성공: 최신 main 후보에서 양가구 읽기·기존 사진 서명/표시, 기존 행·재고/원장·모든 기존 sequence 보존을 확인한 뒤 코드 전환한다. 실패: CAS가 새 촬영을 덮어쓰지 않게 전체 롤백하고 원본 객체/새 복사본을 보존한다. DB F를 UUID로 복원하거나 예산 원장을 초기화하지 않는다. 운영 복사·CAS·배포 결과는 아직 [확인 필요]이며 합성73통과를 실제 기기 검수로 표시하지 않는다. 환경 기준은 [66번](../docs/03_실행가이드/66_environment.md), 검수는 [69번](../docs/03_실행가이드/69_시연_및_검수.md#kpi-fridge-f-1214--현재-f-냉장고-호환-검수)를 따른다.


## OPS-VOICE-LIVE-1214 · 운영 전환 완료와 복구 경계

상위 API-DEPLOY-VOICE-DYNAMIC-01·OPS-VOICE-LIVE-1214. 2026-12-14 main590d47eda418/compact_v2에서 제한 runtime·삭제 worker, 대화 CV/CT, 두 저장 플래그1을 실제 적용했고 ready200·기존 Chrome 세션 복원·자동 저장/확정/이력/결과 연결을 검수했다. 전체 SQL 재실행 없이 적용 상태를 확인하고 비대화12표 및 기존35대화행 해시를 대조했다. 실제 삭제13/26/52와 유효27/54/108 보존, OS sandbox/TLS/가구 격리,03:00 삭제 및03:30 journal 확인 타이머 활성·수동 성공을 확인했다. 정규 예약의 다음 실행은 별도 확인 대상이다.

앱/worker source와 보호 보고서·실행 전 백업을 유지한다. 실패 시 CV 호환 제한 연결/코드를 유지하고 새 저장을 끄는 복구를 사용하며 UUID 구DB·과거 업무 카운트·예산 원장으로 되돌리지 않는다. 미래 백업은 대화3표를 제외한다. 실제 준비·성공·실패 절차는 [110번 현재 운영 결과](../docs/03_실행가이드/110_대화보관_삭제_운영적용.md#ops-voice-live-1214--실제-활성화저장만료-삭제-완료), 환경은 [66번](../docs/03_실행가이드/66_environment.md), 검수 범위는 [69번](../docs/03_실행가이드/69_시연_및_검수.md#kpi-voice-live-1214--실제-자동-저장과-만료-삭제)을 따른다. 실제 F/I/E Vision 값과 사진을 보존했고 나머지 ID 전환은 이 결과와 분리한다.


## OPS-INVENTORY-BATCH-PREP-1214 · 재고 후보 읽기 왕복 축소 준비

상위 OPS-VOICE-LIVE-1214·KPI-INVENTORY-BATCH-PREP-1214. 대상 kini-b 재고 후보 GET, 관리 앱/배포 담당, 확인 2026-12-14. 별도 내부 앱의 2경로 읽기 전용 프로파일에서 연결·인증·순차 조회 시간이 대부분이었으며 이 결과를 운영 HTTP 지연이나 DB 서버 실행 시간으로 해석하지 않는다. `/api/data/inventory/recipes`의 독립 재고/배포 gate SELECT 두 개만 같은 가구 범위·트랜잭션의 `read_batch`로 묶고 승인된 배포를 후속 레시피 조회에 전달한다. 수량·만료·중량 미확정·저장 분류·재료·순위와 approved/published 검사는 보존한다. 공유 캐시·권한·DB/환경 변경은 없다.

준비: 후보 코드의 전체 응답 동등성·가구 격리·미승인 배포·batch 미지원 fallback 검사를 통과한 뒤 배포 후보에 포함한다. 성공 확인: 실제 배포 후 같은 HTTP 경로·표본 수로 지연과 응답을 비교한다. 실제 운영 속도 개선은 아직 [확인 필요]다. 실패: 기존 순차 조회 코드로 복구하며 업무 행·ID·원장·동의를 되돌리지 않는다. 상세 합성 검수와 실제 측정 구분은 [69번](../docs/03_실행가이드/69_시연_및_검수.md#kpi-inventory-batch-prep-1214--재고-후보-조회-묶음-검수)을 따른다. 사람이 결정해야 할 것: [먼저 결정] 후보 배포 시점과 실제 HTTP 개선 확인은 통합 담당이 최종 검토한다.


## OPS-CODE-2EF-1214 · 호환 코드 선배포와 기존 설정 보존

상위 OPS-VOICE-LIVE-1214·OPS-INVENTORY-BATCH-PREP-1214. 2026-12-14 main2ef1f49b4b87/compact_v2를 kini-b에 코드만 배포했다. 전체 Git source2911개 byte SHA와 변경46개를 검증하고 후보5102의 공개·미인증14검사, 제한 runtime/TLS/RLS의 두 가구 재고·가족 GET 본문 검사를 통과한 뒤 current를 전환했다. 실제 인증 Chrome 새로고침·재고13개·사진1080×1920·최근7일 영양/식사 조회가 정상이다. 앱 PID413605/NRestarts0, 대화 저장·보관 플래그와 worker590d·두 예약·보호 설정 및 기존 가시 행/SQLite를 보존했다. 이 결과는 후속 private/catalog/nonce 데이터 전환 완료를 의미하지 않는다.

첫 후보 준비 확인은 클라이언트3초 제한으로 실패했고 운영 current를 바꾸지 않았다. 앱 ready 내부 제한12초보다 긴20초로 운영자 도구만 수정한 뒤 같은 소스 후보를 재검증해 통과했다. 데이터 복원·권한 확대·앱 소스 완화는 없었다. 실패 복구는 데이터/스키마가 그대로인 코드 전환에 한해 이전 호환 코드로 복귀하며, 후속 DDL 이후 이 코드-only 복구 절차를 그대로 사용하지 않는다.

실제 성능과 표본 한계는 [69번 KPI-CODE-2EF-1214](../docs/03_실행가이드/69_시연_및_검수.md#kpi-code-2ef-1214--운영-http와-chrome-후검수)를 따른다. 사람이 결정해야 할 것: 이 코드 선배포의 추가 결정은 없다. 남은 DB 전환은 별도 격리 검증·최신 데이터 보존 guard를 통과한 뒤 적용한다.


## OPS-SERVICE-FINAL-PREP-1214 · main 배포 완료와 후속 DB 전환 준비

상위 OPS-CODE-2EF-1214·NFR-007·NFR-032. 작성·실제 확인 2026-12-14, Codex(전다정 작업 지원). 실제 운영 main은 `2592ef7ba5ef41136a81f101f630cf5b3e74ff1a`, current는 `/opt/kini-b/releases/main-20261214-2592ef7ba5ef-compact-v2`, PID418040/NRestarts0다. 코드 아카이브 2,918개 파일과 변경66개를 검증하고 후보14검사·제한 runtime/TLS의 양가구 읽기와 격리·운영 전환 후 보존 검사를 통과했다. 기존 설정·SQLite 원장·대화 worker·삭제/감시 타이머는 보존했다. 보호된 배포 상태는 `/var/backups/kini-b/code-only-live-2592ef7-20261214/`에 있다.

준비: `scripts/build_private_identity_review.py --admin-metadata`와 `scripts/build_catalog_identity_review.py`는 동일 search_path/UTC의 full-admin metadata·실제25표 행수·schema/ACL/sequence 지문을 잠금 뒤 검증하는 기본 차단 SQL을 생성한다. 캡처 설정은 catalog builder의 `CAPTURE_SETTINGS_SQL`, 해시 식은 `FRESHNESS_SQL`을 그대로 사용한다. cooking 원행과 함수 metadata도 같은 설정에서 새로 읽는다. protected input/output·비밀값·원본 snapshot은 Git에 넣지 않는다. catalog는 private 적용 후 새 관리자 metadata로 다시 생성하며 기존 allocator/sequence가 있으면 리허설도 중단한다. 생성 SQL의 차단 해제는 실행 승인을 뜻하지 않는다.

실행·성공 기준: 단일 writer/정지한 Vision과 최신 실행 코드 확인→fresh 비대화12표 및 catalog10표 보호 백업→private 전체 롤백·행/기존 sequence/ACL 보존→private 적용→catalog 직전 재캡처·전체 롤백→catalog 적용→server/inventory nonce→플래그·API/Chrome 재검수 순서다. auth/storage 시스템 영역과 F/I/E ID는 전환 대상에서 제외한다. 대화3표 원문은 새 백업에 복제하지 않는다. 실패 시 트랜잭션을 중단하고 최신 원본을 유지한다. DDL 후 UUID-only 코드·과거 DB로 되돌리지 않는다.

현재 DB UUID 전환·H1 이력 복사는 **미적용**이다. 현재 조리 line flag는 legacy_uuid, CV/CT 및 자동 저장은 활성 상태다. `scripts/build_household_record_transfer.py`는 canonical short/N23 snapshot·실제 allocator 결과로 역할별 매핑과 원본6표×2가구 CAS를 생성한다. recipe availability가 없거나 누락 레시피가 있으면 실행 gate를 바꿔도 중단한다. 정상 meal trigger에 따른 취향 분석 무효화를 되돌리지 않는다.

사람이 결정해야 할 것: [먼저 결정] H2의 기존 누락 레시피 `10000recipe:6942600` 관련 활성2/완료1 조리의 처리 범위. 기존 오류를 복구할지 관련 기록 묶음을 보류할지 사용자에게 확인 중이다. 원천 보관2행은 ID/URL만 있고 steps가 없어 임의 복원할 수 없다. 브라우저의 로컬 파일 URL 열기는 보안 정책으로 차단됐으며, 이 경로를 우회한 SQL 실행은 하지 않았다. 코드 배포의 실제 성능·화면 범위는 [69번 후속 검수](../docs/03_실행가이드/69_시연_및_검수.md#kpi-service-final-prep-1214--배포-후-실측과-복사-차단)를 따른다.


**OPS-SERVICE-FINAL-FOLLOWUP-1214** — 상위 OPS-SERVICE-FINAL-PREP-1214. 사용자 후속 회신으로 누락 레시피 기존 오류의 복구 검토를 이번 범위에 포함했다. 위의 범위 확인 대기는 이 승인으로 해소됐으며 실제 복구 적용 승인을 뜻하는 검증 완료 기록은 아니다. 보관 URL·외부 원문·과거 physical row·private 조리의 의미 대조 결과는69번 후속 항목을 따른다. 현재 UUID DDL/H1 복사는 여전히 미적용이다. 사람이 결정해야 할 것: [먼저 결정] 정확한 동일 레시피를 찾지 못한 기존 조리의 실제 처리 방식. 원문과 다른 메뉴를 같은 레시피라고 복구하지 않는다.


## OPS-SERVICE-IDENTITY-LIVE-1214 · 개인 ID 적용과 나머지 단계 진행

상위 OPS-SERVICE-FINAL-PREP-1214·NFR-007·NFR-032. 작성·실제 확인 2026-12-14 Codex(전다정 작업 지원). 앞선 미적용/복구 범위 대기 기록 이후 사용자 승인과 실제 검증을 반영한 중간 상태다. Vision 중지 확인 후 운영 main2592ef7의2,918개 source·환경·SQLite3개·양가구15표 hash를 보호하고 앱/알림/retention/monitor writer를 정지했다. 보호 상태는 `/var/backups/kini-b/identity-live-20261214-v1/`에 있다.

개인 ID는 실제 롤백 리허설에서 schema/ACL/sequence·조리 UUID 계약·백업 rollback을 확인한 뒤 커밋했다. admin-only 암호화12표 백업을 root GPG로 복호화하여 원문 SHA와 scope/행수를 확인했고 conversation3표 본문은 제외했다. 기본 GPG primary-only 공개키는 pgcrypto 호환 문제가 있어 암호화 subkey를 추가한 v2를 실제 pgcrypto→GPG roundtrip으로 검증했다. 원래 key/snapshot은 보존했다.

카탈로그는 full-admin10표260,552행 기준이다. 운영 rollback 실행의 최종 응답은 장기 HTTP 연결 오류로 수집하지 못했으므로 성공으로 합산하지 않는다. 이후 전체25표 count와 원 schema/ACL/sequence hash가 동일함을 확인했다. 같은 source-equality/private-fact guard를 유지한 실제 transaction을 bounded600초로 실행 중이며, 전체 비교를 통과한 COMMIT과 durable encrypted backup을 확인하기 전 완료로 표시하지 않는다. server/inventory nonce·최종 flag·H1 복사는 아직 적용 전이다.

기존 결손6942600의 정확한 원본은 보호 snapshot의 MFDS 식혜 팥빙수(external1001)로 확인했다. recipe13필드·재료6행·published release/approved registry/source record를 독립 대조했다. 원 external6942600을 부활시키거나 active pointer를 바꾸지 않는다. 복원은 원 release에 신규 R 한 객체와6links만 추가하고, H1 복사본의 명시적인 잘못된 참조 역할만 교정한다. 원 H2·기존 H1 수치와 UNKNOWN은 유지한다. 설치/검수는 [API-OWNED-RECIPE-1214](../docs/02_기술문서/08_음성조리_대화_API_및_팀연결.md#api-owned-recipe-1214--기존-조리의-보존-mfds-참조)를 따른다.

nonce builder는 RC/동일pathUTC와 잠금 후 함수 pin 검사, 알려진7역할의 실효 schema/table/column 거부를 사용하며 ciphertext grant도 하지 않는다. 새 소유 조리 함수는 nonce의 기존33함수 pin 적용 이후 설치한다. 함수 설치 성공을 먼저 확인하고 이를 호출하는 runtime을 배포한다. canonical private/cooking은 short_v1, server/inventory nonce는 n23_v1, inventory IDs는 기존 legacy_uuid 호환 flag를 유지한다. 과거 UUID-only 코드나 snapshot으로 되돌리지 않는다. 사람이 결정해야 할 것: 추가 제품 정책 결정 없음. 운영 적용과 후검수는 완료 후 별도 기록한다.


## OPS-CATALOG-SPACE-1214 · 전환 공간 부족 대응과 호환 서비스 재개

상위 OPS-SERVICE-IDENTITY-LIVE-1214·NFR-007·NFR-032. 2026-12-14 실제 운영 로그에서 catalog 실행의 실패를 확인했다. 19:30~31 KST rollback 시도는 statement timeout, 19:42:14 KST 실제 적용 시도는 SQLSTATE53100/No space left on device였다. 후자의 정확한 단계는 `ALTER TABLE sources.evidence ALTER COLUMN release_id TYPE text USING release_id::text`다. UI 연결 오류를 DDL 성공으로 해석하지 않는다. catalog backup schema/allocator 부재·기존UUID physical type·25표count/schema/ACL/sequence 보존을 확인했고 catalog/nonce/H1은 미적용이다. 원본/보호 backup을 삭제하거나 유료 용량을 변경하지 않았다.

장기 정지를 끝내기 위해 이미 커밋된 private/cooking 계약의 두 flag만 short_v1로 설정해 기존 main2592 서비스를 PID422267로 재개했다. server/inventory nonce는 기존 unset, inventory IDs는 legacy_uuid를 유지했다. 다른 환경 값·SQLite3개·양가구 행수 보존과 원래 timer 재활성화를 확인했다. 실제 로그인·대표16GET200, CS/원UUIDalias 동일 조리200, 기존 자동저장 대화200, 타가구HTTP403/양가구RLS와 조회 전후hash동일을 확인했다. 자동 저장 신규 mutation·재고 차감은 이 검수에서 수행하지 않았다.

공간 개선: catalog fragment는 raw 전체행 TEMP와 expected 전체행 TEMP를 중복 보관하지 않고 locked9표 UNION에서 expected를 직접 만든다. evidence의 id/release_id는 한 ALTER에서 변환해 같은 표를 두 번 다시 쓰지 않는다. 원본 영양/재료/시간/권한/원문 보존의9표 EXCEPT ALL, registry/private hash, 암호화10표 backup·CAS·기본 차단 gate는 유지한다. 실제 재시도는 새 source hash와 fresh full-admin metadata, 단일 writer 및 보호 checkpoint로 준비한다. 기존 실패 packet/hash는 보존하고 새 산출물로 구분한다. 공간 최적화가 운영에서 성공했다는 기록은 아직 아니다.

PR256은 main4b92745로 병합했으며 source2,925개를 별도 release로 검증·준비했다. 현재 활성 서비스는 호환 확인한2592이고 새 release는 아직 전환하지 않았다. 추가 설치 함수와 DB 계약 확인을 마친 뒤 운영 배포한다. 사람이 결정해야 할 것: 현재 추가 정책 결정 없음. 공간 최적화로도 필요한 여유 공간을 확보하지 못하면 실제 측정 근거와 대안을 정리하고 범위를 확인한다.


## OPS-NONCE-LIVE-1214 · 서버·재고 요청 키 실제 적용

상위 OPS-SERVICE-IDENTITY-LIVE-1214·OPS-CATALOG-SPACE-1214·NFR-007. 카탈로그와 nonce SQL/codec의 의존성이 분리됨을 독립 검토한 뒤, 공간 검증 중인 catalog보다 nonce를 먼저 적용했다. 따라서 기존 catalog metadata packet을 재사용하지 않고 nonce 이후 상태로 full-admin 지문·행수를 다시 캡처해야 한다.

실제 결과: private 함수33개 pin 일치·단일 writer 정지→server/inventory nonce 운영 rollback 리허설 통과→양가구15표 hash/schema 동일·백업 schema rollback 확인→실제 COMMIT→admin-only12표 백업 export/root GPG 복호화·원문 SHA 검증을 완료했다. conversation3표 원문은 백업에서 제외했다. 앱은 PID424367, private/cooking short_v1·server/inventory nonce n23_v1·inventory IDs legacy_uuid로 재개했다. 다른 환경·SQLite3개·scope 행수는 보존했고 runtime의 백업 접근 거부도 확인했다. catalog는 기존 UUID 계약을 유지한다.

실제 후검수: 기존 로그인·CS/원UUID alias 동일 조리200·기존 자동저장 대화200·타가구HTTP403·양가구RLS·조회 전후15표hash동일. 신규 대화/식사/재고 mutation은0이다. nonce 전환 전·후 보호 상태는 `/var/backups/kini-b/identity-live-20261214-v1/`의 별도 receipt와 암호화 백업으로 보존한다.

알림 worker는 같은 project/기존kini_app/TLS·정책·계정·스케줄을 유지하고 앱과 같은 identity flag 파일을 마지막 EnvironmentFile로 추가했다. 기존 compact_v1 분기는 당분간 유지해 가족 설정 시각·끄기 설정을 보존했다. 원 unit 바이트는 보호 백업했다. dry-run은 applied=false/changed=0·scope hash 보존, 다음 실제 timer 실행도 success를 확인했다. 최초 transient dry-run은 EnvironmentFile 목록을 단일 경로로 전달한 실행 설정 오류로 코드 실행 전에 실패했고, 경로별 반복 property로 바로잡은 두 번째 실행을 성공으로 기록한다. 19:00 UUID cast 로그의 현재 worker 귀속은 확인하지 못했으므로 원인으로 단정하지 않는다.

최신 코드의 compact_v2 알림은 일반 조회/평가 두 경로 모두 household_meals를 사용하도록 고친다. 이를 배포한 다음 worker storage flag도 v2로 맞추고 같은 dry-run/설정 보존을 확인한다. API나 사용자 알림 정책 변경은 없다. catalog/H1/최신 main 운영 전환과 최종 Chrome 검수는 아직 남아 있다. 사람이 결정해야 할 것: 추가 정책 결정 없음.


**OPS-CATALOG-SPACE-1214-V2** — 상위 OPS-CATALOG-SPACE-1214. 한 표의 expected 전체행만 단일 TEMP heap에 넣고 해당 표 변환·양방향 EXCEPT ALL·작은 count/hash 증빙 기록 뒤 TRUNCATE로 재사용한다. 현재 transaction에서 만든 heap/TOAST filenode가9회 재사용되고 staging heap이0으로 돌아가는지 native로 확인했다. 매 표 직전 초기 원본 digest를 다시 확인해 미래 표의 부작용을 차단하고, 마지막9표 digest로 이미 검증한 표의 후속 변형도 차단한다. 본문·영양·권한·원문 보존을 해시 검사만으로 대체하지 않는다. PG17 native21개와 builder20개 통과, 새 대형 clone의 실제 적용·공간 측정은 진행 중이다. 앞선 첫 최적화의 partial235,938행은 rollback/commit·backup1,850청크를 통과했지만 관측 DB파일 약1.11GB, 공유WAL 포함 약1.75GB였으므로 이를 운영2GB 적합성 보장으로 사용하지 않는다. 원 v1·v2 packet/fixture/측정은 별도로 보존한다.

## OPS-CATALOG-SPACE-1214-V3 · 큰 JSON 표의 분할 검증

상위 OPS-CATALOG-SPACE-1214-V2·NFR-007. v2의 partial 235,938행 격리 검증은 rollback 206.467초·commit 219.178초, 전후 원행/권한/RLS·원천 원문·비관련 private 보존과 364회 실제 권한 조회 일치를 확인했다. 관측 DB·임시 파일 최대 약867MB와 생성 WAL 약507MB를 운영 현재 크기에 더하면 2GB의 충분한 여유를 입증하지 못했다. 이 수치를 운영 전환 성공 또는 실제 가용 공간으로 표시하지 않는다.

v3는 큰 JSON 표 ingredients·recipes·evidence를 최대128행씩 처리한다. DDL 전후 원행 JSON SHA 일치, 고정 원ID·원행 SHA에 의한 누락/미래 chunk 변경 차단, chunk 전체행의 양방향 EXCEPT ALL, 마지막 전체 count/digest를 유지한다. 한 chunk의 expected 본문은16MB를 넘으면 거절하고 작은 TEMP 키/해시와 단일 본문 heap을 재사용한다. 나머지6표의 전체행 검증·10표 암호화 백업·registry/private·ACL/RLS 보존은 유지한다. PG17 native23개·builder20개 통과, 별도 대형 clone의 실제 공간 측정은 진행 중이다. 운영 재시도는 측정 근거·nonce 이후 fresh 관리자 지문·writer 정지 checkpoint를 확인한 뒤 준비한다.

운영 원천 조회에서는 MFDS 1001의 published/approved 릴리스, 정확한 revision/import_reference·source_record payload SHA 일치와 원 recipe 부재를 확인했다. active pointer는 NULL이다. 정확한 원본1객체·6links 복원은 catalog 전환 뒤 별도 guard로 수행하며 원천 포인터는 변경하지 않는다. 사람이 결정해야 할 것: 현재 추가 정책 결정 없음.

## OPS-CATALOG-SPACE-1214-V4 · 중간 행 버전과 WAL 축소

상위 OPS-CATALOG-SPACE-1214-V3·NFR-007. v3 대형 rollback은244.412초·전후 보존을 통과했지만 DB/임시 공간 최대856,756,224bytes, 생성 WAL509,005,072bytes로 v2 대비 약1.23% 감소에 그쳤다. 운영에 재시도하지 않았다. v4는 같은 chunk 행의 ID·release·JSON을 하나의 UPDATE에서 갱신해 중간 tuple과 중복 WAL을 줄인다. 변경 없는 행 건너뛰기·SQL NULL/JSON null 원형·기존 exact proof는 유지한다. 실제 PG17 native24개(행별 UPDATE1회 관측 포함)·builder20개 통과, 대형 v4 rollback/commit 측정은 별도 진행한다.

운영 용량 판단은 clone의 DB/임시 공간 최대치에 live와 clone의 초기 DB 크기 차이, 현재 live WAL·해당 실행에서 발생한 WAL·SYSTEM을 더해 보수적으로 검토한다. partial 대비 운영 추가24,614행의 새 heap/인덱스/백업/WAL 성장과 sampling 간격·WAL segment 반올림·운영 여유도 고려한다. 공유 WAL 누적값과 해당 실행 발생량을 중복 합산하지 않는다. 원본·암호화 백업 삭제나 유료 용량 변경은 하지 않는다. 추가 정책 결정 없음.

**OPS-CATALOG-SPACE-1214-V4-RESULT** — 상위 OPS-CATALOG-SPACE-1214-V4. 대형 partial235,938행의 v4 rollback253.826초·commit265.203초와 전후 보존 감사를 통과했다. 관측 DB/임시 peak는 rollback801,923,072bytes/commit784,887,808bytes, 발생 WAL은464,065,568/451,014,960bytes다. 9표 전체행 proof·1,850청크/235,938행·364회 역할/RLS 조회와 ACL·column ACL·policy 식·원천/비관련 private 보존을 확인했다. clone에서 개인 recovery key로 GPG 복호화한 결과는 아니다.

운영 읽기 집계는260,552행/JSON430,436,069bytes, clone은235,938행/414,347,344bytes로 차이24,614행/16,088,725bytes다. 운영 WAL은352,321,903bytes이며 current7/B 뒤 같은 timeline의16개16MiB 파일(268,435,456bytes)이 이미 연속 할당돼 있었다. wal_init_zero/recycle on·16MB segment·slot 없음·wal_keep_size0·archive 실패0을 확인했다. 이미 할당된 미래 파일을 새 증가분에 다시 더하지 않되, 과거 segment recycle는 여유로 계산하지 않는다. full 추가 행 성장·segment 반올림·측정 간격·운영 reserve 검토 전 실제 catalog 실행 여유가 확정됐다고 기록하지 않는다. CHECKPOINT·slot/backup 삭제·설정 변경은 수행하지 않았다.

## OPS-FINAL-1214 · 최신 main·H1·알림 운영 반영

2026-12-14 실제 반영 완료: 최신 main `ff316d396b18970453b7f46e6574f7a0541ca8b8`을 활성화했고 live/ready 및 주요 화면·정적 자산이 200을 반환했다. 보호 API는 미인증 요청을 401, 잘못된 회원가입을 400으로 거부했다. H1 통합 후 기대 건수를 확인했다.

알림 타이머 3개를 active로 전환했고 공용 identity 환경에 `KINI_PRIVATE_STORAGE_VERSION=compact_v2`를 추가했다. 원본 unit·환경 백업과 backup schema는 삭제하지 않았다.
