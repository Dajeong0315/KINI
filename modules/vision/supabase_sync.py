"""인식 결과를 LG_KINI 고내 재고 DB(kini_private 스키마)에 반영 — main.py 가 쓰는 창구.

이 프로그램이 하는 일 (실제 DB 작업은 db/repository.py, 연결은 db/pg_client.py — Postgres 직접 연결)
  1) 인식 결과가 나오면        kini_private.stock_event(pending) 재료·칸별 1행씩 저장 (capture_id 는 이벤트에만,
                               result.json·사진은 로컬에만)
  2) 재고에 반영하면(자동/y)    그 촬영의 pending 이벤트마다 kini_private.confirm_stock_event()
     거절하면(n)               kini_private.reject_stock_event()
     config.SUPABASE_CONFIRM_MODE = "ipad" 이면 2)는 하지 않고 iPad 확인을 기다림
     재고보다 많이 빼는 결과(stock mismatch)는 재고를 바꾸지 않고 pending 으로 남김 → alerts 로 '확인 필요' 알림
  3) (영상 파일 시험 등) 첫 촬영 때 DB 재고가 카메라가 본 before 와 다르면
     source='manual' 이벤트로 맞춘 뒤 시작 (config.SUPABASE_BASELINE_ON_START). DB 초기화 함수는 없음
  인식 품목은 public.ingredients 로 매핑해서 저장. 재료 목록에 없는 품목은 저장하지 않고 로그 + alerts('unmapped')

DB 가 안 될 때도 시연은 멈추지 않음: 전송은 별도 스레드 1개에서 순서대로 하고, 연결 오류면
state/db_outbox.jsonl 에 쌓았다가 다음 촬영 때(또는 tools/flush_outbox.py) 먼저 다시 보냄.
모든 작업은 다시 보내도 결과가 같음 (같은 촬영의 이벤트는 한 번만, pending 이 아닌 이벤트는 건너뜀).
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import config
from db.repository import DbError, Repository

JOB_VERSION = 2                    # 대기열 작업 형식 (kini_private 구조). 이 값이 없는 작업은 예전 형식 → legacy 파일로


def baseline_capture_id(capture_id: str | None) -> str | None:
    """시작 재고 맞추기 이벤트의 capture_id (재전송해도 두 번 만들지 않도록 고정값)."""
    return f"{capture_id}:baseline" if capture_id else None


class Worker:
    """작업 1개 실행 (모두 멱등)."""

    def __init__(self, repo: Repository, log: Callable[[str], None], alert: Callable[[dict], None]) -> None:
        self.repo = repo
        self.log = log
        self.alert = alert
        self._storage = None

    def _upload_photos(self, cid: str) -> None:
        """UPLOAD_PHOTOS 가 켜져 있으면 Storage 에 올림 (supabase-py). 경로는 DB 에 쓰지 않음.
        실패해도 재고 이벤트 저장은 계속함 (로그만)."""
        if not config.UPLOAD_PHOTOS:
            return
        try:
            if self._storage is None:
                from db.supabase_client import make_writer
                self._storage = make_writer().storage
            for name in ("before.jpg", "after.jpg"):
                f = config.CAPTURE_DIR / cid / name
                if f.exists():
                    self._storage.from_(config.SUPABASE_PHOTO_BUCKET).upload(
                        f"{cid}/{name}", f.read_bytes(), {"content-type": "image/jpeg", "upsert": "true"})
        except Exception as e:  # noqa: BLE001
            self.log(f"DB: 사진 업로드 실패 ({cid}) — {type(e).__name__} (재고 이벤트 저장은 계속)")

    def baseline(self, before: dict, locations: dict, names: dict | None, capture_id: str | None) -> None:
        """DB 재고를 카메라가 본 before 개수에 맞춤 (source='manual' 이벤트 → 바로 확인)."""
        names = names or {}
        current: dict[str, int] = {}
        for r in self.repo.get_current_stock():                     # 재료·칸별 → 재료별 합계
            current[r["ingredient_id"]] = current.get(r["ingredient_id"], 0) + int(r["qty"])
        # before 에는 0개인 품목도 들어 있음 (카메라가 '없다'고 본 품목 → DB 재고도 0 으로 맞춤)
        want: dict[str, dict] = {}                                  # ingredient_id → {n, item_id, locations}
        unmapped = []
        for k, n in before.items():
            if k in config.SUPABASE_EXCLUDE_LABELS:
                continue
            m = self.repo.resolve(k, names.get(k))
            if not m.ok:
                if n:
                    unmapped.append(f"{m.name or k}({k})")
                continue
            w = want.setdefault(m.ingredient_id, {"n": 0, "item_id": k, "locations": []})
            w["n"] += int(n or 0)
            w["locations"] += list(locations.get(k, []))
        if unmapped:
            self.log("DB: 시작 재고 맞추기 — 재료 목록에 없음(건너뜀): " + ", ".join(unmapped))
        added, removed = [], []
        for ing, w in want.items():                    # 인식 품목이 아닌 재료(앱에서 넣은 것 등)는 건드리지 않음
            diff = w["n"] - current.get(ing, 0)
            if diff == 0:
                continue
            (added if diff > 0 else removed).append(
                {"item_id": w["item_id"], "name": names.get(w["item_id"]), "quantity": abs(diff),
                 "locations": w["locations"] if diff > 0 else []})
        if not added and not removed:
            self.log("DB: DB 재고가 첫 before 사진과 같음 → 맞출 것 없음")
            return
        events, _ = self.repo.create_events(capture_id, added, removed, source="manual", names=names)
        self.log("DB: 시작 재고를 카메라(before)에 맞춤 — "
                 + ", ".join(f"{r['ingredient_id']} {r['delta_qty']:+d}" for r in events))
        for ev in events:
            if ev.get("status", "pending") != "pending":
                continue
            res = self.repo.confirm_event(ev["event_id"])
            if not res["ok"]:
                self.log(f"DB: 시작 재고 맞추기 실패 {ev['ingredient_id']} {ev['delta_qty']:+d}: {res['reason']}")

    def run(self, job: dict) -> None:
        if job["type"] == "baseline":
            self.baseline(job["before"], job.get("locations", {}), job.get("names"), job.get("capture_id"))
            return
        result = job["result"]
        cid = result["capture_id"]
        if job.get("decision") is None:
            self._upload_photos(cid)
        events, unmapped = self.repo.create_events(cid, result.get("added"), result.get("removed"))
        if unmapped and job.get("decision") is None:
            self.alert({"type": "unmapped", "capture_id": cid, "items": unmapped, "reason": "재료 목록에 없음"})
        if not events and not unmapped:
            self.log(f"DB: 재고 변화 없음 ({cid}) — 저장할 이벤트 없음")
        if job.get("decision") and events:
            for res in self.repo.decide_capture(cid, job["decision"]):
                if not res["ok"] and res.get("needs_confirmation"):
                    self.alert({"type": "mismatch", "capture_id": cid, **res})


class InventorySync:
    """main.py 에서 쓰는 창구. 호출은 바로 돌아오고 실제 전송은 백그라운드 스레드 1개에서 순서대로."""

    def __init__(self, log: Callable[[str], None] = print, repo: Repository | None = None,
                 baseline: bool = False, outbox: Path | None = None) -> None:
        from db import pg_client
        self.log = log
        self.alerts: list[dict] = []                     # stock mismatch·재료 목록에 없음 (main 화면이 꺼내 감)
        self._alock = threading.Lock()
        problems = [] if repo is not None else (pg_client.write_gate_problems() + pg_client.connection_problems()
                                                 + pg_client.identity_problems())
        self.enabled = not problems
        if not self.enabled:
            log("DB 연동 끔 — .env 설정이 비었거나 잘못됨: " + ", ".join(problems)
                + " (재고 DB 없이 계속 실행. 설정 방법: README 6장)")
            return
        self.repo = repo or Repository(pg_client.Clients(), log)
        if repo is None:
            log(f"DB 연동: LG_KINI Postgres {pg_client.describe_target()} (kini_private)")
        self.worker = Worker(self.repo, log, self._alert)
        self.outbox = Path(outbox or config.SUPABASE_QUEUE_FILE)
        self.legacy = self.outbox.with_name(Path(config.SUPABASE_LEGACY_QUEUE_FILE).name)
        self._move_legacy_jobs()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.lock = threading.Lock()
        self.need_baseline = baseline
        self.confirm_here = config.SUPABASE_CONFIRM_MODE != "ipad"

    def _alert(self, a: dict) -> None:
        with self._alock:
            self.alerts.append(a)

    # -- 대기열 (state/db_outbox.jsonl) -----------------------------------
    def _move_legacy_jobs(self) -> None:
        """예전 형식(food_id·capture 테이블 시절) 작업은 보내지 않고 legacy 파일로 옮김."""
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
        self.log(f"DB: 예전 형식 대기 작업 {len(legacy)}건은 새 DB 구조와 맞지 않아 보내지 않고 "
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
                if job.get("v") != JOB_VERSION or job.get("fridge_id") != str(self.repo.fridge_id):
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
        return {"v": JOB_VERSION, "fridge_id": str(self.repo.fridge_id), **kw}

    # -- main.py 가 부르는 함수 ------------------------------------------
    def record(self, result: dict):
        """인식 결과가 나왔을 때: pending 이벤트 저장 (iPad 가 바로 볼 수 있게)."""
        if not self.enabled:
            return None
        jobs = []
        if self.need_baseline:
            self.need_baseline = False
            before = result.get("before", {})
            jobs.append(self._job(type="baseline", capture_id=baseline_capture_id(result.get("capture_id")),
                                  before=before, locations=result.get("before_locations", {}),
                                  names={k: config.ITEMS[k]["name"] for k, n in before.items()
                                         if n and k in config.ITEMS}))
        jobs.append(self._job(type="capture", result=result, decision=None))
        return self._submit(jobs)

    def decide(self, result: dict, decision: str):
        """재고에 반영(confirm) 또는 거절(reject)했을 때."""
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
