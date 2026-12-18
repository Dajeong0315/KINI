"""Vision AI 냉장고 — 영상 인식 실행 파일.

사용 예
  python main.py                                           # 카메라 0번 + 시험 모드 (기본): 문 닫힘 배경 비교로 자동 촬영
  python tools/learn_closed_scene.py                       # (먼저 1번) 문 닫은 빈 냉장고에서 문 닫힘 배경 학습
  python main.py --auto                                    # 카메라 0번 + 자동 문 닫힘 감지 (움직임이 멈추면 촬영)
  python main.py --source 1                                # 다른 카메라 번호
  python main.py --source 영상.mp4                          # 영상 파일 (자동 문 닫힘 감지)
  python main.py --engine openai                           # OpenAI Vision API 로 인식 (크레딧 필요)
  python main.py --source dummy/fridge_demo.mp4 --mock     # 더미 영상 + 가짜 인식
  python main.py --compare before.jpg after.jpg            # 사진 2장만 비교

시험 모드 (카메라 기본, 2026-12-10~)
  촬영: 문을 열었다 닫으면 학습한 '문 닫힘 배경'과 같은 장면으로 돌아와 멈춘 순간 자동 촬영 (closed_scene.py)
  창이 떠 있을 때 키 (창을 클릭한 뒤 누름)
    y : 객체 인식 정확함 → 재고·DB 반영 (이 화면이 다음 비교 기준)
    n : 객체 인식 불확실함 → DB 미반영 (거절, 기준 화면 유지)
    r : 다시 찍기 → 지금 결과는 버리고(DB 미반영) 지금 화면을 다시 촬영·분석 (문이 닫혀 있을 때)
    q 또는 ESC : 종료
  화면 회전은 --rotate 또는 state/camera_rotation.txt (회전을 바꾸면 문 닫힘 배경을 다시 학습)
실시간 화면(문 닫힘일 때)에는 지금 보이는 물체의 상자·이름이 표시됩니다 (참고용, LIVE_DETECT_INTERVAL 초마다).
결과 화면의 상자를 클릭하면 입력 창: 이름 저장(같은 촬영 다시 분석) / 물체 아님(그 상자만 취소) (터미널 입력 없음).
Unknown 상자에는 '어떤 식재료인가요?' 가 표시되고, 입력한 이름은 user_labels.json·재인식 갤러리에 기억됩니다.
"""
import argparse
import copy
import json
import os
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import cv2

import config
from detector import DoorEventDetector, State
import closed_scene
import keyboard_ui
from recognition import UNKNOWN, MockComparer, box_name, save_json, summarize


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def make_comparer(engine: str):
    if engine == "mock":
        log("MOCK 모드: 실제 인식 없이 config.DEMO_SCENARIO 순서대로 결과를 만듭니다.")
        return MockComparer()
    if engine == "yolo":
        log(f"YOLO 모드: {config.YOLO_MODEL.name} 로 PC에서 직접 인식 (모델 불러오는 중...)")
        from recognition import YoloComparer
        return YoloComparer()
    if not os.getenv("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY 가 없습니다. .env 파일을 만들거나, --engine yolo 로 실행하세요.")
    from recognition import OpenAIComparer
    log(f"OpenAI 모드: 모델 {config.OPENAI_MODEL}")
    return OpenAIComparer()


def open_source(source: str):
    if source.isdigit():
        idx = int(source)
        backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF] if platform.system() == "Windows" else [cv2.CAP_ANY]
        for backend in backends:  # DSHOW 로 안 열리는 카메라는 MSMF 로 한 번 더 시도
            cap = cv2.VideoCapture(idx, backend)
            if cap.isOpened():
                break
            cap.release()
        if cap.isOpened():
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, config.CAMERA_WIDTH)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, config.CAMERA_HEIGHT)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)     # 지난 프레임이 쌓여 촬영 때 예전 화면이 찍히지 않게
            is_file = False
        else:
            # 카메라가 없으면 시험 영상으로 대신 돌리지 않고 종료 (실제 카메라 시험만)
            sys.exit(f"카메라 {idx}번을 열 수 없습니다. USB 연결·장치 관리자를 확인하거나 --source 1 처럼 번호를 바꿔 보세요 "
                     "(액션캠은 USB '웹캠 모드')")
    else:
        if not Path(source).exists():
            sys.exit(f"영상 파일을 찾을 수 없습니다: {source}\n먼저 python make_dummy_video.py 를 실행해 보세요.")
        cap = cv2.VideoCapture(source)
        is_file = True
    if not cap.isOpened():
        sys.exit(f"입력을 열 수 없습니다: {source} (카메라 번호를 0, 1, 2 로 바꿔 보세요)")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if fps <= 1 or fps > 240:
        fps = 30.0
    if is_file:
        log(f"입력: {source}  (파일, {fps:.0f}fps)")
        skip, stop = trim_for(source, cap, fps)
    else:
        log(f"입력: 카메라 {source}  ({fps:.0f}fps)")
        skip, stop = 30, None   # 카메라는 자동 노출이 안정될 때까지 30프레임 버림
    return cap, is_file, fps, skip, stop


def trim_for(source_path: str, cap, fps: float):
    """영상 파일 앞·뒤의 검은(로고) 구간을 밝기로 찾음.
    (건너뛸 프레임 수, 분석에 쓸 마지막 프레임 번호 또는 None)
    화면에는 끝까지 재생하되, 이 구간은 문 닫힘 감지·마지막 촬영에 쓰지 않음.
    검은 구간이 없는 영상(더미 영상 등)은 그대로 둠."""
    # 영상 전체의 프레임별 밝기를 한 번 훑어서 밝은(실사) 구간의 처음과 끝을 찾음
    bright = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        bright.append(float(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).mean()))
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    lit = [i for i, b in enumerate(bright) if b >= config.FALLBACK_DARK_LEVEL]
    if not lit:
        return 0, None
    margin = int(config.FALLBACK_EDGE_MARGIN_SECONDS * fps)
    # 검은 구간이 실제로 있는 쪽에만 페이드 여유(margin)를 더 뺌 (0부터 센 프레임 번호)
    first = lit[0] + margin if lit[0] > 0 else 0
    last = lit[-1] - margin if lit[-1] < len(bright) - 1 else len(bright) - 1
    if first >= last:
        return 0, None
    # (건너뛸 프레임 수, 분석에 쓸 마지막 프레임 번호(1부터 셈), 자를 게 없으면 None)
    return first, (last + 1 if last < len(bright) - 1 else None)


def draw_overlay(frame, det: DoorEventDetector, status: str):
    """(--auto 자동 감지 모드) 감지 상태·수치 화면. 기준값 튜닝용. 화면 전체가 모니터에 들어가게 줄임."""
    sc = keyboard_ui.fit_scale(frame.shape[1], frame.shape[0])
    view = cv2.resize(frame, (int(frame.shape[1] * sc), int(frame.shape[0] * sc)))
    m = det.metrics
    lines = [
        f"state: {det.state.value}  (door: {det.mode})   c: capture  y/n/r  q: quit",
        f"motion {m.motion:.3f}  bright {m.brightness:.0f} (base {m.base_brightness:.0f})  scene {m.scene_change:.3f}",
        status,
    ]
    color = {State.IDLE: (80, 200, 80), State.ACTIVE: (0, 140, 255),
             State.SETTLING: (0, 220, 255), State.COOLDOWN: (200, 120, 255)}[det.state]
    cv2.rectangle(view, (0, 0), (view.shape[1], 92), (0, 0, 0), -1)
    return keyboard_ui.draw_texts(view, [(12, 4 + 28 * i, line, color if i == 0 else (240, 240, 240), 18)
                                         for i, line in enumerate(lines)])


WINDOW = "fridge vision (door close = capture, y/n, q: quit)"
# 시험 화면 맨 위에 항상 보이는 단축키 안내
KEYS_LINE = "단축키  y: 맞음·DB 반영   n: 불확실·DB 미반영   r: 다시 찍기   e: 기준=빈 냉장고   q: 종료"
UNKNOWN_ASK = "어떤 식재료인가요?"


def change_text(result: dict) -> str:
    """'+ 양파 1 / - 당근 1' (확인 사유 없이)."""
    return summarize(result).split("  [확인 필요")[0]


_ROTATE_CODES = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def rotate(frame, deg: int):
    """카메라 화면을 시계 방향으로 deg(0/90/180/270)도 돌림."""
    return cv2.rotate(frame, _ROTATE_CODES[deg]) if frame is not None and deg in _ROTATE_CODES else frame


def initial_rotation(arg) -> int:
    """--rotate > 기억된 값(state/camera_rotation.txt) > CAMERA_ROTATION > 0."""
    if arg is not None:
        return arg
    try:
        v = int(config.CAMERA_ROTATION_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        v = config.CAMERA_ROTATION
    return v if v in (0, 90, 180, 270) else 0


def save_rotation(deg: int) -> None:
    try:
        config.CAMERA_ROTATION_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.CAMERA_ROTATION_FILE.write_text(str(deg), encoding="utf-8")
    except OSError as e:
        log(f"회전 값을 기억하지 못함: {type(e).__name__}")


def fresh_frame(cap, fallback):
    """카메라 버퍼에 남은 지난 프레임을 버리고 지금 화면을 읽음 (촬영 버튼을 눌렀을 때 예전 화면이 찍히던 문제)."""
    for _ in range(4):
        cap.grab()
    ok, f = cap.retrieve()
    return f if ok and f is not None else fallback


CHANGE_NAME = {"added": "넣음", "removed": "꺼냄", "kept": "그대로", "moved": "옮김"}


def live_ui_boxes(boxes) -> list:
    """실시간 검출 상자 [품목번호, 점수, xyxy, 태그...] → 화면 상자 (Unknown 빨강, 사용자 이름표 노랑, 그 외 초록)."""
    out = []
    for b in boxes:
        user = any(str(t).startswith("user") for t in b[3:])
        color = (0, 0, 255) if b[0] == UNKNOWN else (0, 220, 255) if user else (60, 220, 60)
        out.append({"box": [float(v) for v in b[2]], "color": color, "label": f"{box_name(b)} {float(b[1]):.2f}"})
    return out


def result_ui_boxes(boxes) -> list:
    """결과의 상자 목록(result["boxes"]) → 화면 상자. Unknown 빨강, 넣음 초록, 꺼냄 주황, 그대로 회색, 옮김 하늘색."""
    colors = {"added": (60, 220, 60), "removed": (0, 140, 255), "kept": (190, 190, 190), "moved": (255, 200, 0)}
    out = []
    for b in boxes:
        unknown = b["item_id"] is None
        label = (f"Unknown — {UNKNOWN_ASK} ({CHANGE_NAME[b['change']]}, {b['conf']:.2f})" if unknown
                 else f"{b['name']} {b['conf']:.2f} · {CHANGE_NAME[b['change']]}")
        out.append({"box": b["box"], "color": (0, 0, 255) if unknown else colors[b["change"]],
                    "fill": unknown or b["change"] != "kept", "label": label})
    return out


def stock_text(stock: dict) -> str:
    """0개인 품목은 빼고 '우유 1, 버터 2' 형태로."""
    s = ", ".join(f"{config.ITEMS[k]['name']} {v}" for k, v in stock.items() if v)
    return s or "(없음)"


def ask_unknown_labels(comparer, result: dict, before, after, cid: str, show: bool) -> dict:
    """(사진 비교·영상 끝) Unknown 물체마다 이름 입력 창을 띄워 기억시키고, 다시 계산한 결과를 돌려줌.
    창 모드가 아니면 묻지 않음. 빈칸·취소면 건너뜀. (터미널 입력은 쓰지 않음 — 영상 창 '응답 없음' 방지)"""
    regions = result.get("unknown_regions") or []
    if not regions or not show or not hasattr(comparer, "learn_label"):
        return result
    log(f"목록에 없는 물체(Unknown) {len(regions)}개 → 이름 입력 창에 이름을 넣으면 기억해서 재고에 반영합니다")
    learned = False
    for i, reg in enumerate(regions, 1):
        frame = after if reg["side"] == "after" else before
        side = "넣은" if reg["side"] == "after" else "꺼낸"
        view, _ = keyboard_ui.render(frame, [(f"Unknown #{i} ({side} 물체) — 이름 입력 창에 입력하세요", (0, 200, 255))],
                                     boxes=[{"box": reg["box"], "color": (0, 0, 255), "fill": True}])
        cv2.imshow(WINDOW, view)
        cv2.waitKey(1)
        text = keyboard_ui.ask_name("Unknown 이름 입력", f"Unknown #{i} ({side} 물체)의 이름을 입력하세요.\n"
                                                         f"예: 양파, 당근   (모르면 빈칸으로 확인)")
        if not text:
            continue
        k = comparer.learn_label(text, frame, reg["box"])
        log(f"  기억함: Unknown #{i} → {config.ITEMS[k]['name']} ({k})")
        learned = True
    if not learned:
        return result
    new = comparer.compare(before, after, cid)          # 입력한 이름표를 적용해서 다시 계산
    new["latency_sec"] = result.get("latency_sec")
    new["user_labeled"] = True
    log(f"이름표 적용 후 결과: {summarize(new)}")
    return new


def make_analysis_log(args, comparer, source_text: str, db_text: str, door_text: str | None = None):
    """시연용 분석 로그 (HTML 1개). --no-analysis-log 또는 ANALYSIS_LOG=0 이면 None."""
    if args.no_analysis_log or not config.ANALYSIS_LOG_ENABLED:
        return None
    from analysis_log import AnalysisLog
    try:
        return AnalysisLog(run_info={"입력": source_text, "엔진": args.engine,
                                     "문 닫힘 판단": door_text or config.DOOR_DETECT_MODE, "재고 DB": db_text}, log=log)
    except OSError as e:
        log(f"분석 로그를 만들지 못함 → 로그 없이 실행: {type(e).__name__}")
        return None


def log_capture(alog, comparer, result: dict, before_frame, after_frame) -> None:
    """분석 로그에 촬영 1건 (YOLO 는 최종 상자, 다른 엔진은 사진만)."""
    if alog is None:
        return
    from recognition import location_of
    boxes = getattr(comparer, "last_compare_boxes", None)
    alog.add_capture(result, before_frame, after_frame, boxes=boxes, slot_of=location_of)


def new_capture_id() -> str:
    return "capture-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]


def run_compare(args) -> None:
    before, after = cv2.imread(args.compare[0]), cv2.imread(args.compare[1])
    if before is None or after is None:
        sys.exit("사진을 읽을 수 없습니다. 경로를 확인하세요.")
    comparer = make_comparer(args.engine)
    cid = new_capture_id()
    out = config.CAPTURE_DIR / cid
    out.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out / "before.jpg"), before)
    cv2.imwrite(str(out / "after.jpg"), after)
    t0 = time.monotonic()
    result = comparer.compare(before, after, cid)
    result["latency_sec"] = round(time.monotonic() - t0, 2)
    log(f"결과: {summarize(result)}  ({result['latency_sec']}초)")
    result = ask_unknown_labels(comparer, result, before, after, cid, show=not args.no_window)
    cv2.destroyAllWindows()
    save_json(out / "result.json", result)
    alog = make_analysis_log(args, comparer, f"사진 비교 {args.compare[0]} → {args.compare[1]}", "보내지 않음 (--compare)")
    log_capture(alog, comparer, result, before, after)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def run_stream(args) -> None:
    comparer = make_comparer(args.engine)
    cap, is_file, fps, warmup, stop_at = open_source(args.source)
    sync = None
    if not args.no_sync and args.engine != "mock":   # mock(가짜 결과)은 실제 DB 에 보내지 않음
        # KINI 개인 재고는 로컬 SQLite(A 재고 이벤트 API)가 기준 → KINI_API_URL 이 있으면 그쪽으로만 보냄
        from kini_inventory_sink import sink_from_env
        sync = sink_from_env(config.CAPTURE_DIR / "kini_queue.jsonl", log=log)
        if sync is not None:
            log("재고 연동: KINI A 재고 이벤트 API (로컬 SQLite). 확정은 앱에서 재료·중량 확인 후")
        else:
            # LG_KINI kini_private 재고 원장 ('개' 단위, Postgres 직접 연결). VISION_ALLOW_LEGACY_SUPABASE_WRITE=1 과
            # .env 접속 설정이 모두 있을 때만 동작, 아니면 로그만 남기고 연동 없이 실행
            from supabase_sync import InventorySync
            b = config.SUPABASE_BASELINE_ON_START
            sync = InventorySync(log=log, baseline=is_file if b == "auto" else bool(b))
            if not sync.enabled:
                sync = None
    det = DoorEventDetector()
    # 시험 모드(기본, 카메라): 학습한 문 닫힘 배경과 비교해 자동 촬영 → y/n 로 결정
    manual = not args.no_window and (args.manual or (not args.auto and not is_file))
    door = None
    if manual:
        ref = closed_scene.load()
        if ref is None:
            sys.exit("문 닫힘 배경이 학습되지 않았습니다. 문을 닫은 빈 냉장고에서 먼저 실행하세요:" + chr(10) +
                     "  python tools/learn_closed_scene.py")
        door = closed_scene.ClosedSceneDoor(ref)
        log(f"시험 모드: 문 닫힘 배경 비교로 자동 촬영 (학습 {ref.meta.get('created_at')}, 회전 {ref.meta.get('rotation')}도). "
            "창에서 y = 맞음·DB 반영, n = 불확실·DB 미반영, r = 다시 찍기, q = 종료. 결과 상자를 클릭해 이름 입력·물체 아님 취소")
    else:
        log(f"문 닫힘 판단: {det.mode}" + (" (고내 LED 상시 점등 — 움직임이 멈추면 문 닫힘)" if det.mode == "motion" else ""))
    db_text = ("보내지 않음" if sync is None else
               "KINI A 재고 이벤트 API" if not hasattr(sync, "repo") else "LG_KINI kini_private (직접 연결)")
    alog = make_analysis_log(args, comparer, f"{'영상 파일' if is_file else '카메라'} {args.source}", db_text,
                             door_text="문 닫힘 배경 비교 (closed_scene, 시험 모드)" if manual else None)
    pool = ThreadPoolExecutor(max_workers=1)
    pending = None          # 분석 중: (future, after_frame, capture_dir)
    awaiting = None         # y / n / r 기다리는 중: (result, after_frame, capture_dir)
    click = None            # 창에서 누른 위치 (x, y)
    hit_area = None         # 결과 화면의 (Unknown 상자 목록, 배율) — 클릭 판정용
    mouse_ready = False
    track_snap = None       # (촬영 폴더, 분석 전 트랙 상태) — 다시 분석·거절·다시하기 때 되돌림
    # 실시간 화면의 상자·이름 (시험 모드): 분석 스레드가 쉬는 동안 LIVE_DETECT_INTERVAL 초마다 지금 화면을 검출
    live_on = manual and config.LIVE_DETECT_INTERVAL > 0 and hasattr(comparer, "detect_frame")
    live_job, live_boxes, live_t = None, None, 0.0     # live_boxes = (화면 크기, 화면 상자)
    rotation = 0 if is_file else initial_rotation(args.rotate)     # 카메라 화면 회전 (--rotate / state 파일)
    if rotation:
        log(f"카메라 화면 회전: 시계 방향 {rotation}도")
    # mock 은 시나리오의 시작 재고, 실제 인식은 첫 촬영의 before 개수로 시작
    inventory = copy.deepcopy(config.INITIAL_STOCK) if args.engine == "mock" else None
    status = "준비 중 — 문 닫힘 확인 중" if manual else "waiting for door close"
    frame_idx, pos = 0, 0
    captured_any, user_quit, last_frame, t = False, False, None, 0.0
    delay = max(1, int(1000 / fps)) if (is_file and not args.no_window) else 1
    config.CAPTURE_DIR.mkdir(exist_ok=True)
    if warmup and is_file:
        log(f"영상 앞 {warmup}프레임({warmup / fps:.1f}초)은 화면에만 재생하고 분석에는 쓰지 않음")
    if stop_at:
        log(f"영상 {stop_at}번째 프레임({stop_at / fps:.1f}초) 이후(끝부분)는 화면에만 재생하고 분석에는 쓰지 않음")

    def apply(result, after_frame):
        nonlocal inventory, status
        if inventory is None:
            log(f"시작 재고(첫 촬영 before 인식): {stock_text(result['before'])}")
        inventory = dict(result["after"])
        det.set_baseline(after_frame)
        if door is not None:
            door.set_last_closed(after_frame)   # 식재료가 들어간 지금 모습도 '문 닫힘'으로 알아보게
        save_json(config.CAPTURE_DIR / "inventory.json", inventory)
        status = f"반영함: {change_text(result)}" + (" → DB 기록 요청 (결과는 터미널 'DB:' 줄)" if sync is not None else "")
        log(f"재고 반영 → {stock_text(inventory)}")
        if alog is not None:
            alog.note(f"{result['capture_id']} 재고 반영 → {stock_text(inventory)}")
        if sync is not None:
            sync.decide(result, "confirm")   # DB: 이 촬영의 변경 → kini_private.apply_inventory_event() (확정 이벤트)

    def start_vision(after, metrics=None, out=None):
        """분석 시작. out 을 주면 같은 촬영을 (사용자 이름표를 적용해) 다시 분석."""
        nonlocal pending, status, captured_any, track_snap
        captured_any = True
        relabel = out is not None
        if relabel:
            before = cv2.imread(str(out / "before.jpg"))
            restore_tracks(out)          # 첫 분석이 바꾼 트랙을 되돌린 뒤 다시 분석 (같은 촬영을 두 번 세지 않게)
        else:
            out = config.CAPTURE_DIR / new_capture_id()
            out.mkdir(parents=True, exist_ok=True)
            before = det.baseline_frame.copy()
            cv2.imwrite(str(out / "before.jpg"), before)
            cv2.imwrite(str(out / "after.jpg"), after)
            log(f"촬영 → {out.name}  Vision 분석 시작")
            snap = getattr(comparer, "track_snapshot", lambda: None)()
            track_snap = (out, snap)
        status = "이름표를 적용해 다시 분석 중..." if relabel else "Vision 분석 중..."
        cid, t0 = out.name, time.monotonic()

        def job():
            r = comparer.compare(before, after, cid)
            r["latency_sec"] = round(time.monotonic() - t0, 2)
            if metrics is not None:
                r["detector"] = vars(metrics)
            if relabel:
                r["user_labeled"] = True
            return r

        pending = (pool.submit(job), after, out)

    def restore_tracks(out):
        """이 촬영을 분석하기 전 트랙 상태로 되돌림 (다시 분석 / n 거절 / r 다시하기)."""
        if track_snap is not None and track_snap[0] == out and hasattr(comparer, "track_restore"):
            comparer.track_restore(track_snap[1])

    def finalize(result, after_frame, out, decision):
        """결정(confirm/reject) 시점에 결과 저장·분석 로그·DB 후보 기록 → 반영 또는 거절."""
        nonlocal status
        save_json(out / "result.json", {**result, "decision": decision})
        log_capture(alog, comparer, result, cv2.imread(str(out / "before.jpg")), after_frame)
        if sync is not None:
            sync.record(result, decision)   # DB: 후보 확인(재료 매핑)만. 원장에는 반영(apply) 때 씀. 거절이면 객체 목록 그대로
            n_wait = sync.outbox_count() if hasattr(sync, "outbox_count") else 0
            if n_wait:
                log(f"DB 저장 대기 중 {n_wait}건 (연결되면 다음 촬영 때 다시 보냄, 또는 python tools/flush_outbox.py)")
        if decision == "confirm":
            apply(result, after_frame)
            return
        restore_tracks(out)              # 거절한 결과가 다음 비교에 남지 않게
        status = "거절함 (n) — DB 미반영, 기준 화면 유지" + (". 다시 찍으려면 r" if manual else "")
        log("결과 거절 → DB 미반영, 재고·기준 화면 유지")
        if alog is not None:
            alog.note(f"{result['capture_id']} 결과 거절 → 재고·기준 화면 유지")
        if sync is not None:
            sync.decide(result, "reject")   # DB: 원장에 쓰지 않음

    def decide(key):
        """결과 화면에서 y(맞음·반영) / n(불확실·거절)."""
        nonlocal awaiting
        result, after_frame, out = awaiting
        awaiting = None
        finalize(result, after_frame, out, "confirm" if key == ord("y") else "reject")

    def retake(frame):
        """r: 다시 찍기 — 결과를 기다리는 중이면 그 결과는 버리고(DB 미반영, 기준 화면 유지) 지금 화면을 다시 촬영·분석.
        결과가 없을 때도 문이 닫혀 있으면 지금 화면을 바로 촬영. 분석 중이거나 문이 열려 있으면 하지 않음."""
        nonlocal awaiting, status, live_boxes
        if pending is not None:
            status = "분석 중 — 끝난 뒤 r 을 누르세요"
            return
        if door is not None and door.state != "closed":
            status = "다시 찍기 안 함 — 문이 닫혀 있을 때 r 을 누르세요"
            log("다시 찍기(r) 안 함: 문이 닫혀 있지 않음")
            return
        if awaiting is not None:
            result, _, out = awaiting
            awaiting = None
            save_json(out / "result.json", {**result, "decision": "retake"})
            restore_tracks(out)          # 버린 결과가 다음 비교에 남지 않게
            log(f"다시 찍기(r) → {result['capture_id']} 결과 버림 (DB 미반영, 기준 화면 유지)")
            if alog is not None:
                alog.note(f"{result['capture_id']} 다시 찍기 → 결과 버림 (DB 미반영)")
        else:
            log("다시 찍기(r) → 지금 화면 촬영")
        live_boxes = None
        start_vision(frame.copy())

    def empty_baseline():
        """e: 기준(before) 화면을 학습한 빈 냉장고 사진(state/closed_scene.jpg)으로 바꿈.
        냉장고를 비우지 않고도 지금 들어 있는 식재료 전부를 '넣음'으로 셀 수 있음 (다음 문 닫힘 또는 r 로 촬영).
        화면 안 재고는 비우지만 재인식 트랙(냉장고 안 물체 기억)은 그대로 둠 → 이미 있던 Unknown 을 '처음 들어옴'으로
        다시 묻지 않음 (12/16). 등록 이름표·갤러리도 그대로."""
        nonlocal inventory, status, live_boxes
        if pending is not None or awaiting is not None:
            status = "기준 바꾸기 안 함 — 분석 중이거나 결과(y / n)를 아직 정하지 않음"
            log("e(기준=빈 냉장고) 안 함: 분석 중이거나 결과를 아직 정하지 않음 (먼저 y / n)")
            return
        if door is None:
            status = "기준 바꾸기 안 함 — 빈 냉장고 학습(closed_scene)이 없음"
            log("e(기준=빈 냉장고) 안 함: 문 닫힘 배경 학습이 없음 (python tools/learn_closed_scene.py)")
            return
        empty = door.ref.image.copy()
        det.set_baseline(empty)
        cv2.imwrite(str(config.CAPTURE_DIR / "baseline.jpg"), empty)
        inventory = {}
        save_json(config.CAPTURE_DIR / "inventory.json", inventory)
        live_boxes = None
        status = "기준 = 빈 냉장고 — 문을 닫거나 r 을 누르면 지금 들어 있는 식재료를 모두 '넣음'으로 촬영"
        log("e → 기준(before) 화면을 빈 냉장고(학습 사진)로 바꿈, 화면 재고 비움 (냉장고 안 물체 기억은 유지). "
            "문을 열었다 닫거나 r 을 누르면 지금 식재료 전부를 넣음으로 분석 (DB 재고는 y 로만 바뀜)")
        if alog is not None:
            alog.note("e: 기준 화면 = 빈 냉장고 (학습 사진) — 다음 촬영은 들어 있는 식재료 전부를 넣음으로 셈")

    def click_box(i):
        """결과 화면에서 누른 상자 → 입력 창: 이름 저장(기억 후 같은 사진 다시 분석) / 물체 아님(이 상자만 결과에서 뺌)."""
        nonlocal awaiting, status
        result, after_frame, out = awaiting
        reg = (result.get("boxes") or [])[i]
        where = {"added": "넣은", "removed": "꺼낸", "kept": "그대로 있는", "moved": "옮긴"}[reg["change"]]
        unknown = reg["item_id"] is None
        kind, text = keyboard_ui.ask_box(
            UNKNOWN_ASK if unknown else f"{reg['name']} 상자",
            (f"{UNKNOWN_ASK}\n({where} 물체, 점수 {reg['conf']:.2f})\n\n" if unknown
             else f"{where} 물체: {reg['name']} (점수 {reg['conf']:.2f})\n\n")
            + "• 이름 저장 (Enter): 이 물체 이름을 기억하고 같은 사진을 다시 분석\n"
              "• 물체 아님 (Delete): 이 상자만 결과에서 뺌 (DB 에도 반영 안 됨)\n"
              "• 닫기 (Esc): 아무것도 하지 않음",
            initial="" if reg["item_id"] is None else reg["name"])
        frame = after_frame if reg["side"] == "after" else cv2.imread(str(out / "before.jpg"))
        if kind == "dismiss":
            if not hasattr(comparer, "dismiss_box"):
                log("이 인식 엔진은 상자 취소를 지원하지 않습니다 (YOLO 엔진만)")
                return
            new = comparer.dismiss_box(out.name, reg["box"], cv2.imread(str(out / "before.jpg")), after_frame,
                                       result.get("hand_or_open_door_visible", False))
            for k in ("latency_sec", "detector", "user_labeled"):
                if k in result:
                    new[k] = result[k]
            awaiting = (new, after_frame, out)
            status = f"취소함: {reg['name']} ({where}) → 결과: {summarize(new)}"
            log(f"물체 아님 → 상자 취소: {reg['name']} ({where}, 점수 {reg['conf']:.2f}) → 결과: {summarize(new)}")
            if alog is not None:
                alog.note(f"{out.name} 사용자가 '물체 아님'으로 취소: {reg['name']} ({where})")
        elif kind == "name":
            if not hasattr(comparer, "learn_label"):
                log("이 인식 엔진은 이름 기억을 지원하지 않습니다 (YOLO 엔진만)")
                return
            k = comparer.learn_label(text, frame, reg["box"])
            log(f"기억함: {reg['name']} ({where}) → {config.ITEMS[k]['name']} ({k}) → 이름표를 적용해 다시 분석")
            awaiting = None
            start_vision(after_frame, out=out)

    def screen(live):
        """시험 화면: 맨 위 = 단축키 안내, 둘째 줄 = 지금 단계, 셋째 줄 = 최근 상태. 분석·결과 단계는 화면 고정."""
        nonlocal hit_area
        hit_area, boxes, footer = None, [], None
        if pending is not None:
            img, stage, color = pending[1], "VISION RUNNING — 화면 고정, 분석 중", (0, 200, 255)
            footer = "분석이 끝날 때까지 기다려 주세요"
        elif awaiting is not None:
            res, img, _ = awaiting
            boxes = result_ui_boxes(res.get("boxes") or [])
            stage, color = "결과 확인 — y: 맞음·DB 반영 / n: 불확실·DB 미반영", (0, 220, 255)
            n_unk = sum(1 for b in res.get("boxes") or [] if b["item_id"] is None)
            if n_unk:
                footer = f"Unknown {n_unk}개 — {UNKNOWN_ASK} 상자를 클릭해 이름을 입력하세요 (물체가 아니면 '물체 아님')"
            elif boxes:
                footer = "상자 클릭: 이름 고치기 또는 '물체 아님'으로 그 상자만 취소"
        else:
            door_text = door.status_text() if door is not None else ""
            if door is not None and door.state == "closed":
                img, stage, color = live, f"{door_text} — 식재료를 바꾸려면 문을 여세요", (80, 220, 80)
            elif door is not None:
                img, stage, color = live, f"{door_text} — 식재료를 넣거나 뺀 뒤 문을 닫으면 자동 촬영", (0, 200, 255)
            else:
                img, stage, color = live, "실시간 화면", (80, 220, 80)
            if live_on and (door is None or door.state == "closed"):
                if live_boxes is not None and live_boxes[0] == live.shape[:2]:
                    boxes = live_boxes[1]
                footer = f"상자 = 실시간 인식 (참고용, {config.LIVE_DETECT_INTERVAL:g}초마다). 재고 반영은 문 닫힘 촬영 → y"
        header = [(KEYS_LINE, (120, 255, 120), 18), ("상태: " + stage, color, 20), (status[:90], (240, 240, 240), 18)]
        view, transform = keyboard_ui.render(img, header, footer, boxes)
        if awaiting is not None:
            hit_area = (awaiting[0].get("boxes") or [], transform)
        return view

    def on_mouse(event, x, y, flags, param):
        nonlocal click
        if event == cv2.EVENT_LBUTTONDOWN:
            click = (x, y)

    def show(view):
        nonlocal mouse_ready
        cv2.imshow(WINDOW, view)
        if not mouse_ready:
            cv2.setMouseCallback(WINDOW, on_mouse)
            mouse_ready = True

    def capture_at_end():
        """영상이 (분석 구간) 끝날 때까지 촬영이 한 번도 없었으면 마지막 분석 프레임으로 촬영."""
        if (is_file and config.CAPTURE_AT_VIDEO_END and not captured_any and not user_quit
                and pending is None and last_frame is not None):
            log("영상이 끝날 때까지 문 닫힘이 감지되지 않아 마지막 화면으로 촬영합니다")
            ev = det.force_capture(last_frame, t)
            start_vision(ev.frame, ev.metrics)

    while True:
        ok, frame = cap.read()
        if not ok:
            if is_file and args.loop:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                pos = 0
                continue
            break
        frame = rotate(frame, rotation)
        pos += 1                 # 영상 안에서의 위치 (반복 재생 시 되감김)
        frame_idx += 1           # 전체 진행 프레임 수 (시각 계산용, 되감기지 않음)

        # 앞(로고·카메라 노출 안정) / 뒤(로고) 구간: 화면에만 보여주고 분석하지 않음
        in_tail = bool(stop_at) and pos > stop_at
        if pos <= warmup or in_tail:
            if in_tail and not args.loop:
                capture_at_end()
            if not args.no_window:
                show(screen(frame) if manual else draw_overlay(frame, det, status))
                if (cv2.waitKey(delay) & 0xFF) in (ord("q"), 27):
                    user_quit = True
                    break
            continue
        last_frame = frame
        t = frame_idx / fps if is_file else time.monotonic()
        if door is not None and tuple(frame.shape[1::-1]) != tuple(door.ref.size):
            sys.exit(f"카메라 화면 크기({frame.shape[1]}x{frame.shape[0]})가 문 닫힘 배경 학습 때"
                     f"({door.ref.size[0]}x{door.ref.size[1]})와 다릅니다 (회전·해상도 변경). "
                     "python tools/learn_closed_scene.py 로 다시 학습하세요")
        if door is None and det.baseline_frame is None:
            det.set_baseline(frame)
            cv2.imwrite(str(config.CAPTURE_DIR / "baseline.jpg"), frame)
            log("기준 화면 저장 (captures/baseline.jpg)")

        event = None if manual else det.update(frame, t)     # 시험 모드: 문 닫힘 배경 비교 (아래)
        busy = pending is not None or awaiting is not None
        dev = door.update(frame, t) if door is not None else None
        if dev is not None and dev.kind == "baseline":
            det.set_baseline(dev.frame)
            door.set_last_closed(dev.frame)
            cv2.imwrite(str(config.CAPTURE_DIR / "baseline.jpg"), dev.frame)
            log(f"문 닫힘 확인 → 지금 화면을 기준(before)으로 저장 (배경 일치 {dev.score:.2f}, captures/baseline.jpg). "
                "식재료를 넣거나 뺀 뒤 문을 닫으면 자동 촬영")
            status = "준비됨 — 식재료를 넣거나 뺀 뒤 문을 닫으면 자동 촬영"
        elif dev is not None and busy:
            log("문 닫힘 감지됐지만 이전 결과를 아직 결정하지 않아 촬영 안 함 (y / n 을 누르거나 r 로 다시 찍기)")
            status = "촬영 안 함 — 먼저 y / n 을 누르거나 r 로 다시 찍기"
        elif dev is not None:
            from detector import _changed_ratio, _prep
            changed = _changed_ratio(_prep(dev.frame), _prep(det.baseline_frame))
            if changed < config.CLOSED_NO_CHANGE_RATIO:
                log(f"문 닫힘 감지 (배경 일치 {dev.score:.2f}) → 기준 화면과 거의 같음 (바뀐 픽셀 {changed:.4f}), 분석 생략")
                status = "문 닫힘 — 변화 없음 (분석 생략)"
                if alog is not None:
                    alog.note(f"문 닫힘 감지 → 장면 변화 거의 없음 (바뀐 픽셀 {changed:.4f}), 분석 생략")
            else:
                log(f"문 닫힘 감지 (배경 일치 {dev.score:.2f}, 바뀐 픽셀 {changed:.3f}) → 화면 고정, Vision 분석")
                live_boxes = None
                start_vision(dev.frame)
        if event and not busy:
            if event.kind == "no_change":
                log("문 닫힘 감지 → 장면 변화 거의 없음, API 호출 생략")
                status = "no change (API skipped)"
                if alog is not None:
                    alog.note(f"문 닫힘 감지 → 장면 변화 거의 없음 (바뀐 픽셀 {event.metrics.scene_change:.3f}), 분석 생략")
                if hasattr(comparer, "on_no_change"):
                    comparer.on_no_change()
            else:
                log("문 닫힘 감지")
                start_vision(event.frame, event.metrics)
        elif event and busy:
            log("문 닫힘 감지됐지만 이전 분석이 끝나지 않아 무시")

        # DB 알림: 재고보다 많이 빼는 결과·g 단위 재고만 있음·요청 키 충돌 → 원장에 쓰지 않고 확인 필요
        #          (state/vision_review.jsonl 에 남음). 재료 목록(public.ingredients)에 없는 품목 → DB 에 저장하지 않음
        for a in (sync.pop_alerts() if hasattr(sync, "pop_alerts") else []):
            if a.get("type") == "unmapped":
                names = ", ".join(f"{u['name']} {u['quantity']}개" for u in a["items"])
                log(f"재료 목록에 없음 → DB 에 저장 안 함: {names} ({a['capture_id']}). "
                    f"public.ingredients 에 같은 이름·대표코드가 있거나, Unknown 상자에 이름을 직접 입력해야 기록됩니다")
                status = f"재료 목록에 없음 → DB 저장 안 함: {names}"
                if alog is not None:
                    alog.note(f"DB: 재료 목록에 없음 → 저장 안 함: {names} ({a['capture_id']})", "warn")
                continue
            what = "요청 키 충돌" if a.get("type") == "conflict" else "재고 불일치"
            log(f"확인 필요 (DB {what}): {a.get('ingredient_id') or a.get('name')} {a['delta_qty']:+d} — 원장에 반영하지 않음 "
                f"({a['reason']}). 앱에서 재고를 확인해 주세요 (기록: {config.VISION_REVIEW_FILE.name})")
            status = f"DB 확인 필요 ({what}): {a.get('ingredient_id') or a.get('name')} {a['delta_qty']:+d} — DB 미반영"
            if alog is not None:
                alog.note(f"DB 확인 필요 ({what}): {a.get('ingredient_id') or a.get('name')} {a['delta_qty']:+d} — 원장에 반영하지 않음 "
                          f"({a['reason']})", "warn")

        # Vision 결과 수신
        if pending and pending[0].done():
            fut, after_frame, out = pending
            pending = None
            try:
                result = fut.result()
            except Exception as e:  # API 실패 → 폴백은 서버 쪽에서 저장된 JSON 사용
                log(f"Vision 실패: {e}")
                status = "Vision 실패 (터미널 확인)"
                if alog is not None:
                    alog.note(f"{out.name} Vision 분석 실패: {type(e).__name__}", "error")
            else:
                log(f"결과: {summarize(result)}  ({result['latency_sec']}초)")
                if args.no_window or not (manual or result["needs_confirmation"]):
                    finalize(result, after_frame, out, "confirm")
                else:
                    awaiting = (result, after_frame, out)
                    status = "결과: " + summarize(result)
                    n_unk = sum(1 for b in result.get("boxes") or [] if b["item_id"] is None)
                    log("결과 확인 → 창에서 y(맞음·DB 반영) / n(불확실·DB 미반영)"
                        + (f". Unknown {n_unk}개 — {UNKNOWN_ASK} (상자를 클릭해 이름 입력)" if n_unk else "")
                        + (". 상자를 클릭하면 이름 고치기 또는 '물체 아님' 취소" if result.get("boxes") else ""))

        # 실시간 상자 (시험 모드): 분석·결과 확인 중이 아닐 때만, 한 번에 하나씩 (분석과 같은 스레드에서 차례로 실행)
        if live_on:
            if live_job is not None and live_job[0].done():
                fut, shape = live_job
                live_job = None
                try:
                    found = fut.result()[0]
                except Exception as e:
                    live_on, live_boxes = False, None
                    log(f"실시간 인식 실패 → 실시간 상자 표시 끔: {type(e).__name__}: {e}")
                else:
                    if pending is None and awaiting is None:
                        live_boxes = (shape, live_ui_boxes(found))
            now = time.monotonic()
            if (live_on and live_job is None and pending is None and awaiting is None
                    and (door is None or door.state == "closed")
                    and now - live_t >= config.LIVE_DETECT_INTERVAL):
                live_t = now
                live_job = (pool.submit(comparer.detect_frame, frame.copy(), "live"), frame.shape[:2])

        if not args.no_window:
            show(screen(frame) if manual else draw_overlay(frame, det, status))
            key = cv2.waitKey(delay) & 0xFF
            if key in (ord("q"), 27):
                user_quit = True
                break
            busy = pending is not None or awaiting is not None
            if click is not None:
                (cx, cy), click = click, None
                if awaiting is not None and hit_area:
                    i = keyboard_ui.hit(hit_area[0], cx, cy, hit_area[1])
                    if i is not None:
                        click_box(i)
                        continue
            if awaiting is not None and key in (ord("y"), ord("n")):
                decide(key)
            elif manual and key == ord("r"):
                retake(frame)
            elif manual and key == ord("e"):
                empty_baseline()

    # 영상 파일이 끝날 때까지 문 닫힘이 한 번도 감지되지 않았으면 마지막 화면으로 촬영
    if not captured_any:
        capture_at_end()
        if captured_any and not args.no_window:
            cv2.imshow(WINDOW, draw_overlay(last_frame, det, "video ended - analyzing last frame..."))
            cv2.waitKey(1)

    # 파일이 끝났는데 분석이 남아 있으면 기다렸다가 처리
    if pending:
        fut, after_frame, out = pending
        try:
            result = fut.result()
            log(f"결과: {summarize(result)}  ({result['latency_sec']}초)")
            if not args.no_window:
                result = ask_unknown_labels(comparer, result, cv2.imread(str(out / "before.jpg")),
                                            after_frame, out.name, show=True)
            finalize(result, after_frame, out, "confirm")
        except Exception as e:
            log(f"Vision 실패: {e}")
            status = "Vision 실패 (터미널 확인)"

    # 영상 파일이 끝나도 창을 바로 닫지 않고 마지막 화면 + 결과를 보여줌
    if is_file and not args.no_window and not user_quit and last_frame is not None:
        log("영상 끝. 창에서 q 또는 ESC 를 누르면 종료합니다.")
        view = draw_overlay(last_frame, det, "END  " + status + "  (q: quit)")
        while True:
            cv2.imshow(WINDOW, view)
            key = cv2.waitKey(100) & 0xFF
            if key in (ord("q"), 27) or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
    cap.release()
    cv2.destroyAllWindows()
    pool.shutdown()
    if sync is not None:
        sync.close()            # 보내는 중인 작업이 끝날 때까지 기다림
    if inventory is None:
        log("종료. 인식에 성공한 촬영이 없어 재고를 만들지 못했습니다.")
    else:
        log(f"종료. 최종 재고: {stock_text(inventory)}")
    if alog is not None:
        alog.note("종료. " + (f"최종 재고: {stock_text(inventory)}" if inventory is not None else "재고 없음")
                  + f" (촬영 기록 {alog.count}건)")
        log(f"분석 로그 저장: {alog.path}  (촬영 {alog.count}건)")


def main() -> None:
    p = argparse.ArgumentParser(description="Vision AI 냉장고 영상 인식")
    p.add_argument("--source", default=config.DEFAULT_SOURCE,
                   help=f"카메라 번호(0,1,..) 또는 영상 파일 경로 (기본: config.DEFAULT_SOURCE = {config.DEFAULT_SOURCE})")
    p.add_argument("--engine", choices=["yolo", "openai", "mock"], default=config.VISION_ENGINE,
                   help=f"인식 엔진 (기본: {config.VISION_ENGINE}, config.VISION_ENGINE)")
    p.add_argument("--mock", action="store_true", help="--engine mock 과 같음 (가짜 인식 결과)")
    p.add_argument("--no-window", action="store_true", help="화면 창 없이 실행 (확인 필요 결과도 자동 반영)")
    p.add_argument("--manual", action="store_true",
                   help="키보드 시험 모드 (카메라는 기본). c = 문 닫힘(촬영), y = 맞음·DB 반영, n = 불확실·DB 미반영, "
                        "r = 다시하기, b = 기준 화면, q = 종료. 영상 파일에서도 키보드로 촬영할 때")
    p.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=None,
                   help="카메라 화면 회전(시계 방향). 없으면 지난번 t 키로 돌린 값을 씀")
    p.add_argument("--auto", action="store_true",
                   help="자동 문 닫힘 감지 (움직임이 멈추면 촬영). 영상 파일은 기본으로 자동")
    p.add_argument("--loop", action="store_true", help="영상 파일을 반복 재생")
    p.add_argument("--no-sync", action="store_true", help="재고 이벤트를 보내지 않음 (KINI A API / LG_KINI DB)")
    p.add_argument("--no-analysis-log", action="store_true",
                   help="시연용 분석 로그(logs/analysis_*.html)를 만들지 않음")
    p.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="사진 2장만 비교")
    p.add_argument("--reset-reid", action="store_true",
                   help="데모 초기화: 냉장고 안 물체 목록(state/tracks.json)을 비움 (등록 갤러리는 남김). 단독으로 쓰면 비우고 끝냄")
    p.add_argument("--reset-demo", action="store_true",
                   help="재인식 트랙 비움 (--reset-reid 와 같음). DB 는 바꾸지 않음 — LG_KINI 에는 DB 초기화 함수가 없음. "
                        "단독으로 쓰면 비우고 끝냄")
    args = p.parse_args()
    if args.manual and args.auto:
        p.error("--manual 과 --auto 는 함께 쓸 수 없습니다")
    if args.manual and args.no_window:
        p.error("--manual 은 키보드 입력을 받는 창이 필요합니다 (--no-window 와 함께 쓸 수 없음)")
    if args.reset_demo:
        log("DB 는 바꾸지 않음 — LG_KINI 재고 원장에는 초기화가 없고 Vision 은 자동으로 재고를 맞추지 않음 "
            "(시작 재고는 앱에서 고침). 재인식 트랙만 비웁니다")
        args.reset_reid = True
    if args.reset_reid:
        from reid.tracks import TrackStore
        TrackStore(config.REID_STATE_FILE).reset()
        log(f"재인식 트랙 초기화: {config.REID_STATE_FILE}")
        if all(a in ("--reset-reid", "--reset-demo") for a in sys.argv[1:]):     # 초기화만 하고 끝냄
            return
    if args.mock:
        args.engine = "mock"
    if args.compare:
        run_compare(args)
    else:
        run_stream(args)


if __name__ == "__main__":
    main()
