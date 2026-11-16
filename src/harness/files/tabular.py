"""Versioned scalar table operations. No I/O and no executable expressions."""

from __future__ import annotations

import ast
import json
from .errors import CliError


def _is_int(v):
    try:
        int(str(v).strip())
        return True
    except (ValueError, TypeError):
        return False


def _is_float(v):
    try:
        float(str(v).strip().replace(",", "."))
        return True
    except (ValueError, TypeError):
        return False


_FILTER_OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "contains", "in", "is_empty", "is_not_empty"}


def _coerce_compare(a, b):
    """Compare deux valeurs avec coercition numérique si les deux le permettent     (réutilise _is_float, déjà utilisé par _infer_type) ; sinon comparaison     de chaînes."""
    if _is_float(a) and _is_float(b):
        return (float(str(a).strip().replace(",", ".")), float(str(b).strip().replace(",", ".")))
    return (str(a), str(b))


def _eval_predicate(row, headers, predicate):
    """Évalue un prédicat structuré sur une ligne. Composition {"and":[...]}/     {"or":[...]} d'un niveau (suffisant pour les besoins courants type     "montant > 1000 ET ville = Paris" sans parseur récursif arbitraire)."""
    if "and" in predicate:
        return all((_eval_predicate(row, headers, p) for p in predicate["and"]))
    if "or" in predicate:
        return any((_eval_predicate(row, headers, p) for p in predicate["or"]))
    column = predicate.get("column")
    if column not in headers:
        raise CliError("INVALID_OPERATION", f"colonne inconnue dans le prédicat : {column}")
    idx = headers.index(column)
    value = row[idx] if idx < len(row) else None
    operator = predicate.get("operator")
    if operator not in _FILTER_OPERATORS:
        raise CliError("INVALID_OPERATION", f"opérateur de filtre inconnu : {operator}")
    target = predicate.get("value")
    if operator == "is_empty":
        return value in (None, "")
    if operator == "is_not_empty":
        return value not in (None, "")
    if operator == "in":
        if not isinstance(target, list):
            raise CliError("INVALID_OPERATION", "l'opérateur 'in' requiert 'value' en liste")
        return any((_coerce_compare(value, opt)[0] == _coerce_compare(value, opt)[1] for opt in target))
    if operator == "contains":
        return target is not None and str(target).lower() in str(value or "").lower()
    a, b = _coerce_compare(value, target)
    if operator == "eq":
        return a == b
    if operator == "neq":
        return a != b
    if operator == "gt":
        return a > b
    if operator == "gte":
        return a >= b
    if operator == "lt":
        return a < b
    return a <= b


_SAFE_AST_NODES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.UAdd,
    ast.USub,
)


def _validate_safe_expression(tree, headers):
    for node in ast.walk(tree):
        if not isinstance(node, _SAFE_AST_NODES):
            raise CliError(
                "INVALID_OPERATION",
                f"expression non autorisée (élément interdit : {type(node).__name__}) — seule l'arithmétique +,-,*,/ sur des colonnes existantes est permise",
            )
        if isinstance(node, ast.Name) and node.id not in headers:
            raise CliError("INVALID_OPERATION", f"colonne inconnue dans l'expression : {node.id}")
        if isinstance(node, ast.Constant) and (not isinstance(node.value, (int, float))):
            raise CliError("INVALID_OPERATION", f"constante non numérique dans l'expression : {node.value!r}")


def _compile_safe_expression(expression, headers):
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise CliError("INVALID_OPERATION", f"expression invalide : {exc}") from exc
    _validate_safe_expression(tree, headers)
    return tree


def _eval_safe_expression(tree, headers, row):
    """Interpret the closed arithmetic tree without Python compilation or eval."""
    namespace = {
        name: float(str(value).strip().replace(",", "."))
        for name, value in zip(headers, row)
        if _is_float(value)
    }

    def value(node, depth=0):
        if depth > 64:
            raise CliError("INVALID_OPERATION", "Expression arithmétique trop profonde.")
        if isinstance(node, ast.Expression):
            return value(node.body, depth + 1)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in namespace:
                raise ValueError("Non-numeric source value")
            return namespace[node.id]
        if isinstance(node, ast.UnaryOp):
            child = value(node.operand, depth + 1)
            return -child if isinstance(node.op, ast.USub) else child
        left, right = value(node.left, depth + 1), value(node.right, depth + 1)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        return left / right

    try:
        return value(tree)
    except (TypeError, ZeroDivisionError, ValueError):
        return None


class TableData:
    def __init__(self, headers, rows):
        self.headers = list(headers)
        self.rows = [list(r) for r in rows]
        self.mesures: dict = {}

    def _col_index(self, name):
        try:
            return self.headers.index(name)
        except ValueError:
            raise CliError("INVALID_OPERATION", f"colonne inconnue : {name}")

    def apply_op(self, op):
        kind = op.get("op")
        if kind == "set_cell":
            r = op.get("row")
            c = self._col_index(op.get("column"))
            if not isinstance(r, int) or not 0 <= r < len(self.rows):
                raise CliError("INVALID_OPERATION", f"ligne hors limites : {r}")
            self.rows[r][c] = op.get("value")
        elif kind == "add_row":
            values = op.get("values", {})
            new_row = [values.get(h, "") for h in self.headers]
            index = op.get("index")
            if index is None:
                self.rows.append(new_row)
            else:
                self.rows.insert(index, new_row)
        elif kind == "delete_row":
            r = op.get("row")
            if not isinstance(r, int) or not 0 <= r < len(self.rows):
                raise CliError("INVALID_OPERATION", f"ligne hors limites : {r}")
            del self.rows[r]
        elif kind == "add_column":
            name = op.get("name")
            if not name:
                raise CliError("INVALID_OPERATION", "add_column requiert 'name'")
            if name in self.headers:
                raise CliError("INVALID_OPERATION", f"colonne existe déjà : {name}")
            default = op.get("default", "")
            self.headers.append(name)
            for row in self.rows:
                row.append(default)
        elif kind == "delete_column":
            idx = self._col_index(op.get("name"))
            del self.headers[idx]
            for row in self.rows:
                del row[idx]
        elif kind == "rename_column":
            idx = self._col_index(op.get("from"))
            new_name = op.get("to")
            if not new_name:
                raise CliError("INVALID_OPERATION", "rename_column requiert 'to'")
            if new_name in self.headers:
                raise CliError("INVALID_OPERATION", f"colonne existe déjà : {new_name}")
            self.headers[idx] = new_name
        elif kind == "filter_rows":
            predicate = op.get("predicate")
            if not predicate:
                raise CliError("INVALID_OPERATION", "filter_rows requiert 'predicate'")
            self.rows = [r for r in self.rows if _eval_predicate(r, self.headers, predicate)]
        elif kind == "sort_rows":
            by = op.get("by")
            if not by:
                raise CliError("INVALID_OPERATION", "sort_rows requiert 'by'")
            for spec in reversed(by):
                column = spec.get("column")
                idx = self._col_index(column)
                order = spec.get("order", "asc")
                if order not in ("asc", "desc"):
                    raise CliError("INVALID_OPERATION", f"ordre de tri inconnu : {order}")

                def _is_empty(row, idx=idx):
                    return idx >= len(row) or row[idx] in (None, "")

                non_empty = [r for r in self.rows if not _is_empty(r)]
                empty = [r for r in self.rows if _is_empty(r)]
                numeric = all((_is_float(r[idx]) for r in non_empty)) if non_empty else False

                def _sort_key(row, idx=idx, numeric=numeric):
                    v = row[idx]
                    return float(str(v).strip().replace(",", ".")) if numeric else str(v)

                non_empty.sort(key=_sort_key, reverse=order == "desc")
                self.rows = non_empty + empty
        elif kind == "dedupe_rows":
            columns = op.get("columns")
            keep = op.get("keep", "first")
            if keep not in ("first", "last"):
                raise CliError("INVALID_OPERATION", f"dedupe_rows: 'keep' invalide : {keep}")
            idxs = [self._col_index(c) for c in columns] if columns else list(range(len(self.headers)))
            source_rows = self.rows if keep == "first" else list(reversed(self.rows))
            seen = set()
            result = []
            for row in source_rows:
                key = tuple((row[i] if i < len(row) else None for i in idxs))
                if key in seen:
                    continue
                seen.add(key)
                result.append(row)
            self.rows = result if keep == "first" else list(reversed(result))
        elif kind == "add_computed_column":
            name = op.get("name")
            expression = op.get("expression")
            if not name:
                raise CliError("INVALID_OPERATION", "add_computed_column requiert 'name'")
            if not expression:
                raise CliError("INVALID_OPERATION", "add_computed_column requiert 'expression'")
            if name in self.headers:
                raise CliError("INVALID_OPERATION", f"colonne existe déjà : {name}")
            code = _compile_safe_expression(expression, self.headers)
            values = [_eval_safe_expression(code, self.headers, row) for row in self.rows]
            self.mesures.setdefault("computed", {})[name] = {
                "lignes": len(values),
                "calculees": sum((1 for v in values if v is not None)),
            }
            self.headers.append(name)
            for row, value in zip(self.rows, values):
                row.append(value)
        elif kind == "aggregate_rows":
            group_by = op.get("group_by") or []
            aggregations = op.get("aggregations")
            if not aggregations:
                raise CliError("INVALID_OPERATION", "aggregate_rows requiert 'aggregations'")
            group_idxs = [self._col_index(c) for c in group_by]
            specs = []
            for agg in aggregations:
                col = agg.get("column")
                func = agg.get("function")
                if func not in ("sum", "avg", "min", "max", "count"):
                    raise CliError(
                        "INVALID_OPERATION",
                        f"fonction d'agrégation inconnue : {func} — valeurs valides : sum, avg, min, max, count",
                    )
                if func != "count" and (not col):
                    raise CliError("INVALID_OPERATION", f"la fonction '{func}' requiert 'column'")
                col_idx = self._col_index(col) if col else None
                out_name = agg.get("as") or (f"{func}_{col}" if col else func)
                specs.append((out_name, func, col_idx))
            groups = {}
            order = []
            for row in self.rows:
                key = tuple((row[i] if i < len(row) else None for i in group_idxs))
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                groups[key].append(row)
            new_headers = list(group_by) + [name for name, _, _ in specs]
            new_rows = []
            for key in order:
                group_rows = groups[key]
                out_row = list(key)
                for out_name, func, col_idx in specs:
                    if func == "count":
                        out_row.append(len(group_rows))
                        continue
                    numeric_values = [
                        float(str(r[col_idx]).strip().replace(",", "."))
                        for r in group_rows
                        if col_idx < len(r) and _is_float(r[col_idx])
                    ]
                    stat = self.mesures.setdefault("aggregations", {}).setdefault(
                        out_name, {"lignes": 0, "numeriques": 0}
                    )
                    stat["lignes"] += len(group_rows)
                    stat["numeriques"] += len(numeric_values)
                    if not numeric_values:
                        out_row.append(None)
                    elif func == "sum":
                        out_row.append(sum(numeric_values))
                    elif func == "avg":
                        out_row.append(sum(numeric_values) / len(numeric_values))
                    elif func == "min":
                        out_row.append(min(numeric_values))
                    else:
                        out_row.append(max(numeric_values))
                new_rows.append(out_row)
            self.headers = new_headers
            self.rows = new_rows
        elif kind == "apply_style":
            pass
        else:
            raise CliError("INVALID_OPERATION", f"opération inconnue : {kind}")


def _parse_ops(ops_json):
    try:
        ops = json.loads(ops_json)
    except json.JSONDecodeError as exc:
        raise CliError("INVALID_OPERATION", f"ops JSON invalide : {exc}") from exc
    if not isinstance(ops, list):
        raise CliError("INVALID_OPERATION", "ops doit être une liste JSON")
    return ops
