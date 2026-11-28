"""轻量后台任务队列：单机线程池 + SQLite 任务表，支持进度查询与中断恢复。"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from . import db

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="litvault-job")
_handlers: dict[str, Callable[..., None]] = {}
log = logging.getLogger(__name__)


def register(kind: str, handler: Callable[..., None]) -> None:
    _handlers[kind] = handler


def submit(kind: str, *, doc_id: str = "", payload: dict[str, Any] | None = None) -> str:
    job_id = db.new_id("job")
    now = db.now_iso()
    with db.get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if doc_id:
            if not conn.execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone():
                raise ValueError("文献不存在")
            active_job = conn.execute(
                "SELECT id, kind FROM jobs WHERE doc_id=? AND status IN ('queued','running')",
                (doc_id,),
            ).fetchone()
            if active_job:
                if active_job["kind"] == kind:
                    return active_job["id"]
                raise ValueError("文献已有任务正在执行")
            if kind == "ingest":
                conn.execute(
                    "UPDATE documents SET status='queued', progress=0, stage='排队中', error='', updated_at=? WHERE id=?",
                    (now, doc_id),
                )
        conn.execute(
            "INSERT INTO jobs(id, doc_id, kind, status, progress, stage, error, payload, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (job_id, doc_id, kind, "queued", 0, "排队中", "", json.dumps(payload or {}, ensure_ascii=False), now, now),
        )
    _executor.submit(_run, job_id, kind, doc_id, payload or {})
    return job_id


def _run(job_id: str, kind: str, doc_id: str, payload: dict[str, Any]) -> None:
    if not get(job_id):
        return
    update(job_id, status="running", progress=2, stage="启动")
    handler = _handlers.get(kind)
    if handler is None:
        update(job_id, status="failed", error=f"未知任务类型：{kind}")
        return
    try:
        handler(job_id=job_id, doc_id=doc_id, payload=payload)
        update(job_id, status="done", progress=100, stage="完成")
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        if doc_id and kind == "ingest":
            _set_doc(doc_id, status="failed", error=err, stage="失败", progress=0)
        update(job_id, status="failed", error=err, stage="失败")
        log.exception("任务失败 %s (%s)", job_id, kind)


def update(job_id: str, *, status: str | None = None, progress: int | None = None, stage: str | None = None, error: str | None = None) -> None:
    fields = []
    params: list[Any] = []
    for key, value in (("status", status), ("progress", progress), ("stage", stage), ("error", error)):
        if value is not None:
            fields.append(f"{key}=?")
            params.append(value)
    if not fields:
        return
    fields.append("updated_at=?")
    params.append(db.now_iso())
    params.append(job_id)
    try:
        db.execute(f"UPDATE jobs SET {', '.join(fields)} WHERE id=?", params)
    except Exception:
        log.exception("更新任务状态失败 %s", job_id)


def progress(job_id: str, percent: int, stage: str, doc_id: str = "") -> None:
    update(job_id, progress=max(0, min(99, int(percent))), stage=stage)
    if doc_id:
        _set_doc(doc_id, status="processing", progress=max(0, min(99, int(percent))), stage=stage)


def _set_doc(doc_id: str, **fields: Any) -> None:
    if not fields:
        return
    keys = list(fields.keys())
    params = [fields[k] for k in keys]
    keys.append("updated_at")
    params.append(db.now_iso())
    params.append(doc_id)
    db.execute(f"UPDATE documents SET {', '.join(f'{k}=?' for k in keys)} WHERE id=?", params)


def get(job_id: str) -> dict[str, Any] | None:
    row = db.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not row:
        return None
    d = dict(row)
    try:
        d["payload"] = json.loads(d.get("payload") or "{}")
    except Exception:
        d["payload"] = {}
    return d


def for_doc(doc_id: str, limit: int = 10) -> list[dict[str, Any]]:
    rows = db.query("SELECT * FROM jobs WHERE doc_id=? ORDER BY created_at DESC LIMIT ?", (doc_id, limit))
    return [dict(r) for r in rows]


def active() -> list[dict[str, Any]]:
    rows = db.query("SELECT * FROM jobs WHERE status IN ('queued','running') ORDER BY created_at ASC")
    return [dict(r) for r in rows]


def recover() -> int:
    """启动时把中断任务标记失败，并把未完成文档重新排队。"""
    db.execute("UPDATE jobs SET status='failed', error='服务重启，任务中断', stage='中断', updated_at=? WHERE status IN ('queued','running')", (db.now_iso(),))
    docs = db.query("SELECT id FROM documents WHERE status IN ('queued','processing')")
    for r in docs:
        submit("ingest", doc_id=r["id"])
    return len(docs)
