"""Read the demo's admitted catalogue evidence without collecting or changing state."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent))
import manager as deployment  # noqa: E402

SOURCES = ("bronze", "silver", "gold", "etl")


def pending(reason):
    return {"ready": False, "fresh_sources": 0, "total_sources": 4,
            "reason": reason, "sources": {name: False for name in SOURCES}}


def expected_configuration(base):
    # Exact pure signature used by CatalogOrchestrator; constructing that
    # service would create tables and is inappropriate for this reader.
    return hashlib.sha256(json.dumps({'sources': base.sources,
        'protected_sources': base.protected_sources}, sort_keys=True).encode()).hexdigest()


def readonly(path):
    path = deployment.safe_path(path)
    if not path.is_file():
        raise ValueError('Catalogue authority missing')
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    db.execute('BEGIN')
    return db


def backend_confirmed(instance):
    record = deployment.strict_json((instance.root / 'backend-process.json').read_bytes())
    identity = deployment.process_identity(record['pid'])
    if identity != record['identity'] or not isinstance(identity, dict):
        return None
    arguments = (Path('/proc') / str(record['pid']) / 'cmdline').read_bytes().split(b'\0')
    expected = [str(instance.python()), '-I', '-B', str(instance.payload / 'deployment/backend_runner.py'),
                str(instance.root), str(instance.server_path())]
    # Older admitted launchers used -I without -B. The PID receipt still binds
    # the exact historical command; it must select the currently active core.
    actual = [os.fsdecode(value) for value in arguments if value]
    if actual not in (expected, [value for value in expected if value != '-B']):
        return None
    return True


def read_status(root, *, now=None, require_backend=True):
    from harness.product.config import ProductConfig
    from harness.product.runtime_bridge import RuntimeBridge
    from harness.data.catalog_freshness import clock_freshness, policy_identity

    instance = deployment.DemoInstallation(root)
    if require_backend and not backend_confirmed(instance):
        return pending('backend_identity_unconfirmed')
    config = ProductConfig.load(instance.server_path())
    workspace = config.workspace(deployment.WORKSPACE_ID)
    if workspace is None or set(workspace.sources) != set(SOURCES):
        return pending('workspace_scope_unconfirmed')
    if config.persistence is not None and config.persistence.mode != 'sqlite':
        return pending('unsupported_demo_authority')
    if config.execution_role not in ('combined', 'worker') or config.catalog_refresh.interval_seconds <= 0:
        return pending('catalog_maintenance_disabled')
    policies = {policy.connector: policy for policy in config.catalog_refresh.policies
                if policy.workspace_id == workspace.id}
    if set(policies) != set(SOURCES):
        return pending('source_policy_missing')
    bridge = RuntimeBridge(config)
    base, _public, scope, _current = bridge.inspect_scope(workspace)
    expected_version = expected_configuration(base)
    db = readonly(config.state / 'product.sqlite3')
    try:
        admitted = db.execute('SELECT scope_hash FROM runtime_scopes WHERE workspace_id=? AND state_path=?',
                              (workspace.id, str(base.state))).fetchone()
        if admitted is None or admitted['scope_hash'] != scope:
            return pending('workspace_scope_unconfirmed')
        jobs = {row['connector']: dict(row) for row in db.execute(
            'SELECT * FROM catalog_refresh_jobs WHERE workspace_id=?', (workspace.id,))}
    finally:
        db.close()
    db = readonly(base.state / 'data/catalog.sqlite3')
    try:
        clocks = {row['key'].removeprefix('source-clock:'): deployment.strict_json(row['value'])
                  for row in db.execute("SELECT key,value FROM catalog_runtime_state WHERE key LIKE 'source-clock:%'")}
        version = db.execute("SELECT value FROM catalog_runtime_state WHERE key='configuration'").fetchone()
        snapshots = {name: db.execute('SELECT snapshot_id,receipt_json,complete FROM graph_snapshots WHERE connector=? '
                    'ORDER BY observed_at DESC,applied_at DESC,snapshot_id DESC LIMIT 1', (name,)).fetchone()
                     for name in SOURCES}
    finally:
        db.close()
    checked_at = time.time() if now is None else now
    sources = {}
    for name in SOURCES:
        job, clock = jobs.get(name, {}), clocks.get(name, {})
        proof = clock.get('maintenance_receipt') or {}
        expected_policy = policy_identity(policies[name])
        freshness, age = clock_freshness(clock, checked_at)
        attempt, success = job.get('last_attempt_at'), job.get('last_success_at')
        materialization_matches = True
        if base.sources[name]['driver'] == 'composite':
            producer = bridge.connector_registry.create(name, base.sources[name], base.workspace)
            expected_revision = producer.identity_contract.get('interpretation_revision')
            receipt = deployment.strict_json(snapshots[name]['receipt_json']) if snapshots[name] else {}
            materialization = receipt.get('materialization') or {}
            materialization_matches = bool(type(expected_revision) is int and expected_revision > 0
                and materialization.get('revision') == expected_revision
                and materialization.get('snapshot_id') == clock.get('published_snapshot_id')
                and materialization.get('artifact_sha256') == deployment.digest(
                    deployment.safe_path(policies[name].delivery_location)))
        sources[name] = bool(
            job.get('status') == 'idle' and job.get('error_code') is None
            and isinstance(attempt, (int, float)) and isinstance(success, (int, float))
            and 0 < attempt <= success <= checked_at and age is not None and checked_at-age <= success
            and freshness == 'fresh' and version is not None
            and clock.get('max_age_seconds') == policies[name].max_age_seconds
            and clock.get('configuration_version') == version['value'] == expected_version
            and job.get('policy_hash') == proof.get('policy_hash') == expected_policy
            and type(proof.get('generation')) is int and proof['generation'] == job.get('generation')
            and proof.get('workspace_id') == workspace.id and proof.get('connector') == name
            and proof.get('content_version') == clock.get('content_version') and bool(clock.get('content_version'))
            and snapshots[name] is not None and snapshots[name]['complete'] == 1
            and clock.get('published_snapshot_id') == snapshots[name]['snapshot_id']
            and clock.get('delivery_contract') == policies[name].delivery_contract
            and materialization_matches
            and (name != 'etl' or clock.get('delivery_origin_verified') is True
                 and isinstance(clock.get('delivery_expires_at'), str)))
    count = sum(sources.values())
    return {"ready": count == 4, "fresh_sources": count, "total_sources": 4,
            "reason": None if count == 4 else 'catalog_revalidation_pending', "sources": sources}


def main():
    try:
        result = read_status(sys.argv[1], require_backend='--prestart' not in sys.argv[2:])
    except Exception:
        # A missing authority, invalid scope or transient write never becomes
        # READY. Do not expose exception text containing operator configuration.
        result = pending('catalog_evidence_unavailable')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
