"""Static source facts and published business-tool contracts.

No source bootstrap or callable application configuration is executed. The call
index resolves explicit imports and direct instance assignments only; dynamic
attribute access, dependency injection and runtime reassignment remain unknown.
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass, asdict
import json
from pathlib import Path
from typing import Optional

_PACKAGE = Path(__file__).resolve().parents[1]
_MANIFEST = _PACKAGE / "compat/tool-manifest.json"


@dataclass(frozen=True)
class ToolFact:
    """Un contrat outil publié, ou une fonction décorée explicitement analysée."""

    name: str
    line: int
    params: tuple[str, ...]  # rendu textuel simple : "nom: annotation = défaut"
    returns: str
    docstring: str


@dataclass(frozen=True)
class MemberFact:
    """Une classe ou fonction publique top-level d'un module."""

    kind: str  # "function" ou "class"
    name: str
    line: int
    docstring: str


@dataclass(frozen=True)
class CallFact:
    """Un appel résolu d'un module vers un autre, repéré par import."""

    caller_file: str
    caller_function: str  # "" si l'appel est au niveau module
    target_function: str
    line: int


def _as_json_ready(value):
    if isinstance(value, (ToolFact, MemberFact, CallFact)):
        return asdict(value)
    raise TypeError(f"non sérialisable : {type(value)!r}")


def _module_ast(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _docstring(node) -> str:
    return ast.get_docstring(node) or ""


def _has_decorator(node: ast.FunctionDef, attr_name: str) -> bool:
    """`True` si `node` porte un décorateur `@x.attr_name` ou `@x.attr_name()`."""
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr == attr_name:
            return True
        if isinstance(target, ast.Name) and target.id == attr_name:
            return True
    return False


def _unparse_safe(node: Optional[ast.AST]) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return "?"


def _format_signature(node: ast.FunctionDef) -> tuple[str, ...]:
    args = node.args.args
    defaults = list(node.args.defaults)
    # Les défauts s'alignent sur la QUEUE de la liste d'arguments positionnels.
    padded = [None] * (len(args) - len(defaults)) + defaults
    parts = []
    for arg, default in zip(args, padded):
        texte = arg.arg
        if arg.annotation is not None:
            texte += f": {_unparse_safe(arg.annotation)}"
        if default is not None:
            texte += f" = {_unparse_safe(default)}"
        parts.append(texte)
    return tuple(parts)


def extract_module_members(path: Path) -> list[MemberFact]:
    """Public top-level classes and functions, excluding class methods."""
    tree = _module_ast(path)
    membres: list[MemberFact] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            membres.append(
                MemberFact(kind="function", name=node.name, line=node.lineno, docstring=_docstring(node))
            )
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            membres.append(
                MemberFact(kind="class", name=node.name, line=node.lineno, docstring=_docstring(node))
            )
    return sorted(membres, key=lambda m: m.line)


def _imported_aliases_for(tree: ast.Module, target_module: str) -> set[str]:
    """Module imports and aliases, including imports nested in control flow."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[-1] == target_module:
                    aliases.add(alias.asname or alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            # In `from . import target`, the target is an alias, not node.module.
            if node.module != target_module:
                for alias in node.names:
                    if alias.name == target_module:
                        aliases.add(alias.asname or alias.name)
    return aliases


def _direct_names_for(tree: ast.Module, target_module: str) -> set[str]:
    """Noms importés directement depuis `target_module` (`from .X import f`),
    distinct du cas « module importé sous alias » ci-dessus."""
    noms: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[-1] == target_module:
            for alias in node.names:
                if alias.name != target_module:  # exclut l'import du module lui-même
                    noms.add(alias.asname or alias.name)
    return noms


def _enclosing_function_name(tree: ast.Module, target_node: ast.AST) -> str:
    """Nom de la fonction la plus proche englobant `target_node`, "" sinon."""
    best = ""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(child is target_node for child in ast.walk(node)):
                best = node.name
    return best


def _instance_vars_for(tree: ast.Module, class_names: set[str]) -> dict[str, str]:
    """Direct constructor assignments; reassignment and dynamic types are unknown."""
    vars_: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id in class_names
        ):
            vars_[node.targets[0].id] = node.value.func.id
    return vars_


# Stable document keys resolve to current package ownership, never old scripts.
_MODULES = {
    "server": ("app.py", "transports/mcp.py", "compat/bridge.py"),
    "architecture": (".",),
    "files": ("files", "spreadsheets"),
    "etl": ("compat/canonical.py", "graph", "connectors"),
    "relations": ("relations", "compat/relationships.py"),
    "annotations": ("data/annotations.py", "knowledge"),
    "catalog": ("data/catalog_index.py", "compat/metadata.py"),
    "analysis": ("analysis", "compat/measurements.py", "compat/queries.py"),
    "access": ("access.py",),
    "telemetry": ("telemetry",),
    "assessment": ("assessment", "plugins/evidence.py"),
    "reporting": ("reporting",),
    "hooks": ("clients",),
    "support": ("core", "persistence"),
}
_ALIASES = {
    "knowledge_manager": "relations",
    "annotation_store": "annotations",
    "column_index": "catalog",
    "data_files_cli": "files",
    "etl_nifi": "etl",
    "health_checker": "relations",
    "mcp_perf": "telemetry",
    "pg_executor": "analysis",
    "preprod": "access",
    "quality_engine": "analysis",
    "sql_generators": "analysis",
    "mesure_cout": "telemetry",
    "evidence_ledger": "telemetry",
    "demonstrability_score": "assessment",
    "modules_support": "support",
    "scripts_utilitaires": "reporting",
}
DOCUMENTED_MODULES = tuple(_MODULES)
BRIQUES = {
    name: (name,)
    for name in (
        "analysis",
        "catalog",
        "relations",
        "annotations",
        "etl",
        "access",
        "telemetry",
        "assessment",
        "files",
    )
}


def _group(module):
    name = _ALIASES.get(module, module)
    if name not in _MODULES:
        raise ValueError("Unknown documented module: " + module)
    return name


def tool_module(tool_name):
    for prefixes, group in [
        (("etl_",), "etl"),
        (("km_",), "relations"),
        (("doc_",), "annotations"),
        (("search_columns", "column_index_stats"), "catalog"),
        (("preprod_",), "access"),
        (("file_", "export_query_to_file"), "files"),
        (("usage_", "cost_", "perf_report"), "telemetry"),
        (("demonstrability_score",), "assessment"),
        (
            (
                "profile_",
                "check_",
                "find_",
                "smart_sample",
                "execute_sql",
                "infra_check",
                "value_distribution",
                "describe_schema",
                "audit_table",
                "validate_join",
                "quality_",
            ),
            "analysis",
        ),
    ]:
        if tool_name.startswith(prefixes):
            return group
    return None


def extract_tools(path=None):
    """Published business contracts, or explicitly supplied decorated source."""
    if path is None:
        from harness.compat.descriptions import BUSINESS_DESCRIPTIONS

        entries = json.loads(_MANIFEST.read_text(encoding="utf-8"))
        return [
            ToolFact(
                item["name"],
                0,
                tuple(
                    argument["name"]
                    + ": "
                    + argument["type"]
                    + (" = " + repr(argument["default"]) if "default" in argument else "")
                    for argument in item["arguments"]
                ),
                item.get("returns", ""),
                BUSINESS_DESCRIPTIONS[item["name"]],
            )
            for item in entries
        ]
    result = []
    for node in ast.walk(_module_ast(Path(path))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _has_decorator(node, "tool"):
            result.append(
                ToolFact(
                    node.name,
                    node.lineno,
                    _format_signature(node),
                    _unparse_safe(node.returns),
                    _docstring(node),
                )
            )
    return sorted(result, key=lambda item: item.line)


def count_mcp_tools(path=None):
    """Number of published business contracts (runtime controls are separate)."""
    return len(extract_tools(path))


def tools_for_module(module, path=None):
    group = _group(module)
    return [item for item in extract_tools(path) if tool_module(item.name) == group]


def source_files_for(module):
    paths = []
    for relative in _MODULES[_group(module)]:
        target = _PACKAGE / relative
        if target.is_file():
            paths.append(target)
        elif target.is_dir():
            paths.extend(path for path in target.rglob("*.py") if "__pycache__" not in path.parts)
        else:
            raise ValueError("The documented source is unavailable: " + relative)
    return tuple(sorted(set(paths)))


def is_aggregate(module):
    return len(source_files_for(module)) != 1


def module_path(module):
    paths = source_files_for(module)
    if len(paths) != 1:
        raise ValueError("This module has multiple source files; use source_files_for")
    return paths[0]


def extract_module_members_aggregate(module):
    return [
        (str(path.relative_to(_PACKAGE)), member)
        for path in source_files_for(module)
        for member in extract_module_members(path)
    ]


def extract_cross_module_calls(target_module, search_dir=None):
    root = Path(search_dir) if search_dir is not None else _PACKAGE
    target = target_module.rsplit(".", 1)[-1]
    calls = []
    for path in sorted(root.rglob("*.py")):
        if path.stem == target or "__pycache__" in path.parts:
            continue
        tree = _module_ast(path)
        aliases = _imported_aliases_for(tree, target)
        direct = _direct_names_for(tree, target)
        instances = _instance_vars_for(tree, {name for name in direct if name[:1].isupper()})
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            called = None
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                if func.value.id in aliases:
                    called = func.attr
                elif func.value.id in instances:
                    called = instances[func.value.id] + "." + func.attr
            elif isinstance(func, ast.Name) and func.id in direct:
                called = func.id
            if called:
                calls.append(
                    CallFact(
                        str(path.relative_to(root)), _enclosing_function_name(tree, node), called, node.lineno
                    )
                )
    return sorted(calls, key=lambda item: (item.caller_file, item.line))


def extract_cross_module_calls_aggregate(module):
    return [
        (str(path.relative_to(_PACKAGE)), call)
        for path in source_files_for(module)
        for call in extract_cross_module_calls(path.stem)
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Inspecter les contrats et sources de Data Explorer sans les exécuter."
    )
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--tools", action="store_true")
    selection.add_argument("--members", metavar="MODULE")
    selection.add_argument("--calls", metavar="MODULE")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.tools:
            data = extract_tools()
        elif args.members:
            data = [member for _, member in extract_module_members_aggregate(args.members)]
        elif args.calls:
            data = [call for _, call in extract_cross_module_calls_aggregate(args.calls)]
        else:
            parser.print_help()
            return 0
    except (ValueError, OSError, SyntaxError) as error:
        parser.exit(2, str(error) + "\n")
    if args.json:
        print(json.dumps(data, default=_as_json_ready, ensure_ascii=False, indent=2))
    else:
        for item in data:
            print(json.dumps(asdict(item), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
