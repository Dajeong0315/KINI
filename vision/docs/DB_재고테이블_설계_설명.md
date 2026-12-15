# 고내 식재료 재고 DB 설계 (LG_KINI · kini_private 스키마)

> **2026-12-08 대체됨 — 기록용.** LG_KINI 재고가 `kini_private.inventory_items`·`inventory_events` 원장으로 합쳐져 이 문서의 `stock_event`·`fridge_stock` 은 삭제됐습니다. 지금 구조와 Vision 연동 방식은 [90번 6장](../../../docs/02_기술문서/90_Vision_모듈_참조.md) 을 보세요.

> 대상: DB·ERD 담당 팀원, 화면(iPad·모니터) 개발자, 노트북 프로그램 담당
> 기준 SQL: `supabase/lg_kini_fridge_vision.sql` — **LG_KINI 에 이미 적용돼 있음.** 코드는 DB 를 바꾸지 않고 이 구조에 맞춰 씁니다.
> 연동 코드: [`db/`](../db)(psycopg 3 로 Postgres 직접 연결) + [`supabase_sync.py`](../supabase_sync.py)(main.py 창구)
> 예전 설계(`public.food_item`·`capture`·`stock_event`·`fridge_stock`·`current_stock`·`reset_demo()`, [`supabase/schema.sql`](../supabase/schema.sql))는 **LG_KINI 에 없으며 쓰지 않습니다.** schema.sql 은 기록용이니 LG_KINI 에 실행하지 마세요.

---

## 1. 한눈에 보기

이 DB가 하는 일은 두 가지입니다.

1. **가구(account)별 냉장고 안에 지금 무엇이 몇 개, 어느 칸에 있는지** 기록합니다.
2. **AI가 인식한 변화가 맞는지 확인한 뒤에만** 재고를 바꿉니다.

```text
AI 인식 결과 ─▶ kini_private.stock_event (변경 후보, status = pending, capture_id 는 여기에만)
                 │
       확인 ─────────▶ kini_private.confirm_stock_event(event_id) ─▶ kini_private.fridge_stock (재고) 반영
       거절 ─────────▶ kini_private.reject_stock_event(event_id)  ─▶ 재고 그대로
                 │
화면(iPad·모니터) ◀── kini_private.current_stock (현재 재고 뷰: 냉장고·재료·칸별 1행)
```

촬영 사진과 결과 JSON(`captures/<capture_id>/result.json`)은 **노트북 로컬에만** 둡니다 (DB 에 촬영 기록 테이블 없음).

| 이름 | 종류 | 한 줄 설명 |
|---|---|---|
| `public.ingredients` | 테이블 (공용 재료 목록, 읽기만) | 재료 ID(`ingredient:milk`)·이름·분류. `details->>'대표코드'` 는 인식 코드의 item_id |
| `kini_private.fridges` | 테이블 (읽기만) | 가구(`account_id`)별 냉장고 |
| `kini_private.stock_event` | 테이블 | "우유 +1", "브로콜리 −1" 같은 변경 후보. 확인 전에는 여기에만 있음 |
| `kini_private.fridge_stock` | 테이블 | 실제 재고. **재료 1개 = 1행**, `date_out` 이 비어 있으면 냉장고 안 |
| `kini_private.current_stock` | 뷰 | 냉장고·재료·칸별 개수, 가장 빠른 소비기한, 특이사항. 화면은 이것만 읽으면 됨 |
| `kini_private.confirm_stock_event()` | 함수 | 변경 후보를 확인하고 재고에 반영 |
| `kini_private.reject_stock_event()` | 함수 | 변경 후보를 거절 |

DB 초기화 함수(예전 `reset_demo()`)는 없습니다. 재고를 맞추려면 `source='manual'` 이벤트로 기준 재고를 넣습니다 (8장).

---

## 2. ERD

```mermaid
erDiagram
    fridges ||--o{ stock_event  : "(account_id, fridge_id)"
    fridges ||--o{ fridge_stock : "(account_id, fridge_id)"
    ingredients ||--o{ stock_event  : "ingredient_id"
    ingredients ||--o{ fridge_stock : "ingredient_id"

    fridges {
        uuid id PK
        uuid account_id FK
        text name
    }
    ingredients {
        text id PK "ingredient:milk"
        text name "우유"
        text category
        jsonb details "대표코드, 기본단위 …"
    }
    stock_event {
        bigint event_id PK
        uuid account_id FK
        uuid fridge_id FK
        text capture_id "촬영 ID (수동이면 NULL)"
        text ingredient_id FK
        smallint delta_qty "+2 / -1 (0 불가)"
        text loc_x "L / R"
        smallint loc_y "1 / 2"
        date expire_date "추가(+)일 때만"
        text source "vision / manual"
        text status "pending / confirmed / rejected"
        timestamptz created_at
        timestamptz decided_at
    }
    fridge_stock {
        bigint stock_id PK
        uuid account_id FK
        uuid fridge_id FK
        text ingredient_id FK
        text loc_x
        smallint loc_y
        timestamptz date_in
        timestamptz date_out "NULL = 냉장고 안"
        date expire_date
        text out_reason "consumed / discarded"
        text user_note "특이사항 1~500자"
    }
```

---

## 3. 테이블·뷰 설명

### 3-1. `kini_private.stock_event` — 재고 변경 후보

| 컬럼 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `event_id` | bigint | PK | 자동 증가 |
| `account_id`, `fridge_id` | uuid | ✔ | 어느 가구의 어느 냉장고인지. `kini_private.fridges(account_id, id)` 외래키 |
| `capture_id` | text |  | 어떤 촬영에서 나왔는지 (사진 폴더명과 같음). 수동 입력이면 비움 |
| `ingredient_id` | text | ✔ | `public.ingredients.id` 외래키 (예: `ingredient:milk`) |
| `delta_qty` | smallint | ✔ | 변화량. 0 불가 |
| `loc_x`, `loc_y` | text, smallint |  | 칸. **둘 다 비우거나 둘 다 채움.** `L`/`R`, `1`/`2` 만 허용 |
| `expire_date` | date |  | 소비기한. **추가(+) 이벤트에만** |
| `source` | text | ✔ | `vision`(AI) / `manual`(사람·시작 재고 맞추기) |
| `status` | text | ✔ | `pending` → `confirmed` 또는 `rejected` |
| `created_at`, `decided_at` | timestamptz |  | 만든 시각, 확인·거절 시각 |

연동 코드는 같은 재료라도 **칸이 다르면 칸마다 1행**으로 나눠 저장합니다 (예: 오렌지 +2 `R,1` / 오렌지 +1 `R,2`).

### 3-2. `kini_private.fridge_stock` — 냉장고 재고

**재료 1개가 1행**입니다. 꺼내도 행을 지우지 않고 `date_out`·`out_reason` 만 채웁니다.
행을 만들고 꺼내는 것은 **확인 함수만** 합니다. 노트북 프로그램이 직접 바꾸는 것은 `user_note`(특이사항) 뿐입니다.

| 컬럼 | 설명 |
|---|---|
| `stock_id` | 재료 1개의 번호 (특이사항 수정에 씀) |
| `loc_x`, `loc_y` | 놓인 칸 |
| `date_in` / `date_out` | 넣은 시각 / 꺼낸 시각 (비어 있으면 냉장고 안) |
| `expire_date` | 소비기한 (이벤트에 있으면 그 값) |
| `out_reason` | `consumed`(먹음) / `discarded`(폐기). 꺼낼 때 소비기한이 지났으면 `discarded` (한국 날짜 기준) |
| `user_note` | 특이사항. 비우거나 1~500자 (공백만은 불가) |

### 3-3. `kini_private.current_stock` — 현재 재고 (뷰)

**냉장고·재료·칸별 1행.** 재고가 0개인 재료는 나오지 않습니다.

| 컬럼 | 설명 |
|---|---|
| `account_id`, `fridge_id`, `fridge_name` | 냉장고 |
| `ingredient_id`, `ingredient_name`, `ingredient_category`, `unit` | 재료 (`unit` = `ingredients.details->>'기본단위'`) |
| `loc_x`, `loc_y`, `slot` | 칸. `slot` 은 `L1`·`R1`·`L2`·`R2`, 위치를 모르면 `미지정` |
| `qty` | 그 칸의 개수 |
| `nearest_expire` | 가장 빠른 소비기한 |
| `first_in` | 가장 먼저 넣은 시각 |
| `user_notes` | 특이사항 모음 (`/` 로 이어 붙임) |

---

## 4. 꼭 알아야 할 규칙

### 4-1. 위치 좌표 (2×2, 4칸 — 가운데 칸 없음)

정면에서 냉장고를 본 모습입니다.

```text
            L (왼쪽)   R (오른쪽)
2 (위 칸)     L2          R2
1 (아래 칸)   L1          R1
```

- `loc_x`: `L`, `R` / `loc_y`: 층 번호 `1`(아래 칸 = 1층), `2`(위 칸 = 2층) — 2026-12-10 변경 (예전: 1 = 위 칸). 예전의 `C`(가운데)는 **없습니다** (DB 가 거부).
- 인식 코드는 사진 속 상자 중심이 **화면 가로 2등분** 중 어디인지(`config.FRIDGE_X_LABELS = ["L", "R"]`), 세로 경계(`config.FRIDGE_FLOOR_SPLITS`, 기본 화면 절반) 위·아래인지로 칸을 정합니다. **부스 카메라를 설치한 뒤 경계를 맞춰야 합니다.**
- 위치를 모르면(또는 예전 결과에 `C` 가 들어 있으면) 위치 없이(`loc_x`·`loc_y` 둘 다 NULL) 저장하고, `C` 는 경고 로그를 남깁니다.

### 4-2. 꺼낼 때: 같은 칸 먼저, 그다음 먼저 들어온 것부터

`confirm_stock_event()` 는 제거 이벤트의 칸과 **같은 칸의 재료를 먼저**, 그 안에서는 **먼저 들어온 것부터** 꺼냅니다.

### 4-3. 확인한 것만 재고에 반영

AI 결과는 `stock_event` 에 `pending` 으로만 저장됩니다. 확인해야 `fridge_stock` 이 바뀝니다. 거절하면 재고는 그대로입니다.

### 4-4. 재고보다 많이 빼면 전체 취소

냉장고에 닭고기가 1개인데 "닭고기 −3"을 확인하면 함수가 `stock mismatch ...` 오류를 내고 **아무것도 바뀌지 않습니다.** 이벤트는 `pending` 으로 남고, 프로그램은 '확인 필요'로 알립니다.

### 4-5. 같은 이벤트를 두 번 처리하지 않음

이미 확인·거절된 이벤트를 다시 처리하면 `event % is already %` / `event % is not pending` 오류가 나서, 버튼을 두 번 눌러도 재고가 두 번 바뀌지 않습니다. 프로그램은 이 오류를 '이미 처리됨'으로 봅니다.

---

## 5. 함수

| 함수 | 입력 | 하는 일 | 반환 | 오류 메시지 |
|---|---|---|---|---|
| `kini_private.confirm_stock_event(p_event_id bigint)` | 이벤트 ID | 추가면 개수만큼 재고 행 생성, 제거면 같은 칸·오래된 것부터 `date_out`. 이벤트를 `confirmed` 로 | 반영된 개수 (int) | `stock mismatch ...`, `event % is already %`, `event % not found` |
| `kini_private.reject_stock_event(p_event_id bigint)` | 이벤트 ID | 이벤트를 `rejected` 로 (재고 변화 없음) | 없음 (void) | `event % is not pending` |

---

## 6. 보안·접속

- 노트북 프로그램은 Supabase **Session pooler (IPv4)** 로 Postgres 에 **직접** 연결합니다 (supabase-py Data API 는 DB 연동에 쓰지 않음). 접속 계정이 `postgres`(전체 권한)이므로 코드는 다음 **4가지 쓰기만** 합니다. SQL 은 모두 모듈 맨 위의 고정 문자열 + 파라미터 바인딩(`%s`)이고, 허용 목록에 없는 SQL 은 DB 에 보내기 전에 거부합니다 (`db/repository.py` 의 `_GuardedCursor`).
  1. `insert into kini_private.stock_event ...`
  2. `update kini_private.fridge_stock set user_note = %s where stock_id = %s and fridge_id = %s and date_out is null`
  3. `select kini_private.confirm_stock_event(%s)`
  4. `select kini_private.reject_stock_event(%s)`
- 조회·재료 매핑·점검 도구는 **읽기 전용 연결**(`conn.read_only = True` + 서버 설정 `default_transaction_read_only=on`)을 씁니다.
- `public.ingredients`, `kini_private.accounts` 등 다른 테이블에는 쓰지 않습니다. `kini_private.fridges` 는 `latest_photo` 한 컬럼만 바꿉니다(원격 보기 사진 위치). 프로그램은 DDL·GRANT·역할 생성을 하지 않습니다.
- **`DB_PASSWORD` 는 노트북의 `.env` 에만** 두세요. `.env` 는 공유·커밋·업로드하지 않습니다 (`.gitignore` 에 들어 있음). 로그·오류 메시지에는 host:port 만 나오고 패스워드·연결 문자열·사용자 이름은 지워서 남깁니다.

---

## 7. 설정 순서 (노트북)

1. `pip install -r requirements.txt` (`psycopg[binary]` 포함)
2. 저장소 **루트** `.env` 에 넣습니다 (예시: 루트 `.env.example` 의 Vision 절). 먼저 `VISION_ALLOW_LEGACY_SUPABASE_WRITE=1` 이 필요하고, `KINI_API_URL`·`KINI_A_API_URL` 이 있으면 켜지지 않습니다. 접속 값은 Supabase 대시보드 → **Connect → Session pooler** 에서 확인합니다.
   ```text
   DB_HOST=<Session pooler host>
   DB_PORT=5432
   DB_NAME=postgres
   DB_USER=<postgres.프로젝트ref>
   DB_PASSWORD=<사람이 직접 입력 — 특수문자 그대로. # 이 있으면 "따옴표"로 감싸기>
   SUPABASE_ACCOUNT_ID=<가구 uuid>
   SUPABASE_FRIDGE_ID=<냉장고 uuid>
   SUPABASE_CONFIRM_MODE=local
   ```
   가구·냉장고 uuid 는 `kini_private.fridges` 에서 확인합니다(점검 도구가 존재 여부를 알려 줌). 스위치가 꺼져 있거나, 하나라도 비었거나 uuid 형식이 아니면 프로그램은 **DB 연동을 끄고 로그만 남긴 채** 계속 동작합니다.
3. `python tools/check_supabase.py` → 읽기 전용 점검 표 (접속, 테이블·뷰 조회, 함수 존재, 가구·냉장고 ID, 재료 매핑 성공·실패 목록). DB 를 바꾸지 않습니다.

---

## 8. 노트북 프로그램 연동 — `db/` + `supabase_sync.py`

| 프로그램 시점 | DB 작업 |
|---|---|
| 인식 결과가 나옴 | `stock_event` (pending) 재료·칸별 1행 (`account_id`·`fridge_id`·`capture_id` 포함). 같은 냉장고·같은 `capture_id` 의 이벤트가 이미 있으면 새로 만들지 않음 (조회와 INSERT 를 한 트랜잭션에서) |
| 재고에 반영 (확인 필요 없음 → 자동, 또는 창에서 `y`) | 그 촬영의 pending 이벤트마다 `confirm_stock_event()` |
| 거절 (창에서 `n`) | `reject_stock_event()` |
| 영상 파일로 시험할 때 첫 촬영 | DB 재고(`current_stock`)를 카메라가 본 before 개수에 맞춤. 차이만큼 `source='manual'` 이벤트(`capture_id = <촬영 ID>:baseline`)를 만들고 바로 확인 |
| 특이사항 | `Repository.set_user_note(stock_id, note)` — 빈 문자열은 지움(NULL), 500자 초과는 거부 |
| `python main.py --reset-demo` | DB 는 바꾸지 않음 ("DB 초기화 함수 없음" 로그) + 재인식 트랙만 비움 |

**재료 ID 매핑 (`db/ingredient_map.py`)** — 인식 코드의 item_id(`milk`, `pkg_*`, `user_*`)를 `public.ingredients.id` 로 바꿉니다.
1. `ingredients.details->>'대표코드' = item_id`
2. `ingredients.name = config.ITEMS[item_id]["name"]` (없으면 결과에 들어 있던 표시 이름)
3. 못 찾거나 2개 이상 일치하면 **매핑 실패 → DB 에 쓰지 않음.** 로그와 화면 알림에 '재료 목록에 없음'으로 표시합니다. `ingredients` 에 자동 등록하지 않습니다 (예전 `food_item` 자동 등록은 없앰).
4. 예외 (2026-12-10): **사용자가 Unknown 상자에 직접 입력한 이름**(`user_*`)은 3에서 못 찾아도 `inventory_items` 에 `ingredient_id` = NULL,
   `name` = 입력한 이름인 lot 으로 저장합니다 (`config.SUPABASE_SAVE_USER_NAMED_ITEMS`). 출고는 같은 이름·`ingredient_id` 없는 lot 에서만 뺍니다.
   `ingredients` 에는 쓰지 않습니다. OCR 포장 이름(`pkg_*`)은 대상이 아닙니다. 이 lot 은 앱의 추천·영양 계산(재료 ID 로 연결)에는 쓰이지 않을 수 있습니다.

`unknown`·`unknown_package`·`packaged_food` 는 어떤 경우에도 저장하지 않습니다. 매핑 결과는 실행 중 메모리에 캐시합니다.

**연결이 안 될 때** — 전송은 별도 스레드에서 순서대로 하므로 화면은 멈추지 않습니다.
- 연결 오류·시간 초과(접속 5초, SQL 1개 5초): 작업을 `state/db_outbox.jsonl` 에 두고 다음 촬영 때 먼저 다시 보냅니다 (`python tools/flush_outbox.py` 로 바로 보낼 수도 있음). 끊긴 연결은 다음 작업 때 새로 연결합니다.
- 인증 실패·권한·스키마 없음·설정 오류: 작업을 버리지 않고 대기열에 둡니다 (고친 뒤 `flush_outbox.py`).
- 재고 부족(stock mismatch): 다시 보내도 같으므로 보관하지 않고 '확인 필요'로 알립니다.
- 예전 형식의 대기 작업(`food_id`·capture 테이블 시절)이나 다른 냉장고의 작업은 보내지 않고 `state/db_outbox_legacy.jsonl` 로 옮깁니다.

사진은 기본으로 올리지 않습니다 (`UPLOAD_PHOTOS=false`). 켜면 Supabase Storage 에 올리지만(supabase-py, `SUPABASE_URL`·`SUPABASE_SECRET_KEY` 필요) **사진 경로는 DB 에 쓰지 않습니다.**

**원격 보기용 최근 내부 사진 (2026-12-10)** — 위와 별개 기능입니다 (`FRIDGE_PHOTO_ENABLED`, 기본 켬, Storage 키 필요).
문이 닫혀 분석할 때마다 원본 사진 1장을 비공개 버킷 `fridge-photos` 에 올리고 `kini_private.fridges.latest_photo`(jsonb) 에 위치를 적습니다.

| 컬럼 | 형식 | 뜻 |
|---|---|---|
| `latest_photo` | jsonb, NULL 허용 | `{"bucket": "fridge-photos", "path": "<냉장고 id>/<촬영 id>.jpg", "capture_id": "...", "captured_at": "2026-12-10T07:30:00+00:00"}`. NULL = 아직 사진 없음. CHECK: 객체이고 네 키가 모두 있음 |

- 쓰기: `update kini_private.fridges set latest_photo = %s::jsonb where account_id = %s and id = %s` (이 가구·이 냉장고 행만, 행 잠금 후 더 최근 촬영일 때만)
- 냉장고마다 사진은 1장만 남깁니다 (새 사진을 적은 뒤 이전 사진 파일을 지움)
- 추가·원복 SQL: `deploy/lg-kini-greenfield/20261210072407_kini_fridge_latest_photo.sql` · `..._rollback.sql`

---

## 9. [결정 필요] 팀에서 정할 것

1. **재료 목록에 없는 인식 품목:** 매핑 점검(`tools/check_supabase.py`)에서 실패로 나온 품목은 DB 에 기록되지 않습니다. `public.ingredients` 에 대표코드를 추가할지(DB 담당), 인식 품목 이름을 바꿀지 정해 주세요.
2. **소비기한:** 인식 결과에는 소비기한이 없어 `expire_date` 가 비어 있습니다 (결과에 `expire_date` 가 있으면 추가 이벤트에 넣음). 기본 보관 일수로 채울지 정해 주세요.
3. **층 번호:** 1 = 아래 칸(1층), 2 = 위 칸(2층) — 2026-12-10 변경. 인식 코드도 같은 규칙입니다 (`config.FRIDGE_FLOOR_NUMBER_FROM_TOP = False`).
4. **확인 주체:** 지금은 노트북 프로그램이 확인합니다(`local`). iPad 에서 확인한다면 `SUPABASE_CONFIRM_MODE=ipad` 로 두고, iPad 확인 버튼이 노트북 서버 API 를 거쳐 함수를 호출하는 구조가 필요합니다.
5. **위치 이동:** 재인식에서 칸만 바뀐 경우는 전용 함수가 없어 DB 에 쓰지 않고 로그(`logs/reid.jsonl`)에만 남깁니다.
