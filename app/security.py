"""认证与权限：PBKDF2 口令、会话 Cookie、可选 RBAC（默认单机免登录）。"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from . import config, db

COOKIE_NAME = "litvault_session"
SESSION_DAYS = 7
LOCAL_USER = {"id": "local", "username": "local", "role": "admin", "display_name": "本机用户"}
PUBLIC_PATHS = {"/api/health", "/api/auth/status", "/api/auth/login", "/api/meta"}
_login_failures: dict[str, list[float]] = {}
_login_lock = threading.Lock()


def _token_hash(token: str) -> str:
    """数据库只保存会话令牌的 SHA-256，库文件泄露时无法直接复用会话。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()



def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    if not salt:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 210_000)
    return digest.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    digest, _ = hash_password(password, salt)
    return hmac.compare_digest(digest, password_hash)


# 不存在的用户名也跑一次 PBKDF2，避免通过响应时间枚举账号。
_DUMMY_HASH, _DUMMY_SALT = hash_password("litvault-dummy-password")


def create_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.execute(
        "INSERT INTO sessions(token, user_id, created_at, expires_at) VALUES(?,?,?,?)",
        (_token_hash(token), user_id, now.isoformat(timespec="seconds"), (now + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")),
    )
    return token


def resolve_session(token: str) -> dict | None:
    if not token:
        return None
    token_hash = _token_hash(token)
    row = db.query_one(
        "SELECT u.id, u.username, u.role, u.display_name, s.expires_at FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
        (token_hash,),
    )
    if not row:
        return None
    try:
        expires = datetime.fromisoformat(row["expires_at"])
        if expires < datetime.now(timezone.utc):
            db.execute("DELETE FROM sessions WHERE token=?", (token_hash,))
            return None
    except ValueError:
        return None
    return {"id": row["id"], "username": row["username"], "role": row["role"], "display_name": row["display_name"]}


def token_from_request(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE_NAME, "")


def current_user(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if user:
        return user
    if not config.AUTH_ENABLED:
        return dict(LOCAL_USER)
    user = resolve_session(token_from_request(request))
    if not user:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    return user


def conversation_owner(request: Request) -> str | None:
    """管理员可管理所有会话，普通用户仅可访问自己创建的会话。"""
    user = current_user(request)
    return None if user["role"] == "admin" else user["id"]


def require_admin(request: Request) -> dict:
    user = current_user(request)
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def client_ip(request: Request) -> str:
    """只有显式信任反向代理时才读取 X-Forwarded-For，否则用直连地址。

    无条件信任该头会让攻击者伪造 IP，绕过登录限流并污染审计日志。
    """
    if config.TRUST_PROXY:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[-1].strip()[:64] or (request.client.host if request.client else "")
    return request.client.host if request.client else ""


def too_many_attempts(ip: str) -> bool:
    import time

    now = time.time()
    with _login_lock:
        bucket = [t for t in _login_failures.get(ip, []) if now - t < 300]
        _login_failures[ip] = bucket
        return len(bucket) >= 8


def record_failure(ip: str) -> None:
    import time

    with _login_lock:
        _login_failures.setdefault(ip, []).append(time.time())


def login(username: str, password: str, ip: str = "") -> str:
    if too_many_attempts(ip):
        raise HTTPException(status_code=429, detail="尝试次数过多，请 5 分钟后再试")
    row = db.query_one("SELECT * FROM users WHERE username=?", (username.strip(),))
    if row:
        matched = verify_password(password, row["password_hash"], row["salt"])
    else:
        # 不存在的账号也做一次等价的哈希运算，避免时序差异暴露用户名是否存在。
        matched = verify_password(password, _DUMMY_HASH, _DUMMY_SALT)
        matched = False
    if not row or not matched:
        record_failure(ip)
        db.audit("login_failed", username, "口令错误", actor=username, ip=ip)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    db.execute("UPDATE users SET last_login=? WHERE id=?", (db.now_iso(), row["id"]))
    db.audit("login", username, "登录成功", actor=username, ip=ip)
    return create_session(row["id"])


def logout(token: str, user: dict | None = None) -> None:
    if token:
        db.execute("DELETE FROM sessions WHERE token=?", (_token_hash(token),))
        if user:
            db.audit("logout", user.get("username", ""), "", actor=user.get("username", "local"))


def ensure_admin() -> None:
    """启用认证且尚无用户时创建初始管理员。

    口令来自 ADMIN_PASSWORD 时不落盘；只有随机生成口令才写入
    data/initial_admin.txt，便于首次登录后立即修改并删除。
    """
    if not config.AUTH_ENABLED:
        return
    count = db.scalar("SELECT COUNT(*) FROM users", default=0)
    if count:
        return
    generated = not config.ADMIN_PASSWORD
    password = config.ADMIN_PASSWORD or secrets.token_urlsafe(12)
    pwd_hash, salt = hash_password(password)
    db.execute(
        "INSERT INTO users(id, username, password_hash, salt, role, display_name, created_at) VALUES(?,?,?,?,?,?,?)",
        (db.new_id("usr"), config.ADMIN_USERNAME, pwd_hash, salt, "admin", "系统管理员", db.now_iso()),
    )
    if generated:
        note = config.DATA_DIR / "initial_admin.txt"
        note.write_text(
            f"文枢 LitVault 初始管理员\n用户名：{config.ADMIN_USERNAME}\n密码：{password}\n"
            "请登录后立即修改密码，并删除本文件。\n",
            encoding="utf-8",
        )
        try:
            os.chmod(note, 0o600)
        except OSError:
            pass
        print(f"[LitVault] 已创建初始管理员 {config.ADMIN_USERNAME}，口令见 {note}")
    else:
        print(f"[LitVault] 已按 ADMIN_PASSWORD 创建初始管理员 {config.ADMIN_USERNAME}")


def change_password(user_id: str, old_password: str, new_password: str) -> None:
    row = db.query_one("SELECT * FROM users WHERE id=?", (user_id,))
    if not row:
        raise HTTPException(status_code=404, detail="用户不存在")
    if not verify_password(old_password, row["password_hash"], row["salt"]):
        raise HTTPException(status_code=400, detail="原密码不正确")
    if len(new_password) < 8:
        raise HTTPException(status_code=400, detail="新密码至少 8 位")
    pwd_hash, salt = hash_password(new_password)
    db.execute("UPDATE users SET password_hash=?, salt=? WHERE id=?", (pwd_hash, salt, user_id))
    db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    db.audit("change_password", row["username"], "", actor=row["username"])


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if not config.AUTH_ENABLED:
            request.state.user = dict(LOCAL_USER)
            return await call_next(request)
        path = request.url.path
        if not path.startswith("/api") or (path in PUBLIC_PATHS and path != "/api/auth/status"):
            request.state.user = None
            return await call_next(request)
        user = resolve_session(token_from_request(request))
        if not user and path != "/api/auth/status":
            return JSONResponse({"detail": "未登录或登录已失效"}, status_code=401)
        request.state.user = user
        return await call_next(request)


def set_session_cookie(response, token: str, secure: bool = False) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=secure or config.COOKIE_SECURE,
        path="/",
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def readable_confidentialities(user: dict | None) -> list[str]:
    """当前用户可检索/读取的密级集合；admin 不受限。"""
    if user and user.get("role") == "admin":
        return ["public", "internal", "secret"]
    return ["public", "internal"]


def can_read_doc(user: dict | None, doc: dict | None) -> bool:
    if not doc:
        return False
    if user and user.get("role") == "admin":
        return True
    return (doc.get("confidentiality") or "internal") in {"public", "internal"}


def enforce_doc_access(user: dict | None, doc: dict | None) -> None:
    """对无权访问的文献统一返回 404，避免通过状态码探测文献是否存在。"""
    if not can_read_doc(user, doc):
        raise HTTPException(status_code=404, detail="文献不存在或无权访问")


def auth_payload(request: Request) -> dict:
    enabled = config.AUTH_ENABLED
    user = getattr(request.state, "user", None)
    if not enabled:
        user = dict(LOCAL_USER)
    return {"enabled": enabled, "authenticated": bool(user), "user": user or None}
