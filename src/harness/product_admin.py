"""Explicit, bounded local operator procedures, separate from model capabilities."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from harness.core.authorization import ActionContext
from harness.product_release import ProductReleaseError


def initialize_catalog(config_path: Path, workspace_id: str, *, confirm_source_access: bool = False,
                       idempotency_key: str | None = None, connector_registry=None) -> dict:
    if not confirm_source_access:
        raise ProductReleaseError('Explicit source-access confirmation is required')
    if idempotency_key is not None and (not isinstance(idempotency_key,str) or not 1<=len(idempotency_key)<=256):
        raise ProductReleaseError('Invalid operator retry key')
    from harness.config import Config
    from harness.product.config import ProductConfig
    from harness.product.providers import ProviderManager
    from harness.product.runtime_bridge import RuntimeBridge
    from harness.product.store import ProductStore
    if connector_registry is None:
        from harness.connectors import default_registry
        connector_registry=default_registry()
    config = ProductConfig.load(config_path)
    workspace = config.workspace(workspace_id)
    settings=config.persistence.scoped(config.tenant_id) if config.persistence else None
    store=None
    if workspace is None:
        from harness.product.workspace_resolution import resolve_workspace
        store=ProductStore(config.state,persistence=settings)
        try:workspace=resolve_workspace(config,store,workspace_id,connector_registry=connector_registry)
        except BaseException:store.close();raise
    if not workspace or not workspace.config_path or not config.issuer:
        if store:store.close()
        raise ProductReleaseError('Configure the workspace and stable enterprise issuer before initialization')
    try:base = Config.load(workspace.config_path,connector_registry=connector_registry)
    except BaseException:
        if store:store.close()
        raise
    if not base.sources or 'data.write' not in base.grants:
        if store:store.close()
        raise ProductReleaseError('Configure sources and operator data.write permission before initialization')
    key = idempotency_key or 'operator-catalog-' + uuid4().hex
    # Exclusive product ownership requires maintenance; an active server cannot
    # race this first admission or source namespace sealing.
    store = store or ProductStore(config.state,persistence=settings)
    bridge = None
    runtime = None
    run = None
    try:
        provider_manager = ProviderManager.from_file(config.provider_config) if config.provider_config else None
        private = [provider_manager.workers_root] if provider_manager and provider_manager.workers_root else []
        bridge = RuntimeBridge(config, store, private_roots=private,connector_registry=connector_registry)
        operator_workspace = replace(workspace, capabilities=tuple(dict.fromkeys((*workspace.capabilities,'data.write'))))
        runtime = bridge.runtime(operator_workspace)
        caller = ActionContext('local-operator', key)
        run = runtime.create_run('Initialize source metadata after explicit local operator approval')
        proposal = runtime.authorization_request('catalog.refresh', {}, idempotency_key=key, action_context=caller)
        if proposal:
            runtime.authorize_action('catalog.refresh', {}, idempotency_key=key, action_context=caller,
                                     approved_by=caller.actor_id, expected_action_fingerprint=proposal.scope_hash)
        refreshed = runtime.call('catalog.refresh', {}, run_id=run, idempotency_key=key, action_context=caller)
        if not refreshed.ok:
            raise ProductReleaseError('Catalog initialization failed; previous metadata and failure evidence were preserved')
        status = runtime.call('catalog.status', {}, run_id=run)
        from harness.data.orchestration import _ready
        if not status.ok or not _ready(status.data):
            raise ProductReleaseError('Catalog initialization did not produce a complete admitted catalog')
        return {'initialized':True, 'workspace_id':workspace_id, 'catalog':status.data,
                'sources_contacted':True, 'models_called':0, 'source_services_started':False,
                'business_permissions_changed':False, 'replayed':refreshed.replayed}
    finally:
        if runtime and run:
            runtime.complete(run)
        if bridge:
            bridge.close()
        store.close()
