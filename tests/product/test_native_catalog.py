"""A server restriction cannot widen the exact qualified native inventory."""
import asyncio
from types import SimpleNamespace

import pytest

from harness.product.native_claude import ClaudeDriver
from harness.product.native_codex import CodexDriver
from harness.product.native_policy import ProviderAdmissionError


QUALIFIED = ['harness_capabilities', 'doc_lookup', 'doc_add', 'doc_confirm', 'doc_delete']
RESTRICTED = ['harness_capabilities', 'doc_lookup', 'doc_add']


def admit(provider, tmp_path, actual, binding, *, qualified=QUALIFIED):
    profile = SimpleNamespace(settings={'mcp_tool_names': qualified})
    if provider == 'claude':
        driver = ClaudeDriver(profile, None, tmp_path, 'http://127.0.0.1:1/mcp', None)
        driver.binding = binding
        driver._admit_mcp(['mcp__harness__' + name for name in actual])
    else:
        driver = CodexDriver(profile, None, tmp_path, 'http://127.0.0.1:1/mcp', None)
        driver.binding = binding
        async def call(*args):
            return {'data': [{'name': 'harness', 'connectionStatus': 'connected',
                              'tools': {name: {} for name in actual}}]}
        driver.rpc = SimpleNamespace(call=call)
        asyncio.run(driver._admit_mcp())


@pytest.mark.parametrize('provider', ['codex', 'claude'])
def test_governed_exact_restriction_is_admitted_without_changing_profile(provider, tmp_path):
    original = list(QUALIFIED)
    admit(provider, tmp_path, list(reversed(RESTRICTED)),
          {'knowledge_workflow': 'governed', 'mcp_tool_names': RESTRICTED})
    assert QUALIFIED == original


@pytest.mark.parametrize('provider', ['codex', 'claude'])
@pytest.mark.parametrize(('actual', 'binding'), [
    (RESTRICTED, {}),  # Standalone still requires every qualified tool.
    (RESTRICTED, {'mcp_tool_names': RESTRICTED}),
    (RESTRICTED, {'knowledge_workflow': 'governed'}),
    (RESTRICTED, {'knowledge_workflow': 'governed', 'mcp_tool_names': []}),
    (RESTRICTED, {'knowledge_workflow': 'governed', 'mcp_tool_names': 'doc_lookup'}),
    (RESTRICTED, {'knowledge_workflow': 'governed', 'mcp_tool_names': [*RESTRICTED, 'doc_add']}),
    (RESTRICTED, {'knowledge_workflow': 'governed', 'mcp_tool_names': [*RESTRICTED, None]}),
    (QUALIFIED, {'knowledge_workflow': 'governed', 'mcp_tool_names': RESTRICTED}),
    (RESTRICTED[:-1], {'knowledge_workflow': 'governed', 'mcp_tool_names': RESTRICTED}),
    ([*RESTRICTED, 'unqualified_tool'],
     {'knowledge_workflow': 'governed', 'mcp_tool_names': [*RESTRICTED, 'unqualified_tool']}),
])
def test_catalog_changes_or_untrusted_restrictions_fail_closed(provider, tmp_path, actual, binding):
    with pytest.raises(ProviderAdmissionError) as error:
        admit(provider, tmp_path, actual, binding)
    assert error.value.code == ('mcp_catalog_changed' if provider == 'codex' else 'native_inventory_changed')


@pytest.mark.parametrize('provider', ['codex', 'claude'])
def test_standalone_exact_profile_remains_admitted(provider, tmp_path):
    admit(provider, tmp_path, QUALIFIED, {})


@pytest.mark.parametrize('provider', ['codex', 'claude'])
def test_governed_document_renderer_extends_existing_profile_only_when_selected(provider,tmp_path):
    expected=[*RESTRICTED,'document_render']
    binding={'knowledge_workflow':'governed','mcp_tool_names':expected}
    admit(provider,tmp_path,expected,binding)
    with pytest.raises(ProviderAdmissionError):
        admit(provider,tmp_path,expected,{})
    with pytest.raises(ProviderAdmissionError):
        admit(provider,tmp_path,RESTRICTED,binding)


@pytest.mark.parametrize('tools', [
    ['mcp__other__doc_add'], ['Bash'], [None],
    ['mcp__harness__doc_add', 'mcp__harness__doc_add'],
])
def test_claude_native_inventory_is_closed_and_well_formed(tmp_path, tools):
    driver = ClaudeDriver(SimpleNamespace(settings={'mcp_tool_names': ['doc_add']}),
                          None, tmp_path, 'http://127.0.0.1:1/mcp', None)
    driver.binding = {}
    with pytest.raises(ProviderAdmissionError, match='profil'):
        driver._admit_mcp(tools)
