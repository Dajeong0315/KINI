"""시연용 분석 로그 — 실행 1회 = HTML 파일 1개 (config.ANALYSIS_LOG_DIR/analysis_<시작 시각>.html).

촬영(문 닫힘)마다 항목 1개를 파일 끝에 이어 붙입니다.
  - 문 닫힘 이후 고내 사진(after) 위에 객체 상자 + 라벨(한글 이름·영문 id·점수)
      초록 = 그대로 있음 / 파랑 = 새로 들어옴 / 빨강 점선 = 꺼냄(기준 사진에만 있던 자리) / 주황 = Unknown
  - 기준 사진(before)과 상자 (접어 둠), 추가·제거 요약, 확인 필요 사유, 반영 후 재고, 상자 표
사진은 base64 로 파일 안에 넣어 이 파일 하나만 열면 됩니다. 상자·글자는 SVG 로 그려 한글이 깨지지 않습니다
(OpenCV 는 한글을 못 그림). 파일을 이어 쓰기만 하므로 프로그램이 도중에 멈춰도 그때까지의 기록은 남습니다.

상자 형식은 vision.YoloComparer.last_compare_boxes 와 같음: {"before": [[품목번호, 점수, (x1,y1,x2,y2), ...]], "after": [...]}
품목번호 -1 = Unknown.
"""
from __future__ import annotations

import base64
import html
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

import config

UNKNOWN = -1
MATCH_IOU = 0.5                 # 같은 자리로 보는 기준 (vision.YoloComparer._match 와 같음)
COLORS = {"kept": "#1f9d55", "added": "#1d6fe0", "removed": "#d62828", "unknown": "#f08c00"}
STATUS_TEXT = {"kept": "그대로", "added": "새로 들어옴", "removed": "꺼냄", "unknown": "Unknown"}

_HEAD = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
 body{{font-family:"Malgun Gothic","Apple SD Gothic Neo",system-ui,sans-serif;margin:0;padding:24px;background:#f4f5f7;color:#1c1e21}}
 h1{{font-size:22px;margin:0 0 4px}} .meta{{color:#555;font-size:13px;margin-bottom:18px}}
 .legend span{{display:inline-block;margin-right:14px;font-size:13px}} .legend i{{display:inline-block;width:12px;height:12px;margin-right:5px;vertical-align:-1px;border-radius:2px}}
 section{{background:#fff;border-radius:10px;padding:16px 18px;margin:16px 0;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
 section h2{{font-size:17px;margin:0 0 6px}} .sub{{color:#666;font-size:13px}}
 .summary{{font-size:15px;margin:8px 0}} .warn{{color:#b45309;font-size:14px}} .note{{color:#444;font-size:14px}}
 figure{{margin:10px 0;max-width:100%}} .frame{{position:relative;line-height:0}}
 .frame img{{width:100%;display:block;border-radius:6px}}
 .frame svg{{position:absolute;left:0;top:0;width:100%;height:100%}} figcaption{{font-size:12px;color:#666;margin-top:4px}}
 table{{border-collapse:collapse;font-size:13px;margin-top:8px}} td,th{{border:1px solid #ddd;padding:3px 8px;text-align:left}}
 th{{background:#f0f2f5}} details{{margin-top:6px}} summary{{cursor:pointer;color:#1d6fe0;font-size:13px}}
 .event{{background:#fff;border-left:4px solid #999;padding:8px 14px;margin:10px 0;font-size:14px;border-radius:4px}}
 .event.warn{{border-color:#f08c00}} .event.error{{border-color:#d62828}}
</style></head><body>
<h1>{title}</h1>
<div class="meta">{meta}</div>
<div class="legend"><span><i style="background:{kept}"></i>그대로 있음</span><span><i style="background:{added}"></i>새로 들어옴</span><span><i style="background:{removed}"></i>꺼냄 (기준 사진 위치, 점선)</span><span><i style="background:{unknown}"></i>Unknown (목록에 없는 물체)</span></div>
"""


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _matched(box, others) -> bool:
    return any(_iou(box[2], o[2]) >= MATCH_IOU for o in others)


def classify_boxes(before: Sequence, after: Sequence) -> list[dict]:
    """after 상자는 그대로/새로 들어옴/Unknown, before 에만 있던 상자는 꺼냄."""
    out = []
    for b in after:
        status = "unknown" if b[0] == UNKNOWN else ("kept" if _matched(b, before) else "added")
        out.append({"cls": b[0], "score": float(b[1]), "xyxy": [float(v) for v in b[2]], "status": status, "side": "after"})
    for b in before:
        if b[0] != UNKNOWN and not _matched(b, after):
            out.append({"cls": b[0], "score": float(b[1]), "xyxy": [float(v) for v in b[2]], "status": "removed",
                        "side": "before"})
    return out


def _jpeg_b64(frame, width: int) -> tuple[str, float, int, int]:
    """(base64, 축소 배율, 폭, 높이)."""
    import cv2
    h, w = frame.shape[:2]
    scale = min(1.0, width / w)
    if scale < 1.0:
        frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(config.ANALYSIS_LOG_JPEG_QUALITY)])
    if not ok:
        raise ValueError("사진을 JPEG 로 바꾸지 못함")
    return base64.b64encode(buf.tobytes()).decode("ascii"), scale, frame.shape[1], frame.shape[0]


def _label(box: dict, name_of: Callable[[int], str]) -> str:
    if box["cls"] == UNKNOWN:
        return f"Unknown {box['score']:.2f}"
    head = "꺼냄 " if box["status"] == "removed" else "+ " if box["status"] == "added" else ""
    return f"{head}{name_of(box['cls'])} {box['score']:.2f}"


def _figure(frame, boxes: list[dict], name_of, caption: str) -> str:
    b64, scale, w, h = _jpeg_b64(frame, int(config.ANALYSIS_LOG_IMAGE_WIDTH))
    fs = max(12, round(w / 60))
    shapes = []
    for bx in boxes:
        x1, y1, x2, y2 = (v * scale for v in bx["xyxy"])
        color = COLORS[bx["status"]]
        dash = ' stroke-dasharray="8 5"' if bx["status"] == "removed" else ""
        raw = _label(bx, name_of)
        text = html.escape(raw)
        tw = sum(fs * (1.0 if ord(ch) > 0x1100 else 0.6) for ch in raw) + 8     # 한글은 영문보다 넓음
        tx = max(0.0, min(x1, w - tw))                                         # 라벨이 사진 밖으로 나가지 않게
        ty = y1 - fs - 4 if y1 - fs - 4 > 0 else y1 + 2
        shapes.append(
            f'<rect x="{x1:.1f}" y="{y1:.1f}" width="{x2 - x1:.1f}" height="{y2 - y1:.1f}" fill="none" '
            f'stroke="{color}" stroke-width="3"{dash}/>'
            f'<rect x="{tx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="{fs + 4}" fill="{color}" opacity="0.88" rx="3"/>'
            f'<text x="{tx + 4:.1f}" y="{ty + fs:.1f}" font-size="{fs}" fill="#fff" font-weight="600">{text}</text>')
    return (f'<figure><div class="frame"><img alt="{html.escape(caption)}" src="data:image/jpeg;base64,{b64}">'
            f'<svg viewBox="0 0 {w} {h}" preserveAspectRatio="none">{"".join(shapes)}</svg></div>'
            f'<figcaption>{html.escape(caption)}</figcaption></figure>')


class AnalysisLog:
    """main.py 가 만드는 시연 로그. 쓰기 실패는 프로그램을 멈추지 않고 log 로만 알림."""

    def __init__(self, run_info: dict | None = None, log: Callable[[str], None] = print,
                 directory: Path | None = None, item_ids: Sequence[str] | None = None) -> None:
        self.log = log
        self.started = datetime.now()
        directory = Path(directory or config.ANALYSIS_LOG_DIR)
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"analysis_{self.started.strftime('%Y%m%d-%H%M%S')}.html"
        self.count = 0
        self.item_ids = list(item_ids) if item_ids is not None else None
        title = f"냉장고 Vision 분석 로그 — {self.started.strftime('%Y-%m-%d %H:%M:%S')} 시작"
        meta = " · ".join(f"{html.escape(str(k))}: {html.escape(str(v))}" for k, v in (run_info or {}).items())
        self.path.write_text(_HEAD.format(title=html.escape(title), meta=meta, **COLORS), encoding="utf-8")
        self.log(f"분석 로그: {self.path}")

    def _name_of(self, c: int) -> str:
        ids = self.item_ids
        if ids is None:
            import recognition as vision                                   # 실행 중 추가된 품목(pkg_*, user_*)까지 보려면 최신 목록
            ids = vision.ITEM_IDS
        k = ids[c] if 0 <= c < len(ids) else str(c)
        name = config.ITEMS.get(k, {}).get("name", k)
        return name if name == k else f"{name}({k})"

    def _append(self, text: str) -> None:
        try:
            with self.path.open("a", encoding="utf-8") as fp:
                fp.write(text + "\n")
        except OSError as e:
            self.log(f"분석 로그 쓰기 실패: {type(e).__name__}")

    def note(self, text: str, level: str = "info") -> None:
        """촬영 외 사건 (변화 없음, 거절, DB 확인 필요 등)."""
        t = datetime.now().strftime("%H:%M:%S")
        self._append(f'<div class="event {level}"><b>{t}</b> {html.escape(text)}</div>')

    def add_capture(self, result: dict, before_frame, after_frame, boxes: dict | None = None,
                    stock: dict | None = None, slot_of: Callable | None = None) -> None:
        """촬영 1회. boxes 가 없으면(MOCK·OpenAI 엔진) 사진만 넣음."""
        try:
            self._append(self._capture_html(result, before_frame, after_frame, boxes, stock, slot_of))
            self.count += 1
        except Exception as e:  # noqa: BLE001 — 로그 때문에 시연이 멈추지 않게
            self.log(f"분석 로그 항목을 만들지 못함 ({result.get('capture_id')}): {type(e).__name__}: {e}")

    def _capture_html(self, result, before_frame, after_frame, boxes, stock, slot_of) -> str:
        cid = str(result.get("capture_id", ""))
        when = datetime.now().strftime("%H:%M:%S")
        name = lambda e: e.get("name") or config.ITEMS.get(e["item_id"], {}).get("name", e["item_id"])
        changes = [f"+ {name(e)} {e['quantity']}" + (f" ({', '.join(e['locations'])})" if e.get("locations") else "")
                   for e in result.get("added", [])]
        changes += [f"− {name(e)} {e['quantity']}" + (f" ({', '.join(e['locations'])})" if e.get("locations") else "")
                    for e in result.get("removed", [])]
        unk = result.get("unknown") or {}
        if unk and unk.get("after") != unk.get("before"):
            d = unk["after"] - unk["before"]
            changes.append(f"{'+' if d > 0 else '−'} Unknown {abs(d)}")
        parts = [f'<section id="{html.escape(cid)}"><h2>#{self.count + 1} · {when} · {html.escape(cid)}</h2>',
                 f'<div class="sub">엔진 {html.escape(str(result.get("source", "")))} · 분석 '
                 f'{html.escape(str(result.get("latency_sec", "-")))}초</div>',
                 f'<div class="summary"><b>재고 변화:</b> {html.escape(" / ".join(changes) or "변화 없음")}</div>']
        if result.get("needs_confirmation"):
            parts.append(f'<div class="warn">확인 필요: {html.escape(", ".join(result.get("confirmation_reasons", [])))}</div>')
        if result.get("note"):
            parts.append(f'<div class="note">{html.escape(str(result["note"]))}</div>')
        if boxes is not None:
            cls = classify_boxes(boxes.get("before", []), boxes.get("after", []))
            parts.append(_figure(after_frame, cls, self._name_of, "문 닫힘 이후 고내 사진 (after) — 객체 상자·라벨"))
            before_cls = [{"cls": b[0], "score": float(b[1]), "xyxy": [float(v) for v in b[2]],
                           "status": "unknown" if b[0] == UNKNOWN else "kept"} for b in boxes.get("before", [])]
            parts.append("<details><summary>기준 사진 (before) 과 상자 보기</summary>"
                         + _figure(before_frame, before_cls, self._name_of, "기준 사진 (before)") + "</details>")
            rows = []
            for bx in cls:
                slot = ""
                if slot_of is not None:
                    try:
                        slot = slot_of(bx["xyxy"], after_frame.shape)
                    except Exception:  # noqa: BLE001
                        slot = ""
                label = "Unknown" if bx["cls"] == UNKNOWN else self._name_of(bx["cls"])
                rows.append(f"<tr><td>{html.escape(label)}</td><td>{bx['score']:.2f}</td>"
                            f"<td style='color:{COLORS[bx['status']]}'>{STATUS_TEXT[bx['status']]}</td>"
                            f"<td>{html.escape(str(slot))}</td></tr>")
            parts.append("<table><tr><th>객체</th><th>점수</th><th>상태</th><th>칸</th></tr>"
                         + ("".join(rows) or "<tr><td colspan=4>인식된 객체 없음</td></tr>") + "</table>")
        else:
            parts.append(_figure(after_frame, [], self._name_of, "문 닫힘 이후 고내 사진 (after) — 이 엔진은 상자 정보 없음"))
        if stock is not None:
            have = ", ".join(f"{config.ITEMS.get(k, {}).get('name', k)} {v}" for k, v in stock.items() if v) or "(없음)"
            parts.append(f'<div class="note"><b>반영 후 재고:</b> {html.escape(have)}</div>')
        parts.append("</section>")
        return "".join(parts)
