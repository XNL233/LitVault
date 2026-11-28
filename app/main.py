"""文枢 LitVault — FastAPI 应用入口。

启动：`python -m app.main` 或 `uvicorn app.main:app --host 127.0.0.1 --port 8862`
"""
from __future__ import annotations

import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from . import config, db, jobs, reports, security
from .ingest import ensure_indexes, ingest_document, refresh_summary, reindex_documents
from .routers import admin, auth, chat, documents, search, settings as settings_router
from .routers import jobs as jobs_router
from .routers import reports as reports_router
from .routers import stats

log = logging.getLogger("litvault")

CSP = (
    "default-src 'self'; "
    # 前端使用 Vue 全局构建 + 页内模板，运行时编译需要 unsafe-eval；
    # 脚本仍只允许加载本站文件，且未开放 inline script。
    "script-src 'self' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """统一安全响应头，并对启用认证后的写操作做同源校验（防 CSRF）。"""

    async def dispatch(self, request: Request, call_next):
        if config.AUTH_ENABLED and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin:
                expected = f"{request.url.scheme}://{request.url.netloc}"
                if origin.rstrip("/") != expected.rstrip("/"):
                    return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
            elif request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        headers.setdefault("Content-Security-Policy", CSP)
        headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        if request.url.path.startswith("/api"):
            headers.setdefault("Cache-Control", "no-store")
        if "server" in headers:
            del headers["server"]
        return response


def _setup_file_logging() -> None:
    """把日志同时写入 data/logs/litvault.log（5MB × 5 轮转），便于内网排障。"""
    root = logging.getLogger()
    log_dir = config.DATA_DIR / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        target = (log_dir / "litvault.log").resolve()
        for h in root.handlers:
            if isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == target:
                return
        handler = RotatingFileHandler(target, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    except Exception as exc:  # 日志目录不可写不应阻塞启动
        log.warning("文件日志初始化失败：%s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _setup_file_logging()
    db.init_db()
    jobs.register("ingest", ingest_document)
    jobs.register("reindex", reindex_documents)
    jobs.register("refresh_summary", refresh_summary)
    jobs.register("generate_report", reports.generate)
    try:
        ensure_indexes()
    except Exception as exc:  # 索引构建失败不应阻塞启动
        log.warning("索引初始化失败：%s", exc)
    try:
        jobs.recover()
    except Exception as exc:
        log.warning("任务恢复失败：%s", exc)
    try:
        security.ensure_admin()
    except Exception as exc:
        log.warning("管理员初始化失败：%s", exc)
    log.info("%s v%s 启动完成，LLM 模式：%s，认证：%s", config.APP_NAME, config.VERSION, config.llm_mode(), "开启" if config.AUTH_ENABLED else "关闭")
    yield
    log.info("正在关闭……")


app = FastAPI(
    title=config.APP_NAME,
    version=config.VERSION,
    description="本地优先的科研文献知识库与 RAG 检索增强智能体",
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
)

app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(security.AuthMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.state.instance_id = secrets.token_hex(8)

for r in (documents, search, chat, reports_router, settings_router, auth, stats, jobs_router, admin):
    app.include_router(r.router)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "app": config.APP_NAME,
        "version": config.VERSION,
        "mode": config.llm_mode(),
        "time": db.now_iso(),
        "database": config.DB_PATH.exists(),
        "instance": getattr(app.state, "instance_id", ""),
    }


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    s = config.get_settings()
    llm = config.model_identity(s)
    return {
        "name": config.APP_NAME,
        "slogan": "把散落的文献，变成可对话的知识",
        "version": config.VERSION,
        "mode": llm["mode"],
        "demo": llm["demo"],
        "llm": llm,
        "auth_enabled": config.AUTH_ENABLED,
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "disclaimer": s.get("chat.disclaimer"),
        "embedding": config.resolve_embedding_config(s)["provider"],
        "egress": config.egress_info(s),
        "desktop": bool(getattr(app.state, "stop_desktop", None)),
        "desktop_restart": bool(getattr(app.state, "restart_desktop", False)),
    }


@app.post("/api/desktop/stop")
def stop_desktop(request: Request, restart: bool = False) -> dict[str, bool]:
    security.require_admin(request)
    stop = getattr(app.state, "stop_desktop", None)
    if stop is None:
        raise HTTPException(404, "当前服务由外部进程管理")
    if (
        not request.client
        or request.client.host not in {"127.0.0.1", "::1"}
        or request.headers.get("origin") != str(request.base_url).rstrip("/")
    ):
        raise HTTPException(403, "请从本机页面停止服务")
    if restart and not getattr(app.state, "restart_desktop", False):
        raise HTTPException(409, "请通过 start.cmd 启动后再使用自动重启")
    stop(restart)
    return {"ok": True}


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("未处理异常 %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "服务内部错误，请查看运行日志"}, status_code=500)


# 前端静态资源：web/index.html + assets/*
if config.WEB_DIR.exists():
    assets = config.WEB_DIR / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(config.WEB_DIR / "index.html")

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon():
        p = config.WEB_DIR / "favicon.svg"
        return FileResponse(p) if p.exists() else JSONResponse({}, status_code=404)


if __name__ == "__main__":
    import argparse
    import threading
    import webbrowser
    from urllib.request import urlopen

    import uvicorn

    parser = argparse.ArgumentParser(description="启动文枢 LitVault")
    parser.add_argument("--open-browser", action="store_true", help="服务就绪后打开浏览器")
    parser.add_argument("--desktop-relaunch", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(config.HOST, config.HOST)
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if args.open_browser and config.PORT:
        url = f"http://{host}:{config.PORT}/"
        try:
            with urlopen(url + "api/health", timeout=1) as response:
                running = json.load(response).get("app") == config.APP_NAME
        except (OSError, ValueError):
            running = False
        if running:
            webbrowser.open(url)
            raise SystemExit(0)

    class LocalServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and args.open_browser and not args.desktop_relaunch:
                port = self.servers[0].sockets[0].getsockname()[1]
                threading.Thread(target=webbrowser.open, args=(f"http://{host}:{port}/",), daemon=True).start()

    server = LocalServer(uvicorn.Config(app, host=config.HOST, port=config.PORT))
    restart_requested = False
    if args.open_browser or args.desktop_relaunch:
        def request_shutdown(restart: bool) -> None:
            global restart_requested
            restart_requested = restart
            server.should_exit = True

        app.state.stop_desktop = request_shutdown
        app.state.restart_desktop = os.getenv("LITVAULT_DESKTOP_LAUNCHER") == "1"
    server.run()
    raise SystemExit(75 if restart_requested else 0 if server.started else 1)
