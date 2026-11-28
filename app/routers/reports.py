"""本地申报书草稿、章节编辑与导出接口。"""
from __future__ import annotations

import json
from threading import Lock
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import config, db, jobs, reports, security
from ..exporting import proposal_docx
from ..text import safe_filename

router = APIRouter(prefix="/api/reports", tags=["reports"])
_generation_lock = Lock()


class ReportCreate(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    template: Literal["health", "nsfc"]
    brief: str = Field(default="", max_length=12000)
    source_ids: list[str] = Field(min_length=1, max_length=60)
    basis_ids: list[str] | None = Field(default=None, max_length=60)


class ReportSetup(BaseModel):
    brief: str = Field(default="", max_length=12000)
    source_ids: list[str] = Field(min_length=1, max_length=60)
    basis_ids: list[str] | None = Field(default=None, max_length=60)


class SectionCitation(BaseModel):
    ref: int = Field(ge=1, le=99999)
    chunk_id: str = Field(min_length=1, max_length=100)
    label: str | None = Field(default=None, max_length=100)


class SectionEdit(BaseModel):
    content: str = Field(default="", max_length=60000)
    instruction: str = Field(default="", max_length=3000)
    revision: int = Field(ge=0)
    citations: list[SectionCitation] | None = Field(default=None, max_length=60)


def _report(report_id: str) -> dict:
    draft = reports.get_report(report_id)
    if draft is None:
        raise HTTPException(404, "申报书不存在")
    return draft


def _sources(ids: list[str]) -> list[str]:
    unique = list(dict.fromkeys(ids))
    rows = db.query(
        "SELECT id FROM documents WHERE status='ready' AND archived=0 AND allow_retrieval=1 "
        "AND id IN (SELECT value FROM json_each(?))", (json.dumps(unique),),
    )
    if len(rows) != len(unique):
        raise HTTPException(409, "参考文献有未入库、归档或禁止检索的条目，请重新选择")
    return unique


@router.get("/templates")
def list_templates(request: Request):
    security.require_admin(request)
    return {"items": reports.templates()}


@router.get("/sources")
def list_sources(request: Request):
    security.require_admin(request)
    return {"items": [dict(row) for row in db.query(
        "SELECT id,title,filename,year FROM documents WHERE status='ready' AND archived=0 "
        "AND allow_retrieval=1 ORDER BY created_at DESC,id"
    )]}


@router.get("")
def list_reports(request: Request):
    security.require_admin(request)
    return {"items": [dict(row) for row in db.query(
        "SELECT id,title,template,updated_at FROM reports ORDER BY updated_at DESC,id"
    )]}


@router.post("", status_code=201)
def create_report(payload: ReportCreate, request: Request):
    security.require_admin(request)
    title = payload.title.strip()
    if not title:
        raise HTTPException(400, "请输入项目名称")
    report_id = db.new_id("rpt")
    now = db.now_iso()
    source_ids = _sources(payload.source_ids)
    if set(payload.basis_ids or []) - set(source_ids):
        raise HTTPException(422, "前期成果须从本项目参考文献中选择")
    with db.get_db() as conn:
        conn.execute(
            "INSERT INTO reports(id,title,template,brief,source_ids,basis_ids,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (report_id, title, payload.template, payload.brief.strip(), json.dumps(source_ids), json.dumps(payload.basis_ids or []), now, now),
        )
        conn.executemany(
            "INSERT INTO report_sections(report_id,key,title,ord) VALUES(?,?,?,?)",
            [(report_id, key, name, i) for i, (key, name, _) in enumerate(reports.TEMPLATES[payload.template]["sections"])],
        )
    return _report(report_id)


@router.get("/{report_id}")
def get_report(report_id: str, request: Request):
    security.require_admin(request)
    return _report(report_id)


@router.put("/{report_id}/setup")
def update_setup(report_id: str, payload: ReportSetup, request: Request):
    security.require_admin(request)
    source_ids = _sources(payload.source_ids)
    if set(payload.basis_ids or []) - set(source_ids):
        raise HTTPException(422, "前期成果须从本项目参考文献中选择")
    with _generation_lock:
        draft = _report(report_id)
        job = jobs.get(draft["job_id"]) if draft["job_id"] else None
        if job and job["status"] in {"queued", "running"}:
            raise HTTPException(409, "请等待当前生成任务结束")
        basis = payload.basis_ids if payload.basis_ids is not None else [i for i in draft["basis_ids"] if i in source_ids]
        db.execute("UPDATE reports SET brief=?,source_ids=?,basis_ids=?,updated_at=? WHERE id=?",
                   (payload.brief.strip(), json.dumps(source_ids), json.dumps(basis), db.now_iso(), report_id))
    return _report(report_id)


@router.put("/{report_id}/sections/{section_key}")
def save_section(report_id: str, section_key: str, payload: SectionEdit, request: Request):
    security.require_admin(request)
    with db.get_db() as conn:
        citation_data = None
        if payload.citations is not None:
            conn.execute("BEGIN IMMEDIATE")
            refs = [citation.ref for citation in payload.citations]
            if len(refs) != len(set(refs)) or set(refs) != set(map(int, reports.CITATION.findall(payload.content))):
                raise HTTPException(422, "引用编号必须唯一且与正文一致")
            chunks = {
                row["id"]: row for row in conn.execute(
                    "SELECT c.id,c.doc_id,c.page,c.section,c.text,d.title,d.authors,d.year "
                    "FROM chunks c JOIN documents d ON d.id=c.doc_id JOIN reports r ON r.id=? "
                    "WHERE d.status='ready' AND d.archived=0 AND d.allow_retrieval=1 "
                    "AND d.id IN (SELECT value FROM json_each(r.source_ids)) "
                    "AND c.id IN (SELECT value FROM json_each(?))",
                    (report_id, json.dumps([citation.chunk_id for citation in payload.citations])),
                )
            }
            citation_data = []
            for citation in payload.citations:
                row = chunks.get(citation.chunk_id)
                if row is None:
                    raise HTTPException(422, "引用必须来自本草稿选中的可检索文献片段")
                citation_data.append({
                    "ref": citation.ref, "chunk_id": row["id"], "doc_id": row["doc_id"],
                    "title": row["title"], "authors": json.loads(row["authors"] or "[]"),
                    "year": None if "VOL. xx" in row["section"] else row["year"], "page": row["page"],
                    "section": citation.label if citation.label is not None else row["section"],
                    "excerpt": row["text"][:850],
                })
        cur = conn.execute(
            "UPDATE report_sections SET content=?,instruction=?,sources=COALESCE(?,sources),revision=revision+1 "
            "WHERE report_id=? AND key=? AND revision=?",
            (payload.content, payload.instruction,
             json.dumps(citation_data, ensure_ascii=False) if citation_data is not None else None,
             report_id, section_key, payload.revision),
        )
        if cur.rowcount != 1:
            raise HTTPException(409, "章节不存在或已有更新，请重新打开草稿后再保存")
        conn.execute("UPDATE reports SET updated_at=? WHERE id=?", (db.now_iso(), report_id))
    return _report(report_id)


@router.post("/{report_id}/generate", status_code=202)
def generate(report_id: str, request: Request, section: str = "", replace: bool = False):
    security.require_admin(request)
    with _generation_lock:
        draft = _report(report_id)
        _sources(draft["source_ids"])
        active = jobs.get(draft["job_id"]) if draft["job_id"] else None
        if active and active["status"] in {"queued", "running"}:
            raise HTTPException(409, "申报书已有生成任务")
        if section and section not in {part["key"] for part in draft["sections"]}:
            raise HTTPException(404, "章节不存在")
        field = "notes" if reports.TEMPLATES[draft["template"]].get("notes_only") else "content"
        revisions = {
            part["key"]: part["revision"] for part in draft["sections"]
            if (part["key"] == section if section else replace or not part[field].strip())
        }
        if not revisions:
            raise HTTPException(409, "各章已有正文，可选择单章重生成或指定重写全文")
        if field == "content" and config.llm_mode() == "demo" and any(
            part["key"] in revisions and part["content"].strip() for part in draft["sections"]
        ):
            raise HTTPException(409, "离线模式可生成提纲，重写已有正文需要配置大模型")
        job_id = jobs.submit("generate_report", payload={"report_id": report_id, "revisions": revisions})
        db.execute("UPDATE reports SET job_id=? WHERE id=?", (job_id, report_id))
    return {"job_id": job_id}


def _references(section: dict) -> list[str]:
    return [
        f"[R{part['ref']}] {part['title']}"
        + (f"（{part['year']}）" if part["year"] else "")
        + (f"，第 {part['page']} 页" if part["page"] else "")
        + (f"，{part['section']}" if part["section"] else "")
        for part in section["sources"] if f"[R{part['ref']}]" in section["content"]
    ]


@router.get("/{report_id}/export")
def export(report_id: str, request: Request, fmt: Literal["md", "docx"] = "docx"):
    security.require_admin(request)
    draft = _report(report_id)
    template = reports.TEMPLATES[draft["template"]]["name"]
    sections = [
        (part["title"], part["content"].strip() or "【待补充：本章正文】", _references(part))
        for part in draft["sections"]
    ]
    filename = f"{safe_filename(draft['title'])}申报书.{fmt}"
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}", "Cache-Control": "no-store"}
    if fmt == "docx":
        return Response(proposal_docx(draft["title"], template, sections,
                                      health_sections=draft["sections"] if draft["template"] == "health" else None),
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", headers=headers)
    blocks = [f"# {draft['title']}", template]
    for title, content, citations in sections:
        blocks.extend([f"## {title}", content])
        if citations:
            blocks.extend(["### 参考文献", "\n".join(f"- {ref}" for ref in citations)])
    return Response("\n\n".join(blocks) + "\n", media_type="text/markdown", headers=headers)
