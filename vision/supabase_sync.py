"""인식 결과를 LG_KINI 재고 원장(kini_private.inventory_items + inventory_events)에 반영 — main.py 가 쓰는 창구.

이 프로그램이 하는 일 (실제 DB 작업은 db/repository.py, 연결은 db/pg_client.py — Postgres 직접 연결)
  1) 인식 결과가 나오면      재료·칸별 변경 후보를 만들고(재료 매핑은 읽기만) 재료 목록에 없는 품목을 알림.
                             DB 에는 아무것도 쓰지 않음 (원장은 미확정 후보를 받지 않음)
  2) 재고에 반영하면(자동/y)  후보마다 kini_private.apply_inventory_event() 로 확정 이벤트(source='vision', 단위 '개')
                             입고 = 새 lot(수량 0) + stock_in, 출고 = 같은 냉장고 '개' lot 에서 stock_out.
                             잔량은 DB 트리거가 바꿈. 재고 부족·g 단위만 있음·요청 키 충돌은 쓰지 않고 '확인 필요' 알림
                             + state/vision_review.jsonl 에 남김
     거절하면(n)             DB 에 쓰지 않음
     config.SUPABASE_CONFIRM_MODE = "ipad" 이면 2)는 하지 않고 후보를 state/vision_review.jsonl 에 남김
  3) (영상 파일 시험 등) 첫 촬영 때 DB '개' 재고와 카메라 before 가 다르면 로그로만 알림 (자동으로 맞추지 않음)
  4) 원격 보기: 1)과 같은 때(문 닫힘 분석 직후, y/n 과 무관) 원본 사진을 Storage 비공개 버킷에 올리고
     kini_private.fridges.latest_photo 에 위치를 적음 (config.FRIDGE_PHOTO_*). 실패해도 재고 반영은 계속
  인식 품목은 public.ingredients 로 매핑. 재료 목록에 없는 품목은 저장하지 않고 로그 + alerts('unmapped')

DB 가 안 될 때도 시연은 멈추지 않음: 전송은 별도 스레드 1개에서 순서대로 하고, 연결 오류면
state/db_outbox.jsonl 에 쌓았다가 다음 촬영 때(또는 tools/flush_outbox.py) 먼저 다시 보냄.
모든 작업은 다시 보내도 결과가 같음 (같은 촬영·재료·칸 = 같은 요청 키 → 원장에 한 번만).
예전 구조(stock_event) 작업은 보내지 않고 state/db_outbox_legacy.jsonl 로 옮김.
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import config
from db.repository import DbError, Repository

JOB_VERSION = 3                    # 대기열 작업 형식 (3 = inventory 원장). 다른 값은 예전 형식 → legacy 파일로


def baseline_capture_id(capture_id: str | None) -> str | None:
    """시작 재고 비교 작업의 이름 (로그용)."""
    return f"{capture_id}:baseline" if capture_id else None


class Worker:
    """작업 1개 실행 (모두 멱등)."""

    def __init__(self, repo: Repository, log: Callable[[str], None], alert: Callable[[dict], None],
                 review: Callable[[list[dict]], None], confirm_here: bool = True) -> None:
        self.repo = repo
        self.log = log
        self.alert = alert
        self.review = review
        self.confirm_here = confirm_here
        self._storage = None
        self._photo_off: str | None = None      # 원격 보기 사진 갱신을 끈 이유 (한 번만 로그)

    def _storage_client(self):
        if self._storage is None:
            from db.supabase_client import make_writer
            self._storage = make_writer().storage
        return self._storage

    def _update_fridge_photo(self, cid: str) -> None:
        """원격 보기: 이 촬영의 원본 사진(after.jpg)을 Storage 비공개 버킷에 올리고 fridges.latest_photo 를 바꿈.
        경로는 촬영마다 다르게(<냉장고 id>/<촬영 id>.jpg) → 화면·CDN 이 예전 사진을 보여 주지 않음. 바꾼 뒤 이전 사진은 지움.
        더 최근 사진이 이미 있으면(대기열에서 늦게 보낸 촬영) 방금 올린 사진을 지움.
        실패해도 재고 반영은 계속함 (로그만). 키·컬럼이 없으면 이 기능만 끔."""
        if not config.FRIDGE_PHOTO_ENABLED or self._photo_off:
            return
        f = config.CAPTURE_DIR / cid / config.FRIDGE_PHOTO_FILE
        if not f.exists():
            return
        from db.supabase_client import SupabaseConfigError
        bucket = config.FRIDGE_PHOTO_BUCKET
        try:
            storage = self._storage_client().from_(bucket)
        except SupabaseConfigError as e:
            self._photo_off = str(e)
            self.log(f"DB: 냉장고 사진 원격 보기 꺼짐 — {e}")
            return
        except Exception as e:  # noqa: BLE001
            self.log(f"DB: 냉장고 사진 갱신 실패 ({cid}) — Storage 연결 {type(e).__name__}")
            return
        captured = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
        photo_fridge_id = getattr(self.repo, 'photo_fridge_id', getattr(self.repo, 'wire_fridge_id', self.repo.fridge_id))
        photo = {"bucket": bucket, "path": f"{photo_fridge_id}/{cid}.jpg", "capture_id": cid, "captured_at": captured}
        try:
            storage.upload(photo["path"], f.read_bytes(), {"content-type": "image/jpeg", "upsert": "true"})
        except Exception as e:  # noqa: BLE001
            self.log(f"DB: 냉장고 사진 업로드 실패 ({cid}) — {type(e).__name__} (재고 반영은 계속)")
            return
        try:
            changed, prev = self.repo.set_latest_photo(photo)
        except DbError as e:
            if e.kind == "missing_schema":
                self._photo_off = e.message
                self.log("DB: 냉장고 사진 원격 보기 꺼짐 — kini_private.fridges.latest_photo 컬럼 없음 "
                         "(마이그레이션 20261210072407_kini_fridge_latest_photo 적용 필요)")
            else:
                self.log(f"DB: 냉장고 사진 위치 저장 실패 ({cid}) — {e.kind} (재고 반영은 계속)")
            self._remove(storage, photo["path"])
            return
        if not changed:
            self.log(f"DB: 냉장고 사진 그대로 — 이미 더 최근 사진이 있음 ({cid})")
            self._remove(storage, photo["path"])
            return
        self.log(f"DB: 냉장고 최근 사진 갱신 → {bucket}/{photo['path']}")
        if prev and prev.get("bucket") == bucket and prev.get("path") and prev["path"] != photo["path"]:
            self._remove(storage, prev["path"])

    @staticmethod
    def _loc(box, shape) -> str:
        """상자 중심 → 냉장고 칸 'X,Y' (vision.location_of 와 같은 나눔. 무거운 vision 모듈을 불러오지 않으려고 따로 둠)."""
        h, w = shape[:2]
        cx, cy = (box[0] + box[2]) / 2 / w, (box[1] + box[3]) / 2 / h
        xs = config.FRIDGE_X_LABELS
        x = xs[min(len(xs) - 1, int(cx * len(xs)))]
        row = sum(cy >= s for s in config.FRIDGE_FLOOR_SPLITS)
        floors = len(config.FRIDGE_FLOOR_SPLITS) + 1
        y = row + 1 if config.FRIDGE_FLOOR_NUMBER_FROM_TOP else floors - row
        return f"{x},{y}"

    def _update_fridge_objects(self, cid: str, result: dict) -> None:
        """냉장고 디스플레이용: 문 닫힘 촬영(after)에서 인식한 상자(Unknown 포함)를 잘라 latest_photo 와 같은 방식으로
        Storage 비공개 버킷(<냉장고 id>/<촬영 id>/obj_<번호>.jpg)에 올리고 kini_private.fridges.latest_objects 에
        객체마다 {bucket, path} 와 라벨을 씀 (앱 서버가 latest_photo 처럼 서명 URL 을 만들어 보여 줌).
        Unknown 은 unknown=true·item_id/name/ingredient_id=null 로 표시하고 목록 앞쪽에 둠 → 프론트가 사용자에게 이름을 받음.
        꺼낸 물체(before 에만 있는 상자)는 냉장고 안에 없으므로 넣지 않음. 실패해도 재고 반영은 계속함 (로그만).
        키·컬럼이 없으면 이 기능만 끔."""
        if not config.FRIDGE_OBJECTS_ENABLED or getattr(self, "_objects_off", None):
            return
        f = config.CAPTURE_DIR / cid / config.FRIDGE_PHOTO_FILE
        if not f.exists():
            return
        import cv2
        img = cv2.imread(str(f))
        if img is None:
            return
        from db.supabase_client import SupabaseConfigError
        bucket = config.FRIDGE_PHOTO_BUCKET
        try:
            storage = self._storage_client().from_(bucket)
        except SupabaseConfigError as e:
            self._objects_off = str(e)
            self.log(f"DB: 객체 사진 목록 꺼짐 — {e}")
            return
        except Exception as e:  # noqa: BLE001
            self.log(f"DB: 객체 사진 목록 갱신 실패 ({cid}) — Storage 연결 {type(e).__name__}")
            return
        h, w = img.shape[:2]
        crops = []                                       # (상자 항목, 번호, 여백 포함 crop)
        for i, b in enumerate(b for b in (result.get("boxes") or []) if b.get("side") == "after"):
            x1, y1, x2, y2 = (float(v) for v in b["box"])
            px, py = (x2 - x1) * config.FRIDGE_OBJECTS_PAD, (y2 - y1) * config.FRIDGE_OBJECTS_PAD
            cx1, cy1 = max(0, int(x1 - px)), max(0, int(y1 - py))
            cx2, cy2 = min(w, int(x2 + px)), min(h, int(y2 + py))
            if cx2 - cx1 >= 2 and cy2 - cy1 >= 2:
                crops.append((b, i, img[cy1:cy2, cx1:cx2]))
        crops.sort(key=lambda c: (c[0].get("item_id") is not None, c[1]))      # Unknown 먼저
        objs, uploaded = [], []
        for b, i, crop in crops[:config.FRIDGE_OBJECTS_MAX_COUNT]:
            s = min(1.0, config.FRIDGE_OBJECTS_MAX_SIDE / max(crop.shape[:2]))
            if s < 1.0:
                crop = cv2.resize(crop, (max(1, int(crop.shape[1] * s)), max(1, int(crop.shape[0] * s))),
                                  interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, config.FRIDGE_OBJECTS_JPEG_QUALITY])
            if not ok:
                continue
            path = f"{self.repo.fridge_id}/{cid}/obj_{i}.jpg"
            try:
                storage.upload(path, buf.tobytes(), {"content-type": "image/jpeg", "upsert": "true"})
            except Exception as e:  # noqa: BLE001
                self.log(f"DB: 객체 사진 업로드 실패 ({cid} #{i}) — {type(e).__name__} (재고 반영은 계속)")
                for p in uploaded:
                    self._remove(storage, p)
                return
            uploaded.append(path)
            unknown = b.get("item_id") is None
            # 처음 들어옴: 재인식 트랙 기준 (vision 결과의 is_new). 예전 결과에는 없으므로 상자 비교 '넣음' 으로 대신
            is_new = bool(b.get("is_new", b.get("change") == "added"))
            ingredient_id = None
            if not unknown:
                try:
                    m = self.repo.resolve(b["item_id"], b.get("name"))
                    ingredient_id = m.ingredient_id if m.ok else None
                except Exception:  # noqa: BLE001 — 매핑 실패는 null 로 둠
                    ingredient_id = None
            objs.append({"object_id": f"{cid}#{i}", "index": i, "unknown": unknown,
                         "item_id": None if unknown else b["item_id"], "name": None if unknown else b.get("name"),
                         "ingredient_id": ingredient_id, "loc": self._loc(b["box"], img.shape),
                         "change": b.get("change"), "score": round(float(b.get("conf") or 0), 3),
                         "track_id": b.get("track_id"), "is_new": is_new, "needs_name": unknown and is_new,
                         "bucket": bucket, "path": path})
        captured = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
        payload = {"bucket": bucket, "capture_id": cid, "captured_at": captured, "count": len(objs),
                   "unknown_count": sum(o["unknown"] for o in objs),
                   "new_unknown_count": sum(o["needs_name"] for o in objs), "objects": objs}
        try:
            changed, prev = self.repo.set_latest_objects(payload)
        except DbError as e:
            if e.kind == "missing_schema":
                self._objects_off = e.message
                self.log("DB: 객체 사진 목록 꺼짐 — kini_private.fridges.latest_objects 컬럼 없음 "
                         "(마이그레이션 20261215180000_kini_fridge_latest_objects 적용 필요)")
            else:
                self.log(f"DB: 객체 사진 목록 저장 실패 ({cid}) — {e.kind} (재고 반영은 계속)")
            for p in uploaded:
                self._remove(storage, p)
            return
        if not changed:
            self.log(f"DB: 객체 사진 목록 그대로 — 이미 더 최근 촬영이 있음 ({cid})")
            for p in uploaded:
                self._remove(storage, p)
            return
        self.log(f"DB: 객체 사진 목록 갱신 → {len(objs)}개 (Unknown {payload['unknown_count']}개), "
                 f"{bucket}/{self.repo.fridge_id}/{cid}/")
        keep = set(uploaded)                             # 이전 촬영의 crop 파일은 지움
        for o in (prev or {}).get("objects") or []:
            p = o.get("path") if isinstance(o, dict) else None
            if p and p not in keep and (o.get("bucket") or (prev or {}).get("bucket")) == bucket:
                self._remove(storage, p)

    def _remove(self, storage, path: str) -> None:
        try:
            storage.remove([path])
        except Exception as e:  # noqa: BLE001
            self.log(f"DB: 지난 냉장고 사진 지우기 실패 — {type(e).__name__} (다음에 남은 파일 정리 필요)")

    def _upload_photos(self, cid: str) -> None:
        """UPLOAD_PHOTOS 가 켜져 있으면 Storage 에 올림 (supabase-py). 경로는 DB 에 쓰지 않음.
        실패해도 재고 반영은 계속함 (로그만)."""
        if not config.UPLOAD_PHOTOS:
            return
        try:
            storage = self._storage_client()
            for name in ("before.jpg", "after.jpg"):
                f = config.CAPTURE_DIR / cid / name
                if f.exists():
                    storage.from_(config.SUPABASE_PHOTO_BUCKET).upload(
                        f"{cid}/{name}", f.read_bytes(), {"content-type": "image/jpeg", "upsert": "true"})
        except Exception as e:  # noqa: BLE001
            self.log(f"DB: 사진 업로드 실패 ({cid}) — {type(e).__name__} (재고 반영은 계속)")

    def baseline(self, before: dict, names: dict | None) -> None:
        """DB '개' 재고와 카메라가 본 before 개수를 비교해 다른 품목을 로그로 알림 (읽기만).
        inventory_items 는 앱과 같이 쓰는 실제 가구 재고이므로 자동으로 맞추지 않음."""
        names = names or {}
        current = self.repo.count_stock()
        want: dict[str, int] = {}
        for k, n in before.items():
            if k in config.SUPABASE_EXCLUDE_LABELS:
                continue
            m = self.repo.resolve(k, names.get(k))
            if m.ok:
                want[m.ingredient_id] = want.get(m.ingredient_id, 0) + int(n or 0)
        diff = [f"{ing} DB {current.get(ing, 0)} / 카메라 {n}" for ing, n in sorted(want.items())
                if current.get(ing, 0) != n]
        if not diff:
            self.log(f"DB: '{config.VISION_COUNT_UNIT}' 재고가 첫 before 사진과 같음")
            return
        self.log(f"DB: 시작 재고가 카메라(before)와 다름 — {', '.join(diff)}. 자동으로 맞추지 않음 "
                 f"(앱에서 재고를 고치거나 그대로 진행. 없는 재고를 꺼내면 '확인 필요'로 남음)")

    def run(self, job: dict) -> None:
        if job["type"] == "baseline":
            self.baseline(job["before"], job.get("names"))
            return
        result = job["result"]
        cid = result["capture_id"]
        decision = job.get("decision")
        if decision is None:                                   # 인식 직후: 후보만 (재고 원장에는 쓰지 않음)
            self._upload_photos(cid)
            self._update_fridge_photo(cid)                     # 원격 보기용 최근 내부 사진 (확인 y/n 과 무관)
            if job.get("decided") != "reject":                 # 디스플레이용 객체 crop 목록, Unknown 포함
                self._update_fridge_objects(cid, result)       #   n(거절)은 재인식 트랙도 되돌리므로 목록도 그대로 둠
            changes, unmapped = self.repo.plan(cid, result.get("added"), result.get("removed"))
            if unmapped:
                self.alert({"type": "unmapped", "capture_id": cid, "items": unmapped, "reason": "재료 목록에 없음"})
            if not changes:
                self.log(f"DB: 재고 변화 없음 ({cid}) — 원장에 넣을 것 없음")
            elif not self.confirm_here:
                self.review([{**c, "reason": "iPad 확인 대기 — 새 원장과 연결된 확인 화면 없음 (DB 에 쓰지 않음)"}
                             for c in changes])
                self.log(f"DB: 후보 {len(changes)}건을 확인 대기로 남김 (state/{config.VISION_REVIEW_FILE.name})")
            return
        if decision == "reject":
            self.log(f"DB: 결과 거절 ({cid}) — 원장에 쓰지 않음")
            return
        results, _ = self.repo.apply_capture(cid, result.get("added"), result.get("removed"))
        bad = [r for r in results if not r["ok"]]
        for r in bad:
            self.alert({"type": r["kind"], **r})
        if bad:
            self.review(bad)


class InventorySync:
    """main.py 에서 쓰는 창구. 호출은 바로 돌아오고 실제 전송은 백그라운드 스레드 1개에서 순서대로."""

    def __init__(self, log: Callable[[str], None] = print, repo: Repository | None = None,
                 baseline: bool = False, outbox: Path | None = None, review_file: Path | None = None) -> None:
        from db import pg_client
        self.log = log
        self.alerts: list[dict] = []                     # 확인 필요·재료 목록에 없음 (main 화면이 꺼내 감)
        self._alock = threading.Lock()
        problems = [] if repo is not None else (pg_client.write_gate_problems() + pg_client.connection_problems()
                                                 + pg_client.identity_problems())
        self.enabled = not problems
        if not self.enabled:
            log("DB 연동 끔 — .env 설정이 비었거나 잘못됨: " + ", ".join(problems)
                + " (재고 DB 없이 계속 실행. 설정 방법: docs/02_기술문서/90_Vision_모듈_참조.md 6장)")
            return
        self.repo = repo or Repository(pg_client.Clients(), log)
        if repo is None:
            log(f"DB 연동: LG_KINI Postgres {pg_client.describe_target()} (kini_private 재고 원장)")
        self.outbox = Path(outbox or config.SUPABASE_QUEUE_FILE)
        self.review_file = Path(review_file or (self.outbox.with_name(config.VISION_REVIEW_FILE.name)
                                                if outbox else config.VISION_REVIEW_FILE))
        self.legacy = self.outbox.with_name(Path(config.SUPABASE_LEGACY_QUEUE_FILE).name)
        self.confirm_here = config.SUPABASE_CONFIRM_MODE != "ipad"
        self.worker = Worker(self.repo, log, self._alert, self._review, self.confirm_here)
        self._move_legacy_jobs()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.lock = threading.Lock()
        self.need_baseline = baseline

    def _alert(self, a: dict) -> None:
        with self._alock:
            self.alerts.append(a)

    def _review(self, rows: list[dict]) -> None:
        """사람이 확인할 후보 (촬영 ID·재료·개수·칸·이유만. 사진·토큰·비밀번호 없음)."""
        keep = ("capture_id", "action", "ingredient_id", "name", "quantity", "delta_qty", "loc_x", "loc_y", "expires_on",
                "labels", "kind", "reason", "request_key")
        at = datetime.now().isoformat(timespec="seconds")
        self.review_file.parent.mkdir(parents=True, exist_ok=True)
        with self.review_file.open("a", encoding="utf-8") as fp:
            for r in rows:
                fp.write(json.dumps({"v": JOB_VERSION, "at": at, "fridge_id": str(getattr(self.repo, 'wire_fridge_id', self.repo.fridge_id)),
                                     "unit": config.VISION_COUNT_UNIT, **{k: r[k] for k in keep if k in r}},
                                    ensure_ascii=False) + "\n")

    # -- 대기열 (state/db_outbox.jsonl) -----------------------------------
    def _move_legacy_jobs(self) -> None:
        """예전 형식(food_id·capture 테이블, stock_event 시절) 작업은 보내지 않고 legacy 파일로 옮김."""
        old_files = [Path(config.SUPABASE_OLD_QUEUE_FILE)]
        legacy, keep = [], []
        for job in self._load(self.outbox):
            (keep if job.get("v") == JOB_VERSION else legacy).append(job)
        for f in old_files:
            if f.exists() and f.resolve() != self.outbox.resolve():
                legacy += self._load(f)
                f.unlink()
        if not legacy:
            return
        self._to_legacy(legacy)
        self._save(keep)
        self.log(f"DB: 예전 형식 대기 작업 {len(legacy)}건은 지금 DB 구조(재고 원장)와 맞지 않아 보내지 않고 "
                 f"{self.legacy} 로 옮김 (필요하면 사람이 확인)")

    def _to_legacy(self, jobs: list[dict]) -> None:
        self.legacy.parent.mkdir(parents=True, exist_ok=True)
        with self.legacy.open("a", encoding="utf-8") as fp:
            fp.write("".join(json.dumps(j, ensure_ascii=False) + "\n" for j in jobs))

    @staticmethod
    def _load(path: Path) -> list[dict]:
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    out.append({"type": "broken", "raw": line})
        return out

    def _save(self, jobs: list[dict]) -> None:
        if jobs:
            self.outbox.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.outbox.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(j, ensure_ascii=False) + "\n" for j in jobs), encoding="utf-8")
            tmp.replace(self.outbox)
        elif self.outbox.exists():
            self.outbox.unlink()

    def outbox_count(self) -> int:
        """DB 저장 대기 중인 작업 수."""
        if not self.enabled or not self.outbox.exists():
            return 0
        return sum(1 for line in self.outbox.read_text(encoding="utf-8").splitlines() if line.strip())

    def _job_name(self, job: dict) -> str:
        return f"{job.get('type')} {job.get('capture_id') or job.get('result', {}).get('capture_id', '')}".strip()

    def _send(self, new_jobs: list[dict]) -> int:
        """예전에 실패한 작업부터 순서대로 보냄. 돌려주는 값: 아직 남은 작업 수."""
        with self.lock:
            jobs = self._load(self.outbox) + new_jobs
            for i, job in enumerate(jobs):
                if job.get("v") != JOB_VERSION or job.get("fridge_id") != str(getattr(self.repo, 'wire_fridge_id', self.repo.fridge_id)):
                    self._to_legacy([job])
                    self.log(f"DB: 작업 보내지 않음 ({self._job_name(job)}) — 형식이 다르거나 다른 냉장고"
                             f"(SUPABASE_FRIDGE_ID)의 작업 → {self.legacy.name} 로 옮김")
                    continue
                try:
                    self.worker.run(job)
                except DbError as e:
                    if e.retryable or e.blocks_queue:
                        self._save(jobs[i:])
                        why = "다음 촬영 때 다시 보냄" if e.retryable else "설정·DB 를 고친 뒤 python tools/flush_outbox.py"
                        self.log(f"DB 저장 대기 중 {len(jobs) - i}건 ({self.outbox.name}) — {why}: {e}")
                        return len(jobs) - i
                    self.log(f"DB: 작업 건너뜀 ({self._job_name(job)}): {e}")
            self._save([])
            return 0

    def _submit(self, jobs: list[dict]):
        jobs = json.loads(json.dumps(jobs, ensure_ascii=False, default=str))   # 지금 상태로 복사 (이후 변경 무시)
        fut = self.pool.submit(self._send, jobs)
        fut.add_done_callback(lambda f: f.exception() and self.log(f"DB 동기화 오류: {type(f.exception()).__name__}"))
        return fut

    def _job(self, **kw) -> dict:
        return {"v": JOB_VERSION, "fridge_id": str(getattr(self.repo, 'wire_fridge_id', self.repo.fridge_id)), **kw}

    # -- main.py 가 부르는 함수 ------------------------------------------
    def record(self, result: dict, decision: str | None = None):
        """인식 결과가 나왔을 때: 후보 확인(재료 매핑, 재료 목록에 없음 알림). DB 재고에는 쓰지 않음.
        decision(confirm/reject): 이 촬영의 사람 결정. reject 면 냉장고 디스플레이 객체 목록(latest_objects)을 바꾸지 않음."""
        if not self.enabled:
            return None
        jobs = []
        if self.need_baseline:
            self.need_baseline = False
            before = result.get("before", {})
            jobs.append(self._job(type="baseline", capture_id=baseline_capture_id(result.get("capture_id")),
                                  before=before,
                                  names={k: config.ITEMS[k]["name"] for k, n in before.items()
                                         if n and k in config.ITEMS}))
        jobs.append(self._job(type="capture", result=result, decision=None,
                              **({"decided": decision} if decision else {})))
        return self._submit(jobs)

    def decide(self, result: dict, decision: str):
        """재고에 반영(confirm) → 원장에 확정 이벤트, 거절(reject) → DB 에 쓰지 않음."""
        if not self.enabled or not self.confirm_here:
            return None
        return self._submit([self._job(type="capture", result=result, decision=decision)])

    def flush(self) -> int:
        """대기열만 지금 다시 보냄 (tools/flush_outbox.py). 돌려주는 값: 남은 작업 수."""
        if not self.enabled:
            return 0
        return self._send([])

    def pop_alerts(self) -> list[dict]:
        with self._alock:
            out, self.alerts = self.alerts, []
        return out

    def close(self) -> None:
        if self.enabled:
            self.pool.shutdown(wait=True)
            try:
                self.repo.clients.close()
            except AttributeError:
                pass
