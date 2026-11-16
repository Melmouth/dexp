"""Printable, paginated layout for the supported Markdown report syntax."""

from __future__ import annotations

import io
import re
from pathlib import Path
from datetime import datetime
from html import escape
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from mdit_py_plugins.footnote import footnote_plugin
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate, Flowable, Frame, HRFlowable, LongTable, NextPageTemplate, PageBreak, PageTemplate,
    Paragraph, TableStyle,
)
from reportlab.platypus.doctemplate import LayoutError

from harness.reporting.pdf_style import ALERT_THEMES, C, CODE_THEMES, EMOJI_MAP
from harness.reporting.cover import append_cover
from harness.reporting.style import HEADER_BG, SIGNATURE, THEMES, ZEBRA_BG, hex_of
from harness.product_release import product_manifest

from . import ASSETS, MAX_PDF_BYTES, PdfRenderError
from .mermaid import MAX_DIAGRAMS, MAX_TOTAL_PIXELS, Panel, render_diagram


_BODY = "ReportSans"
_BOLD = "ReportSans-Bold"
_MONO = "ReportMono"
_MARGIN = 15 * 72 / 25.4
_FRAME_WIDTH = A4[0] - 2 * _MARGIN
_FRAME_HEIGHT = A4[1] - 2 * _MARGIN
_DIAGRAM_MARGIN = 32
_DIAGRAM_TOP = 54
_DIAGRAM_BOTTOM = 42
_MAX_PAGES = 280
_INK = C["text"]
_MUTED = C["quote_text"]
_RULE = colors.HexColor("#DCE1E8")
_CODE_ALIASES = {"py": "python", "sh": "bash", "shell": "bash", "js": "javascript", "ts": "typescript",
                 "yml": "yaml"}
_SHORTCODE = re.compile(r":[a-z_+\d-]+:")
_ALERT = re.compile(r"^\[!([A-Z_]+)\][ \t]*\n?", re.IGNORECASE)
_TASK = re.compile(r"^\[([ xX])\][ \t]+")
_DETAIL_OPEN = re.compile(r"\A\s*<details(?:\s+[^<>]*)?>", re.IGNORECASE)
_DETAIL_CLOSE = re.compile(r"</details\s*>", re.IGNORECASE)
_SUMMARY = re.compile(r"\A\s*<summary\s*>(.*?)</summary\s*>", re.IGNORECASE | re.DOTALL)
_HTML_COMMENT = re.compile(r"\A\s*<!--.*?-->\s*\Z", re.DOTALL)


def _fonts(font_dir: Path | None = None) -> None:
    for alias, file in ((_BODY, "DejaVuSans"), (_BOLD, "DejaVuSans-Bold"),
                        ("ReportSans-Italic", "DejaVuSans-Oblique"),
                        ("ReportSans-BoldItalic", "DejaVuSans-BoldOblique"), (_MONO, "DejaVuSansMono")):
        pdfmetrics.registerFont(TTFont(alias, str(ASSETS / f"{file}.ttf")))
    if font_dir is not None:
        mono = font_dir / "JetBrainsMono-Regular.ttf"
        if mono.is_file():
            if mono.stat().st_size > 8 * 1024 * 1024:
                raise PdfRenderError("source_invalid")
            pdfmetrics.registerFont(TTFont(_MONO, str(mono)))
    pdfmetrics.registerFontFamily(_BODY, normal=_BODY, bold=_BOLD, italic="ReportSans-Italic",
                                  boldItalic="ReportSans-BoldItalic")
    pdfmetrics.registerFontFamily(_MONO, normal=_MONO, bold=_MONO, italic=_MONO, boldItalic=_MONO)


def _link_target(value: str) -> str | None:
    if re.search(r"[\x00-\x20\x7f\\]", value) or re.search(r"[\x00-\x1f\x7f\\]", unquote(value)):
        return None
    try:
        target = urlsplit(value)
        if target.scheme in {"http", "https"} and target.hostname and target.username is None:
            return value
        if target.scheme == "mailto" and target.path and "@" in target.path:
            return value
    except ValueError:
        pass
    return None


def _inline(node: SyntaxTreeNode) -> str:
    kind = node.type
    if kind == "text":
        return escape(_SHORTCODE.sub(lambda match: EMOJI_MAP.get(match[0], match[0]), node.content))
    if kind == "code_inline":
        return f'<font name="{_MONO}">{escape(node.content)}</font>'
    if kind == "hardbreak":
        return "<br/>"
    if kind == "softbreak":
        return " "
    if kind == "html_inline":
        return "" if _HTML_COMMENT.fullmatch(node.content) else escape(node.content)
    if kind == "image":
        # Preserve the alt text and leave the external asset untouched.
        return f"[Image : {escape(node.content)}]"
    if kind == "footnote_ref":
        return f"<super>[{node.meta['id'] + 1}]</super>"
    inside = "".join(_inline(child) for child in node.children)
    if tag := {"strong": "b", "em": "i", "s": "strike"}.get(kind):
        return f"<{tag}>{inside}</{tag}>"
    if kind == "link" and (target := _link_target(node.attrs.get("href", ""))):
        return f'<link href="{escape(target, quote=True)}" color="#315F9C">{inside}</link>'
    return inside


def _keep_unreferenced_notes(state) -> None:
    """Retain standalone source notes alongside referenced Markdown footnotes."""
    data = state.env.get("footnotes")
    if data:
        for label, position in data["refs"].items():
            if position < 0:
                data["list"][len(data["list"])] = {"label": label[1:], "count": 0}


def _color(rgb):
    return colors.Color(*(channel / 255 for channel in rgb))


class CodeBlock(Flowable):
    """Keep whitespace and paginate between display lines of long code blocks."""

    font_size = 8.2
    leading = 11.5
    padding = 7
    spaceAfter = 8
    hAlign = "RIGHT"

    def __init__(self, lines: list[str], width: float, foreground: str, background: str):
        super().__init__()
        self.lines = lines
        self.width = width
        self.foreground = foreground
        self.background = background

    def wrap(self, availWidth, availHeight):
        self.height = len(self.lines) * self.leading + 2 * self.padding
        return self.width, self.height

    def split(self, availWidth, availHeight):
        count = int((availHeight - 2 * self.padding) // self.leading)
        if count < 1:
            return []
        return [CodeBlock(lines, self.width, self.foreground, self.background)
                for lines in (self.lines[:count], self.lines[count:]) if lines]

    def draw(self):
        self.canv.setFillColor(colors.HexColor(self.background))
        self.canv.rect(0, 0, self.width, self.height, stroke=0, fill=1)
        self.canv.setFillColor(colors.HexColor(self.foreground))
        text = self.canv.beginText(self.padding, self.height - self.padding - self.font_size)
        text.setFont(_MONO, self.font_size, self.leading)
        for line in self.lines:
            text.textLine(line)
        self.canv.drawText(text)


class DiagramSheet(Flowable):
    """One indivisible, centered figure in its chosen page frame."""

    def __init__(self, panel: Panel, title: Paragraph | None, width: float, height: float):
        super().__init__()
        self.panel, self.title = panel, title
        self.width, self.height = width, height

    def wrap(self, availWidth, availHeight):
        return self.width, self.height

    def draw(self):
        title_height = 0
        if self.title:
            _, title_height = self.title.wrap(self.width, self.height)
            self.title.drawOn(self.canv, 0, self.height - title_height)
            title_height += 18
        available = self.height - title_height
        self.canv.drawImage(ImageReader(io.BytesIO(self.panel.png)),
            (self.width - self.panel.width) / 2, (available - self.panel.height) / 2,
            width=self.panel.width, height=self.panel.height, mask="auto")


class Layout:
    def __init__(self, theme: str):
        self.theme_name = theme
        self.theme = THEMES[theme]
        self.parser = (MarkdownIt("commonmark", {"html": True, "maxNesting": 24})
                       .enable(("table", "strikethrough")).use(footnote_plugin))
        self.parser.core.ruler.before("footnote_tail", "retain_document_notes", _keep_unreferenced_notes)
        self.body = ParagraphStyle("ReportBody", fontName=_BODY, fontSize=10, leading=14,
                                   textColor=_INK, spaceAfter=5, splitLongWords=1)
        self.caption = ParagraphStyle("ReportCaption", parent=self.body, fontName=_BOLD, fontSize=9,
                                      leading=13, textColor=_MUTED, spaceBefore=6)
        self.diagram_count = 0
        self.diagram_pixels = 0
        self.table_cells = 0
        self.story: list[Flowable] = []

    def cover(self, title: str, subtitle: str, signature: str, issued_at: str) -> None:
        # Reuse the historical flow itself: its frame padding, wrapping and
        # collapsed paragraph margins are part of the cover's visual contract.
        elements = []
        append_cover(elements, title, subtitle, self.theme_name,
            body_font=_BODY, body_bold=_BOLD, issued_at=issued_at, signature=escape(signature))
        self.story.extend(elements[:-1])
        self.story.extend((NextPageTemplate("body"), PageBreak()))

    def add_blocks(self, nodes: list[SyntaxTreeNode], *, indent: int = 0, quote: bool = False,
                   marker: str | None = None) -> None:
        indent = min(indent, 150)
        for node in nodes:
            kind = node.type
            if kind in ("paragraph", "heading"):
                self._paragraph(node, indent, quote, marker)
                marker = None
                continue
            if marker:
                self.story.append(Paragraph(escape(marker), self.body))
                marker = None
            if kind in ("bullet_list", "ordered_list"):
                start = int(node.attrs.get("start", 1))
                for i, item in enumerate(node.children, start):
                    label = f"{i}." if kind == "ordered_list" else "•"
                    self.add_blocks(item.children, indent=indent + 22, quote=quote, marker=label)
            elif kind in ("code_block", "fence"):
                language = node.info.split(None, 1)[0].casefold() if node.info.strip() else ""
                if language == "mermaid":
                    self._diagram(node.content, indent)
                else:
                    self._code(node.content, language, indent)
            elif kind == "blockquote":
                self._blockquote(node, indent)
            elif kind == "table":
                self._table(node, indent)
            elif kind == "hr":
                self.story.append(HRFlowable(width="100%", color=_RULE, thickness=0.7,
                                             spaceBefore=4, spaceAfter=10))
            elif kind == "footnote_block":
                self.story.append(Paragraph("Notes", self.caption))
                for footnote in node.children:
                    self.add_blocks(footnote.children, indent=indent + 22, marker=f"[{footnote.meta['id'] + 1}]")
            elif kind == "html_block":
                self._html(node.content, indent, quote)
            elif kind != "footnote_anchor":
                self.add_blocks(node.children, indent=indent, quote=quote)

    def _paragraph(self, node: SyntaxTreeNode, indent: int, quote: bool, marker: str | None) -> None:
        value = _inline(node).strip()
        if marker and node.children and (task := _TASK.match(node.children[0].content)):
            marker = "☐" if task[1] == " " else "☑"
            value = value[task.end():].lstrip()
        style = ParagraphStyle("Indented", parent=self.body, leftIndent=indent, bulletFontName=_BODY,
                               bulletIndent=max(0, indent - 22), bulletFontSize=9.4)
        if quote:
            style.textColor = _MUTED
            style.borderWidth = 0.5
            style.borderColor = _RULE
            style.borderPadding = (4, 7, 4, 7)
            style.backColor = colors.HexColor("#F6F8FB")
        if node.type == "heading":
            level = int(node.tag[1:])
            style.fontName = _BOLD
            style.fontSize = (18, 15, 13, 11, 10, 9)[level - 1]
            style.leading = (22, 18, 16, 14, 13, 12)[level - 1]
            style.textColor = C[f"h{level}"]
            style.spaceBefore = 12 if level <= 2 else 8
            style.spaceAfter = 6 if level <= 2 else 4
            style.keepWithNext = 1
        if value:
            paragraph = Paragraph(value, style, bulletText=marker)
            paragraph.report_heading = node.type == "heading"
            self.story.append(paragraph)

    def _blockquote(self, node: SyntaxTreeNode, indent: int) -> None:
        children = node.children
        inline = children[0].children if children and children[0].type == "paragraph" else []
        alert = _ALERT.match(inline[0].content) if inline else None
        if alert:
            style = ALERT_THEMES.get(alert[1].lower(), ALERT_THEMES["note"])
            self.story.append(Paragraph(f"{style['icon']}  {style['label']}", ParagraphStyle(
                "Alert", parent=self.caption, leftIndent=indent + 14, textColor=_color(style["title"]),
                backColor=_color(style["bg"]), borderPadding=4, keepWithNext=1)))
            first = _inline(inline[0])
            remainder = first[alert.end():].strip()
            if remainder:
                self.story.append(Paragraph(remainder, ParagraphStyle("AlertText", parent=self.body,
                                                                      leftIndent=indent + 14)))
            children = children[1:]
        self.add_blocks(children, indent=indent + 14, quote=True)

    def _html(self, source: str, indent: int, quote: bool) -> None:
        if _HTML_COMMENT.fullmatch(source):
            return
        opening = _DETAIL_OPEN.match(source)
        rest = source[opening.end():] if opening else source
        summary = _SUMMARY.match(rest)
        closing = _DETAIL_CLOSE.match(rest.lstrip())
        if opening or summary or closing:
            if summary:
                inline = SyntaxTreeNode(self.parser.parseInline(summary[1])).children
                self.story.append(Paragraph("".join(_inline(node) for node in inline), ParagraphStyle(
                    "Details", parent=self.caption, leftIndent=indent, keepWithNext=1)))
                rest = rest[summary.end():]
            elif closing:
                rest = rest.lstrip()[closing.end():]
            self.add_blocks(SyntaxTreeNode(self.parser.parse(rest)).children, indent=indent, quote=quote)
        else:
            self.story.append(Paragraph(escape(source), ParagraphStyle("LiteralHTML", parent=self.body,
                                                                       leftIndent=indent)))

    def _code(self, source: str, language: str, indent: int) -> None:
        language_key = _CODE_ALIASES.get(language, language)
        if language_key in CODE_THEMES:
            palette = CODE_THEMES[language_key]
            foreground, background = ("#" + hex_of(palette[key]) for key in ("fg", "bg"))
        else:
            foreground, background = "#313943", "#F1F3F6"
        width = _FRAME_WIDTH - indent
        char_width = pdfmetrics.stringWidth("M", _MONO, CodeBlock.font_size)
        max_chars = int((width - CodeBlock.padding * 2) // char_width)
        wrapped = []
        for line in source.expandtabs(4).splitlines():
            if line:
                wrapped.extend(line[i:i + max_chars] for i in range(0, len(line), max_chars))
            else:
                wrapped.append("")
        if language and language != "text":
            self.story.append(Paragraph(escape(language[:40].upper()), ParagraphStyle(
                "Language", parent=self.caption, leftIndent=indent, keepWithNext=1)))
        if wrapped:
            self.story.append(CodeBlock(wrapped, width, foreground, background))

    def _diagram(self, source: str, indent: int) -> None:
        self.diagram_count += 1
        if self.diagram_count > MAX_DIAGRAMS:
            raise PdfRenderError("document_too_large")
        title = None
        headings = []
        while self.story and getattr(self.story[-1], "report_heading", False):
            headings.append(self.story.pop().text)
        if headings:
            title = Paragraph("<br/>".join(reversed(headings)), ParagraphStyle("DiagramTitle", parent=self.body,
                fontName=_BOLD, textColor=C["h1"], fontSize=15, leading=20))
        sizes = []
        for page_width, page_height in (A4, landscape(A4)):
            width = page_width - 2 * _DIAGRAM_MARGIN
            height = page_height - _DIAGRAM_TOP - _DIAGRAM_BOTTOM
            title_height = title.wrap(width, height)[1] + 18 if title else 0
            if height - title_height < 40:
                raise PdfRenderError("document_too_large")
            sizes.append((width, height - title_height))
        panel, pixels, horizontal = render_diagram(source, sizes[0], sizes[1],
            MAX_TOTAL_PIXELS - self.diagram_pixels, palette={
                "--pele-bg": "#ffffff", "--pele-fg": "#243041", "--pele-muted": "#526176",
                "--pele-line": "#526b8b", "--pele-accent": "#" + hex_of(self.theme["fg"]),
                "--pele-surface": "#" + hex_of(self.theme["bg"]),
                "--pele-surface-alt": "#f5f8fc", "--pele-border": "#" + hex_of(self.theme["border"]),
                "--pele-radius": "4",
            })
        self.diagram_pixels += pixels
        template = "diagram_landscape" if horizontal else "diagram_portrait"
        if self.story and isinstance(self.story[-1], PageBreak):
            if len(self.story) >= 2 and isinstance(self.story[-2], NextPageTemplate):
                self.story[-2] = NextPageTemplate(template)
            else:
                self.story.insert(len(self.story) - 1, NextPageTemplate(template))
        else:
            self.story.extend((NextPageTemplate(template), PageBreak()))
        page_size = landscape(A4) if horizontal else A4
        self.story.append(DiagramSheet(panel, title, page_size[0] - 2 * _DIAGRAM_MARGIN,
                                      page_size[1] - _DIAGRAM_TOP - _DIAGRAM_BOTTOM))
        self.story.extend((NextPageTemplate("body"), PageBreak()))

    def _table(self, node: SyntaxTreeNode, indent: int) -> None:
        rows = [row.children for group in node.children for row in group.children]
        column_count = len(rows[0])
        self.table_cells += len(rows) * column_count
        if self.table_cells > 52_000:
            raise PdfRenderError("document_too_large")
        width = _FRAME_WIDTH - indent
        max_columns = int(width // 40)
        # Keep the row identifier in view when an unusually wide table needs
        # several column groups. All columns and the original row order survive.
        groups = [list(range(column_count))] if column_count <= max_columns else [
            [0, *range(i, min(i + max_columns - 1, column_count))]
            for i in range(1, column_count, max_columns - 1)
        ]
        alignments = {"text-align:left": TA_LEFT, "text-align:center": TA_CENTER, "text-align:right": TA_RIGHT}
        for group_index, columns in enumerate(groups, 1):
            cells = []
            for row_index, row in enumerate(rows):
                line = []
                for index in columns:
                    cell = row[index]
                    style = ParagraphStyle("Cell", parent=self.body, spaceAfter=0, fontSize=8.5, leading=12,
                                           fontName=_BOLD if row_index == 0 else _BODY,
                                           alignment=alignments.get(cell.attrs.get("style"), TA_LEFT))
                    line.append(Paragraph(_inline(cell), style))
                cells.append(line)
            if len(groups) > 1:
                self.story.append(Paragraph(f"Tableau · colonnes {group_index}/{len(groups)}", self.caption))
            self.story.append(LongTable(cells, colWidths=[width / len(columns)] * len(columns), repeatRows=1,
                                        splitByRow=1, splitInRow=1, hAlign="RIGHT", spaceAfter=10, style=TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), _color(HEADER_BG)),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _color(ZEBRA_BG)]),
                ("GRID", (0, 0), (-1, -1), 0.4, C["quote_bar"]),
                ("LINEBELOW", (0, 0), (-1, 0), 0.6, _RULE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ])))


def _page(canvas, doc) -> None:
    if doc.page > _MAX_PAGES:
        raise PdfRenderError("document_too_large")
    canvas.saveState()
    width, height = doc.pageTemplate.pagesize
    canvas.setFont(_MONO, 8)
    canvas.setFillColor(C["header_sig"])
    signature = f"Date d'édition : {doc.issued_at} | Rapport généré par {doc.author}"
    signature_size = min(8, (width - 2 * _MARGIN) / pdfmetrics.stringWidth(signature, _MONO, 1))
    canvas.setFont(_MONO, signature_size)
    canvas.drawRightString(width - _MARGIN, height - 10 * 72 / 25.4, signature)
    canvas.setStrokeColor(colors.HexColor("#DCDCDC"))
    canvas.line(_MARGIN, height - 13 * 72 / 25.4, width - _MARGIN, height - 13 * 72 / 25.4)
    canvas.setFont(_MONO, 8)
    canvas.drawCentredString(width / 2, 10 * 72 / 25.4, f"— {doc.page} —")
    canvas.restoreState()


def build_pdf(markdown: str, title: str, subtitle: str, theme: str, *, font_dir: Path | None = None) -> bytes:
    _fonts(font_dir)
    signature = " ".join(str(product_manifest().get("display_name") or SIGNATURE).split())
    issued_at = datetime.now().strftime("%d/%m/%Y à %H:%M")
    layout = Layout(theme)
    layout.cover(title, subtitle, signature, issued_at)
    layout.add_blocks(SyntaxTreeNode(layout.parser.parse(markdown)).children)
    output = io.BytesIO()
    doc = BaseDocTemplate(output, pagesize=A4, title=title, author=signature, subject=subtitle,
                           pageCompression=1, invariant=1)
    doc.issued_at = issued_at
    templates = []
    for name in ("cover", "body"):
        if name == "cover":
            # SimpleDocTemplate.output() in the original converter uses 20 mm
            # vertical margins and ReportLab's default 6 pt frame padding.
            cover_margin = 20 * 72 / 25.4
            frame = Frame(_MARGIN, cover_margin, _FRAME_WIDTH, A4[1] - 2 * cover_margin)
        else:
            frame = Frame(_MARGIN, _MARGIN, _FRAME_WIDTH, _FRAME_HEIGHT,
                           leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        templates.append(PageTemplate(id=name, frames=[frame], pagesize=A4, onPage=_page))
    for name, size in (("diagram_portrait", A4), ("diagram_landscape", landscape(A4))):
        frame = Frame(_DIAGRAM_MARGIN, _DIAGRAM_BOTTOM, size[0] - 2 * _DIAGRAM_MARGIN,
                       size[1] - _DIAGRAM_TOP - _DIAGRAM_BOTTOM,
                       leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        templates.append(PageTemplate(id=name, frames=[frame], pagesize=size, onPage=_page))
    doc.addPageTemplates(templates)
    try:
        doc.build(layout.story)
    except LayoutError:
        raise PdfRenderError("render_failed") from None
    if output.tell() > MAX_PDF_BYTES:
        raise PdfRenderError("document_too_large")
    return output.getvalue()
