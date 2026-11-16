"""Prepare a disabled provider profile from a local native binary, without login.

Example: python -m harness.product.native_profile_cli --provider codex
         --executable /opt/codex/bin/codex --model MODEL --output /opt/profile/new
Activation, host qualification and commercial authorization remain separate.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .native_policy import ProviderAdmissionError, checked_file, file_sha256, native_environment, sanitize_codex_catalog
from .native_versions import codex_auth_protocol


def resolve_native_binary(executable,provider):
    path=Path(shutil.which(str(executable)) or executable).expanduser().resolve()
    if not path.is_file():raise ProviderAdmissionError('binary_not_installed')
    with path.open('rb') as stream:magic=stream.read(4)
    if magic!=b'\x7fELF' and provider=='codex':
        candidates=list((path.parent.parent/'node_modules').glob('@openai/codex-*/vendor/*/bin/codex'))
        native=[]
        for candidate in candidates:
            if candidate.is_file():
                with candidate.open('rb') as stream:
                    if stream.read(4)==b'\x7fELF':native.append(candidate.resolve())
        if len(native)!=1:raise ProviderAdmissionError('native_binary_not_resolved')
        path=native[0]
    with path.open('rb') as stream:
        if stream.read(4)!=b'\x7fELF':raise ProviderAdmissionError('native_linux_binary_required')
    checked_file(path,maximum=512*1024*1024)
    return path


def prepare_native_profile(*,provider,executable,model,output,expected_sha256=None,native_workspace_id=None):
    if provider not in {'codex','claude'}:raise ProviderAdmissionError('unknown_provider')
    if not isinstance(model,str) or not model or len(model)>256 or any(ord(c)<32 for c in model):
        raise ProviderAdmissionError('invalid_model')
    output=Path(output).absolute()
    if output.resolve()!=output or output.exists() or any(p.is_symlink() for p in (output,*output.parents)):
        raise ProviderAdmissionError('profile_output_must_be_new')
    binary=resolve_native_binary(executable,provider)
    checksum=file_sha256(binary)
    if expected_sha256 is not None and checksum!=expected_sha256:
        raise ProviderAdmissionError('binary_checksum_mismatch')
    with tempfile.TemporaryDirectory(prefix='harness-native-profile-') as tmp:
        home=Path(tmp);(home/'.codex').mkdir(mode=0o700);(home/'.claude').mkdir(mode=0o700)
        env=native_environment(home,provider)
        def run(arguments):
            result=subprocess.run([str(binary),*arguments],cwd=home,env=env,capture_output=True,text=True,
                                  timeout=30,check=False)
            if result.returncode or len(result.stdout)>16*1024*1024:
                raise ProviderAdmissionError('native_profile_inspection_failed')
            return result.stdout
        version=run(['--version']).strip()
        expected_label='codex-cli ' if provider=='codex' else ' (Claude Code)'
        if (provider=='codex' and not version.startswith(expected_label)) or (provider=='claude' and not version.endswith(expected_label)):
            raise ProviderAdmissionError('unexpected_native_version')
        catalog=None
        if provider=='codex':
            catalog=sanitize_codex_catalog(json.loads(run(['debug','models','--bundled'])))
            if model not in {entry['slug'] for entry in catalog['models']}:
                raise ProviderAdmissionError('model_not_in_local_catalog')
        descriptor={'schema_version':1,'profiles':{provider:{
            'provider':provider,'state':'disabled','executable':str(binary),'executable_sha256':checksum,
            'version':version,'model':model,'profile_version':'business-v1',
            'deployment':'dedicated_remote_backend_per_enterprise',
            'native_auth_protocol':codex_auth_protocol(version) if provider=='codex' else None,
            'native_workspace_id':native_workspace_id,
            'commercial_authorization_reference':None,'settings':{}}},'accounts':[], 'workers_root':str(output.parent/'workers')}
        from harness.app import create_app
        from harness.config import Config
        from harness.transports.tool_names import public_tool_names
        runtime=create_app(Config(home/'inventory',home/'state'),legacy=True)
        descriptor['profiles'][provider]['settings']['mcp_tool_names']=public_tool_names(runtime.registry.describe())
        runtime.store._connection.close()
        output.mkdir(parents=True,mode=0o700)
        try:
            if catalog is not None:
                path=output/'models.json'
                path.write_text(json.dumps(catalog,ensure_ascii=False,indent=2)+'\n');path.chmod(0o600)
                descriptor['profiles'][provider].update(catalog=str(path),catalog_sha256=file_sha256(path))
            profile_path=output/'providers.json'
            profile_path.write_text(json.dumps(descriptor,ensure_ascii=False,indent=2)+'\n');profile_path.chmod(0o600)
            receipt={'schema_version':1,'provider':provider,'version':version,'model':model,
                     'executable_sha256':checksum,'state':'disabled','login_started':False,
                     'models_called':False,'sources_contacted':False,'commercial_authorized':False}
            (output/'preparation.json').write_text(json.dumps(receipt,indent=2)+'\n')
            (output/'preparation.json').chmod(0o600)
            return {**receipt,'profile':str(profile_path)}
        except BaseException:
            shutil.rmtree(output)
            raise


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider',choices=('codex','claude'),required=True)
    parser.add_argument('--executable',required=True)
    parser.add_argument('--model',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--expected-sha256')
    parser.add_argument('--native-workspace-id')
    args=parser.parse_args(argv)
    try:
        result=prepare_native_profile(provider=args.provider,executable=args.executable,model=args.model,
                                      output=args.output,expected_sha256=args.expected_sha256,
                                      native_workspace_id=args.native_workspace_id)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0
    except (ProviderAdmissionError,ValueError,OSError,subprocess.SubprocessError) as error:
        print(json.dumps({'status':'failed','error_code':getattr(error,'code','profile_preparation_failed')}))
        return 1


if __name__=='__main__':raise SystemExit(main())
