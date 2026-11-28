"""检索 API：混合检索、输入联想、查询扩展、相关文献、筛选器。"""
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from .. import config, db, security
from ..llm import LLMService
from ..retrieval import (
    SearchFilters,
    hybrid_search,
    related_documents,
    suggest,
)
from ..security import current_user

router = APIRouter(prefix="/api", tags=["search"])

_CJK = re.compile(r"[\u4e00-\u9fff]")
_TRANSLATION_CACHE: dict[str, str] = {}


def _translate(q: str) -> str:
    """中文检索词 → 英文检索式（英文文献库必需）。带内存缓存，失败静默。"""
    if not _CJK.search(q or ""):
        return ""
    if q in _TRANSLATION_CACHE:
        return _TRANSLATION_CACHE[q]
    out = ""
    try:
        llm = LLMService()
        if not llm.demo:
            out = llm.translate_query(q)
    except Exception:
        out = ""
    if len(_TRANSLATION_CACHE) > 300:
        _TRANSLATION_CACHE.clear()
    if out:
        _TRANSLATION_CACHE[q] = out
    return out


def _merge_chunks(first: dict[str, Any], second: dict[str, Any], top_k: int) -> dict[str, Any]:
    merged: dict[str, dict[str, Any]] = {}
    for src in (first, second):
        for c in src.get("chunks") or []:
            key = c.get("chunk_id")
            if not key:
                continue
            old = merged.get(key)
            if old is None or float(c.get("score") or 0) > float(old.get("score") or 0):
                merged[key] = c
    chunks = sorted(merged.values(), key=lambda c: -float(c.get("score") or 0))[:top_k]
    docs: dict[str, dict[str, Any]] = {}
    for src in (first, second):
        for d in src.get("docs") or []:
            if d.get("id") and d["id"] not in docs:
                docs[d["id"]] = d
    terms: list[str] = []
    for t in (first.get("terms") or []) + (second.get("terms") or []):
        if t not in terms:
            terms.append(t)
    return {
        "chunks": chunks,
        "confidence": max(float(first.get("confidence") or 0), float(second.get("confidence") or 0)),
        "terms": terms[:24],
        "took_ms": int(first.get("took_ms") or 0) + int(second.get("took_ms") or 0),
        "mode": first["mode"],
        "docs": list(docs.values()),
        "total": len(chunks),
        "empty_reason": "" if chunks else (first.get("empty_reason") or second.get("empty_reason") or ""),
        "translated": True,
    }



def _filters(
    *,
    q: str = "",
    mode: str = "hybrid",
    collection: str = "",
    category: str = "",
    tags: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    doc_type: str = "",
    favorite: bool = False,
    include_archived: bool = False,
    doc_ids: str = "",
    confidentiality: list[str] | None = None,
) -> SearchFilters:
    return SearchFilters(
        q=q,
        mode=mode if mode in {"hybrid", "keyword", "vector"} else "hybrid",
        category=category.strip(),
        collection=collection.strip(),
        tags=[t.strip() for t in tags.replace("，", ",").split(",") if t.strip()][:8],
        year_from=year_from,
        year_to=year_to,
        doc_type=doc_type.strip(),
        favorite=favorite,
        include_archived=include_archived,
        doc_ids=[i.strip() for i in doc_ids.split(",") if i.strip()][:50],
        confidentiality=list(confidentiality or []),
    )


@router.get("/search")
def search(
    request: Request,
    q: str = "",
    mode: str = "hybrid",
    collection: str = "",
    category: str = "",
    tags: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    doc_type: str = "",
    favorite: bool = False,
    include_archived: bool = False,
    doc_ids: str = "",
    top_k: int = Query(20, ge=1, le=60),
) -> dict[str, Any]:
    query = q.strip()
    user = security.current_user(request)
    filters = _filters(
        q=query,
        mode=mode,
        category=category.strip(),
        collection=collection,
        tags=tags,
        year_from=year_from,
        year_to=year_to,
        doc_type=doc_type,
        favorite=favorite,
        include_archived=include_archived,
        doc_ids=doc_ids,
        confidentiality=security.readable_confidentialities(user),
    )
    if not query:
        return {"q": "", "chunks": [], "docs": [], "confidence": 0.0, "terms": [], "took_ms": 0, "total": 0, "mode": filters.mode, "scope": filters.label(), "empty_reason": "请输入检索词"}
    result = hybrid_search(query, filters=filters, top_k=top_k, mode=filters.mode)
    if filters.mode in {"hybrid", "keyword"}:
        translated = _translate(query)
        if translated and translated.lower() != query.lower():
            second = hybrid_search(translated, filters=filters, top_k=top_k, mode=filters.mode)
            result = _merge_chunks(result, second, top_k)
    # 附上文献级的轻量信息，减少前端二次请求
    doc_map: dict[str, dict[str, Any]] = {}
    doc_ids = list(dict.fromkeys(chunk["doc_id"] for chunk in result["chunks"]))
    for did, doc in db.get_documents(doc_ids, full=False).items():
        doc_map[did] = {
            "id": did,
            "title": doc.get("title"),
            "authors": doc.get("authors") or [],
            "year": doc.get("year"),
            "venue": doc.get("venue") or "",
            "tags": doc.get("tags") or [],
            "collection": doc.get("collection") or "",
            "doc_type": doc.get("doc_type"),
            "page_count": doc.get("page_count") or 0,
        }
    result["docs"] = [dict(doc, hits=sum(item["doc_id"] == did for item in result["chunks"]),
                           best_page=next(item["page"] for item in result["chunks"] if item["doc_id"] == did))
                      for did in doc_ids if (doc := doc_map.get(did))]
    result["doc_map"] = doc_map
    result["scope"] = filters.label()
    user = current_user(request)
    if bool(config.get_settings().get("security.audit_queries")):
        db.audit("search", "", query[:300], actor=user.get("username", "local"))
    return result


@router.get("/search/suggest")
def search_suggest(q: str = "") -> dict[str, Any]:
    return {"items": suggest(q, 8)}


class ExpandRequest(BaseModel):
    q: str = ""
    related: bool = True
    category: str = ""
    collection: str = ""
    tags: str = ""
    year_from: int | None = None
    year_to: int | None = None


@router.post("/search/expand")
def expand(req: ExpandRequest, request: Request) -> dict[str, Any]:
    q = (req.q or "").strip()
    if not q:
        return {"queries": [], "keywords": [], "related": [], "related_docs": []}
    llm = LLMService()
    data = llm.expand_query(q)
    related_docs = []
    if req.related:
        hits = hybrid_search(q, top_k=24, filters=_filters(category=req.category, collection=req.collection,
                                                           tags=req.tags, year_from=req.year_from, year_to=req.year_to,
                                                           confidentiality=security.readable_confidentialities(security.current_user(request))))
        seen: set[str] = set()
        for chunk in hits["chunks"]:
            did = chunk["doc_id"]
            if did in seen:
                continue
            seen.add(did)
            doc = db.get_document(did, full=False)
            if doc:
                related_docs.append(
                    {
                        "id": did,
                        "title": doc.get("title"),
                        "year": doc.get("year"),
                        "authors": doc.get("authors") or [],
                        "score": chunk["score"],
                        "section": chunk.get("section"),
                        "page": chunk.get("page"),
                        "snippet": chunk.get("snippet"),
                    }
                )
            if len(related_docs) >= 6:
                break
    return {
        "queries": data.get("queries") or [],
        "keywords": data.get("keywords") or [],
        "related": data.get("related") or [],
        "related_docs": related_docs,
        "mode": "demo" if llm.demo else "live",
    }


@router.get("/search/related/{doc_id}")
def related(doc_id: str, request: Request, limit: int = Query(6, ge=1, le=20)) -> dict[str, Any]:
    doc = db.get_document(doc_id)
    security.enforce_doc_access(security.current_user(request), doc)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    return {"doc_id": doc_id, "items": related_documents(doc_id, limit=limit)}


@router.get("/filters")
def filters(request: Request) -> dict[str, Any]:
    admin = security.current_user(request).get("role") == "admin"
    scope = "" if admin else " AND confidentiality IN ('public','internal')"
    scope_d = "" if admin else " AND d.confidentiality IN ('public','internal')"
    years = [{"year": r["year"], "count": r["n"]} for r in db.query(
        f"SELECT year, COUNT(*) AS n FROM documents WHERE status='ready' AND year IS NOT NULL{scope} GROUP BY year ORDER BY year DESC")]
    types = [{"type": r["doc_type"], "count": r["n"]} for r in db.query(
        f"SELECT doc_type, COUNT(*) AS n FROM documents WHERE status='ready'{scope} GROUP BY doc_type ORDER BY n DESC")]
    collections = [{"name": r["collection"], "count": r["n"]} for r in db.query(
        f"SELECT collection, COUNT(*) AS n FROM documents WHERE status='ready' AND collection<>''{scope} GROUP BY collection ORDER BY n DESC")]
    tag_counts: dict[str, int] = {}
    for row in db.query(f"SELECT tags FROM documents WHERE status='ready'{scope}"):
        try:
            names = json.loads(row["tags"] or "[]")
        except Exception:
            names = []
        for name in names:
            name = str(name).strip()
            if name:
                tag_counts[name] = tag_counts.get(name, 0) + 1
    tags = [{"tag": t, "count": n} for t, n in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:60]]
    return {
        "categories": [dict(r) for r in db.query(
            "SELECT j.value AS name,COUNT(*) AS count FROM documents d,json_each(d.categories) j "
            f"WHERE d.archived=0{scope_d} GROUP BY j.value ORDER BY count DESC,name"
        )],
        "collections": collections,
        "tags": tags,
        "years": years,
        "types": types,
        "statuses": {
            "ready": int(db.scalar(f"SELECT COUNT(*) FROM documents WHERE status='ready' AND archived=0{scope}", default=0)),
            "processing": int(db.scalar(f"SELECT COUNT(*) FROM documents WHERE status IN ('queued','processing') AND archived=0{scope}", default=0)),
            "failed": int(db.scalar(f"SELECT COUNT(*) FROM documents WHERE status='failed' AND archived=0{scope}", default=0)),
            "archived": int(db.scalar(f"SELECT COUNT(*) FROM documents WHERE archived=1{scope}", default=0)),
            "favorite": int(db.scalar(f"SELECT COUNT(*) FROM documents WHERE favorite=1 AND archived=0{scope}", default=0)),
            "all": int(db.scalar(f"SELECT COUNT(*) FROM documents WHERE archived=0{scope}", default=0)),
        },
    }
