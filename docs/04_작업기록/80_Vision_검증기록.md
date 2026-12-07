# Vision 검증기록

각 절은 원문 작성 시점의 설계·제안·검증이다. 원문의 ID·날짜·환경·한계·복구 근거를 유지하며 현재 운영 상태와 구분한다.

<a id="source-60ac45b1a0"></a>
## 7단계_Vision_기존계약과_실행자료_확인_2026-11-27

원문: [7단계_Vision_기존계약과_실행자료_확인_2026-11-27](https://github.com/Dajeong0315/KINI/blob/8327222b2a45a1fe100e1f177cae4ec6eec9e843/docs/verification/7%EB%8B%A8%EA%B3%84_Vision_%EA%B8%B0%EC%A1%B4%EA%B3%84%EC%95%BD%EA%B3%BC_%EC%8B%A4%ED%96%89%EC%9E%90%EB%A3%8C_%ED%99%95%EC%9D%B8_2026-11-27.md)

<a id="source-60ac45b1a0-7단계-vision-기존-계약실행-자료-확인"></a>
### 7단계 Vision 기존 계약·실행 자료 확인

작업·검증일 2026-11-27 KST. **GitHub 추가 조사로 공개 모델 준비 절차·샘플·출력 예시를 확보했다. 자료 대기 중단을 해제하고 별도 환경에서 실제 모델 재현을 진행한다. 7단계 통합 완료 아님.**

<a id="source-60ac45b1a0-github-추가-조사에-따른-정정"></a>
#### GitHub 추가 조사에 따른 정정

앞선 실행 자료 요청은 저장소의 재현 절차 확인이 불충분한 상태에서 이루어졌다. 아래 공개 자료로 직접 준비할 수 있으므로 조민준 님의 답변을 기다리는 포괄적 요청을 철회한다. 공개 모델로 재현한 결과를 담당자의 기존 측정 결과와 동일하다고 주장하지 않는다.

- [최신 Vision README](https://github.com/Dajeong0315/KINI/blob/9159259bb7890bcafc1efdcfaaaa646dddec4f3f/fridge_vision/README.md): 의존성 설치, 공개 모델 자동 다운로드, DINOv2 준비, 샘플 비교 실행법 및 부분 출력 JSON 예시가 있다.
- [DINOv2 embedder](https://github.com/Dajeong0315/KINI/blob/9159259bb7890bcafc1efdcfaaaa646dddec4f3f/fridge_vision/reid/embedder.py): 로컬 모델 준비 명령을 제공한다.
- [프롬프트 캐시 도구](https://github.com/Dajeong0315/KINI/blob/9159259bb7890bcafc1efdcfaaaa646dddec4f3f/fridge_vision/tools/build_prompt_cache.py): 공개 YOLOE 모델로 현재 검색어의 캐시를 생성할 수 있다.
- 별도 detached worktree `Project_3-vision-verification-20261127`를 `9159259` 기준으로 만들었다. 기존 작업 공간·운영 서비스는 변경하지 않았다.
- 별도 venv는 원래 환경의 torch 등 패키지를 읽고 추가 의존성은 자체 site-packages에 설치한다. 완전히 독립된 잠금 환경으로 표시하지 않는다. import 확인: torch 2.15.0+cpu, torchvision 0.29.2+cpu, OpenCV 5.1.0, ultralytics 8.4.220, CLIP/EasyOCR 성공.
- DINOv2 공개 revision `ed25f3a31f01632728cabb09d1542f84ab7b0056`를 token 없이 내려받았다. CLIP 설치 소스는 `7ffa84b3bfa40c42ecc1c77147a855e69cb2dd40`, EasyOCR는 1.7.2다.
- YOLOE-v8m과 MobileCLIP을 내려받고 프롬프트 52개의 NPZ 생성에 성공했다. weights·캐시·사진은 커밋하지 않는다.
- 실제 샘플 비교 명령: `python -X utf8 modules/vision/main.py --compare modules/vision/samples/real_before.jpg modules/vision/samples/real_after.jpg --engine yolo --no-window --no-sync`. 최초 실행에는 모델 다운로드와 OpenVINO 변환이 포함된다. 성공 여부·인식 품질·추론 시간은 실행 종료 후 별도 기록한다.
- 공개 모델 다운로드와 로컬 추론만 진행하며 OpenAI 호출 및 Vision의 Supabase 직접 동기화는 하지 않는다.

<a id="source-60ac45b1a0-실제-로컬-모델-재현-결과"></a>
##### 실제 로컬 모델 재현 결과

- 저장소의 `real_before.jpg`/`real_after.jpg` 1쌍을 실제 모델로 2회 비교했다. 두 결과 모두 added 없음, removed `butter` 1개, 위치 `C,2`였다. Unknown은 전·후 각각 2개였다. 정확도 전체 평가나 실제 카메라 검증으로 확대하지 않는다.
- comparer 측정 구간(모델 초기화 제외)은 4.48초, 5.23초였다. 두 번째 프로세스 전체 시간은 42.22초, 종료 코드는 0이다. 첫 셸 실행은 stderr 경고로 셸 exit 1을 반환했으나 결과 파일이 생성되어, subprocess에서 stdin=DEVNULL로 실행해 실제 종료 코드를 재확인했다. Unknown 이름을 임의 입력하지 않았다.
- 장비: Intel Core i7-10700 2.90GHz, Intel UHD Graphics 630, Windows/Python 3.12. CLIP ViT-B/16 및 gallery DINOv2는 로그상 OpenVINO GPU였다. 첫 실행 중 GPU kernel 진단 파일이 생겼으며 경고 없는 하드웨어 검증으로 표시하지 않는다. 두 번째 실행은 기존 캐시·상태를 사용했으므로 완전히 독립된 반복이나 순수 콜드 스타트 평균이 아니다.
- YOLOE weights SHA256 `35845d446ac851c7498bade9ba7067fcff5afd22a1e064e1f424657432621a0d`, 생성 NPZ SHA256 `fcbd16bf913972627fa8524700ab4446980f3bffe643e6a9a6569be065eb0c61`.
- 결과의 `needs_confirmation=false`는 KINI 재고 자동 확정 승인이 아니다. quantity=1은 g가 아니며 Unknown 및 중량 미확인 상태를 자동 확정하지 않는다. 실제 g·표준 재료·출고 lot의 사용자 확인과 재고 이벤트 연결은 후속 구현·검증 항목이다.
- 로컬 결과 JSON·로그·모델·캐시는 별도 검증 worktree에만 두었다. 운영 DB 쓰기, 서버 변경, OpenAI 호출, 커밋·푸시는 하지 않았다.

아래는 추가 조사 이전 확인 이력이다. ‘자료 확보 전 중단’ 및 요청문은 현재 대기 상태를 뜻하지 않는다.

<a id="source-60ac45b1a0-완료한-작업과-검증"></a>
#### 완료한 작업과 검증

- 최신 origin/main `c9cd5ae`, 열린 PR 0개. main의 최근 추가 변경은 팀원의 개인 작업 기록이며 구현에 끼워 넣거나 본인의 기여로 귀속하지 않았다.
- 최신 Vision 브랜치 `origin/feature/fridge-vision-yolo`는 **9159259**다. 이전 문서의 `3963a44`를 현재 구현으로 사용하지 않았다. 후속 `5bc0233`에 재인식·Supabase 연결, `9159259`에 휴대폰 실시간·전후 비교 코드가 있다. 미병합이라는 이유만으로 담당자에게 구현을 넘기지 않는다.
- `modules/camera/server.py`, README, `modules/vision/config.py`, `vision.py`, `reid/embedder.py`, `kini_inventory_sink.py`와 기존 `kini_inventory_client.py`를 원격 Git 객체에서 읽고 대조했다. 이미 있는 인식·재인식·입출고 계산을 새로 구현하지 않았다.
- main의 `modules/vision/kini_inventory_client.py`는 최신 Vision 브랜치에서도 변경되지 않았다. 별도 `kini_inventory_sink.py`는 Vision 담당이 이름 충돌을 피하려고 만든 연결이다. 그대로 양쪽 재고를 동시에 쓰면 된다고 해석하지 않는다.
- 기존 KINI 클라이언트 시험 **30 passed / 2.38초**. 실제 YOLO·카메라 시험이 아니라 합성 요청·확인·거절·재시도·큐·URL 경계 검증이다.
- 모델을 실행하거나 사진을 외부로 보내지 않았다. 제품 코드·서버 서비스·운영 DB·모델 설정을 변경하지 않았으며 이번 조사 문서는 로컬 상태다. 6단계 서비스는 유지한다.

<a id="source-60ac45b1a0-실제로-확인한-최신-vision-계약"></a>
#### 실제로 확인한 최신 Vision 계약

- YOLOE-v8m `yoloe-v8m-seg.pt`, CLIP 재확인 `ViT-B/16`, 기본 `REID_MODE=gallery`, `facebook/dinov2-small`의 로컬 파일, OCR·선택적 OpenVINO 경로를 사용한다.
- `compare()`는 `capture_id`, before/after 개수, `added`/`removed` 목록, 불확실·Unknown·확인 사유와 위치 등을 반환한다. `added`/`removed`의 `quantity`는 **개수**이며 g가 아니다.
- `events_from_result()`는 촬영·방향·품목·순번으로 UUIDv5를 만든다. 인식 결과는 KINI A에 `source=yolo`의 pending 이벤트로 보낼 수 있으며, 표준 재료 ID·실제 g·출고 lot은 사용자가 확인해야 한다. Unknown 이름이나 상자 개수에서 표준 ID·g를 추정하지 않는다.
- 최신 휴대폰 `/compare`는 별도 `supabase_sync`와 개수 기반 재고 테이블 `food_item/capture/stock_event/fridge_stock/current_stock`을 사용한다. 이는 현재 KINI 가구 인증·`kini_private` g 단위 재고와 다른 저장 경로다. 기존 공개 카탈로그와 이 재고를 임의로 복제·변경하거나 앱이 `current_stock`으로 갈아타게 하지 않는다.
- 기존 엄격한 `KiniInventoryClient`는 loopback HTTP origin만 받는다. 운영의 Tailscale HTTPS 주소를 그대로 전달하면 거절한다. 후속 통합은 인식 서비스를 서버의 loopback A에 연결하거나, 명시적 목적지·TLS·redirect/프록시 제한을 갖춘 원격 경계를 구현해야 한다. 단순 `allow_remote=True`로 임의 호스트를 허용하는 연결로 대체하지 않는다.
- 운영 B 실행기는 현재 이벤트 접수·확정을 제공하지만 `/reject`와 확인 대기 목록 화면은 아직 Vision용으로 연결되지 않았다. 실제 모델 계약 확인 후 이 최소 연결은 직접 구현한다.

<a id="source-60ac45b1a0-확인된-실행-의존성"></a>
#### 확인된 실행 의존성

- 로컬 프로젝트 Python 환경에서 torch·transformers는 있으나 ultralytics·cv2·CLIP·OpenVINO·EasyOCR는 없다.
- 검사한 B 서버 전용 venv에는 torch·ultralytics·cv2·CLIP·EasyOCR·OpenVINO가 모두 없다. 다른 장치의 모델 실행 상태까지 없다고 단정한 결과는 아니다.
- 저장소에는 before/after 샘플 사진과 코드가 있지만 모델 weights·prompt cache·DINOv2/OCR 파일·재인식 gallery와 같은 검증된 실행 자산은 Git에 포함되어 있지 않다. 현재 접근 가능한 프로젝트·확인한 모델 캐시/기존 Vision 검증 worktree에서도 해당 실행 묶음을 확보하지 못했다.
- `DinoV2Embedder`는 `config.json`이 없으면 FileNotFoundError를 내고 `AutoModel.from_pretrained(..., local_files_only=True)`를 사용한다. YOLOE 등 일부 공개 모델은 자동 다운로드 경로가 있지만, 새로 받은 자산이 담당자가 실제 측정한 버전·캐시와 동일하다고 단정할 수 없다. 검증된 준비 절차를 확보하면 환경 설치·공개 모델 준비는 직접 진행할 수 있다.
- 실제 `compare()` 출력 JSON은 현재 자료에서 확보하지 못했다. 팀 기록의 ‘버터 1개 제거’ 같은 서술과 코드로 만든 합성 JSON을 실제 모델 출력으로 표시하지 않는다. 팀원의 인식 정확도 보고를 이번 환경의 실측으로 쓰지 않는다.

따라서 사용자 지시의 7단계 중단 조건인 **실제 출력 계약·실행 가능한 모델 확보 필요**에 해당한다. 레이블 오인식 사례 자체를 통합 불가로 단정한 것이 아니라, 동일한 실제 모델·출력을 재현할 근거가 없는 상태다. 이 단계에서 기존 모드를 낮추거나 mock으로 정상 성공을 대신하지 않는다.

<a id="source-60ac45b1a0-요청-대상과-전달문"></a>
#### 요청 대상과 전달문

대상: 조민준 님. 직접 메시지는 보내지 않았다.

> KINI 7단계 연결을 위해 최신 `9159259`에서 실제 사용한 모델·캐시 버전과 준비/실행 명령, 테스트 환경 정보를 부탁드립니다. weights·DINOv2·CLIP/OCR·prompt cache는 공유 경로나 재현 가능한 공개 다운로드 절차로 주시면 됩니다. 같은 버전의 실제 before/after `compare()` 결과 JSON 1건과 샘플 입력 경로도 부탁드립니다. 키나 사진 원본을 채팅에 보내실 필요는 없습니다. 이후 환경 설치와 KINI 표준 재료·실제 g 확인 → 재고 이벤트 연결 구현은 제가 진행하겠습니다.

<a id="source-60ac45b1a0-답변-후-재개-위치"></a>
#### 답변 후 재개 위치

1. 받은 버전·실행 절차·실제 JSON을 현재 코드와 대조하고 별도 환경에서 실제 모델 1건을 재현한다. 공개 모델을 준비할 수 있으면 직접 설치·다운로드하고 digest·패키지·실행 조건을 기록한다.
2. 기존 comparer와 KINI 이벤트 클라이언트를 재사용한다. 별도 Supabase 직접 변경은 KINI 연결 경로에서 비활성으로 두고, 후보→대기→사용자 표준 재료·실제 g/출고 lot 확인→A 확정으로 연결한다.
3. 확인 대기·거절·재촬영/재시도와 같은 촬영 UUID 재사용, Unknown/중량 미확인 확정 금지, 가구·세션·원격 TLS 경계를 별도 합성 DB에서 검증한다.
4. 실제 인식 결과로 정상 확인·거절·재시도·중복 방지를 확인하고 자원·응답 시간과 실패 복구 조건을 기록한다. 운영 DB에 파괴적인 테스트는 실행하지 않는다.


---

<a id="source-8467ebeb7a"></a>
## 7단계_Vision_연결_구현검증_2026-11-27

원문: [7단계_Vision_연결_구현검증_2026-11-27](https://github.com/Dajeong0315/KINI/blob/8327222b2a45a1fe100e1f177cae4ec6eec9e843/docs/verification/7%EB%8B%A8%EA%B3%84_Vision_%EC%97%B0%EA%B2%B0_%EA%B5%AC%ED%98%84%EA%B2%80%EC%A6%9D_2026-11-27.md)

<a id="source-8467ebeb7a-7단계-vision-연결-구현검증"></a>
### 7단계 Vision 연결 구현·검증

작업·검증일: 2026-11-27 KST. 원격 main `c9cd5ae`, 구현 기준 `e467586` 및 미커밋 7단계 변경. 기존 작업 공간의 변경은 보존했다. Vision 실행 기준은 미병합 `feature/fridge-vision-yolo@9159259`이며 해당 브랜치를 변경하거나 전체 병합하지 않았다.

<a id="source-8467ebeb7a-구현"></a>
#### 구현

- `kini_result_bridge.py`는 최신 Vision sink의 UUIDv5 namespace와 `capture_id|action|item_id|index` 계약을 재사용한다. 촬영 결과 JSON을 기존 엄격한 `KiniInventoryClient`로 보낸다. 새 인식·재인식 알고리즘이나 직접 DB 쓰기를 구현하지 않았다.
- `scripts/vision_kini_bridge.py`는 완료된 실제 YOLO 결과를 후보로 접수하거나 로컬 재시도 큐를 재생한다. `--login`은 터미널에서 계정·가구 ID와 숨김 비밀번호를 받고 토큰을 메모리에만 보관한다. 환경 토큰도 지원하며 값은 출력하지 않는다.
- source는 yolo이며 개수당 후보 1건이다. 개수는 g로 바꾸지 않는다. Unknown 항목은 보내지 않고, 이름을 실제로 확인한 뒤 새 결과로 처리한다. 품목별 confidence를 만들어 넣지 않는다. 같은 촬영 결과는 동일 UUID를 사용한다.
- 기존 가구 인증 재고 조회에 YOLO 대기 목록 최대 100개와 남은 개수를 추가했다. manual 이벤트가 앞에 쌓여도 YOLO 목록이 가려지지 않는다. 조회·쓰기 권한·가구 경계는 기존 API가 적용한다.
- 화면은 식재료 → 인식 확인 대기 → 표준 재료 확인 → 실제 g·입출고 방향·출고 lot 확인 → 확정 순서다. 이름 매칭이 불명확하거나 Unknown이면 자동 확정하지 않는다. 입고는 소비기한별 새 lot, 출고는 선택한 동일 재료의 기존 lot만 차감한다.
- 거절은 재고를 바꾸지 않는다. B 실행기에 기존 거절 API를 연결했다. DB migration·테이블·공개 카탈로그 변경은 없다.
- 응답 유실 시 확인 요청 내용을 보관하고 입력을 잠근 뒤 같은 event ID·내용으로 재시도한다. 서버의 기존 원자적·멱등 확정을 재사용한다. 가구·계정 변경 시 보관한 내용을 제거한다. 재접속·새로고침은 서버 대기 상태를 다시 읽는다.
- 실제 AI 오류를 fake 성공으로 대체하지 않는다. 운영 추천·Ollama·OpenAI 설정은 변경하지 않는다.

<a id="source-8467ebeb7a-실제-모델-측정과-한계"></a>
#### 실제 모델 측정과 한계

[모델 준비·SHA256·패키지와 이전 조사 정정](80_Vision_검증기록.md#source-60ac45b1a0)을 함께 따른다.

- 샘플 `real_before.jpg → real_after.jpg` 실제 비교 2회: 버터 1개 출고, comparer 구간 4.48초 / 5.23초. 반대 순서 실제 비교 1회: 버터 1개 입고, comparer 8.70초, 프로세스 전체 53.30초, 종료 코드 0.
- Intel i7-10700, UHD Graphics 630, Windows/Python 3.12, YOLOE-v8m, CLIP ViT-B/16 및 DINOv2 gallery/OpenVINO GPU. 재실행은 캐시·상태를 재사용한다. 콜드 스타트 평균·처리량·전체 정확도·최대 메모리를 측정한 결과가 아니다.
- 각 결과의 Unknown은 전·후 2개이며 자동 확정하지 않았다. `needs_confirmation=false`도 KINI 사용자 확인을 건너뛰는 근거가 아니다.
- 커밋 대상 fixture 2개는 실제 출력에서 ID·방향·후보·Unknown·시간 필드만 추렸다. 사진·인식 영역·원본 OCR·모델·캐시·갤러리·토큰은 포함하지 않는다. UI에서 입력한 10g/20g는 합성 시험값이며 사진에서 측정한 중량이 아니다.
- 휴대폰 카메라 실시간 촬영과 실제 저울·발표 장비 검증은 하지 않았다. 현재는 최신 comparer가 저장한 실제 결과를 재고 API에 연결하는 실행 경로다. 기존 `phone_live`의 공개 Supabase 직접 동기화를 KINI 재고와 동시에 켜지 않는다.

<a id="source-8467ebeb7a-검증"></a>
#### 검증

- 기존 재고 이벤트·엄격한 클라이언트·B 실행기 관련 67개 통과(56.51초, 이번 추가 B 시험 전).
- 별도 PostgreSQL 16.15 Docker/tmpfs, migration 001~010 적용 후 Vision HTTP·재고 동시성 64개 통과(30.78초). 실제 저장된 YOLO 결과를 loopback HTTP로 접수해 대기, 동일 촬영 재접수, 사용자 명시 10g 확정, 중복 차감 방지를 확인했다. 운영 DB에 실패·파괴 시험을 실행하지 않았다.
- 추가 bridge 8개 + B 실행기 + 390px Chrome 화면 합계 36개 통과(68.52초). 화면은 실제 출력 fixture와 합성 SQLite를 사용한다. 이름 미매칭, g 확인, 출고, 응답 유실 후 동일 요청 재시도, 거절·재접속, 가로 넘침 없음을 확인했다. 입고 화면까지 확장한 Chrome 시험 1개도 통과(5.39초)했다. 기존 lot은 90g을 유지하고 신규 lot은 20g으로 생성됨을 확인했다.
- 기존 식사·피드백 Chrome 회귀 시험 15개 통과(62.00초).
- Node API 클라이언트 14개 통과. Vision 응답 유실 후 다른 중량 요청·거절 방지 및 같은 내용 재시도를 포함한다.
- JS 구문 확인·Git diff 공백 검사 통과. 이후 변경에 대한 최종 검증 결과는 아래에 추가한다.

<a id="source-8467ebeb7a-실행-절차"></a>
#### 실행 절차

1. 별도 Vision checkout의 README대로 공개 모델을 준비한다. 기존 실행 환경·가중치를 덮어쓰지 않는다. `--engine yolo --no-sync`로 실제 비교 후 생성된 `captures/<capture_id>/result.json`을 사용한다. 실패한 실행·mock 결과를 성공 출력으로 바꾸지 않는다.
2. 로컬 KINI라면 loopback API를 사용한다. 원격 kini-b라면 별도 터미널에서 `ssh -N -L 127.0.0.1:15101:127.0.0.1:5101 -o ExitOnForwardFailure=yes kini-b`를 실행한다. 이 터널은 SSH 인증·암호화 경계를 쓰며 공개 포트나 임의 remote URL 허용을 추가하지 않는다.
3. PowerShell에서 `$env:KINI_A_API_URL='http://127.0.0.1:15101'`를 설정한다. 토큰을 명령 줄·채팅에 붙이지 않고 `python scripts/vision_kini_bridge.py --login --result <완료된-result.json> --queue "$env:LOCALAPPDATA/KINI/Vision/queue.jsonl"`을 실행한다. 계정과 가구를 터미널에서 확인하고 비밀번호는 숨김 입력한다.
4. 휴대폰 KINI에서 해당 가구로 로그인한 뒤 식재료 탭에 들어가 인식 후보를 확인한다. 이미 식재료 탭에 있으면 다른 탭으로 이동한 뒤 다시 들어가 조회한다. 실제 표준 재료·저울 중량·출고 lot을 확인해 확정하거나 거절한다. 별도 Vision UI에서 ‘확인’을 누른 사실을 g 확인으로 해석하지 않는다.
5. 접수 실패는 같은 결과 파일로 재실행한다. 큐만 재생할 때는 `--result` 대신 `--retry`를 쓴다. 여러 후보 중 전송이 중간에 끊겼다면 큐 재생 후에도 원래 `--result`를 재실행해 아직 미전송인 후보까지 보낸다. 기존 접수는 UUID가 같아 중복되지 않는다. 세션 오류는 다시 로그인하고 원래 결과로 재실행한다.
6. 재촬영은 새로운 capture ID를 쓰고, 단순 전송 재시도는 기존 capture ID를 유지한다. 서로 다른 촬영에서 같은 물체가 반복 인식되는 것은 UUID 멱등성의 범위가 아니므로 장면 비교와 사람 확인이 필요하다. 로컬 큐·사진·갤러리를 Git에 올리지 않는다.

<a id="source-8467ebeb7a-서버-적용최종-검증-완료"></a>
#### 서버 적용·최종 검증 완료

적용 서버 묶음: `step7-20261127-af93684d66a2`, 파일 162개. 전송한 archive SHA256은 `01f5ee8378e70a6c3eba1544ecd461d1c0f44d2d77944713dabfb7f3d4a783a3`이다. 이전 준비 묶음과 source fingerprint·파일 해시는 같으며 gzip 생성 시각 때문에 archive 바이트 해시는 달라졌다. `.env`·DB·키·사진·모델은 제외했고 bridge의 Python 파일만 명시적으로 포함했다. 기존 6단계 기능을 포함하며 신규 DB 권한·환경 변수·외부 API 키가 필요하지 않다.

사용자가 ‘7단계 마무리 해줘’로 서버 적용·재시작을 승인한 뒤 새 release를 설치했다. source manifest 전체 검증 및 제한 앱 역할의 읽기 전용 DB gate(migration 10개)를 통과했다. `/opt/kini-b/current`는 `/opt/kini-b/releases/step7-20261127-af93684d66a2`를 가리키며 systemd active, PostgreSQL/rules-only ready, 외부 AI disabled다. DB migration·공개 카탈로그·모델·비밀 환경 파일은 변경하지 않았다.

- 실제 HTTPS 390px Chrome 읽기 검증 1개 통과(31.84초): 로그인, 식재료의 확인 대기 화면, pending_events/pending_vision_count 계약, 새로고침·재접속, JS 파일 해시 일치, 가로 넘침·JS 오류 없음. 인증 로그인 이외의 POST/PUT/DELETE는 없었다. 실제 휴대폰 하드웨어나 카메라 촬영 결과로 표시하지 않는다.
- 배포된 코드로 **같은 서버의 별도 신규 SQLite**를 만들고 `rules-only` B 실행기를 임의 loopback 포트에 띄워 실제 저장된 YOLO 결과를 검증했다. 후보 접수와 동일 촬영 재접수, 재고 미변경 대기 상태, 명시 10g 확정과 같은 요청 재시도, 거절 재시도가 통과했다. 차감 변경 이력은 정확히 1개였으며 운영 PostgreSQL 재고 쓰기는 0건이다. 임시 DB·시험 코드와 loopback HTTP 서버는 검증 후 제거했다. 재현 도구는 `tests/step7_isolated_runtime.py`다.
- 같은 서버 시험의 첫 시도는 서비스 계정이 `/home/ubuntu`를 작업 디렉터리로 사용할 수 없어 spawn 실패했다. 작업 디렉터리를 배포 release로 지정해 해결하고 전체 흐름을 다시 통과했다. 운영 서비스 결함이나 모델 오류로 표시하지 않는다.
- Windows→kini-b의 SSH loopback local forward를 실제로 열어 health/live 응답을 확인하고 종료했다. 임의 remote URL 허용, 공개 포트, proxy/redirect 허용을 추가하지 않았다.
- 최초 배포 확인 도구의 urllib timeout=2초가 readiness 예산보다 짧아 자동으로 6단계로 복구됐다. 확인 도구만 timeout=18초로 조정하고 같은 파일 해시를 재검증해 7단계를 재적용했다. 최종 health/ready 정상과 active 상태를 다시 확인했다. 앱의 브라우저 timeout·서버 요청 예산은 변경하지 않았다.
- 복구 메타데이터 `/etc/kini-b/step7-rollback.json`은 root 전용 0600이다. 이전 release는 `/opt/kini-b/releases/step6-20261127-7190d25e3091`이다. 장애 시 current symlink를 이전 release로 원자적으로 바꾸고 `systemctl restart kini-b`, health/ready를 확인한다. DB 롤백은 필요 없다. 이번 적용에서 실제로 이 복구 경로가 한 번 실행됐다.

7단계의 실제 모델 결과 기반 확인·거절·재시도·중복 방지 구현과 서버 연결 검증을 완료했다. 카메라 실시간 촬영·실제 저울·발표 휴대폰/디스플레이·발표 네트워크의 반복 실기는 아직 측정하지 않았으며 8단계 리허설에서 별도로 확인한다. Vision의 현재 연결 방식은 저장된 결과를 bridge로 전달하는 방식이다. `phone_live`의 공개 Supabase 자동 재고 변경 경로가 KINI에 연결됐다고 주장하지 않는다. 구현·배포 시점에는 Git 커밋·푸시를 하지 않았으며, 이후 사용자가 GitHub 커밋·푸시와 브랜치/PR 정리를 명시적으로 요청했다.

<a id="source-8467ebeb7a-8단계-보류"></a>
#### 8단계 보류

2026-11-27 사용자가 발표 직전 점검을 위해 8단계를 보류했다. 재시작·DB/모델 준비·오류 복구·발표 휴대폰/디스플레이·네트워크 반복 리허설을 완료 처리하지 않는다. 이번 Git 정리는 8단계 시험 재개나 추가 서버 변경 승인이 아니다.


---

<a id="source-dfc24e98b2"></a>
## B_Vision_서버_동시실행_확인_2026-11-27

원문: [B_Vision_서버_동시실행_확인_2026-11-27](https://github.com/Dajeong0315/KINI/blob/8327222b2a45a1fe100e1f177cae4ec6eec9e843/docs/verification/B_Vision_%EC%84%9C%EB%B2%84_%EB%8F%99%EC%8B%9C%EC%8B%A4%ED%96%89_%ED%99%95%EC%9D%B8_2026-11-27.md)

<a id="source-dfc24e98b2-vision-ai-서버-동시-실행-조건-확인"></a>
### Vision AI 서버 동시 실행 조건 확인

확인일: 2026-11-27 KST. 사용자 추가 확인 요청에 따른 읽기 전용 코드 점검이다.
기준 Vision 브랜치: `origin/feature/fridge-vision-yolo`, 커밋 `3963a44`.
Vision 코드·모델·DB를 수정하거나 서버에 배포하지 않았다.

<a id="source-dfc24e98b2-확인한-구성"></a>
#### 확인한 구성

- 기본 모델은 `yoloe-v8m-seg.pt`(YOLOE 중형)이며 없을 때 다운로드하는 코드다.
- `YoloComparer`가 Ultralytics 모델을 로드·warmup한다. 사용자 이름표 비교에는 추가 CLIP ViT-B/32를 CPU에 로드한다.
- `main.py`는 OpenCV 카메라/영상 입력과 `cv2.imshow`·키보드 확인을 사용하는 프로그램이다.
  기본 영상 경로도 Windows 로컬 경로다. 기존 파일을 Linux headless API 서비스로 그대로 실행할 수 있다고 가정하지 않는다.
- 별도 `openai` 엔진은 외부 Vision API를 호출한다. 이번 B 배포에서는 활성화·호출하지 않는다.
- Vision requirements는 범위 지정이며 CPU PyTorch/CLIP 등을 포함한 재현 lock 및 실제 서버 RAM/지연 측정은 미확인이다.
- 자체 Supabase 재고 동기화가 있다. 이것을 B 실행기나 A의 권한·표준 재료·중량·단일 출고 계약에 연결했다고 주장하지 않는다.

<a id="source-dfc24e98b2-현재-서버-자원과-판단"></a>
#### 현재 서버 자원과 판단

승인한 B EC2는 m7i-flex.large, 2 vCPU, 8 GiB, gp3 40 GiB, GPU 없음이다.
첫 SSH 확인에서 OS 표시 메모리 7,776 MiB, available 7,279 MiB(모델 설치 전), 루트 여유 약 36 GiB였다.
B 서비스 MemoryMax 1 GiB, Ollama MemoryMax 6 GiB는 각각 상한이며 실제 상시 사용량이 아니다.
이 상한을 그대로 두고 Vision까지 동시에 올리면 여유를 보장할 수 없다.

Vision까지 최종 서버에 배치해야 한다는 요구는 인수인계에 반영한다.
현재 서버가 Vision 동시 실행까지 충족한다는 사양 확정/성능 판정은 보류한다.
GPU 필수 여부도 모델명만 보고 단정하지 않는다. CPU 추론 가능성과 발표에서 필요한 지연은 별도다.

<a id="source-dfc24e98b2-vision-담당과-맞출-다음-연결-단위"></a>
#### Vision 담당과 맞출 다음 연결 단위

1. 발표에서 사용할 정확한 모델·weights/digest·입력 해상도·한 번에 받을 이미지 수·목표 지연·동시 요청 수 확정.
2. 카메라/화면은 기기 입력으로 두고, 서버는 인증된 before/after 이미지 또는 검증된 입력을 받는 headless 추론 계약으로 분리.
3. 이미지 원본의 개인정보·보존/삭제 정책, 요청/모델 timeout, Unknown/불확실 응답과 사용자 확인 계약 결정.
4. 인식 결과는 A 표준 재료·실제 g 확인·가구 권한·재고 이벤트 경계를 통해 연결. Vision 직접 저장을 임의로 운영 연결하지 않음.
5. 전용 프로세스·배포 디렉터리·메모리 제한으로 Vision 단독 및 B+Ollama 동시 RSS/CPU/지연을 측정.
6. 자원이 부족하면 모델 교대 로드·배치 분리·사양 변경안을 측정 결과로 비교. 유료 증설/추가 자원은 별도 승인 없이 만들지 않음.

이 항목은 B의 기존 추천 서비스 첫 실행 검증을 막는 선행 조건으로 삼지 않는다.


---

<a id="source-36a49cc00a"></a>
## Vision_main_병합검증_2026-11-27

원문: [Vision_main_병합검증_2026-11-27](https://github.com/Dajeong0315/KINI/blob/8327222b2a45a1fe100e1f177cae4ec6eec9e843/docs/verification/Vision_main_%EB%B3%91%ED%95%A9%EA%B2%80%EC%A6%9D_2026-11-27.md)

<a id="source-36a49cc00a-vision-main-통합-검증"></a>
### Vision main 통합 검증

작업·검증일: 2026-11-27 KST. 사용자가 남은 Vision 두 브랜치를 검사하고 문제를 해결한 뒤 병합하도록 승인했다. 기준 main은 `b617bb1`, Vision 구현은 `9159259`, 구형 연동 검증은 `e730d90`이다. 별도 worktree와 `codex/vision-main-integration-20261127`에서 작업했으며 원래 작업 공간의 미커밋 변경을 보존했다. 이번 작업은 서버 배포·실기기 촬영 리허설이 아니며 8단계 보류를 유지한다.

<a id="source-36a49cc00a-통합과-충돌-해결"></a>
#### 통합과 충돌 해결

- 최신 Vision 구현 병합은 파일 충돌 없이 진행됐다. 인식·OCR·재인식·갤러리·휴대폰 촬영·샘플·테스트를 포함했다. 기존 샘플 사진의 Git blob을 재사용했으며 사용자 사진·모델·로컬 DB·키·갤러리·결과 로그를 새로 올리지 않았다.
- 구형 검증 브랜치는 이전 Vision 스냅샷을 기반으로 해서 15개 add/add 충돌이 발생했다. 이 파일들은 최신 Vision 또는 현재 main 버전을 유지했다. 고유한 619행 검증 테스트와 당시 검증 문서는 가져오고, 테스트 import를 최신 `kini_inventory_sink`로 변경했다. 최신 인식·재인식 코드를 과거 버전으로 되돌리지 않았다.
- main의 엄격한 `kini_inventory_client.py`와 7단계 result bridge를 보존했다. 스트림용 sink도 같은 loopback URL 검사를 사용하고 환경 proxy·redirect를 비활성화했다. 임의 `allow_remote=True`를 허용하지 않으며 원격은 기존 SSH loopback 터널을 사용한다.
- 별도 공개 개수 재고 동기화는 `VISION_ALLOW_LEGACY_SUPABASE_WRITE=0`이 기본이다. 키만 있으면 자동 활성화되는 동작을 막았다. 명시적으로 1을 선택한 별도 용도만 허용하며, KINI_API_URL 또는 KINI_A_API_URL이 있으면 동시 활성화하지 않는다. KINI의 private g 단위 lot을 이 테이블로 전환하거나 복제하지 않았다.
- 기존 점검 도구의 `--write`는 `reset_demo`로 기록을 삭제하므로 운영 Supabase에서는 실행을 막았다. loopback 별도 시험 DB와 명시적 시험 환경 표시가 필요하며 `--yes`로 우회할 수 없다. 이번 PostgreSQL 검증은 신규 Docker DB만 사용했다.
- 휴대폰 비교 화면은 기본 모드에서 직접 DB 반영 버튼을 표시하지 않고 KINI의 실제 g 확인을 안내한다. 서버 commit API도 비활성 상태에서는 거부한다. 촬영·실시간/전후 비교·Unknown 라벨 기능은 기존 구현을 재사용한다. 기본 KINI 경로는 결과 JSON→후보 bridge→앱 표준 재료·실제 g·lot 확인이다.
- 구형 검증의 무인증 재고 입력 문제는 현재 main에서 이미 401로 차단됐다. 수정할 코드를 재구현하지 않고 오래된 strict xfail을 제거해 정상 회귀 시험으로 유지했다. 당시 발견 내용은 역사 기록으로 표시했다.

<a id="source-36a49cc00a-검증-조건과-결과"></a>
#### 검증 조건과 결과

- Vision 독립 테스트: **89 passed / 7.48초**, Docker PostgreSQL 16.15의 별도 `kini_vision_test` + tmpfs 포함. pgserver가 없는 Windows에서는 명시적 loopback 시험 URL을 지원하도록 시험 도구만 보완했다. 새 DB 여부·host·DB 이름을 검사한다. 실제 PostgreSQL 함수·권한·RLS 경계는 미니 PostgREST를 통해 확인한 것이며 실제 Supabase 서비스 검증으로 표시하지 않는다. 컨테이너는 종료 후 제거했다.
- KINI 연동·스트림 sink 경계·기존 엄격 클라이언트·실제 저장 결과 bridge: **75 passed / 64.60초**, 합성 계정·임시 SQLite·로컬 HTTP. URL 제한·proxy/redirect 차단·대기·확정·거절·재시도·중복 차감·가구/세션 경계를 포함한다.
- 휴대폰 commit 거부 API와 기존 390px Chrome Vision 화면: **2 passed / 11.00초**. commit 시험은 합성 요청이며 실제 휴대폰 카메라나 인식 정확도 시험이 아니다. Node API 클라이언트 **14 passed**, 휴대폰 HTML inline JS 구문 확인 통과.
- 모델은 병합 중인 최신 코드로 저장소 실제 샘플 1쌍을 비교했다. YOLOE-v8m + CLIP ViT-B/16 + DINOv2 gallery/OpenVINO GPU, Intel i7-10700/UHD630, Python 3.12. 버터 1개 출고, 추가 없음, Unknown 전·후 2개, comparer 구간 **4.91초**. 모델 로딩은 구간에서 제외했다. 이전 검증 worktree의 공개 가중치·컴파일 캐시를 재사용하고 갤러리·상태는 새 임시 디렉터리를 사용했다. 냉장고 전체 정확도·최대 메모리·실기기 지연 측정으로 확대하지 않는다.
- 모델 환경은 기존 별도 Vision venv를 사용했다. 휴대폰 선택 의존성 aiohttp 3.14.5를 이 환경에만 추가했고 cryptography 50.0.2를 확인했다. 원래 프로젝트 venv와 서버 의존성은 변경하지 않았다. 운영 DB 직접 동기화·OpenAI 호출은 실행하지 않았으며 실제 OpenAI 호출은 0회다.
- 별도 추가 시험: 파괴적인 원격 DB CLI 시험 차단 **1 passed / 0.50초**. 카메라를 사용하지 않는 합성 전후 프레임을 넣어 휴대폰 기본 화면에 직접 반영/거절 버튼이 없고 재촬영으로 초기화되는 Chrome 시험 **1 passed / 2.78초**.
- 전체 저장소 회귀: `pytest tests` **452 passed, 264 skipped / 537.19초**. 운영 HTTPS opt-in 시험 3개는 명령에서 명시적으로 제외했다. PostgreSQL 명시 설정·선택 의존성/외부 실행 조건이 필요한 시험은 건너뛰었으며 실패 0개다. Vision 폴더는 자체 conftest가 루트 수집에서 제외하므로 위의 독립 89개 결과와 구분한다. 새 Chrome 단독 시험은 전체 수집 이후 추가돼 별도로 실행했다. 이번 통합 후 운영 환경 전체를 다시 시험했다는 뜻이 아니다.
- Python compileall, 휴대폰 inline JavaScript 구문, Git 충돌 마커·공백 검사와 변경 파일의 민감 키 패턴 검사를 통과했다. 가중치·캡처·인증서·DB·개인 갤러리가 Git 추적 대상에 없는 것을 확인했다.

<a id="source-36a49cc00a-git-통합"></a>
#### Git 통합

최신 Vision과 이전 연동 검증은 각각 merge commit으로 통합해 두 원격 브랜치의 기존 커밋을 보존했다. [통합 PR #41](https://github.com/Dajeong0315/KINI/pull/41)은 전체 회귀 완료 후 main에 병합하며, 원격 source tip이 main의 조상임을 재확인한 후 완료 브랜치를 정리한다. 원래 작업 공간의 미커밋 변경·기존 로컬 보관 태그·모델 검증 worktree는 보존한다.

<a id="source-36a49cc00a-적용-경계"></a>
#### 적용 경계

이번 통합은 GitHub main의 Vision 소스 통합이다. 운영 서비스는 기존 `step7-20261127-af93684d66a2`이며 이번에 서버 source·환경·DB schema·권한을 바꾸지 않는다. 서버에 무거운 Vision 의존성을 자동 설치하거나 인식 서비스를 새로 상주시키지 않는다. 새 main을 서버 전체에 적용하는 작업과 실제 휴대폰·저울·발표 장비/네트워크 검증은 별도이며 완료로 표시하지 않는다.


---

<a id="source-ffe4baaa1b"></a>
## Vision_재고DB_연동_검증

원문: [Vision_재고DB_연동_검증](https://github.com/Dajeong0315/KINI/blob/8327222b2a45a1fe100e1f177cae4ec6eec9e843/docs/verification/Vision_%EC%9E%AC%EA%B3%A0DB_%EC%97%B0%EB%8F%99_%EA%B2%80%EC%A6%9D.md)

<a id="source-ffe4baaa1b-vision-인식--a-재고-이벤트-api--로컬-sqlite-연동-검증"></a>
### Vision 인식 → A 재고 이벤트 API → 로컬 SQLite 연동 검증

> 이 문서는 2026-11-26의 검증 이력입니다. 2026-11-27 main 통합에서는 최신 `kini_inventory_sink.py`를 사용하며 기존 엄격한 `kini_inventory_client.py`는 유지합니다. 아래의 무인증 `/api/inventory/items` 문제는 현재 main에서 이미 차단되어 해당 예상 실패 표시를 제거하고 회귀 검증했습니다. 최신 병합 조건과 결과는 `Vision_main_병합검증_2026-11-27.md`를 따릅니다.

- 검증일: 2026-11-26 (KST) / 브랜치: `verify/vision-inventory-integration` (기준 `origin/main` 96fc3d2, 전달 기준 56ce52d 포함 확인)
- 범위: Vision 연결부와 시험만 추가. A/B API 계약, DB migration, 인증, 추천 규칙, C 화면(`app/templates`, `app/static`)은 변경하지 않음
- 데이터: **임시 SQLite + 합성 계정·데모 재고만** 사용. 개발 DB(`app/data/kini.sqlite3`)는 생성·변경하지 않음. Supabase·Redis·외부 AI 호출 없음 (`KINI_USE_OPENAI=0`)
- 인식 성능(§4)과 서버·DB 연동(§3)은 분리해서 기록한다. DB 등록 성공률은 인식 정확도가 아니다.

<a id="source-ffe4baaa1b-1-연결-구조와-실제-검증-범위"></a>
#### 1. 연결 구조와 실제 검증 범위

<a id="source-ffe4baaa1b-1-1-작업-전-상태-main-96fc3d2"></a>
##### 1-1. 작업 전 상태 (main 96fc3d2)

| 단계 | 상태 |
|---|---|
| 인식 입력 → 인식 후보 | `fridge_vision` 은 **main 에 없음** (미병합 `feature/fridge-vision-yolo` + 로컬 개발본). 후보는 `compare()` 결과의 added/removed |
| 후보 → A 이벤트 API | **연결 없음.** Vision 은 `captures/inventory.json`(Vision 자체 JSON)만 갱신하고, 설정 시 Supabase(`supabase_sync.py`)로 전송하도록 만들어져 있었음 → 개인 재고는 로컬 SQLite 라는 데이터 경계와 충돌 (기본 `.env` 가 비어 있어 실제 전송은 없었음) |
| A 이벤트 → 확인/거절 → SQLite → 조회 | A 구현·시험 완료 상태 (기존 시험 통과) |
| 별도 저장소 | `GET /api/inventory` 는 `app/data/inventory.json`(JSON) 을 읽음 — SQLite 재고와 무관. Vision 의 `captures/inventory.json` 도 SQLite 에 반영되지 않음 |

<a id="source-ffe4baaa1b-1-2-이번에-만든-연결-기존-계약-그대로"></a>
##### 1-2. 이번에 만든 연결 (기존 계약 그대로)

```text
Vision compare() ─ added/removed ─▶ kini_inventory_client.events_from_result()
   물체 1개 = 이벤트 1개, client_event_id = UUIDv5(촬영ID|방향|품목|순번), source="yolo", confidence=null
 ─▶ POST /api/data/inventory/events (Bearer, 로컬 주소만)  → pending_confirmation, 재고 변화 없음
 ─▶ [사람] C 화면에서 표준 재료 ID·g·재고 행 선택 → /confirm  (Vision 은 절대 자동 확정하지 않음)
     Vision 화면 'n' → 그 촬영의 대기 이벤트 /reject,  'y' → 아무것도 하지 않음 (g 를 모르므로)
 ─▶ SQLite inventory_items / inventory_event_changes / inventory_sync_state ─▶ GET /api/data/inventory
```

- `modules/vision/main.py`: `KINI_API_URL` 이 있으면 A API 로만 보냄. Supabase 는 `SUPABASE_URL` 이 있을 때만 (기존 동작 유지, 둘 다 없으면 전송 없음)
- 인증: `KINI_ACCESS_TOKEN` 또는 `KINI_LOGIN_NAME`·`KINI_PASSWORD`·`KINI_HOUSEHOLD_ID` (메모리에만 보관, 401/403 시 1회 재로그인, 로그·대기열·repr 에 남지 않음)
- 연결 실패 시 `captures/kini_queue.jsonl` 에 이벤트 본문(라벨만)을 보관 → 다음 전송 때 같은 ID 로 재전송
- 보내는 필드는 A-API-02 의 5개뿐 (사진·경로·위치·수량·가구 ID 없음). 원격 주소는 거부 (`127.0.0.1`/`localhost` 만)

<a id="source-ffe4baaa1b-1-3-시험-종류-구분"></a>
##### 1-3. 시험 종류 구분

| 구분 | 내용 | 결과 |
|---|---|---|
| A. 기존 시험 | 저장소 전체 `pytest` (임시 DB) | 210 passed, 9 skipped |
| B. 연동 통합 시험 (합성 입력) | `tests/test_vision_inventory_integration.py`: **실제 A/B 서버 코드를 로컬 HTTP 서버로** 띄우고 연결부로 합성 인식 결과 전송, HTTP 응답 + SQLite 상태 동시 확인 | 29 passed, 1 xfailed(발견 사항 P1) |
| C. 실제 인식 → API (녹화·합성 사진) | `modules/vision/tools/kini_e2e_check.py`: 실제 YOLOE+CLIP 모델 → 연결부 → 실제 서버(임시 DB, 127.0.0.1:5055). 사용자 확인은 스크립트가 모사 | 3쌍 모두 기대대로 (§3-2) |
| D. 실제 카메라 (핸드폰, phone_live) | 인식 출력만 관찰. **A API 로 보내지 않음** (phone_live 는 재고 연동 없음) | §4-3 |
| 미실시 | C 화면 E2E(Playwright 미설치), 실제 냉장고 카메라 → API, Redis 실서버 | §6 |

<a id="source-ffe4baaa1b-2-인식명--표준-재료-매핑"></a>
#### 2. 인식명 ↔ 표준 재료 매핑

A 계약대로 `detected_label` 은 자유 문자열이고 **표준 재료 ID 는 confirm 에서 사람이 고른다.** 연결부는 ID 를 추정해 보내지 않는다.
아래는 A 의 `normalize_ingredient` 가 각 라벨을 어떻게 다루는지 확인한 결과 (데모 재료 9종 DB).

| Vision 품목 → detected_label | A 정규화 | 처리 |
|---|---|---|
| tofu→두부, chicken→닭고기, carrot→당근, mushroom→버섯 | matched (4, 2, 3, 5) | 사용자 확인 후 확정 가능 |
| pepper `피망·고추` → `피망` (묶음 이름은 첫 이름) | matched (9) | 〃 |
| butter→버터, ham `햄·소시지`→햄 등 DB 미등록 | unknown | 대기 유지 (자동 등록·확정 없음) |
| OCR 상품명 `비비고 왕교자`, OCR 오탈자 `가스테라` | unknown | 대기 유지 |
| Unknown (목록에 없는 물체) | — | 이벤트를 만들지 않음 (사람이 이름을 붙인 뒤에만) |

- 낮은 신뢰도·복수 후보: 서버는 confidence 를 반영 기준으로 쓰지 않고 모든 이벤트가 pending → 임의 확정 없음 (시험 B 확인)
- 수량·단위: 이벤트에 수량이 없고, g 는 확인 단계에서 사람이 입력. 개·팩·봉지 → g 자동 변환 없음. `unit` 필드는 400 (시험 B)
- "화면에서 사라짐"은 `stock_out` **후보**일 뿐 사용·섭취가 아니다. 섭취 기록은 B 조리 완료에서만 생기며, Vision 출고 이벤트만으로 식사 기록이 생기지 않음 (시험 B §7)

<a id="source-ffe4baaa1b-3-서버db-연동-결과"></a>
#### 3. 서버·DB 연동 결과

<a id="source-ffe4baaa1b-3-1-시나리오별-시험-b-합성-인식-결과--실제-서버--임시-sqlite"></a>
##### 3-1. 시나리오별 (시험 B: 합성 인식 결과 + 실제 서버 + 임시 SQLite)

| # | 시나리오 | 기대 | 실제 | 통과 |
|---|---|---|---|---|
| 1 | 인식 결과 전송 | pending, 재고·버전 불변, 같은 결과 재전송 시 같은 event_id | 3건 pending, items 동일, version 0, 재전송 시 행 3개 유지 | ✅ |
| 2 | 신규 재료 입고 (재고 없는 가구) | 확정 후에만 생성, 소비기한별 별도 행 | 200 g(2027-01-01)·300 g(2027-02-01) 2행 | ✅ |
| 3 | 기존 재료 추가 입고 | 새 lot, 기존 lot 유지, 이력 (250, 0→250) | 동일 | ✅ |
| 4 | 입고에 기존 재고 행 지정 | 400, 변화 없음 | 400 | ✅ |
| 5 | 입고 거절 / Vision 'n' | rejected, 이후 confirm 409, 재고 불변 | 동일 | ✅ |
| 6 | Vision 'y' | A 확정 안 함 (대기 유지) | pending 1, 재고 불변 | ✅ |
| 7 | 일부 → 전량 출고 | 1000→700→0, 0 g 행 유지 | 동일 | ✅ |
| 8 | 여러 행에서 나누어 출고 | 1000 g 행 + 200 g 행에서 1100 g | 0 / 100, 이력 4건 정확 | ✅ |
| 9 | 0·음수·문자열·bool·1e9·부족·`unit`·다른 재료 행·출고 소비기한·행 없음 (10종) | 400, 이벤트 pending·확인 해시 없음, 이력 0, 음수 없음 | 10종 모두 | ✅ |
| 10 | 다른 가구 재고 행으로 출고 | 400, 해당 가구 재고 불변 | 동일 | ✅ |
| 11 | 출고 거절 | 재고 유지 | 동일 | ✅ |
| 12 | 같은 client_event_id 재전송 / 다른 내용 | 같은 ID / 409 | 동일. applied 후 재수신은 applied | ✅ |
| 13 | 같은 확인 반복 / 다른 확인 / applied 거절 | 1회 반영 / 409 / 409 | 이력 1건 | ✅ |
| 14 | 다른 촬영에서 같은 물체 재인식 | 서버 중복 방지로는 못 막음 (기록용 시험) | 서로 다른 pending 2건, 재고 불변 → **P2** | ⚠ 기록 |
| 15 | 동시 출고 (HTTP, 별도 세션 2개, 700 g×2, 잔량 1000) | 하나 200, 하나 400, 잔량 300 | 동일 | ✅ |
| 16 | 서버 중지 중 인식 → 재시작 → 재전송 | 대기열 보관 후 같은 ID 로 1회 등록 | 동일, 대기열 비워짐 | ✅ |
| 17 | 확정 응답 유실·재시도·서버 재시작 후 재시도 | 1회만 차감 | 1000→900, version 1 | ✅ |
| 18 | 미인증 / 잘못된·만료·철회 토큰 | 401 / 403, DB 변화 없음 | 동일 (이벤트 0건) | ✅ |
| 19 | 다른 가구 이벤트 확정·거절 / 조회 | 404 / 자기 가구만 | 동일 | ✅ |
| 20 | viewer 접수·확정·거절 | 403, 조회 200, DB 불변 | 동일 | ✅ |
| 21 | 로그·대기열에 비밀값 | 없음 | 비밀번호·토큰·"Bearer" 미포함 | ✅ |
| 22 | A 출고 확정 → B 조리 완료 (1인분 / 0인분) | 완료 전후 재고 동일, 식사 기록 +1 | 동일 (두 경우 모두) | ✅ |
| 23 | 같은 출고를 다른 조리에 재사용 | 409 `inventory_confirmation_required`, 재고·기록 불변 | 동일 | ✅ |
| 24 | 미확정 출고 / 다른 가구 출고 / 사용량 미달 출고로 완료 | 409(또는 403), 재고·식사 기록 불변, 연결 없음 | 409 / 409 / 409, 기록 0 | ✅ |
| 25 | 완료 요청 미인증 | 401 | 401 | ✅ |
| 26 | 재시작 후 조회·상태 유지, 추적 | 스냅숏 동일, applied/rejected/pending 구분, 이력 = 재고 변화 합 | 동일 | ✅ |
| 27 | SQLite 무결성 | integrity ok, FK 위반 0 | 동일 | ✅ |
| 28 | 개인 재고 캐시 | `personal_data_cached=false`, 재고 모듈에 cache/redis/supabase 없음 | 동일 | ✅ |
| 29 | 기존 `POST /api/inventory/items` 인증 | 401/403 이어야 함 | **인증 없이 201, 다른 가구에 행 추가 → P1** | ❌ (xfail) |

<a id="source-ffe4baaa1b-3-2-실제-인식--api-시험-c-임시-db-사용자-확인은-스크립트-모사100-g-가정"></a>
##### 3-2. 실제 인식 → API (시험 C, 임시 DB, 사용자 확인은 스크립트 모사·100 g 가정)

| 사진 쌍 | 인식 결과 | 이벤트 | 접수 후 재고 | 확인 후 |
|---|---|---|---|---|
| 녹화 영상 프레임 (`samples/real_*`) | 버터 −1 (정답) | stock_out 버터 1 | 불변 | 버터 미등록 → 대기 유지, 재고 불변 |
| 합성: 냉장고 프레임 + Kaggle 당근·피망 사진 (입고) | 당근 +4, 피망·고추 +2 | stock_in 6 | 불변 | 당근 +400 g, 피망 +200 g, version 0→6 |
| 위의 반대 (출고) | 당근 −4, 피망·고추 −2 | stock_out 6 | 불변 | 당근 −400 g, 피망 −200 g, version 6→12 |

DB 확인: 확정 이벤트 12 = 변경 이력 12, 음수 0, integrity ok, FK 위반 0, source 전부 `yolo`.
당근 사진 1장(당근 약 6개 묶음)이 4개로, 피망 사진(통 1 + 반쪽 1)이 2개로 세어져 이벤트가 4·2건 생김 → **P3** (인식 쪽 문제, 서버는 정상 동작).

<a id="source-ffe4baaa1b-3-3-완료-기준"></a>
##### 3-3. 완료 기준

| 기준 | 결과 |
|---|---|
| 입고·부분 출고·전량 출고 수량 정확 | ✅ (B 2·3·7·8, C) |
| 확인 전·거절 시 재고 유지 | ✅ (B 1·5·6·11, C) |
| 재시도·중복 확정·동시 출고에서 중복·음수 없음 | ✅ (B 12·13·15·16·17) — 단 **다른 촬영의 같은 물체**는 서버가 막지 못함 (P2) |
| 가구 간 접근 차단 | ✅ A 이벤트 API (B 10·19·24). ❌ 기존 `/api/inventory/items` (P1) |
| A 출고 후 B 완료 추가 차감 없음 | ✅ (B 22·23) |
| 실제 인식 / mock 구분 | ✅ (§1-3) |

<a id="source-ffe4baaa1b-4-인식-성능-서버db-연동과-별개"></a>
#### 4. 인식 성능 (서버·DB 연동과 별개)

공통 조건: `yoloe-v8m-seg.pt` (ultralytics 8.4.131, 원본 체크포인트 + 영어 검색어 52개, NPZ), CLIP ViT-B/16 재확인 (OpenVINO, Intel UHD 630),
기준값 YOLOE 0.25 / CLIP 확정 0.5 / 후보 0.1, i7-9700 CPU, Python 3.14, torch 2.13 CPU. 조명·거리·가림은 자료별로 아래에 적고, 모르는 값은 미측정.

<a id="source-ffe4baaa1b-4-1-식재료-인식-kaggle-smart-fridge-food-dataset-test-20종--25장--500장-웹-상품-사진-조명거리-미측정"></a>
##### 4-1. 식재료 인식 (Kaggle `smart-fridge-food-dataset` test, 20종 × 25장 = 500장, 웹 상품 사진, 조명·거리 미측정)

1등 상자 라벨이 정답인 비율 **69.0%** (345/500), 정답 라벨이 어느 상자에든 있는 비율 72.2%, 상자 없음(미인식) 51장, 평균 1.30 초/장.

| 클래스 | 1등 정답/25 | 클래스 | 1등 정답/25 |
|---|---|---|---|
| apple | 25 | lettuce(→cabbage) | 10 |
| banana | 23 | mango | 8 |
| bread | 18 | milk | 19 |
| butter | 9 | onions | 21 |
| carrots | 17 | orange | 21 |
| cheese | 14 | peppers | 22 |
| chicken | 23 | strawberry | 24 |
| cucumber | 15 | tomato | 22 |
| eggs | 20 | yogurt | 12 |
| fish | 5 | grapes | 17 |

- 대표 오인식: 생선→닭고기 5, 망고→레몬 5·바나나 4·사과 3, 오이→양배추 4, 오렌지→레몬 4, 요거트→딸기 3, 버터→OCR 포장 이름 2
- 중복 감지: 정답 라벨 상자가 2개 이상 나온 사진 127장 (여러 개가 실제로 있는 사진 포함 — 개수 정답은 미측정)
- 비교: 예전 방식(검색어만, 25종) 19.8%. Kaggle 사진은 실제 냉장고 장면과 달라 현장 정확도를 대신하지 않음

<a id="source-ffe4baaa1b-4-2-텍스트ocr-인식--식재료-인식과-별도"></a>
##### 4-2. 텍스트(OCR) 인식 — 식재료 인식과 별도

| 자료 | 표본 | 결과 |
|---|---|---|
| 합성 포장 (냉장고 프레임에 그린 '비비고 왕교자') | 1장 | 이름 정확 ("비비고 왕교자") |
| 합성 포장 (두부·라면·무지·기울임) | 4장 | YOLOE 가 포장 상자를 못 찾음 → OCR 미실행 (미인식) |
| 실제 핸드폰 카메라, 카스테라 포장 (14:23~15:32) | 정답 미확인 | '카스테라 한입' 39 / '한입 카스테라' 8+4 / '가스데라' 2 / '큰일 스데라' 1 회 → 이름 합치기로 앞 두 개는 같은 ID |
| 실제 핸드폰 카메라, 견과류 포장 | 정답 미확인 | 알레르기 안내문 '땅콩 또는 견과류 가공품' 을 상품명으로 읽음, 2글자 잡음 'sw' 1회 → **P4** |

OCR 정확도(문자·이름 단위)는 정답 라벨이 있는 실제 포장 사진이 없어 **미측정**.

<a id="source-ffe4baaa1b-4-3-실제-카메라-관찰-phone_live-a-api-미전송"></a>
##### 4-3. 실제 카메라 관찰 (phone_live, A API 미전송)

15:15~15:32 285회 인식 (화면 속 냉장고 영상 + 실제 포장). 출력 빈도만 기록하며 정답이 없어 정확도는 미측정.
'식재료 파악하기'(정밀 설정) 처리 시간 6.1~8.7 초 (포장 OCR 포함), 실시간 설정 약 0.55 초/장.

<a id="source-ffe4baaa1b-5-발견한-문제와-담당-제안"></a>
#### 5. 발견한 문제와 담당 제안

| ID | 문제 | 재현 | 제안 담당 |
|---|---|---|---|
| P1 | `POST /api/inventory/items` 가 인증 없이 본문 `household_id` 로 SQLite 재고 행 추가 (A 이벤트·버전·이력 없음). 다른 가구 재고 변조 가능 | `tests/test_vision_inventory_integration.py::test_legacy_inventory_items_endpoint_requires_auth_and_event_flow` (현재 xfail) — 토큰 없이 `{"household_id":2,"ingredient_id":4,"name":"두부","quantity":100,"unit":"g"}` → 201, 가구 2 에 100 g 행이 `data_status=verified` 로 생성, A 이벤트·sync_state 0건 | A (인증 적용 또는 A 이벤트 흐름으로 대체). 계약 변경이라 이번에 수정하지 않음 |
| P2 | 같은 물체가 **다른 촬영**에서 다시 인식되면 다른 client_event_id → 대기 이벤트 중복. 서버 ID 중복 방지로 해결되지 않음 | `test_same_object_in_different_captures_is_not_deduplicated_by_server` | Vision(장면 비교·추적 개선) + C(같은 재료 대기 이벤트를 묶어 보여주고 거절 쉽게) |
| P3 | 물체 개수 오차: 당근 묶음 1장 → 4건, 피망 통+반쪽 → 2건. 이벤트 수가 실제 출입 단위와 다름 | §3-2 둘째 줄 (`tools/kini_e2e_check.py`) | Vision (묶음 단위 판단) / C (여러 건 한 번에 확정·거절) |
| P4 | OCR 이 알레르기 안내문을 상품명으로 사용, 2글자 잡음 이름 | §4-2 | Vision (`OCR_EXCLUDE_WORDS` 에 '또는·가공품·제조시설·함유' 등 추가 검토, 최소 글자 수) |
| P5 | Vision 의 `captures/inventory.json`·서버의 `app/data/inventory.json` 이 SQLite 와 별도로 존재 → 화면마다 다른 재고를 볼 위험 | 코드 확인 (`main.py apply()`, `GET /api/inventory`) | A·C (SQLite 스냅숏만 재고 기준으로 표시) |
| P6 | 장치용 인증 없음: Vision 상시 실행에 사람 계정 비밀번호·1시간 토큰 필요 | 계약 문서 | A (장치/서비스 세션 정책) |
| P7 | 기존 Vision 의 Supabase 재고 전송 경로(`supabase_sync.py`)가 데이터 경계와 충돌 | 코드 확인 | Vision — KINI 연동에서는 비활성(기본). 제거 여부 팀 결정 |

<a id="source-ffe4baaa1b-6-변경-파일재현-명령"></a>
#### 6. 변경 파일·재현 명령

변경 (이 브랜치)

| 파일 | 내용 |
|---|---|
| `modules/vision/` | 현재 Vision 코드 (미병합 브랜치 + 로컬 개발본). 모델·사진 캐시·개인 이름표는 제외 |
| `modules/vision/kini_inventory_client.py` (신규) | A 재고 이벤트 API 연결부 (이벤트 생성·전송·거절·대기열) |
| `modules/vision/main.py` | `KINI_API_URL` 이 있으면 A API 로만 전송 |
| `modules/vision/tools/kini_e2e_check.py` (신규) | 실제 인식 → API 시험 도구 |
| `modules/vision/conftest.py` (신규) | Vision 패키지가 없는 KINI 환경에서는 Vision 시험을 수집하지 않음 |
| `tests/test_vision_inventory_integration.py` (신규) | 연동 통합 시험 30개 |
| `docs/04_작업기록/80_Vision_검증기록.md` (신규) | 이 문서 |

재현

```powershell
# KINI 환경 (Python 3.13, requirements.txt). 임시 DB 경로를 지정해 개발 DB 를 건드리지 않음
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'; $env:KINI_USE_OPENAI='0'; $env:KINI_DB_PATH="$env:TEMP\kini-guard.sqlite3"
python -m pytest -q --tb=short                                          # 239 passed, 9 skipped, 1 xfailed / 175.6초
python -m pytest tests/test_vision_inventory_integration.py -q --tb=short  # 29 passed, 1 xfailed / 56초

# Vision 환경 (Python 3.14, modules/vision/requirements.txt + 모델)
cd fridge_vision; python -m pytest tests -q                              # 31 passed
# 실제 인식 → API: 임시 DB 로 KINI 서버를 127.0.0.1 에 띄운 뒤 (합성 계정)
python tools/kini_e2e_check.py --api http://127.0.0.1:5055 --pair before.jpg after.jpg --out report.json
```

<a id="source-ffe4baaa1b-7-미검증-항목과-다음-작업"></a>
#### 7. 미검증 항목과 다음 작업

- **실제 냉장고 카메라 → A API** 연속 운용 (문 닫힘 감지 → 전송) 미실시. 이번 실제 인식 시험은 녹화 프레임·합성 사진 3쌍
- C 화면에서의 확인·거절 E2E (Playwright 미설치, C 화면 미변경) — 사용자 확인은 시험 코드가 API 로 모사
- 같은 물체 재인식(P2)·개수 오차(P3)의 실제 발생 빈도 미측정 → 부스 영상으로 촬영 단위 집계 필요
- OCR 정확도 미측정 (정답 있는 실제 포장 사진 필요)
- Redis 실서버 연동 미실시 (코드상 재고 모듈은 캐시 미사용, cache status 응답만 확인)
- 프로세스 강제 종료(커밋 도중 kill) 모사는 하지 않음. 서버 정상 재시작·응답 유실 재시도만 확인


---
