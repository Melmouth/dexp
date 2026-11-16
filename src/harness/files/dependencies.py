"""Optional workbook dependency, loaded only for Excel operations."""

from __future__ import annotations

from .errors import CliError


def _import_openpyxl():
    try:
        import openpyxl

        return openpyxl
    except ImportError as exc:
        raise CliError(
            "DEPENDENCY_MISSING", 'openpyxl n\'est pas installé — pip install --proxy "" openpyxl'
        ) from exc
