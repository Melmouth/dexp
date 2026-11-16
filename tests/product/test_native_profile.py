import json
from pathlib import Path
import shutil
import subprocess

import pytest

from harness.product.native_policy import ProviderAdmissionError, verify_codex_catalog
from harness.product.native_profile_cli import prepare_native_profile
from harness.product.native_versions import codex_auth_protocol
from harness.product.providers import ProviderManager


def test_profile_preparation_refuses_existing_or_aliased_output(tmp_path):
    output=tmp_path/'existing';output.mkdir();(output/'owned.txt').write_text('keep')
    with pytest.raises(ProviderAdmissionError) as error:
        prepare_native_profile(provider='codex',executable='not-invoked',model='selected',output=output)
    assert error.value.code=='profile_output_must_be_new'
    assert (output/'owned.txt').read_text()=='keep'
    link=tmp_path/'link';link.symlink_to(output,target_is_directory=True)
    with pytest.raises(ProviderAdmissionError):
        prepare_native_profile(provider='codex',executable='not-invoked',model='selected',output=link/'new')
    assert not (output/'new').exists()


@pytest.mark.skipif(shutil.which('codex') is None,reason='No native installation is performed by tests')
def test_prepare_real_codex_profile_is_local_disabled_and_model_explicit(tmp_path):
    version=subprocess.run(['codex','--version'],capture_output=True,text=True,timeout=10,check=True).stdout.strip()
    if codex_auth_protocol(version) is None:pytest.skip('A supported native protocol is required for this fixture')
    output=tmp_path/'candidate'
    result=prepare_native_profile(provider='codex',executable='codex',model='gpt-6-astra',output=output)
    assert result['state']=='disabled'
    assert not result['login_started'] and not result['models_called'] and not result['sources_contacted']
    document=json.loads((output/'providers.json').read_text())
    profile=document['profiles']['codex']
    assert profile['version']==version
    assert profile['native_auth_protocol']==codex_auth_protocol(version)
    assert profile['commercial_authorization_reference'] is None
    assert not document['accounts'] and len(profile['settings']['mcp_tool_names'])==79
    assert {'harness_capabilities','harness_read_result'}<=set(profile['settings']['mcp_tool_names'])
    with Path(profile['executable']).open('rb') as stream:assert stream.read(4)==b'\x7fELF'
    verify_codex_catalog(json.loads((output/'models.json').read_text()),'gpt-6-astra')
    assert ProviderManager.from_file(output/'providers.json').status()['providers']['codex']['status']=='disabled'
    assert (output/'providers.json').stat().st_mode & 0o077==0
