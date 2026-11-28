"""问答 API：SSE 流式 RAG 回答、对比阅读、会话管理。"""
from __future__ import annotations

import json
import time
from typing import Any, Iterator, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import config, db, security
from ..llm import LLMService, extract_citation_indices
from ..retrieval import SearchFilters, allowed_documents, build_evidence, hybrid_search, suggest

router = APIRouter(prefix="/api", tags=["chat"])


class ChatRequest(BaseModel):
    question: str
    conversation_id: str | None = None
    mode: Literal["answer", "compare"] = "answer"
    doc_ids: list[str] = Field(default_factory=list)
    analysis: Literal["synthesis", "methods", "validation"] = "synthesis"
    focus_chunk: str | None = None
    category: str = ""
    collection: str = ""
    tags: list[str] = Field(default_factory=list)
    year_from: int | None = None
    year_to: int | None = None
    top_k: int | None = Field(default=None, ge=1, le=40)


class ConversationPatch(BaseModel):
    title: str


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _conversation(conv_id: str, request: Request) -> dict[str, Any]:
    owner = security.conversation_owner(request)
    row = db.query_one("SELECT * FROM conversations WHERE id=? AND (? IS NULL OR owner_id=?)",
                       (conv_id, owner, owner))
    if not row:
        raise HTTPException(status_code=404, detail="会话不存在")
    return dict(row)


def _ensure_conversation(previous: dict | None, question: str, scope: dict, user_id: str) -> dict:
    serialized = json.dumps(scope, ensure_ascii=False)
    if previous:
        if previous["scope"] != serialized:
            db.execute("UPDATE conversations SET scope=? WHERE id=?", (serialized, previous["id"]))
        return previous
    cid = db.new_id("conv")
    now = db.now_iso()
    title = question.strip().replace("\n", " ")[:48] or "新对话"
    db.execute(
        "INSERT INTO conversations(id, title, scope, created_at, updated_at, owner_id) VALUES(?,?,?,?,?,?)",
        (cid, title, serialized, now, now, user_id),
    )
    return {"id": cid, "title": title, "scope": json.dumps(scope, ensure_ascii=False)}


def _history(conv_id: str, limit: int = 8) -> list[dict[str, str]]:
    rows = db.query("SELECT role, content FROM messages WHERE conversation_id=? ORDER BY created_at DESC LIMIT ?", (conv_id, limit))
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def _save_message(conv_id: str, role: str, content: str, *, citations: list[dict[str, Any]] | None = None, mode: str = "answer", model: str = "", latency_ms: int = 0) -> str:
    mid = db.new_id("msg")
    now = db.now_iso()
    db.execute(
        "INSERT INTO messages(id, conversation_id, role, content, citations, mode, model, latency_ms, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (mid, conv_id, role, content, json.dumps(citations or [], ensure_ascii=False), mode, model, latency_ms, now),
    )
    db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
    return mid


def _evidence_public(evidence: list[dict[str, Any]], cited: set[int] | None = None) -> list[dict[str, Any]]:
    out = []
    for ev in evidence:
        out.append(
            {
                "index": ev["index"],
                "chunk_id": ev["chunk_id"],
                "doc_id": ev["doc_id"],
                "title": ev["title"],
                "authors": ev.get("authors") or [],
                "year": ev.get("year"),
                "page": ev.get("page"),
                "page_end": ev.get("page_end"),
                "section": ev.get("section") or "",
                "text": (ev.get("text") or "")[:1400],
                "score": ev.get("score"),
                "cited": bool(cited and ev["index"] in cited),
            }
        )
    return out


@router.post("/chat")
def chat(payload: ChatRequest, request: Request):
    question = (payload.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    user = security.current_user(request)
    settings = config.get_settings()
    scope = {
        "doc_ids": payload.doc_ids,
        "focus_chunk": payload.focus_chunk,
        "category": payload.category,
        "collection": payload.collection,
        "tags": payload.tags,
        "year_from": payload.year_from,
        "year_to": payload.year_to,
    }
    history = []
    previous = _conversation(payload.conversation_id, request) if payload.conversation_id else None
    if previous:
        previous_scope = json.loads(previous["scope"] or "{}")
        if all(previous_scope.get(k, v) == v for k, v in scope.items()):
            history = _history(payload.conversation_id, 8)
    llm = LLMService(settings)
    disclaimer = str(settings.get("chat.disclaimer") or "")
    min_score = float(settings.get("retrieval.min_score") or 0.18)
    demo = llm.demo
    filters = SearchFilters(
        q=question,
        doc_ids=payload.doc_ids,
        category=payload.category,
        collection=payload.collection,
        tags=payload.tags,
        year_from=payload.year_from,
        year_to=payload.year_to,
        mode="hybrid",
        confidentiality=security.readable_confidentialities(user),
    )
    rewrite = question
    if history:
        try:
            rewrite = llm.rewrite_query(question, history) or question
        except Exception:
            rewrite = question
    search_query = rewrite if len(rewrite) >= 2 else question
    # live 模式下做一次查询扩展，弥补哈希向量语义弱的问题；失败不影响主流程
    if not demo and len(search_query) >= 4:
        try:
            expanded = llm.expand_query(search_query)
            extra = [str(k).strip() for k in (expanded.get("keywords") or []) if str(k).strip()][:5]
            extra = [k for k in extra if k.lower() not in search_query.lower() and 1 < len(k) <= 24]
            if extra:
                search_query = f"{search_query} {' '.join(extra)}"
        except Exception:
            pass
    # 中文提问 + 英文文献库：补一条英文检索式，否则 BM25 关键词通道完全打空
    search_queries = [search_query]
    if not demo:
        try:
            translated = llm.translate_query(question)
            if translated and translated.lower() not in search_query.lower():
                search_queries.append(translated)
        except Exception:
            pass
    t0 = time.time()

    if payload.mode == "compare":
        result, docs, evidence, refusal = _prepare_compare(search_query, filters, payload, llm)
    else:
        results = [build_evidence(q, filters=filters, top_k=payload.top_k) for q in search_queries]
        result = _merge_results(results, int(payload.top_k or 8)) if len(results) > 1 else results[0]
        evidence = result.get("evidence") or []
        if payload.focus_chunk:
            row = db.query_one("SELECT id,doc_id,page,page_end,section,text FROM chunks WHERE id=?", (payload.focus_chunk,))
            doc = allowed_documents(filters).get(row["doc_id"]) if row else None
            if not doc:
                raise HTTPException(422, "所选检索片段已不可用或超出当前范围")
            focus = dict(row) | {"chunk_id": row["id"], "title": doc["title"], "authors": doc["authors"], "year": doc["year"]}
            evidence = ([focus] + [e for e in evidence if e["chunk_id"] != row["id"]])[:payload.top_k or 8]
            for index, item in enumerate(evidence, 1):
                item["index"] = index
        docs = []
        refusal = ""
        confidence = float(result.get("confidence") or 0)
        chunks = result.get("chunks") or []
        kw_hits = sum(1 for c in chunks if c.get("keyword_rank") is not None and c["keyword_rank"] < 12)
        strong = kw_hits >= 2 and len(evidence) >= 3
        hard_min = 0.04 if demo else 0.10
        soft_min = 0.05 if demo else min_score

        def _refusal_text(reason: str = "") -> str:
            text = (
                "当前知识库中没有检索到足以支撑这个问题的资料，因此不能给出有依据的回答。\n\n"
                "可以尝试：\n"
                "1. 换用更具体的关键词（研究对象、方法名、行业术语）；\n"
                "2. 在「文库」中上传相关 PDF 并等待解析完成；\n"
                "3. 放宽检索范围（合集、年份、标签）后重试。"
            )
            if reason:
                text += f"\n\n> 检索提示：{reason}"
            return text

        if not evidence or (not payload.focus_chunk and confidence < hard_min):
            refusal = _refusal_text(result.get("empty_reason") or "")
        elif not payload.focus_chunk and confidence < soft_min and not strong:
            # 临界区间：让模型做一次“资料是否够用”的轻量审核，避免因哈希向量分数偏低而误拒
            verdict = None
            if not demo:
                try:
                    verdict = llm.evidence_sufficient(question, evidence)
                except Exception:
                    verdict = None
            if verdict is False or verdict is None:
                refusal = _refusal_text("证据与问题的匹配度较低")

    confidence = float(result.get("confidence") or 0)

    conv = _ensure_conversation(previous, question, scope, user["id"])
    conv_id = conv["id"]

    def gen() -> Iterator[str]:
        started = time.time()
        answer_parts: list[str] = []
        error_text = ""
        citation_failure = ""
        _save_message(conv_id, "user", question, mode=payload.mode, model="")
        try:
            yield _sse(
                "meta",
                {
                    "conversation_id": conv_id,
                    "conversation_title": conv["title"],
                    "question": question,
                    "rewritten_query": rewrite if rewrite != question else "",
                    "mode": payload.mode,
                    "scope": filters.label(),
                    "confidence": confidence,
                    "demo": demo,
                    "model": "demo-extractive" if demo else llm.model,
                    "evidence": _evidence_public(evidence),
                    "docs": docs,
                    "disclaimer": disclaimer,
                },
            )
            if refusal:
                for i in range(0, len(refusal), 40):
                    piece = refusal[i : i + 40]
                    answer_parts.append(piece)
                    yield _sse("delta", {"text": piece})
            elif payload.mode == "compare":
                for piece in llm.compare_stream(question=question, docs=docs, evidence=evidence):
                    if piece:
                        answer_parts.append(piece)
                        yield _sse("delta", {"text": piece})
            else:
                for piece in llm.answer_stream(question=question, evidence=evidence, history=history, scope_label=filters.label(), analysis=payload.analysis):
                    if piece:
                        answer_parts.append(piece)
                        yield _sse("delta", {"text": piece})
        except Exception as exc:  # 网络中断、密钥错误等
            error_text = f"{type(exc).__name__}: {exc}"
            note = f"\n\n> 生成中断：{error_text}\n> 请检查设置中的大模型配置，或稍后重试。"
            answer_parts.append(note)
            yield _sse("delta", {"text": note})
        # 统一追加免责声明（不在 finally 中 yield，避免客户端断开时触发 RuntimeError）
        if not error_text and not refusal and not _answer_is_refusal("".join(answer_parts)):
            indices = set(extract_citation_indices("".join(answer_parts)))
            invalid = indices - {ev["index"] for ev in evidence}
            if not indices or invalid:
                citation_failure = "本次回答的关键结论缺少可核对的引文，请结合下方原文重新提问。"
                answer_parts = [citation_failure]
        if disclaimer:
            tail = f"\n\n> {disclaimer}"
            answer_parts.append(tail)
            yield _sse("delta", {"text": tail})
        answer = "".join(answer_parts).strip()
        cited = set(extract_citation_indices(answer))
        citations = _evidence_public(evidence, cited)
        latency = int((time.time() - started) * 1000)
        mid = _save_message(
            conv_id,
            "assistant",
            answer,
            citations=citations,
            mode=payload.mode,
            model="demo-extractive" if demo else llm.model,
            latency_ms=latency,
        )
        if bool(settings.get("security.audit_queries")):
            db.audit("chat", conv_id, question[:300], actor=user.get("username", "local"), ip=security.client_ip(request))
        yield _sse(
            "done",
            {
                "conversation_id": conv_id,
                "message_id": mid,
                "answer": answer,
                "citations": citations,
                "latency_ms": latency,
                "error": error_text,
                "refused": bool(refusal or citation_failure) or _answer_is_refusal(answer),
            },
        )

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


_REFUSAL_HINTS = ("没有检索到", "没有足够依据", "没有足够的信息", "无法回答", "无法给出", "资料中没有", "不足以支撑", "没有相关")


def _answer_is_refusal(answer: str) -> bool:
    head = (answer or "")[:260]
    return any(h in head for h in _REFUSAL_HINTS)


def _merge_results(results: list[dict[str, Any]], top_k: int) -> dict[str, Any]:
    """合并多个检索式的结果（中文原句 + 英文检索式），按片段最高分去重排序。"""
    evidence_map: dict[str, dict[str, Any]] = {}
    for r in results:
        for ev in r.get("evidence") or []:
            key = ev.get("chunk_id")
            if not key:
                continue
            old = evidence_map.get(key)
            if old is None or float(ev.get("score") or 0) > float(old.get("score") or 0):
                evidence_map[key] = dict(ev)
    ordered = sorted(evidence_map.values(), key=lambda e: -float(e.get("score") or 0))[:top_k]
    for i, ev in enumerate(ordered, 1):
        ev["index"] = i

    chunk_map: dict[str, dict[str, Any]] = {}
    for r in results:
        for c in r.get("chunks") or []:
            key = c.get("chunk_id")
            if not key:
                continue
            old = chunk_map.get(key)
            if old is None or float(c.get("score") or 0) > float(old.get("score") or 0):
                chunk_map[key] = c
    chunks = sorted(chunk_map.values(), key=lambda c: -float(c.get("score") or 0))

    docs: dict[str, dict[str, Any]] = {}
    for r in results:
        for d in r.get("docs") or []:
            if d.get("id") not in docs:
                docs[d["id"]] = d
    return {
        "chunks": chunks,
        "evidence": ordered,
        "confidence": max((float(r.get("confidence") or 0) for r in results), default=0.0),
        "docs": list(docs.values()),
        "empty_reason": "" if ordered else "未检索到相关片段",
        "mode": "hybrid",
        "terms": (results[0].get("terms") or []) if results else [],
        "took_ms": sum(int(r.get("took_ms") or 0) for r in results),
        "total": len(chunks),
    }


def _prepare_compare(question: str, filters: SearchFilters, payload: ChatRequest, llm: LLMService) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], str]:
    if payload.doc_ids:
        allowed = allowed_documents(filters)
        requested = [allowed[i] for i in dict.fromkeys(payload.doc_ids) if i in allowed]
        docs = [
            {"id": d["id"], "title": d.get("title"), "year": d.get("year"), "authors": d.get("authors") or [], "abstract": d.get("abstract") or ""}
            for d in requested
            if d
        ][:4]
        evidence: list[dict[str, Any]] = []
        idx = 1
        scores = []
        for d in docs:
            sub = hybrid_search(question, filters=SearchFilters(q=question, doc_ids=[d["id"]], mode="hybrid", confidentiality=filters.confidentiality), top_k=3)
            scores.append(sub["confidence"])
            for ev in (sub.get("chunks") or [])[:3]:
                item = dict(ev)
                item["index"] = idx
                item.setdefault("doc_id", d["id"])
                item.setdefault("title", d.get("title"))
                item.setdefault("year", d.get("year"))
                item.setdefault("authors", d.get("authors") or [])
                evidence.append(item)
                idx += 1
        docs = [d for d in docs if any(item["doc_id"] == d["id"] for item in evidence)]
        result = {"confidence": min(scores, default=0.0), "chunks": evidence, "empty_reason": "" if evidence else "没有检索到可对比的片段"}
    else:
        result = build_evidence(question, filters=filters, top_k=12)
        seen: dict[str, dict[str, Any]] = {}
        for ev in result.get("evidence") or []:
            if ev["doc_id"] not in seen:
                doc = db.get_document(ev["doc_id"], full=False)
                if doc:
                    seen[ev["doc_id"]] = {
                        "id": doc["id"],
                        "title": doc.get("title"),
                        "year": doc.get("year"),
                        "authors": doc.get("authors") or [],
                        "abstract": doc.get("abstract") or "",
                    }
        docs = list(seen.values())[:4]
        selected = {d["id"] for d in docs}
        evidence = [e for e in result.get("evidence", []) if e["doc_id"] in selected]
        for index, item in enumerate(evidence, 1):
            item["index"] = index
    refusal = ""
    if len(docs) < 2:
        refusal = "对比阅读至少需要 2 篇相关文献。请先在「文库」中上传更多文献，或在检索页勾选 2 篇以上文献后发起对比。"
    elif not evidence:
        refusal = "没有检索到可用于对比的正文片段，请尝试更换问题或在文献详情页使用「对比」功能。"
    return result, docs, evidence, refusal


@router.get("/conversations")
def list_conversations(request: Request, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    owner = security.conversation_owner(request)
    rows = db.query(
        "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count, "
        "(SELECT content FROM messages m WHERE m.conversation_id=c.id AND m.role='user' ORDER BY m.created_at ASC LIMIT 1) AS first_question "
        "FROM conversations c WHERE (? IS NULL OR c.owner_id=?) ORDER BY c.updated_at DESC LIMIT ?",
        (owner, owner, limit),
    )
    items = []
    for r in rows:
        d = dict(r)
        try:
            d["scope"] = json.loads(d.get("scope") or "{}")
        except Exception:
            d["scope"] = {}
        items.append(d)
    return {"items": items}


@router.get("/conversations/{conv_id}")
def get_conversation(conv_id: str, request: Request) -> dict[str, Any]:
    conv = _conversation(conv_id, request)
    messages = []
    for r in db.query("SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at ASC", (conv_id,)):
        d = dict(r)
        try:
            d["citations"] = json.loads(d.get("citations") or "[]")
        except Exception:
            d["citations"] = []
        messages.append(d)
    out = dict(conv)
    try:
        out["scope"] = json.loads(out.get("scope") or "{}")
    except Exception:
        out["scope"] = {}
    out["messages"] = messages
    return out


@router.patch("/conversations/{conv_id}")
def rename_conversation(conv_id: str, payload: ConversationPatch, request: Request) -> dict[str, Any]:
    _conversation(conv_id, request)
    title = payload.title.strip()[:80]
    if not title:
        raise HTTPException(status_code=400, detail="标题不能为空")
    db.execute("UPDATE conversations SET title=?, updated_at=? WHERE id=?", (title, db.now_iso(), conv_id))
    return {"ok": True}


@router.delete("/conversations/{conv_id}")
def delete_conversation(conv_id: str, request: Request) -> dict[str, Any]:
    _conversation(conv_id, request)
    db.execute("DELETE FROM messages WHERE conversation_id=?", (conv_id,))
    db.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
    user = security.current_user(request)
    db.audit("delete_conversation", conv_id, "", actor=user.get("username", "local"))
    return {"ok": True}


@router.get("/chat/suggestions")
def chat_suggestions(limit: int = Query(6, ge=1, le=12)) -> dict[str, Any]:
    """从已解析文献的「可继续追问」中汇总首页问题建议。"""
    out: list[str] = []
    seen: set[str] = set()
    for r in db.query("SELECT summary_json FROM documents WHERE status='ready' AND archived=0 AND allow_retrieval=1 ORDER BY created_at DESC LIMIT 30"):
        try:
            data = json.loads(r["summary_json"] or "{}")
        except Exception:
            continue
        for q in data.get("suggested_questions") or []:
            q = str(q).strip()
            if q and q not in seen:
                seen.add(q)
                out.append(q)
            if len(out) >= limit:
                return {"items": out}
    generic = [
        "这些文献共同关注的核心问题是什么？",
        "帮我梳理一下该方向的研究脉络与主要方法。",
        "现有研究还存在哪些空白，可以作为博士论文选题？",
        "对比几篇文献在研究方法与数据上的差异。",
    ]
    for g in generic:
        if g not in seen:
            out.append(g)
        if len(out) >= limit:
            break
    return {"items": out}


@router.get("/chat/suggest")
def chat_suggest(q: str = "") -> dict[str, Any]:
    return {"items": suggest(q, 8)}
