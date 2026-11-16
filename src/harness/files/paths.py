"""Explicit workspace path conventions and collision-safe atomic publication."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import mkstemp

from .errors import CliError

INPUT_DIR_NAME = "input"
OUTPUT_DIR_NAME = "output"


class PathError(CliError):
    def __init__(self, message):
        super().__init__("INVALID_OPERATION", message)


def repo_root() -> Path:
    """Workers receive an explicit workspace; standalone callers use their cwd."""
    return Path(os.environ.get("HARNESS_REPO_ROOT") or Path.cwd()).resolve()


def resolve_path(raw_path, *, must_exist, prefer_dir, root=None):
    path = Path(raw_path)
    if ".." in path.parts:
        raise PathError(f"chemin relatif avec '..' refusé : {raw_path}")
    if path.is_absolute():
        return path
    workspace = Path(root).resolve() if root is not None else repo_root()
    direct = workspace / path
    if len(path.parts) > 1 or must_exist and direct.exists():
        return direct
    return workspace / prefer_dir / path


def resolve_write_path(raw_path, *, root=None):
    path = Path(raw_path)
    if ".." in path.parts:
        raise PathError(f"chemin relatif avec '..' refusé : {raw_path}")
    if path.is_absolute():
        return path
    workspace = Path(root).resolve() if root is not None else repo_root()
    direct = workspace / path
    if direct.exists():
        return direct
    input_path = workspace / INPUT_DIR_NAME / path
    if input_path.exists():
        return input_path
    return direct if len(path.parts) > 1 else workspace / OUTPUT_DIR_NAME / path


def atomic_write(target: Path, write_fn) -> None:
    """Publish a complete same-filesystem result, without shared temporary names."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        write_fn(temporary)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
