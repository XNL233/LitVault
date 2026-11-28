"""PDF 解析：分页文本、行级字号、书签目录、页面渲染。"""
from __future__ import annotations

import hashlib
import re
import tempfile
import threading
from collections import Counter
from pathlib import Path
from typing import Any

from .config import PAGE_CACHE_DIR
from .text import normalize_text

_render_lock = threading.Lock()

try:
    import pdfplumber
except Exception:  # pragma: no cover
    pdfplumber = None  # type: ignore

try:
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None  # type: ignore

try:
    import pypdfium2 as pdfium
except Exception:  # pragma: no cover
    pdfium = None  # type: ignore


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk_size)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _clean_metadata_value(v: Any) -> str:
    if v is None:
        return ""
    s = str(v)
    s = re.sub(r"^[Dd]:", "", s)
    s = s.replace("\\", " ").strip()
    return s[:500]


def read_pdf_meta(path: str | Path) -> dict[str, Any]:
    out: dict[str, Any] = {"title": "", "author": "", "subject": "", "keywords": "", "creator": "", "creation_year": None, "page_count": 0}
    if PdfReader is None:
        return out
    try:
        reader = PdfReader(str(path))
        out["page_count"] = len(reader.pages)
        meta = reader.metadata or {}
        for src, dst in (("/Title", "title"), ("/Author", "author"), ("/Subject", "subject"), ("/Keywords", "keywords"), ("/Creator", "creator")):
            try:
                out[dst] = _clean_metadata_value(meta.get(src))
            except Exception:
                pass
        raw_date = _clean_metadata_value(meta.get("/CreationDate"))
        m = re.search(r"(19[5-9]\d|20[0-4]\d)", raw_date)
        if m:
            out["creation_year"] = int(m.group(1))
    except Exception:
        pass
    return out


def read_outline(path: str | Path) -> list[dict[str, Any]]:
    if PdfReader is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        reader = PdfReader(str(path))
        raw = reader.outline or []

        def walk(items: Any, level: int) -> None:
            for item in items:
                if isinstance(item, list):
                    walk(item, level + 1)
                    continue
                try:
                    title = str(getattr(item, "title", "") or "").strip()
                    page = reader.get_destination_page_number(item) + 1
                except Exception:
                    continue
                if title and page > 0:
                    out.append({"title": title[:160], "page": int(page), "level": min(4, level)})

        walk(raw, 1)
    except Exception:
        return []
    # 去掉重复标题
    dedup: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for h in out:
        k = (re.sub(r"\s+", "", h["title"]).lower(), h["page"])
        if k in seen:
            continue
        seen.add(k)
        dedup.append(h)
    return dedup[:300]


def extract_pdf(path: str | Path, *, line_pages: int = 80) -> dict[str, Any]:
    """返回 {pages, outline, meta, page_count, needs_ocr, text_chars}。"""
    path = str(path)
    meta = read_pdf_meta(path)
    outline = read_outline(path)
    pages: list[dict[str, Any]] = []
    extracted = False

    if pdfplumber is not None:
        try:
            with pdfplumber.open(path) as pdf:
                total = len(pdf.pages)
                for i, page in enumerate(pdf.pages):
                    try:
                        text = page.extract_text(x_tolerance=1.6, y_tolerance=3) or ""
                    except Exception:
                        text = ""
                    text = normalize_text(text)
                    lines: list[dict[str, Any]] = []
                    if i < line_pages and text:
                        try:
                            for ln in page.extract_text_lines(strip=True) or []:
                                chars = ln.get("chars") or []
                                size = max((float(c.get("size") or 0) for c in chars), default=0.0)
                                bold = any(
                                    ("bold" in str(c.get("fontname") or "").lower()) or ("black" in str(c.get("fontname") or "").lower())
                                    for c in chars
                                )
                                t = normalize_text(ln.get("text") or "")
                                if t:
                                    lines.append({"text": t, "size": round(size, 1), "bold": bold, "top": round(float(ln.get("top") or 0), 1)})
                        except Exception:
                            lines = []
                    pages.append({"number": i + 1, "text": text, "lines": lines})
                extracted = total > 0
                meta["page_count"] = total
        except Exception:
            pages = []

    if not extracted and PdfReader is not None:
        try:
            reader = PdfReader(path)
            for i, page in enumerate(reader.pages):
                try:
                    text = normalize_text(page.extract_text() or "")
                except Exception:
                    text = ""
                pages.append({"number": i + 1, "text": text, "lines": []})
            meta["page_count"] = len(reader.pages)
        except Exception:
            pages = []

    pages = _strip_running_lines(pages)
    text_chars = sum(len(p["text"]) for p in pages)
    empty = sum(1 for p in pages if len(p["text"]) < 20)
    needs_ocr = bool(pages) and (text_chars < 200 or empty >= max(2, len(pages) * 0.6))
    return {
        "pages": pages,
        "outline": outline,
        "meta": meta,
        "page_count": len(pages) or meta.get("page_count", 0),
        "needs_ocr": needs_ocr,
        "text_chars": text_chars,
    }


def _strip_running_lines(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(pages) < 4:
        for p in pages:
            p["text"] = _strip_page_numbers(p["text"])
        return pages
    counts: Counter[str] = Counter()
    for p in pages:
        seen = set()
        for line in p["text"].split("\n"):
            key = re.sub(r"\s+", "", line).lower()
            if 3 <= len(key) <= 80 and key not in seen:
                seen.add(key)
                counts[key] += 1
    threshold = max(3, int(len(pages) * 0.55))
    repeated = {k for k, n in counts.items() if n >= threshold}
    for p in pages:
        kept = []
        for line in p["text"].split("\n"):
            key = re.sub(r"\s+", "", line).lower()
            if key in repeated:
                continue
            kept.append(line)
        p["text"] = _strip_page_numbers("\n".join(kept))
        if p.get("lines"):
            p["lines"] = [l for l in p["lines"] if re.sub(r"\s+", "", l["text"]).lower() not in repeated]
    return pages


def _strip_page_numbers(text: str) -> str:
    lines = text.split("\n")
    kept = [l for l in lines if not re.match(r"^\s*[-—–·]?\s*(第\s*)?\d{1,4}\s*(页)?\s*[-—–·]?\s*$", l)]
    return "\n".join(kept).strip()


def extract_docx(path: str | Path) -> dict[str, Any]:
    try:
        from docx import Document
    except Exception:
        raise RuntimeError("未安装 python-docx，无法解析 DOCX")
    doc = Document(str(path))
    toc: list[dict[str, Any]] = []
    all_paras: list[str] = []
    current_title = ""
    current_level = 1
    current: list[str] = []
    for para in doc.paragraphs:
        text = (para.text or "").strip()
        if not text:
            continue
        all_paras.append(text)
        style = (para.style.name if para.style is not None else "") or ""
        m = re.match(r"Heading\s*(\d+)", style, re.I) or re.match(r"标题\s*(\d+)", style)
        if m:
            if current:
                toc.append({"title": current_title or "正文", "level": current_level, "page": 1, "text": "\n\n".join(current)})
            current_title = text
            current_level = int(m.group(1))
            current = []
        else:
            current.append(text)
    if current:
        toc.append({"title": current_title or "正文", "level": current_level, "page": 1, "text": "\n\n".join(current)})
    if not toc:
        toc = [{"title": "全文", "level": 1, "page": 1, "text": "\n\n".join(all_paras)}]
    for t in toc:
        t.setdefault("page", 1)
    full = "\n\n".join(b["text"] for b in toc)
    pages = [{"number": 1, "text": full, "lines": []}]
    return {
        "pages": pages,
        "outline": [{"title": t["title"], "page": 1, "level": t["level"]} for t in toc if t["title"]],
        "meta": {"title": Path(path).stem, "author": "", "subject": "", "keywords": "", "creator": "", "creation_year": None, "page_count": 1},
        "page_count": 1,
        "needs_ocr": False,
        "text_chars": len(full),
        "docx_sections": toc,
    }


def extract_txt(path: str | Path) -> dict[str, Any]:
    raw = Path(path).read_bytes()
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="ignore")
    text = normalize_text(text)
    pages = [{"number": 1, "text": text, "lines": []}]
    return {
        "pages": pages,
        "outline": [],
        "meta": {"title": Path(path).stem, "author": "", "subject": "", "keywords": "", "creator": "", "creation_year": None, "page_count": 1},
        "page_count": 1,
        "needs_ocr": False,
        "text_chars": len(text),
    }


def extract_any(path: str | Path) -> dict[str, Any]:
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        return extract_pdf(path)
    if ext == ".docx":
        return extract_docx(path)
    if ext in {".txt", ".md"}:
        return extract_txt(path)
    raise RuntimeError(f"不支持的文件类型：{ext}")


def render_page(
    path: str | Path, page_number: int, *, width: int = 1200, cache_key: str = "",
    region: list[float] | None = None, figure_id: int = 0,
) -> Path:
    """渲染 PDF 页面为 PNG，带磁盘缓存。page_number 从 1 开始。"""
    if pdfium is None:
        raise RuntimeError("未安装 pypdfium2，无法渲染页面")
    key = cache_key or sha256_file(path)[:16]
    suffix = f"_fig{figure_id}" if region else ""
    out = PAGE_CACHE_DIR / f"{key}_p{page_number}_w{width}{suffix}.png"
    with _render_lock:
        if out.is_file() and out.stat().st_size > 0:
            return out
        pdf = pdfium.PdfDocument(str(path))
        try:
            if page_number < 1 or page_number > len(pdf):
                raise IndexError("页码超出范围")
            page = pdf[page_number - 1]
            pw, ph = page.get_size()
            if region:
                x0, y0, x1, y1 = region
                crop = (x0 * pw, (1 - y1) * ph, (1 - x1) * pw, y0 * ph)
                content_width, content_height = pw * (x1 - x0), ph * (y1 - y0)
            else:
                crop = (0, 0, 0, 0)
                content_width, content_height = pw, ph
            scale = min(width / content_width, (24_000_000 / (content_width * content_height)) ** 0.5)
            bitmap = page.render(scale=scale, crop=crop)
            out.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=out.parent) as directory:
                pending = Path(directory) / "page.png"
                bitmap.to_pil().save(pending, format="PNG")
                pending.replace(out)
        finally:
            pdf.close()
    return out


def quick_page_count(path: str | Path) -> int:
    try:
        return read_pdf_meta(path).get("page_count", 0)
    except Exception:
        return 0
