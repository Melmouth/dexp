"""An exact operation read must not depend on an unrelated source's availability."""
from datetime import datetime, timezone

import pytest

from harness.compat import LegacyBridge
from harness.core import Registry, Runtime
from harness.data import DataService
from harness.graph import SIGNAL_KEY, GraphSnapshot, Node, Provenance


class Source:
    capabilities = frozenset({'discover', 'observe'})

    def __init__(self, name, identifier=None):
        self.name = name
        self.identifier = identifier or 'etl://' + name + '/operation'
        self.calls = 0
        self.fail = False

    def snapshot(self, observed, identity):
        node = Node(self.identifier, 'operation', 'normalize', properties={SIGNAL_KEY: {
            'version': 1, 'operation': {'kind': 'transformation'},
            'execution': {'state': 'running', 'origin': 'live', 'observed_at': observed}}},
            provenance=Provenance('fixture:public-operation'))
        return GraphSnapshot(self.name, identity, observed, (node,), ())

    def discover(self):
        return self.snapshot('2020-01-01T00:00:00Z', 'recorded')

    def observe(self):
        self.calls += 1
        if self.fail:
            raise OSError('unavailable')
        return self.snapshot(datetime.now(timezone.utc).isoformat(), 'fresh-' + str(self.calls))


def setup(tmp_path, *, shared=False):
    first = Source('first')
    second = Source('second', first.identifier if shared else None)
    service = DataService(tmp_path / 'catalog', connectors=[first, second])
    for source in (first, second):
        service.ingest(source.discover().to_dict())
    registry = Registry()
    LegacyBridge(tmp_path / 'public', data_service=service).register(registry)
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3', grants=('legacy',))
    second.fail = True
    return first, second, runtime


def test_exact_operation_inspection_does_not_read_an_unrelated_offline_source(tmp_path):
    first, second, runtime = setup(tmp_path)
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': first.identifier})
        assert result.ok, result.to_dict()
        assert result.data['is_live'] is True
        assert first.calls == 1 and second.calls == 0
        assert result.data['observation_scope']['not_refreshed'] == [{
            'connector': 'second', 'reason': 'outside_requested_operation_scope'}]
    finally:
        runtime.store.close()


def test_a_shared_operation_still_requires_every_contributing_observer(tmp_path):
    first, second, runtime = setup(tmp_path, shared=True)
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': first.identifier})
        assert not result.ok and result.error.code == 'source_observation_failed'
        assert first.calls == second.calls == 1
    finally:
        runtime.store.close()


def test_an_alias_does_not_choose_one_producer_and_hide_an_unavailable_other_source(tmp_path):
    first, second, runtime = setup(tmp_path)
    try:
        result = runtime.call('legacy.etl_inspect_processor', {'processor_id': 'normalize'})
        assert not result.ok and result.error.code == 'source_observation_failed'
        assert first.calls == second.calls == 1
    finally:
        runtime.store.close()


@pytest.mark.parametrize(('name', 'arguments'), [
    ('etl_lineage', {'table': 'orders'}),
    ('etl_impact', {'table': 'orders'}),
    ('etl_search', {'query': 'orders'}),
    ('etl_inspect_flow', {'process_group': 'flow'}),
    ('etl_flow_status', {}),
    ('etl_get_sql', {'table': 'orders'}),
    ('etl_inspect_processor', {'processor_id': 'operation'}),
    ('etl_search_sql', {'pattern': 'orders'}),
    ('etl_trace_column', {'table': 'orders', 'column': 'id'}),
    ('etl_trace_data', {'table': 'orders'}),
    ('etl_snapshot_info', {}),
    ('etl_refresh_snapshot', {}),
])
def test_uncomposed_compatibility_never_launches_a_retained_application_driver(tmp_path, monkeypatch, name, arguments):
    import subprocess

    def no_worker(*args, **kwargs):
        raise AssertionError('An ETL read must use registered connectors, never a legacy source worker')

    monkeypatch.setattr(subprocess, 'Popen', no_worker)
    bridge = LegacyBridge(tmp_path)
    result = bridge.call(name, arguments, grants=('legacy', 'legacy.write'), idempotency_key='read-scope')
    assert not result.ok and result.error.code == 'connector_runtime_required'
