"""Deployment preparation admits exact artifacts, never operator state/secrets."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import zipfile
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from harness.product_release import digest, product_manifest, sign_manifest


ROOT=Path(__file__).resolve().parents[2]
IMAGE='registry.example.invalid/harness@sha256:'+'a'*64


def module(name,path):
    spec=importlib.util.spec_from_file_location(name,ROOT/path)
    result=importlib.util.module_from_spec(spec);spec.loader.exec_module(result)
    return result


@pytest.fixture
def deployment():
    return module('qualified_deployment','product/deployment/prepare_context.py')


@pytest.fixture
def signed_bundle(tmp_path):
    private=Ed25519PrivateKey.generate()
    key=tmp_path/'publisher.pem'
    key.write_bytes(private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    public=tmp_path/'publisher.pub'
    public.write_bytes(private.public_key().public_bytes(serialization.Encoding.PEM,
                                                        serialization.PublicFormat.SubjectPublicKeyInfo))
    bundle=tmp_path/'bundle';bundle.mkdir()
    (bundle/'web').mkdir();(bundle/'web/index.html').write_text('qualification fixture')
    (bundle/'install_server.py').write_text('raise RuntimeError("Must never execute while preparing")\n')
    def publish(extra=None,unsigned=False):
        value={**product_manifest(),'files':{p.relative_to(bundle).as_posix():digest(p)
               for p in bundle.rglob('*') if p.is_file() and p.name!='product-release.json'},**(extra or {})}
        if not unsigned:value=sign_manifest(value,key)
        (bundle/'product-release.json').write_text(json.dumps(value))
    publish()
    return bundle,public,publish


def test_signed_image_context_pins_base_and_excludes_operator_environment(deployment,signed_bundle,tmp_path,monkeypatch):
    bundle,key,_=signed_bundle
    monkeypatch.setenv('OPENAI_API_KEY','fixture-never-copy-provider-key')
    monkeypatch.setenv('HARNESS_STATE_DSN','fixture-never-copy-state-access')
    target=tmp_path/'context'
    value=deployment.prepare(bundle,target,base_image=IMAGE,public_key=key,runtime_uid=12345,runtime_gid=12345)
    assert value['publisher_signature_verified'] and not value['qualification_only']
    assert value['model_requests']==0 and value['source_services_started'] is False
    text=(target/'Dockerfile').read_text()
    assert 'FROM '+IMAGE in text and 'ARG BASE_IMAGE' not in text
    assert '--public-key /build/publisher.pub' in text and '--qualification' not in text
    assert 'ARG RUNTIME_UID=12345' in text
    assert set(p.name for p in target.iterdir())=={'bundle','Dockerfile','publisher.pub','healthcheck.py','.dockerignore','context-manifest.json'}
    assert all(b'fixture-never-copy-' not in p.read_bytes() for p in target.rglob('*') if p.is_file())


def test_unverified_or_changed_artifact_never_creates_a_context(deployment,signed_bundle,tmp_path):
    bundle,key,_=signed_bundle
    (bundle/'web/index.html').write_text('tampered')
    with pytest.raises(ValueError):deployment.prepare(bundle,tmp_path/'context',base_image=IMAGE,public_key=key)
    assert not (tmp_path/'context').exists()


def test_unsigned_is_only_explicit_engineering_preparation(deployment,signed_bundle,tmp_path):
    bundle,_,publish=signed_bundle;publish(unsigned=True)
    with pytest.raises(ValueError):deployment.prepare(bundle,tmp_path/'rejected',base_image=IMAGE)
    value=deployment.prepare(bundle,tmp_path/'engineering',base_image=IMAGE,qualification=True)
    assert value['qualification_only'] and not value['publisher_signature_verified']
    assert '--qualification' in (tmp_path/'engineering/Dockerfile').read_text()


@pytest.mark.parametrize('image',['latest','python:3.11','repo@sha256:'+'x'*64,IMAGE+'\n','user:password@host/image'])
def test_floating_or_malformed_images_cannot_prepare_contexts(deployment,signed_bundle,tmp_path,image):
    bundle,key,_=signed_bundle
    with pytest.raises(ValueError,match='digest'):deployment.prepare(bundle,tmp_path/'context',base_image=image,public_key=key)
    assert not (tmp_path/'context').exists()


@pytest.mark.parametrize('name',['.env','private.key','publisher.pem','auth.json','credentials.json','state.sqlite3'])
def test_even_signed_private_runtime_files_are_not_docker_input(deployment,signed_bundle,tmp_path,name):
    bundle,key,publish=signed_bundle;(bundle/name).write_text('fixture-private');publish()
    with pytest.raises(ValueError,match='Private runtime'):deployment.prepare(bundle,tmp_path/'context',base_image=IMAGE,public_key=key)
    assert not (tmp_path/'context').exists()


def test_nonroot_identity_and_unaliased_new_context_are_required(deployment,signed_bundle,tmp_path):
    bundle,key,_=signed_bundle
    with pytest.raises(ValueError,match='non-root'):
        deployment.prepare(bundle,tmp_path/'context',base_image=IMAGE,public_key=key,runtime_uid=0)
    outside=tmp_path/'outside';outside.mkdir();alias=tmp_path/'alias';alias.symlink_to(outside,target_is_directory=True)
    with pytest.raises(ValueError):deployment.prepare(bundle,alias/'context',base_image=IMAGE,public_key=key)
    assert not (outside/'context').exists()
    with pytest.raises(ValueError):deployment.prepare(bundle,bundle/'context',base_image=IMAGE,public_key=key)


def test_compose_render_pins_runtime_and_has_no_source_or_gateway_service(deployment,tmp_path):
    output=tmp_path/'deployment.yaml';deployment.render_compose(IMAGE,output)
    text=output.read_text()
    assert IMAGE in text and '${HARNESS_IMAGE:' not in text
    assert 'profiles: [operator]' in text and 'migrate-state' not in text
    assert '  postgres:' not in text and '  gateway:' not in text and '  litellm:' not in text
    api=text.split('  api:',1)[1].split('  worker:',1)[0]
    operator=text.split('  operator:',1)[1].split('\nvolumes:',1)[0]
    assert 'native-private' not in api and 'native-private' not in operator
    assert 'HARNESS_OPERATOR_ENV_FILE' not in api
    assert output.stat().st_mode & 0o077==0
    with pytest.raises(ValueError):deployment.render_compose(IMAGE,output)
    with pytest.raises(ValueError):deployment.render_compose('repo:latest',tmp_path/'bad.yaml')


@pytest.mark.parametrize('body,expected',[
    ({'status':'ready','source_services_started':False,'model_request_performed':False},True),
    ({'status':'ready'},False),
    ({'status':'ready','source_services_started':True,'model_request_performed':False},False),
    ({'status':'ready','source_services_started':False,'model_request_performed':True},False),
    ([],False),
])
def test_health_uses_only_source_model_free_loopback_contract(monkeypatch,body,expected):
    health=module('safe_health','product/deployment/healthcheck.py')
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def read(self,limit):assert limit==4097;return json.dumps(body).encode()
    class Opener:
        def open(self,request,timeout):
            assert request.full_url=='http://127.0.0.1:8787/health/ready'
            assert request.get_method()=='GET' and not request.headers
            return Response()
    def factory(*handlers):
        assert handlers[0].proxies=={} and isinstance(handlers[1],health.NoRedirect)
        return Opener()
    monkeypatch.setattr(health,'build_opener',factory)
    assert health.check() is expected


def test_health_failure_never_prints_external_diagnostics(monkeypatch,capsys):
    health=module('safe_health_cli','product/deployment/healthcheck.py')
    def failure(*args,**kwargs):raise ValueError('fixture-sensitive-provider-output')
    monkeypatch.setattr(health,'check',failure)
    assert health.main([])==1
    output=capsys.readouterr();assert output.out=='unavailable\n' and output.err==''


def _archive(bundle,target):
    with zipfile.ZipFile(target,'w') as archive:
        for p in bundle.rglob('*'):
            if p.is_file():archive.write(p,p.relative_to(bundle).as_posix())
    return target


def test_installed_recipe_never_executes_an_unadmitted_bundle(signed_bundle,tmp_path,monkeypatch):
    recipe=module('install_recipe','tools/qualify_product_installation.py')
    bundle,_,publish=signed_bundle;publish(unsigned=True)
    archive=_archive(bundle,tmp_path/'candidate.zip')
    def forbidden(*args,**kwargs):raise AssertionError('Installer was called before admission')
    monkeypatch.setattr(recipe,'_installed_recipe',forbidden)
    output=tmp_path/'recipe.json'
    assert recipe.qualify(archive,output)==1
    value=json.loads(output.read_text())
    assert value['status']=='failed' and value['error_type']=='ProductReleaseError'
    assert value['paid_model_requests']==0 and value['customer_sources_contacted'] is False


def test_recipe_credentials_are_only_synthetic_and_optional_postgres_is_explicit(signed_bundle,tmp_path,monkeypatch):
    recipe=module('install_recipe_environment','tools/qualify_product_installation.py')
    bundle,key,_=signed_bundle;archive=_archive(bundle,tmp_path/'candidate.zip')
    monkeypatch.setenv('OPENAI_API_KEY','fixture-provider-secret')
    monkeypatch.setenv('HARNESS_STATE_DSN','fixture-source-secret')
    def synthetic(*args,**kwargs):
        environment=kwargs['environment']
        assert not set(environment)&{'OPENAI_API_KEY','HARNESS_STATE_DSN','PYTHONPATH'}
        assert kwargs.get('postgres',False) is False
        return {'verified_install':'synthetic_control_only'}
    monkeypatch.setattr(recipe,'_installed_recipe',synthetic)
    output=tmp_path/'recipe.json'
    assert recipe.qualify(archive,output,public_key=key)==0
    result=json.loads(output.read_text())
    assert result['publisher_signature_verified'] and result['temporary_postgres_requested'] is False
    assert result['cleanup']=='completed'


@pytest.mark.parametrize('served_version,status',[('1.2.3','passed'),('9.9.9','failed')])
def test_container_recipe_is_local_networkless_and_cleans_only_owned_resources(tmp_path,monkeypatch,served_version,status):
    recipe=module('container_recipe','tools/qualify_product_container.py')
    identity='b'*32;container='c'*64;calls=[]
    monkeypatch.setattr(recipe,'uuid4',lambda:SimpleNamespace(hex=identity))
    monkeypatch.setattr(recipe.shutil,'which',lambda _: '/usr/bin/docker')
    monkeypatch.setenv('DOCKER_HOST','tcp://unrelated.invalid:2376')
    monkeypatch.setenv('OPENAI_API_KEY','fixture-private-value')
    def run(command,**kwargs):
        assert command[:3]==['/usr/bin/docker','--host','unix:///var/run/docker.sock']
        assert not set(kwargs['env'])&{'DOCKER_HOST','DOCKER_CONTEXT','OPENAI_API_KEY','HARNESS_STATE_DSN'}
        args=command[3:];calls.append(args);value=''
        if args[0]=='run':
            assert args[args.index('--network')+1]=='none' and '--read-only' in args and '--pull' in args
            assert '-p' not in args and '--publish' not in args
            value=container
        elif args[:2]==['inspect',container] and len(args)==2:
            value=json.dumps([{'HostConfig':{'NetworkMode':'none','ReadonlyRootfs':True},'Config':{'User':'harness'}}])
        elif '--format' in args and 'data-harness.qualification' in args[-1]:value=identity
        elif args[0]=='exec' and args[-1]=='manifest':value=json.dumps({'version':served_version})
        return SimpleNamespace(returncode=0,stdout=value)
    monkeypatch.setattr(recipe.subprocess,'run',run)
    output=tmp_path/'container.json'
    assert recipe.qualify('local-image:fixture',output,expected_version='1.2.3')==(0 if status=='passed' else 1)
    result=json.loads(output.read_text());assert result['status']==status and result['cleanup']=='completed'
    assert ['rm','--force',container] in calls
    assert ['volume','rm','harness-qa-'+identity+'-state'] in calls
    assert result['paid_model_requests']==0 and result['existing_state_mounted'] is False


def test_container_failure_never_copies_external_error_or_deletes_unowned_objects(tmp_path,monkeypatch):
    recipe=module('container_recipe_failure','tools/qualify_product_container.py')
    calls=[]
    def fail(command,**kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1,stdout='fixture-private-daemon-diagnostic')
    monkeypatch.setattr(recipe.subprocess,'run',fail)
    output=tmp_path/'failed.json'
    assert recipe.qualify('local-image:fixture',output,expected_version='1.2.3')==1
    assert len(calls)==1
    assert 'fixture-private' not in output.read_text()


def test_ci_actions_are_pinned_and_signing_is_manual_default_branch_only():
    text=(ROOT/'.github/workflows/check.yml').read_text()
    import re
    uses=re.findall(r'uses:\s+([^\s]+)',text)
    assert uses and all(re.fullmatch(r'actions/[a-z-]+@[a-f0-9]{40}',value) for value in uses)
    assert "github.event_name == 'workflow_dispatch' && github.ref == format(" in text
    assert 'unsigned fallback is forbidden' in text and 'environment: release-signing' in text
    assert '--with-disposable-postgres' in text and 'qualify_product_container.py' in text
