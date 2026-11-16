"""Server-owned display titles. Naming never invokes a model or a business tool."""
from __future__ import annotations

import re
import unicodedata

from .store import ProductError


_SENSITIVE = re.compile(
    r'(?i)(?:\b(?:sk|pk|token|password|passwd|secret|api[_ -]?key|authorization)'
    r'\s*[-_:= ]\s*[^\s,;]+|\bBearer\s+[^\s]+|[a-z][a-z0-9+.-]*://[^\s/@]+:[^\s/@]+@[^\s]+)')


def clean_title(value: str, *, automatic: bool = False) -> str:
    if not isinstance(value, str) or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ProductError('invalid_title', 'Le nom de conversation est invalide.')
    value = unicodedata.normalize('NFC', value)
    value = _SENSITIVE.sub('information confidentielle', value)
    value = re.sub(r'<[^>]*>', '', value)
    value = ' '.join(''.join(c if not unicodedata.category(c).startswith('C') else ' ' for c in value).split())
    maximum = 80 if automatic else 256
    if automatic and len(value) > maximum:
        value = value[:maximum - 1].rsplit(' ', 1)[0].rstrip() + '…'
    if not value or len(value) > maximum:
        raise ProductError('invalid_title', 'Utilisez un nom de conversation de 1 à 256 caractères.')
    return value


def automatic_title(text: str) -> str:
    try:
        return clean_title(text, automatic=True)
    except ProductError:
        return 'Conversation'
