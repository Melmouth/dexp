"""Stable errors for file operations."""

from __future__ import annotations


class CliError(Exception):
    """Erreur métier du CLI — portée jusqu'à l'enveloppe JSON de sortie."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message
