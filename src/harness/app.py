"""Composition root: configuration selects plugins; the runtime knows no domain."""
from pathlib import Path
from harness.config import Config
from harness.core import Registry, Runtime
from harness.data import DataService, Source
from harness.plugins.repository import register as register_repository
from harness.plugins.evidence import register as register_evidence


def create_app(config: Config, *, legacy: bool = False, connector_registry=None,
               public_workspace: Path | None = None) -> Runtime:
    """Compose trusted connector factories without discovering external sources.

    Pass the registry used by ``Config.load`` when the application adds kinds.
    No plugin module is selected or imported from the configuration file.
    ``public_workspace`` restricts file capabilities independently of the original
    configuration root used to resolve connector paths. Only trusted composition
    code selects it; it is never an argument of a model tool.
    """
    if connector_registry is None:
        from harness.connectors import default_registry
        connector_registry = default_registry()
    from harness.persistence import register_tree
    register_tree(config.state, config.persistence)
    registry = Registry()
    public_root = Path(public_workspace).resolve() if public_workspace is not None else config.workspace
    from harness.access import SourceAccessPolicy, validate_protected_sources
    from harness.quality_monitoring import validate_quality_monitoring
    access = SourceAccessPolicy(validate_protected_sources(config.protected_sources, config.sources, config.workspace))
    monitoring = validate_quality_monitoring(config.quality_monitoring, config.sources)
    register_repository(registry, public_root)
    register_evidence(registry, policy=config.assessment)
    connectors = [connector_registry.create(name, settings, config.workspace)
                  for name, settings in config.sources.items()]
    data = DataService(config.state / 'data', connectors=connectors, access_policy=access)
    data.register(registry)
    from harness.data.orchestration import CatalogOrchestrator
    catalog = CatalogOrchestrator(data, config.sources)
    catalog.register(registry)
    legacy_bridge = None
    if legacy or config.compatibility:
        from harness.compat import LegacyBridge
        sources = [getattr(connector, 'source', None) for connector in connectors]
        mappings = {source.name: source.location for source in sources
                    if isinstance(source, Source) and source.driver == 'postgres'}
        legacy_bridge = LegacyBridge(public_root, mappings, state_path=config.state / 'legacy',
                                     data_service=data, catalog_orchestrator=catalog, access_policy=access,
                                     quality_monitoring=monitoring, ranking_policy=config.search_ranking)
        legacy_bridge.register(registry)
    elif access.protected_sources:
        access.register(registry)
    from harness.assessment.collectors import fact_references
    from harness.results import bind_registry
    registry = bind_registry(registry)
    runtime = Runtime(registry, config.state / 'runtime.db', grants=config.grants,
                   max_calls=config.max_calls, authorization=config.authorization, result_metadata=fact_references,
                   max_result_bytes=config.result_storage['inline_max_bytes'],
                   max_stored_result_bytes=config.result_storage['stored_max_bytes'])

    runtime.source_access_policy = access
    runtime.data_service = data
    runtime.legacy_bridge = legacy_bridge
    return runtime
