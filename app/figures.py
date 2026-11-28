"""从原始 PDF 的图注和图形区域提取摘要配图。"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from threading import Lock

import pdfplumber

from . import config

_CAPTION = re.compile(r"^(?:Fig(?:ure)?\s*\.?\s*(\d+[a-z]?)(?:[.:：]|\s+)|图\s*(\d+[a-z]?)\s*[.：:、]?\s*)(.+)$", re.I)
_KEY = ("architecture", "framework", "overview", "pipeline", "workflow", "structure", "proposedmethod",
        "架构", "框架", "流程", "示意", "总体", "整体", "创新", "原理")
_REFERENCE = re.compile(r"^(?:shows?|illustrates?|presents?|depicts?|demonstrates?|中|所示)\b", re.I)
_lock = Lock()


def _figure_region(page, caption, lines) -> list[float] | None:
    width, height = page.width, page.height
    midpoint = page.bbox[0] + width / 2
    left, right = page.bbox[0], page.bbox[2]
    if caption["x1"] < midpoint and caption["x0"] < left + width * 0.20:
        right = midpoint
    elif caption["x0"] >= midpoint:
        left = midpoint

    above = [line["bottom"] for line in lines
             if line["bottom"] < caption["top"] - 2 and line["x1"] > left and line["x0"] < right]
    previous_text = max(above, default=page.bbox[1])
    objects = page.images + page.rects + page.curves + page.lines
    boxes = []
    for obj in objects:
        x0, y0, x1, y1 = obj["x0"], obj["top"], obj["x1"], obj["bottom"]
        if y1 > caption["top"] + 4 or y1 <= previous_text or x1 <= left or x0 >= right:
            continue
        if y1 - y0 > height * 0.80 or x1 - x0 > width * 0.98:
            continue
        boxes.append((x0, y0, x1, y1))
    if not boxes:
        return None
    nearest = max(box[3] for box in boxes)
    if caption["top"] - nearest > height * 0.10:
        return None

    # 矢量图常由若干相邻对象组成，包含与最靠近图注的对象相连的区域。
    selected = []
    top = nearest
    for box in sorted(boxes, key=lambda item: -item[3]):
        if box[3] < top - 16:
            break
        selected.append(box)
        top = min(top, box[1])
    x0, y0 = min(b[0] for b in selected), min(b[1] for b in selected)
    x1, y1 = max(b[2] for b in selected), max(b[3] for b in selected)
    if x1 - x0 < width * 0.11 or y1 - y0 < height * 0.035:
        return None
    if x1 > right and caption["x0"] < midpoint:
        right = page.bbox[2]
    px, py = page.bbox[:2]
    return [
        round(max(0, max(left, x0 - 8) - px) / width, 5),
        round(max(0, y0 - 10 - py) / height, 5),
        round(min(width, min(right, x1 + 8) - px) / width, 5),
        round(min(height, y1 + 5 - py) / height, 5),
    ]


def _extract(path: Path) -> list[dict]:
    candidates = []
    seen = set()
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            lines = page.extract_text_lines(x_tolerance=1.4, return_chars=False)
            for line in lines:
                match = _CAPTION.match(line["text"].strip())
                if not match:
                    continue
                number = (match[1] or match[2]).lower()
                body = match[3].strip()
                if number in seen or len(body) < 4 or _REFERENCE.match(body):
                    continue
                caption = line["text"].strip()[:240]
                compact = "".join(caption.lower().split())
                region = _figure_region(page, line, lines)
                score = 5 * sum(word in compact for word in _KEY) + (4 if region else 0)
                if region or score:
                    seen.add(number)
                    candidates.append((score, page.page_number, {
                        "page": page.page_number, "caption": caption, "region": region,
                    }))
            page.close()
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [item | {"id": index} for index, (_, _, item) in enumerate(candidates[:6], 1)]


def list_figures(path: Path, doc_id: str) -> list[dict]:
    cache = config.PAGE_CACHE_DIR / f"{doc_id}_figures_v1.json"
    if cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    with _lock:
        if cache.is_file():
            return json.loads(cache.read_text(encoding="utf-8"))
        figures = _extract(path)
        with tempfile.TemporaryDirectory(dir=cache.parent) as scratch:
            pending = Path(scratch) / cache.name
            pending.write_text(json.dumps(figures, ensure_ascii=False), encoding="utf-8")
            pending.replace(cache)
        return figures
