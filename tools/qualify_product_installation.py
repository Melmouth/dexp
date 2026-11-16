#!/usr/bin/env python3
"""Explicit installed-release recipe; disposable product state, no source or model.

The PostgreSQL option starts only a new socket-only qualification cluster. It
never probes, starts or migrates an operator/customer database.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler


ROOT=Path(__file__).resolve().parents[1]


def bundle_tools():
    spec=importlib.util.spec_from_file_location('_qualified_product_bundle',ROOT/'src/harness/product_release.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(command,*,environment,timeout=1800):
    result=subprocess.run([str(item) for item in command],env=environment,
                          stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL,timeout=timeout)
    if result.returncode:
        raise RuntimeError('Installed product recipe command failed')


def _environment(root):
    home=root/'operator-home';home.mkdir(mode=0o700)
    value={key:os.environ[key] for key in ('PATH','SYSTEMROOT','WINDIR') if key in os.environ}
    return {**value,'HOME':str(home),'LANG':'C.UTF-8','PYTHONNOUSERSITE':'1'}


@contextmanager
def _postgres(root,binaries,environment):
    cluster=root/'postgres';cluster.mkdir(mode=0o700)
    data=cluster/'data';sock=cluster/'socket';sock.mkdir(mode=0o700)
    running=False
    def pg(name,*arguments):
        _run([binaries/name,*arguments],environment=environment,timeout=120)
    try:
        pg('initdb','-D',data,'--auth-local=trust','--auth-host=reject','--no-locale','-E','UTF8')
        pg('pg_ctl','-D',data,'-l',cluster/'server.log','-o',"-k "+str(sock)+" -p 55485 -h ''",'start')
        running=True
        import psycopg2
        from psycopg2.extensions import make_dsn
        operator=make_dsn(host=str(sock),port=55485,dbname='postgres')
        with psycopg2.connect(operator) as db,db.cursor() as cursor:
            cursor.execute('CREATE ROLE harness_install_qa_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE')
        app=make_dsn(host=str(sock),port=55485,dbname='postgres',user='harness_install_qa_app')
        yield {'HARNESS_INSTALL_QA_DSN':app,'HARNESS_INSTALL_QA_MIGRATION_DSN':operator}
    finally:
        if running:
            # Fail instead of deleting live cluster files if shutdown fails.
            pg('pg_ctl','-D',data,'-m','fast','stop')


def _health(base,kind):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):
            return None
    with build_opener(ProxyHandler({}),NoRedirect()).open(base+'/health/'+kind,timeout=2) as response:
        if response.status!=200:
            return False
        raw=response.read(4097)
    if len(raw)>4096:
        return False
    value=json.loads(raw)
    return (value.get('status')==('alive' if kind=='live' else 'ready')
            and (kind=='live' or value.get('source_services_started') is False
                 and value.get('model_request_performed') is False))


def _console_assets(base, static):
    """Verify the HTML and its executable assets through the installed HTTP route."""
    opener=build_opener(ProxyHandler({}))
    index=static/'index.html'
    referenced=sorted(set(re.findall(r'(?:src|href)="/console/(assets/[a-zA-Z0-9_.-]+)"',
                                      index.read_text(encoding='utf-8'))))
    suffixes={Path(asset).suffix for asset in referenced}
    if not {'.js','.css'}<=suffixes:
        raise RuntimeError('Installed console entry assets are incomplete')
    for route,path in [('',index),*((asset,static/asset) for asset in referenced)]:
        expected=path.read_bytes()
        with opener.open(base+'/console/'+route,timeout=3) as response:
            if response.status!=200 or response.read(len(expected)+1)!=expected:
                raise RuntimeError('Installed console asset did not match the admitted release')
    return {'index':'passed','entry_assets_verified':len(referenced)}


def _serve_recipe(launcher,config,environment):
    process=subprocess.Popen([str(launcher),'serve','--config',str(config)],env=environment,
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,start_new_session=os.name!='nt')
    try:
        settings=json.loads(config.read_text());base='http://127.0.0.1:'+str(settings['port'])
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if process.poll() is not None:
                raise RuntimeError('Installed backend stopped during readiness')
            try:
                ready=_health(base,'live') and _health(base,'ready')
            except (OSError,ValueError):
                ready=False
            if ready:
                return {'live':'passed','ready':'passed','console':_console_assets(base,Path(settings['static_root']))}
            time.sleep(.1)
        raise RuntimeError('Installed backend did not become ready')
    finally:
        if process.poll() is None:
            if os.name!='nt':
                os.killpg(process.pid,signal.SIGTERM)
            else:
                process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                if os.name!='nt':
                    os.killpg(process.pid,signal.SIGKILL)
                else:
                    process.kill()
                process.wait(timeout=10)


def _installed_profile(prefix,bundle,environment,*,document_outputs=False):
    """Read the fresh interpreter, never the checkout's import environment."""
    selected=json.loads((prefix/'runtime/current.json').read_text())
    extras='data,mcp,product,artifacts'
    locked=bundle/'core/requirements-data-mcp-product-artifacts.txt'
    if selected.get('extras')!=extras or selected.get('requirements_sha256')!=hashlib.sha256(locked.read_bytes()).hexdigest():
        raise RuntimeError('Installed product profile differs from the full admitted lock')
    names=sorted(set(re.findall(r'^([A-Za-z0-9_.-]+)==',locked.read_text(),re.MULTILINE)))
    if not names:raise RuntimeError('Full product lock is empty')
    relative=Path(selected['python'])
    if relative.is_absolute() or '..' in relative.parts:raise RuntimeError('Invalid installed interpreter path')
    script=r'''import importlib,io,json,re,sys
from importlib.metadata import version
from pathlib import Path
from packaging.requirements import Requirement
for name in ("harness.product.app","harness.persistence","harness.transports.mcp","pypdf",
             "openpyxl","reportlab","boto3","psycopg2","fastapi","sqlglot"):
    importlib.import_module(name)
if sys.argv[2]=='yes':
    from harness.product.pdf import render_pdf
    from pypdf import PdfReader
    pdf=render_pdf("# Qualification\n\n```mermaid\nflowchart LR\nA[Source] --> B[Restitution]\n```\n",
                   title="Rendu hors ligne")
    reader=PdfReader(io.BytesIO(pdf))
    if len(reader.pages)!=2 or len(reader.pages[1].images)!=1 or 'Qualification' not in reader.pages[1].extract_text():
        raise RuntimeError('Installed PDF renderer did not produce the expected document')
installed,excluded={},[]
for line in re.findall(r'^([A-Za-z0-9_.-]+==[^\n\\]+)',Path(sys.argv[1]).read_text(),re.MULTILINE):
    requirement=Requirement(line.strip())
    if requirement.marker and not requirement.marker.evaluate():
        excluded.append(requirement.name)
        continue
    observed=version(requirement.name)
    if not requirement.specifier.contains(observed,prereleases=True):
        raise RuntimeError('Installed version differs from the admitted requirement')
    installed[requirement.name]=observed
print(json.dumps({'installed':installed,'excluded':sorted(excluded)},sort_keys=True))
'''
    result=subprocess.run([str(prefix/'runtime'/relative),'-I','-c',script,str(locked),
                           'yes' if document_outputs else 'no'],env=environment,
        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=60)
    if result.returncode or len(result.stdout)>64_000:raise RuntimeError('Installed full product imports failed')
    inventory=json.loads(result.stdout);versions=inventory['installed'];excluded=inventory['excluded']
    if (set(versions)|set(excluded)!=set(names) or set(versions)&set(excluded)
            or any(not isinstance(value,str) for value in versions.values())):
        raise RuntimeError('Installed product distribution inventory differs from its lock')
    return {'extras':extras,'requirements_sha256':selected['requirements_sha256'],
            'locked_distributions':len(names),'installed_distribution_versions':versions,
            'active_locked_distributions':len(versions),'platform_excluded_distributions':excluded,
            'module_imports':'passed','pip_dependency_check':'passed','s3_adapter_imported':True,
            'installed_pdf_with_mermaid':'passed' if document_outputs else 'not_declared'}


def _bootstrap_environment():
    return {**{key:os.environ[key] for key in ('PATH','SYSTEMROOT','WINDIR') if key in os.environ},
            'LANG':'C.UTF-8','PYTHONNOUSERSITE':'1'}


def _offline_network(parent_namespace):
    """Only loopback exists; this applies to pip and every child process."""
    if not sys.platform.startswith('linux') or not parent_namespace:
        raise RuntimeError('Offline qualification requires an isolated Linux network namespace')
    current=os.readlink('/proc/self/ns/net')
    if current==parent_namespace:raise RuntimeError('Network namespace isolation was not established')
    _run([shutil.which('ip') or '/usr/sbin/ip','link','set','lo','up'],environment=_bootstrap_environment(),timeout=10)
    interfaces=sorted(name for _index,name in socket.if_nameindex())
    routes=Path('/proc/net/route').read_text().splitlines()[1:]
    if interfaces!=['lo'] or any(row.strip() for row in routes):
        raise RuntimeError('Offline namespace has an external interface or route')
    with socket.socket() as probe:
        probe.settimeout(1)
        blocked=probe.connect_ex(('198.51.100.1',443))
    if blocked!=errno.ENETUNREACH:raise RuntimeError('External networking was not refused by the namespace')
    return {'mechanism':'linux_user_network_namespace','isolated_from_parent':True,
            'interfaces':interfaces,'external_routes':0,'external_connect_errno':blocked,
            'scope':'all recipe processes; loopback HTTP and Unix-socket PostgreSQL only'}


def _isolated_qualification(archive,output,*,public_key,qualification,with_disposable_postgres,postgres_binary_dir):
    if not sys.platform.startswith('linux') or not shutil.which('unshare') or not shutil.which('ip'):
        raise RuntimeError('Linux unshare and ip are required for network-isolated qualification')
    command=[shutil.which('unshare'),'--user','--map-current-user','--keep-caps','--net',sys.executable,
        Path(__file__).resolve(),'--archive',Path(archive).absolute(),'--output',Path(output).absolute(),
        '--offline','--offline-parent-namespace',os.readlink('/proc/self/ns/net'),
        '--postgres-binary-dir',postgres_binary_dir]
    if public_key:command.extend(['--public-key',Path(public_key).absolute()])
    if qualification:command.append('--qualification')
    if with_disposable_postgres:command.append('--with-disposable-postgres')
    return subprocess.run([str(item) for item in command],env=_bootstrap_environment(),
        stdin=subprocess.DEVNULL,timeout=1800).returncode


def _installed_recipe(root,bundle,manifest,*,public_key,qualification,environment,postgres=False,offline=False):
    prefix=root/'install';workspace=root/'workspace'
    command=[sys.executable,ROOT/'product/installers/install_server.py','--bundle',bundle,
             '--prefix',prefix,'--workspace',workspace,'--state-schema',str(manifest['state_schema'])]
    if public_key:
        command.extend(['--public-key',public_key])
    if qualification:
        command.append('--qualification')
    command.append('--object-storage-s3')
    if offline:command.append('--offline')
    _run(command,environment=environment)
    document_outputs=manifest.get('features',{}).get('versioned_document_outputs') is True
    profile=_installed_profile(prefix,bundle,environment,document_outputs=document_outputs)
    runtime_pointer=(prefix/'runtime/current.json').read_bytes()
    product_pointer=(prefix/'current-product.json').read_bytes()
    marker=workspace/'preserve-operator.txt';marker.write_text('operator-owned fixture\n')
    _run(command,environment=environment)
    if (runtime_pointer!=(prefix/'runtime/current.json').read_bytes()
            or product_pointer!=(prefix/'current-product.json').read_bytes()
            or marker.read_text()!='operator-owned fixture\n'):
        raise RuntimeError('Repeated installation changed an admitted runtime or operator fixture')
    product=json.loads(product_pointer)
    release=prefix/'releases'/product['release']
    if document_outputs:
        _run([shutil.which('bash') or '/bin/bash',release/'reboot-harness.bsh','--help'],
             environment=environment,timeout=10)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    config={'state':str(root/'product-state'),'tenant_id':'installation-qualification',
            'host':'127.0.0.1','port':port,'allowed_hosts':['127.0.0.1','localhost'],
            'allowed_origins':['http://127.0.0.1:'+str(port)],
            'issuer':'https://identity.qualification.invalid','audience':'installation-qualification',
            'jwks_url':'https://identity.qualification.invalid/jwks','workspaces':[],
            'static_root':str(release/'web')}
    if postgres:
        from cryptography.fernet import Fernet
        environment={**environment,'HARNESS_INSTALL_QA_AUTH_KEY':Fernet.generate_key().decode()}
        config.update(persistence={'mode':'postgres','dsn_env':'HARNESS_INSTALL_QA_DSN',
            'migration_dsn_env':'HARNESS_INSTALL_QA_MIGRATION_DSN','application_role':'harness_install_qa_app',
            'namespace':'installation-qualification','auto_migrate':False},
            auth_state_key_env='HARNESS_INSTALL_QA_AUTH_KEY')
    path=root/'server.json';path.write_text(json.dumps(config));path.chmod(0o600)
    launcher=prefix/'runtime/bin/harness-product'
    _run([launcher,'doctor','--config',path],environment=environment,timeout=60)
    if postgres:
        _run([launcher,'migrate-state','--config',path],environment=environment,timeout=120)
    health=_serve_recipe(launcher,path,environment)
    connector_receipt=root/'installed-connectors.json'
    _run([sys.executable,Path(__file__).with_name('installed_connector_recipe.py'),
          '--prefix',prefix,'--root',root/'connector-qualification','--output',connector_receipt,
          '--product-version',manifest['version']],
         environment=environment,timeout=600)
    connectors=json.loads(connector_receipt.read_text())
    return {'verified_install':'passed','repeat_install':'passed','operator_files_preserved':True,
            'doctor_offline':'passed','explicit_postgres_migration':'passed' if postgres else 'not_requested',
            'full_installed_profile':profile,'installer_offline_flag':bool(offline),
            'installed_reset_help':'passed' if document_outputs else 'not_declared',
            'installed_http':health,'installed_connectors':connectors}


def qualify(archive,output,*,public_key=None,qualification=False,with_disposable_postgres=False,
            postgres_binary_dir=Path('/usr/lib/postgresql/16/bin'),offline=False,offline_parent_namespace=None):
    if offline and offline_parent_namespace is None:
        return _isolated_qualification(archive,output,public_key=public_key,qualification=qualification,
            with_disposable_postgres=with_disposable_postgres,postgres_binary_dir=postgres_binary_dir)
    output=Path(output).absolute()
    if output.exists():
        raise ValueError('A new qualification receipt is required')
    tools=bundle_tools();tools._safe_root(output)
    output.parent.mkdir(parents=True,exist_ok=True)
    root=Path(tempfile.mkdtemp(prefix='harness-installed-qa-'));success=False
    report={'status':'failed','scope':'Installed immutable release and disposable product state only',
            'customer_sources_contacted':False,'existing_source_services_started':False,
            'identity_provider_contacted':False,'paid_model_requests':0,
            'temporary_postgres_requested':bool(with_disposable_postgres)}
    try:
        if offline:report['network_isolation']=_offline_network(offline_parent_namespace)
        else:report['network_isolation']={'status':'not_requested','external_network_isolation_proven':False}
        archive_identity=tools.digest(Path(archive))
        bundle=tools.extract_product_archive(Path(archive),root/'bundle')
        manifest=tools.verify_bundle(bundle,public_key,qualification=qualification)
        if tools.digest(Path(archive))!=archive_identity:raise RuntimeError('Qualification archive changed during admission')
        report.update(product_version=manifest['version'],publisher_signature_verified='signature' in manifest,
                      qualification_only=bool(qualification),archive_sha256=archive_identity,
                      archive_file=Path(archive).name)
        environment=_environment(root)
        if with_disposable_postgres:
            with _postgres(root,Path(postgres_binary_dir),environment) as values:
                report['checks']=_installed_recipe(root,bundle,manifest,public_key=public_key,
                    qualification=qualification,environment={**environment,**values},postgres=True,offline=offline)
        else:
            report['checks']=_installed_recipe(root,bundle,manifest,public_key=public_key,
                qualification=qualification,environment=environment,offline=offline)
        report['status']='passed';success=True
    except Exception as exc:
        report['error_type']=type(exc).__name__
    finally:
        # Never erase cluster files if PostgreSQL could still be running.
        live=(root/'postgres/data/postmaster.pid').exists()
        if live:
            report['status']='failed';report['cleanup']='operator_inspection_required'
        else:
            shutil.rmtree(root);report['cleanup']='completed'
        output.write_text(json.dumps(report,indent=2)+'\n')
    return 0 if success and report['status']=='passed' else 1


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--public-key',type=Path)
    parser.add_argument('--qualification',action='store_true')
    parser.add_argument('--offline',action='store_true',help='Isolate Linux networking and install the full profile from admitted bundled wheels only')
    parser.add_argument('--offline-parent-namespace',help=argparse.SUPPRESS)
    parser.add_argument('--with-disposable-postgres',action='store_true')
    parser.add_argument('--postgres-binary-dir',type=Path,default=Path('/usr/lib/postgresql/16/bin'))
    args=parser.parse_args(argv)
    try:
        return qualify(args.archive,args.output,public_key=args.public_key,qualification=args.qualification,
                       with_disposable_postgres=args.with_disposable_postgres,
                       postgres_binary_dir=args.postgres_binary_dir,offline=args.offline,
                       offline_parent_namespace=args.offline_parent_namespace)
    except Exception:
        print('Installed product qualification could not start.',file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
