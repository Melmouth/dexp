"""Real quality measurements and metadata-only reports have different obligations."""
from copy import deepcopy

import pytest

from harness.clients.proofs import substantive
from harness.compat.semantics import for_name
from harness.core.observations import claim_available


@pytest.mark.parametrize('tool', ['quality_score', 'quality_overview'])
def test_quality_contract_can_report_actual_measurements_without_crediting_an_unmeasured_report(tool):
    semantic = for_name(tool)
    assert semantic.role == 'measurement' and 'quality' in semantic.supports
    data = {'format': 'tool_result', 'schema_version': 1, 'tool': tool,
        'family': 'quality', 'status': 'completed', 'data': {'reports': []}, 'blocks': [],
        'meta': {'executed': False, 'coverage': {}, 'scope': {}, 'limitations': [],
            'claim_availability': {'schema_version': 1, 'claims': {'observation': False}}}}
    result = {'ok': True, 'data': data}
    assert substantive('legacy.' + tool, {}, result) is False
    assert claim_available(data, 'quality') is False
    measured = deepcopy(result)
    measured['data']['meta']['executed'] = True
    measured['data']['meta']['claim_availability']['claims'] = {'observation': True, 'quality': True}
    measured['data']['blocks'] = [{'index': 0, 'label': 'verified', 'status': 'completed',
        'columns': ['complete'], 'rows': [[2]], 'total': 1, 'truncated': False}]
    assert substantive('legacy.' + tool, {}, measured) is True
    assert claim_available(measured['data'], 'quality') is True
