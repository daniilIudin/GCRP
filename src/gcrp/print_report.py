from __future__ import annotations

from html import escape
from pathlib import Path
import threading
from uuid import uuid4

from .paper_content import PaperReport, Table, Text


FONT_DIR = Path(__file__).with_name("fonts")
FONT_LOCK = threading.Lock()
FONT = "GCRP Liberation Serif"
FONT_BOLD = FONT + " Bold"
COLOR_INK = "1A2430"
COLOR_ACCENT = "244D65"
COLOR_SECONDARY = "465561"
COLOR_LINE = "CFD8DF"
COLOR_TABLE = "EAF1F5"


def _register_pdf_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    with FONT_LOCK:
        if FONT not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(FONT, str(FONT_DIR / "LiberationSerif-Regular.ttf")))
            pdfmetrics.registerFont(TTFont(FONT_BOLD, str(FONT_DIR / "LiberationSerif-Bold.ttf")))


def _pdf(report, path):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.enums import TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    _register_pdf_fonts()
    ink, accent, secondary, line, fill = (HexColor("#" + color) for color in (
        COLOR_INK, COLOR_ACCENT, COLOR_SECONDARY, COLOR_LINE, COLOR_TABLE))
    margin = 72
    document = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=margin, rightMargin=margin,
                                 topMargin=67, bottomMargin=62, title=report.title, author="GCRP")
    styles = {
        "title": ParagraphStyle("title", fontName=FONT_BOLD, fontSize=19, leading=23, spaceAfter=5, textColor=ink, keepWithNext=True),
        "subtitle": ParagraphStyle("subtitle", fontName=FONT, fontSize=10, leading=13, spaceAfter=12, textColor=secondary, keepWithNext=True),
        "heading": ParagraphStyle("heading", fontName=FONT_BOLD, fontSize=15, leading=18, spaceBefore=9, spaceAfter=6, textColor=ink, keepWithNext=True),
        "subheading": ParagraphStyle("subheading", fontName=FONT_BOLD, fontSize=12, leading=15, spaceBefore=6, spaceAfter=4, textColor=accent, keepWithNext=True),
        "body": ParagraphStyle("body", fontName=FONT, fontSize=12, leading=14, spaceAfter=6, textColor=ink),
        "small": ParagraphStyle("small", fontName=FONT, fontSize=10.5, leading=13, spaceAfter=5, textColor=secondary),
        "hash": ParagraphStyle("hash", fontName=FONT, fontSize=9.5, leading=11.5, spaceAfter=5, splitLongWords=True, textColor=secondary),
        "cell": ParagraphStyle("cell", fontName=FONT, fontSize=10.5, leading=12, textColor=ink),
        "cell_right": ParagraphStyle("cell_right", fontName=FONT, fontSize=10.5, leading=12, textColor=ink, alignment=TA_RIGHT),
        "cell_header": ParagraphStyle("cell_header", fontName=FONT_BOLD, fontSize=10.5, leading=12, textColor=ink, alignment=TA_LEFT),
        "cell_header_right": ParagraphStyle("cell_header_right", fontName=FONT_BOLD, fontSize=10.5, leading=12, textColor=ink, alignment=TA_RIGHT),
    }

    def paragraph(block):
        value = escape(block.value).replace("\n", "<br/>")
        if block.url:
            value = f'<link href="{escape(block.url, quote=True)}" color="#{COLOR_ACCENT}">{value}</link>'
        return Paragraph(value, styles[block.style])

    def table(block):
        rows = []
        for index, row in enumerate([block.headers, *block.rows]):
            cells = []
            for col, value in enumerate(row):
                key = "cell_header" if index == 0 else "cell"
                if col in block.numeric_columns:
                    key += "_right"
                cells.append(Paragraph(escape(value), styles[key]))
            rows.append(cells)
        widths = [fraction * (document.width - 12) for fraction in block.widths]
        out = LongTable(rows, colWidths=widths, repeatRows=1, hAlign="LEFT")
        out.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), fill),
            ("LINEBELOW", (0, 0), (-1, 0), .6, line),
            ("LINEBELOW", (0, 1), (-1, -1), .32, line),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]))
        return out

    def footer(canvas, layout):
        canvas.saveState()
        canvas.setFillColor(secondary)
        canvas.setFont(FONT, 9)
        canvas.drawString(margin, 39, "GCRP. Исследовательский отчёт")
        canvas.drawRightString(letter[0] - margin, 39, str(layout.page))
        canvas.restoreState()

    story = [paragraph(Text(report.title, "title")), paragraph(Text(report.subtitle, "subtitle"))]
    for index, section in enumerate(report.sections):
        if index:
            story.append(PageBreak())
        for block in section:
            if isinstance(block, Table):
                story.extend([table(block), Spacer(1, 6)])
            else:
                story.append(paragraph(block))
    document.build(story, onFirstPage=footer, onLaterPages=footer)


def _docx(report, path):
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.shared import Inches, Pt, RGBColor

    document = Document()
    document.core_properties.author = "GCRP"
    document.core_properties.title = report.title
    document.core_properties.subject = "Gaia DR4"
    document.core_properties.keywords = "Gaia DR4, шаровые скопления"
    document.core_properties.comments = ""
    section = document.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.top_margin, section.bottom_margin = Inches(.93), Inches(.86)
    section.left_margin = section.right_margin = Inches(1)
    section.footer_distance = Inches(.48)

    def set_style(name, size, color=COLOR_INK, bold=False, before=0, after=6, keep_next=False):
        if name not in document.styles:
            style = document.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
            style.base_style = document.styles["Normal"]
        else:
            style = document.styles[name]
        style.font.name, style.font.size = "Times New Roman", Pt(size)
        style.font.color.rgb, style.font.bold, style.font.italic = RGBColor.from_string(color), bold, False
        font = style.element.get_or_add_rPr().rFonts
        for attribute in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            font.attrib.pop(qn("w:" + attribute), None)
        for attribute in ("ascii", "hAnsi", "eastAsia", "cs"):
            font.set(qn("w:" + attribute), "Times New Roman")
        info = style.paragraph_format
        info.space_before, info.space_after = Pt(before), Pt(after)
        info.line_spacing, info.keep_with_next = 1.1, keep_next
        info.widow_control = True

    set_style("Normal", 12)
    set_style("Title", 19, bold=True, after=5, keep_next=True)
    set_style("Subtitle", 10, COLOR_SECONDARY, after=12, keep_next=True)
    set_style("Heading 1", 15, bold=True, before=9, after=6, keep_next=True)
    set_style("Heading 2", 12, COLOR_ACCENT, bold=True, before=6, after=4, keep_next=True)
    set_style("GCRP Note", 10.5, COLOR_SECONDARY, after=5)
    set_style("GCRP Hash", 9.5, COLOR_SECONDARY, after=5)
    set_style("GCRP Table", 10.5, after=0)
    set_style("GCRP Table Header", 10.5, bold=True, after=0, keep_next=True)
    set_style("Footer", 9, COLOR_SECONDARY, after=0)
    for border in document.styles["Title"].element.xpath("./w:pPr/w:pBdr/w:bottom"):
        border.set(qn("w:val"), "nil")
    style_names = {"title": "Title", "subtitle": "Subtitle", "heading": "Heading 1", "subheading": "Heading 2",
                   "body": "Normal", "small": "GCRP Note", "hash": "GCRP Hash"}

    def xml_element(tag, attributes):
        element = OxmlElement("w:" + tag)
        for name, value in attributes.items():
            element.set(qn("w:" + name), str(value))
        return element

    def add_paragraph(block):
        paragraph = document.add_paragraph(style=style_names[block.style])
        if not block.url:
            paragraph.add_run(block.value)
            return
        link = xml_element("hyperlink", {})
        rid = paragraph.part.relate_to(block.url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        link.set(qn("r:id"), rid)
        run = xml_element("r", {})
        formatting = xml_element("rPr", {})
        formatting.append(xml_element("color", {"val": COLOR_ACCENT}))
        formatting.append(xml_element("u", {"val": "single"}))
        run.append(formatting)
        value = xml_element("t", {})
        value.text = block.value
        run.append(value)
        link.append(run)
        paragraph._p.append(link)

    def add_table(block):
        table = document.add_table(rows=0, cols=len(block.headers))
        table.alignment, table.autofit = WD_TABLE_ALIGNMENT.CENTER, False
        for column, fraction in zip(table.columns, block.widths):
            column.width = Inches(6.5 * fraction)
        borders = xml_element("tblBorders", {})
        for side in ("top", "bottom", "insideH"):
            borders.append(xml_element(side, {"val": "single", "sz": 4, "color": COLOR_LINE}))
        table._tbl.tblPr.append(borders)
        cell_margin = xml_element("tblCellMar", {})
        for side in ("top", "bottom", "left", "right"):
            cell_margin.append(xml_element(side, {"w": 80 if side in ("top", "bottom") else 140, "type": "dxa"}))
        table._tbl.tblPr.append(cell_margin)
        for index, content in enumerate([block.headers, *block.rows]):
            row = table.add_row()
            row._tr.get_or_add_trPr().append(xml_element("cantSplit", {}))
            if index == 0:
                row._tr.get_or_add_trPr().append(xml_element("tblHeader", {"val": 1}))
            for col, (cell, value, fraction) in enumerate(zip(row.cells, content, block.widths)):
                cell.width, cell.vertical_alignment = Inches(6.5 * fraction), WD_CELL_VERTICAL_ALIGNMENT.TOP
                paragraph = cell.paragraphs[0]
                paragraph.style = "GCRP Table Header" if index == 0 else "GCRP Table"
                if index == 0:
                    cell._tc.get_or_add_tcPr().append(xml_element("shd", {"fill": COLOR_TABLE}))
                paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT if col in block.numeric_columns else WD_ALIGN_PARAGRAPH.LEFT
                paragraph.add_run(value)
        document.add_paragraph().paragraph_format.space_after = Pt(0)
        document.paragraphs[-1].paragraph_format.line_spacing = Pt(5)

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.LEFT
    footer.add_run("GCRP. Исследовательский отчёт")
    footer.add_run()._r.append(xml_element("ptab", {"alignment": "right", "relativeTo": "margin", "leader": "none"}))
    footer._p.append(xml_element("fldSimple", {"instr": "PAGE"}))

    add_paragraph(Text(report.title, "title"))
    add_paragraph(Text(report.subtitle, "subtitle"))
    for index, part in enumerate(report.sections):
        if index:
            document.add_page_break()
        for block in part:
            if isinstance(block, Text):
                add_paragraph(block)
            else:
                add_table(block)
    document.save(str(path))


def write_paper_report(report: PaperReport, output: Path) -> Path:
    output = Path(output)
    renderers = {".pdf": _pdf, ".docx": _docx}
    renderer = renderers.get(output.suffix.lower())
    if renderer is None:
        raise ValueError("Печатный отчёт поддерживает PDF и DOCX.")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.parent / f".{output.stem}-{uuid4().hex}{output.suffix}"
    try:
        renderer(report, temporary)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output
