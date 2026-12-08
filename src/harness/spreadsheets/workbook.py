"""Bounded declarative workbook transformations; never edit a source in place.

The engine writes one complete staging result. Excel evaluates native formulas
when opened; this module neither executes them nor invents their cached values.
"""

from __future__ import annotations

from bisect import bisect_right
from copy import copy, deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import warnings
import zipfile
from xml.etree import ElementTree


class WorkbookError(ValueError):
    def __init__(self, code, message, *, operation_index=None, operation_range=None, sheet_name=None):
        self.code, self.message = code, message
        self.operation_index = operation_index
        self.operation_range, self.sheet_name = operation_range, sheet_name
        super().__init__(message)


DEFAULT_LIMITS = dict(
    max_sheets=100,
    max_groups=100,
    max_rows=200_000,
    max_columns=16_384,
    max_cells=500_000,
    max_formulas=100_000,
    max_operations=1_000,
    max_bytes=30 * 1024 * 1024,
    max_uncompressed_bytes=128 * 1024 * 1024,
)
WORKBOOK_OPERATIONS = frozenset(
    {
        "partition_sheets",
        "create_sheet",
        "rename_sheet",
        "copy_sheet",
        "delete_sheet",
        "reorder_sheet",
        "consolidate_sheets",
    }
)
SHEET_OPERATIONS = frozenset(
    {
        "format_cells",
        "set_column_width",
        "freeze_panes",
        "autofilter",
        "write_formula",
        "merge_cells",
        "unmerge_cells",
        "add_table",
        "remove_table",
    }
)
_BAD_TITLE = re.compile(r"[\\/*?:\[\]\x00-\x1f\x7f]")
_CELL = re.compile(r"(\$?)([A-Za-z]{1,3})(\$?)([1-9][0-9]*)\Z")
_RANGE = re.compile(
    r"(?:(?:'((?:[^']|'')+)'|([^'!]+))!)?(\$?[A-Za-z]{1,3}\$?[1-9][0-9]*)(?::(\$?[A-Za-z]{1,3}\$?[1-9][0-9]*))?\Z"
)
_COLOR = re.compile(r"(?:[a-fA-F0-9]{6}|[a-fA-F0-9]{8})\Z")
_FUNCTIONS = frozenset(
    (
        "SUM AVERAGE MIN MAX COUNT COUNTA COUNTBLANK IF IFS IFERROR IFNA AND OR NOT TRUE FALSE "
        "ROUND ROUNDUP ROUNDDOWN ABS INT MOD SIGN POWER SQRT SUMIF SUMIFS COUNTIF COUNTIFS AVERAGEIF AVERAGEIFS "
        "SUMPRODUCT SUBTOTAL AGGREGATE PRODUCT MEDIAN LARGE SMALL RANK RANK.EQ RANK.AVG "
        "INDEX MATCH XMATCH VLOOKUP HLOOKUP XLOOKUP LOOKUP CHOOSE OFFSET ROW ROWS COLUMN COLUMNS "
        "DATE DATEVALUE YEAR MONTH DAY EDATE EOMONTH WEEKDAY WEEKNUM ISOWEEKNUM DAYS DAYS360 "
        "NETWORKDAYS NETWORKDAYS.INTL WORKDAY WORKDAY.INTL TODAY NOW TIME HOUR MINUTE SECOND "
        "TEXT VALUE NUMBERVALUE CONCAT CONCATENATE TEXTJOIN TRIM CLEAN UPPER LOWER PROPER LEFT RIGHT MID LEN "
        "SUBSTITUTE REPLACE FIND SEARCH EXACT ISBLANK ISNUMBER ISTEXT ISLOGICAL ISERROR ISERR ISNA "
        "FILTER SORT SORTBY UNIQUE SEQUENCE TRANSPOSE LET SWITCH N T"
    ).split()
)
_ADAPTER_OPS = frozenset(
    {"apply_style", "add_chart", "add_conditional_format", "add_data_validation", "set_cell_comment"}
)
_SELECTION_KEYS = frozenset({"sheet", "source_range", "header_row", "table_name"})


def _fail(code, message):
    raise WorkbookError(code, message)


def _limits(value):
    result = DEFAULT_LIMITS.copy()
    if value:
        for key, number in value.items():
            if key not in result:
                continue  # Other engines can share the same trusted limit descriptor.
            if type(number) is not int or number < 1 or number > result[key]:
                _fail(
                    "invalid_limits",
                    "Les limites doivent être positives et ne peuvent relever les plafonds du moteur.",
                )
            result[key] = number
    return result


def _title(name, *, existing=(), allow=None):
    if (
        not isinstance(name, str)
        or not name
        or name != name.strip()
        or len(name) > 31
        or _BAD_TITLE.search(name)
        or name.startswith("'")
        or name.endswith("'")
    ):
        _fail("invalid_sheet_name", "Un onglet doit avoir un nom valide de 1 à 31 caractères.")
    if any(value.casefold() == name.casefold() and value != allow for value in existing):
        _fail("sheet_name_conflict", "Ce nom d’onglet existe déjà dans le classeur.")
    return name


def _allocated(label, existing):
    base = _BAD_TITLE.sub("_", str(label)).strip().strip("'") or "Sans valeur"
    base = base[:31]
    used = {name.casefold() for name in existing}
    candidate, sequence = base, 2
    while candidate.casefold() in used:
        suffix = "~" + str(sequence)
        candidate = base[: 31 - len(suffix)] + suffix
        sequence += 1
    return candidate


def _json(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        _fail("non_finite_value", "Une valeur numérique n’est pas finie.")
    return value


def _typed(value):
    return type(value).__name__, str(_json(value))


def _decimal_sum(values):
    values = [Decimal(str(value)) for value in values if value is not None]
    if not all(value.is_finite() for value in values):
        _fail("non_finite_value", "Un total contient un nombre non fini.")
    if not values:
        return Decimal(0)
    precision = (
        max(value.adjusted() for value in values)
        - min(value.as_tuple().exponent for value in values)
        + len(str(len(values)))
        + 2
    )
    if precision > 4096:
        _fail("numeric_complexity_limit", "La précision du total dépasse la limite numérique admise.")
    with localcontext() as context:
        context.prec = max(28, precision)
        return sum(values, Decimal(0))


def _formula(value, *, strict=True):
    if not isinstance(value, str) or not value.startswith("=") or not 1 < len(value) <= 8192:
        _fail("invalid_formula", "Fournissez une formule Excel native bornée commençant par =.")
    if (
        re.search(r"[\x00-\x1f\x7f|\\]", value)
        or re.search(r"\[[^\]]+\][^!]*!", value)
        or re.search(r"(?i)(?:https?|ftp|file):", value)
    ):
        _fail("unsafe_formula", "Les formules externes, les URL et les expressions DDE sont interdites.")
    from openpyxl.formula import Tokenizer

    try:
        tokens = Tokenizer(value).items
    except Exception:
        _fail("invalid_formula", "La formule Excel n’est pas reconnue.")
    for token in tokens:
        if token.type == "FUNC" and token.subtype == "OPEN":
            name = token.value[:-1].upper().removeprefix("_XLFN.").removeprefix("_XLWS.")
            if (
                name
                in {
                    "WEBSERVICE",
                    "RTD",
                    "HYPERLINK",
                    "CALL",
                    "EXEC",
                    "REGISTER",
                    "REGISTER.ID",
                    "RUN",
                    "SQL.REQUEST",
                }
                or strict
                and name not in _FUNCTIONS
            ):
                _fail(
                    "unsafe_formula",
                    "Cette fonction Excel ne fait pas partie du vocabulaire interne autorisé.",
                )
    return tokens


def _sheet_reference(value, old, new):
    old_quoted = "'" + old.replace("'", "''") + "'"
    new_quoted = "'" + new.replace("'", "''") + "'"
    pattern = r"(?<![A-Za-z0-9_'])" + "(?:" + re.escape(old_quoted) + "|" + re.escape(old) + ")!"
    return re.sub(pattern, lambda _: new_quoted + "!", value, flags=re.IGNORECASE)


def _references(value, name):
    if not isinstance(value, str):
        return False
    return _sheet_reference(value, name, "__changed_sheet__") != value


def _rename_formula(value, old, new):
    tokens = _formula(value, strict=False)
    return "=" + "".join(
        _sheet_reference(t.value, old, new) if t.type == "OPERAND" and t.subtype == "RANGE" else t.value
        for t in tokens
    )


def _retarget_object(obj, old, new, *, tables=None, visited=None):
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return
    visited = visited if visited is not None else set()
    if id(obj) in visited:
        return
    visited.add(id(obj))
    if len(visited) > 50_000:
        _fail("workbook_complexity_limit", "Un objet graphique dépasse la complexité admise.")
    if isinstance(obj, (list, tuple, dict)):
        for child in obj.values() if isinstance(obj, dict) else obj:
            _retarget_object(child, old, new, tables=tables, visited=visited)
        return
    attributes = set(getattr(obj, "__elements__", ())) | {
        key for key in getattr(obj, "__dict__", {}) if not key.startswith("_")
    }
    for attr in attributes | {"f", "attr_text", "formula1", "formula2", "formula", "_cf_rules"}:
        try:
            value = getattr(obj, attr)
        except (AttributeError, TypeError):
            continue
        if isinstance(value, str) and attr in {"f", "attr_text", "formula1", "formula2"}:
            changed = (
                _rename_formula(value, old, new)
                if value.startswith("=")
                else _sheet_reference(value, old, new)
            )
            for previous, current in (tables or {}).items():
                changed = re.sub(r"(?<![\w.])" + re.escape(previous) + r"(?=\[)", current, changed)
            setattr(obj, attr, changed)
        elif attr == "formula" and isinstance(value, list):
            setattr(obj, attr, [_sheet_reference(item, old, new) for item in value])
        elif not isinstance(value, str):
            _retarget_object(value, old, new, tables=tables, visited=visited)


@dataclass
class _ReferenceMap:
    values: dict

    def __post_init__(self):
        self.starts, self.ends, self.offsets = [], [], []
        for old, new in sorted(self.values.items()):
            delta = new - old
            if self.ends and self.ends[-1] + 1 == old and self.offsets[-1] == delta:
                self.ends[-1] = old
            else:
                self.starts.append(old)
                self.ends.append(old)
                self.offsets.append(delta)

    def span(self, start, end):
        position = bisect_right(self.starts, start) - 1
        if position >= 0 and self.ends[position] >= end:
            return start + self.offsets[position], end + self.offsets[position]
        return None


def _remap_formula(
    value, source, destination, rows, columns, *, retain_source=False, warn=None, region=None, external=False
):
    from openpyxl.utils import column_index_from_string, get_column_letter

    row_map, column_map = _ReferenceMap(rows), _ReferenceMap(columns)
    result = []
    for token in _formula(value, strict=False):
        reference = (
            _RANGE.fullmatch(token.value) if token.type == "OPERAND" and token.subtype == "RANGE" else None
        )
        if not reference:
            if token.type == "OPERAND" and token.subtype == "RANGE" and any(c in token.value for c in ":!"):
                _fail(
                    "formula_dependency_conflict",
                    "Cette référence complexe ne peut pas être réadressée sans ambiguïté.",
                )
            result.append(token.value)
            continue
        quoted, plain, first, last = reference.groups()
        referenced_sheet = quoted.replace("''", "'") if quoted is not None else plain
        if (
            external
            and referenced_sheet is None
            or referenced_sheet is not None
            and referenced_sheet.casefold() != source.casefold()
        ):
            result.append(token.value)
            continue
        first_cell, last_cell = _CELL.fullmatch(first), _CELL.fullmatch(last or first)
        c1, r1 = column_index_from_string(first_cell[2]), int(first_cell[4])
        c2, r2 = column_index_from_string(last_cell[2]), int(last_cell[4])
        if region is not None:
            left, top, right, bottom = region
            if max(c1, c2) < left or min(c1, c2) > right or max(r1, r2) < top or min(r1, r2) > bottom:
                result.append(token.value)
                continue
            if min(c1, c2) < left or max(c1, c2) > right or min(r1, r2) < top or max(r1, r2) > bottom:
                _fail(
                    "formula_dependency_conflict",
                    "Une formule traverse la limite de la zone transformée ; sa portée doit être explicitée.",
                )
        mapped_rows, mapped_columns = (
            row_map.span(min(r1, r2), max(r1, r2)),
            column_map.span(min(c1, c2), max(c1, c2)),
        )
        if mapped_rows is None or mapped_columns is None:
            if retain_source and destination != source:
                result.append("'" + source.replace("'", "''") + "'!" + first + (":" + last if last else ""))
                if warn is not None:
                    warn.add("Des formules conservent des références explicites à la feuille source retenue.")
                continue
            _fail(
                "formula_dependency_conflict",
                "Une formule dépend de cellules supprimées ou déplacées de façon non contiguë.",
            )

        def address(cell, column, row):
            return cell[1] + get_column_letter(column) + cell[3] + str(row)

        start = address(first_cell, columns[c1], rows[r1])
        end = address(last_cell, columns[c2], rows[r2])
        prefix = "'" + destination.replace("'", "''") + "'!" if referenced_sheet is not None else ""
        result.append(prefix + start + (":" + end if last else ""))
    return "=" + "".join(result)


def _copy_cell(source, target, *, value=None, given=False, formula=None):
    value = value if given else source.value
    source_value, source_type = source.value, source.data_type
    source_style = copy(source._style) if source.has_style else None
    _literal(target, value)
    value_format = target.number_format
    is_formula = source_type == "f" if formula is None else formula
    if isinstance(value, str):
        target.data_type = (
            "f" if is_formula else ("e" if source_type == "e" and value == source_value else "s")
        )
    if source_style is not None:
        target._style = source_style
        # A cast from text/numeric data to a calendar value needs its date
        # format too: restoring an old General/text style writes an Excel
        # serial that a fresh reader can no longer identify as a date.
        if given and isinstance(value, (date, datetime)):
            from openpyxl.styles.numbers import is_date_format

            if not is_date_format(target.number_format):
                target.number_format = value_format
    if source is target:
        # A topology-preserving edit already owns these exact decorations.
        # Recopying their proxies hundreds of thousands of times adds no state.
        return
    if source.hyperlink:
        target._hyperlink = copy(source.hyperlink)
        target._hyperlink.ref = target.coordinate
    if source.comment:
        target.comment = copy(source.comment)
    if source.protection:
        target.protection = copy(source.protection)


def _validate_literal(value, *, excel=True):
    if excel and isinstance(value, datetime) and value.tzinfo is not None:
        _fail(
            "timezone_not_supported",
            "Excel ne conserve pas le fuseau horaire ; convertissez explicitement la date en texte.",
        )
    if isinstance(value, str) and re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value):
        _fail("invalid_cell_value", "Une cellule contient des caractères de contrôle interdits.")
    if isinstance(value, str) and len(value) > 32767:
        _fail("cell_text_limit", "Une cellule dépasse la limite de texte Excel.")
    if isinstance(value, float) and not math.isfinite(value):
        _fail("non_finite_value", "Une cellule contient un nombre non fini.")
    # Preserve existing binary floats whenever the XLSX writer can round-trip
    # them exactly. Its 16-digit encoding differs from the Decimal/int policy.
    if excel and type(value) is float and float(format(value, ".16g")) != value:
        _fail(
            "excel_precision_limit",
            "Ce nombre dépasse la précision Excel ; convertissez les colonnes en decimal avec semantics=typed-v1, "
            "ou arrondissez ou convertissez explicitement en texte.",
        )
    if isinstance(value, Decimal):
        if not value.is_finite():
            _fail("non_finite_value", "Une cellule contient un nombre non fini.")
        # Excel promises only fifteen significant decimal digits. Keep a text
        # identifier as text rather than quietly changing its last digits.
        digits = value.as_tuple().digits
        significant = len(digits)
        while significant > 1 and digits[significant - 1] == 0:
            significant -= 1
        if excel and (significant > 15 or value and not -307 <= value.adjusted() <= 307):
            _fail(
                "excel_precision_limit",
                "Ce nombre dépasse la précision Excel ; convertissez-le explicitement en texte.",
            )
    if excel and type(value) is int and len(str(abs(value)).rstrip("0")) > 15:
        _fail(
            "excel_precision_limit",
            "Ce nombre entier dépasse la précision Excel ; conservez-le explicitement en texte.",
        )
def _literal(cell, value):
    _validate_literal(value, excel=getattr(cell.parent.parent, "_excel_output", True))
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"


def _archive(path, limits):
    if path.stat().st_size > limits["max_bytes"] or not zipfile.is_zipfile(path):
        _fail(
            "workbook_type_or_size", "Le fichier doit être un véritable classeur XLSX dans la taille admise."
        )
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if (
                len(entries) > 10_000
                or len({item.filename for item in entries}) != len(entries)
                or sum(item.file_size for item in entries) > limits["max_uncompressed_bytes"]
                or any(item.flag_bits & 1 for item in entries)
            ):
                _fail(
                    "workbook_archive_limit",
                    "Le contenu décompressé du classeur dépasse les limites admises.",
                )
            names = {item.filename for item in entries}
            if not {"[Content_Types].xml", "xl/workbook.xml"} <= names:
                _fail("workbook_type_mismatch", "Le fichier ZIP ne contient pas un classeur XLSX.")
            forbidden = (
                "vbaproject",
                "xl/externallinks/",
                "xl/activex/",
                "xl/embeddings/",
                "xl/macrosheets/",
                "xl/querytables/",
                "xl/connections.xml",
                "xl/slicers/",
            )
            if any(any(word in name.lower() for word in forbidden) for name in names):
                _fail(
                    "workbook_active_content",
                    "Les macros, connexions externes et objets actifs ne sont pas admis.",
                )
            supported = re.compile(
                r"(?:\[Content_Types\]\.xml|_rels/\.rels|docProps/(?:app|core|custom)\.xml|"
                r"xl/(?:workbook|styles|sharedStrings)\.xml|xl/_rels/workbook\.xml\.rels|xl/theme/theme\d+\.xml|"
                r"xl/worksheets/sheet\d+\.xml|xl/worksheets/_rels/sheet\d+\.xml\.rels|xl/charts/chart\d+\.xml|"
                r"xl/drawings/(?:drawing\d+\.xml|commentsDrawing\d+\.vml)|xl/drawings/_rels/drawing\d+\.xml\.rels|"
                r"xl/tables/table\d+\.xml|xl/comments/(?:comment|comments)\d+\.xml|xl/comments\d+\.xml|"
                r"xl/media/image\d+\.(?:png|jpeg|jpg|gif|bmp|tif|tiff))\Z",
                re.I,
            )
            if any(not name.endswith("/") and not supported.fullmatch(name) for name in names):
                _fail(
                    "unsupported_workbook_part",
                    "Le classeur contient une partie OOXML que le moteur ne peut garantir de conserver.",
                )
            cells = formulas = sheets = 0
            for item in entries:
                if item.filename.endswith(".xml"):
                    with archive.open(item) as stream:
                        tail = b""
                        while block := stream.read(65536):
                            raw = (tail + block).upper()
                            if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
                                _fail(
                                    "workbook_active_content",
                                    "Les déclarations XML externes sont interdites.",
                                )
                            if re.search(rb"<(?:[A-Z0-9_]+:)?EXTLST(?:\s|>)", raw):
                                _fail(
                                    "unsupported_workbook_part",
                                    "Une extension OOXML ne peut pas être conservée de façon fiable.",
                                )
                            tail = raw[-128:]
                if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", item.filename):
                    sheets += 1
                    with archive.open(item) as stream:
                        for _, element in ElementTree.iterparse(stream, events=("end",)):
                            tag = element.tag.rsplit("}", 1)[-1]
                            if tag == "c":
                                cells += 1
                                coordinate = _CELL.fullmatch(element.attrib.get("r", ""))
                                if coordinate:
                                    from openpyxl.utils import column_index_from_string

                                    if (
                                        int(coordinate[4]) > limits["max_rows"] + 1
                                        or column_index_from_string(coordinate[2]) > limits["max_columns"]
                                    ):
                                        _fail(
                                            "workbook_dimension_limit",
                                            "Le classeur dépasse les dimensions admises.",
                                        )
                            elif tag == "f":
                                formulas += 1
                            element.clear()
                            if cells > limits["max_cells"] or formulas > limits["max_formulas"]:
                                _fail(
                                    "workbook_cell_limit",
                                    "Le classeur dépasse le nombre de cellules ou de formules admis.",
                                )
            if sheets > limits["max_sheets"]:
                _fail("workbook_sheet_limit", "Le classeur contient trop d’onglets.")
    except WorkbookError:
        raise
    except (zipfile.BadZipFile, ElementTree.ParseError, OSError):
        _fail("workbook_invalid", "Le classeur ne peut pas être lu de façon sûre.")


def _csv_read(path, limits, delimiter, encoding):
    if path is None:
        return [], []
    if path.stat().st_size > limits["max_bytes"]:
        _fail("workbook_size_limit", "Le fichier CSV dépasse la taille admise.")
    try:
        text = path.read_text(encoding=encoding)
        selected = delimiter
        if selected is None:
            try:
                selected = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
            except csv.Error:
                selected = "\t" if path.suffix.lower() == ".tsv" else ","
        if not isinstance(selected, str) or len(selected) != 1:
            _fail("invalid_csv_delimiter", "Le séparateur CSV doit être un caractère.")
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=selected)
        values, cells = [], 0
        for row in reader:
            cells += len(row)
            if (
                cells > limits["max_cells"]
                or len(values) > limits["max_rows"]
                or len(row) > limits["max_columns"]
            ):
                _fail("workbook_cell_limit", "Le CSV dépasse les dimensions admises.")
            values.append(row)
        if not values:
            return [], []
        headers, rows = values[0], values[1:]
        if any(len(row) != len(headers) for row in rows):
            _fail("ragged_table", "Les lignes CSV ne possèdent pas toutes les colonnes de l’en-tête.")
        return headers, rows
    except (UnicodeError, csv.Error, LookupError):
        _fail("invalid_csv", "Le CSV ne peut pas être lu avec cet encodage ou ce séparateur.")


def _check_workbook(book, limits):
    if len(book.worksheets) > limits["max_sheets"]:
        _fail("workbook_sheet_limit", "Le classeur contient trop d’onglets.")
    cells = formulas = 0
    if not any(sheet.sheet_state == "visible" for sheet in book.worksheets):
        _fail("workbook_visibility", "Un classeur doit conserver au moins un onglet visible.")
    for sheet in book.worksheets:
        _title(sheet.title)
        if sheet.max_row > limits["max_rows"] + 1 or sheet.max_column > limits["max_columns"]:
            _fail("workbook_dimension_limit", "Une feuille dépasse les dimensions admises.")
        cells += len(sheet._cells)
        for cell in sheet._cells.values():
            if cell.data_type == "f":
                _formula(cell.value, strict=False)
                formulas += 1
            elif isinstance(cell.value, float) and not math.isfinite(cell.value):
                _fail("non_finite_value", "Une cellule contient un nombre non fini.")
        if cells > limits["max_cells"] or formulas > limits["max_formulas"]:
            _fail("workbook_cell_limit", "Le classeur dépasse le nombre de cellules ou de formules admis.")
    for names in (book.defined_names, *(sheet.defined_names for sheet in book)):
        for value in names.values():
            if value.attr_text:
                _formula(
                    value.attr_text if value.attr_text.startswith("=") else "=" + value.attr_text,
                    strict=False,
                )
    return formulas


def _selection(ws, operation, limits=None):
    from openpyxl.utils import range_boundaries

    limits = _limits(limits)
    named, area, header = (
        operation.get("table_name"),
        operation.get("source_range"),
        operation.get("header_row"),
    )
    if (
        not named
        and not area
        and header is None
        and not any(cell.value is not None for cell in ws._cells.values())
    ):
        return [], [], (1, 1, 0, 1), 0
    if named and area:
        _fail("invalid_table_selection", "Choisissez une table nommée ou une plage explicite.")
    excluded_totals = 0
    if named:
        if named not in ws.tables:
            _fail("table_not_found", "La table Excel demandée est introuvable dans cet onglet.")
        table = ws.tables[named]
        area = table.ref
        excluded_totals = int(table.totalsRowCount or bool(table.totalsRowShown))
    try:
        if area:
            x1, y1, x2, y2 = range_boundaries(area)
            if None in (x1, y1, x2, y2):
                raise ValueError()
            if header is not None and header != y1:
                raise ValueError()
        else:
            if header is not None and (type(header) is not int or header < 1):
                raise ValueError()
            x1, y1, x2, y2 = 1, header or 1, ws.max_column, ws.max_row
        y2 -= excluded_totals
        if x1 < 1 or y1 < 1 or x2 < x1 or y2 < y1:
            raise ValueError()
    except (TypeError, ValueError):
        _fail("invalid_table_selection", "La plage doit délimiter une table avec sa ligne d’en-têtes.")
    if (
        x2 > limits["max_columns"]
        or y2 + excluded_totals > limits["max_rows"] + 1
        or (x2 - x1 + 1) * (y2 - y1 + 1 + excluded_totals) > limits["max_cells"]
    ):
        _fail(
            "workbook_dimension_limit",
            "La zone sélectionnée dépasse les dimensions ou le nombre de cellules admis.",
        )
    headers = [ws.cell(y1, column).value for column in range(x1, x2 + 1)]
    if any(not isinstance(name, str) or not name for name in headers) or len(set(headers)) != len(headers):
        _fail(
            "invalid_headers",
            "Les en-têtes doivent être des textes non vides et uniques ; précisez la plage réelle.",
        )
    return (
        headers,
        [list(row) for row in ws.iter_rows(min_row=y1 + 1, max_row=y2, min_col=x1, max_col=x2)],
        (x1, y1, x2, y2),
        excluded_totals,
    )


def _column_indices(headers, names):
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(name, str) or name not in headers for name in names)
    ):
        available = json.dumps(headers[:20], ensure_ascii=False)[:1024]
        _fail("unknown_column", "Utilisez les noms exacts des en-têtes, pas les lettres Excel. "
              "En-têtes disponibles (aperçu borné) : " + available)
    if len(set(names)) != len(names):
        _fail("duplicate_column", "Une colonne ne peut pas être répétée dans cette opération.")
    return [headers.index(name) for name in names]


def _unique_table(book, name):
    used = {key.casefold() for sheet in book for key in sheet.tables}
    candidate, sequence = name, 2
    while candidate.casefold() in used:
        suffix = "_" + str(sequence)
        candidate = name[: 255 - len(suffix)] + suffix
        sequence += 1
    return candidate


def _copy_sheet(book, source, name, index=None, *, values_only=False, limits=None):
    _title(name, existing=book.sheetnames)
    bounds = _limits(limits)
    if index is not None:
        _index(index, len(book.worksheets))
    if len(book.worksheets) >= bounds["max_sheets"]:
        _fail("workbook_sheet_limit", "La copie dépasserait le nombre d’onglets admis.")
    extra_cells = (sum(cell.value is not None for cell in source._cells.values())
                   if values_only else len(source._cells))
    if sum(len(ws._cells) for ws in book) + extra_cells > bounds["max_cells"]:
        _fail("workbook_cell_limit",
              "La copie complète dépasserait le nombre total de cellules admis avant les opérations suivantes ; "
              "préparez une synthèse agrégée et ajoutez-la dans un nouvel onglet sans dupliquer le détail.")
    if values_only:
        # Opt-in computation surface: never discard source decorations or
        # pretend a formula's expression is its measured value.
        if any(cell.data_type == 'f' for cell in source._cells.values()):
            _fail('formula_value_required', 'Une copie de valeurs exige des valeurs calculées ; une formule ne constitue pas son résultat.')
        clone = book.create_sheet(name)
        clone._explicitly_typed_columns = set(getattr(source, '_explicitly_typed_columns', ()))
        for cell in source._cells.values():
            if cell.value is not None:
                copied = clone.cell(cell.row, cell.column)
                _literal(copied, cell.value)
                if cell.data_type == 'e':
                    copied.data_type = 'e'
        if index is not None:
            _index(index, len(book.worksheets) - 1)
            book._sheets.remove(clone)
            book._sheets.insert(index, clone)
        return clone
    if source._pivots:
        _fail(
            "unsupported_sheet_feature",
            "La copie de feuilles contenant un tableau croisé Excel natif n’est pas prise en charge.",
        )
    clone = book.copy_worksheet(source)
    clone.title = name
    clone._explicitly_typed_columns = set(getattr(source, "_explicitly_typed_columns", ()))
    for attr in (
        "views",
        "auto_filter",
        "conditional_formatting",
        "data_validations",
        "protection",
        "row_breaks",
        "col_breaks",
        "HeaderFooter",
    ):
        setattr(clone, attr, deepcopy(getattr(source, attr)))
    for attr in ("print_title_rows", "print_title_cols", "print_area"):
        setattr(clone, attr, deepcopy(getattr(source, attr)))
    clone._charts = deepcopy(source._charts)
    clone._images = deepcopy(source._images)
    if hasattr(source, "defined_names"):
        clone.defined_names = deepcopy(source.defined_names)
        for value in clone.defined_names.values():
            value.attr_text = _sheet_reference(value.attr_text, source.title, name)
    tables = {}
    for table in source.tables.values():
        copied = deepcopy(table)
        name_table = _unique_table(book, copied.displayName)
        tables[copied.displayName] = name_table
        copied.name = copied.displayName = name_table
        clone.add_table(copied)
    for cell in clone._cells.values():
        if cell.data_type == "f":
            cell.value = _rename_formula(cell.value, source.title, name)
            for old, new in tables.items():
                cell.value = re.sub(r"(?<![\w.])" + re.escape(old) + r"(?=\[)", new, cell.value)
        if cell.hyperlink and cell.hyperlink.location:
            cell.hyperlink.location = _sheet_reference(cell.hyperlink.location, source.title, name)
        if cell.hyperlink and cell.hyperlink.target and cell.hyperlink.target.startswith("#"):
            cell.hyperlink.target = _sheet_reference(cell.hyperlink.target, source.title, name)
    for obj in (*clone._charts, clone.data_validations, clone.conditional_formatting, *clone.tables.values()):
        _retarget_object(obj, source.title, name, tables=tables)
    if index is not None:
        _index(index, len(book.worksheets) - 1)
        book._sheets.remove(clone)
        book._sheets.insert(index, clone)
    return clone


def _index(value, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        _fail(
            "invalid_sheet_position", "La position d’un onglet doit être un indice valide à partir de zéro."
        )


def _dependent(book, source):
    for sheet in book:
        if sheet is source:
            continue
        if any(
            cell.data_type == "f" and _references(cell.value, source.title) for cell in sheet._cells.values()
        ):
            return True
        if any(
            cell.hyperlink
            and any(
                _references(value, source.title) for value in (cell.hyperlink.location, cell.hyperlink.target)
            )
            for cell in sheet._cells.values()
        ):
            return True
        for chart in sheet._charts:
            if _references(ElementTree.tostring(chart.to_tree(), encoding="unicode"), source.title):
                return True
        for rule in sheet.data_validations.dataValidation:
            if any(_references(getattr(rule, field), source.title) for field in ("formula1", "formula2")):
                return True
        for rules in sheet.conditional_formatting._cf_rules.values():
            if any(_references(value, source.title) for rule in rules for value in (rule.formula or [])):
                return True
        if any(_references(value.attr_text, source.title) for value in sheet.defined_names.values()):
            return True
    return any(_references(value.attr_text, source.title) for value in book.defined_names.values())


def _partition(book, ws, operation, limits, warn):
    from openpyxl.utils import get_column_letter

    headers, rows, bounds, excluded = _selection(ws, operation, limits)
    indices = _column_indices(headers, operation.get("by"))
    name_column = operation.get("name_column")
    if name_column is not None and name_column not in headers:
        _fail("unknown_column", "La colonne de nommage est introuvable.")
    keep = operation.get("keep_source", True)
    if type(keep) is not bool:
        _fail("invalid_operation", "keep_source doit être un booléen explicite.")
    if not keep:
        if _dependent(book, ws):
            _fail(
                "sheet_dependency_conflict",
                "Conservez la feuille source : d’autres éléments du classeur la référencent.",
            )
        x1, y1, x2, y2 = bounds
        if any(
            cell.value is not None and not (x1 <= cell.column <= x2 and y1 <= cell.row <= y2)
            for cell in ws._cells.values()
        ):
            _fail(
                "partition_unselected_content",
                "La feuille contient des informations hors zone ; utilisez keep_source=true.",
            )
    if (
        ws._pivots
        or ws._charts
        or ws._images
        or ws.merged_cells.ranges
        or ws.tables
        or ws.data_validations.count
    ):
        if not keep:
            _fail(
                "partition_complex_features",
                "Conservez la feuille source pour préserver ses objets Excel et ses mises en page complexes.",
            )
        warn.add(
            "La feuille source conserve ses objets Excel ; les onglets de partition reproduisent les cellules et leurs formats."
        )
    groups = {}
    for row in rows:
        if all(cell.value is None or cell.value == "" for cell in row):
            _fail(
                "empty_partition_row",
                "Une ligne vide est présente dans la zone ; délimitez ou filtrez explicitement les enregistrements.",
            )
        keys = []
        for index in indices:
            cell = row[index]
            if cell.data_type == "f":
                _fail(
                    "uncalculated_formula",
                    "Une clé de partition dépend d’une formule dont le résultat n’est pas calculé.",
                )
            keys.append(cell.value)
        key = tuple(_typed(value) for value in keys)
        groups.setdefault(key, {"key": keys, "rows": []})["rows"].append(row)
    if not groups:
        _fail("empty_partition", "La zone ne contient aucun enregistrement à répartir.")
    if (
        len(groups) > limits["max_groups"]
        or len(book.worksheets) + len(groups) + bool(operation.get("summary_name")) - int(not keep)
        > limits["max_sheets"]
    ):
        _fail("workbook_sheet_limit", "La partition demanderait trop d’onglets.")
    extra_cells = (
        (len(rows) + len(groups)) * len(headers) + (len(groups) + 1) * (len(indices) + 2 + len(headers))
        if operation.get("summary_name")
        else (len(rows) + len(groups)) * len(headers)
    )
    if (
        sum(len(item._cells) for item in book) + (extra_cells if keep else extra_cells - len(ws._cells))
        > limits["max_cells"]
    ):
        _fail("workbook_cell_limit", "La partition dépasserait le nombre total de cellules admis.")
    totals = operation.get("totals")
    if totals is None:
        totals = [
            name
            for index, name in enumerate(headers)
            if rows
            and all(
                cell.value is None
                or isinstance(cell.value, (int, float, Decimal))
                and not isinstance(cell.value, bool)
                for cell in (row[index] for row in rows)
            )
            and any(row[index].value is not None for row in rows)
        ]
    total_indices = _column_indices(headers, totals) if totals else []
    numeric = {}
    with localcontext() as context:
        context.prec = 128
        for index in total_indices:
            values = []
            for row in rows:
                cell = row[index]
                if cell.data_type == "f":
                    _fail("uncalculated_formula", "Un total contrôlé dépend d’une formule non calculée.")
                if cell.value is not None and (
                    not isinstance(cell.value, (int, float, Decimal)) or isinstance(cell.value, bool)
                ):
                    _fail(
                        "non_numeric_total",
                        "Les totaux doivent viser des cellules numériques ; convertissez explicitement les chaînes.",
                    )
                value = Decimal(str(cell.value)) if cell.value is not None else Decimal(0)
                if not value.is_finite():
                    _fail("non_finite_value", "Un total contient une valeur non finie.")
                values.append(value)
            numeric[index] = (
                _decimal_sum(values) if any(row[index].value is not None for row in rows) else None
            )
    mappings = []
    summary = operation.get("summary_name")
    if summary is not None:
        _title(summary, existing=book.sheetnames)
    original_headers = [ws.cell(bounds[1], column) for column in range(bounds[0], bounds[2] + 1)]
    for key, group in sorted(groups.items()):
        members = group["rows"]
        labels = {
            str(row[headers.index(name_column)].value)
            for row in members
            if name_column and row[headers.index(name_column)].value not in (None, "")
        }
        if len(labels) > 1:
            _fail(
                "ambiguous_sheet_label",
                "Une même clé correspond à plusieurs noms ; choisissez une colonne de nommage cohérente.",
            )
        label = (
            next(iter(labels))
            if labels
            else " · ".join(
                "Sans valeur" if value in (None, "") else str(_json(value)) for value in group["key"]
            )
        )
        title = _allocated(label, [*book.sheetnames, *([summary] if summary else [])])
        target = book.create_sheet(title)
        target._explicitly_typed_columns = set(getattr(ws, "_explicitly_typed_columns", ()))
        target.sheet_format = deepcopy(ws.sheet_format)
        target.sheet_properties = deepcopy(ws.sheet_properties)
        target.HeaderFooter = deepcopy(ws.HeaderFooter)
        from openpyxl.utils import column_index_from_string

        for old_column, dimension in ws.column_dimensions.items():
            prior = column_index_from_string(old_column)
            if bounds[0] <= prior <= bounds[2]:
                letter = get_column_letter(prior - bounds[0] + 1)
                target.column_dimensions[letter] = copy(dimension)
                target.column_dimensions[letter].index = letter
                target.column_dimensions[letter].min = prior - bounds[0] + 1
                target.column_dimensions[letter].max = prior - bounds[0] + 1
        target.row_dimensions[1] = copy(ws.row_dimensions[bounds[1]])
        target.row_dimensions[1].index = 1
        row_map = {bounds[1]: 1, **{row[0].row: index + 2 for index, row in enumerate(members)}}
        column_map = {column: index + 1 for index, column in enumerate(range(bounds[0], bounds[2] + 1))}
        for index, cell in enumerate(original_headers, 1):
            _copy_cell(cell, target.cell(1, index))
        for row_index, row in enumerate(members, 2):
            target.row_dimensions[row_index] = copy(ws.row_dimensions[row[0].row])
            target.row_dimensions[row_index].index = row_index
            for column, cell in enumerate(row, 1):
                value = (
                    _remap_formula(
                        cell.value, ws.title, title, row_map, column_map, retain_source=keep, warn=warn
                    )
                    if cell.data_type == "f"
                    else cell.value
                )
                _copy_cell(cell, target.cell(row_index, column), value=value, given=True)
                link = target.cell(row_index, column).hyperlink
                if link and (link.location or link.target and link.target.startswith("#")):
                    location = link.location or link.target[1:]
                    try:
                        mapped = _remap_formula(
                            "=" + location,
                            ws.title,
                            title,
                            row_map,
                            column_map,
                            retain_source=keep,
                            warn=warn,
                        )[1:]
                    except WorkbookError:
                        _fail(
                            "hyperlink_dependency_conflict",
                            "Un lien interne ne peut pas être réadressé sans perte ; conservez la source et une cible explicite.",
                        )
                    if link.location:
                        link.location = mapped
                    else:
                        link.target = "#" + mapped
        target.freeze_panes = "A2"
        target.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(members) + 1}"
        group_totals = {}
        group_counts = {}
        with localcontext() as context:
            context.prec = 128
            for index in total_indices:
                observed = sum(row[index].value is not None for row in members)
                group_totals[headers[index]] = (
                    str(_decimal_sum(row[index].value for row in members)) if observed else None
                )
                group_counts[headers[index]] = {"non_null": observed, "null": len(members) - observed}
        mappings.append(
            {
                "key": [_json(value) for value in group["key"]],
                "key_types": [type(value).__name__ for value in group["key"]],
                "sheet": title,
                "rows": len(members),
                "totals": group_totals,
                "numeric_counts": group_counts,
            }
        )
    if summary is not None:
        _title(summary, existing=book.sheetnames)
        sheet = book.create_sheet(summary)
        for column, value in enumerate([*operation["by"], "onglet", "lignes", *totals], 1):
            _literal(sheet.cell(1, column), value)
        for row_index, item in enumerate(mappings, 2):
            values = [
                *item["key"],
                item["sheet"],
                item["rows"],
                *(
                    Decimal(item["totals"][name]) if item["totals"][name] is not None else None
                    for name in totals
                ),
            ]
            for column, value in enumerate(values, 1):
                _literal(sheet.cell(row_index, column), value)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    checks = {}
    with localcontext() as context:
        context.prec = 128
        for index, value in numeric.items():
            values = [
                Decimal(item["totals"][headers[index]])
                for item in mappings
                if item["totals"][headers[index]] is not None
            ]
            reproduced = _decimal_sum(values) if values else None
            if reproduced != value:
                _fail("partition_integrity", "Le contrôle des sommes réparties a échoué.")
            checks[headers[index]] = {
                "source": str(value) if value is not None else None,
                "partitions": str(reproduced) if reproduced is not None else None,
                "equal": True,
            }
    if sum(item["rows"] for item in mappings) != len(rows):
        _fail("partition_integrity", "Le contrôle de conservation des lignes a échoué.")
    if not keep:
        book.remove(ws)
    if any(any(value in (None, "") for value in item["key"]) for item in mappings):
        warn.add(
            "Les clés absentes sont regroupées séparément et identifiées dans le mapping ; elles ne constituent pas un acheteur identifié."
        )
    return {
        "op": "partition_sheets",
        "source_sheet": ws.title,
        "source_range": f"{get_column_letter(bounds[0])}{bounds[1]}:{get_column_letter(bounds[2])}{bounds[3]}",
        "source_rows": len(rows),
        "partition_rows": sum(item["rows"] for item in mappings),
        "rows_preserved": True,
        "excluded_table_totals_rows": excluded,
        "keep_source": keep,
        "mapping": mappings,
        "numeric_checks": checks,
    }


def _range(ws, value, limits):
    from openpyxl.utils import range_boundaries

    try:
        bounds = range_boundaries(value)
        if None in bounds:
            raise ValueError()
        x1, y1, x2, y2 = bounds
        if not (1 <= x1 <= x2 <= limits["max_columns"] and 1 <= y1 <= y2 <= limits["max_rows"] + 1):
            raise ValueError()
        if (x2 - x1 + 1) * (y2 - y1 + 1) > limits["max_cells"]:
            raise ValueError()
        return bounds
    except (TypeError, ValueError):
        _fail("invalid_cell_range", "La plage de cellules est invalide ou dépasse les limites.")


def _sheet_operation(book, ws, operation, limits):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    name = operation["op"]
    if name == "write_formula":
        value = operation.get("formula")
        _formula(value)
        coordinate = operation.get("cell")
        if not isinstance(coordinate, str) or not _CELL.fullmatch(coordinate):
            _fail("invalid_cell_range", "Une cellule unique est requise.")
        _range(ws, coordinate, limits)
        ws[coordinate] = value
    elif name == "format_cells":
        x1, y1, x2, y2 = _range(ws, operation.get("range"), limits)
        number_format = operation.get("number_format")
        if number_format is not None and (not isinstance(number_format, str) or len(number_format) > 255):
            _fail("invalid_format", "Le format numérique est invalide.")
        font = operation.get("font", {})
        if not isinstance(font, dict) or set(font) - {"bold", "italic", "color"}:
            _fail("invalid_format", "Les réglages de police sont invalides.")
        for key in ("bold", "italic"):
            if key in font and type(font[key]) is not bool:
                _fail("invalid_format", "Gras et italique attendent un booléen.")
        for color in (font.get("color"), operation.get("fill")):
            if color is not None and (not isinstance(color, str) or not _COLOR.fullmatch(color)):
                _fail("invalid_format", "La couleur doit être un code RGB ou ARGB.")
        alignment = operation.get("alignment")
        wrap = operation.get("wrap")
        if alignment is not None and alignment not in ("left", "center", "right"):
            _fail("invalid_format", "L’alignement est invalide.")
        if wrap is not None and type(wrap) is not bool:
            _fail("invalid_format", "Le retour à la ligne doit être un booléen.")
        for row in ws.iter_rows(min_row=y1, max_row=y2, min_col=x1, max_col=x2):
            for cell in row:
                if number_format is not None:
                    cell.number_format = number_format
                if font:
                    changed = copy(cell.font)
                    for key, value in font.items():
                        setattr(changed, key, value)
                    cell.font = changed
                if operation.get("fill") is not None:
                    cell.fill = PatternFill("solid", fgColor=operation["fill"])
                if alignment is not None or wrap is not None:
                    changed = copy(cell.alignment)
                    if alignment is not None:
                        changed.horizontal = alignment
                    if wrap is not None:
                        changed.wrap_text = wrap
                    cell.alignment = changed
    elif name == "set_column_width":
        headers, _, bounds, _ = _selection(ws, operation, limits)
        columns = _column_indices(headers, operation.get("columns"))
        width = operation.get("width")
        if (
            isinstance(width, bool)
            or not isinstance(width, (int, float))
            or not math.isfinite(width)
            or not 0 < width <= 255
        ):
            _fail("invalid_format", "La largeur doit être comprise entre 0 et 255.")
        for column in columns:
            ws.column_dimensions[get_column_letter(bounds[0] + column)].width = width
    elif name == "freeze_panes":
        value = operation.get("cell")
        if value is not None:
            _range(ws, value, limits)
        if value is not None and not _CELL.fullmatch(value):
            _fail("invalid_cell_range", "Une cellule unique est requise pour le gel.")
        ws.freeze_panes = value
    elif name == "autofilter":
        enabled = operation.get("enabled", True)
        if type(enabled) is not bool:
            _fail("invalid_operation", "enabled doit être un booléen.")
        area = operation.get("range", ws.dimensions)
        if enabled:
            _range(ws, area, limits)
        ws.auto_filter.ref = area if enabled else None
    elif name == "merge_cells":
        area = operation.get("range")
        x1, y1, x2, y2 = _range(ws, area, limits)
        if any(
            cell.value is not None
            for row in ws.iter_rows(min_row=y1, max_row=y2, min_col=x1, max_col=x2)
            for cell in row
            if cell.row != y1 or cell.column != x1
        ):
            _fail(
                "merge_would_lose_data",
                "La fusion supprimerait des valeurs ; seules les cellules secondaires vides sont admises.",
            )
        if any(
            not (x2 < item.min_col or x1 > item.max_col or y2 < item.min_row or y1 > item.max_row)
            for item in ws.merged_cells.ranges
        ):
            _fail("merge_overlap", "La fusion chevauche une plage déjà fusionnée.")
        ws.merge_cells(area)
    elif name == "unmerge_cells":
        area = operation.get("range")
        _range(ws, area, limits)
        if area not in {str(item) for item in ws.merged_cells.ranges}:
            _fail("merge_not_found", "La plage fusionnée est introuvable.")
        ws.unmerge_cells(area)
    elif name == "add_table":
        table_name = operation.get("name")
        area = operation.get("range", ws.dimensions)
        if (
            not isinstance(table_name, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,254}", table_name)
            or re.fullmatch(r"[A-Za-z]{1,3}[1-9]\d*|R\d+C\d+", table_name, re.I)
        ):
            _fail("invalid_table_name", "Le nom de table Excel est invalide.")
        if any(table_name.casefold() in {name.casefold() for name in sheet.tables} for sheet in book):
            _fail("table_name_conflict", "Ce nom de table existe déjà.")
        x1, y1, x2, y2 = _range(ws, area, limits)
        for existing in ws.tables.values():
            a, b, c, d = _range(ws, existing.ref, limits)
            if not (x2 < a or x1 > c or y2 < b or y1 > d):
                _fail("table_overlap", "Deux tables Excel ne peuvent pas se chevaucher.")
        header = [ws.cell(y1, column).value for column in range(x1, x2 + 1)]
        if any(not isinstance(value, str) or not value for value in header) or len(set(header)) != len(
            header
        ):
            _fail("invalid_headers", "Une table Excel exige des en-têtes texte uniques.")
        style = operation.get("style", "TableStyleMedium2")
        if not isinstance(style, str) or not re.fullmatch(
            r"TableStyle(?:Light(?:[1-9]|1\d|2[01])|Medium(?:[1-9]|1\d|2[0-8])|Dark(?:[1-9]|1[01]))", style
        ):
            _fail("invalid_table_style", "Le style de table Excel n’est pas reconnu.")
        table = Table(displayName=table_name, ref=area)
        table.tableStyleInfo = TableStyleInfo(name=style, showRowStripes=True)
        ws.add_table(table)
    elif name == "remove_table":
        table_name = operation.get("name")
        if table_name not in ws.tables:
            _fail("table_not_found", "La table Excel demandée est introuvable.")
        del ws.tables[table_name]


def _table_limits(limits):
    from .tabular import DEFAULT_LIMITS as TABLE_LIMITS

    return {key: min(value, TABLE_LIMITS[key]) for key, value in limits.items() if key in TABLE_LIMITS}


def _initialize_sheet(book, operation, limits):
    """Create an explicitly headed table; string input never becomes a formula."""
    from .tabular import TabularError, apply_operations

    title = _title(operation.get("name"), existing=book.sheetnames)
    position = operation.get("index", len(book.worksheets))
    _index(position, len(book.worksheets))
    if len(book.worksheets) >= limits["max_sheets"]:
        _fail("workbook_sheet_limit", "Le classeur dépasse le nombre d’onglets admis.")
    table = None
    if "headers" in operation or "rows" in operation:
        headers, rows = operation.get("headers"), operation.get("rows", [])
        if not isinstance(headers, list) or not headers:
            _fail("invalid_headers", "Initialisez le nouvel onglet avec des en-têtes non vides et uniques.")
        if (not isinstance(rows, list) or len(rows) > limits["max_rows"]
                or len(headers) > limits["max_columns"]
                or len(headers) * (len(rows) + 1) + sum(len(ws._cells) for ws in book) > limits["max_cells"]):
            _fail("workbook_cell_limit", "La table initiale dépasse les limites du classeur.")
        try:
            table = apply_operations(headers, rows, [], source="sheet:" + title, limits=_table_limits(limits))
        except TabularError as error:
            _fail(error.code, error.message)
    current = book.create_sheet(title, index=position)
    if table is not None:
        for row_index, row in enumerate([table.headers, *table.rows], 1):
            for column_index, value in enumerate(row, 1):
                _literal(current.cell(row_index, column_index), value)
    return current


def _aggregate_copy(book, source, operations, plan, executor, limits):
    """Consume a values-only copy without allocating its full worksheet.

    A copied sheet drops decorations and empty styled cells. Restrict this path
    to scalar values and an unobserved, full-sheet table so it has exactly that
    meaning. Dependencies on the future sheet require the ordinary path, which
    owns all formula/object remapping rules.
    """
    from .tabular import TabularError, apply_operations
    from .contracts import SpreadsheetError
    from openpyxl.utils import get_column_letter

    operation = operations[plan.start]
    title = _title(plan.destination, existing=book.sheetnames)
    position = operation.get("index", len(book.worksheets))
    _index(position, len(book.worksheets))
    if len(book.worksheets) >= limits["max_sheets"]:
        _fail("workbook_sheet_limit", "La copie dépasserait le nombre d’onglets admis.")
    if _dependent(book, SimpleNamespace(title=title)):
        return None
    maximum_row, maximum_column, copied = 1, 1, 0
    for cell in source._cells.values():
        if cell.data_type in {"f", "e"}:
            return None
        if cell.value is None:
            continue
        if not isinstance(cell.value, (str, int, float, Decimal, date, datetime, bool)):
            return None
        _validate_literal(cell.value, excel=getattr(book, "_excel_output", True))
        copied += 1
        maximum_row = max(maximum_row, cell.row)
        maximum_column = max(maximum_column, cell.column)
    clean = [{key: value for key, value in item.items() if key not in _SELECTION_KEYS}
             for item in operations[plan.start + 1:plan.end + 1]]
    try:
        if (maximum_row > limits["max_rows"] + 1 or maximum_column > limits["max_columns"]
                or maximum_row * maximum_column > limits["max_cells"]):
            _fail("workbook_dimension_limit", "La zone sélectionnée dépasse les dimensions ou le nombre de cellules admis.")
        def value(row, column):
            cell = source._cells.get((row, column))
            return cell.value if cell is not None else None
        headers = [value(1, column) for column in range(1, maximum_column + 1)] if copied else []
        if any(not isinstance(name, str) or not name for name in headers) or len(set(headers)) != len(headers):
            _fail("invalid_headers", "Les en-têtes doivent être des textes non vides et uniques ; précisez la plage réelle.")
        rows = [[value(row, column) for column in range(1, maximum_column + 1)]
                for row in range(2, maximum_row + 1)] if copied else []
        result = (apply_operations(headers, rows, clean, source="sheet:" + title,
                                   limits=_table_limits(limits)) if executor is None else
                  executor(headers, rows, clean, source="sheet:" + title,
                           typed_columns=getattr(source, "_explicitly_typed_columns", ())))
        width, height = len(result.headers), len(result.rows)
        if not width:
            _fail("invalid_headers", "Un tableau Excel doit conserver au moins une colonne.")
        if (width > limits["max_columns"] or height > limits["max_rows"]
                or sum(len(ws._cells) for ws in book) + width * (height + 1) > limits["max_cells"]):
            _fail("workbook_cell_limit", "La synthèse dépasserait le nombre total de cellules admis.")
        target = book.create_sheet(title, index=position)
        for column, name in enumerate(result.headers, 1):
            _literal(target.cell(1, column), name)
        for row_index, row in enumerate(result.rows, 2):
            for column, cell_value in enumerate(row, 1):
                _literal(target.cell(row_index, column), cell_value)
        target.auto_filter.ref = f"A1:{get_column_letter(width)}{height + 1}"
        target._explicitly_typed_columns = set(result.report.get("explicitly_typed_columns", ()))
        return target, {
            "op": "tabular", "operations": [item["op"] for item in clean],
            "rows": height, "columns": width, "table_name": None, "details": result.report,
        }, copied
    except (TabularError, WorkbookError, SpreadsheetError) as error:
        offset = getattr(error, "operation_index", None)
        raise WorkbookError(
            error.code, error.message,
            operation_index=None if offset is None else 1 + offset,
            operation_range=(1, plan.end - plan.start), sheet_name=title,
        ) from None



def _preserves_cell_identity(result, rows, headers, clean, source, moved):
    """Admit an in-place edit only when both topology and exact origins agree."""
    if (moved or result.headers != headers or len(result.rows) != len(rows)
            or not all(item["op"] in {"cast_columns", "trim_cells", "replace_values", "fill_nulls"}
                       for item in clean)):
        return False
    for row_index in range(len(rows)):
        for column, name in enumerate(headers):
            origins = result.cell_origins[row_index][column]
            if len(origins) != 1:
                return False
            origin = origins[0]
            if origin.source != source or origin.row != row_index or origin.column != name:
                return False
    return True


def _tabular(ws, operations, executor, limits, warn):
    from .tabular import FormulaValue, TabularError, apply_operations
    from openpyxl.utils import get_column_letter, range_boundaries
    from openpyxl.worksheet.table import TableColumn

    first = operations[0]
    headers, rows, bounds, excluded = _selection(ws, first, limits)
    x1, y1, x2, y2 = bounds
    selected_table = ws.tables.get(first.get("table_name", ""))
    if ws._pivots:
        _fail(
            "structural_feature_conflict", "Cette transformation ne peut conserver un tableau croisé natif."
        )

    def overlap(area, zone):
        a, b, c, d = range_boundaries(str(area))
        left, top, right, bottom = zone
        return not (c < left or a > right or d < top or b > bottom)

    if any(overlap(area, bounds) for area in ws.merged_cells.ranges):
        _fail("structural_feature_conflict", "La zone transformée contient des cellules fusionnées.")
    if any(table is not selected_table and overlap(table.ref, bounds) for table in ws.tables.values()):
        _fail("structural_feature_conflict", "Sélectionnez explicitement la table Excel à transformer.")
    values = [
        [FormulaValue(cell.value) if cell.data_type == "f" else cell.value for cell in row] for row in rows
    ]
    clean = [{k: v for k, v in operation.items() if k not in _SELECTION_KEYS} for operation in operations]
    try:
        result = (
            apply_operations(headers, values, clean, source="sheet:" + ws.title, limits=_table_limits(limits))
            if executor is None
            else executor(
                headers,
                values,
                clean,
                source="sheet:" + ws.title,
                typed_columns=getattr(ws, "_explicitly_typed_columns", ()),
            )
        )
    except TabularError as error:
        raise WorkbookError(error.code, error.message, operation_index=error.operation_index) from None
    if not all(
        hasattr(result, field)
        for field in ("headers", "rows", "cell_origins", "row_origins", "column_origins")
    ):
        _fail(
            "tabular_provenance_required",
            "Le moteur doit fournir la provenance des cellules pour préserver le classeur.",
        )
    width, height = len(result.headers), len(result.rows)
    if not width:
        _fail("invalid_headers", "Un tableau Excel doit conserver au moins une colonne.")
    new_zone = (x1, y1, x1 + width - 1, y1 + height + excluded)
    if (
        new_zone[2] > limits["max_columns"]
        or new_zone[3] > limits["max_rows"] + 1
        or width * (height + 1 + excluded) > limits["max_cells"]
    ):
        _fail("workbook_cell_limit", "Le résultat tabulaire dépasse les limites admises.")
    old_zone = (x1, y1, x2, y2 + excluded)
    for cell in ws._cells.values():
        if (
            new_zone[0] <= cell.column <= new_zone[2]
            and new_zone[1] <= cell.row <= new_zone[3]
            and not (old_zone[0] <= cell.column <= old_zone[2] and old_zone[1] <= cell.row <= old_zone[3])
            and (cell.value is not None or cell.has_style or cell.hyperlink or cell.comment)
        ):
            _fail(
                "table_expansion_conflict",
                "L’extension écraserait des cellules hors de la zone sélectionnée.",
            )
    for table in ws.tables.values():
        if table is not selected_table and overlap(table.ref, new_zone):
            _fail("table_expansion_conflict", "L’extension chevauche une autre table Excel.")
    # The selected rows already retain the original cells. A second tuple-keyed
    # dictionary duplicates the entire region and is unnecessary for lookup.
    positions = {name: index for index, name in enumerate(headers)}
    def original_cell(origin):
        if (origin is None or origin.source != "sheet:" + ws.title
                or origin.column not in positions or not 0 <= origin.row < len(rows)):
            return None
        return rows[origin.row][positions[origin.column]]
    header_snapshot = {name: ws.cell(y1, x1 + index) for index, name in enumerate(headers)}
    row_map, column_map, ambiguous = {y1: y1}, {}, set()
    destructive_rows = any(item["op"] in {"aggregate_rows", "pivot_table"} for item in clean)
    for output_index, origins in enumerate(result.row_origins):
        if len(origins) != 1 or destructive_rows:
            continue
        for origin in origins:
            if origin.source == "sheet:" + ws.title:
                prior = y1 + 1 + origin.row
                if prior in row_map and row_map[prior] != y1 + 1 + output_index:
                    ambiguous.add(prior)
                else:
                    row_map[prior] = y1 + 1 + output_index
    for prior in ambiguous:
        row_map.pop(prior, None)
    identities = {name: name for name in headers}
    for item in clean:
        if item["op"] == "rename_column" and item.get("from") in identities:
            identities[item["to"]] = identities.pop(item["from"])
    # Dependency lineage is not cell identity: a derived column may depend on
    # v without replacing v. Never redirect a formula to that derived column.
    for name in result.headers:
        prior = identities.get(name)
        if prior in headers:
            column_map[x1 + headers.index(prior)] = x1 + result.headers.index(name)
    if excluded:
        row_map[y2 + 1] = y1 + height + 1
    moved = (
        height != len(rows)
        or result.headers != headers
        or any(old != new for old, new in row_map.items())
        or any(old != new for old, new in column_map.items())
    )
    if moved:
        # Decorations outside the transformed range stay untouched. Objects
        # whose ranges actually intersect it require an explicit supported edit.
        for area in ws.merged_cells.ranges:
            if overlap(area, new_zone):
                _fail("structural_feature_conflict", "L’extension chevauche une plage fusionnée.")
        for rule in ws.data_validations.dataValidation:
            if any(overlap(area, bounds) or overlap(area, new_zone) for area in rule.sqref.ranges):
                _fail("structural_feature_conflict", "Une validation de données dépend de la zone déplacée.")
        for area in ws.conditional_formatting:
            if any(overlap(item, bounds) or overlap(item, new_zone) for item in area.sqref.ranges):
                _fail("structural_feature_conflict", 'Un format conditionnel dépend de la zone déplacée. Pour une synthèse indépendante, copy_sheet avec values_only=true, puis agréger la copie et appliquer ses formats en dernier. La source reste intacte.')
        if any(
            _references(ElementTree.tostring(chart.to_tree(), encoding="unicode"), ws.title)
            for other in ws.parent
            for chart in other._charts
        ):
            _fail(
                "chart_dependency_conflict",
                "Un graphique dépend de la feuille transformée ; transformez une copie de données.",
            )
    dependent_changes = []
    for other in ws.parent:
        for cell in list(other._cells.values()):
            if other is ws and x1 <= cell.column <= x2 and y1 <= cell.row <= y2 + excluded:
                continue
            if cell.data_type == "f":
                changed = _remap_formula(
                    cell.value,
                    ws.title,
                    ws.title,
                    row_map,
                    column_map,
                    region=old_zone,
                    external=other is not ws,
                    warn=warn,
                )
                dependent_changes.append((cell, changed))
    defined_changes = []
    for scope in (ws.parent.defined_names, *(other.defined_names for other in ws.parent)):
        for defined in scope.values():
            value = defined.attr_text
            if value and _references(value, ws.title):
                changed = _remap_formula(
                    "=" + value,
                    ws.title,
                    ws.title,
                    row_map,
                    column_map,
                    region=old_zone,
                    external=True,
                    warn=warn,
                )[1:]
                defined_changes.append((defined, changed))
    # Validate/remap formula expressions before clearing the selected cells.
    # Ordinary values and source identities remain in result/rows; do not build
    # another per-cell tuple matrix for a conversion of a few columns.
    formula_values = {}
    for row_index, row in enumerate(result.rows):
        for column, value in enumerate(row):
            if isinstance(value, FormulaValue):
                formula_values[(row_index, column)] = _remap_formula(
                    value.expression, ws.title, ws.title, row_map, column_map, region=bounds, warn=warn
                )
    totals = []
    if excluded:
        for name in result.headers:
            origins = result.column_origins.get(name, ())
            origin = origins[0] if len(origins) == 1 else None
            original = (
                ws.cell(y2 + 1, x1 + headers.index(origin.column))
                if origin is not None and origin.source == "sheet:" + ws.title and origin.column in headers
                else None
            )
            value = original.value if original is not None else None
            if original is not None and original.data_type == "f":
                value = _remap_formula(
                    value, ws.title, ws.title, row_map, column_map, region=old_zone, warn=warn
                )
            totals.append((value, original))
    if selected_table is not None and result.headers != headers:
        old_names = set(headers) - set(result.headers)
        for other in ws.parent:
            for cell in other._cells.values():
                if cell.data_type == "f" and re.search(
                    r"(?<![\w.])" + re.escape(selected_table.displayName) + r"\[", cell.value
                ):
                    if any("[" + name + "]" in cell.value for name in old_names):
                        _fail(
                            "table_formula_dependency_conflict",
                            "Une formule structurée utilise une colonne supprimée ou renommée.",
                        )
    identity_edit = _preserves_cell_identity(result, rows, headers, clean, "sheet:" + ws.title, moved)
    if not identity_edit:
        for row in range(y1, max(y2 + excluded, new_zone[3]) + 1):
            for column in range(x1, max(x2, new_zone[2]) + 1):
                ws._cells.pop((row, column), None)
        for column, name in enumerate(result.headers):
            target = ws.cell(y1, x1 + column)
            origins = result.column_origins.get(name, ())
            origin = origins[0] if len(origins) == 1 else None
            prior = origin.column if origin is not None and origin.source == "sheet:" + ws.title else None
            if prior in header_snapshot:
                _copy_cell(header_snapshot[prior], target, value=name, given=True, formula=False)
            else:
                _literal(target, name)
    for row_index, row in enumerate(result.rows):
        for column, value in enumerate(row):
            if identity_edit:
                original = rows[row_index][column]
                if value is original.value:
                    # Reusing a cell must retain the ordinary rewrite's literal
                    # admission. Readable XLSX values can still be unsafe to
                    # serialize exactly, even when another column was edited.
                    _validate_literal(value, excel=getattr(ws.parent, "_excel_output", True))
                    continue
            else:
                origins = result.cell_origins[row_index][column]
                original = original_cell(origins[0] if len(origins) == 1 else None)
            formula = isinstance(value, FormulaValue)
            if formula:
                value = formula_values[(row_index, column)]
            target = ws.cell(y1 + 1 + row_index, x1 + column)
            if original is not None:
                _copy_cell(original, target, value=value, given=True, formula=formula)
            else:
                _literal(target, value)
                if formula:
                    target.data_type = "f"
    for column, (value, original) in enumerate(totals, x1):
        target = ws.cell(y1 + height + 1, column)
        if original is not None:
            _copy_cell(original, target, value=value, given=True, formula=original.data_type == "f")
        else:
            _literal(target, value)
    for cell, value in dependent_changes:
        cell.value = value
    for defined, value in defined_changes:
        defined.attr_text = value
    prior_rows = {key: copy(value) for key, value in ws.row_dimensions.items()}
    prior_columns = {key: copy(value) for key, value in ws.column_dimensions.items()}
    for prior, new in row_map.items():
        if prior in prior_rows:
            dimension = copy(prior_rows[prior])
            dimension.index = new
            ws.row_dimensions[new] = dimension
    for prior, new in column_map.items():
        letter = get_column_letter(prior)
        if letter in prior_columns:
            dimension = copy(prior_columns[letter])
            new_letter = get_column_letter(new)
            dimension.index = new_letter
            dimension.min = dimension.max = new
            ws.column_dimensions[new_letter] = dimension
    area = f"{get_column_letter(x1)}{y1}:{get_column_letter(new_zone[2])}{y1 + height}"
    if selected_table is not None:
        old_columns = {column.name: deepcopy(column) for column in selected_table.tableColumns}
        columns = []
        for index, name in enumerate(result.headers, 1):
            origins = result.column_origins.get(name, ())
            prior = (
                origins[0].column if len(origins) == 1 and origins[0].source == "sheet:" + ws.title else None
            )
            column = old_columns.get(prior, TableColumn(id=index, name=name))
            column.id = index
            column.name = name
            columns.append(column)
        selected_table.tableColumns = columns
        selected_table.ref = f"{get_column_letter(x1)}{y1}:{get_column_letter(new_zone[2])}{new_zone[3]}"
        if selected_table.autoFilter is not None:
            selected_table.autoFilter.ref = area
    ws.auto_filter.ref = area
    ws._explicitly_typed_columns = set(result.report.get("explicitly_typed_columns", ()))
    return {
        "op": "tabular",
        "operations": [item["op"] for item in clean],
        "rows": height,
        "columns": width,
        "table_name": first.get("table_name"),
        "details": result.report,
    }


def _consolidate(book, operation, limits, warn):
    from .tabular import FormulaValue, TabularError, apply_operations

    names = operation.get("sheets")
    destination = operation.get("destination")
    if (
        not isinstance(names, list)
        or not names
        or len(set(names)) != len(names)
        or any(name not in book.sheetnames for name in names)
    ):
        _fail("invalid_sheets", "Choisissez une liste non vide d’onglets sources distincts et existants.")
    _title(destination, existing=book.sheetnames)
    source_column = operation.get("source_column")
    if source_column is not None and (not isinstance(source_column, str) or not source_column):
        _fail("invalid_headers", "La colonne de provenance doit être un nom non vide.")
    tables = []
    snapshots = {}
    bounds_by_source = {}
    for name in names:
        ws = book[name]
        headers, rows, bounds, _ = _selection(ws, {}, limits)
        if not headers:
            _fail(
                "invalid_headers",
                "Chaque onglet à consolider doit posséder des en-têtes explicites en première ligne.",
            )
        if source_column in headers:
            _fail("duplicate_column", "La colonne de provenance existe déjà dans un onglet source.")
        values = [
            [FormulaValue(cell.value) if cell.data_type == "f" else cell.value for cell in row]
            for row in rows
        ]
        source = "sheet:" + name
        snapshots[source] = {
            (index, headers[column]): cell
            for index, row in enumerate(rows)
            for column, cell in enumerate(row)
        }
        bounds_by_source[source] = bounds
        if source_column is not None:
            headers = [*headers, source_column]
            values = [[*row, name] for row in values]
        tables.append({"headers": headers, "rows": values, "source": source})
    first, *others = tables
    try:
        result = apply_operations(
            first["headers"],
            first["rows"],
            [{"op": "append_rows", "schema": operation.get("schema_mode", "strict"), "tables": others}]
            if others
            else [],
            source=first["source"],
            limits=_table_limits(limits),
        )
    except TabularError as error:
        _fail(error.code, error.message)
    target = book.create_sheet(destination)
    for column, name in enumerate(result.headers, 1):
        _literal(target.cell(1, column), name)
    maps = {}
    for output, origins in enumerate(result.row_origins, 2):
        for origin in origins:
            maps.setdefault(origin.source, {})[origin.row + 2] = output
    for index, row in enumerate(result.rows, 2):
        for column, value in enumerate(row, 1):
            origins = result.cell_origins[index - 2][column - 1]
            origin = origins[0] if len(origins) == 1 else None
            original = snapshots.get(origin.source, {}).get((origin.row, origin.column)) if origin else None
            formula = isinstance(value, FormulaValue)
            if formula:
                source = origin.source if origin else None
                if source is None:
                    _fail(
                        "formula_dependency_conflict", "La provenance d’une formule consolidée est ambiguë."
                    )
                source_headers = next(table["headers"] for table in tables if table["source"] == source)
                columns = {old + 1: result.headers.index(name) + 1 for old, name in enumerate(source_headers)}
                value = _remap_formula(
                    value.expression,
                    source[6:],
                    destination,
                    {1: 1, **maps[source]},
                    columns,
                    retain_source=True,
                    warn=warn,
                )
            cell = target.cell(index, column)
            if original is not None:
                _copy_cell(original, cell, value=value, given=True, formula=formula)
            else:
                _literal(cell, value)
                if formula:
                    cell.data_type = "f"
    target.freeze_panes = "A2"
    target.auto_filter.ref = target.dimensions
    if len(result.rows) != sum(len(table["rows"]) for table in tables):
        _fail("consolidation_integrity", "La consolidation a perdu des lignes.")
    checks = {}
    for index, name in enumerate(result.headers):
        values = [row[index] for row in result.rows]
        if any(value is not None for value in values) and all(
            value is None or isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)
            for value in values
        ):
            total = _decimal_sum(values)
            source_total = _decimal_sum(
                row[table["headers"].index(name)]
                for table in tables
                if name in table["headers"]
                for row in table["rows"]
            )
            if total != source_total:
                _fail("consolidation_integrity", "La consolidation a modifié un total numérique.")
            checks[name] = {"source": str(source_total), "combined": str(total), "equal": True}
    warn.add(
        "Les onglets sources sont conservés ; la consolidation reprend les cellules et leurs formats, sans recopier leurs objets graphiques."
    )
    return target, {
        "op": "consolidate_sheets",
        "sheets": names,
        "destination": destination,
        "source_rows": sum(len(table["rows"]) for table in tables),
        "rows": len(result.rows),
        "rows_preserved": True,
        "columns": result.headers,
        "numeric_checks": checks,
        "schema_mode": operation.get("schema_mode", "strict"),
    }


def _cell_value(value):
    # Excel stores dates as serials, and openpyxl returns midnight datetime
    # for a date. Compare their calendar value without pretending a time zone.
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            _fail(
                "timezone_not_supported",
                "Excel ne conserve pas le fuseau horaire ; convertissez explicitement la date en texte.",
            )
        return ("datetime", value.isoformat(timespec="microseconds"))
    if isinstance(value, date):
        return ("datetime", datetime.combine(value, datetime.min.time()).isoformat(timespec="microseconds"))
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return ("number", Decimal(str(value)))
    return (type(value).__name__, value)


def _snapshot_json(value):
    """Encode semantic values without a rounded Decimal context or object identity."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            _fail("non_finite_value", "Une cellule contient un nombre non fini.")
        sign, digits, exponent = value.as_tuple()
        if not value:
            return ["decimal", 0, [0], 0]
        digits = list(digits)
        while digits[-1] == 0:
            digits.pop()
            exponent += 1
        return ["decimal", sign, digits, exponent]
    if isinstance(value, time):
        return ["time", value.isoformat(timespec="microseconds")]
    if isinstance(value, timedelta):
        return ["timedelta", value.days, value.seconds, value.microseconds]
    if hasattr(value, "to_tree"):
        # Rich-text runs contain serialisable inline-font objects. Canonical XML
        # preserves their formatting without depending on attribute order.
        return ["xml", ElementTree.canonicalize(ElementTree.tostring(value.to_tree(), encoding="unicode"))]
    raise TypeError("Unsupported cell value in workbook verification")


def _snapshot(book):
    result = []
    for ws in book:
        # A full per-cell tuple map used more memory than the loaded workbook.
        # Hash the same semantic fields in coordinate order instead; the bound
        # remains a complete comparison, not a sample or a size-only check.
        cells, count = hashlib.sha256(), 0
        for coordinate in sorted(ws._cells):
            cell = ws._cells[coordinate]
            if cell.value is None and not cell.has_style and not cell.hyperlink and not cell.comment:
                continue
            link = cell.hyperlink
            record = (
                coordinate,
                _cell_value(cell.value),
                cell.data_type if cell.value is not None else None,
                tuple(cell._style) if cell.has_style else None,
                (link.target, link.location, link.tooltip, link.display) if link else None,
                (cell.comment.text, cell.comment.author) if cell.comment else None,
            )
            cells.update(json.dumps(record, ensure_ascii=False, separators=(",", ":"),
                default=_snapshot_json).encode("utf-8") + b"\n")
            count += 1
        tables = []
        from openpyxl.utils import range_boundaries

        for table in ws.tables.values():
            x1, y1, x2, _ = range_boundaries(table.ref)
            names = tuple(column.name for column in table.tableColumns) or tuple(
                ws.cell(y1, column).value for column in range(x1, x2 + 1)
            )
            tables.append((table.displayName, table.ref, names, table.totalsRowCount))
        result.append(
            {
                "name": ws.title,
                "state": ws.sheet_state,
                "cells": {"count": count, "sha256": cells.hexdigest()},
                "merges": sorted(map(str, ws.merged_cells.ranges)),
                "tables": sorted(tables),
                "charts": len(ws._charts),
                "images": len(ws._images),
                "validations": len(ws.data_validations.dataValidation),
                "conditional_formats": len(ws.conditional_formatting),
                "freeze": ws.freeze_panes,
                "autofilter": ws.auto_filter.ref,
                "row_heights": {
                    key: dimension.height
                    for key, dimension in ws.row_dimensions.items()
                    if dimension.height is not None
                },
                "column_widths": {
                    key: dimension.width
                    for key, dimension in ws.column_dimensions.items()
                    if dimension.width is not None
                },
            }
        )
    return result


def _verify_serialized(path, expected, limits):
    import openpyxl

    try:
        with warnings.catch_warnings(record=True) as alerts:
            warnings.simplefilter("always")
            actual = openpyxl.load_workbook(path, data_only=False, keep_links=False, rich_text=True)
        try:
            _check_workbook(actual, limits)
            observed = _snapshot(actual)
        finally:
            actual.close()
        if alerts or observed != expected:
            _fail(
                "workbook_serialization_mismatch",
                "Le fichier relu ne reproduit pas exactement les valeurs, formules, feuilles ou formats attendus ; aucune sortie n’est publiée.",
            )
    except (WorkbookError, MemoryError):
        raise
    except Exception:
        _fail(
            "workbook_serialization_mismatch",
            "Le fichier créé ne peut pas être relu et contrôlé ; aucune sortie n’est publiée.",
        )


_EMPTY_TEXT_CELL_XML = re.compile(
    rb'<c\b(?P<attributes>[^<>]*?)(?:\s*/>|>(?P<body>(?:(?!<c\b).)*?)</c>)', re.S
)
_CELL_COORDINATE_XML = re.compile(rb'(?:^|\s)r="([^"]*)"(?=\s|$)')
_CELL_ATTRIBUTE_XML = re.compile(rb'\s+([A-Za-z_][A-Za-z0-9_.:-]*)="([^"]*)"')
_EXPLICIT_EMPTY_TEXT_XML = b"<is><t></t></is>"


def _repair_empty_text_xml(content, coordinates):
    """Repair exact expected empty cells in one pass over generated sheet XML."""
    expected = {coordinate.encode("ascii") for coordinate in coordinates}
    pending = set(expected)

    def reject():
        _fail("workbook_serialization_mismatch", "Une cellule texte vide n’a pas pu être conservée.")

    def replace(match):
        attributes = match["attributes"]
        references = _CELL_COORDINATE_XML.findall(attributes)
        if not any(reference in expected for reference in references):
            return match[0]
        if len(references) != 1 or references[0] not in pending:
            reject()
        fields, cursor = {}, 0
        for attribute in _CELL_ATTRIBUTE_XML.finditer(attributes):
            if attribute.start() != cursor or attribute[1] in fields:
                reject()
            fields[attribute[1]] = attribute[2]
            cursor = attribute.end()
        if attributes[cursor:].strip() or fields.get(b"t") != b"inlineStr":
            reject()
        body = match["body"] or b""
        if body not in (b"", _EXPLICIT_EMPTY_TEXT_XML):
            reject()
        pending.remove(references[0])
        if body == _EXPLICIT_EMPTY_TEXT_XML:
            return match[0]
        return b"<c" + attributes.rstrip() + b">" + _EXPLICIT_EMPTY_TEXT_XML + b"</c>"

    repaired = _EMPTY_TEXT_CELL_XML.sub(replace, content)
    if pending:
        reject()
    return repaired


def _preserve_empty_strings(path, book):
    """Retain literal empty text; openpyxl otherwise writes a blank <c/>.

    This narrow OOXML repair runs only on our newly serialized staging file,
    and is immediately checked by a fresh reader like every other cell.
    """
    edits = {
        f"xl/worksheets/sheet{index}.xml": {
            cell.coordinate for cell in ws._cells.values() if cell.value == "" and cell.data_type == "s"
        }
        for index, ws in enumerate(book, 1)
    }
    edits = {name: cells for name, cells in edits.items() if cells}
    if not edits:
        return
    descriptor, replacement = tempfile.mkstemp(prefix=".xlsx-text-", suffix=".xlsx", dir=Path(path).parent)
    os.close(descriptor)
    try:
        with (
            zipfile.ZipFile(path) as source,
            zipfile.ZipFile(replacement, "w", compression=zipfile.ZIP_DEFLATED) as target,
        ):
            target.comment = source.comment
            pending_sheets = set(edits)
            names = set()
            for entry in source.infolist():
                if entry.filename in names:
                    _fail("workbook_serialization_mismatch", "Le fichier sérialisé contient une entrée répétée.")
                names.add(entry.filename)
                content = source.read(entry)
                if entry.filename in edits:
                    content = _repair_empty_text_xml(content, edits[entry.filename])
                    pending_sheets.remove(entry.filename)
                target.writestr(entry, content)
            if pending_sheets:
                _fail("workbook_serialization_mismatch", "Une feuille contenant du texte vide est absente.")
        os.replace(replacement, path)
    finally:
        Path(replacement).unlink(missing_ok=True)


def inspect_workbook(source, *, sheet="", limits=None):
    """Return bounded metadata, never worksheet rows or fabricated cached values."""
    import openpyxl

    source = Path(source)
    bounds = _limits(limits)
    if not source.is_file() or source.is_symlink():
        _fail("invalid_workbook", "Le classeur source doit être un fichier régulier.")
    _archive(source, bounds)
    book = None
    try:
        with warnings.catch_warnings(record=True) as alerts:
            warnings.simplefilter("always")
            book = openpyxl.load_workbook(source, data_only=False, keep_links=False, rich_text=True)
        if alerts:
            _fail("unsupported_workbook_feature", "Le classeur contient un élément non pris en charge.")
        _check_workbook(book, bounds)
        if sheet and sheet not in book.sheetnames:
            _fail("sheet_not_found", "L’onglet demandé est introuvable.")
        return {
            "format": "xlsx",
            "sheets": [
                {
                    "name": ws.title,
                    "dimensions": ws.dimensions,
                    "rows": ws.max_row,
                    "columns": ws.max_column,
                    "formula_count": sum(cell.data_type == "f" for cell in ws._cells.values()),
                    "tables": [
                        {
                            "name": table.displayName,
                            "ref": table.ref,
                            "headerRowCount": table.headerRowCount,
                            "totalsRowCount": table.totalsRowCount,
                            "totalsRowShown": table.totalsRowShown,
                        }
                        for table in ws.tables.values()
                    ],
                    "merges": [str(area) for area in ws.merged_cells.ranges],
                    "chart_count": len(ws._charts),
                    "image_count": len(ws._images),
                    "state": ws.sheet_state,
                }
                for ws in book
                if not sheet or ws.title == sheet
            ],
            "formula_results": "not_calculated",
        }
    except (WorkbookError, MemoryError):
        raise
    except Exception:
        _fail("invalid_workbook", "Le classeur ne peut pas être inspecté.")
    finally:
        if book is not None:
            book.close()


def _prepare_workbook(
    source,
    target,
    operations,
    *,
    sheet="",
    limits=None,
    table_executor=None,
    sheet_executor=None,
    delimiter=None,
    encoding="utf-8-sig",
    profile,
):
    """Prepare a complete staging file; no workbook object escapes this scope."""
    from .contracts import SpreadsheetError
    from .planner import aggregate_copy

    source = Path(source) if source is not None else None
    target = Path(target)
    bounds = _limits(limits)
    if (
        not isinstance(operations, list)
        or len(operations) > bounds["max_operations"]
        or any(not isinstance(item, dict) or not isinstance(item.get("op"), str) for item in operations)
    ):
        _fail("invalid_operations", "Le plan doit être une liste bornée d’opérations déclaratives.")
    if (
        source is not None
        and (not source.is_file() or source.is_symlink())
        or target.is_symlink()
        or source is not None
        and (source.resolve() == target.resolve() or target.exists() and os.path.samefile(source, target))
    ):
        _fail("source_write_forbidden", "Le résultat doit être un fichier distinct ; la source est immuable.")
    if target.suffix.lower() not in (".xlsx", ".csv", ".tsv"):
        _fail("unsupported_workbook_format", "La cible doit être un classeur XLSX ou un tableau CSV/TSV.")
    if source is not None and source.suffix.lower() not in (".xlsx", ".csv", ".tsv"):
        _fail("unsupported_workbook_format", "La source doit être un classeur XLSX ou un tableau CSV/TSV.")
    import openpyxl

    warn = set()
    reports = []
    strategy = {"version": "workbook-physical-plan-1", "aggregate_copy_views": 0,
                "copied_cells_avoided": 0}
    with profile.phase("load"):
        if source is not None and source.suffix.lower() == ".xlsx":
            _archive(source, bounds)
            try:
                with warnings.catch_warnings(record=True) as alerts:
                    warnings.simplefilter("always")
                    book = openpyxl.load_workbook(source, data_only=False, keep_links=False, rich_text=True)
                if alerts:
                    _fail(
                        "unsupported_workbook_feature",
                        "Le moteur signale un élément Excel non préservable ; le classeur n’a pas été modifié.",
                    )
            except (WorkbookError, MemoryError):
                raise
            except Exception:
                _fail("invalid_workbook", "Le classeur XLSX ne peut pas être chargé.")
        else:
            book = openpyxl.Workbook()
            book._excel_output = target.suffix.lower() == ".xlsx"
            ws = book.active
            ws.title = sheet or "Données"
            headers, rows = _csv_read(source, bounds, None, "utf-8-sig")
            for row_number, row in enumerate([headers, *rows] if headers else [], 1):
                for column, value in enumerate(row, 1):
                    _literal(ws.cell(row_number, column), value)
    book._excel_output = target.suffix.lower() == ".xlsx"
    operation_start = None
    temporary = None
    try:
        with profile.phase("transform"):
            _check_workbook(book, bounds)
            current = book[sheet] if sheet in book.sheetnames else book.active
            if sheet and sheet not in book.sheetnames:
                _fail("sheet_not_found", "L’onglet demandé est introuvable.")
            if target.suffix.lower() != ".xlsx" and (
                len(book.worksheets) > 1
                and not sheet
                or any(item["op"] in WORKBOOK_OPERATIONS | SHEET_OPERATIONS | _ADAPTER_OPS for item in operations)
            ):
                _fail(
                    "unsupported_output_format",
                    "Les opérations de classeur exigent XLSX ; choisissez explicitement un onglet pour un export CSV.",
                )
            index = 0
            while index < len(operations):
                operation_start = index
                operation = operations[index]
                name = operation["op"]
                selected = operation.get("sheet")
                if selected is not None:
                    if selected not in book.sheetnames:
                        _fail("sheet_not_found", "L’onglet demandé est introuvable.")
                    current = book[selected]
                if name == "consolidate_sheets":
                    current, report = _consolidate(book, operation, bounds, warn)
                    reports.append(report)
                elif name == "partition_sheets":
                    reports.append(_partition(book, current, operation, bounds, warn))
                    current = book.active
                elif name == "create_sheet":
                    current = _initialize_sheet(book, operation, bounds)
                elif name == "copy_sheet":
                    planned = aggregate_copy(operations, index)
                    optimized = (_aggregate_copy(book, current, operations, planned, table_executor, bounds)
                                 if planned is not None else None)
                    if optimized is not None:
                        current, report, copied = optimized
                        reports.append(report)
                        strategy["aggregate_copy_views"] += 1
                        strategy["copied_cells_avoided"] += copied
                        index = planned.end
                        # The next workbook admission checks the logical table
                        # batch, not its unmaterialized copy instruction.
                        operation_start = planned.start + 1
                        operation = operations[operation_start]
                        name = operation["op"]
                    else:
                        current = _copy_sheet(book, current, operation.get("name"), operation.get("index"),
                                              values_only=operation.get('values_only', False), limits=bounds)
                elif name == "rename_sheet":
                    old = current.title
                    new = _title(operation.get("name"), existing=book.sheetnames, allow=old)
                    for ws in book:
                        for cell in ws._cells.values():
                            if cell.data_type == "f":
                                cell.value = _rename_formula(cell.value, old, new)
                        for obj in (
                            *ws._charts,
                            ws.data_validations,
                            ws.conditional_formatting,
                            *ws.tables.values(),
                        ):
                            _retarget_object(obj, old, new)
                        for cell in ws._cells.values():
                            if cell.hyperlink and cell.hyperlink.location:
                                cell.hyperlink.location = _sheet_reference(cell.hyperlink.location, old, new)
                    for value in book.defined_names.values():
                        value.attr_text = _sheet_reference(value.attr_text, old, new)
                    current.title = new
                elif name == "delete_sheet":
                    if len(book.worksheets) == 1:
                        _fail("last_sheet", "Le dernier onglet ne peut pas être supprimé.")
                    if _dependent(book, current):
                        _fail(
                            "sheet_dependency_conflict",
                            "Une formule ou un objet dépend de cet onglet ; sa suppression casserait le classeur.",
                        )
                    book.remove(current)
                    current = book.active
                elif name == "reorder_sheet":
                    position = operation.get("index")
                    _index(position, len(book.worksheets) - 1)
                    book._sheets.remove(current)
                    book._sheets.insert(position, current)
                elif name in SHEET_OPERATIONS:
                    _sheet_operation(book, current, operation, bounds)
                elif name in _ADAPTER_OPS:
                    if sheet_executor is None:
                        _fail("sheet_adapter_required", "Cette opération requiert l’adaptateur Excel du service.")
                    headers, rows, _, _ = _selection(current, operation, bounds)
                    sheet_executor(
                        current,
                        headers,
                        len(rows),
                        {k: v for k, v in operation.items() if k not in _SELECTION_KEYS},
                    )
                else:
                    batch = [operation]
                    while (
                        index + 1 < len(operations)
                        and operations[index + 1]["op"]
                        not in WORKBOOK_OPERATIONS | SHEET_OPERATIONS | _ADAPTER_OPS
                        and all(operations[index + 1].get(key) == operation.get(key) for key in _SELECTION_KEYS)
                    ):
                        index += 1
                        batch.append(operations[index])
                    reports.append(_tabular(current, batch, table_executor, bounds, warn))
                _check_workbook(book, bounds)
                index += 1
            operation_start = None
            formulas = _check_workbook(book, bounds)
            if formulas:
                warn.add(
                    "Les formules natives sont conservées mais leurs résultats ne sont pas calculés ; Excel doit recalculer le classeur."
                )
                from openpyxl.workbook.properties import CalcProperties

                book.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".workbook-", suffix=target.suffix, dir=target.parent)
        os.close(descriptor)
        prepared = False
        try:
            with profile.phase("serialize"):
                if target.suffix.lower() == ".xlsx":
                    expected = _snapshot(book)
                    with warnings.catch_warnings(record=True) as alerts:
                        warnings.simplefilter("always")
                        book.save(temporary)
                    if alerts:
                        _fail(
                            "unsupported_workbook_feature",
                            "Un élément Excel ne peut pas être sauvegardé sans perte.",
                        )
                    _preserve_empty_strings(temporary, book)
                    _archive(Path(temporary), bounds)
                    verification = {"format": "xlsx", "expected": expected}
                else:
                    separator = delimiter or ("\t" if target.suffix.lower() == ".tsv" else ",")
                    if not isinstance(separator, str) or len(separator) != 1:
                        _fail("invalid_csv_delimiter", "Le séparateur CSV doit être un caractère.")
                    headers, rows, _, _ = _selection(current, {}, bounds)
                    expected_csv = []
                    with open(temporary, "w", encoding=encoding, newline="") as stream:
                        writer = csv.writer(stream, delimiter=separator)
                        for row in (
                            [list(current.iter_rows(min_row=1, max_row=1, max_col=len(headers)))[0], *rows]
                            if headers
                            else []
                        ):
                            if any(cell.data_type == "f" for cell in row):
                                _fail(
                                    "uncalculated_formula",
                                    "Un CSV ne peut pas exporter les résultats non calculés de formules Excel.",
                                )
                            values = [_json(cell.value) if cell.value is not None else "" for cell in row]
                            writer.writerow(values)
                            expected_csv.append([str(value) for value in values])
                    verification = {"format": "csv", "expected": expected_csv, "encoding": encoding, "separator": separator}
                if Path(temporary).stat().st_size > bounds["max_bytes"]:
                    _fail("workbook_size_limit", "Le résultat dépasse la taille admise.")
                with open(temporary, "rb") as stream:
                    os.fsync(stream.fileno())
            report = {
                "format": "xlsx" if target.suffix.lower() == ".xlsx" else "csv",
                "sheets": [
                    {"name": ws.title, "rows": max(0, ws.max_row - 1), "columns": ws.max_column} for ws in book
                ],
                "operations": reports,
                "formula_cells": formulas,
                "formula_results": "not_calculated" if formulas else "not_applicable",
                "warnings": sorted(warn),
                "bytes": Path(temporary).stat().st_size,
                "execution_strategy": strategy,
            }
            prepared = True
            return report, Path(temporary), verification
        finally:
            if not prepared:
                Path(temporary).unlink(missing_ok=True)
    except (WorkbookError, SpreadsheetError) as error:
        if operation_start is None:
            raise
        offset = error.operation_index
        span = getattr(error, "operation_range", None)
        logical_start, logical_end = ((operation_start + span[0], operation_start + span[1])
                                      if span is not None else (operation_start, index))
        if offset is not None:
            position = operation_start + offset
            location = f"Opération {position + 1} ({operations[position]['op']})"
        elif logical_start == logical_end:
            location = f"Opération {logical_start + 1} ({operations[logical_start]['op']})"
        else:
            location = f"Opérations {logical_start + 1} à {logical_end + 1}"
        sheet_name = getattr(error, "sheet_name", None)
        if sheet_name is None:
            sheet_name = operation.get('name') if name == 'create_sheet' else operation.get('sheet', current.title)
        location += ", onglet " + json.dumps(sheet_name, ensure_ascii=False) + " : "
        raise WorkbookError(error.code, location + error.message) from None
    finally:
        try:
            book.close()
        except BaseException:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
            raise



def transform_workbook(
    source, target, operations, *, sheet="", limits=None, table_executor=None,
    sheet_executor=None, delimiter=None, encoding="utf-8-sig",
):
    """Prepare, release the working graph, verify, then publish atomically."""
    import gc
    from .profiling import ExecutionProfile

    profile = ExecutionProfile()
    report, temporary, verification = _prepare_workbook(
        source, target, operations, sheet=sheet, limits=limits,
        table_executor=table_executor, sheet_executor=sheet_executor,
        delimiter=delimiter, encoding=encoding, profile=profile,
    )
    try:
        # openpyxl's workbook/worksheet/cell graph is cyclic. Closing its archive
        # alone does not release it; the preparation scope has now ended, so the
        # full original can be collected before opening the serialized result.
        gc.collect()
        with profile.phase("verify"):
            if verification["format"] == "xlsx":
                _verify_serialized(temporary, verification["expected"], _limits(limits))
            else:
                with temporary.open("r", encoding=verification["encoding"], newline="") as stream:
                    if list(csv.reader(stream, delimiter=verification["separator"])) != verification["expected"]:
                        _fail("workbook_serialization_mismatch",
                              "Le CSV relu diffère des valeurs attendues ; aucune sortie n’est publiée.")
        os.replace(temporary, target)
        return {**report, "serialized_verification": "passed", "execution_profile": profile.report()}
    finally:
        temporary.unlink(missing_ok=True)
