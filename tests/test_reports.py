import json
import time
from io import BytesIO

from conftest import upload_text


def _wait(client, url):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        item = client.get(url).json()
        if item["status"] in {"ready", "done", "failed"}:
            return item
        time.sleep(0.06)
    raise AssertionError(url)


def test_report_workflow(client, monkeypatch):
    from docx import Document
    from app import config, reports

    title = "眼底影像质量评估与分层验证"
    text = f"{title}\n\n研究使用眼底影像评估方法。本文提出分层验证设计，以图像质量为评价指标。\n" * 8
    source = upload_text(client, "科研项目参考.txt", text)
    assert _wait(client, f"/api/documents/{source}")["status"] == "ready"
    template_ids = {item["id"] for item in client.get("/api/reports/templates").json()["items"]}
    assert template_ids == {"health", "nsfc"}
    assert source in {item["id"] for item in client.get("/api/reports/sources").json()["items"]}

    checked_retry = False

    def mock_complete(self, messages, **kwargs):
        nonlocal checked_retry
        context = json.loads(messages[1]["content"])
        assert context["项目名称"] == title
        refs = context["本章参考文献片段"]
        assert all(ref["doc_id"] == source for ref in refs)
        if context["本章"] == "项目摘要" and len(messages) == 2:
            return json.dumps({"content": "无法核对的引用 [R999]"})
        if len(messages) == 3:
            checked_retry = True
        citation = f" [R{refs[0]['ref']}]" if refs else ""
        return json.dumps({"content": f"拟开展分层验证。{citation} {context['本章修改要求']}"})

    monkeypatch.setattr(reports.LLMService, "complete", mock_complete)
    settings = config.get_settings() | {"llm.provider": "ollama"}
    monkeypatch.setattr(config, "get_settings", lambda: settings)

    def create(template):
        response = client.post("/api/reports", json={
            "title": title, "template": template, "brief": "拟以眼底影像开展分层验证。",
            "source_ids": [source],
        })
        assert response.status_code == 201, response.text
        return "/api/reports/" + response.json()["id"]

    def generate(path, query=""):
        response = client.post(path + "/generate" + query)
        assert response.status_code == 202, response.text
        assert _wait(client, "/api/jobs/" + response.json()["job_id"])["status"] == "done"
        return client.get(path).json()["sections"]

    health = create("health")
    initial = generate(health)
    assert len(initial) == 8 and all(section["content"] for section in initial)
    assert checked_retry and "[R999]" not in initial[1]["content"]
    editable = initial[1]
    url = health + "/sections/" + editable["key"]
    edit = {"content": "手动校订内容", "instruction": "按两个研究任务撰写", "revision": editable["revision"]}
    assert client.put(url, json=edit).status_code == 200
    assert client.put(url, json=edit).status_code == 409
    regenerated = generate(health, "?section=" + editable["key"])
    assert "按两个研究任务撰写" in regenerated[1]["content"]
    assert initial[0] == regenerated[0]
    assert "按两个研究任务撰写" in client.get(health + "/export?fmt=md").text
    exported = Document(BytesIO(client.get(health + "/export").content))
    assert exported.paragraphs[0].text == "卫生健康科研项目申报书"
    assert exported.paragraphs[1].text == title
    assert exported.tables[0].cell(0, 0).text == "申报类别"
    assert "项目摘要" in [p.text for p in exported.paragraphs if p.style.name == "Heading 1"]
    assert [p.text for p in exported.paragraphs if p.text == "参考文献"] == ["参考文献"]
    assert len([p for p in exported.paragraphs if p.style.name == "Reference"]) == 1

    reference = next(ref for part in regenerated for ref in part["sources"])
    edit = {
        "content": "### 进度\n\n| 阶段 | 任务 |\n| --- | --- |\n| 试点 | **验证** |\n\n参见 [R9]。",
        "revision": regenerated[1]["revision"],
        "citations": [{"ref": 8, "chunk_id": reference["chunk_id"]}],
    }
    assert client.put(url, json=edit).status_code == 422
    edit["citations"][0]["ref"] = 9
    saved = client.put(url, json=edit)
    assert saved.status_code == 200
    assert saved.json()["sections"][1]["sources"][0]["doc_id"] == source
    reformatted = Document(BytesIO(client.get(health + "/export").content))
    assert reformatted.tables[1].cell(1, 1).text == "验证"
    assert reformatted.tables[1].cell(1, 1).paragraphs[0].runs[1].bold

    nsfc = create("nsfc")
    notes = generate(nsfc)
    assert all(section["notes"] and not section["content"] for section in notes)
    assert "待核对的文献片段" not in client.get(nsfc + "/export?fmt=md").text
