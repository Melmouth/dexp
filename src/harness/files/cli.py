"""Isolated document process with one typed JSON receipt per invocation."""

from __future__ import annotations

import argparse
import json
import sys
from harness.files.errors import CliError
from harness.files.commands import _COMMANDS, _err

try:
    import resource
except ImportError:
    resource = None

_MAX_PROCESS_MEMORY_BYTES = 512 * 1024 * 1024


def _apply_resource_limits():
    if resource is None:
        return None
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        new_soft = _MAX_PROCESS_MEMORY_BYTES
        if soft != resource.RLIM_INFINITY:
            new_soft = min(new_soft, soft)
        if hard != resource.RLIM_INFINITY:
            new_soft = min(new_soft, hard)
        resource.setrlimit(resource.RLIMIT_AS, (new_soft, hard))
        return new_soft
    except (OSError, ValueError):
        raise CliError("FILE_RESOURCE_GUARD_UNAVAILABLE",
            "La limite de ressources du moteur de documents ne peut pas être appliquée.") from None


def build_parser():
    parser = argparse.ArgumentParser(
        description="Lecture/édition CSV/Excel — sous-processus jetable de Data Explorer"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_inspect = sub.add_parser("inspect", help="Profiler un fichier CSV/Excel")
    p_inspect.add_argument("path")
    p_inspect.add_argument("--sheet", default="")
    p_inspect.add_argument("--encoding", default="")
    p_read = sub.add_parser("read", help="Extraire des lignes d'un CSV/Excel")
    p_read.add_argument("path")
    p_read.add_argument("--sheet", default="")
    p_read.add_argument("--columns", default="")
    p_read.add_argument("--limit", type=int, default=500)
    p_read.add_argument("--offset", type=int, default=0)
    p_read.add_argument("--encoding", default="")
    p_search = sub.add_parser("search", help="Chercher une valeur dans un CSV/Excel")
    p_search.add_argument("path")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--sheet", default="")
    p_search.add_argument("--column", default="")
    p_search.add_argument("--limit", type=int, default=50)
    p_search.add_argument("--encoding", default="")
    p_write = sub.add_parser("write", help="Modifier un CSV/Excel par un batch d'opérations")
    p_write.add_argument("path")
    ops_group = p_write.add_mutually_exclusive_group()
    ops_group.add_argument("--ops", default=None)
    ops_group.add_argument("--ops-file", default=None, help="Fichier contenant le plan JSON des opérations")
    p_write.add_argument("--semantics", choices=("legacy-v1", "typed-v1"), default="legacy-v1")
    p_write.add_argument("--sheet", default="")
    p_write.add_argument("--output", default="")
    p_write.add_argument("--overwrite", action="store_true")
    p_write.add_argument("--create", action="store_true")
    p_write.add_argument("--delimiter", default=",", help="Délimiteur CSV en écriture (défaut ',')")
    p_write.add_argument("--encoding", default="utf-8", help="Encodage CSV en écriture (défaut 'utf-8')")
    p_join = sub.add_parser("join", help="Joindre deux fichiers CSV/Excel (inner/left/right/outer)")
    p_join.add_argument("path", help="Fichier de gauche")
    p_join.add_argument("--right", required=True, help="Fichier de droite")
    p_join.add_argument("--output", required=True)
    p_join.add_argument("--left-key", required=True)
    p_join.add_argument("--right-key", required=True)
    p_join.add_argument("--how", default="inner", choices=["inner", "left", "right", "outer"])
    p_join.add_argument("--left-sheet", default="")
    p_join.add_argument("--right-sheet", default="")
    p_join.add_argument("--output-sheet", default="")
    p_join.add_argument("--left-columns", default="", help="Sous-ensemble de colonnes à gauche (CSV)")
    p_join.add_argument("--right-columns", default="", help="Sous-ensemble de colonnes à droite (CSV)")
    p_join.add_argument(
        "--right-prefix", default="", help="Préfixe des colonnes droites (sinon auto en cas de collision)"
    )
    p_join.add_argument("--overwrite", action="store_true")
    p_join.add_argument("--delimiter", default=",", help="Délimiteur CSV en écriture (défaut ',')")
    p_join.add_argument("--encoding", default="utf-8", help="Encodage CSV en écriture (défaut 'utf-8')")
    p_export = sub.add_parser(
        "export", help="Sérialiser un jeu de données (JSON intermédiaire) vers CSV/Excel"
    )
    p_export.add_argument("path")
    p_export.add_argument("--data-file", required=True, help="Fichier JSON {headers, rows} à sérialiser")
    p_export.add_argument("--format", required=True, choices=["csv", "xlsx"])
    p_export.add_argument("--sheet", default="")
    p_export.add_argument("--theme", default="")
    p_export.add_argument("--title", default="")
    p_export.add_argument("--overwrite", action="store_true")
    p_export.add_argument("--delimiter", default=",", help="Délimiteur CSV en écriture (défaut ',')")
    p_export.add_argument("--encoding", default="utf-8", help="Encodage CSV en écriture (défaut 'utf-8')")
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    path_for_error = getattr(args, "path", None)
    # A small reserve keeps a typed failure writable after a resource refusal.
    # It is released before allocating the error envelope; no data is retried.
    reserve = None
    memory_limit = None
    try:
        reserve = bytearray(256 * 1024)
        memory_limit = _apply_resource_limits()
        result = _COMMANDS[args.command](args)
        print(json.dumps(result, ensure_ascii=False, default=str))
        sys.exit(0 if result.get("ok") else 1)
    except MemoryError:
        reserve = None
        result = _err(args.command, path_for_error, "FILE_MEMORY_LIMIT",
            "Le traitement du document dépasse la mémoire disponible du moteur.")
        result['_worker_diagnostic'] = {'exception_type': 'MemoryError', 'memory_limit_bytes': memory_limit}
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)
    except CliError as exc:
        print(json.dumps(_err(args.command, path_for_error, exc.code, exc.message), ensure_ascii=False))
        sys.exit(1)
    except Exception as exc:
        result = _err(args.command, path_for_error, "INTERNAL", "Le moteur de documents a rencontré une erreur interne.")
        result['_worker_diagnostic'] = {'exception_type': type(exc).__name__, 'memory_limit_bytes': memory_limit}
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
