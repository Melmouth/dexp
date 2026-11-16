"""Publish closed metadata artifacts after a successful source publication.

Standard library only: the source ETL does not install or execute Data Explorer.
Only native artifacts and recorded transfer metadata are read. The operator
mounts the resulting bundle/receipt, never this program, in the product.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile


MAX_BYTES = 32 * 1024 * 1024


def _read(path):
    with Path(path).open("rb") as stream:
        payload = stream.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("Metadata artifact exceeds 32 MiB")
    return payload


def _atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(payload) > MAX_BYTES:
        raise ValueError("Metadata bundle exceeds 32 MiB")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".metadata-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return hashlib.sha256(payload).hexdigest()


def export_metadata(*, silver_manifest, gold_manifest, transfers, output,
                    semantic_model=None, silver_run_results=None, gold_run_results=None,
                    observed_at=None, receipt=None, expires_seconds=3600):
    """Assemble authentic outputs; mapping never rewrites compiled SQL schemas."""
    components = []
    def add(identity, settings, artifacts):
        records = {}
        for key, value in artifacts.items():
            raw = _read(value)
            records[key] = {"text": raw.decode("utf-8"), "sha256": hashlib.sha256(raw).hexdigest()}
        components.append({"id": identity, "settings": settings, "artifacts": records})
    mappings = [{"database": source, "schema": schema, "source": source} for source, schemas in (
        ("bronze", ("bronze",)), ("silver", ("landing", "staging", "silver")),
        ("gold", ("integration", "gold_build", "pbi_schema", "exposure_schema"))) for schema in schemas]
    for identity, manifest, runs in (("silver", silver_manifest, silver_run_results),
                                      ("gold", gold_manifest, gold_run_results)):
        add(identity, {"driver": "dbt", "mappings": mappings, "include_sql": True,
                       "extract_relations": True, "sql_dialect": "postgres"},
            {"location": manifest, **({"run_results": runs} if runs else {})})
    add("transfers", {"driver": "snapshot"}, {"location": transfers})
    model = semantic_model or Path(__file__).parent / "Procurement.SemanticModel" / "model.bim"
    add("semantic", {"driver": "powerbi", "include_code": True,
                     "mappings": [{"database": "gold", "schema": "pbi_schema", "source": "gold"}]},
        {"location": model})
    now = datetime.now(timezone.utc)
    exported = datetime.fromisoformat(observed_at.replace("Z", "+00:00")) if observed_at else now
    if exported.tzinfo is None:
        raise ValueError("Metadata observed_at needs a timezone")
    digest = _atomic(output, {"format": "harness-metadata-bundle-1", "observed_at": exported.isoformat(),
                              "components": components})
    receipt = Path(receipt) if receipt else Path(output).with_name("metadata.receipt.json")
    _atomic(receipt, {"schema_version": 1, "head_checked_at": now.isoformat(),
                     "expires_at": (now + timedelta(seconds=expires_seconds)).isoformat(),
                     "artifacts": {Path(output).name: digest}})
    return {"bundle": str(output), "sha256": digest, "receipt": str(receipt), "components": len(components)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("silver-manifest", "gold-manifest", "transfers", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("semantic-model", "silver-run-results", "gold-run-results", "receipt"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--observed-at")
    parser.add_argument("--expires-seconds", type=int, default=3600)
    args = vars(parser.parse_args())
    if not 60 <= args["expires_seconds"] <= 86400:
        parser.error("expires-seconds must be between 60 and 86400")
    print(json.dumps(export_metadata(**args), ensure_ascii=False))


if __name__ == "__main__":
    main()
