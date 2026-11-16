"""Large methodological receipts remain whole; only model delivery is excerpted."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from harness.context.results import install_result_delivery
from harness.core import Capability, Registry, Result, Runtime, StoreError
from harness.product.methodology_limits import encoded_size
from harness.product.tool_methodology import enrich

from test_methodology_observations import buyer_system  # noqa: F401
from test_tool_methodology import base_system, system  # noqa: F401


def test_large_observed_review_is_retained_before_token_bounded_delivery(buyer_system, tmp_path):
    authority, _, data, binding, operations = buyer_system
    snapshot = data.graph_store.get_snapshot('business', 'methodology-fixture').to_dict()
    snapshot['snapshot_id'] = 'large-retained-operation'
    snapshot['observed_at'] = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
    literal = 'q' * 35000
    for node in snapshot['nodes']:
        if node['id'].endswith('/operations/purchases'):
            node['properties']['expression'] += f" WHERE '{literal}'='{literal}'"
    data.ingest(snapshot)
    registry = Registry()
    for name in ('validate_join', 'profile_table', 'km_list', 'doc_lookup', 'etl_inspect_processor'):
        registry.register(Capability('legacy.' + name, 'Local fixture capability', lambda args, ctx: None,
            permission='legacy'))
    calls = []
    def handler(arguments, context):
        calls.append(arguments)
        return enrich(authority, {**binding, 'current_user_request': 'Analyse les exclusions du flux.'},
            'legacy.etl_get_sql', arguments,
            Result(data={'expressions': [{'operation_id': operation} for operation in operations]}), context)
    registry.register(Capability('legacy.etl_get_sql', 'Observed SQL', handler, permission='legacy'))
    runtime = Runtime(registry, tmp_path / 'large-runtime.db', grants={'legacy'},
        max_result_bytes=32000, max_stored_result_bytes=4_000_000)
    runtime.data_service = data
    authority.bridge.runtime = lambda workspace: runtime
    delivery = install_result_delivery(runtime, budget=lambda: 8192)
    arguments = {'table': 'data://business/main/f_purchase_order_item'}
    try:
        raw = runtime.call('legacy.etl_get_sql', arguments)
        assert raw.ok and raw.delivery['mode'] == 'stored'
        receipt = deepcopy(runtime.store.get_call(raw.call_id))
        review = receipt['result']['methodology']['review']
        assert encoded_size(review) > 160000
        assert len(review['relations']) == 4
        assert not review.get('deferred_count')
        assert review.get('status') not in {'partial', 'deferred'}
        assert len(review['population_scopes']) == 2
        response = delivery.project('legacy.etl_get_sql', arguments, raw)
        assert response.ok and response.delivery['complete'] is False
        assert delivery._wire_count(response.to_dict()).value <= 8192
        page = delivery.read({'result_id': raw.call_id,
            'path': '/methodology/review/relations/0/definition'})
        assert page['content'] == review['relations'][0]['definition'] and page['complete']
        assert page['source_reexecuted'] is False and len(calls) == 1
        assert runtime.store.get_call(raw.call_id) == receipt
        runtime.grants = frozenset()
        with pytest.raises(StoreError) as refused:
            delivery.read({'result_id': raw.call_id, 'path': '/methodology/review/relations/0/definition'})
        assert refused.value.code == 'permission_denied' and len(calls) == 1
    finally:
        runtime.store.close()
