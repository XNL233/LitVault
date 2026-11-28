"""卫健委通用申报书的封面、正文及文献排版。"""
from __future__ import annotations

import re
from io import BytesIO

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .reports import CITATION

COVER_FIELDS = ("申报类别", "申报单位", "项目负责人", "合作单位", "研究周期")
FIELD_ALIASES = {"申请人": "项目负责人", "课题负责人": "项目负责人", "牵头单位": "申报单位",
                 "研究期限": "研究周期"}
NUMERALS = "一二三四五六七八九十"
INLINE = re.compile(r"\*\*(.+?)\*\*|\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
TABLE_RULE = re.compile(r":?-{3,}:?")
CITATION_GROUP = re.compile(r"\[R\d{1,5}\](?:[ \t]*\[R\d{1,5}\])*")


def _inline(paragraph, text: str) -> None:
    cursor = 0
    for match in INLINE.finditer(text):
        paragraph.add_run(text[cursor:match.start()])
        if match[1]:
            paragraph.add_run(match[1]).bold = True
        else:
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), paragraph.part.relate_to(match[3], RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
            run = paragraph.add_run(match[2])
            run.underline = True
            link.append(run._r)
            paragraph._p.append(link)
        cursor = match.end()
    paragraph.add_run(text[cursor:])


def _table(doc, rows: list[list[str]], widths: list[float], *, header: bool = False) -> None:
    table = doc.add_table(rows=0, cols=len(widths))
    table.style = "Table Grid"
    table.autofit = False
    for col, width in zip(table.columns, widths):
        col.width = Cm(width)
    for index, values in enumerate(rows):
        row = table.add_row()
        properties = row._tr.get_or_add_trPr()
        properties.append(OxmlElement("w:cantSplit"))
        if header and index == 0:
            properties.append(OxmlElement("w:tblHeader"))
        for column, (cell, width, value) in enumerate(zip(row.cells, widths, values)):
            cell.width = Cm(width)
            p = cell.paragraphs[0]
            p.style = "Table Body"
            _inline(p, value)
            if (header and index == 0) or (not header and column == 0):
                for run in p.runs:
                    run.bold = True


def _row(line: str) -> list[str]:
    return [value.strip().replace(r"\|", "|") for value in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def _body(doc, content: str) -> None:
    lines = iter(content.splitlines())
    line = next(lines, None)
    while line is not None:
        line = line.strip()
        following = next(lines, None)
        if line.startswith("|") and following and following.strip().startswith("|"):
            titles, rule = _row(line), _row(following)
            if len(titles) == len(rule) and len(titles) > 1 and all(TABLE_RULE.fullmatch(cell) for cell in rule):
                rows = [titles]
                line = next(lines, None)
                while line is not None and line.strip().startswith("|") and len(_row(line)) == len(titles):
                    rows.append(_row(line))
                    line = next(lines, None)
                weights = [min(38, max(8, max(len(row[index]) for row in rows))) for index in range(len(titles))]
                _table(doc, rows, [15.4 * weight / sum(weights) for weight in weights], header=True)
                continue
        if line:
            heading = re.match(r"^(#{1,6})\s+(.+)", line)
            bullet = re.match(r"^[-+*]\s+(.+)", line)
            numbered = re.match(r"^\d+[.)、]\s*(.+)", line)
            if heading:
                p = doc.add_paragraph(style="Heading 2" if len(heading[1]) <= 3 else "Heading 3")
                _inline(p, heading[2])
            elif bullet:
                _inline(doc.add_paragraph(style="List Bullet"), bullet[1])
            elif numbered:
                _inline(doc.add_paragraph(style="Numbered item"), line)
            else:
                _inline(doc.add_paragraph(), line)
        line = following


def _cover(title: str, content: str) -> tuple[list[list[str]], str]:
    values = dict.fromkeys(COVER_FIELDS, "【待填】")
    body = []
    for line in content.splitlines():
        clean = line.strip().removeprefix("- ").replace("**", "")
        field, delimiter, value = clean.replace(":", "：", 1).partition("：")
        field = FIELD_ALIASES.get(field, field)
        if delimiter and field in values:
            values[field] = value.strip() or "【待填】"
        elif clean not in (title, "### 项目名称", "### 申报信息"):
            body.append(line)
    return [[field, value] for field, value in values.items()], "\n".join(body).strip()


def _references(parts: list[dict]) -> tuple[list[str], list[str]]:
    ordered: dict[str, dict] = {}
    sections = []
    for part in parts:
        by_ref = {source["ref"]: source for source in part["sources"]}

        def replace(match):
            source = by_ref.get(int(match[1]))
            if source is None:
                return match[0]
            doc = ordered.setdefault(source["doc_id"], {"number": len(ordered) + 1, "source": source, "pages": set()})
            if source.get("page"):
                doc["pages"].add(source["page"])
            return f"[{doc['number']}]"

        def replace_group(match):
            entries = [replace(ref) for ref in CITATION.finditer(match[0])]
            return "".join(dict.fromkeys(entries))

        sections.append(CITATION_GROUP.sub(replace_group, part["content"]))
    references = []
    for entry in ordered.values():
        source = entry["source"]
        authors = source.get("authors") or []
        if isinstance(authors, str):
            authors = [authors]
        author_line = ", ".join(authors[:3]) + (" 等" if len(authors) > 3 else "")
        year = source.get("year")
        pages = "、".join(map(str, sorted(entry["pages"])))
        refs = [author_line, source["title"], str(year) if year else "", f"引文页码 {pages}" if pages else ""]
        references.append(f"[{entry['number']}] " + "．".join(value for value in refs if value))
    return sections, references


def health_proposal_docx(title: str, parts: list[dict]) -> bytes:
    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Cm(21), Cm(29.7)
    page.left_margin = page.right_margin = Cm(2.8)
    page.top_margin = page.bottom_margin = Cm(2.35)
    page.different_first_page_header_footer = True
    styles = doc.styles
    for name in ("Cover subtitle", "Table Body", "Reference", "Numbered item"):
        styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH).base_style = styles["Normal"]
    presets = (
        ("Normal", 12, "宋体"), ("Title", 23, "宋体"), ("Cover subtitle", 16, "仿宋"),
        ("Heading 1", 16, "黑体"), ("Heading 2", 13, "黑体"), ("Heading 3", 12, "黑体"),
        ("Table Body", 11, "宋体"), ("Reference", 10.5, "宋体"),
        ("List Bullet", 12, "宋体"), ("Numbered item", 12, "宋体"),
    )
    for name, size, east_asian in presets:
        style = styles[name]
        style.font.name, style.font.size = "Times New Roman", Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        fonts = style.element.get_or_add_rPr().rFonts
        for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn(f"w:{attr}"), None)
        fonts.set(qn("w:eastAsia"), east_asian)
        pf = style.paragraph_format
        pf.line_spacing, pf.space_after = 1.35, Pt(6)
        pf.widow_control = True
        if name.startswith("Heading"):
            pf.space_before, pf.keep_with_next = Pt(12), True
    normal = styles["Normal"].paragraph_format
    normal.alignment, normal.first_line_indent = WD_ALIGN_PARAGRAPH.JUSTIFY, Pt(24)
    for name in ("Title", "Cover subtitle", "Heading 1", "Heading 2", "Heading 3",
                 "Table Body", "Numbered item", "List Bullet", "Reference"):
        styles[name].paragraph_format.first_line_indent = Pt(0)
    for name in ("Title", "Cover subtitle", "Table Body", "Reference"):
        styles[name].paragraph_format.alignment = (
            WD_ALIGN_PARAGRAPH.CENTER if name in ("Title", "Cover subtitle") else WD_ALIGN_PARAGRAPH.LEFT
        )
    styles["Title"].paragraph_format.space_before = Pt(100)
    styles["Title"].paragraph_format.space_after = Pt(24)
    styles["Title"].font.bold = True
    cover_properties = styles["Title"].element.get_or_add_pPr()
    border = cover_properties.find(qn("w:pBdr"))
    if border is not None:
        cover_properties.remove(border)

    content, references = _references(parts)
    profile = next((i for i, part in enumerate(parts) if part["key"] == "profile"), None)
    cover, remaining = _cover(title, content[profile] if profile is not None else "")
    if profile is not None:
        content[profile] = remaining
    doc.add_paragraph("卫生健康科研项目申报书", style="Title")
    caption = doc.add_paragraph(title, style="Cover subtitle")
    caption.paragraph_format.space_after = Pt(36)
    _table(doc, cover, [3.5, 11.9])
    doc.add_page_break()

    number = 0
    for part, value in zip(parts, content):
        if part["key"] == "profile" and not value:
            continue
        heading = part["title"]
        if part["key"] not in {"profile", "abstract"}:
            heading = f"{NUMERALS[number]}、{heading}"
            number += 1
        doc.add_heading(heading, 1)
        _body(doc, value or "【待补充：本章正文】")
    if references:
        p = doc.add_heading("参考文献", 1)
        p.paragraph_format.page_break_before = True
        for ref in references:
            doc.add_paragraph(ref, "Reference")
    footer = page.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.paragraph_format.first_line_indent = Pt(0)
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()
