"""认证 API：状态、登录、登出、修改密码。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import security

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginPayload(BaseModel):
    username: str
    password: str


class PasswordPayload(BaseModel):
    old_password: str
    new_password: str


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    return security.auth_payload(request)


@router.post("/login")
def login(payload: LoginPayload, request: Request):
    ip = security.client_ip(request)
    if not security.config.AUTH_ENABLED:
        return JSONResponse({"ok": True, "enabled": False, "user": security.LOCAL_USER, "message": "当前未启用登录验证"})
    token = security.login(payload.username, payload.password, ip)
    user = security.resolve_session(token)
    resp = JSONResponse({"ok": True, "enabled": True, "user": user})
    # 反向代理终止 TLS 时由 LITVAULT_COOKIE_SECURE 强制开启。
    security.set_session_cookie(resp, token, secure=request.url.scheme == "https")
    return resp


@router.post("/logout")
def logout(request: Request):
    token = security.token_from_request(request)
    user = getattr(request.state, "user", None)
    security.logout(token, user)
    resp = JSONResponse({"ok": True})
    security.clear_session_cookie(resp)
    return resp


@router.post("/change-password")
def change_password(payload: PasswordPayload, request: Request) -> dict[str, Any]:
    if not security.config.AUTH_ENABLED:
        raise HTTPException(status_code=400, detail="未启用登录验证")
    user = security.current_user(request)
    security.change_password(user["id"], payload.old_password, payload.new_password)
    return {"ok": True, "message": "密码已修改，请重新登录"}
