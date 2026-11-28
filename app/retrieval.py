"""混合检索：SQLite FTS5 BM25 + 向量余弦 + RRF 融合 + 元数据过滤。"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from . import config, db
from .topics import search_aliases
from .embeddings import EmbeddingService, chunk_index, cosine, summary_index
from .text import (
    fts_match_expr,
    make_snippet,
    query_terms,
)

RRF_K = 60


@dataclass
class SearchFilters:
    q: str = ""
    doc_ids: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    category: str = ""
    collection: str = ""
    year_from: int | None = None
    year_to: int | None = None
    doc_type: str = ""
    favorite: bool = False
    include_archived: bool = False
    confidentiality: list[str] = field(default_factory=list)
    mode: str = "hybrid"

    def label(self) -> str:
        bits = []
        if self.category:
            bits.append(f"研究分类「{self.category}」")
        if self.collection:
            bits.append(f"合集「{self.collection}」")
        if self.doc_ids:
            bits.append(f"指定 {len(self.doc_ids)} 篇文献")
        if self.tags:
            bits.append("标签 " + "、".join(self.tags[:3]))
        if self.year_from or self.year_to:
            bits.append(f"{self.year_from or '不限'}–{self.year_to or '不限'} 年")
        return "；".join(bits) if bits else "全部文献"


def allowed_documents(filters: SearchFilters | None = None) -> dict[str, dict[str, Any]]:
    filters = filters or SearchFilters()
    sql = (
        "SELECT id, title, year, authors, doc_type, collection FROM documents "
        "WHERE status='ready' AND allow_retrieval=1"
    )
    params: list[Any] = []
    if not filters.include_archived:
        sql += " AND archived=0"
    if filters.category:
        sql += " AND EXISTS (SELECT 1 FROM json_each(categories) WHERE value=?)"
        params.append(filters.category)
    if filters.collection:
        sql += " AND collection=?"
        params.append(filters.collection)
    if filters.year_from:
        sql += " AND year>=?"
        params.append(filters.year_from)
    if filters.year_to:
        sql += " AND year<=?"
        params.append(filters.year_to)
    if filters.doc_type:
        sql += " AND doc_type=?"
        params.append(filters.doc_type)
    if filters.favorite:
        sql += " AND favorite=1"
    if filters.doc_ids:
        sql += " AND id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(filters.doc_ids))
    if filters.confidentiality:
        sql += " AND confidentiality IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(filters.confidentiality))
    for tag in dict.fromkeys(filters.tags):
        sql += " AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(tags) THEN tags ELSE '[]' END) WHERE value=?)"
        params.append(tag)
    return {r["id"]: db.doc_to_dict(r, full=False) for r in db.query(sql, params)}


def keyword_search(terms: list[str], *, limit: int = 80, allowed: set[str] | None = None) -> list[dict[str, Any]]:
    if not terms or allowed == set():
        return []
    expr = fts_match_expr(terms[:24])
    if not expr:
        return []
    scope = " AND doc_id IN (SELECT value FROM json_each(?))" if allowed is not None else ""
    params = (expr, json.dumps(list(allowed)), limit) if allowed is not None else (expr, limit)
    rows = db.query(
        "SELECT chunk_id, doc_id, page, section, text, bm25(chunks_fts) AS bm25 "
        f"FROM chunks_fts WHERE chunks_fts MATCH ?{scope} ORDER BY bm25 LIMIT ?",
        params,
    )
    return [dict(r) for r in rows]


def like_search(query: str, *, limit: int = 40, allowed: set[str] | None = None) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q or allowed == set():
        return []
    pat = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    scope = " AND doc_id IN (SELECT value FROM json_each(?))" if allowed is not None else ""
    params = (pat, json.dumps(list(allowed)), limit) if allowed is not None else (pat, limit)
    rows = db.query(
        "SELECT id AS chunk_id, doc_id, page, section, text, 0.0 AS bm25 "
        f"FROM chunks WHERE text LIKE ? ESCAPE '\\'{scope} LIMIT ?",
        params,
    )
    return [dict(r) for r in rows]


def vector_search(query: str, *, limit: int = 80, allowed: set[str] | None = None, embedder: EmbeddingService | None = None) -> list[dict[str, Any]]:
    try:
        emb = embedder or EmbeddingService()
        vec = emb.embed_query(query)
    except Exception:
        return []
    hits = chunk_index.search(vec, model=emb.model, allowed_doc_ids=allowed, top_k=limit)
    return [{"chunk_id": cid, "score": score} for cid, score in hits]


def _rrf(ranked_lists: list[tuple[list[str], float]]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ids, weight in ranked_lists:
        if weight <= 0:
            continue
        for rank, cid in enumerate(ids):
            scores[cid] = scores.get(cid, 0.0) + weight / (RRF_K + rank + 1)
    return scores


def hybrid_search(
    query: str,
    *,
    filters: SearchFilters | None = None,
    top_k: int | None = None,
    candidates: int | None = None,
    mode: str | None = None,
    per_doc_cap: int | None = None,
) -> dict[str, Any]:
    started = time.time()
    filters = filters or SearchFilters()
    s = config.get_settings()
    top_k = top_k or int(s.get("retrieval.top_k") or 8)
    candidates = candidates or int(s.get("retrieval.candidates") or 80)
    mode = mode or filters.mode or "hybrid"
    aliases = search_aliases(query)
    terms = list(dict.fromkeys([*aliases, *query_terms(query)]))[:24]
    allowed_docs = allowed_documents(filters)
    allowed = set(allowed_docs.keys())
    if not allowed:
        return {"chunks": [], "confidence": 0.0, "terms": terms, "took_ms": int((time.time() - started) * 1000), "mode": mode, "docs": [], "total": 0, "empty_reason": "没有符合检索条件的文献"}

    kw_hits: list[dict[str, Any]] = []
    vec_hits: list[dict[str, Any]] = []
    if mode in {"hybrid", "keyword"}:
        kw_hits = keyword_search(terms, limit=candidates, allowed=allowed)
        if not kw_hits and query.strip():
            kw_hits = like_search(query, limit=candidates, allowed=allowed)
    # 哈希向量的碰撞不能单独作为主题匹配证据。语义模型可以独立召回。
    use_vector = mode == "vector" or (
        mode == "hybrid" and (kw_hits or config.resolve_embedding_config(s)["provider"] != "hash")
    )
    if use_vector:
        vec_hits = vector_search(query, limit=candidates, allowed=allowed, embedder=None)
        if not vec_hits and mode == "vector":
            kw_hits = keyword_search(terms, limit=candidates, allowed=allowed)

    kw_ids = [h["chunk_id"] for h in kw_hits]
    vec_ids = [h["chunk_id"] for h in vec_hits]
    w_vec = float(s.get("retrieval.vector_weight", 0.55)) if mode == "hybrid" else (1.0 if mode == "vector" else 0.0)
    w_kw = float(s.get("retrieval.keyword_weight", 0.45)) if mode == "hybrid" else (1.0 if mode == "keyword" else 0.0)
    if mode == "vector" and not vec_ids and kw_ids:
        # 向量服务不可用或尚无向量时，自动降级为关键词通道
        w_vec, w_kw = 0.0, 1.0
    if mode == "keyword" and not kw_ids and vec_ids:
        w_vec, w_kw = 1.0, 0.0
    if mode == "hybrid" and w_vec + w_kw <= 0:
        w_vec, w_kw = 0.55, 0.45
    fused = _rrf([(kw_ids, w_kw), (vec_ids, w_vec)])
    if not fused:
        return {"chunks": [], "confidence": 0.0, "terms": terms, "took_ms": int((time.time() - started) * 1000), "mode": mode, "docs": [], "total": 0, "empty_reason": "未检索到相关片段"}

    ranked = sorted(fused.items(), key=lambda x: -x[1])
    # 限制每篇文献的片段数量，提升多样性；指定少量文献时放宽，保证单篇问答能拿到全文关键段
    if per_doc_cap is None:
        if filters.doc_ids and len(filters.doc_ids) <= 3:
            per_doc_cap = 8
        else:
            per_doc_cap = 4 if mode == "keyword" else 3
    per_doc: dict[str, int] = {}
    chosen: list[tuple[str, float]] = []
    chunk_rows = _load_chunks([cid for cid, _ in ranked])
    for cid, score in ranked:
        row = chunk_rows.get(cid)
        if not row:
            continue
        did = row["doc_id"]
        if per_doc.get(did, 0) >= per_doc_cap:
            continue
        per_doc[did] = per_doc.get(did, 0) + 1
        chosen.append((cid, score))
        if len(chosen) >= max(top_k * 3, 40):
            break

    kw_rank = {cid: i for i, cid in enumerate(kw_ids)}
    vec_rank = {cid: i for i, cid in enumerate(vec_ids)}
    vec_score = {h["chunk_id"]: float(h["score"]) for h in vec_hits}
    results: list[dict[str, Any]] = []
    for cid, score in chosen:
        row = chunk_rows.get(cid)
        if not row:
            continue
        doc = allowed_docs.get(row["doc_id"])
        if not doc:
            continue
        text = row["text"]
        section = row["section"] or ""
        boost = 1.0
        if re.search(r"参考文献|references|致谢|acknowledg", section, re.I):
            boost = 0.72
        elif re.search(r"摘要|abstract|结论|conclusion", section, re.I):
            boost = 1.08
        # 参考文献体（大量 [n]/DOI/期刊卷期）常被误标进“结论/正文”章节，额外降权
        ref_marks = re.findall(r"\[\d{1,3}\]|\bdoi\b|et al\.|\bpp\.\s?\d|\bvol\.\s?\d|\bproceedings\b", text, re.I)
        if len(ref_marks) >= 4 and len(ref_marks) / max(1, len(text) / 400) >= 3:
            boost = min(boost, 0.55)
        content = (section + " " + text).lower()
        title = (doc.get("title") or "").lower()
        matched = sum(term.lower() in content for term in terms)
        title_hits = sum(term.lower() in title for term in terms)
        relevance = (matched + min(title_hits, matched)) / max(1, len(terms))
        final = score * boost * (1 + relevance)
        results.append(
            {
                "chunk_id": cid,
                "doc_id": doc["id"],
                "doc_title": doc.get("title"),
                "doc_year": doc.get("year"),
                "doc_authors": doc.get("authors") or [],
                "doc_type": doc.get("doc_type"),
                "collection": doc.get("collection") or "",
                "page": row["page"],
                "page_end": row["page_end"] if "page_end" in row.keys() else row["page"],
                "section": section,
                "text": text,
                "snippet": make_snippet(text, terms),
                "score": round(final, 6),
                "keyword_rank": kw_rank.get(cid),
                "vector_rank": vec_rank.get(cid),
                "vector_score": round(vec_score.get(cid, 0.0), 4),
            }
        )
    results.sort(key=lambda x: -x["score"])
    results = results[:top_k]

    coverage = 0.0
    if results and terms:
        # 只用“核心词”算覆盖率：长词更能代表主题，避免泛化问题被长尾词稀释
        core = sorted(terms, key=len, reverse=True)[:4]
        top_text = " ".join(r["text"] for r in results[:4]).lower()
        coverage = sum(1 for t in core if t.lower() in top_text) / max(1, len(core))
    vec_top = max([r["vector_score"] for r in results], default=0.0)
    confidence = max(vec_top, coverage * 0.92)
    confidence = round(max(0.0, min(1.0, confidence)), 4)

    docs: dict[str, dict[str, Any]] = {}
    for r in results:
        d = docs.setdefault(r["doc_id"], {"id": r["doc_id"], "title": r["doc_title"], "year": r["doc_year"], "authors": r["doc_authors"], "hits": 0, "best_page": r["page"]})
        d["hits"] += 1
    return {
        "chunks": results,
        "confidence": confidence,
        "terms": terms,
        "took_ms": int((time.time() - started) * 1000),
        "mode": mode,
        "docs": list(docs.values()),
        "total": len(results),
        "empty_reason": "" if results else "没有检索到相关片段",
    }


def _load_chunks(ids: list[str]) -> dict[str, Any]:
    if not ids:
        return {}
    out: dict[str, Any] = {}
    for i in range(0, len(ids), 400):
        part = ids[i : i + 400]
        marks = ",".join("?" for _ in part)
        for r in db.query(f"SELECT id, doc_id, text, page, page_end, section FROM chunks WHERE id IN ({marks})", part):
            out[r["id"]] = r
    return out


def build_evidence(query: str, *, filters: SearchFilters | None = None, top_k: int | None = None) -> dict[str, Any]:
    """检索并构造带编号的引用证据。"""
    result = hybrid_search(query, filters=filters, top_k=top_k)
    evidence = []
    for i, r in enumerate(result["chunks"][: (top_k or 8)], 1):
        evidence.append(
            {
                "index": i,
                "chunk_id": r["chunk_id"],
                "doc_id": r["doc_id"],
                "title": r["doc_title"],
                "authors": r["doc_authors"],
                "year": r["doc_year"],
                "page": r["page"],
                "page_end": r["page_end"],
                "section": r["section"],
                "text": r["text"],
                "score": r["score"],
                "vector_score": r["vector_score"],
            }
        )
    result["evidence"] = evidence
    return result


def related_documents(doc_id: str, *, limit: int = 6) -> list[dict[str, Any]]:
    doc = db.get_document(doc_id, full=True)
    if not doc or not doc["allow_retrieval"]:
        return []
    candidates: dict[str, dict[str, Any]] = {}
    allowed = {
        r["id"] for r in db.query("SELECT id FROM documents WHERE id<>? AND status='ready' AND archived=0 AND allow_retrieval=1", (doc_id,))
    }
    sims = summary_index.similar_to_doc(doc_id, allowed_doc_ids=allowed, top_k=limit * 3)
    for did, score in sims:
        candidates[did] = {"id": did, "score": round(score, 4), "reasons": ["摘要语义相近"]}
    if not candidates:
        # 降级：用标题+摘要+关键词的哈希向量
        from .embeddings import hash_embedding

        text = " ".join([doc.get("title") or "", doc.get("abstract") or "", " ".join(doc.get("keywords") or []), " ".join(doc.get("tags") or [])])
        vec = hash_embedding(text, int(config.get_settings().get("embedding.dim") or 512))
        rows = db.query(
            "SELECT id,title,abstract,keywords FROM documents WHERE id IN (SELECT value FROM json_each(?)) LIMIT 500",
            (json.dumps(list(allowed)),),
        )
        for r in rows:
            other = db.doc_to_dict(r, full=True)
            if not other:
                continue
            t2 = " ".join([other.get("title") or "", other.get("abstract") or "", " ".join(other.get("keywords") or [])])
            v2 = hash_embedding(t2, vec.size)
            s = cosine(vec, v2)
            if s > 0.05:
                candidates[other["id"]] = {"id": other["id"], "score": round(s, 4), "reasons": ["主题词相近"]}
    # 标签/关键词 Jaccard 加权
    tags_a = set(doc.get("tags") or [])
    kw_a = set(k.lower() for k in (doc.get("keywords") or []))
    documents = db.get_documents(list(candidates), full=False)
    for did, item in list(candidates.items()):
        other = documents.get(did)
        if not other:
            candidates.pop(did, None)
            continue
        tags_b = set(other.get("tags") or [])
        kw_b = set(k.lower() for k in (other.get("keywords") or []))
        if tags_a or tags_b:
            j = len(tags_a & tags_b) / max(1, len(tags_a | tags_b))
            if j > 0:
                item["score"] = round(item["score"] * 0.8 + j * 0.5, 4)
                item["reasons"].append(f"{len(tags_a & tags_b)} 个共同标签")
        if kw_a or kw_b:
            j = len(kw_a & kw_b) / max(1, len(kw_a | kw_b))
            if j > 0:
                item["score"] = round(item["score"] + j * 0.15, 4)
                item["reasons"].append("关键词重叠")
        item["doc"] = {
            "id": other["id"],
            "title": other.get("title"),
            "authors": other.get("authors") or [],
            "year": other.get("year"),
            "keywords": other.get("keywords") or [],
            "collection": other.get("collection") or "",
        }
        item.setdefault("title", other.get("title"))
        item.setdefault("year", other.get("year"))
    out = sorted(candidates.values(), key=lambda x: -x["score"])[:limit]
    return out


def suggest(query: str, limit: int = 8) -> list[dict[str, str]]:
    q = (query or "").strip()
    if not q:
        return []
    like = f"%{q}%"
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for r in db.query("SELECT id, title FROM documents WHERE status='ready' AND archived=0 AND allow_retrieval=1 AND title LIKE ? ORDER BY year DESC LIMIT 5", (like,)):
        if r["title"] not in seen:
            seen.add(r["title"])
            out.append({"type": "文献", "text": r["title"], "doc_id": r["id"]})
    tag_counts: dict[str, int] = {}
    for r in db.query("SELECT tags FROM documents WHERE status='ready' AND archived=0 AND allow_retrieval=1 LIMIT 1000"):
        try:
            tags = json.loads(r["tags"] or "[]")
        except Exception:
            tags = []
        for t in tags:
            if q.lower() in str(t).lower():
                tag_counts[str(t)] = tag_counts.get(str(t), 0) + 1
    for t, _ in sorted(tag_counts.items(), key=lambda x: -x[1])[:5]:
        if t not in seen:
            seen.add(t)
            out.append({"type": "标签", "text": t, "doc_id": ""})
    for t in query_terms(q, 8)[:5]:
        if t not in seen and len(t) >= 2:
            seen.add(t)
            out.append({"type": "检索词", "text": t, "doc_id": ""})
    return out[:limit]


def collection_list() -> list[dict[str, Any]]:
    rows = db.query("SELECT collection, COUNT(*) AS n FROM documents WHERE status='ready' AND collection<>'' GROUP BY collection ORDER BY n DESC")
    return [{"name": r["collection"], "count": r["n"]} for r in rows]


def tag_list() -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for r in db.query("SELECT tags FROM documents WHERE status='ready'"):
        try:
            tags = json.loads(r["tags"] or "[]")
        except Exception:
            tags = []
        for t in tags:
            t = str(t).strip()
            if t:
                counts[t] = counts.get(t, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]


ReindexContext = tuple[int, str]


def reindex_status() -> dict[str, Any]:
    total = db.scalar("SELECT COUNT(*) FROM chunks", default=0)
    embedded = db.scalar("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL", default=0)
    return {"chunks": total, "embedded": embedded, "vector_index_size": chunk_index.size}
