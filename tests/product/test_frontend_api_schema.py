import json
from pathlib import Path

from harness.product.api_schema import api_schema


def test_packaged_api_schema_matches_all_dtos():
    schema=json.loads((Path(__file__).resolve().parents[2]/'product/schemas/api-v1.json').read_text())
    assert schema==api_schema()
    assert schema['schema_version']==1 and schema['presentation_version']==2
    assert set(schema['$defs']['ConversationRename']['required'])=={'title','expected_revision','idempotency_key'}
    assert 'provider' not in schema['$defs']['SessionCreate']['required']
