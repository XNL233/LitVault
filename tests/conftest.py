"""pytest 公共配置：在导入应用前把数据目录指向临时目录，避免污染本地 data/。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="litvault-test-"))
os.environ["LITVAULT_DATA_DIR"] = str(_TMP)
os.environ["LLM_API_KEY"] = ""
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["LLM_PROVIDER"] = "mock"
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ["AUTH_ENABLED"] = "false"

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return _TMP


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


def upload_text(client, name: str, text: str, **form):
    files = [("files", (name, text.encode("utf-8"), "text/plain"))]
    data = {"collection": "测试文库", "tags": "测试,自动化", "confidentiality": "internal"}
    data.update({k: str(v) for k, v in form.items()})
    r = client.post("/api/documents/upload", files=files, data=data)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 1, body
    return body["items"][0]["id"]
