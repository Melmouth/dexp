"""Exact report cover flow, shared independently of compatibility transports."""

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Spacer, Paragraph, Table, TableStyle, HRFlowable, PageBreak
from .style import THEMES, SIGNATURE
from .pdf_style import C

CONTENT_W = A4[0] - 2 * 15 * mm


def append_cover(
    elements, title, subtitle, color_theme, *, body_font, body_bold, issued_at, signature=SIGNATURE
):
    """Append the historical flow unchanged, with explicit identity and clock."""
    elements.append(Spacer(1, 40 * mm))

    title_style = ParagraphStyle(
        "CoverTitle",
        fontName=body_bold,
        fontSize=24,
        leading=32,
        alignment=TA_CENTER,
        textColor=colors.Color(30 / 255, 30 / 255, 40 / 255),
        spaceAfter=20,
    )
    safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    elements.append(Paragraph(safe_title.upper(), title_style))

    theme = THEMES.get(color_theme.lower(), THEMES["bleu"])

    if subtitle:
        sub_style = ParagraphStyle(
            "CoverSubtitle",
            fontName=body_bold,
            fontSize=12,
            leading=16,
            alignment=TA_CENTER,
            textColor=colors.Color(*[x / 255 for x in theme["fg"]]),
        )
        safe_sub = subtitle.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        t = Table([[Paragraph(safe_sub, sub_style)]], colWidths=[CONTENT_W])
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.Color(*[x / 255 for x in theme["bg"]])),
                    ("BOX", (0, 0), (-1, -1), 1, colors.Color(*[x / 255 for x in theme["border"]])),
                    ("TOPPADDING", (0, 0), (-1, -1), 10),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                ]
            )
        )
        elements.append(t)

    # Ligne de séparation
    elements.append(Spacer(1, 15 * mm))
    elements.append(HRFlowable(width="60%", thickness=1, color=C["hr"], spaceBefore=5, spaceAfter=5))

    # Date de génération
    date_style = ParagraphStyle(
        "CoverDate",
        fontName=body_font,
        fontSize=10,
        leading=14,
        alignment=TA_CENTER,
        textColor=C["quote_text"],
        spaceBefore=10,
    )
    elements.append(Paragraph(f"Généré le {issued_at}", date_style))
    elements.append(Paragraph(signature, date_style))

    elements.append(PageBreak())
