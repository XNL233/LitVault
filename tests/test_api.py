"""API 端到端测试：健康检查、上传入库、检索、问答 SSE、设置、导出。"""
from __future__ import annotations

import json
import time
from io import BytesIO
from zipfile import ZipFile

from conftest import upload_text

DOC_TEXT = """影像知识库建设与检索增强生成实践

摘要：本文讨论企业内部知识库的建设方法，采用检索增强生成（RAG）提升问答准确率。
关键词：知识库；检索增强生成；向量检索；医学影像

1 引言
企业内部文档数量快速增长，传统关键词检索难以覆盖语义需求。本文提出混合检索方案。

2 方法
系统采用向量检索与 BM25 关键词检索融合，并使用元数据过滤限定密级与文档版本。
分块大小约 700 字，重叠 100 字，保留页码与章节，回答时强制标注引用来源。

3 结果
在五十道业务问题上的召回准确率达到 92%，所有回答均附原文出处，无资料时明确拒答。

4 结论
检索增强生成可以显著降低大模型幻觉，适合内网私有化部署的企业知识库场景。
"""


def _wait_ready(client, doc_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/documents/{doc_id}")
        assert r.status_code == 200, r.text
        doc = r.json()
        if doc["status"] in ("ready", "failed"):
            return doc
        time.sleep(0.3)
    raise AssertionError("文档处理超时")


def test_health_and_meta(client):
    h = client.get("/api/health").json()
    assert h["ok"] is True
    assert h["version"]
    m = client.get("/api/meta").json()
    assert m["name"]
    assert "disclaimer" in m
    assert not any(path.startswith("/api/demo/") for path in client.get("/api/openapi.json").json()["paths"])
    assert m["llm"]["label"] == "离线演示"
    assert "api_key" not in m["llm"]


def test_model_identity_and_local_storage(client, data_dir, monkeypatch):
    from app import config

    effective = config.get_settings() | {
        "llm.provider": "deepseek", "llm.model": "deepseek-flash", "llm.api_key": "local-test-key",
    }
    with monkeypatch.context() as patch:
        patch.setattr(config, "get_settings", lambda: effective)
        identity = client.get("/api/meta").json()["llm"]
        assert identity == client.get("/api/settings").json()["llm"]
        assert identity["label"] == "DeepSeek · deepseek-flash"
        assert "local-test-key" not in str(identity)
    storage = client.get("/api/documents").json()["storage"]
    assert storage == {
        "engine": "SQLite",
        "database": str(data_dir / "litvault.db"),
        "originals": str(data_dir / "files"),
    }


def test_storage_inspection_distinguishes_originals_from_catalog(client, tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from app import config, db

    root = tmp_path / "文献"
    originals = root / "files"
    originals.mkdir(parents=True)
    original = originals / "example.pdf"
    original.write_bytes(b"%PDF-test")
    with monkeypatch.context() as patch:
        patch.setattr(config, "DATA_DIR_FROM_ENV", False)
        patch.setattr(config, "STORAGE_CONFIG", tmp_path / "storage.json")
        request = {"data_dir": str(originals)}
        inspected = client.post("/api/settings/storage/inspect", json=request).json()
        assert inspected["state"] == "originals_only"
        assert inspected["directory"] == str(root)
        assert inspected["unregistered"] == 1
        assert client.put("/api/settings/storage", json=request | {"create_empty": True}).status_code == 400
        assert not (root / "litvault.db").exists()
        with closing(sqlite3.connect(root / "litvault.db")) as conn:
            conn.executescript(db.SCHEMA)
            conn.execute("INSERT INTO schema_meta(key,value) VALUES('version','2')")
            conn.execute(
                "INSERT INTO documents(id, sha256, filename, stored_name, file_size, created_at, updated_at) "
                "VALUES('test','hash','example.pdf','example.pdf',?,'','')", (len(b"%PDF-test"),),
            )
            conn.commit()
        request = {"data_dir": str(root / "litvault.db")}
        inspected = client.post("/api/settings/storage/inspect", json=request).json()
        assert inspected["state"] == "ready" and inspected["documents"] == inspected["matched"] == 1
        assert client.put("/api/settings/storage", json=request).json()["saved"] == str(root)
        original.write_bytes(b"wrong size")
        assert client.post("/api/settings/storage/inspect", json=request).json()["state"] == "incomplete"
        assert client.put("/api/settings/storage", json=request).status_code == 400


def test_save_storage_directory(client, tmp_path, monkeypatch):
    from app import config

    destination = tmp_path / "new library"
    with monkeypatch.context() as patch:
        patch.setattr(config, "STORAGE_CONFIG", tmp_path / "storage.json")
        patch.setattr(config, "DATA_DIR_FROM_ENV", False)
        response = client.put("/api/settings/storage", json={"data_dir": str(destination), "create_empty": True})
        assert response.status_code == 200, response.text
        assert response.json()["saved"] == str(destination)
        assert response.json()["active"] == str(config.DATA_DIR)
        assert not destination.exists()
        destination.mkdir()
        (destination / "litvault.db").write_text("not SQLite", encoding="utf-8")
        response = client.put("/api/settings/storage", json={"data_dir": str(destination)})
        assert response.status_code == 400
        assert client.put("/api/settings/storage", json={"data_dir": "relative"}).status_code == 400
        assert client.put("/api/settings/storage", json={"data_dir": ""}).json()["saved"] == ""
        patch.setattr(config, "DATA_DIR_FROM_ENV", True)
        assert client.put("/api/settings/storage", json={"data_dir": str(destination)}).status_code == 409


def test_browse_storage_directory(client, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from app import config
    from app.main import app
    from app.routers import settings

    if settings.os.name != "nt":
        assert client.post("/api/settings/storage/browse").status_code == 403
        return

    origin = "http://127.0.0.1:8862"
    with monkeypatch.context() as patch:
        patch.setattr(config, "DATA_DIR_FROM_ENV", False)
        patch.setattr(config, "STORAGE_CONFIG", tmp_path / "storage.json")
        picked = tmp_path / "文献库"
        picker = SimpleNamespace(stdout=f"{picked}\n")
        patch.setattr(settings.subprocess, "run", lambda *args, **kwargs: picker)
        local = TestClient(app, base_url=origin, client=("127.0.0.1", 52000))
        assert local.get("/api/settings").json()["storage"]["browse"]
        assert local.post("/api/settings/storage/browse").status_code == 403
        assert local.post("/api/settings/storage/browse", headers={"Origin": origin}).json() == {"directory": str(picked)}
        picker.stdout = ""
        assert local.post("/api/settings/storage/browse", headers={"Origin": origin}).json() == {"directory": None}
        assert not config.STORAGE_CONFIG.exists()


def test_pdf_key_figure_and_hd_page(client, data_dir, monkeypatch):
    from fpdf import FPDF
    from PIL import Image

    from app import db
    from app.llm import LLMService

    extract = LLMService.extract_metadata

    def translated(self, **kwargs):
        return extract(self, **kwargs) | {
            "title": "An Overview of the Proposed Architecture",
            "title_zh": "所提模型的整体架构",
        }

    monkeypatch.setattr(LLMService, "extract_metadata", translated)
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.set_xy(20, 20)
    pdf.cell(text="This paper describes an architecture with a reproducible experimental method.")
    pdf.set_fill_color(25, 65, 160)
    pdf.rect(x=28, y=43, w=145, h=46, style="F")
    pdf.set_xy(28, 91)
    pdf.cell(text="Fig. 1. Overall architecture of the proposed model.")
    response = client.post("/api/documents/upload", files={"files": ("figure-proof.pdf", bytes(pdf.output()), "application/pdf")})
    assert response.status_code == 200, response.text
    doc_id = response.json()["items"][0]["id"]
    document = _wait_ready(client, doc_id)
    assert document["status"] == "ready"
    assert document["title"] == "An Overview of the Proposed Architecture"
    assert document["filename"] == "所提模型的整体架构.pdf"
    assert db.get_document(doc_id)["stored_name"] == document["filename"]
    assert (data_dir / "files" / document["filename"]).is_file()
    assert not (data_dir / "files" / "figure-proof.pdf").exists()
    unfiltered = client.get("/api/documents?page_size=1").json()
    no_match = client.get("/api/documents", params={"q": "missing-document-909808"}).json()
    assert no_match["total"] == 0 and no_match["library_total"] == unfiltered["library_total"]
    items = client.get(f"/api/documents/{doc_id}/figures").json()["items"]
    assert len(items) == 1 and items[0]["page"] == 1 and items[0]["region"]
    assert "architecture" in items[0]["caption"]
    crop = client.get(items[0]["image_url"])
    assert crop.status_code == 200
    with Image.open(BytesIO(crop.content)) as image:
        assert image.size[1] < image.size[0]
    hd = client.get(f"/api/documents/{doc_id}/page/1", params={"w": 4200})
    assert hd.status_code == 200
    with Image.open(BytesIO(hd.content)) as image:
        assert image.width >= 4000
    assert client.delete(f"/api/documents/{doc_id}").status_code == 200


def test_upload_preserves_original_name_for_distinct_files(client, data_dir):
    from app import db
    from app.storage import inspect_directory

    name = "眼底 增强（原名）.PDF"
    samples = [b"%PDF-1.4\n%sample one\n", b"%PDF-1.4\n%sample two\n"]
    ids = []
    for data in samples:
        response = client.post("/api/documents/upload", files={"files": (name, data, "application/pdf")})
        item = response.json()["items"][0]
        assert item["filename"] == name and not item.get("error")
        ids.append(item["id"])
    names = [db.get_document(doc_id)["stored_name"] for doc_id in ids]
    assert names == [name, f"{ids[1]}/{name}"]
    for doc_id, stored_name, content in zip(ids, names, samples, strict=True):
        assert (data_dir / "files" / stored_name).read_bytes() == content
        response = client.get(f"/api/documents/{doc_id}/download")
        assert response.content == content and "filename*=UTF-8" in response.headers["content-disposition"]
        _wait_ready(client, doc_id)
    assert inspect_directory(data_dir)["missing"] == []

    response = client.post("/api/documents/upload", files={"files": ("another.PDF", samples[1], "application/pdf")})
    assert response.json()["items"][0]["id"] == ids[1]
    response = client.get("/api/admin/backup?fmt=zip")
    with ZipFile(BytesIO(response.content)) as archive:
        assert [archive.read(f"files/{n}") for n in names] == samples

    assert client.delete(f"/api/documents/{ids[1]}").status_code == 200
    assert not (data_dir / "files" / ids[1]).exists()
    assert (data_dir / "files" / name).is_file()
    assert client.delete(f"/api/documents/{ids[0]}").status_code == 200


def test_upload_ingest_and_detail(client):
    doc_id = upload_text(client, "测试文献-知识库.txt", DOC_TEXT)
    doc = _wait_ready(client, doc_id)
    assert doc["status"] == "ready", doc
    assert doc["page_count"] >= 1
    assert doc["title"]
    assert doc["summary"]
    assert (doc["meta"] or {}).get("has_summary") is True

    chunks = client.get(f"/api/documents/{doc_id}/chunks").json()
    assert chunks["total"] >= 1
    assert chunks["items"][0]["text"]

    listing = client.get("/api/documents?q=知识库").json()
    assert listing["total"] >= 1
    assert any(i["id"] == doc_id for i in listing["items"])


def test_search_hybrid_and_suggest(client):
    r = client.get("/api/search", params={"q": "检索增强生成 幻觉", "mode": "hybrid"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["chunks"]
    assert body["confidence"] > 0
    assert body["chunks"][0]["doc_id"]
    s = client.get("/api/search/suggest", params={"q": "向量"}).json()
    assert "items" in s


def test_chat_sse(client):
    payload = {"question": "检索增强生成如何降低幻觉？", "mode": "answer"}
    events = []
    with client.stream("POST", "/api/chat", json=payload) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line:
                continue
            if line.startswith("event:"):
                events.append(line.split(":", 1)[1].strip())
    assert "meta" in events
    assert "done" in events
    done = client.get("/api/conversations").json()
    assert done["items"]


def test_settings_roundtrip(client):
    r = client.get("/api/settings").json()
    assert "values" in r and "meta" in r
    assert r["values"].get("llm.api_key") in ("", None)
    put = client.put("/api/settings", json={"retrieval.top_k": 6, "llm.api_key": ""})
    assert put.status_code == 200, put.text
    assert client.get("/api/settings").json()["values"]["retrieval.top_k"] == 6


def test_export_markdown(client):
    doc_id = upload_text(client, "导出测试.txt", DOC_TEXT)
    _wait_ready(client, doc_id)
    r = client.get(f"/api/documents/{doc_id}/export", params={"fmt": "md"})
    assert r.status_code == 200
    assert "文枢" in r.text or "#" in r.text


def test_library_maintenance_and_backup(client):
    from app import db

    original = DOC_TEXT + "\n\n独有标记 bibliovaultcheck。"
    doc_id = upload_text(client, "文献维护测试.txt", original, collection="演示文库")
    assert _wait_ready(client, doc_id)["status"] == "ready"

    for action in ("reindex", "refresh-summary"):
        response = client.post(f"/api/documents/{doc_id}/{action}")
        assert response.status_code == 200, response.text
        job_id = response.json()["job_id"]
        for _ in range(100):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in {"done", "failed"}:
                break
            time.sleep(0.05)
        assert job["status"] == "done", job
        assert client.get(f"/api/documents/{doc_id}").json()["status"] == "ready"

    updated = client.patch(f"/api/documents/{doc_id}", json={"doi": "10.1234/example", "tags": ["甲_乙"]})
    assert updated.status_code == 200
    assert client.get("/api/documents", params={"q": "10.1234/example", "tag": "甲_乙"}).json()["total"] == 1
    assert client.get("/api/documents", params={"tag": "甲%乙"}).json()["total"] == 0

    backup = client.get("/api/admin/backup", params={"fmt": "zip"})
    assert backup.status_code == 200, backup.text
    stored_name = db.get_document(doc_id)["stored_name"]
    with ZipFile(BytesIO(backup.content)) as archive:
        assert archive.testzip() is None
        assert archive.read("litvault.db").startswith(b"SQLite format 3")
        assert archive.read(f"files/{stored_name}") == original.encode()

    assert client.delete(f"/api/documents/{doc_id}").status_code == 200
    assert db.scalar("SELECT COUNT(*) FROM chunks_fts WHERE doc_id=?", (doc_id,)) == 0
    assert client.get(f"/api/documents/{doc_id}/download").status_code == 404


def test_keyword_scope_applies_before_candidate_limit(client):
    from app import db
    from app.retrieval import keyword_search

    token = "docscopecheck"
    now = db.now_iso()
    with db.get_db() as conn:
        conn.executemany(
            "INSERT INTO documents(id,sha256,filename,stored_name,status,created_at,updated_at) "
            "VALUES(?,?,?,?,'ready',?,?)",
            [(doc_id, doc_id, "", "", now, now) for doc_id in ("scope-out", "scope-in")],
        )
        conn.executemany(
            "INSERT INTO chunks(id,doc_id,ord,text,tokens,created_at) VALUES(?,?,?,?,?,?)",
            [(f"outside-{i}", "scope-out", i, token, token, now) for i in range(125)]
            + [("inside", "scope-in", 0, token + " extra words " * 15, token, now)],
        )
    try:
        hits = keyword_search([token], limit=1, allowed={"scope-in"})
        assert [hit["chunk_id"] for hit in hits] == ["inside"]
    finally:
        db.delete_documents(["scope-out", "scope-in"])
