# API 서버 배포·점검·복구

유형: 운영 절차 · 대상: 서버 배포 담당자 · 관리 역할: 배포 PR 담당 · 정리: 2026-12-03
검증 범위: deploy/api 소스 대조. 실제 서버 릴리스·DB·모델은 이번에 재검증하지 않음.

**API-DEPLOY-GUIDE-001 · 근거:** 기존 배포 안내·systemd·installer·Gunicorn을 정리한다. 배포 절차는 이 파일, 변수·보호 경로는 [66번](../docs/03_실행가이드/66_environment.md), 당시 전환·측정은 [검증 기록](../docs/04_작업기록/81_배포_통합_검증기록.md)과 [초기 도입 이력](../docs/04_작업기록/92_초기_시연_및_배포계획_이력.md#history-deploy)을 따른다.

## 준비 조건

승인된 Linux 서버·검토한 release·Python 환경·DB·모델을 확인한다. 배포 자산은 deploy/api/다. 기존 서비스명 kini-b와 /opt/kini-b·/etc/kini-b·/var/lib/kini-b 경로를 유지한다. 실제 환경 파일을 저장소로 가져오지 않는다.

DB 변경·마이그레이션·실데이터 이전은 별도 검토한 작업으로 실행한다. installer가 이를 자동 수행하지 않는다. 운영 DB에서 TRUNCATE 통합 테스트를 실행하지 않는다. 로컬 Flask·일반 deploy/kini.service 준비 구성을 API 실행기와 혼용하지 않는다.

## 새 release 설치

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
