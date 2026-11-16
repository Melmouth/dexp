"""Offline checks for the native Codex human-consent boundary."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from harness.product.native_codex import CodexDriver, codex_client_capabilities
from harness.product.native_policy import ProviderAdmissionError


ELICITATION = "mcpServer/elicitation/request"
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


@pytest.fixture
def driver(tmp_path):
    instance = CodexDriver(SimpleNamespace(), None, tmp_path, "http://127.0.0.1:1/unused", None)
    instance.binding = {"session_id": "fixture-session", "task_id": "fixture-task"}
    instance.thread_id = "fixture-thread"
    instance.turn_id = "fixture-turn"
    return instance


def request_params(**changes):
    return {"serverName": "harness", "threadId": "fixture-thread", "turnId": "fixture-turn",
            "mode": "openai/form", "message": "Confirmer cette modification exacte.",
            "requestedSchema": deepcopy(SCHEMA), "_native_request_id": "native-42", **changes}


def test_codex_client_capabilities_enable_exact_raw_form_transport():
    assert codex_client_capabilities() == {
        "experimentalApi": True, "mcpServerOpenaiFormElicitation": True}


@pytest.mark.parametrize(('version', 'adapter'), [
    ('codex-cli 0.166.0', 'codex-0.166-empty-confirmation-v1'),
    ('codex-cli 0.167.0', 'codex-0.167-empty-confirmation-v1'),
])
def test_pinned_standard_empty_form_is_closed_without_changing_action_preview(driver, version, adapter):
    driver.profile=SimpleNamespace(version=version)
    params=request_params(mode='form',requestedSchema={'type':'object','properties':{}})
    received=[]
    async def consent(binding,content):
        received.append(content)
        return {'action':'accept','content':{}}
    driver.consent_handler=consent
    assert asyncio.run(driver._request(ELICITATION,params))=={'action':'accept','content':{}}
    assert received[0]['requestedSchema']==SCHEMA
    assert received[0]['native_requested_schema']=={'type':'object','properties':{}}
    assert received[0]['native_schema_adapter']==adapter
    assert received[0]['message']==params['message']
    assert params['requestedSchema']=={'type':'object','properties':{}}


@pytest.mark.parametrize('schema',[
    {'type':'object','properties':{'name':{'type':'string'}}},
    {'type':'object','properties':{},'required':[]},
    {'type':'object','properties':{},'additionalProperties':True},
    {'type':'array','items':{}},
])
@pytest.mark.parametrize('version', ['codex-cli 0.166.0', 'codex-cli 0.167.0'])
def test_native_schema_adapter_does_not_generalize_to_other_forms(driver,schema,version):
    driver.profile=SimpleNamespace(version=version)
    received=[]
    async def consent(binding,content):
        received.append(content)
        return {'action':'cancel','content':None}
    driver.consent_handler=consent
    asyncio.run(driver._request(ELICITATION,request_params(mode='form',requestedSchema=schema)))
    assert received[0]['requestedSchema']==schema
    assert 'native_schema_adapter' not in received[0]


@pytest.mark.parametrize('version',[
    None, 'codex-cli 0.165.0', 'codex-cli 0.168.0', 'codex-cli 0.167.1',
    'codex-cli 0.167.0-preview', '0.167.0', True,
])
def test_empty_schema_translation_is_pinned_to_verified_native_version(driver,version):
    driver.profile=SimpleNamespace(version=version)
    async def consent(binding,content):
        raise AssertionError('An unsupported native schema must not request human consent')
    driver.consent_handler=consent
    schema={'type':'object','properties':{}}
    assert asyncio.run(driver._request(ELICITATION,request_params(mode='form',requestedSchema=schema)))=={
        'action':'cancel','content':None}
    assert schema=={'type':'object','properties':{}}


@pytest.mark.parametrize("mode", ["form", "openai/form", "openaiForm"])
@pytest.mark.parametrize("active_turn,requested_turn", [
    ("fixture-turn", "fixture-turn"),
    ("fixture-turn", None),
    ("fixture-turn", "omitted"),
    (None, "fixture-turn"),
], ids=["current-turn", "null-turn", "absent-turn", "before-turn-start-response"])
def test_exact_form_reaches_consent_handler_with_native_request_id(driver, mode, active_turn, requested_turn):
    driver.turn_id = active_turn
    params = request_params(mode=mode, turnId=requested_turn, request_id="untrusted-request-id")
    if requested_turn == "omitted":
        params.pop("turnId")
    original = deepcopy(params)
    received = []

    async def consent(binding, content):
        received.append((binding, content))
        return {"action": "accept", "content": {}}

    driver.consent_handler = consent
    assert asyncio.run(driver._request(ELICITATION, params)) == {"action": "accept", "content": {}}
    assert received == [(driver.binding, {**original, "request_id": "native-42"})]
    assert received[0][1]["requestedSchema"] == SCHEMA
    assert received[0][1]["requestedSchema"]["additionalProperties"] is False
    assert params == original


@pytest.mark.parametrize("changes", [
    {"serverName": "other-server"},
    {"threadId": "other-thread"},
    {"turnId": "other-turn"},
    {"mode": "url"},
    {"mode": "unknown-form"},
])
def test_wrong_scope_and_unsupported_modes_cancel_before_consent(driver, changes):
    async def forbidden_consent(*args):
        raise AssertionError("Rejected native requests must not reach human consent")

    driver.consent_handler = forbidden_consent
    assert asyncio.run(driver._request(ELICITATION, request_params(**changes))) == {
        "action": "cancel", "content": None}


def test_missing_consent_handler_cancels_request(driver):
    assert asyncio.run(driver._request(ELICITATION, request_params())) == {
        "action": "cancel", "content": None}


@pytest.mark.parametrize("missing_id", [True, False], ids=["absent-id", "empty-id"])
def test_missing_native_request_id_cancels_before_consent(driver, missing_id):
    async def forbidden_consent(*args):
        raise AssertionError("An unbound native request must not reach human consent")

    driver.consent_handler = forbidden_consent
    params = request_params(_native_request_id="", request_id="model-supplied-id")
    if missing_id:
        params.pop("_native_request_id")
    assert asyncio.run(driver._request(ELICITATION, params)) == {"action": "cancel", "content": None}


@pytest.mark.parametrize("decision", [None, [], "accept", {}, {"action": "approve"}, {"action": None}])
def test_invalid_human_decision_fails_closed(driver, decision):
    async def consent(*args):
        return decision

    driver.consent_handler = consent
    with pytest.raises(ProviderAdmissionError) as error:
        asyncio.run(driver._request(ELICITATION, request_params()))
    assert error.value.code == "invalid_human_decision"


@pytest.mark.parametrize("decision", [
    {"action": "accept", "content": {}},
    {"action": "decline", "content": None},
    {"action": "cancel", "content": None},
])
def test_valid_human_decision_is_preserved_without_synthesizing_acceptance(driver, decision):
    async def consent(*args):
        return decision

    driver.consent_handler = consent
    assert asyncio.run(driver._request(ELICITATION, request_params())) == decision


@pytest.mark.parametrize("method", [
    "item/commandExecution/requestApproval", "item/fileChange/requestApproval",
])
def test_native_execution_and_file_approvals_remain_declined(driver, method):
    async def forbidden_consent(*args):
        raise AssertionError("Native permissions cannot use the business consent handler")

    driver.consent_handler = forbidden_consent
    assert asyncio.run(driver._request(method, request_params())) == {"decision": "decline"}


def test_unknown_native_request_fails_closed(driver):
    with pytest.raises(ProviderAdmissionError) as error:
        asyncio.run(driver._request("item/unknown/requestApproval", request_params()))
    assert error.value.code == "native_request_not_supported"
