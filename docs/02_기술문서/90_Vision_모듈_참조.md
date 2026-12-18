# Vision 모듈 참조

유형: 기술 참조 · 대상: 모듈 개발자 · 관리 역할: Vision · 정리: 2026-12-03

**DOC-REF-VISION-001 · 근거:** 기존 모듈 README의 설정·동작·제약을 보존한다. 설치·기동 절차는 [로컬 실행 안내](../03_실행가이드/64_로컬_실행_및_문제해결.md)를 따른다. 아래 성능 수치는 원문 당시 측정이며 현재 장비의 보장값이 아니다. 구형 개수 재고 경로와 KINI g 재고의 경계를 유지한다.

# KINI main 통합 시 재고 연결 경계

KINI의 기준 재고는 `kini_private`의 g 단위 lot(`inventory_items`)이며 인식 결과만으로 바뀌지 않습니다. KINI에서는 `--engine yolo --no-sync`로 결과를 저장하고 루트의 `scripts/local/vision_kini_bridge.py`로 후보를 보낸 뒤 앱에서 표준 재료·실제 g·출고 lot을 확인합니다. 원격 서버는 기존 SSH loopback 터널을 사용합니다. 자세한 절차는 `docs/04_작업기록/80_Vision_검증기록.md`를 따릅니다.

아래 6장의 `supabase_sync`(LG_KINI `kini_private.inventory_items`·`inventory_events` 재고 원장에 '개' 단위로 반영, Postgres 직접 연결)은 **명시적으로 켜야 하는 기능**입니다. 루트 `.env`에 `VISION_ALLOW_LEGACY_SUPABASE_WRITE=1`을 명시하고 `KINI_API_URL`·`KINI_A_API_URL`이 없는 경우에만 활성화됩니다. 접속 정보만 넣어서는 켜지지 않습니다. `phone_live`(`vision/camera`)의 ‘DB에 반영’도 g 확인을 대신하지 않습니다. `tools/check_supabase.py`는 읽기 전용 점검만 하며 DB를 바꾸는 옵션은 없습니다. 실제 OpenAI 호출과 사진 외부 전송은 이번 통합에서 사용하지 않았습니다.


# Vision AI 냉장고 — YOLO 기반 식재료 인식 모듈 (KINI)

냉장고 안 카메라 영상만으로 **문 닫힘 감지 → 내부 촬영 → 이전·현재 사진에서 식재료 인식 → 추가·제거 계산 → (선택) LG_KINI 고내 재고 DB(kini_private) 갱신**까지 처리합니다.
GPU 없는 노트북(CPU)에서 돌아가도록 만들었고, ESP32·아두이노 같은 보드는 필요 없습니다.

```text
영상 입력 (액션캠 USB 웹캠 모드 / 영상 파일)
  → 문 닫힘 감지: (기본, 고내 LED 상시 점등) 움직임이 생겼다가 1.5초 동안 움직임이 없으면 촬영 — 밝기는 보지 않음
     (예전 방식 DOOR_DETECT_MODE=motion_brightness: 밝기도 기준으로 돌아와야 함. 영상 파일은 끝에서 자동 촬영)
  → before(직전 기준 화면) · after(지금) 사진
  → YOLOE-v8m(원본): 영어 검색어로 사진별 후보 상자 찾기 — 학습 없이 config 의 품목을 인식
  → CLIP 재확인: 상자를 잘라 다시 보고, 확신하면 그 라벨로 확정 (비슷한 물건 헷갈림 보정)
  → 포장 식품: 포장 글자를 OCR 로 읽어 이름 만들기 (예: "비비고 왕교자")
  → 보정: 고정 카메라 규칙(같은 자리 = 같은 물건, 화면이 안 바뀐 자리는 그대로)으로 오인식·놓침 보정
  → Unknown: 목록에 없거나 잘게 쪼개진 물체 → 사용자에게 이름을 물어보고 기억
  → 코드: 품목별 개수 차이 = 추가·제거, 확인 필요 여부 판단
  → captures/ 에 사진·결과 JSON·현재 재고 저장  +  (선택) LG_KINI 재고 원장 (반영 확인 시 kini_private.apply_inventory_event)
```

Kaggle 식재료 사진 20종 500장에서 1등 상자 정답률이 **예전 방식 19.8% → 지금 방식 69.2%** 입니다 (계란 1/25 → 21/25, 4-0장).
예전 방식은 `config.DETECTOR_BACKEND = "kaggle"` 한 줄로 그대로 되돌릴 수 있습니다.
모델 선택·튜닝 과정은 [최종 보고서](../../vision/docs/YOLO기반_객체인식_식재료파악_최종보고서.md)에 있습니다.

---

## 1. 폴더 구조

| 파일 | 역할 |
|---|---|
| `main.py` | 실행 파일 (영상 처리 루프, 키 조작, Unknown 이름 입력, 결과 저장, 재고 DB 전송) |
| `detector.py` | 문 닫힘(장면 안정) 감지기. `DOOR_DETECT_MODE`: `motion`(기본, LED 상시 점등) / `motion_brightness`(예전) |
| `analysis_log.py` | 시연용 분석 로그: 실행 1회 = `logs/analysis_<시각>.html` 1개. 촬영마다 문 닫힘 이후 사진 위에 객체 상자·한글 라벨 |
| `recognition.py` | 인식 엔진 3종(YOLO / OpenAI / MOCK), YOLO 의 두 방식(새 방식 / 예전 방식), CLIP 재확인, 전후 보정, Unknown 처리, 추가·제거 계산, 위치(LOC) 계산 |
| `ocr_names.py` | 포장 식품 OCR(EasyOCR) → 대표 이름 규칙. OCR 엔진은 작은 인터페이스(`OcrEngine`)로 분리 |
| `tools/build_prompt_cache.py` | 검색어 임베딩 NPZ 만들기 (인터넷 없이 실행용). 검색어를 바꾸면 다시 실행 |
| `tools/compare_detectors.py` | 예전 방식 ↔ 새 방식 비교표(`reports/compare.md`)와 상자 그림(`reports/images/`) |
| `tests/test_detector_openvocab.py` | 새 방식 단위 테스트 (모델·네트워크 없이) |
| `reid/` | 등록 물체 다시 알아보기 (4-6): `tracks.py` 위치·변화 기반 유지, `gallery.py` 증강 갤러리, `augment.py` 잘라내기·증강, `embedder.py` DINOv2/CLIP 특징 |
| `tools/eval_reid.py` | 재인식 평가 (예전 방식·원본 1장·증강 갤러리·배경 지우기 비교, 추천 기준값) |
| `tests/test_reid.py` | 재인식 단위 테스트 (모델·네트워크 없이) |
| `supabase_sync.py` | LG_KINI 고내 재고 DB 연동 창구 (백그라운드 전송, 실패 시 `state/db_outbox.jsonl` 보관 후 재전송, 확인 필요·재료 목록에 없음 알림) |
| `db/` | Postgres 직접 연결(psycopg, 읽기 전용·쓰기 연결 분리), 저장·조회 함수, 재료 ID 매핑 (6장) |
| `tools/check_supabase.py`, `tools/flush_outbox.py` | 재고 DB 읽기 전용 점검 표, 대기열 바로 재전송 |
| `tests/test_db_repository.py` | 재고 DB 연동 단위 시험 (가짜 연결·커서, 실제 DB 접속 없이) |
| `config.py` | 품목 목록, 감지·인식 기준값, 재고 DB 접속 설정, 냉장고 칸(2×2) 나누기 — **설정은 여기서만 수정** |
| `supabase/schema.sql` | **예전 public 스키마용 (기록용) — LG_KINI 에 실행하지 말 것.** 지금 구조는 `supabase/lg_kini_fridge_vision.sql`(claude.ai 작성, 저장소 미포함) |
| `tests/test_supabase_sync.py`, `tests/fake_pg.py` | 대기열·재전송·시작 재고·점검 도구 시험, 가짜 Postgres (kini_private 규칙 흉내) |
| `reports/compare.md` | 시험 사진 19장의 예전 방식 ↔ 새 방식 비교 결과 (`tools/compare_detectors.py` 출력) |
| `make_dummy_video.py` | 실제 촬영본 없이 시험할 수 있는 더미 냉장고 영상 생성 |
| `samples/` | 실제 영상에서 뽑은 시험 사진 2장 |
| `.vscode/launch.json` | VS Code '실행 및 디버그' 메뉴용 실행 설정 0~7 |
| [루트 `.env.example`](../../.env.example) | 웹·Vision·촬영 공통 설정 예시 |
| `docs/` | 최종 보고서, DB 설계 설명, 하이퍼파라미터·실험 기록(CSV) |
| `train_kaggle_cls.py`, `train_clip_probe.py`, `test_fridge_cls.py`, `eval_kaggle_cls.py`, `log_clip_probe.py` | (실험) Kaggle 데이터로 만든 식재료 분류 모델 학습·평가. 메인 실행에는 쓰지 않음 |
| `tools/build_field_crops.py`, `train_field_probe.py` | (실험) 현장 냉장고 촬영 crop 데이터셋 만들기와 전이학습 방식 비교(9-1절). 메인 실행에는 쓰지 않음 |

실행 중 생기는 파일 (Git 에 올리지 않음)

| 파일 | 내용 |
|---|---|
| `captures/` | 촬영 사진, 결과 JSON, 현재 재고 |
| `user_labels.json` | 사용자가 Unknown 에 붙인 이름표 (생김새 특징 + 위치) |
| `logs/detections.jsonl` | 새 방식의 인식 기록 (검색어 원문·점수·OCR 원문). 20MB 넘으면 `.1` 로 넘김 |
| `state/tracks.json` | 재인식: 지금 냉장고 안에 있다고 보는 물체 목록 (트랙). `python main.py --reset-reid` 로 비움 |
| `gallery/` | 재인식: 등록 물체별 특징값(`<id>.npz`)·정보(`<id>.json`)·잘라낸 사진·증강 미리보기(`<id>/preview/`) |
| `logs/reid.jsonl` | 재인식 판정 근거 (후보 1·2등 점수, 적용 규칙, 제거·이동) |
| `logs/analysis_<시작 시각>.html` | 시연용 분석 로그 (아래 5장). 사진이 파일 안에 들어 있어 이 파일 하나만 열면 됨. 개인 사진이 들어가므로 공유 주의 |
| `models/`, `weights/`, `*.pt`, `mobileclip_blt.ts` | 자동으로 내려받는 모델 파일 (단 `models/prompts_*.npz` 는 Git 에 포함) |

---

## 4. 인식 방식 (YOLO 엔진)

`config.DETECTOR_BACKEND` 로 두 방식 중 하나를 씁니다. 결과 형식은 같아서 나머지 코드(재고 계산·재고 DB·phone_live)는 그대로 동작합니다.

| 값 | 방식 |
|---|---|
| `"yoloe_openvocab"` (기본) | 원본 YOLOE + 영어 검색어 31개 품목 + **CLIP 재확인** + **포장 식품 OCR** |
| `"kaggle"` | 예전 방식 그대로 (25개 품목, `YOLO_PROMPTS` 검색어). 결과가 바꾸기 전과 똑같음을 확인함 |

`.env` 에 `DETECTOR_BACKEND=kaggle` 을 넣어도 됩니다.

### 4-0a. 글씨 우선 + Unknown 입력 (`TEXT_FIRST = True`, 기본 — 2026-11-26)

목표(문 열기 전·후 사진 비교 → 출입 식재료 → DB)에 맞춰, **이름은 확실할 때만 붙이고 나머지는 사람에게 묻는** 방식입니다.

```text
YOLOE 후보 상자 + CLIP ─┐
사진 전체 OCR 1회 ──────┴→ 글자 조각을 감싸는 상자에 배정 (포장류 상자 우선, 그다음 가장 작은 상자)
상자마다
  1) 글씨가 보이면 → 써 있는 글씨로 이름
       식품·브랜드 사전(config.FOOD_WORDS / BRAND_WORDS)으로 오인식 보정 (자모 단위 비교, 3글자 이상)
         '골멩이'→골뱅이, '우사골곧탕'→사골곰탕, '스위트론'→스위트콘, '고주참지'→고추참치
       이름 = **가장 큰 글자만** (12/10 변경: 상품명은 보통 가장 크게 씀)
         가장 큰 글자 조각 + 그에 붙어 있는 같은 크기(0.75배 이상, OCR_TITLE_SIZE_RATIO) 조각만 이름에 씀
         한글 두 줄 로고는 붙여 씀('연세'/'두유' → '연세두유'), 같은 줄·영문 두 줄은 띄어 씀('Custard Cake'), 사전 브랜드는 띄어 씀
         더 작은 글씨는 이름에 넣지 않음: 성분 문구('더단백' 아래 '우유 단백질'), 숫자 오인식('100%' → 'IOOs'),
         작은 브랜드('동원' 이 작으면 '고추참치'), 작은 부제('순수두유')
         이름 조각이 사전 단어를 잘못 읽은 것이면 사전 표기로 고침('고주참지' → '고추참치'). 바르게 읽힌 글씨는 쓰인 그대로('비비고 왕교자')
       신뢰도 = 이름 조각 중 가장 낮은 값 (사전 단어는 사전 일치도, 사전에 없는 글씨는 OCR 신뢰도 0.85 미만이면 절반 → Unknown)
       이름이 브랜드뿐이면 이름으로 안 씀 (Unknown + 입력 힌트)
       한 상자 안에 같은 이름이 여러 번 보이면 그 수만큼 셈 (쌓인 캔 3개 → 3개)
       - 반복 세기는 가장 큰 식품 이름 글씨의 0.8배 이상 크기만 (OCR_REPEAT_HEIGHT_RATIO)
         → 연세두유 한 팩의 '두유'(높이 72) + 작은 '순수두유'(48) 를 2개로 세던 문제
       - 상품명 안의 식품 단어('연세두유' → 두유)는 품목에 food 로 남겨 재고 DB 재료 매핑에 씀
  2) 글씨가 없으면 CLIP·YOLOE 신뢰도 0.75 이상일 때만 품목 라벨
       김치·주스·생수·캔·햄처럼 생김새로 구분할 수 없는 용기 품목은 글씨나 사용자 입력이 필요
  3) 물체로 보이지만(YOLOE 0.25 이상) 판단할 수 없으면 → Unknown → 사용자가 이름 입력
       → 생김새를 기억(user_labels.json)해서 다음부터 그 이름, DB 에는 입력한 이름으로 저장
버림: 가격 숫자('8,700')가 있는 상자(가격표), CLIP 이 배경(가격표·선반·벽·사람)으로 본 상자,
      글씨 상자를 감싸는 묶음 상자, 포장 안의 그림·부분 상자, 사진 끝에 잘린 물체의 글씨
```

검증 (첨부 매장 사진 3장, 1280 폭 = 핸드폰 전송 크기, 피드백 6회 반복)

| 사진 | 결과 | 틀린 이름 |
|---|---|---|
| 통조림 진열대 | 유동 번데기 ×3, 고추참치 ×2, 유동 골뱅이 ×2, 동원 고등어, 스위트콘 ×2, Unknown ×2(아래 칸 빨간 용기) | 0 (가격표 6개 모두 제외) |
| 파우치 | 비비고 삼계탕, 사골곰탕, Unknown ×2 (백설 파우치 — 입력 힌트 '백설', 위 칸 잘린 컵) | 0 |
| 컵과일 | 컵과일 ×3 (원본 해상도에서는 1개가 '조각사과'), Unknown ×4 (아래·위 칸 잘린 과일) | 0 |

개수는 일부 부족 (참치 캔 약 4 → 2, 작은 골뱅이 캔 2 → 1, 옥수수 캔 3 → 2). 처리 시간 한 장 약 9~15초 (OCR 6~8초 포함).
실시간 화면은 OCR 을 새로 하지 않고 최근 '식재료 파악하기'의 글씨 결과(같은 자리·생김새)만 다시 씁니다.

### 4-0. 새 방식 (`yoloe_openvocab`, `TEXT_FIRST = False` 일 때의 이전 규칙)

```text
YOLOE(원본 yoloe-v8m-seg.pt) ── 영어 검색어(OPENVOCAB_PROMPTS·PACKAGE_PROMPTS)로 후보 상자 (점수 0.1 이상)
  → CLIP 재확인: 상자를 잘라 CLIP(ViT-B/16)에 보여 줌
      CLIP 이 확신(50% 이상)  → 그 라벨로 확정 (YOLOE 점수가 낮아도 셈)
      확신 없음              → YOLOE 라벨, 단 점수 0.25 이상일 때만 셈 (약한 상자는 Unknown 묶음 찾기에만)
  → 포장 식품 (YOLOE 포장 검색어 또는 CLIP '포장'):
      포장 글자를 OCR → 기존 품목 단어('milk', '우유' …)가 있으면 그 품목
                      → 아니면 가장 큰 글자 2개로 이름 (예: "비비고 왕교자")
                      → 글자를 못 읽으면 CLIP 이 확신한 품목, 그것도 없으면 unknown_package
```

- **원본 체크포인트를 씁니다.** 미세조정한 YOLOE 는 학습한 품목만 찾고 검색어를 바꿀 수 없기 때문입니다. 브랜드·제품명은 어떤 모델도 모른다고 보고, 포장은 일반 이름(`food package`, `pouch`, `box` …)으로 찾은 뒤 OCR 로 이름을 만듭니다.
- **라벨 이름은 예전과 같습니다** (`milk`, `egg` …). 검색어 → 라벨 매핑은 `config.OPENVOCAB_PROMPTS` (예: `"milk carton"`, `"milk bottle"` → `milk`, `"egg"`, `"egg carton"` → `egg`).
- 추가 품목: Kaggle 데이터 20종 중 없던 `banana`, `bread`, `fish`, `mango`, `onion`, `pepper`. 재고 DB 에는 `public.ingredients` 에 대표코드·같은 이름이 있는 품목만 기록됩니다 (없으면 '재료 목록에 없음' 로그, 자동 등록 안 함 — 6장. 예외: 사용자가 Unknown 에 직접 입력한 이름은 재료 ID 없이 이름으로 저장).
- **포장 식품 이름**(`PACKAGE_LABEL_MODE`)
  - `"ocr_name"`(기본): OCR 이름을 실행 중 새 품목으로 추가해 라벨로 씀. id 는 이름에서 만든 고정값 `pkg_<해시>` 라 다시 실행해도 같은 이름이면 같은 id → 재고·DB 기록이 이어짐
  - `"generic"`: 라벨은 `packaged_food` 하나, OCR 이름은 `logs/detections.jsonl` 에만
- OCR 규칙: 신뢰도 0.4 미만 / 숫자만 / 숫자가 섞인 낱말(`1.05kg`, `t3ra`) / 용량·영양(`g` `kg` `ml` `kcal` `%`) / 안내 문구(`OCR_EXCLUDE_WORDS`: 원재료·보관·유통기한 …) / 한 글자는 버리고, **글자 높이가 큰 순**으로 2개를 골라 읽는 순서로 이어 붙임 (최대 20자).
- 속도: 상자가 작으면(48px 미만) OCR 생략, 한 장에서 OCR 은 큰 포장 6개까지, 같은 자리·같은 생김새는 30초 동안 OCR·CLIP 결과를 다시 씀.
- 같은 라벨의 큰 상자 안의 작은 상자(계란판 안의 계란 낱개)는 버리고 1개로 셉니다. 품목으로 확정된 상자와 겹치는 Unknown 묶음도 버립니다.
- **인터넷 없이 실행**: `models/prompts_<체크포인트>.npz`(검색어 임베딩)가 있으면 YOLOE 글자 모델(600MB)을 쓰지 않습니다. 검색어를 바꾸면 `python tools/build_prompt_cache.py` 로 다시 만듭니다 (안 하면 경고 후 글자 모델로 계산).

**정확도·속도 실측** (Kaggle `smart-fridge-food-dataset` test 20종 × 25장 = 500장, 1등 상자가 정답인 비율, i7-9700 CPU)

| 방식 | 정답률 | 계란 | 사진 1장 |
|---|---|---|---|
| 예전 방식 (`kaggle`) | 19.8% | 1/25 | 0.5초 |
| 새 방식, YOLOE 검색어만 (v8m / 26m / 26l) | 26.8% / 29.4% / 31.8% | 3 / 6 / 8 | 0.9 / 1.3 / 1.6초 |
| YOLOE + CLIP 재확인 (v8m / 26m / 26l, OCR 제외) | 65.0% / 65.0% / 65.2% | | |
| **최종: v8m + CLIP B/16 + OCR** | **69.2%** | **21/25** | 1.4초 |

CLIP 재확인을 붙이면 체크포인트 차이가 거의 없어서, 가장 빠른 `yoloe-v8m-seg.pt` 를 기본으로 둡니다 (`OPENVOCAB_MODEL` 로 `yoloe-26m-seg.pt`·`yoloe-26l-seg.pt` 로 바꿀 수 있고, 각 NPZ 도 만들어 둠).
남은 약점: 생선 5/25, 망고 8/25, 버터 10/25, 양상추 10/25 (Kaggle 사진은 상품 사진이라 실제 냉장고와 다름).

비교 도구: `python tools/compare_detectors.py <사진 폴더> [--conf 0.3] [--model yoloe-26m-seg.pt]` → `reports/compare.md`

**속도** — 모델은 그대로 두고 실행 방식만 바꿈 (i7-9700 + 내장 그래픽 UHD 630, 결과 동일 확인)

| 방법 | 효과 | 정확도 |
|---|---|---|
| 설정 묶음 `DETECT_PROFILES` (`live` / `full` / `default`) | phone_live 실시간: OCR 은 최근 결과 재사용만, CLIP 은 상자 10개까지 → 한 장 833 → 545 ms | Kaggle 실측 변화 없음 |
| `CLIP_VERIFY_MIN_PX` 12 → 24 | 아주 작은 상자 CLIP 생략 (CLIP 작업 약 10% 감소) | 변화 없음 |
| CLIP 을 OpenVINO 로 내장 그래픽에서 (`CLIP_VERIFY_RUNTIME="openvino"`) | CLIP 상자당 185 → 91 ms, CPU 는 YOLOE 에 양보. 식재료 파악하기 2.0 → 1.6초 | 특징 코사인 0.9999 |
| 같은 자리·같은 생김새는 30초 동안 CLIP·OCR 결과 재사용 | 고정 카메라에서 큰 효과 | 변화 없음 |

시험했지만 쓰지 않은 방법: CLIP INT8 동적 양자화(1.3배 빠르지만 특징이 크게 달라짐, 코사인 0.81), YOLOE OpenVINO(CPU 285 → 558~2319 ms 로 오히려 느림), YOLOE 입력 960(우유·포장을 놓침), 점수 높은 YOLOE 상자의 CLIP 생략(정답률 −3~−11%p).

### 4-1. 예전 방식 (`kaggle`): YOLOE 글자 프롬프트
- `config.ITEMS` 의 품목마다 영어 검색어(`config.YOLO_PROMPTS`, 예: 수박 → `"watermelon wedge"`)를 만들어 YOLOE 에 넣습니다. 상자 라벨 데이터나 학습 없이 품목을 찾습니다.
- 한 물건이 두 품목으로 동시에 잡히지 않도록 품목 구분 없는 NMS(`agnostic_nms`)로 가장 높은 점수 하나만 남깁니다 (두 방식 공통).
- 손·팔이 after 사진에 보이면 '재촬영 권장'으로 표시합니다 (두 방식 공통).
- 아래 4-2 ~ 4-5 는 두 방식 공통입니다.

### 4-2. 고정 카메라 보정
1. before·after 에서 같은 자리(IoU ≥ 0.5)의 물건은 같은 품목으로 봅니다. 이름이 다르면 점수가 높은 쪽으로 통일합니다.
2. 한쪽 사진에서만 잡혔는데 그 자리 화면이 거의 안 바뀌었으면 "그대로 있는 물건을 놓친 것"으로 보고 반대쪽에도 채웁니다. 카메라 자동 노출로 화면 전체 밝기가 바뀌어도 속지 않도록 영역 평균 밝기를 빼고 비교합니다.
3. 그래도 한쪽에만 있는 물건은 점수가 `YOLO_CHANGE_MIN_CONF`(0.35) 이상일 때만 추가·제거로 인정합니다.

### 4-3. 목록에 없는 물체 (Unknown)
- **범용 검색어**: `"object"`, `"item"` 을 함께 넣어, 어느 품목에도 안 맞는 물체가 여기로 밀려나면 `Unknown` 으로 표시합니다 (점수 0.5 이상만). 시연 영상 2개에서는 이 방식으로 잡힌 Unknown 이 없었습니다.
- **쪼개진 물체 묶기**: 포도 한 송이처럼 한 물체가 점수 낮은 작은 상자 여러 개(사과·오렌지 등)로 잡히면 하나로 묶어 `Unknown` 으로 봅니다. 점수 0.45 미만, 화면의 1% 이하 크기, 서로 붙어 있는 상자 2개 이상이 대상입니다.
- Unknown 은 재고 개수에 넣지 않습니다. 개수가 바뀌면 '확인 필요'로 표시합니다.

### 4-4. Unknown 이름 입력 (사용자 이름표)
창 모드에서 Unknown 이 나오면 **영상이 멈추고 해당 상자를 빨갛게 표시한 뒤, 터미널에서 이름을 물어봅니다.**

```text
목록에 없는 물체(Unknown) 1개 → 이름을 입력하면 기억해서 재고에 반영합니다 (건너뛰기: Enter)
  Unknown #1 (넣은 물체, 위치 [887, 314, 960, 424]) 이름은? > 포도
  기억함: Unknown #1 → 포도 (grape)
이름표 적용 후 결과: - 오렌지 1
```

- 터미널을 클릭하고 이름 입력 + Enter. 모르면 Enter 만 누르면 건너뛰고 다음에 다시 묻습니다.
- 기존 품목 이름(한글 이름·영문 id·검색어)이면 그 품목으로 셉니다. 예: `포도`·`Grape` → grape, `소시지` → ham
- 목록에 없는 이름이면 새 품목(`user_1` …)으로 추가되어 재고에 그 이름으로 들어갑니다. 재고 DB 에는 `public.ingredients` 에 같은 이름이 있을 때만 기록됩니다 (6장).
- 이름표는 `user_labels.json` 에 생김새(CLIP 특징)와 위치로 저장되어 **다음 촬영부터 묻지 않고 자동 적용**됩니다.
  - 같은 자리면 생김새 유사도 0.85 이상, 다른 자리로 옮겨졌으면 0.95 이상일 때 같은 물체로 봅니다. 냉장고 배경이 비슷해서 다른 물체끼리도 0.76~0.88 이 나오기 때문입니다.
- 이름표를 모두 지우려면 `user_labels.json` 을 삭제합니다.

### 4-5. 확인 필요(`needs_confirmation`)
모델의 자기 신뢰도가 아니라 코드 규칙으로 정합니다.
- after 사진에 손 또는 열린 문이 보임 → 재촬영 권장
- 변한 품목의 점수가 낮음(`YOLO_UNCERTAIN_BELOW` 0.35 미만)
- 한 품목이 한 번에 2개 이상 변함
- Unknown 개수가 바뀜

### 4-6. 등록 물체 다시 알아보기 (재인식, `REID_MODE = "gallery"`, 기본 — 2026-11-27)
Unknown 에 이름을 붙인 불투명 용기(예: 인절미 반찬통)를 각도가 조금 바뀌거나 자리를 옮겨도 다시 알아보게 합니다.
설정은 `config.py` 의 '4-5'. `REID_MODE = "legacy"` 로 바꾸면 위 4-4 의 예전 방식 그대로 동작합니다.

**① 위치·변화 기반 유지** (고정 카메라의 before/after 비교 = `main.py`, `compare()` 에서만)
- 지금 냉장고 안에 있다고 보는 물체 목록(트랙)을 `state/tracks.json` 에 저장합니다 (다시 켜도 유지).
- before/after 를 회색조로 바꿔 차이 → 임계값 → 작은 잡음 제거로 **변화 마스크**를 만들고, 상자마다 바뀐 픽셀 비율을 셉니다.
- after 의 상자마다 순서대로:

| 규칙 | 조건 | 처리 |
|---|---|---|
| 그대로 | 상자 안 변화 < 5% 이고 기존 트랙과 IoU ≥ 0.5 | 다시 판정하지 않고 이전 이름 (특징값 계산도 안 함) |
| 살짝 돌아감·이동 | 같은 칸, IoU ≥ 0.2 또는 중심 거리 ≤ 대각선 × 0.5, 생김새 유사도 ≥ 0.80 | 같은 물체로 보고 이전 이름. 그 모습을 갤러리에 더함 |
| 새 물체·멀리 이동 | 위 둘 다 아님 | 갤러리 전체와 비교 → 맞으면 등록 이름 / 애매하면 Unknown(입력 칸에 후보 이름) / 아니면 탐지·OCR 이름 |

- 짝이 없는 트랙: 그 자리에 변화가 있으면 **제거**, 변화가 없으면 탐지가 잠깐 놓친 것으로 보고 **유지** (재고에서 사라지지 않음).
  - 단 (2026-12-10 수정) 결과에 넣기 전에 그 자리 사진이 정말 그 물체인지 생김새로 확인합니다 (`REID_KEEP_MIN_SIM` 0.5 — 유지는 after, 제거는 before 사진).
    낮으면 지난 실행에서 목록에만 남은 트랙으로 보고 목록에서 지우고 개수에 넣지 않습니다.
    사례: 기준 사진은 빈 냉장고인데 `state/tracks.json` 에 예전 귤 트랙이 남아, 귤을 뺀 뒤에도 빈 자리에 "귤 0.94 · 그대로"가 나옴(점수는 예전 트랙 값).
    실측 유사도: 귤이 있을 때 0.93~1.00, 빈 자리 0.17~0.22.
- 등록 물체가 한 칸에서 사라지고 다른 칸에 나타나면 **위치 이동** (꺼냄·넣음이 아님). 재고 개수는 그대로이고 `logs/reid.jsonl` 에만 남깁니다.
- 이름 출처 우선순위: 사용자 이름 > 포장 글씨 > 탐지 품목 > Unknown. 낮은 쪽이 높은 쪽 이름을 덮지 않습니다.
- 데모 초기화: `python main.py --reset-reid` (트랙만 비우고 등록 갤러리는 남김).

**② 증강 임베딩 갤러리** (phone_live 와 고정 카메라 모두)
- Unknown 에 이름을 붙이면 그 자리 사진 1장을 잘라(여백 10%) **24장으로 증강**합니다: 회전 ±10·20·30°, 원근(좌우 10·20% — 용기를 좌우로 돌린 효과), 좌우 반전, 크기 0.85·1.15배, 밝기 ±25%, 대비 ±20%, 색온도, 약한 흐림을 하나씩 + 2~3개 무작위 조합 (시드 고정).
- 원본 + 증강 25장을 **DINOv2-small** 특징값으로 `gallery/<id>.npz` 에 저장합니다. 증강 사진 8장은 `gallery/<id>/preview/` 에서 눈으로 확인할 수 있습니다.
- 비교 점수 = 그 물체 갤러리와의 유사도 **상위 3개 평균**. 1등 ≥ `MATCH_SIM`(0.85) 이고 2등과 0.05 이상 차이 → 그 물체 / 차이가 작음 → 확인 필요 / 아니면 Unknown.
- **'이 물체가 아님'(네거티브)**: 이름을 붙일 때 같은 사진의 다른 물체들(겹치지 않는 상자)의 특징값을 `gallery/_negatives.npz` 에 저장합니다. 어떤 상자가 등록 물체보다 네거티브와 더 비슷하면 그 이름을 붙이지 않습니다. 등록 물체가 1개뿐이라 1·2등을 비교할 수 없을 때도 이웃 물체에 이름이 번지지 않게 합니다 (실제 샘플에서 오렌지·배경이 '인절미'로 바뀌던 문제를 막음). 나중에 그 물체를 등록하면 해당 네거티브는 지웁니다.
- 같은 물체로 확인된 실제 사진은 갤러리에 계속 더합니다 (물체당 최대 40개, 넘으면 오래된 증강본부터 지움).
- 이미 등록된 다른 물체와 유사도 0.85 이상이면 등록할 때 경고를 남깁니다 ("…과 구분이 어렵습니다. 라벨 스티커를 권장합니다." — 터미널·`logs/reid.jsonl`).
- 실시간 화면(phone_live live)은 속도 때문에 Unknown 상자만 갤러리와 비교하고, '식재료 파악하기'와 고정 카메라는 탐지 품목 상자도 비교합니다.
- 갤러리 도입 전의 이름표(`user_labels.json`)는 갤러리에 안 맞을 때 예전 방식으로 계속 비교합니다.

**처음 한 번: 특징 모델 받기** (약 90MB, 이후 인터넷 없이 실행)
```bash
pip install transformers huggingface_hub
python -c "from huggingface_hub import snapshot_download as s; s('facebook/dinov2-small', local_dir='weights/dinov2-small', allow_patterns=['*.json','*.safetensors'])"
```
내장 그래픽용 변환(`weights/dinov2-small/openvino/`)은 첫 실행 때 자동으로 만듭니다 (약 20초).

**평가** — 같은 용기를 여러 각도·위치·조명에서 5~10장씩 찍어 `eval_reid/<물체이름>/` 에, 등록하지 않은 다른 용기 사진을 `eval_reid/_unknown/` 에 넣고:
```bash
python tools/eval_reid.py          # → eval_reid/report.md, eval_reid/similarity_*.png
```
용기가 사진에 꽉 차게 찍거나, 폴더에 `boxes.json` (`{"01.jpg": [x1, y1, x2, y2]}`) 을 넣습니다.

**한계**
- 증강은 2D 변형이라 용기를 실제로 돌렸을 때 보이는 옆면·뒷면은 만들 수 없습니다 → 확인된 실제 사진을 갤러리에 더해 보완합니다.
- 같은 모양의 불투명 용기는 사진만으로 구분할 수 없습니다. 억지로 판정하지 않고 확인 필요(후보 이름)로 넘깁니다 → 뚜껑에 이름 스티커를 붙이면 글씨 우선 방식(4-0a)으로 가장 정확합니다.
- **옮긴 Unknown (2026-12-16, `UNKNOWN_MOVED_SIM` 0.75)**: 갤러리(등록 이름표)가 없는 Unknown 도, 이번 사진에서 자리를 못 찾은 Unknown 트랙과 생김새(DINOv2) 유사도가 0.75 이상이면 같은 물체가 옮겨진 것으로 보고 트랙 번호를 유지합니다(디스플레이가 이름 입력을 다시 묻지 않음). 시연 노트북 실측: 같은 Unknown 을 다른 칸으로 옮김 0.86~0.97, Unknown ↔ 귤·베이컨 ≤ 0.17, 서로 다른 Unknown 끼리 0.09~0.22. 기억된 같은 물체가 옮겨지면 '꺼냄 + 넣음' 대신 '옮김' 하나로 기록하고, 결과 상자에 이번 촬영에 처음 들어왔는지(`is_new`)를 표시합니다.
- `MATCH_SIM`(0.85)·`NEAR_SIM`(0.80) 은 아직 임시값입니다. 지시서 초깃값(0.75·0.65)에서 올린 근거는 실제 냉장고 샘플 1쌍(같은 물체 0.93~0.98, 옆의 다른 물체 0.78~0.84)과 매장 사진 평가(추천 0.82)뿐입니다. 실제 용기를 돌려 찍은 사진으로 `tools/eval_reid.py` 를 돌려 정해야 합니다.
- 탐지 결과에 분할 마스크가 없어 배경 지우기는 GrabCut 으로 대신합니다. 매장 사진 평가(시험 5장)에서 정답률이 오히려 낮고(60% → 20%) 비교 1장이 약 0.8초로 느려 기본은 끔(`REID_BG_MASK = None`).
- 속도 (i7-9700 + 내장 그래픽, OpenVINO): 등록 1회 약 1.2~1.6초 (첫 등록은 약 5초), 물체 1개 비교 약 40ms. 실시간 화면은 Unknown 상자만 비교합니다.

---

## 5. 결과물 (`captures/` 폴더)

```text
captures/
  baseline.jpg                    시작할 때의 기준 화면
  inventory.json                  현재 재고
  (재고 DB 로 아직 못 보낸 작업은 state/db_outbox.jsonl — 6장)
  capture-20261125-165256-397/
    before.jpg  after.jpg         촬영 사진
    before_yolo.jpg  after_yolo.jpg   최종 상자 표시 (초록: 품목, 노랑: 사용자 이름표, 빨강: Unknown)
    result.json
logs/
  analysis_20261208-123413.html   시연용 분석 로그 (실행 1회 = 파일 1개, 촬영마다 항목 추가)
```

**시연용 분석 로그 (`analysis_log.py`, 2026-12-08)** — 실행할 때 `logs/analysis_<시작 시각>.html` 을 만들고 촬영(문 닫힘)마다 이어 붙입니다. 브라우저로 열면 됩니다.

- 문 닫힘 이후 고내 사진(after) 위에 객체 상자와 라벨(한글 이름·영문 id·점수). 색: 초록 = 그대로 있음, 파랑 = 새로 들어옴, 빨강 점선 = 꺼냄(기준 사진에서 있던 자리), 주황 = Unknown
- 재고 변화 요약(칸 포함), 확인 필요 사유, 상자 표(객체·점수·상태·칸), 기준 사진(before)과 상자(접어 둠)
- 재고 반영·거절·변화 없음(분석 생략)·Vision 실패·DB 확인 필요(재고 불일치, 재료 목록에 없음)도 시각과 함께 한 줄씩 기록
- 상자는 YOLO 엔진의 최종 상자(보정 후)입니다. MOCK·OpenAI 엔진은 상자 정보가 없어 사진만 넣습니다
- 끄려면 `--no-analysis-log` 또는 `.env` 의 `ANALYSIS_LOG=0`. 사진 크기는 `ANALYSIS_LOG_IMAGE_WIDTH`(기본 960px)
- `python main.py --compare before.jpg after.jpg` 도 로그 파일 1개를 만듭니다

`result.json` 예시 (h265 영상, 일부 생략)

```json
{
  "capture_id": "capture-20261125-165256-397",
  "source": "yolo:yoloe-v8m-seg.pt",
  "before": {"butter": 1, "watermelon": 1, "orange": 3, "grape": 1, "juice": 2, "...": 0},
  "after":  {"butter": 1, "watermelon": 1, "orange": 2, "grape": 1, "juice": 2, "...": 0},
  "added": [],
  "removed": [{"item_id": "orange", "name": "오렌지", "quantity": 1, "locations": ["R,1"]}],
  "uncertain_items": [],
  "hand_or_open_door_visible": false,
  "needs_confirmation": false,
  "confirmation_reasons": [],
  "note": "YOLO 인식 (after): 버터 1, 수박 1, 오렌지 2, 포도 1, 주스 2",
  "unknown": {"before": 0, "after": 0},
  "unknown_regions": [],
  "latency_sec": 0.8
}
```

---

## 6. 고내 재고 DB 연동 (LG_KINI · kini_private 재고 원장)

2026-12-08 부터 LG_KINI 의 재고는 **`kini_private.inventory_items`(lot 별 현재 잔량) + `kini_private.inventory_events`(변경 원장)** 하나로 합쳐졌습니다. 예전 Vision 전용 `stock_event`·`fridge_stock`·`inventory_stock_mappings` 는 삭제됐고, `confirm_stock_event`·`reject_stock_event` 는 남아 있지만 호출하면 "retired" 오류를 냅니다. Vision 은 이제 **앱과 같은 실제 가구 재고**에 씁니다.
연동 코드는 [`db/`](../../vision/db) (psycopg 3 로 **Postgres 직접 연결**, Supabase Session pooler) 와 [`supabase_sync.py`](../../vision/supabase_sync.py)(main.py 창구)입니다. supabase-py(Data API)는 DB 연동에 쓰지 않습니다. 예전 [`supabase/schema.sql`](../../vision/supabase/schema.sql)·[DB 설계 설명](../../vision/docs/DB_재고테이블_설계_설명.md)은 기록용이며 **LG_KINI 에 실행하지 마세요.**

```text
인식 결과 ─▶ 변경 후보 (재료·칸별, 로컬에만 — DB 에 쓰지 않음)
재고에 반영(자동 또는 y) ─▶ 후보마다 트랜잭션 1개
    입고: inventory_items 새 lot('개', 수량 0) INSERT ─▶ kini_private.apply_inventory_event(stock_in, 'vision')
    출고: 같은 냉장고의 '개' lot 잠금·잔량 확인 ─▶ kini_private.apply_inventory_event(stock_out, 'vision')
    ─▶ DB 검증 트리거(validate_private_row)가 lot 잔량을 바꿈
거절(n) ─▶ DB 에 쓰지 않음
화면(iPad·모니터·앱) ◀── kini_private.current_stock (냉장고·재료·단위·칸별 잔량)
```

| 테이블·뷰·함수 | 내용 | Vision 코드가 하는 일 |
|---|---|---|
| `public.ingredients` | 공용 재료 목록. 인식 item_id → 재료 ID(`ingredient:milk`) 매핑에 씀 | 읽기만 |
| `kini_private.inventory_items` | 현재 보유 lot (수량·단위·소비기한·칸 `loc_x`/`loc_y`·`fridge_id`·`user_note` …) | 입고 lot INSERT(수량 0), `user_note` UPDATE. 잔량은 직접 고치지 않음 |
| `kini_private.inventory_events` | 원장 (`request_key`·`payload_hash`·`event_type`·`source`·`status`·`items`) | 직접 쓰지 않음 (함수가 applied 로 INSERT) |
| `kini_private.apply_inventory_event(...)` | 같은 요청 키면 기존 이벤트 반환, 내용이 다르면 거부, 없으면 applied INSERT | `source='vision'` 확정 이벤트만 |
| `kini_private.current_stock` | 냉장고·재료·단위·칸별 1행 (`qty` 는 '개' 정수일 때만, 그 밖은 `total_quantity`+`unit`) | 읽기만 |

| 파일 | 역할 |
|---|---|
| `db/pg_client.py` | 연결 2개: **reader**(읽기 전용: `read_only` + 서버 `default_transaction_read_only=on`) / **writer**(쓰기). 키워드 인자로 접속, `sslmode=require`, 접속·SQL 시간 제한 5초. 끊기면 다음 작업 때 다시 연결 |
| `db/repository.py` | `plan`(후보, 읽기만) · `apply_capture`/`apply_change`(확정 반영) · `set_user_note` · `get_current_stock` · `get_stock_items` · `get_events`. 고정 SQL 만 실행 (허용 목록 밖 SQL 은 거부) |
| `db/ingredient_map.py` | 인식 item_id → `public.ingredients.id` 매핑 (대표코드 → 이름 순, 캐시, 자동 등록 없음) |
| `supabase_sync.py` | main.py 창구: 백그라운드 전송, 대기열 `state/db_outbox.jsonl`, 확인 필요 기록 `state/vision_review.jsonl`, 알림 |
| `tools/check_supabase.py` | 읽기 전용 점검 표 (DB 를 바꾸지 않음) |
| `tools/flush_outbox.py` | 쌓인 대기열을 지금 다시 보냄 |

### 동작
- 코드가 DB 에 쓰는 것은 **5가지뿐**입니다: ① `inventory_items` INSERT(입고 lot, 수량 0 — 같은 트랜잭션에서 ②가 수량을 넣음) ② `select kini_private.apply_inventory_event(...)`(`source='vision'`, applied) ③ `inventory_items.user_note` UPDATE ④ `fridges.latest_photo` UPDATE(원격 보기 사진 위치, 2026-12-10) ⑤ `fridges.latest_objects` UPDATE(냉장고 디스플레이용 객체 crop 목록, 2026-12-15). pending 이벤트를 만들거나 원장·잔량을 UPDATE·DELETE 하지 않습니다. 프로그램은 DDL·권한 변경을 하지 않습니다 (④의 컬럼은 아래 마이그레이션으로 추가).
- **단위는 '개'(`config.VISION_COUNT_UNIT`)만** 씁니다. 사진 속 개수를 g 사용량·소비·폐기로 바꾸지 않습니다. 입고 lot 의 중량은 `unknown`, 잔량이 0 이 된 lot 도 `date_out`·`out_reason` 을 정하지 않습니다(앱·사람이 판단).
- **입고**: 재료·칸·소비기한이 같은 것끼리 새 lot 1개. 앱의 입고와 같은 순서(가구 행 잠금 → `hashtextextended(account_id,81202)` advisory lock → 요청 키 확인 → lot 0 생성 → 원장)입니다.
- **출고**: 같은 가구·같은 냉장고(`SUPABASE_FRIDGE_ID`)의 '개' lot 에서만 뺍니다. 같은 칸 → 소비기한 빠른 것 → 먼저 들어온 것 순. 다른 냉장고·다른 가구 lot 은 고르지 않습니다.
- **반영하지 않고 '확인 필요'로 남기는 경우** (아무것도 쓰지 않고 롤백): '개' 재고가 부족함, 그 재료가 g 등 다른 단위로만 있음, 같은 요청 키에 다른 내용(또는 미확정) 이벤트가 이미 있음, 읽은 뒤 잔량이 바뀜. 창 상태줄 `CHECK NEEDED: DB mismatch …`, 로그 "확인 필요", 분석 로그 경고, `state/vision_review.jsonl`(촬영 ID·재료·개수·칸·이유만, 사진·비밀값 없음)에 남습니다. 앱에서 재고를 고친 뒤 다음 촬영부터 정상 반영됩니다.
- **재전송·중복 방지**: 요청 키 = UUIDv5(고정 namespace `6f1c7f0e-…`, `vision-ledger-v1|capture_id|action|재료|칸|소비기한`), `payload_hash` = 같은 내용의 SHA-256. 같은 촬영을 다시 보내도 원장에 한 번만 들어가고 빈 lot 도 다시 만들지 않습니다. 다른 촬영(다른 capture_id)은 다른 요청이므로, 같은 물건을 두 번 세지 않는 것은 before/after 비교가 맡습니다.
- 칸은 **2×2**: `loc_x` `L`(왼쪽)·`R`(오른쪽) / `loc_y` **층 번호** `1`(아래 칸 = 1층)·`2`(위 칸 = 2층, 2026-12-10 변경 — 예전에는 위 칸 = 1). 사진 속 상자 위치로 계산하고, 모르면 둘 다 NULL. 예전 결과의 `C`(가운데)는 위치 없음 + 경고 로그.
- **재료 ID 매핑**: ① `ingredients.details->>'대표코드'` = item_id ② `ingredients.name` = `config.ITEMS` 이름(또는 결과의 표시 이름). 못 찾으면 **DB 에 쓰지 않고** 로그와 창 상태줄에 `NOT IN INGREDIENTS …`를 띄웁니다. `ingredients` 에 자동 등록하지 않습니다. `unknown` · `unknown_package` · `packaged_food` 는 어떤 경우에도 저장하지 않습니다.
- **예외 — 사용자가 Unknown 에 직접 입력한 이름 (2026-12-10, `SUPABASE_SAVE_USER_NAMED_ITEMS = True`)**: `user_*` 품목이 재료 목록에 없으면
  `inventory_items` lot 을 **`ingredient_id` = NULL, `name` = 입력한 이름**(공백 정리, 160자까지)으로 넣고 같은 트랜잭션에서 `apply_inventory_event(stock_in, 'vision')`.
  출고는 **같은 이름·`ingredient_id` 없는 lot** 에서만 뺍니다(`SQL_NAMED_LOTS_FOR_UPDATE`, 모자라면 아무것도 쓰지 않고 '확인 필요').
  이벤트 항목에는 `ingredient_id: null` + `name` 이 들어가고, 요청 키는 재료 ID 대신 `name:<이름>` 으로 만듭니다(재료 ID 있는 변경의 키·해시는 예전과 같음).
  `public.ingredients` 에는 쓰지 않으므로 허용된 쓰기 3가지(lot INSERT · `apply_inventory_event` · `user_note`)는 그대로입니다.
  - 대상 아님: OCR 로 읽은 포장 이름(`pkg_*`), 재료 목록에서 같은 이름이 2개 이상(모호)인 경우 → 예전처럼 저장 안 함.
  - 입력한 이름이 재료 목록에 이미 있으면(예: '우유') 예전처럼 그 재료 ID 로 저장합니다.
  - 한계: 앱의 레시피 추천·영양 계산은 `ingredient_id` 로 재료 목록과 연결하므로 이 lot 은 **추천·영양에 쓰이지 않을 수 있습니다** (재고 목록 `current_stock` 에는 이름으로 보임).
    첫 촬영 재고 비교(`count_stock`)도 재료 ID 있는 것만 봅니다.
- **시작 재고**: 영상 파일로 시험할 때 첫 촬영의 before 개수와 DB '개' 재고가 다르면 **로그로만** 알립니다. 실제 가구 재고이므로 자동으로 맞추지 않습니다. `python main.py --reset-demo` 는 DB 를 바꾸지 않습니다.
- **위치 이동**(재인식에서 칸만 바뀐 경우)은 DB 에 쓰지 않고 `logs/reid.jsonl` 에만 남깁니다.
- `SUPABASE_CONFIRM_MODE=ipad` 이면 DB 에 쓰지 않고 후보를 `state/vision_review.jsonl` 에 남깁니다 (새 원장과 연결된 iPad 확인 화면은 아직 없음).
- **DB 가 안 될 때도 시연은 멈추지 않습니다.** 전송은 별도 스레드에서 순서대로 하고, 연결 오류면 `state/db_outbox.jsonl` 에 쌓아 "DB 저장 대기 중 N건"을 남깁니다. 다음 촬영 때 먼저 다시 보내거나 `python tools/flush_outbox.py` 로 바로 보냅니다. 인증·권한·설정·스키마 오류도 작업을 버리지 않고 대기열에 둡니다. 예전 형식 작업(`v` 가 3 이 아닌 것: food_id·capture 시절, stock_event 시절)은 보내지 않고 `state/db_outbox_legacy.jsonl` 로 옮깁니다.
- 촬영 사진과 `result.json` 은 로컬에만 둡니다. `UPLOAD_PHOTOS=true` 면 Storage 에 올리지만(supabase-py) 사진 경로를 DB 에 쓰지 않습니다. 원본 사진이 외부로 나가므로 팀 합의 후에만 켜세요.
- **원격 보기 — 최근 내부 사진 (2026-12-10, `FRIDGE_PHOTO_ENABLED`, 기본 켬)**: 문이 닫혀 분석할 때마다(y/n 확인과 무관, r 다시 찍기 포함)
  그 촬영의 원본 사진(`after.jpg`, 상자 그림 없음)을 Storage **비공개** 버킷 `fridge-photos` 의 `<냉장고 id>/<촬영 id>.jpg` 로 올리고
  `kini_private.fridges.latest_photo` 에 `{bucket, path, capture_id, captured_at(UTC ISO)}` 를 적은 뒤 이전 사진은 지웁니다.
  - 경로를 촬영마다 바꾸는 이유: 같은 경로에 덮어쓰면 화면·CDN 이 예전 사진을 보여 줄 수 있음
  - 이미 더 최근 사진이 있으면(대기열에서 늦게 보낸 촬영) 바꾸지 않고 방금 올린 사진을 지웁니다
  - 필요: `.env` 의 `SUPABASE_URL`·`SUPABASE_SECRET_KEY`(Storage 업로드), 마이그레이션
    [20261210072407_kini_fridge_latest_photo.sql](../../deploy/lg-kini-greenfield/20261210072407_kini_fridge_latest_photo.sql) (LG_KINI 적용 완료).
    키나 컬럼이 없으면 이 기능만 꺼지고(로그 1번) 재고 반영은 그대로입니다
  - 앱(프론트) 연결: `kini_app` 은 기존 fridges 조회 권한·가구 정책으로 `latest_photo` 를 읽을 수 있습니다(수정 불가).
    버킷이 비공개이므로 앱 **서버**가 Secret 키로 `path` 의 서명 URL(짧은 만료)을 만들어 화면에 주고, 브라우저에 키를 두지 않습니다.
    `latest_photo` 가 NULL 이면 '아직 사진 없음', `captured_at` 으로 '몇 분 전 촬영'을 표시
- **냉장고 디스플레이 — 객체 crop 목록 (2026-12-15, `FRIDGE_OBJECTS_ENABLED`, 기본 켬)**: 같은 문 닫힘 촬영(after)에서 인식한 상자를
  Unknown 포함으로 잘라(여백 8%, 긴 변 최대 512px, 최대 40개, Unknown 먼저) 같은 비공개 버킷의 `<냉장고 id>/<촬영 id>/obj_<번호>.jpg` 로 올리고
  `kini_private.fridges.latest_objects` 에 `{bucket, capture_id, captured_at, count, unknown_count, new_unknown_count, objects: [{object_id, index, unknown, item_id, name, ingredient_id, loc, change, score, track_id, is_new, needs_name, bucket, path}]}` 를 적습니다.
  - Unknown 이름은 디스플레이(앱)가 사용자에게 받습니다. Vision 은 Unknown 을 재고에 쓰지 않습니다(`SUPABASE_EXCLUDE_LABELS`)
  - y/n 확인에서 n(거절)이면 재인식 트랙도 되돌리므로 목록을 바꾸지 않습니다. 이미 더 최근 촬영 목록이 있으면 바꾸지 않습니다
  - 이전 촬영의 crop 파일은 지웁니다. 업로드 실패는 로그만 남기고 재고 반영은 계속합니다
  - `latest_objects` 컬럼 마이그레이션 파일은 이 저장소에서 찾지 못했습니다. 앱(`app/services/fridge_photos.py`)은 이 컬럼을 읽습니다. LG_KINI 적용 여부 [확인 필요]

### Vision 재고 연동 계약(TBL-VISION-HANDOFF-001)과의 대응
| 계약 | 이 구현 |
|---|---|
| 원시 후보로 `inventory_events` 를 INSERT 하지 않음, 미확정은 로컬에 | 후보는 로컬(대기열·`vision_review.jsonl`)에만. 반영 확인 뒤에만 원장 |
| `source='vision'`, HTTP 의 `yolo` 와 구분 | SQL 에 `'vision'` 고정 |
| YOLO 라벨 / 표준 `ingredient_id` / 실제 `inventory_item_id` 구분 | 라벨 → `public.ingredients` 매핑, 출고는 실제 lot id. 라벨은 `items[].detected_label` 에만 |
| 개수를 g·소비/폐기로 자동 확정하지 않음 | '개' lot 만, 중량 unknown, `date_out`·`out_reason` 미기록 |
| 같은 사건 = 같은 키, 다른 내용 = 충돌 | UUIDv5 요청 키 + `payload_hash`, 충돌은 '확인 필요' |
| 신규 입고: lot 0 생성 + 같은 트랜잭션 stock_in, 재시도면 새 lot 없음 | 그대로 (요청 키 확인 후 lot 생성) |
| 출고: lot 잠금·잔량 확인, 부분 실패 전체 롤백, 기존 잠금 순서 | 그대로 |
| 기존 함수·트리거·RLS·요청 키 유일성 유지, 새 테이블·권한 우회 없음 | 그대로 (DDL·GRANT 없음) |
| 큐에 사진·토큰·비밀번호 없음, 연결 실패는 제한 재시도, 구형 큐는 수동 대조 | 그대로 |

**남은 차이 (사람이 결정·처리할 것)**
- **신뢰된 서버 경유가 아님**: 계약의 정상 경로는 "Vision 후보 → 확인 UI/인증 서버 → 원장"이고 "Vision 에 DB 관리자 키를 넣지 않음"입니다. 이번 구현은 예전 방식(시연 PC 에서 Postgres 직접 연결, `DB_USER` 는 `postgres` 계정)을 유지했습니다. `kini_app` 역할에는 `inventory_items` UPDATE 권한이 없어 원장 트리거가 실패하므로 `SET ROLE` 로 낮출 수 없었습니다. 운영 전환 때는 서버 수신 어댑터(DEC-VISION-HANDOFF-002)나 전용 제한 역할이 필요합니다.
- **자동 반영**: `needs_confirmation=false` 인 결과는 예전처럼 자동 반영합니다(시연 흐름). 불확실한 결과만 y/n 을 묻습니다.
- **조리 차감과의 대조**(KPI-VISION-HANDOFF-009): Vision 은 '개' lot, 조리는 주로 g lot 을 차감하므로 같은 소비가 두 번 빠지는지는 자동 대조하지 않습니다.

### 설정 순서
1. `pip install -r requirements.txt` (`psycopg[binary]` 포함)
2. 저장소 **루트** `.env` 에 직접 넣습니다 (예시: 루트 [`.env.example`](../../.env.example)의 Vision 절). 이 경로를 쓰려면 먼저 `VISION_ALLOW_LEGACY_SUPABASE_WRITE=1` 이 필요하고, `KINI_API_URL`·`KINI_A_API_URL` 이 있으면 켜지지 않습니다. 접속 값은 Supabase 대시보드 → **Connect → Session pooler (IPv4)** 에 있습니다.
   ```text
   DB_HOST=<Session pooler host>
   DB_PORT=5432
   DB_NAME=postgres
   DB_USER=<postgres.프로젝트ref>
   DB_PASSWORD=<직접 입력>          # 특수문자는 그대로. # 이 들어 있으면 "따옴표"로 감싸기
   SUPABASE_ACCOUNT_ID=<가구 uuid>   # kini_private.fridges 에서 확인 (점검 도구가 존재 여부를 알려 줌)
   SUPABASE_FRIDGE_ID=<냉장고 uuid>
   SUPABASE_CONFIRM_MODE=local
   ```
   - **API-VISION-ACCOUNT-ID-1211** — 상위 API-LGK-ID-1211. `SUPABASE_ACCOUNT_ID`에는 가구 문자열 ID, `SUPABASE_FRIDGE_ID`에는 냉장고 UUID를 설정합니다. 직접 DB 연동 스위치가 꺼져 있거나 해당 설정이 비어 있거나 형식이 잘못되면 로그를 남기고 DB 연결을 사용하지 않습니다. 쓰기 전에 해당 냉장고가 가구에 속하는지 확인합니다.
   - **`.env` 는 공유·커밋·업로드하지 마세요** (`.gitignore` 에 들어 있음). `DB_PASSWORD` 는 전체 권한 계정의 패스워드입니다. 로그·오류에는 host:port 만 나오고 패스워드는 남기지 않습니다.
   - `SUPABASE_PUBLISHABLE_KEY` / `SUPABASE_SECRET_KEY` 는 DB 연동에 필요 없습니다 (사진 업로드를 켤 때만 `SUPABASE_URL`·`SUPABASE_SECRET_KEY`).
3. `python tools/check_supabase.py` → 읽기 전용 점검 표: 접속, 읽기 전용 여부, `inventory_items`·`inventory_events`·`current_stock` 조회, `apply_inventory_event` 서명과 `source='vision'` 허용(`pg_proc`·`pg_constraint` 로만 확인, 호출하지 않음), 가구·냉장고 ID, `config.ITEMS` 재료 매핑 성공·실패 목록. **DB 를 바꾸지 않습니다.**

### 시험 (실제 DB 에 쓰지 않음)
```bash
python -m pytest tests/test_db_repository.py tests/test_supabase_sync.py -q
```
가짜 연결·커서(`tests/fake_pg.py`)가 실제 원장 규칙(요청 키·내용 해시, lot·단위·부호·잔량 검사, 외래키, 읽기 전용 거부, 롤백)을 흉내 냅니다. 입고 lot 0 → 원장, 재전송 시 한 번만, 칸·소비기한 순 출고, 다른 냉장고·가구 lot 제외, 재고 부족·g 단위만 있음·충돌 시 쓰지 않음, 거절은 쓰지 않음, 대기열·재전송·legacy 이동, 시작 재고는 비교만, 예외 분류, 패스워드 미노출, 허용 SQL 목록(쓰기 3종)을 확인합니다. `tests/conftest.py` 가 시험 중 실제 접속(`psycopg.connect`)을 막습니다.

2026-12-08 에는 추가로 ① 실제 LG_KINI 에서 읽기 전용 연결로 모든 SQL 을 `EXPLAIN` 만 해 컬럼·타입을 확인했고(실행 없음), ② 실제 DB 의 함수·트리거·제약·뷰 정의를 읽기 전용으로 받아 로컬 임시 Postgres 에 복제한 뒤 이 코드로 입고·재전송·출고 순서·재고 부족·g 단위·충돌·특이사항·동시 출고 경합(하나만 성공, 음수 없음)·거절을 실행해 모두 기대대로인 것을 확인했습니다. **실제 LG_KINI 에 쓰는 시험은 하지 않았습니다.**

---

## 7. 설정 바꾸기 (`config.py`)

### 시연 식재료 바꾸기
`ITEMS` 에 `item_id`, 한글 이름, 생김새 설명을 넣고, YOLO 검색어가 item_id 와 다르면 `YOLO_PROMPTS` 에 영어로 짧게 적습니다.
검색어는 **실제 포장의 생김새**로 적을수록 잘 잡힙니다. 예: `"butter": "yellow butter block"`
결과 확인은 `captures/*/after_yolo.jpg` 로 합니다.

### 인식 기준값

| 값 | 기본 | 뜻 |
|---|---|---|
| `YOLO_MODEL` | `models/yoloe-v8m-seg.pt` | 인식 모델 (없으면 자동 다운로드) |
| `YOLO_CONF` | 0.2 | 이 점수 이상인 상자만 개수로 셈 |
| `YOLO_UNCERTAIN_BELOW` | 0.35 | 이보다 낮으면 '불확실' |
| `YOLO_CHANGE_MIN_CONF` | 0.35 | 새로 생기거나 사라진 물건 인정 최소 점수 |
| `YOLO_REGION_CHANGE_RATIO` | 0.15 | 자리 픽셀 변화가 이보다 적으면 '그대로 있음' |
| `YOLO_GENERIC_PROMPTS` / `YOLO_UNKNOWN_CONF` | `["object","item"]` / 0.5 | 범용 검색어 Unknown |
| `YOLO_FRAGMENT_CONF`, `YOLO_GROUP_MAX_CONF`, `YOLO_GROUP_MAX_AREA`, `YOLO_GROUP_GAP` | 0.1, 0.45, 0.01, 0.15 | 쪼개진 물체 묶기 |
| `USER_LABEL_SIM` / `USER_LABEL_SIM_SAME_PLACE` | 0.95 / 0.85 | 사용자 이름표 자동 적용 기준 |

새 방식(`yoloe_openvocab`) 기준값 — `config.py` 의 '4-3' 부분

| 값 | 기본 | 뜻 |
|---|---|---|
| `DETECTOR_BACKEND` | `"yoloe_openvocab"` | `"kaggle"` 이면 예전 방식 |
| `OPENVOCAB_MODEL` | `models/yoloe-v8m-seg.pt` | 원본 YOLOE 체크포인트 |
| `OPENVOCAB_PROMPTS` / `PACKAGE_PROMPTS` | 31개 품목 / 9개 | 라벨 → 영어 검색어, 포장 식품 검색어 |
| `OPENVOCAB_CONF` / `OPENVOCAB_CONF_PER_LABEL` / `PACKAGE_CONF` | 0.25 / `{}` / 0.25 | 기준값 (품목별로 따로 가능) |
| `CLIP_VERIFY` / `CLIP_VERIFY_MODEL` | True / `"ViT-B/16"` | CLIP 재확인 (`"ViT-B/32"` 면 약 2배 빠름) |
| `CLIP_VERIFY_RUNTIME` | `"openvino"` | 내장 그래픽 → CPU 순으로 OpenVINO, 안 되면 `"torch"` |
| `TEXT_FIRST` | True | 글씨 우선 + Unknown 입력 방식 (4-0a) |
| `LABEL_MIN_CONF` / `OBJECT_MIN_CONF` | 0.75 / 0.2 | 라벨을 붙이는 최소 신뢰도 / 물체로 잡는 최소 점수 (그 사이는 Unknown). `OBJECT_MIN_CONF` 는 `.env` 로 바꿀 수 있음 (12/14 시연 노트북 액션캠: 귤 0.153 → 0.12 사용) |
| `FOOD_WORDS` / `BRAND_WORDS` | 식품 약 140 / 브랜드 약 35 | OCR 오인식 보정·이름 짓기 사전. 새 식품은 여기에 추가 |
| `OCR_FUZZY_MIN` / `OCR_FALLBACK_MIN_CONF` | 0.75 / 0.85 | 사전 단어 유사도 / 사전에 없는 글씨의 최소 OCR 신뢰도 |
| `CLIP_TEXT_REQUIRED_LABELS` | 김치·주스·생수·캔·햄 | 생김새만으로 라벨하지 않는 용기 품목 |
| `CLIP_BACKGROUND_PROMPTS` | 가격표·선반·벽·사람 … | 식재료가 아닌 것으로 버릴 대상 |
| `OCR_FULL_MAX_SIDE` | 1600 | 사진 전체 OCR 때 긴 변 |
| `DETECT_PROFILES` | live / full / default | 실시간·정밀·촬영 비교용 설정 묶음 (phone_live) |
| `OCR_NAME_MERGE_RATIO` | 0.75 | 비슷하게 읽힌 포장 이름을 한 품목으로 합침 |
| `CLIP_VERIFY_CAND_CONF` / `CLIP_VERIFY_MIN_PROB` | 0.1 / 0.5 | 후보 상자 점수 / CLIP 확정 확률 |
| `PACKAGE_LABEL_MODE` | `"ocr_name"` | `"generic"` 이면 `packaged_food` 하나 |
| `OCR_MIN_CONF`, `OCR_NAME_PARTS`, `OCR_NAME_MAX_LEN`, `OCR_EXCLUDE_WORDS` | 0.4, 2, 20, 원재료·보관 … | OCR 이름 규칙 |
| `PACKAGE_KEYWORDS` | milk: milk·우유 … | 포장 글자에 이 단어가 있으면 기존 품목 라벨 |
| `OCR_MIN_BOX_PX`, `OCR_MAX_PER_FRAME`, `OCR_CACHE_SECONDS` | 48, 6, 30 | 속도 |

### 감지 기준값 튜닝 (부스 조명에서 꼭 한 번)
창 위쪽 숫자(`motion`, `bright`, `base`, `scene`)와 `state: … (door: motion)` 을 보면서 조정합니다.

**문 닫힘 판단 방식 (`DOOR_DETECT_MODE`, 2026-12-08 시연 기준)** — 시연 냉장고는 **고내 LED 가 항상 켜져** 있어 밝기로는 문 열림을 알 수 없으므로 기본값을 `motion` 으로 바꿨습니다.
움직임(손·문, `MOTION_START_RATIO` 초과)이 `MOTION_MIN_ACTIVE_SECONDS`(0.3초) 이상 이어진 뒤 `SETTLE_SECONDS`(1.5초) 동안 움직임이 없으면(`MOTION_STILL_RATIO` 미만) 문이 닫혔다고 보고 촬영합니다. 0.3초보다 짧은 움직임(LED 깜빡임·진동)은 잡음으로 버립니다. 기준 사진과 거의 같으면(`NO_CHANGE_RATIO`) 분석을 생략합니다. 예전 방식(밝기도 기준으로 돌아와야 촬영)은 `.env` 에 `DOOR_DETECT_MODE=motion_brightness`.

| 증상 | 바꿀 값 |
|---|---|
| 문을 닫기 전에 찍힘 (문을 연 채 손을 멈춤) | `SETTLE_SECONDS` 를 늘림 (예: 2.5). 시연 안내에서 "다 넣고 문을 닫아 주세요" |
| 가만히 있어도 `ACTIVE` 로 바뀜 (화면 노이즈·LED 깜빡임) | `MOTION_START_RATIO`, `PIXEL_DIFF_THRESHOLD`, `MOTION_MIN_ACTIVE_SECONDS` 를 올림 |
| 식재료를 바꿨는데 '변화 없음'으로 처리됨 | `NO_CHANGE_RATIO` 를 낮춤 |
| (motion_brightness 모드) 문을 열어도 `ACTIVE` 로 안 바뀜 | `BRIGHTNESS_DELTA` 를 낮춤. 문 열 때와 닫을 때 `bright` 차이의 절반 정도가 적당 |

> `motion` 방식은 **움직임이 멈춘 것**을 문 닫힘으로 봅니다. 문을 연 채 1.5초 이상 가만히 있으면 문을 닫기 전에 찍힐 수 있습니다
> (시험: 문이 열린 채 찍은 h265 영상에서 사람이 멈춘 순간 촬영됨). 이때 일부만 바뀐 결과가 먼저 반영되고, 다시 움직였다 멈추면 나머지가 이어서 반영됩니다.
> 결과 사진에 손·열린 문이 보이면 '확인 필요'로 표시됩니다. 부족하면 `c` 키(또는 iPad 버튼) 수동 촬영을 함께 씁니다.

**문 닫힘 트리거 = "학습한 문 닫힘 배경과 같은지 비교" (2026-12-08 결정 → 2026-12-10 구현, `closed_scene.py`)**
카메라는 **문에 달려 내부를 바라봄** → 문이 열리면 카메라도 같이 돌아가 방(바깥)을 보므로, 닫힘 = "카메라가 학습한 내부 배경을 다시 보는 상태"입니다.
움직임 정지만 보는 `motion` 방식은 "열린 채 정지"를 구분하지 못해 이 방식으로 바꿨습니다.

- 12/8 에는 고정 구조물의 특징점(ORB/AKAZE) 정합으로 정했지만, 완성된 시연 냉장고 내부(흰 스티로폼 + LED)는 무늬가 거의 없어
  특징점이 **ORB 29개·SIFT 4개**(12/10 실측, 1080×1920)뿐이라 정합이 불가능 → 같은 원칙을 **격자 칸별 색(Lab) 비교**로 구현했습니다.
- 학습: 문을 닫은 **빈 냉장고**에서 `python tools/learn_closed_scene.py` (3초, 카메라 회전값 그대로) → `state/closed_scene.npz`(칸별 평균 색·허용 오차),
  `closed_scene.jpg`(빈 냉장고 화면), `closed_scene.json`. 선반·조명·카메라 각도·회전을 바꾸면 다시 학습합니다 (화면 크기가 다르면 실행 시 안내 후 종료).
  학습 때 **가운데 선반 블록(층을 나누는 스티로폼 사각형)의 위·아래 가장자리 위치**도 찾아 저장하고 로그에 y 범위를 보여 줍니다.
  선반 정보가 없는 예전 학습 파일이면 `closed_scene.jpg` 에서 자동으로 찾습니다 ("다시 학습 권장" 표시).
- 판정 (`CLOSED_*` 설정) — **0.9 는 고정 구조(가운데 선반 블록)에만 적용** (12/10 사용자 결정):
  - **선반 일치율** = 가운데 선반 블록 띠 안의 칸 색(16×2 격자, 위아래 15% 여백 제외)이 학습 값 ± 허용 오차 안에 드는 비율.
    매 프레임 학습 위치 ± 화면 높이 3% 안에서 가로 가장자리 쌍을 다시 찾고(가장자리 세기 ≥ 학습의 0.3배, 후보 3개씩, 띠 높이 ±25%),
    색이 가장 잘 맞는 쌍을 씀 → 문을 닫을 때 카메라가 조금 흔들려도, 선반 바로 위 식재료 가장자리를 잘못 잡아도 맞는 띠를 고름.
    식재료는 위·아래 칸에 놓이고 선반 블록 앞면은 거의 가려지지 않으므로 식재료가 많아도 1.0 에 가깝게 유지됨.
  - 전체 배경 일치율(12×20 격자)은 **보조 조건(≥ 0.5)** 으로만 씀: 비교 기준은 ① 빈 냉장고 배경 ② 마지막 확정(`y`) 화면 중 높은 쪽,
    화면 전체 밝기·색 차이(자동 노출·화이트밸런스)는 중앙값만큼 빼고 비교. 전체 < 0.5 면 선반 비교를 하지 않음(방을 볼 때 계산 절약).
  - 닫힘 = **선반 일치율 ≥ 0.9** + 전체 ≥ 0.5 + 화면 멈춤 / 열림 = 전체 < 0.45 가 0.3초.
    열림 → 닫힘이 **3초** 이어지면 **자동 촬영 1번** (12/10 사용자 지정 0.9·3초).
  - 12/10 실측 (선반 방식): 실제 닫힘 촬영 3건 모두 선반 일치 **1.00** (선반 y 900~1044 / 898~1044 / 908~1034, 전체 일치는 0.85·0.82·0.97),
    예전 방·책상·다른 스티로폼 상자 사진은 선반 최대 0.34 · 전체 ≤ 0.51. 프레임당 약 8 ms. 학습 선반 위치 y 898~1044.
    (전체 일치율에 0.9 를 걸면 실제 촬영 3건 중 2건이 닫힘으로 안 잡혀서 이 방식으로 바꿈)
  - 실행할 때 문이 닫혀 있으면(또는 열린 채 시작해 처음 닫히면) 그 화면을 **기준(before)** 으로만 저장하고 찍지 않습니다.
  - 기준 화면과 거의 같으면(바뀐 픽셀 < 0.3%, 문만 열었다 닫은 경우) 분석을 생략합니다.
- 12/10 실측: 학습 화면 일치율 1.00(카메라 4초 실시간도 1.00), 예전 방·책상 사진 0.00~0.01, 비슷한 다른 스티로폼 상자 내부 ≤ 0.51,
  학습 화면에 귤·용기를 합성한 화면 0.81~0.96, 화이트밸런스·노출 변화 1.00. **선반 방식으로 실제 문 열고 닫기 시험은 아직** —
  화면 둘째 줄의 "문 열림/닫힘 (선반 일치 0.xx · 전체 0.xx)" 로 확인. 빈 냉장고에서 다시 학습하면 선반 허용 오차를 여러 프레임으로 정함.
- 보조안: 내부에 ArUco 마커를 붙이면 무늬 없는 내부에서도 위치 확인을 보강할 수 있습니다.

**시험 모드 (카메라 기본)** — 인식한 식재료가 DB에 잘 추가·제거되는지 확인하는 용도입니다.
카메라로 `python main.py` 를 실행하면 이 모드가 기본입니다 (예전 움직임 감지는 `--auto`, 영상 파일은 움직임 감지가 기본).
맨 위에 단축키 안내, 둘째 줄에 지금 단계(문 상태·배경 일치율 / `VISION RUNNING` / 결과 확인), 셋째 줄에 최근 상태(반영함·거절함·DB 확인 필요 등)가 한글로 표시됩니다.
화면은 카메라 화면 전체가 모니터 안에 들어가게 줄여 보여 줍니다 (세로 화면 가운데 정렬).

```bash
cd vision
python tools/learn_closed_scene.py          # (처음 1번 / 냉장고·카메라를 바꾼 뒤) 문 닫은 빈 냉장고에서 배경 학습
python main.py                              # 카메라 0번 + 시험 모드, LG_KINI DB 연동(.env 설정 시)
python main.py --rotate 90                  # 시작할 때 화면 회전 (없으면 state/camera_rotation.txt). 바꾸면 배경 다시 학습
python tools/show_vision_ledger.py          # (다른 터미널) DB 에 찍힌 Vision 입출고·현재 재고 — 읽기 전용
```

| 키 | 동작 |
|---|---|
| (문을 열었다 닫음) | 학습한 배경으로 돌아와 3초 멈추면 자동 촬영 → 화면 고정, 기준 화면과 비교 분석 (`VISION RUNNING`) |
| `y` | 객체 인식 정확함 → 재고·DB 반영, 이 화면이 다음 기준이 됨 |
| `n` | 객체 인식 불확실함 → DB 미반영(거절), 기준 화면 유지 |
| `r` | 다시 찍기: 지금 결과는 버리고(DB 미반영, 기준 화면 유지) 지금 화면을 바로 다시 촬영·분석. 결과가 없을 때도 지금 화면 촬영. 문이 닫혀 있을 때만, 분석 중에는 안 됨 |
| `q` / `ESC` | 종료 |
| (마우스) 결과 화면의 상자 클릭 | 입력 창: **이름 저장**(Enter, 한글 가능) → `user_labels.json`·재인식 갤러리에 기억 → 이름표를 적용해 같은 촬영을 다시 분석 / **물체 아님 (취소)**(Delete) → 그 상자만 결과에서 빼고 개수·추가·제거를 다시 계산 (다시 검출하지 않음) / 닫기(Esc) |

- 12/10 변경: 단축키를 `y`·`n`·`q` 만 남김 (`c` 촬영·`r` 다시하기·`t` 회전·`b` 기준 화면 삭제). 결과를 `y`/`n` 으로 정하기 전에 문을 닫으면 촬영하지 않습니다 (먼저 `y`/`n`, 그다음 문을 다시 열었다 닫음).
  같은 날 사용자 요청으로 `r` 을 **다시 찍기**로 되살림 (예전 `r` 은 결과만 버리고 `c` 로 다시 촬영 → 이제 버린 뒤 바로 지금 화면 촬영). 창 첫 줄의 "(문을 열었다 닫으면 자동 촬영)" 문구는 지움.
- 결과는 `y`/`n` 을 누를 때 저장·DB 후보 기록됩니다.
- **Unknown**: 결과 화면의 Unknown 상자에 "Unknown — **어떤 식재료인가요?**" 가 표시되고, 클릭하면 같은 질문의 입력 창이 뜹니다.
- **Unknown 표시 기준 0.2** (2026-12-10): 글씨 우선 방식(기본) `OBJECT_MIN_CONF` 0.25 → 0.2, 이전 방식 `YOLO_UNKNOWN_CONF` 0.5 → 0.35 → 0.2,
  새로 생기거나 사라진 Unknown 인정 `YOLO_UNKNOWN_CHANGE_MIN_CONF` 0.2 (일반 품목은 `YOLO_CHANGE_MIN_CONF` 0.35 그대로).
  배경으로 판단한 상자(CLIP)는 여전히 버립니다. 약한 상자가 더 많이 Unknown 으로 보이므로 물체가 아니면 '물체 아님'으로 취소합니다.
  글씨를 어느 상자에 줄지 고르는 기준은 `TEXT_OWNER_MIN_CONF` 0.25 로 따로 둬 예전과 같습니다.
- **실시간 상자** (2026-12-08): 문이 닫혀 있을 때 실시간 화면에 지금 보이는 물체의 상자·이름(점수)을 그립니다. 분석 스레드가 쉬는 동안 `LIVE_DETECT_INTERVAL`(기본 0.5초, 0 이면 끔)마다 설정 묶음 `live`(글씨 인식 없음, 약 0.3초)로 검출하며 인식 기록 파일에는 남기지 않습니다. 참고용이며 재고 반영은 문 닫힘 촬영 → `y` 로만 합니다. 색: Unknown 빨강, 사용자 이름표 노랑, 그 외 초록.
- **결과 화면 상자**: Unknown 빨강, 넣음 초록, 꺼냄 주황, 그대로 회색. 모든 상자를 클릭해 이름을 붙이거나 하나씩 '물체 아님'으로 취소할 수 있습니다. 취소한 상자는 before·after 양쪽과 트랙(냉장고 안 물체 목록)에서 함께 빠져 '꺼냄'으로 잘못 세지지 않고, 같은 촬영을 이름표로 다시 분석해도 다시 나오지 않습니다 (`result.json` 의 `dismissed_boxes`). 다음 촬영에는 영향을 주지 않습니다.
- 이름 입력은 터미널이 아니라 Python 안의 작은 입력 창(tkinter)으로 받습니다. 예전에는 터미널 입력을 기다리는 동안 영상 창이 '응답 없음'이 됐습니다.

---

## 8. 액션캠 연결

1. 액션캠을 **USB 웹캠 모드**로 설정하고 노트북에 연결합니다. (모델마다 메뉴 이름이 다름)
2. `python main.py` 실행 — 기본 입력이 카메라 0번입니다 (`config.DEFAULT_SOURCE = "0"`, 2026-12-08부터). 노트북 내장 카메라가 잡히면 `--source 1`, `2` 로 바꿉니다.
   카메라가 열리지 않으면 예전처럼 시험 영상으로 대신 재생하지 않고 오류 메시지를 내고 종료합니다. 영상 파일은 `--source <경로>` 로만 재생합니다.
3. 액션캠의 **자동 전원 꺼짐·화면 꺼짐**을 끄고, **USB 전원을 꽂은 채 몇 시간 켜 두는 테스트**를 먼저 합니다.
4. 가능하면 **노출·화이트밸런스를 고정**합니다. 자동이면 문을 열 때마다 밝기가 출렁여 감지가 흔들립니다.
5. 프로그램은 시작 후 30프레임을 버리고(자동 노출 안정 대기) 기준 화면을 저장합니다.
6. 식재료를 **쌓지 말고 한 층으로 펼쳐** 두세요. 가려진 물건은 어떤 YOLO 모델도 잘 찾지 못합니다 (보고서 10장).

---

## 9. (실험) Kaggle 데이터 분류 모델

YOLOE 상자를 잘라 다시 분류하는 2단계 인식을 시험했습니다. **메인 실행에는 연결하지 않았습니다.**

| 모델 | Kaggle 시험 정확도 | 실사(냉장고 영상) |
|---|---|---|
| YOLOv8m-cls 미세조정 (`train_kaggle_cls.py`) | 0.876 | 오렌지 → 망고 0.99 등 확신 오답 |
| CLIP-B/32 + CLIP-B/16 + EfficientNetV2-S 앙상블 (`train_clip_probe.py`) | 0.9476 | 확신 오답은 없지만 대부분 "모름" |

데이터: Kaggle `alyamibrahim/smart-fridge-food-dataset` (kagglehub 로 받아 `../kaggle_data/` 에 둠, Git 미포함).
실사 정확도를 올리려면 부스 냉장고 사진 수집이 필요합니다. 자세한 내용은 [최종 보고서](../../vision/docs/YOLO기반_객체인식_식재료파악_최종보고서.md), 설정값과 실험 기록은 [docs/hyperparameters.csv](../../vision/docs/hyperparameters.csv) 에 있습니다.

---

### 9-1. (실험) 현장 crop 전이학습 비교 (2026-12-11)

실제 시연 냉장고 촬영으로 "분류기를 현장 데이터로 학습하면 나아지는가"를 확인했습니다. **메인 실행에는 연결하지 않았습니다.**

1. `python tools/build_field_crops.py` — `captures/` 의 2026-12-10 10:40 이후 촬영에서 YOLOE(학습 없음)로 상자를 찾아 `runs/field_crops/crops/`, `crops.csv`, 모아보기(`sheet_*.jpg`)를 만듭니다. 사진·DB·갤러리는 바꾸지 않습니다. `crops.csv` 의 `label` 칸은 사람이 모아보기를 보고 채웁니다(`_` 로 시작하는 값은 제외).
2. `python train_field_probe.py` — 촬영 회차(12/10 오전·12/10 오후·12/11 오전)를 하나씩 시험용으로 빼는 교차검증으로 7개 방식을 비교합니다. 결과는 `runs/field_probe/summary.md`·`summary.csv`·`results.csv` (`runs/` 는 Git 미포함).

| 방식 | 품목당 1장 | 3장 | 5장 | 전부 |
|---|---|---|---|---|
| 제로샷 CLIP B/16 (학습 없음) | 1.000 | 1.000 | 1.000 | 1.000 |
| 생김새 기억 DINOv2 (현재 갤러리 방식, 학습 없음) | 1.000 | 1.000 | 1.000 | 1.000 |
| 생김새 기억 CLIP B/16 | 0.936 | 0.971 | 0.986 | 0.986 |
| 선형 프로브 CLIP B/16 | 0.983 | 0.990 | 0.987 | 0.986 |
| 선형 프로브 DINOv2 | 0.999 | 1.000 | 1.000 | 1.000 |
| Kaggle 학습 MLP 중간층으로 시작 → 현장 미세조정 | 0.999 | 0.999 | 0.997 | 1.000 |
| 같은 구조 무작위 시작 | 0.989 | 0.986 | 0.986 | 0.986 |

- 데이터: crop 70개, 5종(귤·김치통·치이카와 틴·더단백·연세두유), seed 10회 평균. 라벨은 사람이 사진을 보고 확인했습니다.
- 해석: 시연 품목은 학습 없이도 분류가 포화(1.000)되어 분류기 미세조정 효과를 측정할 수 없습니다. 유일한 어려운 crop(더단백 윗부분만 보이는 사진)에서 Kaggle 가중치로 시작한 모델은 31회 중 3회, 무작위 시작은 26회 틀렸습니다(표본 1개라 경향으로만 봅니다).
- 결론: 12/10 현장 오류는 상자(탐지) 단계였으므로 다음 미세조정 대상은 YOLOE 탐지기입니다. 설치된 ultralytics 8.4.131 에 `YOLOEPESegTrainer`(linear probing)와 `YOLOESegTrainer`(전체 미세조정)가 있습니다. 상자 라벨 데이터는 아직 없습니다.

---

## 10. 알려진 한계

- **글씨 우선 방식은 매장 사진 3장으로만 맞췄습니다.** 실제 냉장고(조명·각도·성에·가림)에서는 다시 확인해야 합니다. 같은 사진도 해상도에 따라 OCR 결과가 조금 달라집니다 (1280 폭과 원본 4032 폭에서 컵과일 1개의 이름이 다름).
- 0.75 기준 때문에 생김새로만 알아볼 수 있는 물건(과일·채소)도 확신이 부족하면 Unknown 이 됩니다. 사용자가 한 번 이름을 붙이면 다음부터는 기억합니다.
- EasyOCR 의 한글 오인식이 잦아 사전(FOOD_WORDS)에 없는 식품은 글씨로 이름이 잘 나오지 않습니다 → Unknown + 입력 힌트로 처리됩니다.
- '식재료 파악하기'(정밀) 한 장에 약 9~15초 (사진 전체 OCR 6~8초).

- **새 방식의 정확도는 Kaggle 상품 사진 기준입니다.** 실제 부스 냉장고 사진·계란·시판 포장 식품 사진으로는 아직 재 보지 않았습니다. 부스 사진을 모아 `tools/compare_detectors.py` 로 확인하고 `OPENVOCAB_PROMPTS`·기준값을 조정하세요.
- **포장 식품 OCR 은 합성 사진(냉장고 영상 위에 그린 '비비고 왕교자')에서만 이름까지 확인했습니다.** 실제 포장 사진의 OCR 인식률은 확인하지 못했습니다. 그린 포장 4개 중 3개는 YOLOE 가 상자로 잡지 못했습니다 (평평한 그림이라 물건으로 보지 않은 것으로 추정).
- OCR 이름은 사진마다 조금씩 다르게 읽힐 수 있습니다 (실제 시험: 같은 카스테라가 '카스테라 한입' / '한입 카스테라' / '가스데라' / '큰일 스데라'). 낱말 순서 무시·비슷한 이름 합치기(`OCR_NAME_MERGE_RATIO`)로 앞의 두세 개는 한 품목이 되지만 많이 틀리게 읽은 이름은 따로 셀 수 있습니다. 고정 카메라는 같은 자리 보정(4-2)과 30초 재사용으로 줄였지만, 문제가 되면 `PACKAGE_LABEL_MODE="generic"` 으로 바꾸세요. OCR 이름은 `public.ingredients` 에 같은 이름이 있을 때만 재고 DB 에 기록되고, 없으면 '재료 목록에 없음'으로 로그만 남습니다.
- 포장이 많은 화면에서 다른 흰 포장을 `두부`로 세는 경우가 있어(실제 시험 104회) `tofu package` 검색어를 뺐습니다. 두부 포장은 `tofu` 검색어나 포장의 '두부' 글자(OCR)로 찾습니다.
- 새 방식은 사진 1장에 약 1~2초로 예전보다 느립니다. 속도가 중요하면 `CLIP_VERIFY_MODEL="ViT-B/32"` 로 바꾸세요.

- 가려진 물건은 잡지 못합니다 (시연 영상의 4번째 오렌지). 진열 방식·카메라 각도로 해결해야 합니다.
- 범용 검색어(`object`) 방식은 시연 영상에서 Unknown 을 만들지 못했습니다. 실제로 동작한 것은 '쪼개진 물체 묶기 + 사용자 이름표'입니다.
- 사용자 이름표의 생김새 비교(CLIP)는 냉장고 배경이 비슷하면 다른 물체끼리도 유사도가 높게 나옵니다. 그래서 같은 자리일 때 주로 동작하고, 다른 칸으로 옮기면 다시 물어볼 수 있습니다. → 4-6 재인식(gallery)으로 보완. 단 **실제 용기를 돌려 찍은 사진으로는 아직 정확도를 재지 않았습니다.**
- 칸(LOC) 경계는 화면을 같은 비율로 나눈 근사값입니다. 실제 부스 카메라 각도에서 `FRIDGE_FLOOR_SPLITS` 를 맞춰야 합니다.
  (12/10 시연 냉장고: 경계 0.5 가 학습한 가운데 선반 블록 0.47~0.545 안에 있어 그대로 씀)
- **칸당 1개 (`ONE_ITEM_PER_CELL = True`, 2026-12-10 시연 방식)**: L·R × 1·2층 4칸에 식재료를 하나씩 두므로 한 칸에 물체는 최대 1개로 봅니다.
  한 칸에 상자가 여럿이면 사용자 이름표 > 포장 글씨 > 모델 라벨 > Unknown → 점수 → 크기 순으로 하나만 남기고,
  같은 품목으로 나뉜 상자(한 팩이 위아래 2개로 잡힘)는 합친 영역을 씁니다. 탐지 직후와 재인식(트랙) 정리 뒤 두 번 적용합니다.
  한 칸에 두 개 이상 두는 시험을 할 때는 False 로 바꾸세요.
  칸 밖으로 크게 넘치는 상자(상자 넓이의 `CELL_FIT_MIN`=0.6 미만이 자기 칸 안)는 같은 칸에 칸 안에 맞는 상자가 있으면 집니다.
- **선반·묶음 영역 상자 (`SCENE_BOX_*`, 2026-12-10)**: YOLOE 가 위 칸 전체·선반 전체를 'box' 같은 약한 상자로 잡는 경우가 있습니다.
  ① 사진의 30% 이상을 덮고 점수 0.5 미만이거나 ② 자기보다 0.2 이상 점수가 높은 상자를 2개 이상 감싸면 '영역'으로 보고
  물체·글씨 주인·포장 영역 어디에도 쓰지 않습니다 (분석 로그 결정: "선반·묶음 영역 (물체 아님)").
  실측(capture-20261210-144326-683): 'box' 0.26 이 위 칸 전체를 잡아 연세두유 글씨를 가져가 상자가 화면 절반이 되고,
  옆의 치이카와 통은 '포장 안 그림'으로 지워졌습니다.
- **OCR 재사용 상자의 글씨 (2026-12-10)**: 최근 OCR 결과를 다시 쓰는 상자(cached)가 글씨의 주인이면 새 OCR 글씨를 그대로 버립니다.
  예전에는 cached 상자를 빼고 주인을 골라, 그 글씨가 바깥의 큰 상자로 넘어갔습니다 (before 분석 뒤 after 분석에서만 생기던 오류).
- 재고 DB 연동의 쓰기(이벤트 저장·확인·거절·특이사항)는 가짜 연결로 시험했고, 실제 LG_KINI 에서는 읽기 전용 점검(`tools/check_supabase.py`)과 SQL 실행 계획(EXPLAIN)으로만 확인했습니다 (2026-12-03). **실제 촬영 1회로 이벤트 저장·확인을 한 번 확인해야 합니다.** [확인 필요]
- 인식 결과에는 소비기한이 없어 `expire_date` 가 비어 있습니다 (DB 설계 설명 9장).
- OpenAI 엔진은 요청 형식까지만 검증했습니다 (크레딧 없음).
- iPad 확인 화면·옆 모니터 연동(Socket.IO)은 아직 없습니다. 지금은 `y`/`n` 키가 iPad 확인 버튼 역할을 합니다.

**DEC-REF-001 · 사람이 결정해야 할 것:** 새 제품 정책 결정은 없다. 모델·기기별 실제 성능과 운영 연결 상태는 원문 조건 및 현재 실행 검수로 확인한다.

## API-FRIDGE-PHOTO-01 · 앱 최근 사진 조회 (2026-12-10)

- 상위: REQ-11, UC-02, TBL-LGK-FRIDGE-PHOTO-01. 작성: Codex, 사용자 요청에 따른 앱 연결.
- `GET /api/fridges/latest-photos`: 기존 Bearer 인증으로 현재 가구의 `fridges.latest_photo`만 읽는다. 가구·냉장고·버킷·경로를 요청 인자로 받지 않는다. 타 가구 접근은 기존 인증·가구 격리 규칙으로 거절한다.
- 응답: `{"photos":[{"fridge_id":"<F+6자리 또는 기존 UUID>","captured_at":"<시간대 포함 ISO 시각>","url":"<서명 URL>","expires_in":120}]}`. 촬영 기록이 없으면 `{"photos":[]}`. `Cache-Control: no-store`, `Pragma: no-cache`를 적용한다.
- 앱 서버는 비공개 `fridge-photos` 버킷과 `<해당 냉장고 ID>/<capture_id>.jpg` 형식을 검증한 후 Storage에 120초 서명을 요청한다. F ID라고 다른 UUID 경로를 임의 허용하지 않는다. 이전 객체는 별도 검증된 복사·연결 전환이 필요하다. 서버의 `SUPABASE_URL`·`SUPABASE_SECRET_KEY`를 사용하며 키는 응답·프론트 설정에 넣지 않는다. 사용자 정의 다른 버킷은 이 앱 조회에서 지원하지 않는다.
- 설정·컬럼·Storage 장애는 `503`, `code=fridge_photo_unavailable`과 재시도 안내를 반환한다. Storage 연결/읽기 timeout은 각각 3/5초이며 자동 재시도·리다이렉트는 하지 않는다. 원문 장애·키·경로를 오류 메시지에 노출하지 않는다.
- **SCR-FRIDGE-PHOTO-01** — 상위 API-FRIDGE-PHOTO-01. LG_KINI 식재료 화면의 ‘냉장고 보기’에서 각 냉장고 사진과 한국 시간 촬영 시각을 표시한다. 사진 없음·조회 실패·이미지 만료/삭제는 안내하며 새로고침으로 새 URL을 받는다. 창 닫힘·세션 변경 뒤 도착한 응답은 표시하지 않는다. 재고 변경·사진 저장·삭제 API는 추가하지 않는다.
- 환경은 [66번](../03_실행가이드/66_environment.md), 검증 범위는 [69번](../03_실행가이드/69_시연_및_검수.md)을 따른다. 사람 결정: 추가 없음. 운영 적용 여부는 별도 배포 기록으로 확인한다.


## API-VISION-ID-1214 · 재고·냉장고 저장 ID 단축 경계

상위 TBL-ID-SHORT-1214·ENV-VISION-ID-1214. 다음 FR/II/IE 내용은 미적용 제안의 역사 기록이다. 2026-12-14 운영 읽기 확인에서 실제 값은 F/I/E이며 이 제안을 현재 운영에 재적용하지 않는다. 제안은 fridges.id=FR…, inventory_items.id=II…, inventory_events.id=IE…의 실제 PK 및 냉장고 FK를 짧은 text 값으로 발급하는 것이다. 수량·단위·FIFO·입출고/취소 정책·원장 건수·사진·계정 소유권은 바꾸지 않는다. current_stock은 계속 원본 inventory_items의 집계 뷰다.

각 원본에 변경 불가 wire_id UUID를 보존해 기존 API/원장 items JSON/상관관계 키/조리 확인 snapshot을 연결한다. inventory_items_wire·inventory_events_wire는 새 원본 테이블이 아닌 동일 행의 호환 뷰이며 security_invoker·기존 계정 RLS/권한 범위를 유지한다. 앱/직접 Vision 연결은 명시 short_v1일 때 실행 SQL의 고정 qualified 테이블 식별자만 이 경계로 보낸다. 문자열·주석·JSON 값·요청 매개변수는 치환하지 않는다. 기존 이벤트 request_key/payload_hash와 capture UUID는 그대로 검증한다.

FR canonical 값과 기존 wire UUID는 함께 검증한다. 사진 Storage의 기존 UUID 경로/latest_photo와 디스크 queue 식별 및 hash는 wire UUID를 사용해 기존 데이터 이동이나 재전송 중복을 피한다. 새 FR 설정에서 wire alias가 없거나 소유 행과 다르면 명시 실패한다. 기존 note 수정 권한을 이번 ID 전환의 편의로 확대하지 않는다. 구형 preview 계약을 새로운 운영 표와 섞는 경로는 차단하고 기존 preview 기능을 재설계하지 않는다. 준비·실행·성공/실패 확인의 실제 운영 결과는 109번·69번·deploy 기준 문서로 구분한다.

**API-VISION-F-1214** — 상위 API-FRIDGE-PHOTO-01·ENV-FRIDGE-F-1214. 실제 F/I/E 계약에는 위 wire 뷰가 없다. F+6자리 냉장고 검증은 별도 경계에 한정하며 nonce·lot·event·조리 ID의 UUID 검증을 함께 넓히지 않는다. 직접 Vision SQL은 문자열 매개변수로 기존 UUID/현재 text 타입을 추론하고, F 연결은 transaction-local 가구 scope를 설정한다. F 사진 경로는 canonical F를 사용한다. 보류된 재요청의 기존 namespace를 명시적으로 유지하는 경우에도 사진 위치와 분리하고, 이전 대기열의 삭제·새 UUID 발급·무음 hash 교체는 하지 않는다. 실제 PC 설정과 기존 대응 근거는 운영자가 확인해야 하며 이 코드만으로 PC 업데이트 완료를 주장하지 않는다.


## API-VISION-NONCE-COMPAT-1214 · 원장 요청키 타입 호환 준비

상위 TBL-VISION-HANDOFF-001·ENV-VISION-NONCE-COMPAT-1214. 작성 Codex(전다정 작업 지원), 2026-12-14. Vision 직접 DB writer의 prior-event 조회만 UUID 열과 N23 text 열을 모두 읽도록 준비한다. 기존 소유 확인 SELECT에 데이터 0건 하위 조회의 pg_typeof를 넣어 추가 왕복 없이 타입을 얻는다. 이 조회의 원장 관계 AccessShare 잠금은 같은 트랜잭션 끝까지 유지되어 타입 관측 직후 열 DDL이 끼어드는 것을 차단한다. request_key = %s의 bare indexed 비교를 유지하며 열 자체 cast나 OR fallback을 쓰지 않는다. 타입 누락·지원하지 않는 타입은 쓰기 전 fail-closed한다.

`db/request_nonce.py`는 앱/모델 의존성 없는 UUID→N23 순수 인코딩이다. 기존 UUIDv5 생성·EVENT_NAMESPACE·KEY_VERSION·payload_hash·capture_id·RPC p_request_key UUID·오프라인 queue 원문·F/I/E ID·재고량/원장 의미를 바꾸지 않는다. 반환 request_key 역시 기존 UUID 문자열이다. 선택적 short_inventory wire-view 모드에서도 WHERE false의 테이블 식별자가 같은 라우터를 통과하므로 실제 읽는 열의 타입을 관측한다. 신규 테이블·DDL·권한·환경 플래그는 없다.

검수: 소유한 disposable PostgreSQL17의 UUID/text/미지원 타입 세 계약에서 실제 Vision Repository와 UUID RPC fixture를 실행해 재전송의 동일 이벤트/lot 1회, 출고 중복 차감 없음, 같은 촬영의 변경 내용 충돌, 타 가구 냉장고/RLS 거절, bare 비교의 index 경로, 타입 조회 중 DDL 잠금 대기를 확인한다. 이는 실운영 전체 RPC/정책 원문 검증이나 민준님 PC 실기 증거를 대신하지 않는다. 실제 전환 순서는 [66번](../03_실행가이드/66_environment.md#env-vision-nonce-compat-1214--pc-코드-우선-전환-준비)을 따른다. 사람이 결정해야 할 것: [먼저 결정] 검토 후 정확한 main commit/PC 반영 여부를 확인하고 DB 전환을 별도로 승인한다.


## API-VISION-CAPTURE-COMPAT-1214 · 촬영 메타데이터 읽기 호환 준비

상위 API-VISION-NONCE-COMPAT-1214·TBL-VISION-HANDOFF-001. 작성 Codex(전다정 작업 지원), 2026-12-14 준비. typed capture_id의 UUID/N23만 동일 128비트로 해석한다. `get_events`는 동일 촬영의 두 JSONB containment 조건을 OR로 묶어 한 조회로 읽고, 각 항목의 최상위 capture_id를 wire UUID로 비교한다. items 열의 text cast/전체 원문 검색/재귀 raw·provenance 치환을 하지 않는다. 원장 행은 OR 조건으로 한 번 반환되어 같은 행을 중복 합산하지 않는다. 실제 GIN 실행 계획은 후속 PG 검증 대상으로 구분한다.

사진은 기존 FOR UPDATE 조회에 request_key 열 타입 관측을 함께 넣고 UUID 저장 계약에서는 UUID, text/N23 계약에서는 typed capture_id만 N23로 저장한다. 이전 사진의 반환 capture_id는 wire UUID로 복원한다. bucket/path/captured_at와 Storage 객체명은 변경하지 않는다. capture-날짜 자연키와 :baseline 접미사는 UUID/N23으로 추정하거나 잘라내지 않고 원문을 유지한다. 재전송 UUIDv5/hash/오프라인 queue와 RPC 입력은 바꾸지 않으며, RPC가 저장하는 항목의 typed 메타데이터 정규화는 별도 DB 전환의 책임이다. 사진과 원장 메타데이터 전환은 같은 검토된 request_key 타입 전환 계약을 전제로 한다.

검수: 가짜 DB/Storage 회귀102개 통과·기존 모듈 import 제한1개 건너뜀. UUID/N23 혼합 원장 조회·동일 촬영 한 번 반환·사진 경로/원문 입력/자연키 보존·raw/provenance 불변을 포함한다. 확장 disposable PG17 검사는 Docker 엔진이 컨테이너 생성 단계에서 오류를 반환해 3개 setup ERROR이며 새 capture 호환의 실제 PG 성공으로 표시하지 않는다. 기존 요청키 호환 PG17 성공 근거는 별도로 보존한다. 엔진 재시작·다른 컨테이너 중단·운영 DB/PC 변경은 하지 않았다. 사람이 결정해야 할 것: [먼저 결정] 확장 PG 증거와 최종 main PC 반영 여부를 확인한 뒤 DB typed capture 전환을 통합 담당이 결정한다. 환경 문서66번의 PC 코드 우선 순서는 유지한다.


**KPI-VISION-CAPTURE-COMPAT-1214 · 후속 실제 PG 검사:** 상위 API-VISION-CAPTURE-COMPAT-1214. 사용자 승인 Docker 복구 후 소유 label·메모리512MiB/CPU0.5·tmpfs256MiB·loopback 전용 PostgreSQL17에서 확장3개 검사가 6.01초에 통과했고 해당 컨테이너는 fixture 종료 시 제거했다. 앞선 엔진 setup ERROR는 실행 이력으로 보존하며 운영 실패로 해석하지 않는다. UUID/text 양쪽의 실제 Repository 사진 쓰기·이전 값 복원·원장 조회·재전송·RPC UUID wire·자연키 보존과 잠금/index 계약을 검수했다. 실제 커서는 `_run`이 psycopg `dict_row`로 만들며, 사진 잠금 조회가 tuple fallback 없이 이 계약을 쓰는 별도 단위 검사도 통과했다. full 운영 RPC/CHECK와 물리 PC는 여전히 별도 확인 대상이다. 통합 담당의 2026-12-14 06:48:49Z 읽기 조사에서 현재 원장/사진의 UUID capture 값은0이므로 이번 capture 호환의 현재 데이터 변환은0이며 미래 typed UUID 입력을 위한 호환 준비다. 자연 capture 값과 사진 경로는 그대로 유지한다.


**API-VISION-CAPTURE-STRICT-1214** — 상위 API-VISION-CAPTURE-COMPAT-1214. 촬영값의 typed UUID 판정은 서버와 같은 하이픈 포함36자리 정규식으로 한정한다. Python UUID 생성자가 받아들이는32hex·urn·중괄호 문자열은 자연키로 보존하며 capture_forms/stored_capture도 같은 판정을 쓴다. 정규 N23의 패딩/128비트 확인과 UUID 객체 지원은 유지한다.
