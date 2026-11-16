"""Bounded, non-executing DAX reference observation (not a DAX evaluator).

Only literal model references are resolved. Unsupported functions and dynamic
context remain explicit coverage gaps; comments and string literals are never
interpreted as references. Names follow the model's case-insensitive identity.
"""
from __future__ import annotations

from dataclasses import dataclass


MAX_EXPRESSION = 262144
MAX_TOKENS = 20000
_FUNCTIONS = frozenset((
    "SUM SUMX COUNT COUNTROWS COUNTBLANK DISTINCTCOUNT MIN MAX AVERAGE AVERAGEX "
    "CALCULATE CALCULATETABLE FILTER ALL ALLEXCEPT ALLSELECTED REMOVEFILTERS KEEPFILTERS "
    "DIVIDE IF SWITCH ISBLANK BLANK COALESCE ROUND ABS RELATED RELATEDTABLE VALUES "
    "SELECTEDVALUE HASONEVALUE CONTAINS NOT AND OR TRUE FALSE DATE YEAR MONTH DAY "
    "DATESYTD SAMEPERIODLASTYEAR DATEADD LASTDATE FIRSTDATE TOPN RANKX INT FORMAT"
).split())


@dataclass(frozen=True)
class ReferenceObservation:
    # (table, column) for columns, (home table, measure) for measures, (table, '') for table refs.
    columns: tuple[tuple[str, str], ...]
    measures: tuple[tuple[str, str], ...]
    tables: tuple[str, ...]
    unsupported: tuple[str, ...]

    @property
    def complete(self):
        return not self.unsupported


def _tokens(expression):
    if not isinstance(expression, str) or len(expression.encode()) > MAX_EXPRESSION:
        raise ValueError("DAX expression exceeds the observation bound")
    tokens, i = [], 0
    while i < len(expression):
        c = expression[i]
        if c.isspace():
            i += 1
            continue
        if expression.startswith(("--", "//"), i):
            end = expression.find("\n", i + 2)
            i = len(expression) if end < 0 else end + 1
            continue
        if expression.startswith("/*", i):
            end = expression.find("*/", i + 2)
            if end < 0:
                raise ValueError("Unterminated DAX comment")
            i = end + 2
            continue
        if c in "\"'[":
            closing, kind = {"\"": ("\"", "string"), "'": ("'", "table"), "[": ("]", "member")}[c]
            value, i = "", i + 1
            while i < len(expression):
                if expression[i] == closing:
                    if i + 1 < len(expression) and expression[i + 1] == closing:
                        value += closing
                        i += 2
                        continue
                    i += 1
                    break
                value += expression[i]
                i += 1
            else:
                raise ValueError("Unterminated DAX quoted token")
            tokens.append((kind, value))
        elif c.isalpha() or c == "_":
            end = i + 1
            while end < len(expression) and (expression[end].isalnum() or expression[end] == "_"):
                end += 1
            tokens.append(("identifier", expression[i:end]))
            i = end
        elif c.isdigit():
            end = i + 1
            while end < len(expression) and (expression[end].isdigit() or expression[end] == "."):
                end += 1
            tokens.append(("number", expression[i:end]))
            i = end
        else:
            tokens.append(("symbol", c))
            i += 1
        if len(tokens) > MAX_TOKENS:
            raise ValueError("DAX token count exceeds the observation bound")
    return tokens


def observe_references(expression, *, tables, measures, home_table):
    """Resolve literal references against complete model identity indexes.

    ``tables`` maps table names to column names; ``measures`` maps globally
    unique measure names to home tables. Ambiguous model identities are rejected
    by the producer before this port is called.
    """
    table_names = {name.casefold(): name for name in tables}
    column_names = {name.casefold(): {column.casefold(): column for column in columns}
                    for name, columns in tables.items()}
    measure_names = {name.casefold(): (table, name) for name, table in measures.items()}
    columns, refs, table_refs, gaps = set(), set(), set(), set()
    try:
        tokens = _tokens(expression)
    except ValueError as exc:
        return ReferenceObservation((), (), (), (str(exc),))
    variables = {tokens[i + 1][1].casefold() for i, token in enumerate(tokens[:-1])
                 if token == ("identifier", "VAR") and tokens[i + 1][0] == "identifier"}
    variables |= {tokens[i + 1][1].casefold() for i, token in enumerate(tokens[:-1])
                  if token[0] == "identifier" and token[1].upper() == "VAR"
                  and tokens[i + 1][0] == "identifier"}
    i = 0
    while i < len(tokens):
        kind, value = tokens[i]
        following = tokens[i + 1] if i + 1 < len(tokens) else None
        if kind in ("table", "identifier") and following and following[0] == "member":
            table = table_names.get(value.casefold())
            member = following[1]
            if table is None:
                gaps.add("unknown_table:" + value)
            else:
                column = column_names[table.casefold()].get(member.casefold())
                measure = measure_names.get(member.casefold())
                if column and measure and measure[0].casefold() == table.casefold():
                    gaps.add("ambiguous_member:" + table + "[" + member + "]")
                elif column:
                    columns.add((table, column))
                elif measure and measure[0].casefold() == table.casefold():
                    refs.add(measure)
                else:
                    gaps.add("unknown_member:" + table + "[" + member + "]")
            i += 2
            continue
        if kind == "member":
            column = column_names[home_table.casefold()].get(value.casefold())
            measure = measure_names.get(value.casefold())
            if column and measure:
                gaps.add("ambiguous_unqualified_member:" + value)
            elif measure:
                refs.add(measure)
            elif column:
                # A measure's home table is not its row context. Iterators can
                # bind [Column] to another table; do not guess that binding.
                gaps.add('unqualified_column_context:' + value)
            else:
                gaps.add("unknown_member:[" + value + "]")
        elif kind == "table" or (kind == "identifier" and value.casefold() in table_names
                                 and following != ("symbol", "(")):
            table = table_names.get(value.casefold())
            if table:
                table_refs.add(table)
            else:
                gaps.add("unknown_table:" + value)
        elif kind == "identifier" and following == ("symbol", "("):
            if value.upper() not in _FUNCTIONS:
                gaps.add("unsupported_function:" + value.upper())
        elif kind == "identifier" and value.upper() not in {"VAR", "RETURN", "IN", "TRUE", "FALSE"}:
            if value.casefold() not in variables:
                gaps.add("unresolved_identifier:" + value)
        i += 1
    return ReferenceObservation(tuple(sorted(columns)), tuple(sorted(refs)),
                                tuple(sorted(table_refs)), tuple(sorted(gaps)))
