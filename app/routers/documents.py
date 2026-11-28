"""文献库 API：上传、列表、详情、编辑、删除、页面渲染、导出、批量操作。"""
from __future__ import annotations

import hashlib
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import config, db, jobs, library, security
from ..exporting import build_markdown, docx_bytes
from ..figures import list_figures
from ..pdf import render_page
from ..retrieval import related_documents
from ..text import safe_filename

router = APIRouter(prefix="/api/documents", tags=["documents"])

ALLOWED_EXT = {".pdf", ".docx", ".txt", ".md"}
DOC_TYPES = {"paper", "review", "report", "standard", "book", "thesis", "patent", "other"}
CONFIDENTIALITY = {"public", "internal", "secret"}


def _check_file_signature(path: Path, suffix: str) -> None:
    """按真实文件头校验类型，避免仅改扩展名的可执行文件/畸形文档进入解析器。"""
    with path.open("rb") as fh:
        head = fh.read(16)
    if suffix == ".pdf":
        if not head.startswith(b"%PDF-"):
            raise ValueError("文件内容不是有效的 PDF（缺少 %PDF- 文件头）")
        return
    if suffix == ".docx":
        if not head.startswith(b"PK\x03\x04"):
            raise ValueError("文件内容不是有效的 DOCX（ZIP 文件头不匹配）")
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
                if "[Content_Types].xml" not in names:
                    raise ValueError("DOCX 结构不完整（缺少 [Content_Types].xml）")
                total = sum(item.file_size for item in zf.infolist())
                if total > 300 * 1024 * 1024:
                    raise ValueError("DOCX 解压后体积异常，已拒绝处理")
        except zipfile.BadZipFile as exc:
            raise ValueError("DOCX 压缩包损坏或格式不正确") from exc
        return
    # TXT / Markdown：必须是可解码的 UTF-8 文本，且不能含 NUL
    sample = path.read_bytes()[:65536]
    if b"\x00" in sample:
        raise ValueError("文本文件包含二进制内容，已拒绝")
    try:
        sample.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("文本文件不是 UTF-8 编码，请转换后重试") from exc


class DocPatch(BaseModel):
    title: str | None = None
    authors: list[str] | None = None
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    abstract: str | None = None
    keywords: list[str] | None = None
    categories: list[str] | None = Field(default=None, max_length=16)
    tags: list[str] | None = None
    collection: str | None = None
    doc_type: str | None = None
    confidentiality: str | None = None
    allow_retrieval: bool | None = None
    favorite: bool | None = None
    archived: bool | None = None
    effective_date: str | None = None
    expiry_date: str | None = None


class BulkAction(BaseModel):
    ids: list[str] = Field(default_factory=list)
    action: Literal["archive", "unarchive", "delete", "collection", "tags", "favorite", "unfavorite"]
    value: str = ""


def _meta(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "toc_count": len(doc.get("toc") or []),
        "has_summary": bool(doc.get("summary")),
        "summary_card": (doc.get("summary_json") or {}).get("card") or {},
        "suggested_questions": (doc.get("summary_json") or {}).get("suggested_questions") or [],
        "warnings": (doc.get("summary_json") or {}).get("warnings") or [],
    }


def _item(doc: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
    d = dict(doc)
    d["file_url"] = f"/api/documents/{doc['id']}/file"
    d["page_url"] = f"/api/documents/{doc['id']}/page/{{page}}"
    d["meta"] = _meta(doc)
    if not full:
        d.pop("summary", None)
        d.pop("summary_json", None)
        d.pop("toc", None)
        d.pop("abstract", None)
    return d


@router.get("")
def list_documents(
    request: Request,
    q: str = "",
    status: str = "",
    collection: str = "",
    tag: str = "",
    category: str = "",
    year: int | None = None,
    doc_type: str = "",
    favorite: bool = False,
    archived: bool = False,
    sort: str = "created_desc",
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=200),
) -> dict[str, Any]:
    where = ["1=1"]
    params: list[Any] = []
    user = security.current_user(request)
    if user.get("role") != "admin":
        where.append("confidentiality IN ('public','internal')")
    if archived:
        where.append("archived=1")
    else:
        where.append("archived=0")
    if q.strip():
        like = f"%{q.strip()}%"
        where.append("(title LIKE ? OR authors LIKE ? OR doi LIKE ? OR abstract LIKE ? OR keywords LIKE ? OR venue LIKE ? OR filename LIKE ?)")
        params.extend([like] * 7)
    if status:
        if status == "processing":
            where.append("status IN ('queued','processing')")
        else:
            where.append("status=?")
            params.append(status)
    if collection:
        where.append("collection=?")
        params.append(collection)
    if category:
        where.append("EXISTS (SELECT 1 FROM json_each(categories) WHERE value=?)")
        params.append(category)
    if tag:
        where.append("EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(tags) THEN tags ELSE '[]' END) WHERE value=?)")
        params.append(tag)
    if year:
        where.append("year=?")
        params.append(year)
    if doc_type:
        where.append("doc_type=?")
        params.append(doc_type)
    if favorite:
        where.append("favorite=1")
    where_sql = " AND ".join(where)
    order = {
        "created_desc": "created_at DESC, id DESC",
        "created_asc": "created_at ASC, id ASC",
        "title_asc": "title ASC, id ASC",
        "year_desc": "year DESC NULLS LAST, created_at DESC, id DESC",
        "updated_desc": "updated_at DESC, id DESC",
    }.get(sort, "created_at DESC, id DESC")
    with db.get_db() as conn:
        conn.execute("BEGIN")
        total = conn.execute(f"SELECT COUNT(*) FROM documents WHERE {where_sql}", params).fetchone()[0]
        lib_where = "archived=0" + ("" if user.get("role") == "admin" else " AND confidentiality IN ('public','internal')")
        library_total = conn.execute(f"SELECT COUNT(*) FROM documents WHERE {lib_where}").fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM documents WHERE {where_sql} ORDER BY {order} LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
    items = []
    for r in rows:
        d = db.doc_to_dict(r, full=False)
        if d:
            items.append(_item(d))
    result: dict[str, Any] = {
        "items": items,
        "total": total,
        "library_total": library_total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
    }
    if user.get("role") == "admin":
        # 绝对路径只对管理员可见，普通用户无需知道服务器目录结构。
        result["storage"] = {
            "engine": "SQLite",
            "database": str(config.DB_PATH.resolve()),
            "originals": str(config.FILES_DIR.resolve()),
        }
    return result


@router.post("/upload")
def upload_documents(
    request: Request,
    files: list[UploadFile] = File(...),
    collection: str = Form(""),
    tags: str = Form(""),
    confidentiality: str = Form("internal"),
) -> dict[str, Any]:
    user = security.require_admin(request)
    tag_list = [t.strip() for t in tags.replace("，", ",").split(",") if t.strip()][:12]
    if confidentiality not in CONFIDENTIALITY:
        confidentiality = "internal"
    max_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    items: list[dict[str, Any]] = []
    for f in files:
        try:
            name = library.upload_filename(f.filename or "")
        except ValueError as exc:
            items.append({"filename": f.filename, "error": str(exc)})
            continue
        suffix = Path(name).suffix.lower()
        if suffix not in ALLOWED_EXT:
            items.append({"filename": name, "error": f"不支持的文件类型 {suffix}，仅支持 PDF / DOCX / TXT / MD"})
            continue
        if f.size is not None and f.size > max_bytes:
            items.append({"filename": name, "error": f"文件超过 {config.MAX_UPLOAD_MB} MB 限制"})
            continue
        try:
            item, size = _store_upload(f, name, max_bytes, tag_list, collection, confidentiality)
        except (OSError, ValueError) as exc:
            items.append({"filename": name, "error": str(exc)})
        else:
            items.append(item)
            if not item.get("duplicate") and not item.get("error"):
                db.audit("upload", item["id"], f"上传 {name}（{size} 字节）", actor=user["username"], ip=security.client_ip(request))
    return {"items": items, "accepted": sum(1 for i in items if "error" not in i)}


def _store_upload(
    upload: UploadFile, name: str, max_bytes: int,
    tags: list[str], collection: str, confidentiality: str,
) -> tuple[dict[str, Any], int]:
    digest = hashlib.sha256()
    size = 0
    with tempfile.TemporaryDirectory(prefix=".upload-", dir=config.FILES_DIR) as tmp:
        staged = Path(tmp) / "upload"
        with staged.open("wb") as output:
            while block := upload.file.read(1024 * 1024):
                size += len(block)
                if size > max_bytes:
                    raise ValueError(f"文件超过 {config.MAX_UPLOAD_MB} MB 限制")
                digest.update(block)
                output.write(block)
        if not size:
            raise ValueError("文件为空")
        _check_file_signature(staged, Path(name).suffix.lower())

        sha = digest.hexdigest()
        doc_id = db.new_id("doc")
        title = Path(name).stem.replace("_", " ").strip() or name
        now = db.now_iso()
        with library.file_lock:
            target = None
            try:
                with db.get_db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    existing = conn.execute(
                        "SELECT id, filename, status, title, stored_name FROM documents WHERE sha256=?", (sha,)
                    ).fetchone()
                    if existing:
                        original = library.original_path(config.FILES_DIR, existing["stored_name"])
                        if not original.is_file():
                            original.parent.mkdir(parents=True, exist_ok=True)
                            staged.replace(original)
                        return {k: existing[k] for k in ("id", "filename", "status", "title")} | {"duplicate": True}, size
                    stored_name = name
                    candidate = config.FILES_DIR / name
                    reserved = conn.execute("SELECT stored_name FROM documents")
                    if candidate.exists() or candidate.is_symlink() or any(
                        row["stored_name"].casefold() == name.casefold() for row in reserved
                    ):
                        stored_name = f"{doc_id}/{name}"
                        candidate = library.original_path(config.FILES_DIR, stored_name)
                        candidate.parent.mkdir()
                    staged.replace(candidate)
                    target = candidate
                    conn.execute(
                        "INSERT INTO documents(id, sha256, filename, stored_name, file_size, title, tags, collection, confidentiality, stage, created_at, updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (doc_id, sha, name, stored_name, size, title, json.dumps(tags, ensure_ascii=False), collection.strip(), confidentiality, "排队中", now, now),
                    )
            except Exception:
                if target is not None:
                    target.unlink(missing_ok=True)
                raise
            try:
                job_id = jobs.submit("ingest", doc_id=doc_id)
            except RuntimeError as exc:
                db.execute("UPDATE documents SET status='failed', error=?, stage='排队失败' WHERE id=?", (str(exc), doc_id))
                return {"id": doc_id, "filename": name, "error": f"任务排队失败：{exc}"}, size
        return {"id": doc_id, "filename": name, "status": "queued", "duplicate": False, "job_id": job_id, "title": title}, size


@router.get("/{doc_id}")
def get_document(doc_id: str, request: Request) -> dict[str, Any]:
    doc = db.get_document(doc_id, full=True)
    security.enforce_doc_access(security.current_user(request), doc)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    out = dict(doc)
    out.pop("stored_name", None)
    out["file_url"] = f"/api/documents/{doc_id}/file"
    out["page_url"] = f"/api/documents/{doc_id}/page/{{page}}"
    out["meta"] = _meta(doc)
    out["jobs"] = jobs.for_doc(doc_id, 8)
    out["related"] = related_documents(doc_id, limit=6)
    return out


@router.patch("/{doc_id}")
def patch_document(doc_id: str, payload: DocPatch, request: Request) -> dict[str, Any]:
    user = security.require_admin(request)
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    data = payload.model_dump(exclude_unset=True)
    fields: dict[str, Any] = {}
    for key, value in data.items():
        if key == "categories":
            fields["categories_manual"] = int(value is not None)
            if value is not None:
                names = list(dict.fromkeys(name.strip() for name in value if name.strip()))
                if any(len(name) > 48 for name in names):
                    raise HTTPException(422, "分类名最多 48 个字符")
                fields["categories"] = json.dumps(names, ensure_ascii=False)
        elif key in {"authors", "keywords", "tags"}:
            fields[key] = json.dumps([str(v).strip() for v in (value or []) if str(v).strip()], ensure_ascii=False)
        elif key in {"favorite", "archived", "allow_retrieval"}:
            fields[key] = 1 if value else 0
        elif key == "year":
            fields[key] = value
        elif key == "doc_type":
            fields[key] = value if value in DOC_TYPES else "other"
        elif key == "confidentiality":
            fields[key] = value if value in CONFIDENTIALITY else "internal"
        elif value is not None:
            fields[key] = str(value).strip()
    if not fields:
        return {"ok": True, "document": get_document(doc_id, request)}
    sets = ", ".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE documents SET {sets}, updated_at=? WHERE id=?", [*fields.values(), db.now_iso(), doc_id])
    db.audit("update", doc_id, "更新字段：" + "、".join(fields.keys()), actor=user.get("username", "local"), ip=security.client_ip(request))
    return {"ok": True, "document": get_document(doc_id, request)}


@router.delete("/{doc_id}")
def delete_document(doc_id: str, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    if not _delete_and_audit([doc_id], request):
        raise HTTPException(status_code=404, detail="文献不存在")
    return {"ok": True}


def _delete_and_audit(ids: list[str], request: Request) -> int:
    user = security.current_user(request)
    deleted = library.delete_documents(ids)
    for doc in deleted:
        db.audit("delete", doc["id"], f"删除《{doc['title']}》", actor=user["username"], ip=security.client_ip(request))
    return len(deleted)


@router.post("/{doc_id}/retry")
def retry_ingest(doc_id: str, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    from ..ingest import retry_document

    try:
        job_id = retry_document(doc_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "job_id": job_id}


@router.post("/{doc_id}/reindex")
def reindex_one(doc_id: str, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    doc = db.get_document(doc_id, full=False)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    if doc["status"] != "ready":
        raise HTTPException(status_code=409, detail="文献尚未完成解析")
    try:
        job_id = jobs.submit("reindex", doc_id=doc_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "job_id": job_id}


@router.get("/{doc_id}/file")
def get_file(doc_id: str, request: Request):
    doc = db.get_document(doc_id)
    security.enforce_doc_access(security.current_user(request), doc)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    path = library.original_path(config.FILES_DIR, doc["stored_name"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="原始文件不存在")
    media = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".txt": "text/plain; charset=utf-8", ".md": "text/markdown; charset=utf-8"}.get(path.suffix.lower(), "application/octet-stream")
    filename = doc.get("filename") or path.name
    return FileResponse(path, media_type=media, headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"})


@router.get("/{doc_id}/download")
def download_file(doc_id: str, request: Request):
    doc = db.get_document(doc_id)
    security.enforce_doc_access(security.current_user(request), doc)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    path = library.original_path(config.FILES_DIR, doc["stored_name"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="原始文件不存在")
    filename = doc.get("filename") or path.name
    return FileResponse(path, media_type="application/octet-stream", filename=filename, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


def _pdf_document(doc_id: str, request: Request) -> tuple[dict[str, Any], Path]:
    doc = db.get_document(doc_id, full=False)
    security.enforce_doc_access(security.current_user(request), doc)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    path = library.original_path(config.FILES_DIR, doc["stored_name"])
    if path.suffix.lower() != ".pdf":
        raise HTTPException(status_code=400, detail="仅 PDF 支持页面预览")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="原始 PDF 不存在")
    return doc, path


@router.get("/{doc_id}/figures")
def document_figures(doc_id: str, request: Request) -> dict[str, Any]:
    _, path = _pdf_document(doc_id, request)
    return {"items": [
        {**item, "image_url": f"/api/documents/{doc_id}/figures/{item['id']}/image"}
        for item in list_figures(path, doc_id)
    ]}


@router.get("/{doc_id}/figures/{figure_id}/image")
def figure_image(doc_id: str, figure_id: int, request: Request):
    _, path = _pdf_document(doc_id, request)
    figure = next((item for item in list_figures(path, doc_id) if item["id"] == figure_id), None)
    if figure is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    image = render_page(path, figure["page"], width=1100, cache_key=doc_id, region=figure["region"], figure_id=figure_id)
    return FileResponse(image, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/{doc_id}/page/{page_no}")
def get_page_image(doc_id: str, page_no: int, request: Request, w: int = Query(1800, ge=400, le=4400)):
    doc, path = _pdf_document(doc_id, request)
    if page_no < 1 or (doc.get("page_count") and page_no > doc["page_count"]):
        raise HTTPException(status_code=404, detail="页码超出范围")
    try:
        img = render_page(path, page_no, width=w, cache_key=doc_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"页面渲染失败：{exc}") from exc
    return FileResponse(img, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/{doc_id}/chunks")
def get_chunks(doc_id: str, request: Request, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    security.enforce_doc_access(security.current_user(request), db.get_document(doc_id, full=False))
    with db.get_db() as conn:
        conn.execute("BEGIN")
        if not conn.execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone():
            raise HTTPException(status_code=404, detail="文献不存在")
        total = conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?", (doc_id,)).fetchone()[0]
        rows = conn.execute(
            "SELECT id, ord, text, page, page_end, section, section_level, dim FROM chunks "
            "WHERE doc_id=? ORDER BY ord LIMIT ? OFFSET ?",
            (doc_id, page_size, (page - 1) * page_size),
        ).fetchall()
    return {
        "items": [dict(r) for r in rows], "total": total, "page": page,
        "page_size": page_size, "pages": max(1, (total + page_size - 1) // page_size),
    }


@router.post("/{doc_id}/refresh-summary")
def refresh_summary(doc_id: str, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    if doc.get("status") != "ready":
        raise HTTPException(status_code=400, detail="文献尚未完成解析")
    try:
        job_id = jobs.submit("refresh_summary", doc_id=doc_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "job_id": job_id}


@router.get("/{doc_id}/export")
def export_document(doc_id: str, request: Request, fmt: str = Query("md", pattern="^(md|docx|json)$")):
    doc = db.get_document(doc_id, full=True)
    security.enforce_doc_access(security.current_user(request), doc)
    if not doc:
        raise HTTPException(status_code=404, detail="文献不存在")
    stem = safe_filename(Path(doc.get("filename") or "文献").stem)[:60] or "文献"
    if fmt == "json":
        body = json.dumps(doc, ensure_ascii=False, indent=2)
        return Response(body, media_type="application/json; charset=utf-8", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(stem + '.json')}"})
    if fmt == "docx":
        body_bytes = docx_bytes(doc)
        return Response(
            body_bytes,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(stem + '-笔记.docx')}"},
        )
    body = build_markdown(doc)
    return Response(body, media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(stem + '-笔记.md')}"})


@router.post("/bulk")
def bulk_action(payload: BulkAction, request: Request) -> dict[str, Any]:
    user = security.require_admin(request)
    ids = list(dict.fromkeys(i for i in payload.ids if i))
    if not ids:
        raise HTTPException(status_code=400, detail="未选择文献")
    if payload.action == "delete":
        return {"ok": True, "affected": _delete_and_audit(ids, request)}
    if payload.action in {"archive", "unarchive"}:
        value = 1 if payload.action == "archive" else 0
        for doc_id in ids:
            db.execute("UPDATE documents SET archived=?, updated_at=? WHERE id=?", (value, db.now_iso(), doc_id))
    elif payload.action in {"favorite", "unfavorite"}:
        value = 1 if payload.action == "favorite" else 0
        for doc_id in ids:
            db.execute("UPDATE documents SET favorite=?, updated_at=? WHERE id=?", (value, db.now_iso(), doc_id))
    elif payload.action == "collection":
        for doc_id in ids:
            db.execute("UPDATE documents SET collection=?, updated_at=? WHERE id=?", (payload.value.strip(), db.now_iso(), doc_id))
    elif payload.action == "tags":
        new_tags = [t.strip() for t in payload.value.replace("，", ",").split(",") if t.strip()]
        for doc_id in ids:
            doc = db.get_document(doc_id)
            if not doc:
                continue
            merged = sorted(set(doc.get("tags") or []) | set(new_tags))
            db.execute("UPDATE documents SET tags=?, updated_at=? WHERE id=?", (json.dumps(merged, ensure_ascii=False), db.now_iso(), doc_id))
    db.audit("bulk", ",".join(ids[:20]), f"{payload.action} {payload.value}", actor=user.get("username", "local"), ip=security.client_ip(request))
    return {"ok": True, "affected": len(ids)}
