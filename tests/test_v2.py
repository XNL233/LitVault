"""V2 入口回归覆盖研究分类、检索范围、引用核对和报告归属。"""
import json
import time

from conftest import upload_text


def ready(client, doc_id):
    until = time.monotonic() + 12
    while time.monotonic() < until:
        doc = client.get(f"/api/documents/{doc_id}").json()
        if doc["status"] == "ready":
            return doc
        time.sleep(0.05)
    raise AssertionError(doc["status"])


def test_topic_search_and_grounded_chat(client, monkeypatch):
    from app.llm import LLMService

    doc_id = upload_text(client, "retinal-restoration.txt",
        "Fundus image restoration for retinal screening\n\n" +
        "The restoration model preserves retinal vessels and improves contrast of the fundus image. " * 14)
    path = "/api/documents/" + doc_id
    doc = ready(client, doc_id)
    assert set(doc["categories"]) == {"眼底", "图像修复", "医学图像"}
    assert doc_id in {doc["id"] for doc in client.get("/api/documents?category=眼底").json()["items"]}
    hits = client.get("/api/search", params={"q": "眼底图像修复", "category": "眼底", "mode": "keyword", "top_k": 1}).json()
    assert len(hits["chunks"]) == 1 and "restoration" in hits["terms"]
    assert hits["chunks"][0]["doc_id"] == doc_id
    assert client.patch(path, json={"categories": ["新主题", "新主题"]}).json()["document"]["categories"] == ["新主题"]
    assert client.patch(path, json={"title": "New retinal title"}).json()["document"]["categories"] == ["新主题"]
    assert not client.get("/api/search", params={"q":"fundus","category":"眼底","doc_ids":doc_id}).json()["chunks"]
    assert "眼底" in client.patch(path, json={"categories": None}).json()["document"]["categories"]
    chat = {"question": "眼底图像如何修复？", "focus_chunk": hits["chunks"][0]["chunk_id"], "doc_ids":[doc_id],
            "analysis": "methods"}
    def result():
        stream = client.post("/api/chat", json=chat)
        return json.loads([line[6:] for line in stream.text.splitlines() if line.startswith("data: ")][-1])
    answer = result()
    assert not answer["refused"] and answer["citations"][0]["chunk_id"] == chat["focus_chunk"]
    assert "方法核对" in answer["answer"]
    unrelated = "火星着陆器的燃油阀门如何装配？"
    assert not client.get("/api/search", params={"q": unrelated,"doc_ids": doc_id}).json()["chunks"]
    unrelated_request = {"question": unrelated, "doc_ids": [doc_id]}
    stream = client.post("/api/chat", json=unrelated_request)
    assert json.loads([line[6:] for line in stream.text.splitlines() if line.startswith("data: ")][-1])["refused"]
    monkeypatch.setattr(LLMService, "answer_stream", lambda self, **kw: iter(["结论 [999]"]))
    rejected = result()
    assert rejected["refused"] and "[999]" not in rejected["answer"]
    assert client.patch(path, json={"allow_retrieval":False}).status_code == 200
    assert client.post("/api/chat", json=chat).status_code == 422


def test_report_basis_scope_and_auth(client, monkeypatch):
    from app import config, reports

    ids = [upload_text(client, f"方法{i}.txt", f"域适应研究{i}\n\n" + f"第{i}项研究使用眼底图像进行频率提示复原实验。" * 16) for i in (1,2)]
    for doc_id in ids:
        ready(client, doc_id)
    request = {"title":"频率提示复原研究","template":"health","brief":"拟验证方法。","source_ids":ids,"basis_ids":[ids[1]]}
    draft = client.post("/api/reports", json=request).json()
    assert draft["basis_ids"] == [ids[1]]
    part = next(s for s in draft["sections"] if s["key"] == "team")
    evidence = reports._evidence(draft, part, "前期工作")
    assert evidence and {r["doc_id"] for r in evidence} == {ids[1]}
    assert reports._evidence(draft | {"basis_ids": []}, part, "") == []
    assert client.post("/api/reports", json=request | {"basis_ids":["missing"]}).status_code == 422
    private = client.get("/api/conversations").json()["items"]
    if not private:
        client.post("/api/chat", json={"question":"频率提示", "doc_ids": ids})
        private = client.get("/api/conversations").json()["items"]
    admin_chat = private[0]["id"]
    viewer = client.post("/api/admin/users", json={"username":"v2viewer", "password":"test-only-secret", "role":"viewer"}).json()
    from app import security
    token = security.create_session(viewer["id"])
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    assert client.get("/api/reports/"+draft["id"]).status_code == 401
    assert client.patch("/api/documents/"+ids[0], json={"categories":["私有"]}).status_code == 401
    auth = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/documents/"+ids[0], headers=auth).status_code == 200
    assert client.patch("/api/documents/"+ids[0], json={"categories":["私有"]}, headers=auth).status_code == 403
    assert client.get("/api/reports/"+draft["id"], headers=auth).status_code == 403
    assert client.get("/api/admin/backup?fmt=zip", headers=auth).status_code == 403
    assert client.get("/api/conversations", headers=auth).json()["items"] == []
    assert client.get("/api/stats", headers=auth).json()["recent_conversations"] == []
    assert client.get("/api/conversations/"+admin_chat, headers=auth).status_code == 404
    assert client.post("/api/chat", json={"question":"复原", "conversation_id":admin_chat}, headers=auth).status_code == 404
    assert client.post("/api/chat", json={"question":"复原", "doc_ids":ids}, headers=auth).status_code == 200
    assert len(client.get("/api/conversations", headers=auth).json()["items"]) == 1


def test_word_export_handles_pdf_control_characters():
    from io import BytesIO
    from docx import Document
    from app.exporting import docx_bytes, proposal_docx

    raw = "眼底\x05图像\n原文"
    notes = docx_bytes({"title": raw, "abstract": raw})
    general = proposal_docx(raw, "面上项目", [("立项依据", raw, [raw])])
    health = proposal_docx(raw, "卫健委", [], health_sections=[
        {"key": "rationale", "title": "立项依据", "content": raw, "sources": []}])
    for result in (notes, general, health):
        paragraphs = "\n".join(p.text for p in Document(BytesIO(result)).paragraphs)
        assert "眼底 图像" in paragraphs and "原文" in paragraphs
