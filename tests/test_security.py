"""安全回归测试：文件类型校验、响应头、会话存储、密级过滤。"""
from __future__ import annotations

import hashlib

from starlette.requests import Request

from app import db, security
from conftest import upload_text


def test_rejects_disguised_file_types(client):
    fake_pdf = client.post(
        "/api/documents/upload",
        files={"files": ("fake.pdf", b"this is not a pdf", "application/pdf")},
    )
    assert fake_pdf.status_code == 200
    item = fake_pdf.json()["items"][0]
    assert "不是有效的 PDF" in item["error"]

    fake_docx = client.post(
        "/api/documents/upload",
        files={"files": ("fake.docx", b"PK\x03\x04not a real zip", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert fake_docx.status_code == 200
    assert "DOCX" in fake_docx.json()["items"][0]["error"]


def test_security_headers(client):
    response = client.get("/api/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"

    page = client.get("/")
    assert page.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_session_tokens_are_hashed_at_rest(client):
    db.execute(
        "INSERT OR IGNORE INTO users(id,username,password_hash,salt,role,display_name,created_at) VALUES(?,?,?,?,?,?,?)",
        ("u_test", "tester", "x", "00" * 16, "admin", "测试用户", db.now_iso()),
    )
    token = security.create_session("u_test")
    stored = {row["token"] for row in db.query("SELECT token FROM sessions")}
    assert stored, "登录会话应写入 sessions 表"
    assert token not in stored, "会话表不应保存明文 token"
    assert hashlib.sha256(token.encode()).hexdigest() in stored
    resolved = security.resolve_session(token)
    assert resolved and resolved["username"] == "tester"
    assert security.resolve_session(token + "x") is None


def test_client_ip_ignores_forwarded_header_by_default():
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"x-forwarded-for", b"203.0.113.9, 10.0.0.2")],
        "client": ("127.0.0.1", 50000),
        "scheme": "http",
        "server": ("127.0.0.1", 8862),
        "query_string": b"",
    }
    request = Request(scope)
    assert security.client_ip(request) == "127.0.0.1"


def test_viewer_cannot_read_secret_documents(client, monkeypatch):
    baseline = client.get("/api/stats").json()["counts"]["documents"]
    secret_id = upload_text(client, "secret-note.txt", "机密：这是一份仅供管理员阅读的文献笔记。", confidentiality="secret")
    public_id = upload_text(client, "public-note.txt", "公开：这是一份普通文献笔记。", confidentiality="public")

    viewer = {"id": "u_viewer", "username": "viewer", "role": "viewer", "display_name": "访客"}
    monkeypatch.setattr(security, "current_user", lambda request: viewer)

    listed = client.get("/api/documents", params={"page_size": 100}).json()
    ids = {item["id"] for item in listed["items"]}
    assert public_id in ids
    assert secret_id not in ids
    assert "storage" not in listed or not listed["storage"].get("database")

    assert client.get(f"/api/documents/{secret_id}").status_code == 404
    assert client.get(f"/api/documents/{secret_id}/download").status_code == 404
    assert client.get(f"/api/documents/{secret_id}/chunks").status_code == 404
    assert client.get(f"/api/documents/{secret_id}/export", params={"fmt": "md"}).status_code == 404

    stats = client.get("/api/stats").json()
    assert stats["counts"]["documents"] == baseline + 1
    assert all(item["id"] != secret_id for item in stats["recent_documents"])

    filters = client.get("/api/filters").json()
    assert filters["statuses"]["all"] >= baseline + 1
