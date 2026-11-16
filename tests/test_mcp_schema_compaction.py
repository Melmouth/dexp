"""Advertised references preserve every original business validation constraint."""

from copy import deepcopy
import json

from jsonschema import Draft202012Validator
import pytest

from harness.app import create_app
from harness.config import Config
from harness.core.registry import validate, ValidationError
from harness.transports.schema_compaction import business_input_schema, compact_schema, model_input_schema
from harness.transports.tool_names import named_input_schema

from schema_contract_helpers import expand_schema, witness


@pytest.fixture(scope="module")
def contracts(tmp_path_factory):
    runtime = create_app(Config.load(workspace=tmp_path_factory.mktemp("schema-contracts")), legacy=True)
    selected = [
        item
        for item in runtime.registry.describe()
        if item["name"].startswith("legacy.") or item["name"] in ("repository.read", "evidence.assess")
    ]
    assert len(selected) == 74
    yield selected
    runtime.store.close()


@pytest.mark.parametrize("index", range(74))
def test_all_74_original_contracts_expand_exactly_and_preserve_valid_invalid_inputs(contracts, index):
    contract = contracts[index]
    business = deepcopy(contract["input_schema"])
    original = named_input_schema(business)
    before = deepcopy(original)
    compact = compact_schema(original)
    assert expand_schema(compact) == original == before
    Draft202012Validator.check_schema(compact)
    baseline, shared = Draft202012Validator(original), Draft202012Validator(compact)
    valid = witness(business)
    validate(valid, business)
    assert baseline.is_valid(valid) and shared.is_valid(valid), contract["name"]
    invalid = [None, [], False, "invalid arguments"]
    for value in invalid:
        with pytest.raises(ValidationError):
            validate(value, business)
        assert not baseline.is_valid(value) and not shared.is_valid(value)
    examples = [
        valid,
        {**valid, "runtime_context": {"run_id": "recorded-run"}},
        {**valid, "runtime_context": {"run_id": 1}},
        {**valid, "unannounced_field": "private-value"},
    ]
    for field in valid:
        missing = deepcopy(valid)
        missing.pop(field)
        wrong = deepcopy(valid)
        wrong[field] = {"unannounced": [None, False]}
        examples.extend((missing, wrong))
    for value in examples:
        assert baseline.is_valid(value) == shared.is_valid(value), contract["name"]


def test_compaction_preserves_annotation_values_and_existing_reference_scopes():
    literal = {"$ref": "literal-business-value", "type": "unrelated"}
    child = {
        "type": "object",
        "properties": {"value": {"type": "string", "minLength": 1}},
        "required": ["value"],
        "additionalProperties": False,
        "description": "A repeated complete contract.",
    }
    schema = {
        "type": "object",
        "properties": {"a": child, "b": child},
        "default": literal,
        "examples": [literal],
        "enum": [literal],
    }
    assert expand_schema(compact_schema(schema)) == schema
    scoped = {"$defs": {"saved": child}, "$ref": "#/$defs/saved"}
    assert compact_schema(scoped) == scoped


def test_catalogue_schema_sharing_reduces_actual_contract_payload(contracts):
    original = [named_input_schema(item["input_schema"]) for item in contracts]
    shared = [compact_schema(schema) for schema in original]
    size = lambda value: len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
    assert size(shared) < size(original) * 0.6


@pytest.mark.parametrize("index", range(74))
def test_model_argument_schema_removes_only_root_transport_metadata(contracts, index):
    business = deepcopy(contracts[index]["input_schema"])
    compact = compact_schema(named_input_schema(business))
    projected = business_input_schema(compact)
    expected = deepcopy(business)
    if expected.get("type") is None:
        expected["type"] = "object"
    assert expand_schema(projected) == expected
    validate(witness(business), business)


def test_argument_projection_keeps_legitimate_nested_runtime_context_and_shared_definition():
    nested = {
        "type": "object",
        "properties": {"runtime_context": {"type": "string"}},
        "required": ["runtime_context"],
        "additionalProperties": False,
    }
    schema = {
        "type": "object",
        "properties": {"left": deepcopy(nested), "right": deepcopy(nested)},
        "required": ["left", "right"],
        "additionalProperties": False,
    }
    advertised = compact_schema(named_input_schema(schema))
    assert expand_schema(business_input_schema(advertised)) == schema
    assert "runtime_context" in expand_schema(advertised)["properties"]


@pytest.mark.parametrize("index", range(74))
def test_model_schema_preserves_all_original_validation_constraints(contracts, index):
    original = named_input_schema(deepcopy(contracts[index]["input_schema"]))
    projected = compact_schema(model_input_schema(original))
    Draft202012Validator.check_schema(projected)
    valid = witness(contracts[index]["input_schema"])
    baseline, model = Draft202012Validator(original), Draft202012Validator(projected)
    values = [
        valid,
        None,
        [],
        False,
        "invalid arguments",
        {**valid, "runtime_context": {"run_id": "active-run"}},
        {**valid, "runtime_context": {"run_id": True}},
        {**valid, "unannounced_field": "value"},
    ]
    for name in valid:
        missing = deepcopy(valid)
        missing.pop(name)
        wrong = deepcopy(valid)
        wrong[name] = {"unexpected": [False, None]}
        values.extend((missing, wrong))
    for value in values:
        assert baseline.is_valid(value) == model.is_valid(value), contracts[index]["name"]
    assert expand_schema(projected) == model_input_schema(original)


def test_model_schema_walks_schema_positions_and_keeps_literals_and_property_names():
    literal = {
        "description": "literal description",
        "title": "literal title",
        "examples": ["literal example"],
    }
    child = {
        "type": "object",
        "description": "Schema help",
        "properties": {
            "description": {"type": "string", "minLength": 2, "description": "Parameter help"},
            "title": {"enum": ["literal title"], "title": "Schema title"},
        },
        "required": ["description", "title"],
        "additionalProperties": False,
        "default": literal,
    }
    original = {
        "type": "object",
        "description": "Detailed help",
        "properties": {"value": {"$ref": "#/$defs/value"}},
        "$defs": {"value": child},
        "required": ["value"],
        "additionalProperties": False,
        "examples": [{"value": literal}],
        "$comment": "Detailed implementation note",
        "allOf": [
            {"properties": {"value": {"not": {"const": literal, "description": "Never this exact object"}}}}
        ],
    }
    saved = deepcopy(original)
    projected = model_input_schema(original)
    assert original == saved
    assert "description" not in projected and "examples" not in projected and "$comment" not in projected
    assert set(projected["$defs"]["value"]["properties"]) == {"description", "title"}
    assert projected["$defs"]["value"]["default"] == literal
    assert projected["allOf"][0]["properties"]["value"]["not"]["const"] == literal
    for value in (
        {"value": {"description": "good", "title": "literal title"}},
        {"value": literal},
        {"value": {"description": "x", "title": "literal title"}},
        {},
    ):
        assert Draft202012Validator(original).is_valid(value) == Draft202012Validator(projected).is_valid(
            value
        )


def test_descriptive_contract_remains_exactly_available_from_selected_discovery():
    import asyncio
    from harness.core import Capability, Registry, Runtime
    from harness.transports.mcp import make_server

    help_text = "Exact parameter meaning and usage example. " * 60
    schema = {
        "type": "object",
        "properties": {"description": {"type": "string", "minLength": 2, "description": help_text}},
        "required": ["description"],
        "additionalProperties": False,
    }
    registry = Registry()
    registry.register(Capability("example.read", "Read documented data", lambda a, c: a, input_schema=schema))
    runtime = Runtime(registry)
    try:
        tools = asyncio.run(make_server(runtime).list_tools())
        announced = next(tool.inputSchema for tool in tools if tool.name == "example_read")
        assert announced["properties"]["description"] == {"type": "string", "minLength": 2}
        result = runtime.call("harness.capabilities", {"names": ["example_read"], "details": True})
        restored = expand_schema(result.data["items"][0]["input_schema"])
        assert restored["properties"]["description"]["description"] == help_text
        assert runtime.registry.get("example.read").input_schema == schema
    finally:
        runtime.store.close()
