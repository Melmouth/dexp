"""Public interchange schemas describe the typed opt-in without breaking graphv1."""
from copy import deepcopy
import json
from pathlib import Path

import jsonschema
import pytest

from harness.graph import SIGNAL_KEY, GraphSnapshot, Node, Provenance, validate_signal
from harness.graph.signals import EXECUTION_STATES, VALIDATION_STATES


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / 'src/harness/graph/schema-v1.json').read_text())
SIGNAL = json.loads((ROOT / 'src/harness/graph/signal-v1.json').read_text())


def frame():
    return GraphSnapshot('workflow', 'one', '2026-01-01T00:00:00Z',
        (Node('etl://workflow/step', 'operation', 'step', properties={SIGNAL_KEY: {
            'version': 1, 'operation': {'kind': 'transformation'},
            'execution': {'state': 'running', 'origin': 'artifact', 'observed_at': '2026-01-01T00:00:00Z',
                'metrics': [{'name': 'records_out', 'value': 0, 'unit': 'count', 'scope': 'self'}]},
            'coverage': {'complete': False, 'omitted': [], 'unsupported': ['dynamic_attribute']}}},
            provenance=Provenance('fixture:workflow')),), ()).to_dict()


def test_graph_and_signal_schemas_are_self_contained_and_match_the_public_state_vocabulary():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    jsonschema.Draft202012Validator.check_schema(SIGNAL)
    assert set(SIGNAL['properties']['execution']['properties']['state']['enum']) == EXECUTION_STATES
    assert set(SIGNAL['properties']['operation']['properties']['validation']['properties']['status']['enum']) == VALIDATION_STATES
    payload = frame()
    jsonschema.validate(payload, SCHEMA, format_checker=jsonschema.FormatChecker())
    signal = payload['nodes'][0]['properties'][SIGNAL_KEY]
    jsonschema.validate(signal, SIGNAL, format_checker=jsonschema.FormatChecker())
    assert validate_signal(signal)['coverage']['unsupported'] == ['dynamic_attribute']
    assert GraphSnapshot.from_dict(payload).to_dict() == payload


@pytest.mark.parametrize('change', [
    lambda s: s.update(version=2),
    lambda s: s.update(version=True),
    lambda s: s.update(unrecognized_semantic='must not disappear'),
    lambda s: s['execution'].update(is_live=True),
    lambda s: s['execution'].update(state='RUNNING'),
    lambda s: s['execution']['metrics'][0].update(value=-1),
    lambda s: s['execution']['metrics'][0].update(unit=7),
    lambda s: s['coverage'].update(complete='yes'),
])
def test_invalid_declared_signals_fail_at_both_structural_and_application_boundaries(change):
    payload = deepcopy(frame())
    change(payload['nodes'][0]['properties'][SIGNAL_KEY])
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(payload, SCHEMA)
    with pytest.raises(ValueError):
        GraphSnapshot.from_dict(payload)


def test_opaque_legacy_properties_are_not_reinterpreted_as_multi_expression_signals():
    payload = frame()
    payload['nodes'][0]['properties'] = {'expressions': 'legacy free-form producer attribute'}
    jsonschema.validate(payload, SCHEMA)
    assert GraphSnapshot.from_dict(payload).nodes[0].properties['expressions'].startswith('legacy')
    payload['nodes'][0]['properties'][SIGNAL_KEY] = {'version': 1}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(payload, SCHEMA)
    with pytest.raises(ValueError):
        GraphSnapshot.from_dict(payload)
