"""设置 API：读取/保存模型与检索配置、连通性测试、重建向量索引。"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import config, db, jobs, security, storage
from ..embeddings import EmbeddingService
from ..llm import LLMService

router = APIRouter(prefix="/api/settings", tags=["settings"])
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

NUMERIC_RANGES = {
    "llm.temperature": (0.0, 2.0),
    "chat.temperature": (0.0, 1.0),
    "llm.max_tokens": (256, 65536),
    "embedding.dim": (64, 4096),
    "retrieval.top_k": (3, 20),
    "retrieval.candidates": (20, 300),
    "retrieval.vector_weight": (0.0, 1.0),
    "retrieval.keyword_weight": (0.0, 1.0),
    "retrieval.min_score": (0.0, 1.0),
    "chat.max_context_chars": (2000, 40000),
}


class ReindexRequest(BaseModel):
    all_docs: bool = True


class StorageRequest(BaseModel):
    data_dir: str = Field(max_length=1024)
    create_empty: bool = False


def _storage() -> dict[str, Any]:
    return {
        "active": str(config.DATA_DIR),
        "database": str(config.DB_PATH),
        "originals": str(config.FILES_DIR),
        "saved": "" if config.DATA_DIR_FROM_ENV else config.saved_data_dir(),
        "default": str(config.DEFAULT_DATA_DIR),
        "override": config.DATA_DIR_FROM_ENV,
    }


def _can_browse_storage(request: Request) -> bool:
    return (
        os.name == "nt"
        and not config.DATA_DIR_FROM_ENV
        and request.url.hostname in LOOPBACK_HOSTS
        and request.client is not None
        and request.client.host in LOOPBACK_HOSTS
    )


@router.post("/storage/browse")
def browse_storage(request: Request) -> dict[str, str | None]:
    security.require_admin(request)
    if not _can_browse_storage(request) or request.headers.get("origin") != str(request.base_url).rstrip("/"):
        raise HTTPException(status_code=403, detail="请从本机 Windows 的文枢页面选择文件夹")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    picker = config.BASE_DIR / "scripts/pick-folder.ps1"
    selected = config.saved_data_dir()
    initial = selected if selected and Path(selected).is_dir() else str(config.DATA_DIR)
    try:
        result = subprocess.run(
            [
                str(powershell), "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                "-File", str(picker), "-InitialDirectory", initial,
            ],
            capture_output=True, encoding="utf-8", errors="replace", timeout=180, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=408, detail="选择文件夹超时，请重试") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise HTTPException(status_code=500, detail="无法打开 Windows 文件夹选择器，请手动输入目录") from exc
    return {"directory": result.stdout.strip() or None}


@router.put("/storage")
def save_storage(payload: StorageRequest, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    if config.DATA_DIR_FROM_ENV:
        raise HTTPException(status_code=409, detail="启动环境指定了 LITVAULT_DATA_DIR，请在启动环境修改")
    try:
        directory = storage.resolve_directory(payload.data_dir)
        if directory != config.DATA_DIR or payload.data_dir.strip():
            info = storage.inspect_directory(directory)
            issues = {
                "originals_only": "此目录有原件但没有已登记的文献。请恢复完整备份，或补齐与原件匹配的 litvault.db",
                "incomplete": "部分原件缺失或大小不符，请先补齐 files 目录",
                "unrelated": "请选择已有文献库，或使用空目录新建",
            }
            if info["state"] in issues:
                raise ValueError(issues[info["state"]])
            if info["state"] in {"new", "empty"} and not payload.create_empty:
                raise ValueError("此目录没有文献，请明确选择新建或使用空库")
            parent = directory
            while not parent.exists():
                parent = parent.parent
            with tempfile.TemporaryDirectory(prefix="litvault-write-test-", dir=parent):
                pass
        persisted = str(directory) if payload.data_dir.strip() else ""
        config_file = config.STORAGE_CONFIG
        with tempfile.TemporaryDirectory(dir=config_file.parent) as scratch:
            pending = Path(scratch) / config_file.name
            pending.write_text(json.dumps({"data_dir": persisted}, ensure_ascii=False), encoding="utf-8")
            pending.replace(config_file)
    except (OSError, RuntimeError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"无法保存本地数据库设置：{exc}") from exc
    return {"ok": True, **_storage()}


@router.post("/storage/inspect")
def inspect_storage(payload: StorageRequest, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    try:
        return storage.inspect_directory(storage.resolve_directory(payload.data_dir))
    except (OSError, RuntimeError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"无法检查文献库：{exc}") from exc


@router.get("")
def get_settings(request: Request) -> dict[str, Any]:
    user = security.current_user(request)
    is_admin = user.get("role") == "admin"
    s = config.public_settings()
    emb = config.resolve_embedding_config()
    return {
        "values": s,
        "meta": config.SETTING_META,
        "llm": config.model_identity(),
        "embedding": {
            "provider": emb["provider"],
            "model": emb["model"],
            "dim": emb["dim"],
            **({"base_url": emb["base_url"]} if is_admin else {}),
        },
        "auth": {"enabled": config.AUTH_ENABLED, "user": user},
        "version": config.VERSION,
        # 绝对路径与存储位置只对管理员可见，避免向 viewer 泄露本机目录结构
        "paths": {"data": str(config.DATA_DIR), "db": str(config.DB_PATH)} if is_admin else {},
        "storage": {**_storage(), "browse": _can_browse_storage(request),
                    "documents": db.scalar("SELECT COUNT(*) FROM documents")}
        if is_admin else None,
    }


@router.put("")
def save_settings(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    security.require_admin(request)
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是对象")
    values: dict[str, Any] = {}
    for key, value in payload.items():
        if key not in config.DEFAULTS:
            continue
        if key in config.SECRET_KEYS and (value is None or str(value).strip() == ""):
            continue  # 留空表示不修改现有密钥
        default = config.DEFAULTS[key]
        try:
            if isinstance(default, bool):
                values[key] = bool(value) if isinstance(value, bool) else str(value).lower() in {"1", "true", "yes", "on"}
            elif isinstance(default, (int, float)) and not isinstance(default, bool):
                num = float(value)
                lo, hi = NUMERIC_RANGES.get(key, (None, None))
                if lo is not None:
                    num = max(lo, min(hi, num))
                values[key] = int(num) if isinstance(default, int) else round(num, 4)
            else:
                values[key] = str(value).strip()
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"设置项 {key} 的值格式不正确") from None
    if not values:
        raise HTTPException(status_code=400, detail="没有可保存的设置项")
    db.set_settings(values)
    config.invalidate_settings_cache()
    user = security.current_user(request)
    db.audit("save_settings", "settings", "更新：" + "、".join(values.keys()), actor=user.get("username", "local"), ip=security.client_ip(request))
    return {"ok": True, "saved": list(values.keys()), "values": config.public_settings(), "llm": config.model_identity()}


@router.post("/test-llm")
def test_llm(request: Request) -> dict[str, Any]:
    security.require_admin(request)
    config.invalidate_settings_cache()
    llm = LLMService(config.get_settings())
    return llm.test()


@router.post("/test-embedding")
def test_embedding(request: Request) -> dict[str, Any]:
    security.require_admin(request)
    config.invalidate_settings_cache()
    emb = EmbeddingService(config.get_settings())
    return emb.test()


@router.post("/reindex")
def reindex(req: ReindexRequest, request: Request) -> dict[str, Any]:
    security.require_admin(request)
    docs = db.query("SELECT id, title FROM documents WHERE status='ready' ORDER BY created_at")
    if not req.all_docs:
        raise HTTPException(status_code=400, detail="请指定需要重建索引的文献")
    if not docs:
        return {"ok": True, "jobs": [], "count": 0, "message": "没有可重建索引的文献"}
    job_id = jobs.submit("reindex")
    user = security.current_user(request)
    db.audit("reindex_all", "documents", f"共 {len(docs)} 篇", actor=user.get("username", "local"), ip=security.client_ip(request))
    return {"ok": True, "job_id": job_id, "count": len(docs)}
