"""纯函数测试：分词、FTS 查询、标题识别、分块。"""
from __future__ import annotations

from app import text as T


def test_tokenize_chinese_bigrams():
    toks = T.tokenize("眼底图像的退化修复")
    assert "图像" in toks
    assert "退化" in toks
    assert "修复" in toks
    assert all(len(t) <= 3 for t in toks)


def test_tokenize_mixed_latin():
    toks = T.tokenize("RAG 检索增强 retrieval-augmented")
    assert "rag" in toks
    assert "retrieval-augmented" in toks
    assert "检索" in toks


def test_fts_match_expr():
    expr = T.fts_match_expr("退化 修复")
    assert expr.startswith('"')
    assert "AND" in expr or "OR" in expr


def test_split_sentences():
    s = T.split_sentences("第一句。第二句！第三句？尾句")
    assert len(s) >= 3
    assert "第一句" in s[0]


def test_extract_headings_from_lines():
    pages = [
        {
            "page": 1,
            "text": "1 引言\n本文研究图像复原。\n2 材料与方法\n2.1 样品\n图像样本来自采集点。",
            "lines": [
                {"text": "1 引言", "size": 16, "bold": True},
                {"text": "本文研究图像复原。", "size": 10.5, "bold": False},
                {"text": "2 材料与方法", "size": 14, "bold": True},
                {"text": "2.1 样品", "size": 12, "bold": True},
                {"text": "图像样本来自采集点。", "size": 10.5, "bold": False},
            ],
        }
    ]
    toc = T.extract_headings(pages)
    titles = [t["title"] for t in toc]
    assert any("引言" in t for t in titles)
    assert any("材料与方法" in t for t in titles)


def test_sectionize_and_chunk():
    pages = [{"number": 1, "page": 1, "text": "1 引言\n" + "影像知识库。" * 40 + "\n2 方法\n" + "检索增强生成。" * 40}]
    toc = [{"title": "1 引言", "level": 1, "page": 1}, {"title": "2 方法", "level": 1, "page": 1}]
    sections = T.sectionize(pages, toc)
    assert len(sections) >= 2
    chunks = T.chunk_sections(sections, target=120, overlap=20)
    assert chunks
    assert all(c["text"] for c in chunks)
    assert all("page" in c and "section" in c for c in chunks)
    assert any("引言" in (c["section"] or "") for c in chunks)


def test_extract_keywords_and_doi():
    body = "本文采用图像质量评价（IQA）分析影像质量，DOI: 10.1234/abc.2024.001，结果表明……"
    kws = T.extract_keywords(body, limit=8)
    assert kws
    assert T.extract_doi(body) == "10.1234/abc.2024.001"
    assert T.guess_year("收稿日期：2023-05-01。2024 年发表") in (2023, 2024)


def test_format_citation():
    doc = {"title": "示例", "authors": ["张三", "李四"], "year": 2024, "venue": "医学影像研究"}
    chunk = {"page": 2, "page_end": 2, "section": "1 引言"}
    s = T.format_citation(2, doc, chunk)
    assert "[2]" in s
    assert "张三" in s and "2024" in s
