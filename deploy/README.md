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

## API-DEPLOY-A4000-1216 · RTX A4000에서 KINI 전체 서비스 실행

상위 API-DEPLOY-GUIDE-001, API-ENV-A4000-1216. 2026-12-16 이원준/Codex. RunPod 담당자와 B 운영자용. 기존 AWS를 유지한 채 웹·API·Whisper·Piper·Ollama를 한 Pod에서 검증한다. 공용 Supabase와 외부 AI 서비스는 기존 연결을 사용한다. 실제 GPU·인증·전환은 [확인 필요].

**1. 준비**  기존 GPU 시연 서버와 다른 디렉터리에 압축을 풀고 전용 일반 사용자로 실행한다. 기존 AWS, 시연 서버, Tailscale 설정을 변경하거나 설치기를 재실행하지 않는다. 압축 파일과 별도로 받은 SHA256 및 내부 파일 목록을 확인한다. Linux, Python 3.12, GPU가 보이는 NVIDIA 런타임, CTranslate2에 맞는 CUDA 라이브러리, Ollama, 모델용 저장 공간이 필요하다. 기존 프로세스의 GPU 메모리 사용량과 5111·11434·11435 포트 점유를 확인한다. 해당 포트가 다른 서비스 전용이면 중단하고 별도 Pod 또는 시간을 확보한다.

```sh
sha256sum -c SHA256SUMS
nvidia-smi
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r deploy/api/requirements.lock.txt
python -m pip check
python scripts/local/download_voice_models.py
python deploy/api/runpod_full.py voice
```

기존 모델이 있으면 다운로드 단계를 건너뛰고 `LOCAL_STT_MODEL_DIR`와 `LOCAL_TTS_MODEL_DIR`를 두 모델의 상위 경로로 지정한다. `voice`는 DB나 키 없이 CUDA FP16 추론과 한국어 Piper WAV 생성을 확인한다. 이 단계의 입력은 합성 무음이다. 실제 음성 정확도는 별도 확인한다.

**2. 로컬 AI**  두 포트에 검토한 Ollama 인스턴스가 있으면 그대로 사용한다. 새로 준비할 때는 다음 두 명령을 각각 별도 터미널이나 프로세스 관리자에서 같은 모델 저장 경로로 실행한다. 두 포트는 외부에 공개하지 않는다. API 비밀값은 Ollama에 주입하지 않는다.

```sh
OLLAMA_NO_CLOUD=1 OLLAMA_HOST=127.0.0.1:11434 ollama serve
OLLAMA_NO_CLOUD=1 OLLAMA_HOST=127.0.0.1:11435 ollama serve
```

다른 터미널에서 모델이 준비됐는지 확인한다. 없을 때만 첫 인스턴스를 통해 `OLLAMA_HOST=127.0.0.1:11434 ollama pull qwen2.5:3b-instruct-q4_K_M`을 실행한다. `ollama list`로 두 인스턴스에서 같은 모델이 보이는지 확인한다.

**3. 보호 설정**  운영자가 아래 양식을 최초 한 번만 복사하고 직접 채운다. 비어 있는 값은 임의로 결정하지 않는다. 환경 파일과 예산·캐시 디렉터리는 릴리스 밖의 접근이 제한된 영속 경로에 둔다. 기존 파일을 덮어쓰지 않는다.

```sh
umask 077
mkdir -p "$HOME/kini-private/state"
chmod 700 "$HOME/kini-private" "$HOME/kini-private/state"
CONF="$HOME/kini-private/runpod.env"
test -e "$CONF" || install -m 600 deploy/api/runpod.env.example "$CONF"
```

- `KINI_RUNPOD_STATE_DIR`에는 위 state 디렉터리의 실제 절대 경로를 적는다. 환경 파일에서 셸 변수는 확장하지 않는다.
- 운영 담당자가 전용 비밀 관리 경로로 DB 연결, 세션 서명, Supabase Storage, OpenAI, Tavily 값을 넣는다. DB는 기존 제한 계정, `sslmode=verify-full`과 Pod에서 읽을 수 있는 CA 절대 경로가 필요하다. 실물 비밀값은 패키지·채팅·로그에 넣지 않는다.
- 외부 호출 승인, 예산 모드 및 한도, 미확인 구성 데모 예외와 음성 보관 플래그는 운영 담당자가 확인한다. 두 서버의 로컬 예산 장부가 따로이므로 중복 집행을 방지하고 승인 없이 한도를 늘리지 않는다. 보관 작업이 동작할 때만 보관 준비를 표시한다. 예시 파일의 빈 칸을 모두 채운다.
- 메뉴 추천과 조리 음성은 같은 서버의 Whisper를 사용한다. 별도 음성 API나 GPU 가구 로그인은 필요 없다. DB 복제, 시드 입력, 마이그레이션을 실행하지 않는다.

**4. 후보 실행과 검증**  압축을 푼 루트에서 가상환경을 활성화하고 실행한다. `check`는 DB 읽기 전용 검사, 음성 검사, 개인정보 검사 및 두 Ollama의 GPU 메모리 사용을 확인한다. 유료 추천은 호출하지 않는다. `start`는 검사를 반복하고 전용 루프백 포트에서 포그라운드로 실행한다.

```sh
python deploy/api/runpod_full.py check --env "$HOME/kini-private/runpod.env"
python deploy/api/runpod_full.py start --env "$HOME/kini-private/runpod.env"
```

다른 터미널에서 같은 경로의 `.venv/bin/python deploy/api/runpod_full.py verify`를 실행한다. Live·Ready는 HTTP 200과 real/postgres, 모바일·냉장고는 200과 LG_KINI 계약, 비로그인 재고는 401이어야 한다. 실패하면 공개하지 않는다. GPU 초기 모델 준비에는 최대 180초를 허용하고 일반 개인정보 검사 준비 제한은 유지한다. `ollama ps`에서 두 포트의 모델별 `PROCESSOR`를 추가 확인한다.

**5. 전환과 복구**  팀 승인 후 기존 시연 주소와 다른 사설 HTTPS 경로를 `127.0.0.1:5111`에 연결한다. 프록시가 오디오·전사·인증 정보를 기록하지 않게 설정한다. 새 주소에서 다시 로그인하여 두 테스트 계정의 가구 격리, 식재료·가족·영양 조회, 한국어 인식 및 지연을 확인한다. 추천 생성과 유료 호출은 별도 승인 범위에서만 시험한다. 현재 Gunicorn의 모델 처리 동시성 제한은 유지된다.

AWS와 RunPod는 같은 DB를 사용한다. 두 곳의 저장이 모두 반영되므로 실사용 주소는 하나로 정한다. 식사 알림·음성 보관 정리·감시 예약 작업은 운영 승인 전 AWS에서만 유지한다. 아래 절차로 예약 작업을 준비하고 단일 실행을 검증한다.

## API-DEPLOY-GPU-CUTOVER-1217 · GPU 예약 작업 인수 및 복구

상위 API-DEPLOY-A4000-1216, API-ENV-GPU-CUTOVER-1217. 2026-12-17 김재웅 작업 브랜치/Codex. 대상은 AWS B 운영 담당자와 GPU 서버 담당자다.

1. GPU 후보는 별도 일반 사용자로 전체 서비스 `check → start → verify`를 통과해야 한다. 영속 스토리지, 프로세스 재실행, 모델 재준비, 사설 HTTPS와 백업 접속 주소를 실제 운영 후보에서 확인한다. 전환 전에는 AWS의 서비스와 예약 작업을 계속 운영한다.
2. `deploy/api/runpod_jobs.py`는 기존 식사 알림·음성 보관 정리·감시를 호출한다. `deploy/api/runpod-crontab.example`은 UTC 호스트용 예시다. 별도 `kini-reminders`, `kini-retention` OS 사용자와 [보호 설정](../docs/03_실행가이드/66_environment.md)의 파일을 구성한다. 후보 검사에서는 해당 사용자로 cron 예시의 각 명령에서 `--apply`를 빼고 실행한다. 정리 전용 DB 로그인과 TLS 검사, 알림 계정 범위, `*-dry-run.json`의 완료 상태를 확인한다. 감시는 당일 03:00 이후 실제 정리 완료 기록을 검사하므로 후보에서 성공 기록이 없으면 경고한다.
3. [먼저 결정] 실제 운영 GPU/영속 저장소 및 접속 주소와 운영 승인. 그 뒤 기존 AWS 세 타이머(`kini-meal-reminders.timer`, `kini-voice-retention.timer`, `kini-voice-retention-monitor.timer`)의 활성/다음 실행 상태를 기록하고 중지·비활성화한다. 연결 이용을 GPU로 전환하기 전에 세 서비스의 진행 작업이 모두 종료됐는지 확인한다. 정리 실행 시간과 겹치면 완료 후 이전한다.
4. 두 GPU 작업의 상태 디렉터리에 소유자 전용 0600 `active` 파일(내용 `enabled`)을 생성한 후 검토한 cron 예시를 설치한다. UTC 기준 알림 매분, 정리 18:00, 감시 18:30(한국시간 03:00/03:30)이다. 서비스와 예약 실행의 재시작 자동 복구를 검증하고 알림·정리·감시 결과를 확인한다. 음성 보관 플래그는 정책과 실제 정리 운영이 확인된 경우에만 활성화한다. 인증 및 아이패드 실제 기능도 통과한 뒤 기존 AWS EC2는 Stop으로 전환한다. 상시 운영 전 실제 적용과 재시작 검증은 [확인 필요].
5. 롤백은 GPU 공개 경로 유입을 차단하고 cron을 비활성화하며 두 `active` 파일을 제거한다. 시작된 GPU 예약 작업이 모두 종료된 것을 확인한 후 기존 AWS EC2를 Start한다. 기존 EBS·릴리스·환경을 보존하고 AWS 웹/개인정보 서비스 및 세 타이머를 이전 상태로 복원한다. 접속 주소, 인증, DB·AI 연결, 타이머 다음 실행과 기록을 확인한다. 공유 Supabase의 업무 데이터는 현재 상태를 유지한다. GPU 운영 후보의 접속과 AWS 재기동 실측은 [확인 필요].

**GPU 영속 실행 준비** — 상위 API-DEPLOY-GPU-CUTOVER-1217. RunPod PyTorch Ubuntu 24.04 기준 `/workspace/kini-runpod`에 릴리스, Python 가상환경, 모델, Ollama·Tailscale 바이너리와 보호 설정을 유지한다. 보호 파일의 실제 UID/GID 및 0600·0700 모드, SQLite와 `flock` 동작을 스토리지에서 검사한다. 2026-12-17 검증에서는 Network Volume의 FUSE 마운트가 해당 파일 권한을 지원하지 않아 XFS Volume Disk를 선택했다. Volume Disk는 Pod 중지·재시작 후 유지되며 Pod 삭제 시 제거된다. `current` 심볼릭 링크로 검증된 릴리스를 지정하고 `deploy/api/runpod_boot.sh`를 `/workspace/kini-runpod/boot.sh`에 소유자 전용 실행 파일로 설치한다. 시작 명령은 다음과 같다.

```sh
/bin/bash -c 'if [ -x /workspace/kini-runpod/boot.sh ]; then /workspace/kini-runpod/boot.sh >/workspace/kini-runpod/boot.log 2>&1 & fi; exec /start.sh'
```

지정된 OS 사용자 UID, CUDA 12 cuBLAS·cuDNN 9, UTC cron, 루프백 Ollama 11434·11435와 영속 Tailscale 상태 경로를 확인한다. GPU 후보를 먼저 실행하고 AWS가 유지되는 동안 `enable-cron` 및 두 작업의 `active` 파일을 만들지 않는다. 후보의 음성 원문 보관은 예약 작업 인수 전까지 비활성화한다. 기존 Supabase 인증과 가구 데이터는 그대로 사용하며, HTTPS 주소에서 기존 계정으로 로그인한다. 기존 AWS와 GPU의 운영 예산 장부 합산·인수는 실제 전환 시 수행한다. GPU의 영속 스토리지는 별도 비용이 발생하고 기존 EC2는 팀장 운영 담당자의 승인으로 중지한다.

**개인 AWS CPU 백업** — 상위 API-DEPLOY-GPU-CUTOVER-1217. 2026-12-17 개인 계정에 Sydney `m7i-flex.large`, Ubuntu 24.04, 암호화된 gp3 60GB 서버를 준비했다. GPU와 같은 릴리스·모델을 사용하고 기존 Supabase·세션·OpenAI를 연동해 인증, 사설 HTTPS, 재시작 복구, 예약 작업 dry-run을 검증했다. 개인 CPU는 검증 뒤 Stop 상태 및 디스크 보존을 확인했으며 재사용 시 개인 AWS EC2에서 Start하고 기존 Tailscale 주소의 Ready·계정·DB/AI를 검수한다. CPU와 GPU 후보의 예약 실제 적용은 팀장 운영 인수 시 단일 활성 서버를 확정한다. 자세한 비교는 [검수 기록](../docs/03_실행가이드/69_시연_및_검수.md#kpi-qa-aws-owner-1217--개인-aws-cpu-및-gpu-동일-입력-비교)을 따른다.

**개인 AWS CPU 운영 인계** — 상위 API-DEPLOY-GPU-CUTOVER-1217, KPI-QA-AWS-OWNER-CUTOVER-1217. 2026-12-17 팀장과 운영 인계 합의를 확인하고 개인 CPU를 Start해 KINI 운영으로 전환했다. 기존 EC2의 `kini-b.service` 및 세 예약 타이머는 중지·비활성화하고 EC2는 복구용으로 유지했다. 개인 CPU에서는 기존 제한 역할의 보호 환경과 계정 목록을 유지하고 `deploy/api/runpod_jobs.py`를 전용 사용자별 systemd 서비스로 실행한다. 사용자별 `state/active` 및 제한된 쓰기 디렉터리, 실제 적용·감시 결과와 세 타이머 enabled 상태를 검증했다. 기존 OpenAI·Tavily 원장과 공개 근거 캐시를 인계하고 개인 CPU 검증 사용량을 합산했다. GPU는 별도 성능 검증 후보이며 전환 시 운영 원장·예약 작업의 단일 인계를 다시 수행한다.

복구할 때는 개인 AWS의 세 타이머를 중지·비활성화하고 진행된 작업 및 웹 서비스 종료를 확인한다. 최신 승인된 운영 원장과 보호 환경을 기존 실행 서버에 복구한 다음 해당 서버의 웹 서비스 및 세 타이머를 시작·활성화한다. 공유 Supabase 데이터는 유지하고 인증·Ready·다음 예약 및 실행 결과를 확인한다. 개인 AWS 보호 환경·원장 변경 전 백업과 기존 EC2를 복구 수단으로 유지한다.

**개인 AWS 원본 환경 일치** — 상위 KPI-QA-AWS-OWNER-PARITY-1217. 2026-12-17 기존 팀장 AWS main `53c9ff24`의 실제 `app/` 파일 2,210개, 설치된 OS 패키지 663개, Python 패키지 65개 및 정규화한 운영 설정 58개를 개인 CPU에서 모두 일치시켰다. 기존 서버와 같은 커널 `7.0.0-1018-aws`, Ollama 0.40.18, Tailscale 1.104.7 및 Whisper·Piper 모델을 사용하고 실제 재부팅 후 KINI와 예약 타이머의 자동 복구를 확인했다. 예약 작업의 실행 래퍼와 보호 경로는 개인 서버에서 구성한 것을 사용하며 기존 팀장 AWS 앱·타이머는 비활성 상태다. GPU 후보는 Stop 상태로 전환하고 영속 디스크를 보존했다. 대화 확정 제한 후보 변경은 운영 서버에 미적용 상태다. [검수 결과](../docs/03_실행가이드/69_시연_및_검수.md#kpi-qa-aws-owner-parity-1217--기존-팀장-aws와-개인-aws-환경-일치)를 참조한다.

**신규 접속 경로** — 상위 SCR-TEAM-ACCESS-1217. 2026-12-17 17:44 KST, 김재웅 확인. RunPod GPU 및 개인 AWS CPU의 새 Tailscale HTTPS 주소와 현재 확인 상태는 [97번 팀원 접속 안내](../docs/03_실행가이드/97_운영서버_팀원접속안내.md)를 기준으로 한다. GPU 단독 검수 결과는 [69번 검수](../docs/03_실행가이드/69_시연_및_검수.md#kpi-qa-gpu-only-1217--gpu-단독-운영-이전과-실측)를 참고한다. GPU의 현재 예약 작업 단일 활성화와 실제 기기 로그인은 [확인 필요]다.

## API-DEPLOY-GPU-STT-1216 · 별도 RTX 4000 음성 인식 서버

상위 API-ENV-GPU-STT-1216. 2026-12-16 이원준/Codex. B 운영자와 GPU 서버 담당자를 위한 선택 절차다. 현재 검증 범위는 로컬 모의 GPU와 CPU 실행이며 RTX 4000 실측은 [확인 필요].

1. GPU 담당자는 KINI 소스와 Python 3.12 가상환경을 준비한다. 기존 `deploy/api/requirements.lock.txt` 기준으로 의존성을 설치한다. GPU 환경에서 NVIDIA 장치와 CTranslate2가 사용하는 CUDA 라이브러리를 사용할 수 있어야 한다. `nvidia-smi`에서 실제 GPU 모델을 확인한다. GPU 서버에는 KINI DB 설정과 외부 AI 키가 필요 없다.
2. 서버에 `models/stt/small`을 사전 배치하고 [66번 설정](../docs/03_실행가이드/66_environment.md)의 GPU 변수와 전용 토큰을 서비스 환경에 주입한다. 아래 명령은 저장소 루트에서 실행한다. 런타임에 모델을 받지 않는다.

```sh
export LOCAL_STT_DEVICE=cuda LOCAL_STT_COMPUTE_TYPE=float16 LOCAL_STT_MODEL=small
python -m app.services.local_stt
gunicorn --bind 127.0.0.1:8100 --workers 1 --threads 4 --timeout 40 'app.services.gpu_stt:create_app()'
```

3. 로컬 검사 출력의 `device=cuda`와 `GET /health/ready`의 HTTP 200, `device=cuda`, `model=small`을 모두 확인한다. GPU 추론 검사는 합성 무음으로 실행한다. 모델 준비나 GPU 검사가 실패하면 전환을 중지한다. GPU 호스트의 루프백 포트는 B에서만 접근하는 인증 터널 또는 팀 전용 HTTPS 프록시로 연결한다. 프록시의 요청 본문 디스크 버퍼링과 본문·토큰·전사 로그를 끈다.
4. B 후보에서만 전용 주소·토큰과 `KINI_GPU_STT_ENABLED=1`을 설정한다. 테스트 계정으로 합성 한국어 음성을 보내 인식 결과와 병렬 2건, 권한 거부, 시간 초과를 확인한다. 실제 처리 시간과 동시 처리 성능은 서버에서 측정한다. B의 일반 Ready만으로 GPU 연결이 확인되지는 않는다.
5. 통신 실패 시 자동 재전송을 하지 않는다. B의 `KINI_GPU_STT_ENABLED=0`으로 복원하고 기존 로컬 모델과 재시작 절차를 확인한다. DB 변경은 없다.

## 준비 조건

1. 대상 서버, 검토한 릴리스, 현재 `kini-b` 상태와 `/opt/kini-b/current` 대상을 확인한다. 현재 서비스의 systemd unit·drop-in·EnvironmentFile 적용 순서를 확인하고 보호 파일의 값은 출력하거나 저장소에 복사하지 않는다.
2. 이전 릴리스·unit·drop-in·보호 환경을 복구 가능한 위치에 백업하고, DB 변경이 있으면 별도 검토한 SQL과 원복 절차를 확정한다. 설치기는 DB 마이그레이션이나 실데이터 이전을 수행하지 않는다.
3. LG_KINI 연결을 사용하는 경우 `KINI_DB_CONTRACT=lg_kini_v2`, `KINI_DB_SCHEMA=kini_private`, 제한된 `kini_app` 역할과 `verify-full` TLS·CA를 확인한다. `python scripts/ops/check_server_db.py` 읽기 전용 gate를 통과한 뒤 해당 가구의 인증·격리를 검수한다. 구 계약 마이그레이션을 LG_KINI에 실행하지 않는다.
4. 후보 릴리스와 잠금 의존성을 검토하고 기존 보호 설정·현재 서비스의 경로와 일치시키며, 별도 후보에서 `live`·`ready` 및 비인증 차단을 검사한다. 후보 통과는 운영 전환 완료를 뜻하지 않는다.

## 새 서버 초기 설치

검토한 릴리스 루트에서 `sudo sh deploy/api/install.sh`를 실행한다. 이 스크립트는 전용 계정·venv·서비스·피드백 옵션을 준비한다. 환경 파일이 없을 때만 공통 예시를 복사하고 합성 DB 경로를 설정한다. 새 전용 서버의 합성 준비에만 `deploy/api/prepare-synthetic.sh`를 사용한다. 기존 운영 서버는 설치 스크립트를 재실행하기 전에 현재 unit override와 릴리스별 `.venv` 경로를 대조한다. 설치 완료만으로 실제 DB·모델·계정이 준비된 것은 아니다.

## API-DEPLOY-RECIPE-1000-1218 · 선별 레시피 카탈로그 연결

상위 API-DEPLOY-GUIDE-001, TBL-LGK-DEPLOY-1215. 2026-12-18 김재웅 작업 지원 Codex. 대상은 현재 RunPod GPU 및 LG_KINI를 연결할 후속 운영 서버다. 카탈로그 정리는 공유 Supabase에서 적용했으며, [DB 검증·복구 절차](lg-kini-greenfield/README.md#tbl-lgk-recipe-1000-1218--레시피-1000개-운영-적용)와 [실제 작업 기록](../docs/team-logs/2026-12-18/김재웅.md)을 기준으로 한다.

1. 기존 보호 설정의 `KINI_DB_CONTRACT=lg_kini_v2`, `KINI_DB_BACKEND=postgres`, `KINI_DB_SCHEMA=kini_private`, `KINI_SEED_DEMO=0`, `KINI_RECIPE_SOURCE=10000recipe`(기본값)를 확인한다. `KINI_DATABASE_URL`은 LG_KINI 프로젝트 `rgmtyjsmojsfqzdzawvu`의 제한 역할 및 `sslmode=verify-full`·CA를 사용하고 실제 접속값은 보호 환경에 둔다.
2. 해당 서버의 보호 환경을 사용하는 `python scripts/ops/check_server_db.py` 및 GPU 후보의 `deploy/api/runpod_full.py check`를 통과한 뒤 활성 공개 릴리스 `RL000010`의 1,000개 레시피와 재료 연결 9,875건을 확인한다. 현재 추천은 후보의 재료 ID를 추출하여 조회하며 선별 전체에서 재료 ID는 406종이다. 추가 적재나 시드를 실행하면 이 배분이 달라질 수 있으므로 데이터 변경 전 DB 담당자가 확인한다.
3. 2026-12-18 GPU의 기존 사설 HTTPS Live·Ready, PC·모바일·냉장고 HTTP 200, 미인증 재고 HTTP 401을 확인했다. Ready는 real/postgres였다. 이는 현재 공유 DB 연결 상태의 확인이며 신규 소스 릴리스 전환은 별도 절차로 수행한다. 인증된 메뉴 목록과 추천 생성 실측 및 SSH 내부 gate 재실행은 [확인 필요]다.
4. 조회가 실패하거나 원래 배분과 다르면 대상 DB·활성 릴리스·역할을 다시 확인한다. 복구는 승인 후 DB 담당자가 비공개 백업을 이용한다. 서버 재설치나 새 DB 시드로 카탈로그를 복구하지 않는다.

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
