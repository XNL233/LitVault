"""检索评测脚本：按 CSV 问题集计算召回率、MRR 与拒答准确率。

用法：
    set PYTHONPATH=.
    .venv\\Scripts\\python.exe scripts\\evaluate.py docs\\eval-set.example.csv --top-k 8

CSV 列：
    question        必填，问题文本
    gold_doc        可选，标准答案所在文献 id；为空则用 gold_keyword 判定
    gold_keyword    可选，标准答案应命中的原文关键词（任一命中即算召回）
    expect_refusal  可选，1 表示该题知识库无答案，应拒答（演示模式下阈值较低，仅作参考）
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.retrieval import SearchFilters, hybrid_search  # noqa: E402


def evaluate(path: Path, top_k: int) -> dict:
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    if not rows:
        raise SystemExit("CSV 为空")
    min_score = float(get_settings().get("retrieval.min_score") or 0.18)
    hits = 0
    rr_sum = 0.0
    refusal_total = 0
    refusal_ok = 0
    details = []
    for row in rows:
        q = (row.get("question") or "").strip()
        if not q:
            continue
        gold_doc = (row.get("gold_doc") or "").strip()
        gold_kw = (row.get("gold_keyword") or "").strip()
        expect_refusal = str(row.get("expect_refusal") or "").strip() in ("1", "true", "yes", "是")
        res = hybrid_search(q, filters=SearchFilters(q=q, mode="hybrid"), top_k=top_k)
        chunks = res.get("chunks") or []
        rank = 0
        for i, c in enumerate(chunks, start=1):
            ok = False
            if gold_doc:
                ok = c.get("doc_id") == gold_doc
            if not ok and gold_kw:
                ok = gold_kw in (c.get("text") or "")
            if ok:
                rank = i
                break
        if expect_refusal:
            refusal_total += 1
            refused = (not chunks) or float(res.get("confidence") or 0) < min_score
            if refused:
                refusal_ok += 1
            details.append((q, "拒答题", "通过" if refused else "未拒答"))
            continue
        if rank:
            hits += 1
            rr_sum += 1.0 / rank
        details.append((q, f"rank={rank or '-'}", f"doc={gold_doc or gold_kw or '-'}"))
    total = len([r for r in rows if (r.get("question") or "").strip() and str(r.get("expect_refusal") or "").strip() not in ("1", "true", "yes", "是")])
    total = max(total, 1)
    report = {
        "questions": len(rows),
        "answerable": total,
        f"recall@{top_k}": round(hits / total, 4),
        "mrr": round(rr_sum / total, 4),
        "refusal_total": refusal_total,
        "refusal_accuracy": round(refusal_ok / refusal_total, 4) if refusal_total else None,
        "details": details,
    }
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", type=Path)
    ap.add_argument("--top-k", type=int, default=8)
    args = ap.parse_args()
    db.init_db()
    report = evaluate(args.csv, args.top_k)
    print(f"问题数: {report['questions']}  可答题: {report['answerable']}")
    print(f"Recall@{args.top_k}: {report[f'recall@{args.top_k}']:.2%}    MRR: {report['mrr']:.3f}")
    if report["refusal_total"]:
        print(f"拒答题: {report['refusal_total']}   拒答准确率: {report['refusal_accuracy']:.2%}")
    print("-" * 60)
    for q, rank, doc in report["details"]:
        print(f"[{rank:>8}] {q[:40]:<42} {doc}")
    target = 0.90
    print("-" * 60)
    print(f"验收线 Recall@{args.top_k} ≥ {target:.0%}：{'通过' if report[f'recall@{args.top_k}'] >= target else '未通过'}")


if __name__ == "__main__":
    main()
