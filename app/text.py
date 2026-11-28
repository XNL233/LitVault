"""文本处理：中文零依赖分词、FTS 查询、分块、标题启发式、摘要降级。"""
from __future__ import annotations

import html
import math
import re
import unicodedata
from collections import Counter
from typing import Any, Iterable

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9._\-+]*|\d+(?:\.\d+)*")
WORD_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]|[A-Za-z][A-Za-z0-9._\-+]*|\d+(?:\.\d+)*")

CN_STOP = set(
    "的 了 是 在 和 与 及 或 对 中 为 等 也 就 都 而 其 这 那 有 无 不 被 把 从 到 由 于 以 之 者 上 下 内 外 个 我 你 他 她 它 们 请 问 如何 怎么 什么 哪些 哪个 为何 多少 是否 可以 需要 进行 通过 以及 一个 一种 一些 我们 你们 他们 这个 那个 这些 那些 如果 因为 所以 但是 然后 并且 或者 还是 已经 正在 可能 应该 能够 目前 相关 方面".split()
)
EN_STOP = set(
    "the a an and or of to in on for with by from as at is are was were be been being this that these those it its we you they he she i not no can could may might should would will shall do does did done have has had about into over under than then there their our your what which who whom how why when where".split()
)
STOP = CN_STOP | EN_STOP

HEADING_PATTERNS = [
    (re.compile(r"^第[一二三四五六七八九十百零〇\d]+[章篇部编]"), 1),
    (re.compile(r"^[一二三四五六七八九十]+[、.．]\s*\S"), 2),
    (re.compile(r"^（[一二三四五六七八九十]+）"), 3),
    (re.compile(r"^\(?[0-9]{1,2}\)?[、.．]\s*\S"), 3),
    (re.compile(r"^(\d+)(\.\d+){0,3}[\s、.．]\s*\S"), 0),  # 动态层级
    (re.compile(r"^(Chapter|CHAPTER|Part|PART)\s+[0-9IVXLC]+", re.I), 1),
]
SPECIAL_HEADINGS = {
    "摘要": 1, "abstract": 1, "关键词": 1, "关键字": 1, "key words": 1, "keywords": 1,
    "引言": 1, "绪论": 1, "前言": 1, "introduction": 1, "文献综述": 1, "related work": 1,
    "研究方法": 1, "研究设计": 1, "methodology": 1, "methods": 1, "materials and methods": 1,
    "结果": 1, "results": 1, "讨论": 1, "discussion": 1, "结论": 1, "结语": 1, "conclusion": 1,
    "conclusions": 1, "参考文献": 1, "references": 1, "致谢": 1, "acknowledgements": 1,
    "acknowledgments": 1, "附录": 1, "appendix": 1, "作者简介": 1,
}
ABSTRACT_HEADS = {"摘要", "abstract"}
REF_HEADS = {"参考文献", "references", "引用文献", "bibliography"}


def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\u3000", " ")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    # 英文断词连字符：informa-\ntion -> information
    text = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def detect_language(text: str) -> str:
    sample = text[:4000]
    cjk = len(CJK_RE.findall(sample))
    latin = len(re.findall(r"[A-Za-z]", sample))
    if cjk == 0 and latin == 0:
        return "zh"
    return "zh" if cjk >= latin * 0.35 else "en"


def approx_tokens(text: str) -> int:
    cjk = len(CJK_RE.findall(text))
    latin = len(re.findall(r"[A-Za-z0-9]+", text))
    return int(cjk * 1.0 + latin * 1.3)


def cn_ngrams(run: str, include_unigram: bool = True) -> list[str]:
    out: list[str] = []
    if include_unigram:
        out.extend(list(run))
    if len(run) >= 2:
        out.extend(run[i : i + 2] for i in range(len(run) - 1))
    if len(run) >= 3:
        # 三字组只取不重叠的高信息片段，控制索引体积
        out.extend(run[i : i + 3] for i in range(0, len(run) - 2, 3))
    return out


def tokenize(text: str) -> list[str]:
    """索引分词：单字 + 二元组 + 拉丁词。"""
    if not text:
        return []
    text = unicodedata.normalize("NFKC", text).lower()
    tokens: list[str] = []
    for m in re.finditer(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+|[a-z][a-z0-9._\-+]*|\d+(?:\.\d+)*", text):
        s = m.group()
        if CJK_RE.match(s):
            for t in cn_ngrams(s, include_unigram=True):
                if len(t) == 1 and t in CN_STOP:
                    continue
                tokens.append(t)
        else:
            if len(s) >= 2 and s not in STOP:
                tokens.append(s)
    return tokens


def index_tokens(text: str) -> str:
    return " ".join(tokenize(text))


def query_terms(text: str, max_terms: int = 24) -> list[str]:
    """查询分词：中文以二元组为主，单字兜底；去停用词、去重保序。"""
    if not text:
        return []
    text = unicodedata.normalize("NFKC", text).lower()
    terms: list[str] = []
    for m in re.finditer(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+|[a-z][a-z0-9._\-+]*|\d+(?:\.\d+)*", text):
        s = m.group()
        if CJK_RE.match(s):
            if len(s) == 1:
                if s not in CN_STOP:
                    terms.append(s)
            else:
                # 纯停用词组成的二元组丢弃
                for i in range(len(s) - 1):
                    bg = s[i : i + 2]
                    if bg not in CN_STOP:
                        terms.append(bg)
        else:
            if len(s) >= 2 and s not in STOP:
                terms.append(s)
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        if t not in seen:
            seen.add(t)
            out.append(t)
        if len(out) >= max_terms:
            break
    return out


def fts_match_expr(terms: Iterable[str]) -> str:
    parts = []
    for t in terms:
        t = t.replace('"', '""').strip()
        if t:
            parts.append(f'"{t}"')
    return " OR ".join(parts)


def make_snippet(text: str, terms: Iterable[str], width: int = 190) -> str:
    """HTML 片段（已转义），命中词用 <mark> 包裹。"""
    raw = re.sub(r"\s+", " ", text or "").strip()
    if not raw:
        return ""
    lower = raw.lower()
    best = -1
    best_len = 0
    for t in terms:
        pos = lower.find(t.lower())
        if pos >= 0 and (best < 0 or pos < best):
            best = pos
            best_len = len(t)
    if best < 0:
        start = 0
    else:
        start = max(0, best - width // 3)
    end = min(len(raw), start + width)
    start = max(0, end - width)
    frag = raw[start:end]
    if start > 0:
        frag = "…" + frag
    if end < len(raw):
        frag = frag + "…"
    escaped = html.escape(frag)
    for t in sorted({t for t in terms if t}, key=len, reverse=True):
        if not t:
            continue
        safe = re.escape(html.escape(t))
        escaped = re.sub(f"(?i)({safe})", r"<mark>\1</mark>", escaped)
    # 清理嵌套 mark
    escaped = re.sub(r"<mark>(\s*)<mark>", r"<mark>\1", escaped)
    escaped = re.sub(r"</mark>(\s*)</mark>", r"\1</mark>", escaped)
    return escaped


def split_sentences(text: str) -> list[str]:
    if not text:
        return []
    text = re.sub(r"\s+", " ", text)
    parts = re.split(r"(?<=[。！？!?；;])\s*|(?<=[.!?])\s+(?=[A-Z])", text)
    out = [p.strip() for p in parts if p and len(p.strip()) > 1]
    return out


def split_paragraphs(text: str) -> list[str]:
    if not text:
        return []
    chunks = re.split(r"\n\s*\n", text)
    if len(chunks) <= 2:
        chunks = text.split("\n")
    out: list[str] = []
    for c in chunks:
        c = c.strip()
        if not c:
            continue
        # 去掉页眉页脚式短行
        if len(c) <= 2:
            continue
        out.append(c)
    return out


def _split_long(text: str, target: int, overlap: int) -> list[str]:
    sents = split_sentences(text) or [text]
    out: list[str] = []
    buf = ""
    for s in sents:
        if len(buf) + len(s) + 1 <= target:
            buf = (buf + " " + s).strip()
        else:
            if buf:
                out.append(buf)
            if len(s) > target:
                step = max(50, target - overlap)
                for i in range(0, len(s), step):
                    piece = s[i : i + target]
                    if piece.strip():
                        out.append(piece.strip())
                    if i + target >= len(s):
                        break
                buf = ""
            else:
                buf = s
    if buf:
        out.append(buf)
    return out


def heading_level(title: str, size: float, body_size: float, bold: bool) -> int | None:
    t = title.strip()
    key = re.sub(r"[\s:：.。]+$", "", t).lower()
    if key in SPECIAL_HEADINGS:
        return SPECIAL_HEADINGS[key]
    for pat, level in HEADING_PATTERNS:
        m = pat.match(t)
        if m:
            if level:
                return level
            num = m.group(1)
            return min(4, num.count(".") + 1)
    if body_size and size >= body_size + 3.2:
        return 1
    if body_size and size >= body_size + 1.6 and bold:
        return 2
    return None


def is_probable_heading(title: str) -> bool:
    t = title.strip()
    if not (2 <= len(t) <= 80):
        return False
    if t[-1] in "。！？；，,;":
        return False
    if t.count("，") >= 2 or t.count("。") >= 1:
        return False
    return True


def extract_headings(pages: list[dict[str, Any]], max_pages: int = 80) -> list[dict[str, Any]]:
    """基于字号/加粗/编号的目录候选。pages[].lines[].size/bold。"""
    if not pages:
        return []
    sizes: Counter[float] = Counter()
    for p in pages[:6]:
        for line in p.get("lines", []):
            for _ in range(max(1, len(line.get("text", "")))):
                sizes[round(float(line.get("size") or 0), 1)] += 1
    body_size = sizes.most_common(1)[0][0] if sizes else 0.0
    counts: Counter[str] = Counter()
    cands: list[dict[str, Any]] = []
    for p in pages[:max_pages]:
        for line in p.get("lines", []):
            text = (line.get("text") or "").strip()
            if not is_probable_heading(text):
                continue
            size = float(line.get("size") or 0)
            bold = bool(line.get("bold"))
            level = heading_level(text, size, body_size, bold)
            if level is None:
                continue
            # 连续两行同字号短行可能是标题换行，简单合并留给下游
            key = re.sub(r"\s+", "", text).lower()
            counts[key] += 1
            cands.append({"title": text, "page": int(p.get("number") or 1), "level": level, "size": size, "bold": bold})
    # 去掉在多数页面重复出现的页眉页脚
    total = max(1, min(len(pages), max_pages))
    filtered = [c for c in cands if counts[re.sub(r"\s+", "", c["title"]).lower()] <= max(2, total * 0.35)]
    # 去重（同标题同页保留一个）
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for c in filtered:
        k = (re.sub(r"\s+", "", c["title"]).lower(), c["page"])
        if k in seen:
            continue
        seen.add(k)
        out.append(c)
    # 层级校正：若首项层级 > 1，整体上提
    if out:
        min_level = min(c["level"] for c in out)
        if min_level > 1:
            for c in out:
                c["level"] = max(1, c["level"] - min_level + 1)
    return out[:220]


def sectionize(pages: list[dict[str, Any]], toc: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按目录标题把页文本切成 section，返回带 blocks（page/text）的结构。"""
    if not pages:
        return []
    page_texts = {int(p["number"]): p.get("text", "") for p in pages}
    if not toc:
        blocks = [{"page": int(p["number"]), "text": p.get("text", "")} for p in pages if p.get("text", "").strip()]
        return [{"title": "全文", "level": 1, "page": 1, "blocks": blocks}]

    headings_by_page: dict[int, list[dict[str, Any]]] = {}
    for h in toc:
        pg = int(h.get("page") or 1)
        headings_by_page.setdefault(pg, []).append(h)

    sections: list[dict[str, Any]] = []
    current = {"title": "正文", "level": 1, "page": 1, "blocks": []}
    for pno in sorted(page_texts):
        text = page_texts[pno] or ""
        heads = sorted(headings_by_page.get(pno, []), key=lambda h: _find_heading_pos(text, h.get("title", "")))
        cursor = 0
        for h in heads:
            title = (h.get("title") or "").strip()
            pos = _find_heading_pos(text, title)
            if pos < 0:
                pos = cursor
            if pos > cursor:
                seg = text[cursor:pos].strip()
                if seg:
                    current["blocks"].append({"page": pno, "text": seg})
            if current["blocks"]:
                sections.append(current)
            current = {"title": title, "level": int(h.get("level") or 1), "page": pno, "blocks": []}
            cursor = pos + len(title) if pos >= 0 else cursor
        seg = text[cursor:].strip()
        if seg:
            current["blocks"].append({"page": pno, "text": seg})
    if current["blocks"]:
        sections.append(current)

    merged = [s for s in sections if s["blocks"]]
    if not merged:
        return sectionize(pages, [])
    return merged


def _find_heading_pos(text: str, title: str) -> int:
    """优先匹配「行首」出现的标题，避免把正文中提到的标题词当成章节起点。"""
    if not text or not title:
        return -1
    title = title.strip()
    # 1) 行首匹配（允许缩进、标题内部空格或换行）
    chars = [c for c in title if not c.isspace()][:60]
    if len(chars) >= 2:
        pattern = r"(?m)^[ \t\u3000]*" + r"\s*".join(re.escape(c) for c in chars)
        m = re.search(pattern, text)
        if m:
            raw = m.group(0)
            return m.start() + (len(raw) - len(raw.lstrip()))
    t = re.sub(r"\s+", "", title).lower()
    if not t:
        return -1
    flat = re.sub(r"\s+", "", text).lower()
    idx = flat.find(t)
    if idx < 0:
        # 标题可能被换行拆开，尝试前 18 字符
        t2 = t[:18]
        idx = flat.find(t2) if len(t2) >= 6 else -1
        if idx < 0:
            return -1
    # 把扁平索引映射回原文位置
    count = 0
    for i, ch in enumerate(text):
        if not ch.isspace():
            if count == idx:
                return i
            count += 1
    return -1


def chunk_sections(
    sections: list[dict[str, Any]],
    *,
    target: int = 700,
    overlap: int = 100,
    min_chars: int = 120,
) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    ordn = 0
    for sec in sections:
        title = (sec.get("title") or "").strip()
        level = int(sec.get("level") or 1)
        # 参考文献/致谢降低检索价值，但仍保留
        buf = ""
        buf_pages: list[int] = []
        for block in sec.get("blocks", []):
            pno = int(block.get("page") or 1)
            for para in split_paragraphs(block.get("text", "")):
                if len(buf) + len(para) + 1 <= target:
                    buf = (buf + "\n" + para).strip() if buf else para
                    buf_pages.append(pno)
                else:
                    if buf.strip():
                        chunks.append(_make_chunk(buf, buf_pages, title, level, ordn))
                        ordn += 1
                        tail = buf[-overlap:] if overlap and len(buf) > overlap else ""
                        buf = (tail + "\n" + para).strip() if tail else para
                        buf_pages = [pno]
                    else:
                        buf = para
                        buf_pages = [pno]
                    if len(buf) > target * 1.6:
                        pieces = _split_long(buf, target, overlap)
                        for i, piece in enumerate(pieces):
                            if len(piece) >= min_chars or i == len(pieces) - 1:
                                chunks.append(_make_chunk(piece, buf_pages, title, level, ordn))
                                ordn += 1
                        buf = ""
                        buf_pages = []
        if len(buf.strip()) >= min_chars:
            chunks.append(_make_chunk(buf, buf_pages, title, level, ordn))
            ordn += 1
        elif buf.strip() and chunks:
            # 过短尾巴并入上一块，避免碎片
            prev = chunks[-1]
            if prev["section"] == title and len(prev["text"]) < target * 1.5:
                prev["text"] = (prev["text"] + "\n" + buf.strip()).strip()
            else:
                chunks.append(_make_chunk(buf, buf_pages, title, level, ordn))
                ordn += 1
    return chunks


def _make_chunk(text: str, pages: list[int], section: str, level: int, ordn: int) -> dict[str, Any]:
    pages = pages or [1]
    return {
        "ord": ordn,
        "text": text.strip(),
        "page": min(pages),
        "page_end": max(pages),
        "section": section,
        "section_level": level,
    }


def extract_doi(text: str) -> str:
    m = re.search(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", text or "", re.I)
    return m.group(0).rstrip(".,;)]") if m else ""


def guess_year(text: str) -> int | None:
    years = [int(y) for y in re.findall(r"\b(19[5-9]\d|20[0-4]\d)\b", text or "")]
    if not years:
        return None
    # 取出现次数最多且合理的年份
    c = Counter(years)
    return c.most_common(1)[0][0]


def extract_keywords(text: str, limit: int = 8) -> list[str]:
    """无 LLM 时的关键词降级：中文二元组/英文词频 + 位置加权。"""
    tokens = tokenize(text[:12000])
    cnt = Counter(t for t in tokens if len(t) >= 2 and t not in STOP and not t.isdigit())
    out = []
    for t, n in cnt.most_common(limit * 3):
        if any(t in x or x in t for x in out):
            continue
        out.append(t)
        if len(out) >= limit:
            break
    return out


def extractive_summary(text: str, max_chars: int = 220, max_sentences: int = 3) -> str:
    sents = split_sentences(text)
    if not sents:
        return (text or "")[:max_chars]
    # 位置 + 长度 + 数字/结论词加权
    scored = []
    for i, s in enumerate(sents[:80]):
        score = 0.0
        score += max(0, 1.2 - i * 0.03)
        score += 0.4 if 40 <= len(s) <= 160 else -0.2
        if re.search(r"结果|发现|表明|提出|本文|结论|显著|提升|降低|find|result|show|propose|conclude", s, re.I):
            score += 0.8
        if re.search(r"\d", s):
            score += 0.2
        scored.append((score, i, s))
    scored.sort(reverse=True)
    chosen = sorted(scored[:max_sentences], key=lambda x: x[1])
    out = "".join(s for _, _, s in chosen)
    return out[:max_chars]


def guess_title_from_pages(pages: list[dict[str, Any]]) -> str:
    if not pages:
        return ""
    first = pages[0]
    lines = first.get("lines") or []
    if lines:
        body = sorted((float(l.get("size") or 0) for l in lines), reverse=True)
        top_size = body[0] if body else 0
        cand = [l.get("text", "").strip() for l in lines if float(l.get("size") or 0) >= top_size - 0.2 and (l.get("text") or "").strip()]
        for c in cand:
            if 6 <= len(c) <= 120 and not re.match(r"^(doi|http|www|第\s*\d+\s*卷|Vol\.?\s*\d+)", c, re.I):
                return c
    text = first.get("text", "")
    for line in text.split("\n")[:12]:
        line = line.strip()
        if 8 <= len(line) <= 120 and not re.search(r"@|doi|http|摘要|abstract", line, re.I):
            return line
    return ""


def guess_authors_from_pages(pages: list[dict[str, Any]]) -> list[str]:
    if not pages:
        return []
    text = pages[0].get("text", "")
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    for i, line in enumerate(lines[:10]):
        if re.search(r"(大学|学院|研究所|医院|公司|University|Institute|College|School|Corp|Inc\.)", line):
            continue
        if 2 <= len(line) <= 90 and re.search(r"(，|,|、| and )", line) and not re.search(r"[。！？?]", line):
            parts = re.split(r"\s*(?:,|，|、| and )\s*", line)
            names = [p.strip(" 0123456789*†‡") for p in parts if 2 <= len(p.strip()) <= 24]
            if 1 <= len(names) <= 8:
                return names
    return []


def short(text: str, n: int = 80) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def safe_filename(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|\r\n]+", "_", name or "").strip()
    return name[:120] or "document"


def format_citation(index: int, doc: dict[str, Any], chunk: dict[str, Any]) -> str:
    title = short(doc.get("title") or doc.get("filename") or "未命名", 50)
    authors = doc.get("authors") or []
    who = "、".join(authors[:2]) + ("等" if len(authors) > 2 else "") if authors else ""
    year = doc.get("year") or ""
    page = chunk.get("page") or 1
    sec = short(chunk.get("section") or "", 24)
    bits = [f"[{index}] 《{title}》"]
    if who:
        bits.append(who)
    if year:
        bits.append(str(year))
    bits.append(f"第 {page} 页")
    if sec:
        bits.append(sec)
    return "，".join(bits)
