"""文档入库流水线：解析 → 元数据 → 目录 → 分块 → 章节摘要 → 文献卡片 → 向量化 → 索引。"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import config, db, jobs, library
from .embeddings import EmbeddingService, chunk_index, pack_vector, summary_index
from .llm import LLMService
from .pdf import extract_any
from .text import (
    approx_tokens,
    chunk_sections,
    extract_doi,
    extract_headings,
    guess_authors_from_pages,
    guess_title_from_pages,
    guess_year,
    index_tokens,
    sectionize,
)


class IngestError(RuntimeError):
    pass


def _update_doc(doc_id: str, *, conn: sqlite3.Connection | None = None, **fields: Any) -> None:
    fields.setdefault("updated_at", db.now_iso())
    sql = f"UPDATE documents SET {', '.join(f'{key}=?' for key in fields)} WHERE id=?"
    params = (*fields.values(), doc_id)
    if conn is None:
        db.execute(sql, params)
    else:
        conn.execute(sql, params)


def _safe_json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return [str(v).strip() for v in parsed if str(v).strip()]
        except Exception:
            pass
        return [v.strip() for v in re.split(r"[;,，；、]", value) if v.strip()]
    return []


def _section_text(sec: dict[str, Any], limit: int = 6000) -> str:
    parts = []
    total = 0
    for b in sec.get("blocks", []):
        t = (b.get("text") or "").strip()
        if not t:
            continue
        if total + len(t) > limit:
            parts.append(t[: max(0, limit - total)])
            break
        parts.append(t)
        total += len(t)
    return "\n\n".join(parts)


def _sections_by_pages(pages: list[dict[str, Any]], toc: list[dict[str, Any]]) -> list[dict[str, Any]]:
    page_map = {int(p["number"]): p.get("text", "") for p in pages}
    out = []
    for i, t in enumerate(toc):
        start = int(t.get("page") or 1)
        nxt = int(toc[i + 1].get("page") or start) if i + 1 < len(toc) else max(page_map) if page_map else start
        end = max(start, nxt - 1)
        if i + 1 < len(toc) and int(toc[i + 1].get("page") or start) == start:
            end = start
        blocks = []
        for pno in range(start, end + 1):
            text = page_map.get(pno, "")
            if text.strip():
                blocks.append({"page": pno, "text": text})
        out.append({"title": t.get("title") or "正文", "level": int(t.get("level") or 1), "page": start, "blocks": blocks})
    return out


def _looks_like_reference(title: str) -> bool:
    return bool(re.search(r"参考文献|references|bibliography|致谢|acknowledg|附录|appendix", title or "", re.I))


def _clean_markdown(text: str) -> str:
    text = re.sub(r"^```(?:markdown|md)?\s*", "", (text or "").strip(), flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def ingest_document(*, job_id: str, doc_id: str, payload: dict[str, Any] | None = None) -> None:
    doc = db.get_document(doc_id, full=True)
    if not doc:
        raise IngestError("文献记录不存在")
    path = library.original_path(config.FILES_DIR, doc["stored_name"])
    if not path.exists():
        raise IngestError("原始文件不存在，可能已被移除")
    settings = config.get_settings()
    warnings: list[str] = []
    jobs.progress(job_id, 3, "解析文档", doc_id)
    t0 = time.time()
    parsed = extract_any(path)
    pages = parsed.get("pages") or []
    if not pages:
        raise IngestError("PDF 解析失败：未能读取任何页面")
    if parsed.get("needs_ocr"):
        _update_doc(doc_id, needs_ocr=1)
    if parsed.get("text_chars", 0) < 80:
        raise IngestError("未提取到可用文本：该文件可能是扫描件或图片型 PDF。请先用 OCR（如 ocrmypdf / PaddleOCR）转换后重新上传。")
    page_count = int(parsed.get("page_count") or len(pages))
    first_text = "\n\n".join((p.get("text") or "") for p in pages[:2])
    meta = parsed.get("meta") or {}

    # ---------- 1. 元数据 ----------
    jobs.progress(job_id, 12, "抽取元数据", doc_id)
    heuristic = {
        "title": (meta.get("title") or "").strip() or guess_title_from_pages(pages) or (doc.get("filename") or "").rsplit(".", 1)[0],
        "authors": guess_authors_from_pages(pages),
        "year": meta.get("creation_year") or guess_year(first_text),
        "doi": extract_doi(first_text),
    }
    llm = LLMService(settings)
    md = llm.extract_metadata(filename=doc.get("filename") or "", page_texts=[p.get("text") or "" for p in pages[:3]], meta=meta, heuristic=heuristic)
    if md.get("_warning"):
        warnings.append(str(md["_warning"]))
    tags = _safe_json_list(doc.get("tags"))
    keywords = list(md.get("keywords") or [])
    if not tags:
        tags = keywords[:3]
    authors = md.get("authors") or []
    _update_doc(
        doc_id,
        title=md.get("title") or heuristic["title"],
        authors=json.dumps(authors, ensure_ascii=False),
        year=md.get("year"),
        venue=md.get("venue") or "",
        doi=md.get("doi") or "",
        abstract=md.get("abstract") or "",
        keywords=json.dumps(keywords, ensure_ascii=False),
        doc_type=md.get("doc_type") or "paper",
        language=md.get("language") or "zh",
        tags=json.dumps(tags, ensure_ascii=False),
        page_count=page_count,
        llm_model=("demo-extractive" if llm.demo else llm.model),
        needs_ocr=1 if parsed.get("needs_ocr") else 0,
    )
    title = md.get("title") or heuristic["title"]
    chinese_title = title if re.search(r"[\u3400-\u9fff]", title) else (md.get("title_zh") or "")
    filename = doc["filename"]
    if re.search(r"[\u3400-\u9fff]", chinese_title):
        filename = library.chinese_filename(chinese_title, Path(path).suffix)
    else:
        warnings.append("未获取到中文标题译名，已保留原文件名；配置可用的大模型后可重新解析。")

    # ---------- 2. 目录 ----------
    jobs.progress(job_id, 26, "识别目录结构", doc_id)
    if parsed.get("docx_sections"):
        sections = [
            {"title": s.get("title") or "正文", "level": int(s.get("level") or 1), "page": 1, "blocks": [{"page": 1, "text": s.get("text") or ""}]}
            for s in parsed["docx_sections"]
        ]
    else:
        headings = extract_headings(pages)
        toc = llm.build_toc(title=title, headings=headings, page_count=page_count, outline=parsed.get("outline") or [])
        if len(toc) < 2 and headings:
            toc = [{"title": h["title"], "page": h["page"], "level": h["level"]} for h in headings]
        sections = sectionize(pages, toc)
        if len(sections) <= 1 and len(toc) > 1:
            sections = _sections_by_pages(pages, toc)
    sections = [s for s in sections if _section_text(s, 100000).strip()]
    if not sections:
        sections = [{"title": "全文", "level": 1, "page": 1, "blocks": [{"page": int(p["number"]), "text": p.get("text", "")} for p in pages]}]

    # ---------- 3. 分块 ----------
    jobs.progress(job_id, 38, "语义分块", doc_id)
    chunks = chunk_sections(sections, target=700, overlap=100)
    if not chunks:
        raise IngestError("分块结果为空，请检查文档文本质量")
    for c in chunks:
        c["tokens"] = index_tokens(c["text"])

    # ---------- 4. 章节摘要 ----------
    jobs.progress(job_id, 50, "生成章节摘要", doc_id)
    summary_inputs = []
    for i, sec in enumerate(sections):
        text = _section_text(sec, 4200)
        if not text.strip():
            continue
        summary_inputs.append({"i": i, "title": sec.get("title") or "正文", "page": sec.get("page") or 1, "text": text})
    section_summaries: dict[int, str] = {}
    for batch_start in range(0, len(summary_inputs), 6):
        batch = summary_inputs[batch_start : batch_start + 6]
        got = llm.summarize_sections(title=title, sections=batch, language=md.get("language") or "zh")
        section_summaries.update(got)
        jobs.progress(job_id, 50 + int(8 * (batch_start + len(batch)) / max(1, len(summary_inputs))), "生成章节摘要", doc_id)
    toc: list[dict[str, Any]] = []
    for i, sec in enumerate(sections):
        toc.append(
            {
                "title": sec.get("title") or "正文",
                "level": int(sec.get("level") or 1),
                "page": int(sec.get("page") or 1),
                "summary": section_summaries.get(i, ""),
            }
        )
    # 目录过长时截断，保留前 80 条
    toc = toc[:80]

    # ---------- 5. 文献卡片 ----------
    jobs.progress(job_id, 62, "生成文献卡片", doc_id)
    body_parts = []
    for sec in sections:
        if _looks_like_reference(sec.get("title") or ""):
            continue
        body_parts.append(_section_text(sec, 2600))
    body_excerpt = "\n\n".join(body_parts)[:7000] or (md.get("abstract") or "")
    docsum = llm.summarize_document(meta={"title": title, "authors": authors, "year": md.get("year"), "venue": md.get("venue"), "abstract": md.get("abstract")}, toc=toc, body_excerpt=body_excerpt)
    if docsum.get("_warning"):
        warnings.append(str(docsum["_warning"]))
    summary_md = _clean_markdown(docsum.get("markdown") or "")
    summary_json = {
        "card": docsum.get("card") or {},
        "suggested_questions": docsum.get("suggested_questions") or [],
        "warnings": warnings + list(docsum.get("warnings") or []),
        "generated_at": db.now_iso(),
        "mode": "demo" if llm.demo else "live",
        "model": "demo-extractive" if llm.demo else llm.model,
        "took_ms": int((time.time() - t0) * 1000),
    }

    # ---------- 6. 向量化 ----------
    jobs.progress(job_id, 72, "向量化", doc_id)
    embedder = EmbeddingService(settings)
    embed_inputs = [f"{title}｜{c['section']}\n{c['text']}"[:6000] for c in chunks]
    try:
        vectors = embedder.embed_texts(embed_inputs)
    except Exception as exc:
        warnings.append(f"向量服务不可用，已降级为内置哈希向量：{exc}")
        fallback = dict(settings)
        fallback["embedding.provider"] = "hash"
        embedder = EmbeddingService(fallback)
        vectors = embedder.embed_texts(embed_inputs)
    dim = len(vectors[0]) if vectors else 0
    summary_text = " ".join([title, " ".join(authors), str(md.get("year") or ""), md.get("abstract") or "", " ".join(keywords), summary_md])[:5000]
    try:
        summary_vec = embedder.embed_query(summary_text)
    except Exception:
        summary_vec = None

    # ---------- 7. 写入索引 ----------
    jobs.progress(job_id, 90, "写入检索索引", doc_id)
    now = db.now_iso()
    token_count = sum(approx_tokens(c["text"]) for c in chunks)
    summary_json["warnings"] = warnings + list(docsum.get("warnings") or [])
    target_name = filename if re.search(r"[\u3400-\u9fff]", chinese_title) else Path(doc["stored_name"]).name
    with library.file_lock, db.get_db() as conn, library.rename_original(
        conn, doc_id, doc["stored_name"], target_name
    ) as stored_name:
        conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM doc_vectors WHERE doc_id=?", (doc_id,))
        chunk_rows = []
        for c, vec in zip(chunks, vectors, strict=True):
            cid = db.new_id("chk")
            blob = pack_vector(vec)
            chunk_rows.append((cid, doc_id, c["ord"], c["text"], c["page"], c["page_end"], c["section"], c["section_level"], c["tokens"], blob, dim, now))
        conn.executemany(
            "INSERT INTO chunks(id, doc_id, ord, text, page, page_end, section, section_level, tokens, embedding, dim, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            chunk_rows,
        )
        if summary_vec is not None:
            conn.execute(
                "INSERT INTO doc_vectors(doc_id, kind, text, embedding, dim, model, updated_at) VALUES(?,?,?,?,?,?,?)",
                (doc_id, "summary", summary_text, pack_vector(summary_vec), len(summary_vec), embedder.model, now),
            )
        _update_doc(
            doc_id,
            conn=conn,
            filename=filename,
            stored_name=stored_name,
            toc=json.dumps(toc, ensure_ascii=False),
            summary=summary_md,
            summary_json=json.dumps(summary_json, ensure_ascii=False),
            token_count=token_count,
            embedding_model=embedder.model,
            status="ready",
            progress=100,
            stage="完成",
            error="",
            processed_at=now,
            page_count=page_count,
        )
        conn.commit()
        if stored_name != doc["stored_name"]:
            library.unlink_original(path)
    chunk_index.invalidate()
    summary_index.invalidate()


def reindex_documents(*, job_id: str, doc_id: str = "", payload: dict[str, Any] | None = None) -> None:
    """重新向量化（更换向量模型后使用），不重新解析 PDF。"""
    settings = config.get_settings()
    embedder = EmbeddingService(settings)
    docs = db.query(
        "SELECT id, title FROM documents WHERE status='ready'" + (" AND id=?" if doc_id else ""),
        (doc_id,) if doc_id else (),
    )
    total = len(docs)
    done = 0
    for d in docs:
        rows = db.query("SELECT id, text, section FROM chunks WHERE doc_id=? ORDER BY ord", (d["id"],))
        if not rows:
            done += 1
            continue
        inputs = [f"{d['title']}｜{r['section']}\n{r['text']}"[:6000] for r in rows]
        summary_text = db.scalar("SELECT text FROM doc_vectors WHERE doc_id=?", (d["id"],), default="")
        try:
            vecs = embedder.embed_texts([*inputs, summary_text] if summary_text else inputs)
        except Exception as exc:
            raise IngestError(f"向量服务不可用：{exc}") from exc
        now = db.now_iso()
        with db.get_db() as conn:
            updated = conn.executemany(
                "UPDATE chunks SET embedding=?, dim=? WHERE id=?",
                [(pack_vector(v), len(v), r["id"]) for r, v in zip(rows, vecs[:len(rows)], strict=True)],
            )
            if updated.rowcount != len(rows):
                continue
            if summary_text:
                vec = vecs[-1]
                conn.execute(
                    "UPDATE doc_vectors SET embedding=?, dim=?, model=?, updated_at=? WHERE doc_id=? AND text=?",
                    (pack_vector(vec), len(vec), embedder.model, now, d["id"], summary_text),
                )
            _update_doc(d["id"], conn=conn, embedding_model=embedder.model)
        chunk_index.invalidate()
        summary_index.invalidate()
        done += 1
        jobs.progress(job_id, int(95 * done / max(1, total)), f"重新向量化 {done}/{total}")


def refresh_summary(*, job_id: str, doc_id: str, payload: dict[str, Any] | None = None) -> None:
    """只重新生成 AI 摘要与文献卡片，不重新解析 PDF。"""
    doc = db.get_document(doc_id, full=True)
    if not doc:
        raise IngestError("文献不存在")
    if doc.get("status") != "ready":
        raise IngestError("文献尚未完成解析")
    jobs.progress(job_id, 10, "读取正文")
    rows = db.query("SELECT text FROM chunks WHERE doc_id=? ORDER BY ord LIMIT 40", (doc_id,))
    body_excerpt = "\n\n".join(r["text"] for r in rows)[:7000]
    meta = {
        "title": doc.get("title") or "",
        "authors": doc.get("authors") or [],
        "year": doc.get("year"),
        "venue": doc.get("venue") or "",
        "abstract": doc.get("abstract") or "",
    }
    jobs.progress(job_id, 35, "生成摘要与卡片")
    settings = config.get_settings()
    llm = LLMService(settings)
    docsum = llm.summarize_document(meta=meta, toc=doc.get("toc") or [], body_excerpt=body_excerpt)
    summary_md = _clean_markdown(docsum.get("markdown") or "")
    summary_json = {
        "card": docsum.get("card") or {},
        "suggested_questions": docsum.get("suggested_questions") or [],
        "warnings": ["这是重新生成的摘要"] + list(docsum.get("warnings") or []),
        "generated_at": db.now_iso(),
        "mode": "demo" if llm.demo else "live",
        "model": "demo-extractive" if llm.demo else llm.model,
    }
    jobs.progress(job_id, 75, "更新摘要向量")
    embedder = EmbeddingService(settings)
    summary_text = " ".join(
        [
            meta["title"],
            " ".join(meta["authors"]),
            str(meta["year"] or ""),
            meta["abstract"],
            " ".join(doc.get("keywords") or []),
            summary_md,
        ]
    )[:5000]
    try:
        vec = embedder.embed_query(summary_text)
    except Exception:
        fallback = dict(settings)
        fallback["embedding.provider"] = "hash"
        emb2 = EmbeddingService(fallback)
        vec = emb2.embed_query(summary_text)
        embedder = emb2
    now = db.now_iso()
    with db.get_db() as conn:
        conn.execute(
            "INSERT INTO doc_vectors(doc_id, kind, text, embedding, dim, model, updated_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(doc_id) DO UPDATE SET text=excluded.text, embedding=excluded.embedding, dim=excluded.dim, model=excluded.model, updated_at=excluded.updated_at",
            (doc_id, "summary", summary_text, pack_vector(vec), len(vec), embedder.model, now),
        )
        _update_doc(doc_id, conn=conn, summary=summary_md, summary_json=json.dumps(summary_json, ensure_ascii=False), updated_at=now)
    summary_index.invalidate()


def retry_document(doc_id: str) -> str:
    return jobs.submit("ingest", doc_id=doc_id)


def ensure_indexes() -> None:
    chunk_index.invalidate()
    summary_index.invalidate()
