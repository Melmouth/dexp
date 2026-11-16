
from tools.compatibility_baseline import baseline_path
import gzip
import hashlib
import io
import importlib.util
import json
import re
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader
from reportlab.pdfbase import pdfmetrics

from harness.product.pdf import ASSETS, MAX_MARKDOWN_BYTES, PdfRenderError, render_pdf
from harness.product.pdf.mermaid import MAX_TOTAL_PIXELS, SVG_NS, _static_svg, render_panels


@pytest.mark.parametrize(("title", "subtitle", "theme"), [
    ("Données acheteurs : attribution des achats et circulation des données", "", "bleu"),
    ("Règles d’achat\nContrôles et rapprochements", "Périmètre vérifié\nÉtablissements et sociétés", "vert"),
    ("Audit & périmètre <étendu>", "Clés & périodes <valides>", "rouge"),
    ("Analyse des fournisseurs", "Conclusions de l’étude", "jaune"),
    ("Analyse des fournisseurs", "Conclusions de l’étude", "violet"),
    ("Analyse des fournisseurs", "Conclusions de l’étude", "orange"),
])
def test_cover_matches_the_executed_original_text_fonts_and_geometry(tmp_path, monkeypatch, title, subtitle, theme):
    from harness.product.pdf import layout

    if not Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf").is_file():
        pytest.skip("The historical Linux font selection is required to execute this visual oracle")
    original_path = baseline_path('scripts/md_to_pdf.py')
    spec = importlib.util.spec_from_file_location("original_pdf_cover_oracle", original_path)
    original = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(original)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 11, 13, 3)

    original.datetime = FixedDatetime
    monkeypatch.setattr(layout, "datetime", FixedDatetime)
    paragraph = original.Paragraph
    original.Paragraph = lambda value, *args, **kwargs: paragraph(
        "Data Explorer" if value == "Harness" else value, *args, **kwargs)
    header_footer = original.PDFGenerator._header_footer

    class SignatureCanvas:
        def __init__(self, canvas):
            self.canvas = canvas

        def __getattr__(self, name):
            return getattr(self.canvas, name)

        def drawRightString(self, x, y, value, *args, **kwargs):
            return self.canvas.drawRightString(x, y, value.replace("généré par Harness", "généré par Data Explorer"),
                                               *args, **kwargs)

    original.PDFGenerator._header_footer = lambda self, canvas, doc: header_footer(self, SignatureCanvas(canvas), doc)
    reference = tmp_path / "original.pdf"
    source = "# Conclusion\n\nUn résultat vérifié."
    original.generate_pdf(source, str(reference), title=title, subtitle=subtitle, color=theme)
    expected = PdfReader(reference).pages[0]
    observed = PdfReader(io.BytesIO(layout.build_pdf(source, title, subtitle, theme))).pages[0]

    def positions(page):
        result = []
        paths = []

        def capture(value, ctm, tm, font, size):
            if value.strip():
                result.append((value, round(ctm[0] * tm[4] + ctm[2] * tm[5] + ctm[4], 4),
                               round(ctm[1] * tm[4] + ctm[3] * tm[5] + ctm[5], 4),
                               str(font.get("/BaseFont")).split("+")[-1], size))

        def capture_path(operator, values, ctm, tm):
            if operator not in (b"m", b"l", b"re"):
                return
            x, y = (float(value) for value in values[:2])
            points = [(x, y)]
            if operator == b"re":
                points.append((x + float(values[2]), y + float(values[3])))
            paths.append((operator, tuple((round(ctm[0] * px + ctm[2] * py + ctm[4], 4),
                                            round(ctm[1] * px + ctm[3] * py + ctm[5], 4))
                                           for px, py in points)))

        page.extract_text(visitor_text=capture, visitor_operand_before=capture_path)
        return result, paths

    assert observed.extract_text() == expected.extract_text()
    assert positions(observed) == positions(expected)


@pytest.mark.parametrize(("title", "subtitle"), [
    ("Synthèse des flux acheteurs\nModélisation et règles de rapprochement",
     "Données vérifiées : périodes, sociétés et établissements\nSources et limites de l’analyse"),
    (("Évaluation des données d’achat, des fournisseurs et des règles de rapprochement. " * 4)[:255],
     ("Périmètre élargi : contrôle des versions, suppressions et clés composites. " * 4)[:240]),
    ("É\n" * 127 + "À", "Î\n" * 119 + "Ô"),
])
def test_cover_keeps_long_accented_titles_subtitles_and_identity_on_one_page(title, subtitle):
    from harness.product.pdf.layout import _fonts

    _fonts()
    reader = PdfReader(io.BytesIO(render_pdf("Une conclusion conservée.", title=title, subtitle=subtitle)))
    assert len(reader.pages) == 2
    assert reader.metadata.title == title
    assert reader.metadata.author == "Data Explorer"
    assert reader.metadata.subject == subtitle
    cover = reader.pages[0]
    text = cover.extract_text()
    normalized = " ".join(text.split())
    assert " ".join(title.upper().split()) in normalized
    assert " ".join(subtitle.split()) in normalized
    assert re.search(r"Généré le \d{2}/\d{2}/\d{4} à \d{2}:\d{2}", text)
    assert "Data Harness" not in text
    assert all("Rapport généré par Data Explorer" in page.extract_text() for page in reader.pages)
    assert "Une conclusion conservée." not in text
    assert "Une conclusion conservée." in reader.pages[1].extract_text()
    fragments = []

    def capture(value, ctm, tm, font, size):
        if value.strip():
            name = str(font.get("/BaseFont", ""))
            family = "ReportMono" if "Mono" in name else "ReportSans-Bold" if "Bold" in name else "ReportSans"
            width = max(pdfmetrics.stringWidth(line, family, size) for line in value.splitlines())
            fragments.append((ctm[0] * tm[4] + ctm[2] * tm[5] + ctm[4],
                              ctm[1] * tm[4] + ctm[3] * tm[5] + ctm[5], width))

    cover.extract_text(visitor_text=capture)
    assert fragments
    assert all(40 <= x and x + width <= float(cover.mediabox.width) - 40
               and 20 <= y <= float(cover.mediabox.height) - 20 for x, y, width in fragments)


def test_report_identity_follows_the_deployment_manifest(monkeypatch):
    from harness.product.pdf import layout

    identity = "Société Éclair & Associés"
    monkeypatch.setattr(layout, "product_manifest", lambda: {"display_name": identity})
    reader = PdfReader(io.BytesIO(layout.build_pdf("Conclusion vérifiée.", "Étude", "Périmètre", "bleu")))
    assert reader.metadata.author == identity
    assert all(f"Rapport généré par {identity}" in page.extract_text() for page in reader.pages)
    assert reader.pages[0].extract_text().count(identity) == 2


def test_markdown_report_preserves_content_and_embeds_native_mermaid():
    markdown = """# Cycle d’achat

## Modèle de fournisseurs

Un **total** _vérifié_ par `supplier_id` et ~~obsolète~~.

> [!WARNING]
> Utiliser la date de facture.

> [!DECISION] Inclure les versions valides. :thumbsup:

3. [x] Jointure vérifiée
    - Clé composite
4. Vérification complémentaire[^preuve].

<details><summary>Clés de rapprochement</summary>
Ce passage reste accessible dans le PDF.
</details>

| Champ | Montant |
|:-----|------:|
| Code \\| texte | 29 € |

```mermaid
flowchart LR
  A[Entrée] --> B[(Fournisseurs)] --> C{{Validés}}
```

[^preuve]: Source [Documentation](https://example.com/Bon%20de%20commande).

[^autre]: Une note autonome.
"""
    content = render_pdf(markdown, title="Règles d’achat", subtitle="Vérification", theme="vert")
    reader = PdfReader(io.BytesIO(content))
    assert reader.metadata.title == "Règles d’achat"
    assert len(reader.pages) == 4
    assert sum(len(page.images) for page in reader.pages) == 1
    text = "\n".join(page.extract_text() for page in reader.pages)
    for expected in ("Cycle d’achat", "supplier_id", "Attention", "Utiliser la date de facture",
                     "Décision", "Inclure les versions valides. ✔", "Une note autonome",
                     "☑ Jointure vérifiée", "Clé composite", "4. Vérification complémentaire[1]",
                     "Clés de rapprochement", "Ce passage reste accessible", "Code | texte", "29 €", "Notes"):
        assert expected in text
    assert "flowchart LR" not in text
    assert "</details>" not in text
    links = [annotation.get_object().get("/A", {}) for page in reader.pages for annotation in page.get("/Annots", [])]
    assert any(link.get("/URI") == "https://example.com/Bon%20de%20commande" for link in links)


def test_long_code_wraps_without_loss_and_tables_repeat_their_header():
    code = "\n".join(f"    SELECT item_{index:03d};" for index in range(155))
    long_line = "x" * 840
    rows = "\n".join(f"| Produit {i:03d} | {i} € |" for i in range(154))
    markdown = f"```sql\n{code}\n{long_line}\n```\n\n| Libellé A | Valeur B |\n|---|---:|\n{rows}\n"
    reader = PdfReader(io.BytesIO(render_pdf(markdown, title="Annexes")))
    pages = [page.extract_text() for page in reader.pages]
    combined = "\n".join(pages)
    assert sum("SELECT item_" in page for page in pages) >= 3
    assert combined.count("SELECT item_") == 155
    assert sum(len(line.strip()) for line in combined.splitlines() if line.strip().startswith("xx")) == len(long_line)
    assert combined.count("Produit ") == 154
    for page in (page for page in pages if "Produit " in page):
        assert "Libellé A" in page and "Valeur B" in page


def test_wide_diagram_uses_one_full_landscape_page_with_no_detail_tiles():
    source = "flowchart LR\n" + "\n".join(
        f"N{i}[Opération {i}] --> N{i + 1}[Opération {i + 1}]" for i in range(17)
    )
    pdf = render_pdf(f"```mermaid\n{source}\n```\n\nConclusion préservée.", title="Flux métier")
    pages = list(PdfReader(io.BytesIO(pdf)).pages)
    text = "\n".join(page.extract_text() for page in pages)
    assert "Conclusion préservée" in text
    diagrams = [page for page in pages if page.images]
    assert len(diagrams) == 1 and len(diagrams[0].images) == 1
    assert diagrams[0].mediabox.width > diagrams[0].mediabox.height
    assert len(pages) == 3
    assert pages[-1].mediabox.width < pages[-1].mediabox.height


def test_consecutive_diagrams_choose_orientation_and_do_not_add_blank_pages():
    source = """# Deux parcours

## Parcours horizontal

```mermaid
flowchart LR
 A[Source] --> B[Préparation] --> C[Restitution]
```

## Parcours vertical

```mermaid
flowchart TD
 A[Source] --> B[Étape un] --> C[Étape deux] --> D[Restitution]
```
"""
    reader = PdfReader(io.BytesIO(render_pdf(source, title="Deux parcours")))
    assert len(reader.pages) == 3
    horizontal, vertical = reader.pages[1:]
    assert horizontal.mediabox.width > horizontal.mediabox.height
    assert vertical.mediabox.width < vertical.mediabox.height
    for page, title in ((horizontal, "Parcours horizontal"), (vertical, "Parcours vertical")):
        assert title in page.extract_text() and len(page.images) == 1
        matrices = []
        def capture(operator, operands, ctm, tm):
            if operator == b"Do":
                matrices.append(tuple(ctm))
        page.extract_text(visitor_operand_before=capture)
        assert len(matrices) == 1
        scale_x, _, _, scale_y, x, y = matrices[0]
        assert 30 <= x and 40 <= y
        assert x + scale_x <= float(page.mediabox.width) - 30 + 0.01
        assert y + scale_y <= float(page.mediabox.height) - 50 + 0.01


@pytest.mark.parametrize("source", [
    "flowchart TD\n A[Bronze] --> B[(Silver)] --> C[Gold]",
    "sequenceDiagram\n Analyste->>Serveur: Demande\n Serveur-->>Analyste: Résultat",
    "erDiagram\n FOURNISSEUR ||--o{ FACTURE : facture",
    "classDiagram\n Donnee <|-- Fournisseur\n Fournisseur : +int id",
    "gantt\n title Agenda\n dateFormat YYYY-MM-DD\n section Lot\n Test : a1, 2026-01-01, 3d",
    "architecture-beta\n service db(database)[Source]\n service api(server)[API]\n db:R -- L:api",
])
def test_mermaid_families_have_visible_nonempty_output(source):
    panels, count = render_panels(source, 480, 660, MAX_TOTAL_PIXELS)
    assert 0 < count < MAX_TOTAL_PIXELS
    with Image.open(io.BytesIO(panels[0].png)) as graphic:
        assert graphic.width > 100 and graphic.height > 100
        assert graphic.convert("L").getextrema()[0] < 70
        assert graphic.convert("L").getextrema()[1] == 255


def test_pdf_has_no_active_html_or_unapproved_links(tmp_path):
    secret = tmp_path / "server-private.txt"
    secret.write_text("NEVER EMBED LOCAL FILE CONTENT")
    markdown = f"""# Document

<img src="{secret.as_uri()}">

[Code](javascript:alert(1))
[Private]({secret.as_uri()})
[Launch](ftp://example.com/test)
![Image](https://example.com/asset.png)

```mermaid
flowchart LR
 A[Conserver le libellé] --> B[Arrivée]
 click A "https://example.com"
```
"""
    pdf = render_pdf(markdown, title="Document")
    reader = PdfReader(io.BytesIO(pdf))
    assert not any("/Annots" in page for page in reader.pages)
    assert all("NEVER EMBED" not in page.extract_text() for page in reader.pages)
    assert "/OpenAction" not in reader.root_object
    assert sum(len(page.images) for page in reader.pages) == 1


def test_svg_sanitization_only_admits_printable_local_geometry():
    sanitized = _static_svg(f'''<svg xmlns="{SVG_NS}" xmlns:xlink="http://www.w3.org/1999/xlink"
          style="--_fg:var(--pele-fg,#151515)">
        <path d="M 0 0 L 20 20" fill="var(--_fg)" onclick="attack()"
            xlink:href="file:///local.svg" style="stroke:url(https://example.com/tracker);opacity:0.9" />
        </svg>''')
    assert sanitized[0].attrib == {"d": "M 0 0 L 20 20", "fill": "#151515", "opacity": "0.9"}
    for tag in ('script', 'foreignObject', 'image'):
        with pytest.raises(PdfRenderError, match="construction"):
            _static_svg(f'<svg xmlns="{SVG_NS}"><{tag}/></svg>')


@pytest.mark.parametrize(("markdown", "code"), [
    ("```mermaid\nflowchart LR\nA[\n```", "diagram_invalid"),
    ("```mermaid\nunsupported family\n```", "diagram_unsupported"),
    ("```mermaid\nflowchart LR\nA@{ img: \"file:///private.png\", label: \"Image\" }\n```", "diagram_unsupported"),
    ("é" * (MAX_MARKDOWN_BYTES // 2 + 1), "document_too_large"),
])
def test_renderer_returns_typed_failures_instead_of_partial_reports(markdown, code):
    with pytest.raises(PdfRenderError) as caught:
        render_pdf(markdown, title="Document")
    assert caught.value.code == code


def test_packaged_assets_are_the_admitted_font_and_console_renderer_versions():
    manifest = json.loads((ASSETS / "manifest.json").read_text())
    for name, digest in manifest["sha256"].items():
        assert hashlib.sha256((ASSETS / name).read_bytes()).hexdigest() == digest
    engine = gzip.decompress((ASSETS / "pele.global.js.gz").read_bytes())
    assert hashlib.sha256(engine).hexdigest() == manifest["pele"]["uncompressed_sha256"]
    console = Path(__file__).resolve().parents[2] / "apps" / "console"
    lock = json.loads((console / "package-lock.json").read_text())
    assert manifest["pele"]["version"] == lock["packages"]["node_modules/pele"]["version"]
    npm_asset = console / "node_modules" / "pele" / "dist" / "pele.global.js"
    if npm_asset.is_file():
        assert engine == npm_asset.read_bytes()
