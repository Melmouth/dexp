"""The optional gateway never borrows backend credentials or publishes partial installs."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from harness.product.gateway import discover_gateway_models, gateway_command, prepare_gateway
from harness.product.gateway_config import (
    GatewayConfig, isolated_environment, private_file, read_key, validate_proxy_config,
)
from harness.product import gateway_worker


def private_json(path,value):
    path.write_text(json.dumps(value));path.chmod(0o600)
    return path


@pytest.fixture
def prepared(tmp_path):
    providers=private_json(tmp_path/'providers.json',{'api_connections':[{
        'id':'team-api','driver':'litellm','protocol':'responses','label':'Passerelle',
        'endpoint':'http://127.0.0.1:18919/v1/responses','api_key_env':'CUSTOMER_GATEWAY_TOKEN',
        'workspace_ids':['main'],'models':['gpt-6-luna',{'id':'stable','catalog_model':'gpt-5.4-2026-03-05'},'gpt-image-2'],
        'state':'pilot_authorized','authorization_reference':'fixture','allow_insecure_loopback':True,
        'default_model':'gpt-6-luna','timeout_seconds':30,
    }]})
    upstream=tmp_path/'upstream-not-provisioned.key'
    result=prepare_gateway(providers,'team-api',python=sys.executable,output=tmp_path/'proxy',upstream_key_file=upstream)
    return result,GatewayConfig.load(result['config'])


def test_prepare_is_credential_free_excludes_inventory_and_preserves_exact_snapshot(prepared):
    result,config=prepared
    assert result['status']=='prepared_not_started' and result['upstream_key_loaded'] is False
    assert result['inference_requests']==0 and result['declared_models']==2
    assert not Path(config.upstream_key_file).exists()
    public=validate_proxy_config(config.proxy_config)
    routes={model['model_name']:model['litellm_params']['model'] for model in public['model_list']}
    assert routes=={'gpt-6-luna':'openai/gpt-6-luna','stable':'openai/gpt-5.4-2026-03-05'}
    assert all(model['model_info']=={'mode':'responses'} for model in public['model_list'])
    assert public['router_settings']['num_retries']==0 and public['litellm_settings']['drop_params'] is False
    for path in (Path(result['config']),Path(config.proxy_config),Path(config.master_key_file)):
        assert path.stat().st_mode & 0o777==0o600
    assert Path(result['config']).parent.stat().st_mode & 0o777==0o700
    assert gateway_command(result['config'],discover=True)[1]=='-I'
    assert '--discover' in gateway_command(result['config'],discover=True)


def test_gateway_home_has_no_source_native_or_installer_environment(prepared,monkeypatch):
    _,config=prepared
    for name in ('OPENAI_API_KEY','PGPASSWORD','DATA_SOURCE_DSN','CODEX_HOME','CLAUDE_CONFIG_DIR',
                 'PYTHONPATH','LITELLM_LICENSE','LITELLM_MASTER_KEY','HTTP_PROXY'):
        monkeypatch.setenv(name,'fixture-secret-not-forwarded')
    environment=isolated_environment(config.home,config.python)
    assert set(environment)=={'PATH','HOME','LANG','PYTHONNOUSERSITE','LITELLM_LOCAL_MODEL_COST_MAP',
                             'LITELLM_MODE','LITELLM_TELEMETRY_DISABLED','DO_NOT_TRACK'}
    assert environment['HOME']==config.home
    assert all('fixture-secret' not in value for value in environment.values())


def test_private_files_and_homes_reject_aliases_public_permissions_and_bad_credentials(tmp_path):
    public=tmp_path/'public';public.write_text('fixture');public.chmod(0o644)
    with pytest.raises(ValueError):private_file(public)
    public.chmod(0o600)
    alias=tmp_path/'alias';alias.symlink_to(public)
    with pytest.raises(ValueError):read_key(alias)
    public.write_text('first\nsecond')
    with pytest.raises(ValueError):read_key(public)
    home=tmp_path/'shared';home.mkdir(mode=0o755)
    with pytest.raises(ValueError):isolated_environment(home,sys.executable)
    alias_home=tmp_path/'alias-home';alias_home.symlink_to(tmp_path,target_is_directory=True)
    with pytest.raises(ValueError):isolated_environment(alias_home/'child',sys.executable)


def test_modified_proxy_config_is_rejected_before_credentials_are_admitted(prepared):
    _,config=prepared
    value=json.loads(Path(config.proxy_config).read_text())
    value['model_list'][0]['litellm_params']['api_base']='https://not-the-provider.invalid'
    private_json(Path(config.proxy_config),value)
    with pytest.raises(ValueError,match='upstream route'):validate_proxy_config(config.proxy_config)


@pytest.mark.parametrize('payload',[
    {'status':'listed_not_inference_qualified','models':['gpt-6-luna'],'provider':'openai','inference_requests':1},
    {'status':'listed_not_inference_qualified','models':['gpt-6-luna','gpt-6-luna'],'provider':'openai','inference_requests':0},
    {'status':'listed_not_inference_qualified','models':['bad\nmodel'],'provider':'openai','inference_requests':0},
    [],
])
def test_parent_discovery_only_accepts_bounded_public_inventory(prepared,monkeypatch,payload):
    result,_=prepared
    def run(command,**kwargs):
        assert '--discover' in command
        assert 'OPENAI_API_KEY' not in kwargs['env'] and 'LITELLM_MASTER_KEY' not in kwargs['env']
        return SimpleNamespace(returncode=0,stdout=json.dumps(payload))
    monkeypatch.setattr('harness.product.gateway.subprocess.run',run)
    with pytest.raises(ValueError):discover_gateway_models(result['config'])


def test_discovery_uses_only_get_no_redirect_no_proxy_and_no_inference(monkeypatch):
    observed=[]
    class Response:
        status_code=200
        def iter_bytes(self):yield b'{"data":[{"id":"gpt-6-luna"},{"id":"gpt-6-astra"}]}'
    class Client:
        def __init__(self,**kwargs):assert kwargs=={'timeout':20,'follow_redirects':False,'trust_env':False}
        def __enter__(self):return self
        def __exit__(self,*args):pass
        @contextmanager
        def stream(self,method,url,**kwargs):
            observed.append((method,url,kwargs));yield Response()
    monkeypatch.setitem(sys.modules,'httpx',SimpleNamespace(Client=Client))
    from harness.product import gateway_config
    value=gateway_worker._discover(gateway_config,'fixture-upstream-only','fixture-master-only')
    assert value['inference_requests']==0 and value['status']=='listed_not_inference_qualified'
    assert value['models']==['gpt-6-astra','gpt-6-luna']
    assert observed==[('GET','https://api.openai.com/v1/models',{'headers':{'Authorization':'Bearer fixture-upstream-only'}})]


def test_gateway_worker_suppresses_third_party_logs_and_inherits_no_operator_secret(prepared,tmp_path):
    result,config=prepared
    Path(config.upstream_key_file).write_text('fixture-upstream-only');Path(config.upstream_key_file).chmod(0o600)
    runner=tmp_path/'fixture_runner.py'
    worker=Path(gateway_worker.__file__).absolute()
    audit=tmp_path/'public-audit.json'
    runner.write_text('''import contextlib,importlib.metadata,importlib.util,json,os,sys,types
importlib.metadata.version=lambda name:"1.108.3"
class Response:
    status_code=200
    def iter_bytes(self):yield b'{"data":[{"id":"gpt-6-luna"}]}'
class Client:
    def __init__(self,**kwargs):
        print(os.environ["OPENAI_API_KEY"],flush=True)
        print(os.environ["OPENAI_API_KEY"],file=sys.stderr,flush=True)
        with open(sys.argv[2],"w") as file:json.dump({"environment_keys":sorted(os.environ),"home":os.environ["HOME"]},file)
    def __enter__(self):return self
    def __exit__(self,*args):pass
    @contextlib.contextmanager
    def stream(self,*args,**kwargs):yield Response()
sys.modules["httpx"]=types.SimpleNamespace(Client=Client)
spec=importlib.util.spec_from_file_location("worker",sys.argv[1]);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
raise SystemExit(module.main(["--config",sys.argv[3],"--discover"]))
''')
    environment={**os.environ,'OPERATOR_SOURCE_SECRET_SENTINEL':'fixture-operator-private',
                 'CODEX_HOME':'/fixture/native-home','LITELLM_LICENSE':'fixture-never-enabled'}
    process=subprocess.run([sys.executable,'-I',str(runner),str(worker),str(audit),result['config']],
                           env=environment,capture_output=True,text=True,timeout=10)
    assert process.returncode==0,process.stderr
    assert json.loads(process.stdout)['models']==['gpt-6-luna']
    assert 'fixture-upstream-only' not in process.stdout+process.stderr
    observed=json.loads(audit.read_text())
    assert observed['home']==config.home
    assert not {'OPERATOR_SOURCE_SECRET_SENTINEL','CODEX_HOME','LITELLM_LICENSE'} & set(observed['environment_keys'])


@pytest.fixture
def installer():
    path=Path(__file__).resolve().parents[2]/'product/gateway/install_gateway.py'
    spec=importlib.util.spec_from_file_location('fixture_gateway_installer',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_installer_prefix_lock_serializes_and_does_not_modify_unmanaged_directory(installer,tmp_path):
    prefix=tmp_path/'managed'
    with installer._prefix_lock(prefix):
        with pytest.raises(ValueError,match='already in progress'):
            with installer._prefix_lock(prefix):pass
    other=tmp_path/'customer';other.mkdir(mode=0o700)
    content=other/'user-authored';content.write_text('preserve')
    with pytest.raises(ValueError,match='not product-managed'):
        with installer._prefix_lock(other):pass
    assert list(other.iterdir())==[content]


@pytest.fixture
def fake_install(installer,monkeypatch):
    observed=[]
    class Builder:
        def __init__(self,**kwargs):assert kwargs=={'with_pip':True}
        def create(self,path):
            (path/'bin').mkdir();(path/'bin/python').touch()
    def run(command,**kwargs):
        observed.append((command,kwargs))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(installer.venv,'EnvBuilder',Builder)
    monkeypatch.setattr(installer.subprocess,'run',run)
    return observed


def test_installer_requires_full_completion_exact_locked_versions_and_dependency_health(installer,fake_install,tmp_path,monkeypatch):
    monkeypatch.setenv('PGPASSWORD','fixture-operator-private')
    prefix=tmp_path/'optional'
    result=installer.install(prefix,offline=True,wheelhouse=tmp_path/'wheels')
    assert result['provider_keys_loaded'] is False and result['inference_requests']==0
    pointer=json.loads((prefix/'current.json').read_text())
    complete=Path(result['python']).parent.parent/'.complete.json'
    assert complete.is_file() and json.loads(complete.read_text())['requirements_sha256']==pointer['requirements_sha256']
    install_command=fake_install[0][0]
    assert all(flag in install_command for flag in ('--isolated','--require-hashes','--no-deps','--no-index','--only-binary=:all:'))
    versions=json.loads(fake_install[1][0][-1])
    assert len(versions)>100 and versions['litellm']=='1.108.3'
    assert fake_install[2][0][-2:]==['--isolated','check']
    assert all('PGPASSWORD' not in kwargs['env'] for _,kwargs in fake_install)
    before=len(fake_install)
    reused=installer.install(prefix,offline=True)
    assert reused['python']==result['python']
    assert len(fake_install)==before+2  # Every reuse rechecks versions and dependencies.
    complete.unlink()  # Python exists, but the installation is interrupted.
    rebuilt=installer.install(prefix,offline=True)
    assert rebuilt['python']!=result['python']
    assert Path(rebuilt['python']).parent.parent.joinpath('.complete.json').is_file()


def test_failed_replacement_preserves_previous_active_pointer_and_reports_no_secret(installer,fake_install,tmp_path,monkeypatch,capsys):
    prefix=tmp_path/'optional'
    installed=installer.install(prefix,offline=True)
    pointer=(prefix/'current.json').read_bytes()
    (Path(installed['python']).parent.parent/'.complete.json').unlink()
    def fail(*args,**kwargs):return SimpleNamespace(returncode=1)
    monkeypatch.setattr(installer.subprocess,'run',fail)
    assert installer.main(['--prefix',str(prefix),'--offline'])==1
    assert (prefix/'current.json').read_bytes()==pointer
    output=capsys.readouterr()
    assert output.out=='' and 'Optional gateway installation failed' in output.err
    assert 'fixture' not in output.err


@pytest.mark.parametrize('failure',['versions','dependency_health'])
def test_version_or_dependency_failure_cannot_publish_completion(installer,fake_install,tmp_path,monkeypatch,failure):
    prefix=tmp_path/'optional'
    original=installer.subprocess.run
    def run(command,**kwargs):
        if (failure=='versions' and '-c' in command
                or failure=='dependency_health' and command[-1]=='check'):
            return SimpleNamespace(returncode=1)
        return original(command,**kwargs)
    monkeypatch.setattr(installer.subprocess,'run',run)
    with pytest.raises(ValueError,match='active pointer preserved'):
        installer.install(prefix,offline=True)
    assert not (prefix/'current.json').exists()
    assert not list((prefix/'releases').glob('*/.complete.json'))


def test_corrupt_completed_release_is_replaced_without_mutating_the_active_environment(installer,fake_install,tmp_path,monkeypatch):
    prefix=tmp_path/'optional'
    previous=installer.install(prefix,offline=True)
    original=installer.subprocess.run
    def run(command,**kwargs):
        if command[0]==previous['python'] and command[-1]=='check':return SimpleNamespace(returncode=1)
        return original(command,**kwargs)
    monkeypatch.setattr(installer.subprocess,'run',run)
    replacement=installer.install(prefix,offline=True)
    assert replacement['python']!=previous['python']
    assert (Path(previous['python']).parent.parent/'.complete.json').exists()
    assert json.loads((prefix/'current.json').read_text())['python']==str(Path(replacement['python']).relative_to(prefix))

