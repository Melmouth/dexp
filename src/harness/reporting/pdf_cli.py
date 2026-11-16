"""Operator Markdown-to-PDF command using the product's common report renderer."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from harness.files.paths import atomic_write
from harness.product.pdf import MAX_MARKDOWN_BYTES, PdfRenderError, render_pdf, validate_source
from harness.reporting.style import THEMES


def generate_pdf(
    md_content: str,
    output_path: str,
    title: str = "Rapport",
    subtitle: str = "",
    color: str = "bleu",
    font_dir: str | None = None,
) -> str:
    """Publish one complete report; font paths are an explicit operator-only option."""
    target = Path(output_path).resolve()
    if font_dir is None:
        payload = render_pdf(md_content, title=title, subtitle=subtitle, theme=color)
    else:
        # Validate text with the public renderer's closed limits. The alternate
        # font is never admitted by an MCP/model argument or network endpoint.
        validate_source(md_content, title=title, subtitle=subtitle, theme=color)
        from harness.product.pdf.layout import build_pdf

        path = Path(font_dir).resolve()
        payload = build_pdf(md_content, title, subtitle, color, font_dir=path if path.is_dir() else None)
    atomic_write(target, lambda temporary: temporary.write_bytes(payload))
    return str(target)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Convertisseur Markdown GFM et Mermaid vers PDF — Data Explorer"
    )
    parser.add_argument("--input", required=True, help="Fichier Markdown source")
    parser.add_argument("--title", required=True, help="Titre de couverture")
    parser.add_argument("--subtitle", default="", help="Sous-titre optionnel")
    parser.add_argument("--color", default="bleu", choices=list(THEMES), help="Thème de couleur")
    parser.add_argument("--output", required=True, help="Fichier PDF de sortie")
    parser.add_argument("--font-dir", default=None, help="Répertoire opérateur des polices JetBrains Mono")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        with Path(args.input).open("rb") as stream:
            raw = stream.read(MAX_MARKDOWN_BYTES + 1)
        if len(raw) > MAX_MARKDOWN_BYTES:
            raise PdfRenderError("document_too_large")
        target = generate_pdf(
            raw.decode("utf-8-sig"),
            args.output,
            title=args.title,
            subtitle=args.subtitle,
            color=args.color,
            font_dir=args.font_dir,
        )
    except (OSError, UnicodeError, PdfRenderError, ValueError) as error:
        print(f"[!] {error}", file=sys.stderr)
        return 1
    print(f"[OK] PDF généré : {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
