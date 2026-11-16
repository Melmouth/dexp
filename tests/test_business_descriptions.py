import json
from pathlib import Path
import re

import pytest

from harness.compat.descriptions import BUSINESS_DESCRIPTIONS


def test_public_business_descriptions_cover_original_names_without_deployment_assumptions():
    manifest = json.loads((Path(__file__).resolve().parents[1] /
                           'src/harness/compat/tool-manifest.json').read_text())
    assert set(BUSINESS_DESCRIPTIONS) == {item['name'] for item in manifest}
    assert len(BUSINESS_DESCRIPTIONS) == 72
    for text in BUSINESS_DESCRIPTIONS.values():
        assert isinstance(text, str) and 20 <= len(text) <= 220
        assert not re.search(r'\b(?:NiFi|DWH|DMT|HLK|EDF|Claude|Codex)\b', text, re.IGNORECASE)
    assert 'FTS5/BM25' in BUSINESS_DESCRIPTIONS['search_columns']
    assert 'certifier' in BUSINESS_DESCRIPTIONS['demonstrability_score']
    assert all(term in BUSINESS_DESCRIPTIONS['file_inspect'] for term in ('SHA-256', 'échantillon', 'file_write'))


@pytest.mark.parametrize('with_catalog', [False, True])
def test_etl_sql_descriptions_route_tables_and_search_operations_to_their_actual_contracts(tmp_path, with_catalog):
    from harness.clients.routing import ROUTING
    from harness.compat import LegacyBridge
    from harness.core import Registry
    from harness.data import DataService

    registry = Registry()
    service = DataService(tmp_path / 'catalog') if with_catalog else None
    LegacyBridge(tmp_path / 'workspace', data_service=service).register(registry)
    public = {item['name']: item for item in registry.describe()}
    assert len(public) == 72
    assert all(not re.search(r'\b(?:NiFi|DWH|DMT|HLK|EDF|Claude|Codex)\b',
                            item['description'], re.IGNORECASE) for item in public.values())
    table_tool = public['legacy.etl_get_sql']
    operation_tool = public['legacy.etl_inspect_processor']
    assert table_tool['input_schema']['required'] == ['table']
    assert operation_tool['input_schema']['required'] == ['processor_id']
    assert 'table attend son identifiant exact ou son nom qualifié' in table_tool['description']
    assert 'opération retournée par etl_search, utiliser etl_inspect_processor' in table_tool['description']
    assert 'processor_id attend l’identifiant exact de l’opération' in operation_tool['description']
    assert 'etl_search ou etl_inspect_flow' in operation_tool['description']
    assert "jamais comme argument table d'etl_get_sql" in ROUTING
