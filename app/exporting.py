"""文献阅读笔记导出：Markdown / Word。"""
from __future__ import annotations

import re
from io import BytesIO
from typing import Any


_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _word_content(value: Any) -> Any:
    """PDF 提取文本可能含 XML 1.0 禁止的控制字符，仅清理导出副本。"""
    if isinstance(value, str):
        return _INVALID_XML.sub(" ", value)
    if isinstance(value, dict):
        return {k: _word_content(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_word_content(item) for item in value]
    return value


def proposal_docx(title: str, template: str, sections: list[tuple[str, str, list[str]]], *,
                  health_sections: list[dict] | None = None) -> bytes:
    if health_sections is not None:
        from .health_docx import health_proposal_docx

        return health_proposal_docx(_word_content(title), _word_content(health_sections))
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Cm(21), Cm(29.7)
    page.top_margin = page.bottom_margin = Cm(2.4)
    page.left_margin = page.right_margin = Cm(2.6)
    for name, size, family in (("Title", 22, "微软雅黑"), ("Heading 1", 15, "微软雅黑"),
                               ("Heading 2", 12, "微软雅黑"), ("Normal", 11, "宋体")):
        style = doc.styles[name]
        style.font.name = family
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), family)
    title_properties = doc.styles["Title"].element.get_or_add_pPr()
    border = title_properties.find(qn("w:pBdr"))
    if border is not None:
        title_properties.remove(border)
    for name in ("Heading 1", "Heading 2"):
        heading_format = doc.styles[name].paragraph_format
        heading_format.space_before = Pt(14 if name == "Heading 1" else 9)
        heading_format.space_after = Pt(4)
    title_format = doc.styles["Title"].paragraph_format
    title_format.space_after = Pt(10)
    normal = doc.styles["Normal"].paragraph_format
    normal.line_spacing = 1.4
    normal.space_after = Pt(6)
    doc.add_paragraph(_word_content(title), style="Title")
    doc.add_paragraph(_word_content(template))
    for heading, content, citations in _word_content(sections):
        doc.add_heading(heading, 1)
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            line = re.sub(r"\*\*([^*]+)\*\*", r"\1", line)
            if re.match(r"^#{1,6}\s+", line):
                doc.add_heading(line.lstrip("#").strip(), 2)
            elif line.startswith(("- ", "* ")):
                doc.add_paragraph(line[2:], "List Bullet")
            else:
                doc.add_paragraph(line)
        if citations:
            doc.add_heading("参考文献", 2)
            for reference in citations:
                doc.add_paragraph(reference)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def _authors(doc: dict[str, Any]) -> str:
    authors = doc.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]
    if not authors:
        return ""
    if len(authors) <= 3:
        return "、".join(str(a) for a in authors)
    return "、".join(str(a) for a in authors[:3]) + " 等"


def build_markdown(doc: dict[str, Any]) -> str:
    card = (doc.get("summary_json") or {}).get("card") or {}
    toc = doc.get("toc") or []
    lines: list[str] = [f"# {doc.get('title') or doc.get('filename')}", ""]
    meta_bits = []
    if _authors(doc):
        meta_bits.append(_authors(doc))
    if doc.get("year"):
        meta_bits.append(str(doc["year"]))
    if doc.get("venue"):
        meta_bits.append(str(doc["venue"]))
    if doc.get("doi"):
        meta_bits.append(f"DOI: {doc['doi']}")
    if meta_bits:
        lines += ["> " + " · ".join(meta_bits), ""]
    tags = doc.get("tags") or []
    if tags:
        lines.append("**标签**：" + " ".join(f"`{t}`" for t in tags))
        lines.append("")
    if doc.get("abstract"):
        lines += ["## 摘要", "", doc["abstract"].strip(), ""]
    if toc:
        lines += ["## 目录", ""]
        for i, item in enumerate(toc, 1):
            indent = "  " * max(0, int(item.get("level") or 1) - 1)
            page = f"（第 {item.get('page')} 页）" if item.get("page") else ""
            lines.append(f"{indent}{i}. {item.get('title')} {page}")
        lines.append("")
    if doc.get("summary"):
        lines += ["## AI 阅读笔记", "", doc["summary"].strip(), ""]
    if card:
        lines += ["## 文献卡片", ""]
        labels = [("question", "研究问题"), ("method", "方法"), ("data", "数据/样本"), ("limitations", "局限")]
        for key, label in labels:
            value = card.get(key)
            if value:
                lines.append(f"- **{label}**：{value}")
        if card.get("findings"):
            lines.append("- **主要发现**：")
            for f in card["findings"]:
                lines.append(f"  - {f}")
        if card.get("contributions"):
            lines.append("- **可借鉴点**：")
            for c in card["contributions"]:
                lines.append(f"  - {c}")
        lines.append("")
    questions = (doc.get("summary_json") or {}).get("suggested_questions") or []
    if questions:
        lines += ["## 可继续追问", ""]
        for q in questions:
            lines.append(f"- {q}")
        lines.append("")
    lines += ["---", "", f"*由「文枢 LitVault」导出。文件名：{doc.get('filename')}；解析模型：{doc.get('llm_model') or '未记录'}。AI 生成内容请以原文为准。*"]
    return "\n".join(lines)


def docx_bytes(doc: dict[str, Any]) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    doc = _word_content(doc)
    d = Document()
    normal = d.styles["Normal"]
    normal.font.name = "宋体"
    normal.font.size = Pt(10.5)
    normal.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    for style_name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        style = d.styles[style_name]
        style.font.name = "微软雅黑"
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
        style.font.color.rgb = RGBColor(0x1F, 0x2A, 0x37)

    title = d.add_heading(doc.get("title") or doc.get("filename") or "文献笔记", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.LEFT
    meta_bits = []
    if _authors(doc):
        meta_bits.append(_authors(doc))
    if doc.get("year"):
        meta_bits.append(str(doc["year"]))
    if doc.get("venue"):
        meta_bits.append(str(doc["venue"]))
    if doc.get("doi"):
        meta_bits.append(f"DOI: {doc['doi']}")
    if meta_bits:
        p = d.add_paragraph(" · ".join(meta_bits))
        p.runs[0].italic = True
        p.runs[0].font.size = Pt(9.5)
    tags = doc.get("tags") or []
    if tags:
        d.add_paragraph("标签：" + "、".join(str(t) for t in tags))
    if doc.get("abstract"):
        d.add_heading("摘要", level=1)
        d.add_paragraph(doc["abstract"].strip())
    toc = doc.get("toc") or []
    if toc:
        d.add_heading("目录", level=1)
        for i, item in enumerate(toc, 1):
            text = f"{i}. {item.get('title')}"
            if item.get("page"):
                text += f"（第 {item.get('page')} 页）"
            p = d.add_paragraph(text)
            p.paragraph_format.left_indent = Pt(12 * max(0, int(item.get("level") or 1) - 1))
            p.paragraph_format.space_after = Pt(2)
    if doc.get("summary"):
        d.add_heading("AI 阅读笔记", level=1)
        for block in str(doc["summary"]).split("\n"):
            line = block.rstrip()
            if not line:
                continue
            if line.startswith("### "):
                d.add_heading(line[4:], level=2)
            elif line.startswith("## "):
                d.add_heading(line[3:], level=2)
            elif line.startswith("# "):
                d.add_heading(line[2:], level=1)
            elif line.lstrip().startswith(("- ", "* ")):
                d.add_paragraph(line.lstrip()[2:].strip(), style="List Bullet")
            else:
                d.add_paragraph(line)
    card = (doc.get("summary_json") or {}).get("card") or {}
    if card:
        d.add_heading("文献卡片", level=1)
        rows = [("研究问题", card.get("question")), ("方法", card.get("method")), ("数据/样本", card.get("data")), ("局限", card.get("limitations"))]
        table = d.add_table(rows=0, cols=2)
        table.style = "Table Grid"
        for label, value in rows:
            if not value:
                continue
            cells = table.add_row().cells
            cells[0].text = label
            cells[1].text = str(value)
            cells[0].paragraphs[0].runs[0].bold = True
        for label, values in (("主要发现", card.get("findings")), ("可借鉴点", card.get("contributions"))):
            if not values:
                continue
            p = d.add_paragraph()
            p.add_run(label + "：").bold = True
            for v in values:
                d.add_paragraph(str(v), style="List Bullet")
    questions = (doc.get("summary_json") or {}).get("suggested_questions") or []
    if questions:
        d.add_heading("可继续追问", level=1)
        for q in questions:
            d.add_paragraph(str(q), style="List Bullet")
    d.add_paragraph("—" * 20)
    note = d.add_paragraph("由「文枢 LitVault」导出。AI 生成内容仅供研究参考，请以原文为准。")
    note.runs[0].font.size = Pt(8.5)
    note.runs[0].font.color.rgb = RGBColor(0x6B, 0x72, 0x80)

    buf = BytesIO()
    d.save(buf)
    return buf.getvalue()
