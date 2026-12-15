# API 서버 배포·점검·복구

**API-DEPLOY-GUIDE-001 · 상위 API-ENV-001.** 대상: 기존 KINI B 서버 및 새 전용 서버. 관리: 배포 PR 담당자와 DB 담당자. 문서 정리: 2026-12-15. 아래 절차는 저장소의 설치 파일과 2026-12-14까지의 운영 기록을 기준으로 정리했으며, 이 정리 과정에서 서버를 재검증하거나 배포하지 않았다. 마지막 운영 관측·변경 범위는 [배포 운영 이력](../docs/04_작업기록/112_배포_운영_이력.md#ops-final-1214--최신-mainh1알림-운영-반영)과 [대화 보관 운영 적용](../docs/03_실행가이드/110_대화보관_삭제_운영적용.md)을 확인한다.

## 배포 자산

| 경로 | 용도 |
| --- | --- |
| `deploy/api/` | API 서비스 설치, systemd, Gunicorn, 의존성 잠금. `.example`과 선택 설정은 운영 자동 설치 대상이 아니다. |
| [`deploy/lg-kini-greenfield/`](lg-kini-greenfield/README.md) | LG_KINI DB 변경 SQL. 적용·원복·수동 실행·후보·과거 시연 자료를 구분한다. |
| `deploy/local/` | 선택적 로컬 Redis 설정. |
| `deploy/network/` | Tailscale 중계 우회 운영 설정. |

기존 A/단계별 배포 파일은 제거했다. 이전 시연 참조 SQL은 `tests/sql/step2_demo_references.sql`에 있다. 날짜별 배포·검수·결정과 당시 경로는 [작업 기록](../docs/04_작업기록/112_배포_운영_이력.md)에 보존한다. 환경 변수·보호 경로의 기준은 [66번](../docs/03_실행가이드/66_environment.md), 기능 검수는 [69번](../docs/03_실행가이드/69_시연_및_검수.md)이다.

## 준비 조건

1. 대상 서버, 검토한 릴리스, 현재 `kini-b` 상태와 `/opt/kini-b/current` 대상을 확인한다. 현재 서비스의 systemd unit·drop-in·EnvironmentFile 적용 순서를 확인하고 보호 파일의 값은 출력하거나 저장소에 복사하지 않는다.
2. 이전 릴리스·unit·drop-in·보호 환경을 복구 가능한 위치에 백업하고, DB 변경이 있으면 별도 검토한 SQL과 원복 절차를 확정한다. 설치기는 DB 마이그레이션이나 실데이터 이전을 수행하지 않는다.
3. LG_KINI 연결을 사용하는 경우 `KINI_DB_CONTRACT=lg_kini_v2`, `KINI_DB_SCHEMA=kini_private`, 제한된 `kini_app` 역할과 `verify-full` TLS·CA를 확인한다. `python scripts/ops/check_server_db.py` 읽기 전용 gate를 통과한 뒤 해당 가구의 인증·격리를 검수한다. 구 계약 마이그레이션을 LG_KINI에 실행하지 않는다.
4. 후보 릴리스와 잠금 의존성을 검토하고 기존 보호 설정·현재 서비스의 경로와 일치시키며, 별도 후보에서 `live`·`ready` 및 비인증 차단을 검사한다. 후보 통과는 운영 전환 완료를 뜻하지 않는다.

## 새 서버 초기 설치

검토한 릴리스 루트에서 `sudo sh deploy/api/install.sh`를 실행한다. 이 스크립트는 전용 계정·venv·서비스·피드백 옵션을 준비한다. 환경 파일이 없을 때만 공통 예시를 복사하고 합성 DB 경로를 설정한다. 새 전용 서버의 합성 준비에만 `deploy/api/prepare-synthetic.sh`를 사용한다. 기존 운영 서버는 설치 스크립트를 재실행하기 전에 현재 unit override와 릴리스별 `.venv` 경로를 대조한다. 설치 완료만으로 실제 DB·모델·계정이 준비된 것은 아니다.

## 운영 전환과 성공 확인

백업·후보 검사·현재 릴리스 재확인 후 승인된 릴리스로 `/opt/kini-b/current`를 전환하고 필요한 보호 설정만 반영한다. 설치된 실제 unit의 `ExecStart`와 `EnvironmentFile`을 기준으로 서비스 재시작을 진행한다. 소스의 기본 [kini-b.service](api/kini-b.service)는 초기 설치 템플릿이며, 운영 override는 [당시 적용 기록](../docs/04_작업기록/112_배포_운영_이력.md)과 서버의 현재 설정을 확인한다.

```sh
sudo systemctl is-active kini-b
curl --fail http://127.0.0.1:5101/health/live
curl --fail --max-time 35 http://127.0.0.1:5101/health/ready
```

성공 확인에는 서비스 활성·`live`/`ready` 200, 승인된 HTTPS 경로, 정상 인증·본인 가구 조회·타 가구 차단, 변경 기능의 대표 흐름을 포함한다. `live` 200만으로 DB·모델 준비를 판단하지 않는다. 자세한 검수 범위와 실제/합성 구분은 [69번](../docs/03_실행가이드/69_시연_및_검수.md)을 따른다.

**API-DEPLOY-READY-1215 · 상위 API-DEPLOY-GUIDE-001.** B 서버의 Ready 전체 제한은 30초로, 배포 도구의 HTTP·HTTPS Ready 응답 대기는 35초로 설정한다. 실제 LangChain 모드에서는 기동 시 공개 정책과 실제 추천 형식의 합성 후보 한 건으로 로컬 개인정보 검사 모델을 준비한다. Ready 호출마다 DB 조회와 같은 합성 후보의 재검사를 동시에 진행하고 둘 다 성공해야 200을 반환한다. 기동 및 Ready에서만 모델 응답을 최대 25초 기다린다. 모델이 거부하거나 응답이 잘못되거나 제한 시간을 넘기면 배포를 중단한다. 합성 요청의 결과는 사용자 요청에 재사용하지 않는다. 사용자별 검사는 기존 제한과 차단 규칙을 유지한다.

## 실패 시 중지·복구

`ready` 실패 시 환경·DB·모델·현재 unit 경로를 확인하고 후보 전환을 중단한다. 운영 전환 뒤 실패하면 기존 릴리스·unit·보호 설정 백업으로 복귀하고 `ready`·인증·가구 격리를 재검사한다. 쓰기 요청의 응답이 유실됐다면 저장 상태를 조회한 뒤 재시도를 판단한다. 코드 릴리스 복구는 DB 스키마·데이터·예산 원장을 자동으로 되돌리지 않는다. 각 DB 변경에는 해당 SQL의 원복 조건을 적용한다.

**KPI-DEPLOY-GUIDE-001 · 상위 API-DEPLOY-GUIDE-001.** 릴리스·환경 변경 항목명·DB 적용 이력·실제/합성 검수 범위·복구 결과를 기록한다. 비밀값은 기록하지 않는다. **DEC-DEPLOY-GUIDE-001 · 상위 API-DEPLOY-GUIDE-001.** 대상 서버·릴리스·DB 변경·권한·외부 AI 활성화는 해당 배포에서 결정한다.
