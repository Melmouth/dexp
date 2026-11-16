"""Every current capability family retains executable entrypoints and coverage."""
import json
from pathlib import Path

from tools.source_inventory import inventory

ROOT = Path(__file__).resolve().parents[1]


def test_product_component_inventory_covers_all_modules_and_contracts():
    actual = inventory()
    assert actual == json.loads((ROOT / 'product/manifests/components.json').read_text())
    assert len(actual['compatibility_contracts']) == 72
    assert len(set(actual['compatibility_contracts'])) == 72
    assert actual['source_or_model_requests'] == 0


def test_each_functional_family_has_real_entrypoints_and_regression_tests():
    functions = json.loads((ROOT / 'product/manifests/functions.json').read_text())['families']
    assert {'etl.lineage', 'files.csv_excel', 'knowledge.annotations', 'knowledge.joins',
            'clients.hooks', 'sql.execution', 'reporting.pdf'} <= functions.keys()
    for name, family in functions.items():
        assert family['entrypoints'] and family['tests'], name
        for entry in family['entrypoints'] + family['tests']:
            path = ROOT / entry
            assert path.is_file() and not path.is_symlink(), (name, entry)
            assert not any(part in {'reference', 'target', 'db_sandbox_demo'} for part in Path(entry).parts)
