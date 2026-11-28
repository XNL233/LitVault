"""验证大模型接入后的「摘要 + 问答」质量。

用法（项目根目录）：
    .venv\\Scripts\\python.exe scripts\\verify_llm.py
    .venv\\Scripts\\python.exe scripts\\verify_llm.py --question "频率提示对眼底图像复原有什么影响？"
    .venv\\Scripts\\python.exe scripts\\verify_llm.py --doc doc_xxxxxxxx

脚本做四件事：
1. 读取当前设置，打印 live/demo 模式；
2. 调用一次最小请求测试连通性与延迟；
3. 取一篇已就绪文献，让模型重新生成结构化摘要（不写库）；
4. 基于知识库检索做一次带引用的问答，统计引用编号与拒答情况。

全部通过时退出码为 0；未配置 Key 时退出码为 2。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app import config, db
from app.embeddings import EmbeddingService
from app.llm import LLMService, extract_citation_indices
from app.retrieval import SearchFilters, build_evidence


def _print(title: str) -> None:
    print("\n" + "=" * 64)
    print(title)
    print("=" * 64)


def main() -> int:
    ap = argparse.ArgumentParser(description="验证 DeepSeek / OpenAI 兼容模型的摘要与问答质量")
    ap.add_argument("--question", default="", help="自定义问答问题；默认根据文献标题生成")
    ap.add_argument("--doc", default="", help="指定文献 id；默认取最近一篇已就绪文献")
    args = ap.parse_args()

    settings = config.get_settings()
    llm = LLMService(settings)
    mode = "demo（演示）" if llm.demo else "live（真实模型）"
    print(f"模式：{mode} | provider={llm.provider} | model={llm.model} | base_url={llm.base_url}")
    if llm.demo:
        print("\n当前没有可用的 API Key，脚本不会发起请求。")
        print("请打开 http://127.0.0.1:8862 →「设置」→「大模型」，粘贴 DeepSeek API Key，")
        print("点击「测试大模型」，看到“连接成功”后重新运行本脚本。")
        return 2

    _print("[1/4] 连通性测试")
    test = llm.test()
    print(json.dumps(test, ensure_ascii=False, indent=2))
    if not test.get("ok"):
        print("\n连通性失败：请检查 Key、base_url、model 与网络。")
        return 1

    _print("[2/4] 向量/嵌入配置")
    try:
        emb = EmbeddingService()
        print("embedding provider =", getattr(emb, "provider", "hash"), "| model =", getattr(emb, "model", "hash-512"))
    except Exception as exc:  # 不影响主流程
        print("embedding 初始化提示：", exc)

    _print("[3/4] 结构化摘要（不写入数据库）")
    row = None
    if args.doc:
        row = db.query_one("SELECT * FROM documents WHERE id=?", (args.doc,))
        if row is None:
            print(f"未找到文献：{args.doc}")
            return 1
    if row is None:
        row = db.query_one(
            "SELECT * FROM documents WHERE status='ready' AND page_count>=2 ORDER BY created_at DESC LIMIT 1"
        )
    if row is None:
        print("知识库中没有已就绪文献，请先上传 PDF。")
        return 1
    doc = db.doc_to_dict(row)
    print(f"文献：{doc.get('title')} | {doc.get('year') or '年份未知'} | {doc.get('page_count')} 页 | {doc.get('id')}")

    chunk_rows = db.query("SELECT text FROM chunks WHERE doc_id=? ORDER BY ord", (doc["id"],))
    body = "\n\n".join(r["text"] for r in chunk_rows)[:7000]
    toc = doc.get("toc") or []
    t0 = time.time()
    summary = llm.summarize_document(meta=doc, toc=toc, body_excerpt=body)
    took = time.time() - t0
    markdown = str(summary.get("markdown") or "")
    print(f"\n耗时：{took:.1f}s | Markdown {len(markdown)} 字 | card.findings {len((summary.get('card') or {}).get('findings') or [])} 条")
    print("\n----- 摘要开头 -----")
    print(markdown[:1200] + ("……" if len(markdown) > 1200 else ""))
    print("----- 摘要结尾 -----")
    if summary.get("_warning"):
        print("警告：", summary["_warning"])
    questions = summary.get("suggested_questions") or []
    if questions:
        print("\n建议追问：")
        for q in questions[:3]:
            print(" -", q)

    _print("[4/4] 带引用的知识库问答")
    question = args.question or f"《{doc.get('title')}》的主要结论和关键数据是什么？"
    print("问题：", question)
    result = build_evidence(question, filters=SearchFilters(q=question, mode="hybrid"), top_k=6)
    evidence = result.get("evidence") or []
    print(f"召回片段：{len(evidence)} | 置信度：{result.get('confidence')}")
    t0 = time.time()
    parts: list[str] = []
    for piece in llm.answer_stream(question=question, evidence=evidence, history=[], scope_label="验证脚本：全部文献"):
        parts.append(piece)
    answer = "".join(parts)
    took = time.time() - t0
    print(f"\n耗时：{took:.1f}s | 回答 {len(answer)} 字")
    print("\n----- 回答 -----")
    print(answer[:2000] + ("……" if len(answer) > 2000 else ""))
    print("----- 回答结束 -----")
    cites = extract_citation_indices(answer)
    print("\n引用编号：", cites or "（无）")
    refused = "没有足够依据" in answer or "没有检索到" in answer

    _print("判定")
    checks = [
        ("连通性", bool(test.get("ok"))),
        ("摘要长度≥600字", len(markdown) >= 600),
        ("未降级为抽取式", not summary.get("_warning")),
        ("有文献卡片发现项", bool((summary.get("card") or {}).get("findings"))),
        ("有召回证据", bool(evidence)),
        ("回答带 [n] 引用或明确拒答", bool(cites) or refused),
    ]
    for name, ok in checks:
        print(("PASS  " if ok else "FAIL  ") + name)
    ok_all = all(ok for _, ok in checks)
    print("\n总体：", "通过" if ok_all else "未完全通过（可查看上方输出定位）")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
