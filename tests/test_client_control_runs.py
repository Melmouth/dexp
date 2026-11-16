"""Only current authenticated MCP control receipts can introduce a turn run."""

from copy import deepcopy

import pytest

from harness.clients.hooks import handle_event
from test_catalog_discovery_client import response


def event(workspace, client, kind, **payload):
    return handle_event(workspace, client, kind, {"session_id": "control-run", **payload})


def discover(workspace, client, receipt=None, **arguments):
    return event(
        workspace,
        client,
        "PostToolUse",
        tool_name="mcp__harness__harness_capabilities",
        tool_input=arguments,
        tool_response=receipt or response(),
    )


def business(workspace, client, run):
    return event(
        workspace,
        client,
        "PreToolUse",
        tool_name="mcp__harness__execute_sql",
        tool_input={"db": "business", "sql": "SELECT 1", "runtime_context": {"run_id": run}},
    )


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_current_control_receipt_run_is_accepted_for_first_business_call(tmp_path, client):
    event(tmp_path, client, "UserPromptSubmit", prompt="Analyse les commandes.", turn_id="one")
    discover(tmp_path, client)
    result = business(tmp_path, client, response()["run_id"])
    assert result.get("hookSpecificOutput", {}).get("permissionDecision") != "deny"


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_prior_turn_discovery_run_remains_retired(tmp_path, client):
    event(tmp_path, client, "UserPromptSubmit", prompt="Première analyse.", turn_id="one")
    discover(tmp_path, client)
    event(tmp_path, client, "UserPromptSubmit", prompt="Nouvelle analyse.", turn_id="two")
    # Even redelivering the old successful envelope cannot reactivate its run.
    discover(tmp_path, client)
    assert (
        business(tmp_path, client, response()["run_id"])["hookSpecificOutput"]["permissionDecision"] == "deny"
    )


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_foreign_context_cannot_launder_a_run_through_discovery(tmp_path, client):
    event(tmp_path, client, "UserPromptSubmit", prompt="Analyse les commandes.", turn_id="one")
    receipt = deepcopy(response())
    receipt["run_id"] = "e" * 32
    discover(tmp_path, client, receipt, runtime_context={"run_id": "e" * 32})
    assert business(tmp_path, client, "e" * 32)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("change", [{"replayed": True}, {"evidence_ids": []}, {"call_id": "invalid"}])
def test_unverified_or_historical_discovery_does_not_grant_a_current_run(tmp_path, change):
    event(tmp_path, "codex", "UserPromptSubmit", prompt="Analyse les commandes.", turn_id="one")
    receipt = {**response(), **change}
    discover(tmp_path, "codex", receipt)
    assert (
        business(tmp_path, "codex", receipt["run_id"])["hookSpecificOutput"]["permissionDecision"] == "deny"
    )
