"""Qualify connector templates through an installed interpreter and CLI only."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess


_INSTALLED = r"""
from pathlib import Path
import harness, sys
if not Path(harness.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
    raise RuntimeError('Connector qualification imported an uninstalled checkout')
"""
_FIXTURES = (
    _INSTALLED
    + r"""
from datetime import datetime, timezone
from importlib.metadata import version
import json, sqlite3
from harness.graph import GraphSnapshot, Node, Provenance
root = Path(sys.argv[1])
with sqlite3.connect(root/'source.sqlite3') as db:
    db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, value INTEGER)')
    db.executemany('INSERT INTO records VALUES(?,?)', [(1,42),(2,13)])
for name, producer in [('metadata.json','data'), ('combined.json','flow')]:
    snapshot = GraphSnapshot(producer, 'qualification', datetime.now(timezone.utc).isoformat(), (
        Node('data://data/main/records', 'dataset', 'records', 'main',
             {'columns':[{'name':'id','type':'integer'},{'name':'value','type':'integer'}]},
             Provenance('fixture:installed-connector-recipe', 'declared')),
    ), ())
    (root/name).write_text(snapshot.canonical_json())
print(json.dumps({'created':True, 'product_version':version('data-harness')}))
"""
)
_VERIFY = (
    _INSTALLED
    + r"""
import json
from harness.config import Config
from harness.product.config import ProductConfig
from harness.product.runtime_bridge import RuntimeBridge
config = ProductConfig.load(Path(sys.argv[1]))
workspace = config.workspace('business')
base = Config.load(workspace.config_path)
if not base.compatibility or base.bootstrap_catalog or base.authorization.mode != 'required':
    raise RuntimeError('Prepared connector configuration changed its admission contract')
bridge = RuntimeBridge(config)
try:
    runtime = bridge.runtime(workspace)
    search = runtime.call('data.search', {'query':'records'})
    if not search.ok or not any(item.get('resource') == 'data://data/main/records'
                               for item in search.data.get('matches', ())):
        raise RuntimeError('Installed connector catalogue is unavailable')
    result = runtime.call('data.query', {'source':'data','sql':'SELECT value FROM records ORDER BY id'})
    metadata_only = sys.argv[2] == 'snapshot'
    if metadata_only:
        if result.ok or result.error.code != 'invalid_data_request':
            raise RuntimeError('Metadata-only source incorrectly admitted SQL measurement')
    elif not result.ok or result.data['rows'] != [[42],[13]]:
        raise RuntimeError('Installed SQL connector returned an unexpected measurement')
finally:
    bridge.close()
print(json.dumps({'catalogue':'passed', 'sql':'unsupported_verified' if metadata_only else 'passed',
                  'configured_sources':len(base.sources)}))
"""
)


def _run(command, environment):
    result = subprocess.run(
        [str(part) for part in command],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=120,
    )
    if result.returncode or len(result.stdout) > 64_000:
        raise RuntimeError("Installed connector qualification command failed")
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise RuntimeError("Installed connector qualification returned an invalid report")
    return value


def qualify_installed_connectors(prefix, root, environment, *, expected_version):
    """Create disposable fixtures; prepare, admit and query them using the wheel."""
    prefix, root = Path(prefix), Path(root)
    root.mkdir(mode=0o700)
    pointer = json.loads((prefix / "runtime/current.json").read_text())
    relative = Path(pointer["python"])
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Invalid installed interpreter path")
    python = prefix / "runtime" / relative
    launcher = prefix / "runtime/bin/harness-product"
    fixtures = root / "fixtures"
    fixtures.mkdir(mode=0o700)
    prepared_fixtures = _run([python, "-I", "-c", _FIXTURES, fixtures], environment)
    if prepared_fixtures.get("product_version") != expected_version:
        raise RuntimeError("Installed connector package differs from the admitted product version")
    sources = [fixtures / name for name in ("source.sqlite3", "metadata.json", "combined.json")]
    initial = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}
    results = {}
    for template in ("sqlite", "snapshot", "sqlite-snapshot"):
        target = root / template
        source = fixtures / ("metadata.json" if template == "snapshot" else "source.sqlite3")
        command = [
            launcher,
            "prepare-workspace",
            "--template",
            template,
            "--source",
            source,
            "--output",
            target,
        ]
        if template == "sqlite-snapshot":
            command.extend(["--metadata-source", fixtures / "combined.json"])
        prepared = _run(command, environment)
        if (
            not prepared.get("prepared")
            or prepared.get("sources_created") is not False
            or prepared.get("sources_collected") is not False
            or prepared.get("models_called") != 0
            or (target / "state").exists()
        ):
            raise RuntimeError("Preparation did not preserve its configuration-only contract")
        server = root / (template + ".json")
        server.write_text(
            json.dumps(
                {
                    "state": str(root / (template + "-product-state")),
                    "issuer": "https://identity.qualification.invalid",
                    "audience": "installed-connectors",
                    "jwks_url": "https://identity.qualification.invalid/jwks",
                    "workspaces": [json.loads((target / "workspace.json").read_text())],
                }
            )
        )
        server.chmod(0o600)
        admitted = _run(
            [
                launcher,
                "initialize-catalog",
                "--config",
                server,
                "--workspace-id",
                "business",
                "--confirm-source-access",
            ],
            environment,
        )
        if (
            not admitted.get("initialized")
            or admitted.get("models_called") != 0
            or admitted.get("source_services_started") is not False
        ):
            raise RuntimeError("Installed connector catalogue admission failed")
        results[template] = _run([python, "-I", "-c", _VERIFY, server, template], environment)
    final = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}
    if initial != final:
        raise RuntimeError("Installed connector recipe changed a synthetic source")
    return {
        "product_version": expected_version,
        "status": "passed",
        "execution": "installed_interpreter_and_cli",
        "templates": results,
        "synthetic_source_hashes_preserved": True,
        "customer_sources_contacted": False,
        "source_services_started": False,
        "paid_model_requests": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--product-version", required=True)
    args = parser.parse_args(argv)
    import os

    result = qualify_installed_connectors(
        args.prefix, args.root, dict(os.environ), expected_version=args.product_version
    )
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    args.output.chmod(0o600)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
