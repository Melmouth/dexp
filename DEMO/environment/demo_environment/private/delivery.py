"""Durable operator journal joining a SQL generation to its metadata delivery."""
import json
import os
from pathlib import Path
import tempfile

from ..settings import canonical


def sync_directory(path):
    descriptor=os.open(path,os.O_DIRECTORY)
    try:os.fsync(descriptor)
    finally:os.close(descriptor)


def sync_file(path):
    with Path(path).open('rb') as stream:os.fsync(stream.fileno())


def save(settings,value):
    path=settings.state/'pending-publication.json'
    settings.state.mkdir(parents=True,exist_ok=True,mode=0o700)
    with tempfile.NamedTemporaryFile(mode='w',dir=settings.state,prefix='.pending-publication-',delete=False) as stream:
        temporary=Path(stream.name)
        try:
            stream.write(canonical(value));stream.flush();os.fsync(stream.fileno())
            temporary.replace(path);sync_directory(settings.state)
        finally:temporary.unlink(missing_ok=True)


def load(settings):
    path=settings.state/'pending-publication.json'
    return json.loads(path.read_text()) if path.is_file() else None


def clear(settings):
    (settings.state/'pending-publication.json').unlink(missing_ok=True)
    sync_directory(settings.state)


def activate(settings,staging):
    for source in sorted(staging.rglob('*')):
        if source.is_file():
            sync_file(source)
            target=settings.exports/source.relative_to(staging)
            target.parent.mkdir(parents=True,exist_ok=True)
            os.replace(source,target);sync_directory(target.parent)
