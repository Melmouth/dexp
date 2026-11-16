"""Reviewed backend extension example; execute only as trusted operator code.

Example source configuration:
    [sources.flow]
    driver = "canonical_export"
    location = "/srv/exports/graph.json"

The graph's connector must equal "flow". The extension reads only on explicit
initialization/refresh. Run this wrapper with the same harness-product arguments
for doctor, initialize-catalog, serve and operator maintenance.
"""
from pathlib import Path

from harness.connectors import MetadataSnapshotConnector, default_registry
from harness.connectors.contracts import file_delivery_settings, resolve_local_settings
from harness.product_cli import main


class CanonicalExport(MetadataSnapshotConnector):
    @property
    def identity_contract(self):
        return {'format': 'canonical-graph-v1', 'path': str(self.path.resolve())}


def validate(name, settings):
    if set(settings) != {'driver', 'location'} or not isinstance(settings['location'], str):
        raise ValueError('canonical_export requires a local location')
    if not settings['location'].strip() or '://' in settings['location'] or '\x00' in settings['location']:
        raise ValueError('canonical_export location must be a local nonempty path')


def factory(name, settings, workspace):
    location = Path(settings['location'])
    return CanonicalExport(name, location if location.is_absolute() else workspace / location)


def trusted_registry():
    registry = default_registry()
    registry.register('canonical_export', factory, validate_settings=validate,
        delivery_settings=file_delivery_settings,
        resolve_settings=lambda settings, workspace: resolve_local_settings(settings, workspace, ('location',)))
    registry.set_collector_factory(trusted_registry)
    return registry


if __name__ == '__main__':
    raise SystemExit(main(connector_registry=trusted_registry()))
