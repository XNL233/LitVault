"""后台任务 API：任务列表、详情、进度轮询。"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from .. import db, jobs, security

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("")
def list_jobs(request: Request, status: str = "", limit: int = Query(30, ge=1, le=100)) -> dict[str, Any]:
    security.require_admin(request)
    if status:
        rows = db.query("SELECT * FROM jobs WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit))
    else:
        rows = db.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
    items = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d.get("payload") or "{}")
        except Exception:
            d["payload"] = {}
        items.append(d)
    return {"items": items, "active": jobs.active()}


@router.get("/active")
def active_jobs(request: Request) -> dict[str, Any]:
    security.require_admin(request)
    return {"items": jobs.active()}


@router.get("/{job_id}")
def get_job(job_id: str, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    doc = db.get_document(job.get("doc_id") or "", full=False) if job.get("doc_id") else None
    job["document"] = doc
    return job


@router.get("/{job_id}/events")
async def job_events(job_id: str, request: Request) -> StreamingResponse:
    security.require_admin(request)
    if not jobs.get(job_id):
        raise HTTPException(status_code=404, detail="任务不存在")

    async def gen() -> AsyncIterator[str]:
        last = ""
        for _ in range(600):  # 最多约 10 分钟
            job = jobs.get(job_id)
            if not job:
                yield f"event: error\ndata: {json.dumps({'detail': '任务不存在'}, ensure_ascii=False)}\n\n"
                return
            snapshot = json.dumps(
                {
                    "id": job["id"],
                    "status": job["status"],
                    "progress": job["progress"],
                    "stage": job["stage"],
                    "error": job["error"],
                    "doc_id": job["doc_id"],
                },
                ensure_ascii=False,
            )
            if snapshot != last:
                last = snapshot
                yield f"event: progress\ndata: {snapshot}\n\n"
            if job["status"] in {"done", "failed"}:
                yield f"event: done\ndata: {snapshot}\n\n"
                return
            await asyncio.sleep(1.0)
        yield "event: timeout\ndata: {\"detail\": \"等待超时\"}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
