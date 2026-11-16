"""Lossless JSON scalar representation and positional SQL type metadata."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math


def json_value(value):
    """Preserve exact scalar values; SQL blocks retain positional type hints."""
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return json_value(asdict(value))
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("A calculation receipt requires string object keys")
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return [json_value(item) for item in sorted(value)]
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    raise TypeError("Unsupported calculation receipt value: " + type(value).__name__)


def _native_type_hints(value, path=()):
    """Describe exceptional nested scalar encodings without repeating values."""
    special = (
        (Decimal, "exact_decimal_string"),
        (datetime, "iso8601"),
        (date, "iso8601"),
        (time, "iso8601"),
        (timedelta, "timedelta_string"),
        ((bytes, bytearray, memoryview), "hex"),
    )
    for kind, encoding in special:
        if isinstance(value, kind):
            return [{"path": list(path), "type": type(value).__name__, "encoding": encoding}]
    if isinstance(value, float) and not math.isfinite(value):
        return [{"path": list(path), "type": "float", "encoding": "nonfinite_string"}]
    if isinstance(value, (list, tuple)):
        return [
            hint for index, child in enumerate(value) for hint in _native_type_hints(child, (*path, index))
        ]
    if isinstance(value, dict):
        return [hint for key, child in value.items() for hint in _native_type_hints(child, (*path, key))]
    return []


def typed_rows(columns, rows):
    """Keep duplicate column names, mixed scalars and nested exact encodings."""
    block = {"columns": list(columns), "rows": json_value(rows)}
    block["column_types"] = []
    mixed_positions = set()
    for position in range(len(columns)):
        kinds = {
            type(row[position]).__name__ for row in rows if position < len(row) and row[position] is not None
        }
        block["column_types"].append(
            next(iter(kinds)) if len(kinds) == 1 else "mixed" if kinds else "unknown"
        )
        if len(kinds) > 1:
            mixed_positions.add(position)
    if mixed_positions:
        block["cell_types"] = [
            {"row": index, "column": position, "type": type(row[position]).__name__}
            for index, row in enumerate(rows)
            for position in sorted(mixed_positions)
            if position < len(row) and row[position] is not None
        ]
    hints = [
        dict(hint, row=index, column=position)
        for index, row in enumerate(rows)
        for position, cell in enumerate(row)
        for hint in _native_type_hints(cell)
        if hint["path"] or hint["encoding"] == "nonfinite_string"
    ]
    if hints:
        block["value_types"] = hints
    return block
