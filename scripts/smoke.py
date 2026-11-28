"""端到端检查：服务需已启动（默认 http://127.0.0.1:8862）。

用法：
    .venv\\Scripts\\python.exe scripts\\smoke.py [base_url]
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from urllib.parse import urlencode

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8862").rstrip("/")
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not ok:
        failures.append(name)


def get_json(path: str, timeout: int = 15) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def post_json(path: str, payload: dict, timeout: int = 30) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> int:
    health = get_json("/api/health")
    check("健康检查", health.get("ok") is True, f"mode={health.get('mode')}")

    stats = get_json("/api/stats")
    counts = stats.get("counts", {})
    check("统计接口", counts.get("documents", 0) > 0, f"documents={counts.get('documents')} chunks={counts.get('chunks')}")

    if not counts.get("documents"):
        print("知识库为空：请先上传文献")
        return 1

    docs = get_json("/api/documents?status=ready&page_size=3")
    items = docs.get("items", [])
    check("文献列表", bool(items), f"total={docs.get('total')}")
    if not items:
        return 1
    doc = next((item for item in items if str(item.get("filename", "")).lower().endswith(".pdf")), items[0])
    doc_id = doc["id"]

    detail = get_json(f"/api/documents/{doc_id}")
    check("文献详情", bool(detail.get("title")), f"title={str(detail.get('title'))[:24]}")
    check("摘要已生成", bool(detail.get("summary")), f"{len(detail.get('summary') or '')} 字")
    check("目录已生成", bool(detail.get("toc")), f"{len(detail.get('toc') or [])} 条")

    query = detail["title"]
    search = get_json("/api/search?" + urlencode({"q": query, "mode": "hybrid", "top_k": 5}))
    check("混合检索", bool(search.get("chunks")), f"hits={len(search.get('chunks', []))} conf={search.get('confidence')}")

    expand = post_json("/api/search/expand", {"q": query})
    check("AI 联想", bool(expand.get("queries") or expand.get("keywords")), f"queries={len(expand.get('queries', []))}")

    req = urllib.request.Request(
        BASE + "/api/chat",
        data=json.dumps({"question": f"《{query}》的主要贡献是什么？", "doc_ids": [doc_id]}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    events = []
    done = {}
    with urllib.request.urlopen(req, timeout=120) as r:
        event = None
        for raw in r:
            line = raw.decode("utf-8").strip()
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
                events.append(event)
            elif line.startswith("data:") and event == "done":
                done = json.loads(line.split(":", 1)[1].strip())
    answer = done.get("answer", "")
    check("问答 SSE 事件", "meta" in events and "done" in events, f"events={events[:4]}…{events[-1:]}")
    check("问答非空且有引用", len(answer) > 20 and not done.get("refused") and any(c.get("cited") for c in done.get("citations", [])), f"{len(answer)} 字")

    with urllib.request.urlopen(f"{BASE}/api/documents/{doc_id}/export?fmt=md", timeout=30) as r:
        body = r.read().decode("utf-8")
    check("导出 Markdown", query in body and len(body) > 200, f"{len(body)} bytes")

    if str(doc.get("filename", "")).lower().endswith(".pdf"):
        with urllib.request.urlopen(f"{BASE}/api/documents/{doc_id}/page/1?w=600", timeout=60) as r:
            check("原文页图", r.read(8).startswith(b"\x89PNG"))
    else:
        with urllib.request.urlopen(f"{BASE}/api/documents/{doc_id}/file", timeout=30) as r:
            check("原件读取", bool(r.read(1)))

    openapi = get_json("/api/openapi.json")
    check("OpenAPI 文档", len(openapi.get("paths", {})) >= 20, f"paths={len(openapi.get('paths', {}))}")

    print("-" * 56)
    if failures:
        print(f"失败 {len(failures)} 项：{', '.join(failures)}")
        return 1
    print("全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
