"""统计 API：首页概览、存储占用、最近活动。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request

from .. import config, db, security

router = APIRouter(prefix="/api", tags=["stats"])


def _dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


@router.get("/stats")
def stats(request: Request) -> dict[str, Any]:
    owner = security.conversation_owner(request)
    admin = security.current_user(request).get("role") == "admin"
    scope = "" if admin else " AND confidentiality IN ('public','internal')"
    counts = dict(db.query_one(f"""
        WITH visible AS (SELECT id FROM conversations WHERE ? IS NULL OR owner_id=?)
        SELECT COUNT(*) FILTER (WHERE archived=0) AS documents,
               COUNT(*) FILTER (WHERE archived=0 AND status='ready') AS ready,
               COUNT(*) FILTER (WHERE archived=0 AND status IN ('queued','processing')) AS processing,
               COUNT(*) FILTER (WHERE archived=0 AND status='failed') AS failed,
               COUNT(*) FILTER (WHERE archived=1) AS archived,
               COUNT(*) FILTER (WHERE archived=0 AND favorite=1) AS favorite,
               COALESCE(SUM(page_count) FILTER (WHERE status='ready'), 0) AS pages,
               COUNT(DISTINCT collection) FILTER (WHERE archived=0 AND collection<>'') AS collections,
               (SELECT COUNT(*) FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE 1=1{scope.replace('confidentiality', 'd.confidentiality')}) AS chunks,
               (SELECT COUNT(*) FROM visible) AS conversations,
               (SELECT COUNT(*) FROM messages WHERE conversation_id IN visible) AS messages,
               (SELECT COUNT(*) FROM messages WHERE role='user' AND conversation_id IN visible) AS questions
        FROM documents WHERE 1=1{scope}
    """, (owner, owner)))
    tag_counter: dict[str, int] = {}
    for r in db.query(f"SELECT tags FROM documents WHERE archived=0 AND tags<>'[]'{scope}"):
        try:
            for t in json.loads(r["tags"] or "[]"):
                tag_counter[str(t)] = tag_counter.get(str(t), 0) + 1
        except Exception:
            continue
    counts["tags"] = len(tag_counter)
    top_tags = sorted(tag_counter.items(), key=lambda x: -x[1])[:12]

    recent_docs = []
    for r in db.query(f"SELECT id, title, authors, year, venue, status, page_count, collection, tags, created_at FROM documents WHERE archived=0{scope} ORDER BY created_at DESC LIMIT 6"):
        d = dict(r)
        try:
            d["authors"] = json.loads(d.get("authors") or "[]")
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["authors"], d["tags"] = [], []
        recent_docs.append(d)

    recent_convs = []
    for r in db.query(
        "SELECT c.id, c.title, c.updated_at, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS messages FROM conversations c "
        "WHERE (? IS NULL OR c.owner_id=?) ORDER BY c.updated_at DESC LIMIT 5", (owner, owner)
    ):
        recent_convs.append(dict(r))

    ready_docs = db.query(f"SELECT summary_json FROM documents WHERE status='ready' AND archived=0 AND allow_retrieval=1{scope} ORDER BY created_at DESC LIMIT 40")
    suggested: list[str] = []
    seen: set[str] = set()
    for r in ready_docs:
        try:
            data = json.loads(r["summary_json"] or "{}")
        except Exception:
            continue
        for q in data.get("suggested_questions") or []:
            q = str(q).strip()
            if q and q not in seen:
                seen.add(q)
                suggested.append(q)

    mode = config.llm_mode()
    emb = config.resolve_embedding_config()
    storage = {
        "files_bytes": _dir_size(config.FILES_DIR),
        "db_bytes": config.DB_PATH.stat().st_size if config.DB_PATH.exists() else 0,
        "cache_bytes": _dir_size(config.PAGE_CACHE_DIR),
    }
    status_breakdown = {r["status"]: r["n"] for r in db.query(f"SELECT status, COUNT(*) AS n FROM documents WHERE archived=0{scope} GROUP BY status")}
    return {
        "counts": counts,
        "status_breakdown": status_breakdown,
        "top_tags": [{"tag": t, "count": c} for t, c in top_tags],
        "recent_documents": recent_docs,
        "recent_conversations": recent_convs,
        "suggested_questions": suggested[:8],
        "llm": {"mode": mode, "demo": mode == "demo", "model": config.get_settings().get("llm.model")},
        "embedding": {"provider": emb["provider"], "model": emb["model"]},
        "storage": storage,
        "app": {"name": config.APP_NAME, "version": config.VERSION},
    }
