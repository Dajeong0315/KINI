"""시험 화면 도우미: 한글 글자 그리기, Unknown 상자 클릭 판정, 이름 입력 창.

- OpenCV(putText)는 한글을 못 그려서 Pillow + 맑은 고딕으로 그림 (글꼴이 없으면 영문 OpenCV 글자로 대신).
- 이름 입력은 터미널(input) 대신 Python 안의 작은 입력 창(tkinter)으로 받음.
  터미널 입력을 기다리는 동안 영상 창이 멈춰 '응답 없음'이 뜨던 문제를 없앰 (입력 창이 열려 있는 동안에도
  Windows 메시지를 처리하므로 영상 창이 응답 없음으로 바뀌지 않음).
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

VIEW_WIDTH = 960
_FONT_CANDIDATES = [Path(r"C:\Windows\Fonts\malgun.ttf"), Path(r"C:\Windows\Fonts\malgunbd.ttf"),
                    Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf"),
                    Path("/System/Library/Fonts/AppleSDGothicNeo.ttc")]
_fonts: dict = {}
_tk_root = None


def _font(size: int):
    if size not in _fonts:
        _fonts[size] = None
        try:
            from PIL import ImageFont
            for p in _FONT_CANDIDATES:
                if p.exists():
                    _fonts[size] = ImageFont.truetype(str(p), size)
                    break
        except Exception:       # Pillow 가 없거나 글꼴을 못 읽으면 영문 글자로 대신
            _fonts[size] = None
    return _fonts[size]


def draw_texts(view, items) -> np.ndarray:
    """items: [(x, y, 글자, (B,G,R), 크기)] 를 한 번에 그림 (y 는 글자 윗변)."""
    if not items:
        return view
    if _font(20) is None:
        for x, y, text, color, size in items:
            cv2.putText(view, text.encode("ascii", "replace").decode(), (int(x), int(y + size * 0.8)),
                        cv2.FONT_HERSHEY_SIMPLEX, size / 32, color, 2, cv2.LINE_AA)
        return view
    from PIL import Image, ImageDraw
    img = Image.fromarray(view)          # BGR 배열 그대로 → 색도 (B,G,R) 순서로 주면 맞게 나옴
    d = ImageDraw.Draw(img)
    for x, y, text, color, size in items:
        d.text((int(x), int(y)), text, font=_font(size), fill=tuple(int(c) for c in color))
    return np.asarray(img).copy()


def screen_height() -> int:
    """모니터 높이(px). 창 제목줄·작업 표시줄 몫을 빼고 쓰기 위해. 알 수 없으면 900."""
    global _screen_h
    if _screen_h is None:
        _screen_h = 900
        try:
            import ctypes
            h = int(ctypes.windll.user32.GetSystemMetrics(1))
            if h > 0:
                _screen_h = h
        except Exception:
            pass
    return _screen_h


_screen_h = None


def fit_scale(w: int, h: int, extra_h: int = 0) -> float:
    """카메라 화면 전체가 모니터 안에 들어가는 배율 (가로 VIEW_WIDTH 이하, 세로 = 모니터 높이 - 글자 띠 - 여유)."""
    max_h = max(240, screen_height() - 110 - extra_h)
    return min(VIEW_WIDTH / w, max_h / h)


def render(img, header: list, footer: str | None = None, boxes: list | None = None):
    """시험 화면 1장. 위 = header 줄들 [(글자, 색[, 크기])] 띠, 가운데 = 카메라 화면 전체(모니터에 맞춰 줄임, 세로로 긴
    회전 화면은 가운데 정렬), 아래 = footer 띠. boxes = [{box, label, color, fill}] (원본 좌표).
    돌려주는 값: (화면, (배율, x 오프셋, y 오프셋)) — 원본 좌표 → 화면 좌표 = 원본 × 배율 + 오프셋."""
    top = 12 + 30 * len(header)
    bottom = 36 if footer else 0
    h0, w0 = img.shape[:2]
    scale = fit_scale(w0, h0, top + bottom)
    iw, ih = max(1, int(w0 * scale)), max(1, int(h0 * scale))
    pic = cv2.resize(img, (iw, ih))
    texts = []
    for b in boxes or []:
        x1, y1, x2, y2 = (int(v * scale) for v in b["box"])
        if b.get("fill"):            # 화면 전체만 한 상자도 알아보게 반투명으로 칠함
            tint = pic.copy()
            cv2.rectangle(tint, (x1, y1), (x2, y2), b["color"], -1)
            pic = cv2.addWeighted(tint, 0.22, pic, 0.78, 0)
        cv2.rectangle(pic, (x1, y1), (x2, y2), b["color"], 3)
    ox = (VIEW_WIDTH - iw) // 2
    view = np.zeros((top + ih + bottom, VIEW_WIDTH, 3), np.uint8)
    view[top:top + ih, ox:ox + iw] = pic
    for b in boxes or []:
        if b.get("label"):
            texts.append((ox + int(b["box"][0] * scale) + 6, top + int(b["box"][1] * scale) + 6, b["label"], b["color"], 18))
    for i, line in enumerate(header):           # (글자, 색) 또는 (글자, 색, 크기)
        text, color, size = (*line, 20)[:3]
        texts.append((12, 8 + 30 * i, text, color, size))
    if footer:
        hv = view.shape[0]
        cv2.rectangle(view, (0, hv - bottom), (VIEW_WIDTH, hv), (40, 40, 40), -1)
        texts.append((12, hv - 31, footer, (120, 255, 120), 18))
    return draw_texts(view, texts), (scale, ox, top)


def hit(regions: list, x: int, y: int, transform):
    """화면 좌표 (x, y) 를 누른 Unknown 상자 번호 (여러 개면 가장 작은 상자). 없으면 None.
    transform: render 가 돌려준 (배율, x 오프셋, y 오프셋)."""
    scale, dx, dy = transform
    ox, oy = (x - dx) / scale, (y - dy) / scale
    inside = [(i, (r["box"][2] - r["box"][0]) * (r["box"][3] - r["box"][1])) for i, r in enumerate(regions)
              if r["box"][0] <= ox <= r["box"][2] and r["box"][1] <= oy <= r["box"][3]]
    return min(inside, key=lambda t: t[1])[0] if inside else None


def ask_name(title: str, prompt: str) -> str | None:
    """작은 입력 창으로 이름을 받음 (한글 입력 가능). 취소·빈칸이면 None."""
    global _tk_root
    try:
        import tkinter as tk
        from tkinter import simpledialog
        if _tk_root is None:
            _tk_root = tk.Tk()
            _tk_root.withdraw()
        _tk_root.attributes("-topmost", True)
        text = simpledialog.askstring(title, prompt, parent=_tk_root)
        _tk_root.update()
    except Exception as e:      # tkinter 가 없는 환경
        print(f"[경고] 이름 입력 창을 열 수 없습니다: {type(e).__name__}")
        return None
    text = (text or "").strip()
    return text or None


def ask_box(title: str, prompt: str, initial: str = "") -> tuple[str | None, str | None]:
    """결과 화면에서 누른 상자에 대해: 이름 입력 / 물체 아님(취소) / 닫기.
    돌려주는 값: ("name", 이름) · ("dismiss", None) · (None, None)."""
    global _tk_root
    try:
        import tkinter as tk
        if _tk_root is None:
            _tk_root = tk.Tk()
            _tk_root.withdraw()
        answer = [None, None]
        win = tk.Toplevel(_tk_root)
        win.title(title)
        win.attributes("-topmost", True)
        win.resizable(False, False)
        tk.Label(win, text=prompt, justify="left", padx=12, pady=8).pack(anchor="w")
        entry = tk.Entry(win, width=32)
        entry.insert(0, initial)
        entry.pack(padx=12, fill="x")
        row = tk.Frame(win, pady=10)
        row.pack()

        def done(kind):
            text = entry.get().strip()
            if kind == "name" and not text:
                return                      # 빈 이름으로는 확인하지 않음
            answer[:] = [kind, text if kind == "name" else None]
            win.destroy()

        tk.Button(row, text="이름 저장", width=10, command=lambda: done("name")).pack(side="left", padx=4)
        tk.Button(row, text="물체 아님 (취소)", width=14, fg="#b00000", command=lambda: done("dismiss")).pack(side="left", padx=4)
        tk.Button(row, text="닫기", width=8, command=win.destroy).pack(side="left", padx=4)
        win.bind("<Return>", lambda e: done("name"))
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Delete>", lambda e: done("dismiss"))
        win.after(50, lambda: (win.lift(), win.focus_force(), entry.focus_set(), entry.select_range(0, "end")))
        win.grab_set()
        _tk_root.wait_window(win)
        _tk_root.update()
    except Exception as e:      # tkinter 가 없는 환경
        print(f"[경고] 입력 창을 열 수 없습니다: {type(e).__name__}")
        return None, None
    return answer[0], answer[1]
