"""Operator-only, read-only connectivity checks through configured connectors.

No source service, database, ETL or model is started. Metadata-only connectors
remain usable and are explicitly excluded from SQL connectivity measurements.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat


def secret_values(path, names):
    reserved = {'home', 'codex_home', 'path', 'pythonpath', 'pythonhome', 'ld_preload', 'ld_library_path', 'shell'}
    if any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name)
           or name.lower() in reserved for name in names):
        raise ValueError('Invalid source credential variable')
    if path is None:
        return {}
    path = Path(path).absolute()
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 65536):
        raise ValueError('Private operator credentials required')
    values = json.loads(path.read_text())
    if not isinstance(values, dict):
        raise ValueError('Invalid operator credentials')
    selected = {name: values[name] for name in names if name in values}
    if any(not isinstance(value, str) or not value or '\x00' in value for value in selected.values()):
        raise ValueError('Invalid source credentials')
    return selected


@contextmanager
def source_environment(values):
    previous = {key: os.environ.get(key) for key in values}
    try:
        os.environ.update(values)
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def check_connectors(connectors):
    results = []
    for connector in connectors:
        if 'query' not in connector.capabilities:
            results.append({'source': connector.name, 'status': 'not_probed',
                            'reason': 'metadata_only_connector'})
            continue
        try:
            result = connector.query('SELECT 1 AS source_ready', limit=1)
            ready = (isinstance(result, dict) and result.get('rows') == [[1]]
                     and result.get('columns') == ['source_ready']
                     and result.get('truncated') is False)
        except Exception:
            # Never disclose libpq errors, connection strings or connector text.
            ready = False
        results.append({'source': connector.name, 'status': 'available' if ready else 'unavailable'})
    return {'ok': all(row['status'] != 'unavailable' for row in results),
            'sources': results, 'query_probes': sum(row['status'] != 'not_probed' for row in results),
            'scope': 'Connection and constant read only; business tables and ETL execution are not validated',
            'source_services_started': False, 'model_calls': 0}


def check(workspace, secrets=None, *, connector_registry=None):
    from harness.config import Config
    from harness.connectors import default_registry
    workspace = Path(workspace).resolve(strict=True)
    registry = connector_registry if connector_registry is not None else default_registry()
    config = Config.load(workspace / 'harness.toml',connector_registry=registry)
    names = {source['location'] for source in config.sources.values() if source.get('driver') == 'postgres'}
    values = secret_values(secrets, names)
    with source_environment(values):
        connectors = [registry.create(name, source, workspace) for name, source in config.sources.items()]
        return check_connectors(connectors)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--secrets', type=Path)
    args = parser.parse_args(argv)
    try:
        result = check(args.workspace, args.secrets)
    except Exception:
        result = {'ok': False, 'error': 'Source readiness check unavailable; inspect operator configuration.',
                  'source_services_started': False, 'model_calls': 0}
    print(json.dumps(result))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
