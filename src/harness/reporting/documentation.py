"""Regenerate explicit source-fact blocks, preserving surrounding text exactly."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys

from harness.files.paths import atomic_write
from . import source_facts as facts

_START = re.compile(
    r"^\*\*\[BLOC GÉNÉRÉ AUTOMATIQUEMENT — clé: ([^\]]+) — ne pas éditer à la main\]\*\*[ \t]*$"
)
_END = "**[FIN DU BLOC GÉNÉRÉ]**"


def _cell(value):
    return value.replace("|", r"\|").replace("\n", " ")


def render_block(key):
    if ":" not in key:
        raise ValueError("La clé attend KIND:module")
    kind, module = key.split(":", 1)
    facts._group(module)  # Unknown keys never render empty documentation.
    if kind == "TOOL_COUNT_TOTAL":
        return f"**{facts.count_mcp_tools()}** outils MCP métier dans le manifeste de contrats publié. Les contrôles du runtime sont comptés séparément."
    if kind == "TOOL_TABLE":
        tools = facts.tools_for_module(module)
        if not tools:
            return f"*(Aucun contrat outil propre à `{module}`.)*"
        rows = ["| Outil | Paramètres | Résumé |", "|---|---|---|"]
        rows.extend(
            f"| `{tool.name}` | `{_cell(', '.join(tool.params))}` | {_cell(tool.docstring.splitlines()[0])} |"
            for tool in tools
        )
        return "\n".join(rows)
    if kind == "MEMBER_LIST":
        members = facts.extract_module_members_aggregate(module)
        return (
            "\n".join(
                f"- `{path}::{member.name}` ({member.kind}, ligne {member.line}) — "
                + _cell(member.docstring.splitlines()[0] if member.docstring else "")
                for path, member in members
            )
            or "*(Aucun membre public.)*"
        )
    if kind == "CALL_GRAPH":
        calls = facts.extract_cross_module_calls_aggregate(module)
        if not calls:
            return "*(Aucun appel direct résolu statiquement. Les appels dynamiques ne sont pas évalués.)*"
        return "\n".join(
            [
                "| Appelant | Fonction appelée | Ligne |",
                "|---|---|---|",
                *[
                    f"| `{call.caller_file}::{call.caller_function}` | `{path}::{call.target_function}` | {call.line} |"
                    for path, call in calls
                ],
            ]
        )
    if kind == "BRIQUE_TOOL_COUNTS":
        rows = ["| Groupe | Outils MCP | Liste |", "|---|---|---|"]
        total = 0
        for group in facts.BRIQUES:
            tools = facts.tools_for_module(group)
            total += len(tools)
            rows.append(
                f"| {group} | {len(tools)} | " + ", ".join("`" + tool.name + "`" for tool in tools) + " |"
            )
        if total != facts.count_mcp_tools():
            raise ValueError("Le classement ne couvre pas exactement les contrats publiés.")
        return "\n".join(rows + [f"\nTotal : **{total}**."])
    raise ValueError("Type de bloc inconnu : " + kind)


def regenerate(path):
    """Validate every marker before returning the complete replacement text."""
    # Decode bytes directly: universal newline translation would modify prose.
    source = Path(path).read_bytes().decode("utf-8")
    lines = source.splitlines(keepends=True)
    result = []
    index = 0
    while index < len(lines):
        line = lines[index]
        match = _START.fullmatch(line.rstrip("\r\n"))
        if not match:
            if line.rstrip("\r\n").strip() == _END:
                raise ValueError("Marqueur de fin sans début.")
            if "BLOC GÉNÉRÉ AUTOMATIQUEMENT" in line:
                raise ValueError("Marqueur de début malformé.")
            result.append(line)
            index += 1
            continue
        result.append(line)
        newline = "\r\n" if line.endswith("\r\n") else "\n"
        index += 1
        while index < len(lines) and lines[index].rstrip("\r\n").strip() != _END:
            if "BLOC GÉNÉRÉ AUTOMATIQUEMENT" in lines[index]:
                raise ValueError("Les blocs générés ne peuvent pas être imbriqués.")
            index += 1
        if index == len(lines):
            raise ValueError("Marqueur de fin introuvable pour " + match[1])
        result.append(newline + render_block(match[1]).replace("\n", newline) + newline + newline)
        result.append(lines[index])
        index += 1
    return "".join(result)


def apply(path):
    target = Path(path)
    before = target.read_bytes()
    after = regenerate(target).encode("utf-8")
    if before == after:
        return False
    atomic_write(target, lambda temporary: temporary.write_bytes(after))
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", nargs="?", help="Dossier sous docs/doc_fonctionnelle/")
    parser.add_argument("--path", type=Path, help="Document explicite à actualiser")
    parser.add_argument(
        "--workspace", type=Path, default=Path(os.environ.get("HARNESS_REPO_ROOT") or Path.cwd())
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.module) == bool(args.path):
        parser.error("Choisir un module ou --path.")
    if args.module and (Path(args.module).name != args.module or args.module in (".", "..")):
        parser.error("Le module doit être un nom de dossier simple.")
    path = args.path or args.workspace / "docs/doc_fonctionnelle" / args.module / "draft-report.md"
    try:
        if args.check:
            if path.read_bytes() != regenerate(path).encode("utf-8"):
                print("DÉRIVE : " + str(path), file=sys.stderr)
                return 1
        else:
            apply(path)
    except (OSError, UnicodeError, ValueError, SyntaxError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
