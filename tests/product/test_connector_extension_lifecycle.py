"""A trusted extension survives managed workspaces and offline operator procedures."""
from datetime import datetime, timezone
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

from harness.config import Config
from harness.graph import GraphSnapshot, Node, Provenance
from harness.persistence.backup import backup_sqlite_product
from harness.product.admin_service import AdminService
from harness.product.auth import Principal
from harness.product.config import ProductConfig, Workspace
from harness.product.runtime_bridge import RuntimeBridge
from harness.product.store import ProductStore
from harness.product.workspace_resolution import resolve_workspace
from harness.product_admin import initialize_catalog
from harness.product_cli import main


def test_custom_template_creation_reopening_initialization_and_backup_use_one_registry(tmp_path):
    example = Path(__file__).resolve().parents[2] / 'product/connectors/trusted_backend.py'
    registry = runpy.run_path(str(example))['trusted_registry']()
    operator = 'a' * 64
    directory = tmp_path / 'template'
    directory.mkdir()
    export = directory / 'graph.json'
    export.write_text(GraphSnapshot('records', 'fixture-v1', datetime.now(timezone.utc).isoformat(), (
        Node('data://records/main/items', 'dataset', 'items', 'main',
             {'columns': [{'name': 'id', 'type': 'integer'}]}, Provenance('fixture:extension', 'declared')),
    ), ()).canonical_json())
    path = directory / 'harness.toml'
    path.write_text('[harness]\nstate="state"\ncompatibility=true\ngrants=["read","legacy","data.write"]\n'
                    '[sources.records]\ndriver="canonical_export"\nlocation="graph.json"\n')
    workspace = Workspace('template', config_path=path, sources=('records',), managed=True,
                          owner_users=(operator,), exposed_root=directory / 'public')
    config = ProductConfig(tmp_path / 'product', issuer='https://identity.example.invalid', workspaces=(workspace,))
    store = ProductStore(config.state)
    store.ensure_workspace('template', config.tenant_id, operator, sources=('records',))
    principal = Principal(operator, operator, config.issuer, 'operator', ('operators',), 100, 9999999999)
    auth = SimpleNamespace(is_operator=lambda _: True, can_access=lambda *_: False)
    admin = AdminService(store, config, auth, connector_registry=registry)
    admin.observe(principal)
    try:
        with store.read_db() as db:
            revision = db.execute('SELECT revision FROM authz_meta WHERE id=1').fetchone()[0]
        admin.mutate(principal, 'workspace', 'created', {'label': 'Created', 'template_workspace_id': 'template',
            'sources': ['records'], 'connections': [], 'owner_user_id': operator,
            'expected_revision': revision, 'idempotency_key': 'create-custom'})
        created = admin.workspace('created')
        loaded = Config.load(created.config_path, connector_registry=registry)
        assert loaded.sources['records']['location'] == str(export.resolve())
        assert resolve_workspace(config, store, 'created', connector_registry=registry).config_path == created.config_path
    finally:
        store.close()
    server = tmp_path / 'server.json'
    server.write_text(json.dumps({'state': str(config.state), 'issuer': config.issuer,
        'audience': 'fixture', 'jwks_url': 'https://identity.example.invalid/jwks', 'workspaces': [{
            'id': 'template', 'config_path': str(path), 'sources': ['records'], 'managed': True,
            'owner_users': [operator], 'exposed_root': str(workspace.exposed_root)}]}))
    assert main(['doctor', '--config', str(server)], connector_registry=registry) == 0
    assert main(['migrate-state', '--config', str(server)], connector_registry=registry) == 0
    for workspace_id in ('template', 'created'):
        assert initialize_catalog(server, workspace_id, confirm_source_access=True,
                                  connector_registry=registry)['initialized']
    config = ProductConfig.load(server)
    store = ProductStore(config.state)
    bridge = RuntimeBridge(config, store, connector_registry=registry)
    try:
        reopened = resolve_workspace(config, store, 'created', connector_registry=registry)
        runtime = bridge.runtime(reopened)
        result = runtime.call('data.search', {'query': 'items'})
        assert result.ok and result.data['matches']
    finally:
        bridge.close()
        store.close()
    archive = backup_sqlite_product(config, tmp_path / 'backup', quiescent=True, connector_registry=registry)
    assert archive['status'] == 'backed_up' and archive['managed_workspaces'] == 1
