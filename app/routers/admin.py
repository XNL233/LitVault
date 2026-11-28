"""管理 API：用户、审计日志、系统信息、备份。"""
from __future__ import annotations

import json
import platform
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .. import config, db, library, security
from ..embeddings import chunk_index, summary_index

router = APIRouter(prefix="/api/admin", tags=["admin"])


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "viewer"
    display_name: str = ""


class PasswordReset(BaseModel):
    password: str


@router.get("/users")
def list_users(request: Request) -> dict[str, Any]:
    security.require_admin(request)
    rows = db.query("SELECT id, username, role, display_name, created_at, last_login FROM users ORDER BY created_at")
    return {"items": [dict(r) for r in rows], "auth_enabled": config.AUTH_ENABLED}


@router.post("/users")
def create_user(payload: UserCreate, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    username = payload.username.strip()
    if len(username) < 2:
        raise HTTPException(status_code=400, detail="用户名至少 2 个字符")
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="密码至少 8 位")
    if payload.role not in {"admin", "viewer"}:
        raise HTTPException(status_code=400, detail="角色只能是 admin 或 viewer")
    if db.query_one("SELECT id FROM users WHERE username=?", (username,)):
        raise HTTPException(status_code=400, detail="用户名已存在")
    pwd_hash, salt = security.hash_password(payload.password)
    user_id = db.new_id("usr")
    db.execute(
        "INSERT INTO users(id, username, password_hash, salt, role, display_name, created_at) VALUES(?,?,?,?,?,?,?)",
        (user_id, username, pwd_hash, salt, payload.role, payload.display_name.strip() or username, db.now_iso()),
    )
    admin = security.current_user(request)
    db.audit("create_user", username, f"角色 {payload.role}", actor=admin.get("username", "local"))
    return {"ok": True, "id": user_id}


@router.post("/users/{user_id}/password")
def reset_password(user_id: str, payload: PasswordReset, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="密码至少 8 位")
    if not db.query_one("SELECT id FROM users WHERE id=?", (user_id,)):
        raise HTTPException(status_code=404, detail="用户不存在")
    pwd_hash, salt = security.hash_password(payload.password)
    db.execute("UPDATE users SET password_hash=?, salt=? WHERE id=?", (pwd_hash, salt, user_id))
    db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    db.audit("reset_password", user_id, "", actor=security.current_user(request).get("username", "local"))
    return {"ok": True}


@router.delete("/users/{user_id}")
def delete_user(user_id: str, request: Request) -> dict[str, Any]:
    admin = security.require_admin(request)
    row = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    if not row:
        raise HTTPException(status_code=404, detail="用户不存在")
    if row["username"] == admin.get("username"):
        raise HTTPException(status_code=400, detail="不能删除当前登录用户")
    db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    db.execute("DELETE FROM users WHERE id=?", (user_id,))
    db.audit("delete_user", row["username"], "", actor=admin.get("username", "local"))
    return {"ok": True}


@router.get("/audit")
def audit_logs(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    page: int = Query(1, ge=1),
    action: str = "",
    actor: str = "",
    q: str = "",
) -> dict[str, Any]:
    security.require_admin(request)
    where = ["1=1"]
    params: list[Any] = []
    if action:
        where.append("action=?")
        params.append(action)
    if actor:
        where.append("actor LIKE ?")
        params.append(f"%{actor}%")
    if q:
        where.append("(target LIKE ? OR detail LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    where_sql = " AND ".join(where)
    total = int(db.scalar(f"SELECT COUNT(*) FROM audit_logs WHERE {where_sql}", params, default=0))
    rows = db.query(f"SELECT * FROM audit_logs WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?", [*params, limit, (page - 1) * limit])
    actions = [r["action"] for r in db.query("SELECT DISTINCT action FROM audit_logs ORDER BY action")]
    return {"items": [dict(r) for r in rows], "total": total, "page": page, "limit": limit, "actions": actions}


@router.get("/system")
def system_info(request: Request) -> dict[str, Any]:
    security.require_admin(request)
    db_bytes = config.DB_PATH.stat().st_size if config.DB_PATH.exists() else 0
    files_bytes = sum(p.stat().st_size for p in config.FILES_DIR.rglob("*") if p.is_file()) if config.FILES_DIR.exists() else 0
    chunk_vecs = int(db.scalar("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL", default=0))
    return {
        "app": {"name": config.APP_NAME, "version": config.VERSION},
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "sqlite": sqlite3.sqlite_version,
        "paths": {"data": str(config.DATA_DIR), "db": str(config.DB_PATH), "files": str(config.FILES_DIR)},
        "database": {
            "db_bytes": db_bytes,
            "files_bytes": files_bytes,
            "documents": int(db.scalar("SELECT COUNT(*) FROM documents", default=0)),
            "chunks": int(db.scalar("SELECT COUNT(*) FROM chunks", default=0)),
            "chunk_vectors": chunk_vecs,
            "vector_index_size": chunk_index.size,
            "summary_vectors": summary_index.size,
        },
        "llm": {"mode": config.llm_mode(), "provider": config.get_settings().get("llm.provider"), "model": config.get_settings().get("llm.model")},
        "embedding": {k: v for k, v in config.resolve_embedding_config().items() if k != "api_key"},
        "auth_enabled": config.AUTH_ENABLED,
        "disclaimer": config.get_settings().get("chat.disclaimer"),
    }


@router.get("/backup")
def backup(request: Request, fmt: str = Query("json", pattern="^(json|zip)$")):
    user = security.require_admin(request)
    if fmt == "zip":
        directory = tempfile.TemporaryDirectory(prefix="litvault-backup-")
        snapshot = Path(directory.name) / "litvault.db"
        archive = Path(directory.name) / "litvault.zip"
        try:
            with library.file_lock:
                with closing(db.connect()) as source, closing(sqlite3.connect(snapshot)) as dest:
                    source.backup(dest)
                    files = [row[0] for row in dest.execute("SELECT stored_name FROM documents ORDER BY id")]
                with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=3) as output:
                    output.write(snapshot, "litvault.db")
                    for name in files:
                        try:
                            original = library.original_path(config.FILES_DIR, name)
                        except ValueError as exc:
                            raise HTTPException(status_code=409, detail="原件路径无效，无法生成完整备份") from exc
                        if not original.is_file():
                            raise HTTPException(status_code=409, detail=f"原件缺失，无法生成完整备份：{name}")
                        output.write(original, f"files/{name}")
        except BaseException:
            directory.cleanup()
            raise
        db.audit("backup", "database", f"完整备份 {len(files)} 个原件", actor=user["username"], ip=security.client_ip(request))
        return FileResponse(
            archive, media_type="application/zip", filename=f"litvault-{db.now_iso()[:10]}.zip",
            headers={"Cache-Control": "no-store"}, background=BackgroundTask(directory.cleanup),
        )
    payload = {
        "app": config.APP_NAME,
        "version": config.VERSION,
        "exported_at": db.now_iso(),
        "documents": [db.doc_to_dict(r, full=True) for r in db.query("SELECT * FROM documents ORDER BY created_at")],
        "settings": config.public_settings(),
        "conversations": [dict(r) for r in db.query("SELECT id, title, scope, created_at, updated_at FROM conversations")],
    }
    body = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    filename = f"litvault-backup-{db.now_iso()[:10]}.json"
    return Response(body, media_type="application/json; charset=utf-8", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


@router.post("/vacuum")
def vacuum(request: Request) -> dict[str, Any]:
    security.require_admin(request)
    with db.get_db() as conn:
        conn.execute("VACUUM")
    db.audit("vacuum", "database", "", actor=security.current_user(request).get("username", "local"))
    return {"ok": True, "db_bytes": config.DB_PATH.stat().st_size if config.DB_PATH.exists() else 0}
