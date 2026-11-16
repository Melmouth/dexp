"""Render a private Markdown revision without accessing conversation state."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from harness.reporting.style import THEMES


MAX_MARKDOWN_BYTES = 1_048_576
MAX_PDF_BYTES = 16_777_216
MAX_TITLE_CHARS = 255
MAX_SUBTITLE_CHARS = 240
ASSETS = Path(__file__).resolve().with_name("assets")
_INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")
_ERROR_MESSAGES = {
    "source_invalid": "Le document Markdown, son titre ou son thème est invalide.",
    "document_too_large": "Le document dépasse les limites de taille ou de pagination du PDF.",
    "diagram_invalid": "La syntaxe d’un diagramme Mermaid est invalide.",
    "diagram_unsupported": "Un diagramme utilise une construction Mermaid non prise en charge dans le PDF.",
    "diagram_too_large": "Un diagramme dépasse la taille imprimable. Divisez-le en plusieurs schémas.",
    "render_unavailable": "Le moteur de rendu PDF est indisponible.",
    "render_timeout": "Le rendu PDF a dépassé le temps alloué.",
    "render_failed": "Le document n’a pas pu être mis en page.",
}


class PdfRenderError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(_ERROR_MESSAGES[code])


def validate_source(markdown: str, *, title: str, subtitle: str = "", theme: str = "bleu") -> None:
    """Shared closed source contract for product rendering and operator commands."""
    if (not isinstance(markdown, str) or not isinstance(title, str) or not isinstance(subtitle, str)
            or not isinstance(theme, str) or theme not in THEMES
            or not title.strip() or len(title) > MAX_TITLE_CHARS or len(subtitle) > MAX_SUBTITLE_CHARS
            or any(_INVALID_TEXT.search(value) for value in (markdown, title, subtitle))):
        raise PdfRenderError("source_invalid")
    if len(markdown.encode("utf-8")) > MAX_MARKDOWN_BYTES:
        raise PdfRenderError("document_too_large")


def render_pdf(markdown: str, *, title: str, subtitle: str = "", theme: str = "bleu") -> bytes:
    """Return a complete PDF or a typed failure. No caller-supplied paths are accepted."""
    validate_source(markdown, title=title, subtitle=subtitle, theme=theme)
    payload = json.dumps(dict(markdown=markdown, title=title, subtitle=subtitle, theme=theme),
                         ensure_ascii=False).encode("utf-8")
    # The isolated child uses installed code, static assets and stdin. Do not
    # pass the backend's credentials or deployment settings to the renderer.
    environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    try:
        completed = subprocess.run([sys.executable, "-I", "-m", __name__], input=payload,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   env=environment, timeout=40, check=False)
    except subprocess.TimeoutExpired:
        raise PdfRenderError("render_timeout") from None
    except OSError:
        raise PdfRenderError("render_unavailable") from None
    if completed.returncode == 2:
        code = completed.stdout.decode("ascii", errors="replace").strip()
        if code in _ERROR_MESSAGES:
            raise PdfRenderError(code)
    if completed.returncode or not completed.stdout.startswith(b"%PDF-"):
        raise PdfRenderError("render_failed")
    if len(completed.stdout) > MAX_PDF_BYTES:
        raise PdfRenderError("document_too_large")
    return completed.stdout
