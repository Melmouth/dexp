"""Deterministic SQLite sampling from typed row contents, never physical row IDs."""

from __future__ import annotations

import hashlib
import struct


class SamplingError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def sqlite_sample_hash(*values):
    digest = hashlib.sha256()
    for value in values:
        if value is None:
            tag, payload = b"n", b""
        elif isinstance(value, bytes):
            tag, payload = b"b", value
        elif isinstance(value, str):
            tag, payload = b"s", value.encode("utf-8")
        elif type(value) is int:
            tag, payload = b"i", str(value).encode("ascii")
        elif type(value) is float:
            tag, payload = b"f", struct.pack("!d", value)
        else:
            raise ValueError("Unsupported SQLite sampling value type")
        digest.update(tag)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.digest()


def sqlite_sample_order(columns, seed):
    from .sources import identifier

    if not columns or len(columns) > 2000:
        raise SamplingError(
            "query_operation_unsupported", "Sampling requires between 1 and 2000 observed columns."
        )
    if not isinstance(seed, str) or len(seed.encode("utf-8")) > 4096:
        raise SamplingError("invalid_arguments", "The sampling seed must contain at most 4096 UTF-8 bytes.")
    # SQLite builds can cap function arguments at 127. A tree of small hashes
    # supports wide tables without concatenation/type ambiguities or rowid.
    parts = [identifier(name) for name in columns]
    while len(parts) > 32:
        parts = [
            "harness_sample_hash(" + ",".join(parts[start : start + 32]) + ")"
            for start in range(0, len(parts), 32)
        ]
    return "harness_sample_hash('" + seed.replace("'", "''") + "'," + ",".join(parts) + ")"


def sample_statement(schema, table, columns, *, dialect, seed, n=10, where='', current=False):
    """Compile a bounded sample from exact physical columns and explicit scope."""
    from harness.sql_policy import validate_readonly_sql
    from .sources import identifier
    if type(n) is not int or n < 1:
        raise SamplingError('invalid_arguments', 'Sampling requires a positive integer size.')
    if not isinstance(where, str) or len(where) > 10000:
        raise SamplingError('invalid_arguments', 'The sampling filter exceeds its declared bound.')
    if not isinstance(seed, str) or len(seed.encode('utf-8')) > 4096:
        raise SamplingError('invalid_arguments', 'The sampling seed exceeds its declared bound.')
    target = identifier(schema) + '.' + identifier(table)
    if dialect == 'sqlite':
        order = sqlite_sample_order(columns, seed)
    elif dialect == 'postgres':
        target += ' AS harness_sample_row'
        order = "md5(row_to_json(harness_sample_row)::text || '" + seed.replace("'", "''") + "')"
    else:
        raise SamplingError('query_operation_unsupported', 'Unsupported sampling dialect.')
    predicates = ['"_record_end_date" IS NULL'] if current else []
    if where:
        predicates.append('(' + where + ')')
    sql = 'SELECT * FROM ' + target + (' WHERE ' + ' AND '.join(predicates) if predicates else '')
    return validate_readonly_sql(sql + f' ORDER BY {order} LIMIT {min(n, 100)}',
        dialect=dialect, max_length=1_000_000)
