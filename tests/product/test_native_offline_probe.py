"""Pinned native engine against a local adversarial model, never paid inference."""
import shutil
import subprocess

import pytest

from harness.product.native_probe import qualify_codex
from harness.product.native_versions import codex_empty_form_adapter


@pytest.mark.skipif(shutil.which('codex') is None,reason='Pinned native Codex is not installed; no automatic installation')
def test_native_dispatch_mcp_consent_hooks_and_child_context():
    version=subprocess.run(['codex','--version'],capture_output=True,text=True,timeout=10,check=True).stdout.strip()
    if codex_empty_form_adapter(version) is None:
        pytest.skip('This evidence requires an explicitly supported Codex protocol version')
    result=qualify_codex(timeout=60,model_options={'reasoning_effort':'low'})
    assert result['status']=='passed_local_dispatch_probe',result
    assert result['tool_count']==79
    assert 'mcp__harness.harness_read_result' in result['tool_names']
    assert result['checks']['native_dispatch_denies'] is True
    assert result['checks']['native_inventory_closed'] is True
    assert result['checks']['mcp_call_succeeded'] is True
    assert result['checks']['hooks_executed'] is True
    assert result['checks']['native_consent_roundtrip'] is True
    assert result['checks']['child_context_turn'] is True
    assert result['checks']['model_applied'] is True
    assert result['checks']['model_options_applied'] is True
    assert result['model_options']=={'reasoning_effort':'low'}
    assert result['annotation_count']==1
    assert result['checks']['native_account_mode'] is False
    assert result['checks']['host_isolation'] is False
    assert result['commercial_activation'] is False


@pytest.mark.skipif(shutil.which('claude') is None,reason='Official native Claude Code is not installed; no automatic installation')
def test_claude_native_dispatch_uses_only_mcp_and_preserves_consent():
    version=subprocess.run(['claude','--version'],capture_output=True,text=True,timeout=10,check=True).stdout.strip()
    if version!='2.1.119 (Claude Code)':
        pytest.skip('This protocol evidence concerns exactly Claude Code 2.1.119')
    from harness.product.native_claude_probe import qualify_claude
    result=qualify_claude(timeout=90,model_options={'effort':'high'})
    assert result['status']=='passed_local_dispatch_probe',result
    assert result['tool_count']==79
    assert 'mcp__harness__harness_read_result' in result['tool_names']
    for name in ('native_dispatch_denies','native_inventory_closed','mcp_call_succeeded','hooks_executed','native_consent_roundtrip','child_context_turn'):
        assert result['checks'][name] is True,(name,result)
    assert result['annotation_count']==1
    assert result['checks']['model_applied'] is True
    assert result['checks']['model_options_applied'] is True
    assert result['model_options']=={'effort':'high'}
    assert set(result['rejected_native_scenarios'])=={'Bash','Write','Read'}
    for scenario in result['rejected_native_scenarios'].values():
        assert scenario['reason']=='forbidden_native_item'
        assert scenario['requests_observed']>=1
        assert scenario['tool_receipts_observed']==0
        assert scenario['native_effects_absent'] is True
        assert scenario['rejected'] is True
    assert result['checks']['native_account_mode'] is False
    assert result['checks']['host_isolation'] is False
    assert result['commercial_activation'] is False


@pytest.mark.parametrize('options', [[], {'effort':'high'}, {'reasoning_effort':[]},
                                     {'reasoning_effort':'invalid'}, {'shell':True}])
def test_codex_probe_rejects_options_before_starting_binary(monkeypatch, options):
    monkeypatch.setattr(shutil, 'which', lambda _: pytest.fail('must reject before discovery'))
    with pytest.raises(ValueError, match='Unsupported Codex'):
        qualify_codex(model_options=options)


@pytest.mark.parametrize('options', [[], {'reasoning_effort':'high'}, {'effort':[]},
                                     {'effort':'invalid'}, {'shell':True}])
def test_claude_probe_rejects_options_before_starting_binary(monkeypatch, options):
    from harness.product.native_claude_probe import qualify_claude
    monkeypatch.setattr(shutil, 'which', lambda _: pytest.fail('must reject before discovery'))
    with pytest.raises(ValueError, match='Unsupported Claude'):
        qualify_claude(model_options=options)
