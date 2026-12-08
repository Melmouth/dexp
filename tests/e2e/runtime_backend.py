"""Isolated HTTP/backend/worker fixture, with an explicit local provider double.

No existing state, user credentials, external sources or model endpoints are used.
The provider submits KM through KnowledgeService under the real authenticated task.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import harness
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import time
import sys
from types import SimpleNamespace

from harness.product.demo import DEMO_GROUP, DEMO_ISSUER, DEMO_MODE, create_demo_app, demo_subject, bootstrap_demo_accounts
from harness.product.auth import user_identifier
from harness.product_admin import initialize_catalog
from harness.knowledge import knowledge_scope


def backend_code_snapshot(repo):
    """Capture packaged behavior, independently of generated release evidence."""
    paths = [path for path in (repo / 'src/harness').rglob('*')
             if path.is_file() and '__pycache__' not in path.parts
             and path.suffix not in ('.pyc', '.pyo') and path.name != 'product_manifest.json']
    paths.append(Path(__file__).resolve())
    files = {path.relative_to(repo).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted(paths)}
    canonical = json.dumps(files, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
    origin=Path(harness.__file__).resolve()
    runtime_files={path.relative_to(origin.parent).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in sorted(origin.parent.rglob('*.py')) if '__pycache__' not in path.parts}
    repo_files={key.removeprefix('src/harness/'): value for key,value in files.items()
                if key.startswith('src/harness/') and key.endswith('.py')}
    differences=sorted(key for key in runtime_files.keys() | repo_files.keys()
                       if runtime_files.get(key)!=repo_files.get(key))
    return {'schema_version': 1, 'captured_at': time.time(),
            'scope': 'src/harness packaged behavior and the explicit backend fixture',
            'excluded': ['__pycache__', '*.pyc', '*.pyo', 'src/harness/product_manifest.json',
                         'generated release schemas and evidence outside src/harness'],
            'tree_sha256': hashlib.sha256(canonical).hexdigest(), 'files': files,
            'runtime_package': {'harness_file': str(origin), 'python_executable': sys.executable,
                                'python_file_count': len(runtime_files),
                                'python_matches_repo': not differences, 'different_python_files': differences}}


class LocalProviderFixture:
    def __init__(self, root):
        self.root = root
        self.calls = 0
        self.app = None
        self.profiles = {'codex': SimpleNamespace(model='local-fixture', model_options={},
            executable_sha256='local-fixture-no-executable', version='local-fixture',
            qualification_sha256='local-fixture-not-provider-qualification',
            catalog_sha256='local-fixture', state=DEMO_MODE)}

    def _verify_profile(self, _):
        # This is exclusively a test injection into create_demo_app, never a product profile.
        return None

    def status(self, user_id=None, workspace_id=None):
        connected=not (self.root/'fixture-account-disconnected').exists()
        return {'providers': {'codex': {'status': DEMO_MODE, 'accounts': [
            {'account_id': 'fixture-personal', 'label': 'Fournisseur local de recette',
             'status': 'connected' if connected else 'signed_out'}] if user_id else []}}}

    def capabilities(self):
        return {'local_fixture': True, 'external_provider_qualification': False}

    def configure_runtime(self, **options):
        self.runtime_options = options

    def set_async_mcp_identity(self, identity):
        self.mcp_identity_async = identity

    def set_consent_handler(self, handler):
        self.handler = handler

    def authorize_binding(self, binding):
        if binding.get('account_id') != 'fixture-personal':
            raise ValueError('Only the isolated fixture account exists')
        return SimpleNamespace(native_host_id='local-fixture')

    async def cancel(self, task_id):
        return True

    async def send(self, binding, text, emit):
        self.calls += 1
        app = self.app
        authority = app.state.knowledge
        workspace = app.state.config.workspace(binding['workspace_id'])
        ctx = authority.context(binding['user_id'], workspace.id, binding['session_id'], binding['task_id'], 'model')
        runtime = app.state.runtime_bridge.runtime(workspace)
        attached=app.state.background_jobs.context(ctx.task_id).get('documents',[])
        def propose():
            with knowledge_scope(ctx), runtime.source_access_policy.actor_scope(
                    store=app.state.product_store, workspace_id=workspace.id, user_id=ctx.actor_id,
                    sources=tuple(ctx.sources), expires_at=binding['principal_expires_at'],
                    session_id=ctx.session_id):
                item = authority.service(workspace.id).propose(kind='annotation',
                    content='Les montants du référentiel de recette sont exprimés hors taxes.',
                    category='warning', scope={'resource': 'data://warehouse/main/fournisseurs'},
                    provenance={'kind': 'local_deterministic_provider_fixture', 'task_id': ctx.task_id,
                                'source': 'Synthetic isolated SQLite table'},
                    idempotency_key='fixture-proposal-' + ctx.task_id, context=ctx)
                if attached:
                    # Repeating the certified fact above must deduplicate. A
                    # distinct durable fixture fact exercises the private review
                    # flow without assuming that duplicate proposals are allowed.
                    item = authority.service(workspace.id).propose(kind='annotation',
                        content='Le référentiel de recette identifie chaque fournisseur par une clé unique.',
                        category='warning', scope={'resource': 'data://warehouse/main/fournisseurs'},
                        provenance={'kind': 'local_deterministic_provider_fixture', 'task_id': ctx.task_id,
                                    'source': 'Synthetic isolated SQLite primary key'},
                        idempotency_key='fixture-distinct-proposal-' + ctx.task_id, context=ctx)
                authority.flush(ctx)
                return item
        item = await asyncio.to_thread(propose)
        read_via_mcp=False
        if attached:
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client
            token=await self.mcp_identity_async(binding)
            async with streamablehttp_client(self.runtime_options['mcp_url'],
                    headers={'Authorization':'Bearer '+token}) as (read_stream,write_stream,_):
                async with ClientSession(read_stream,write_stream) as client:
                    await client.initialize()
                    read=await client.call_tool('file_read',{'path':attached[0]['path']})
                    if read.isError or 'contexte' not in str(read).lower():
                        raise AssertionError('The private MCP did not read the attached synthetic Markdown')
                    read_via_mcp=True
        actor = SimpleNamespace(user_id=ctx.actor_id, issued_at=0, expires_at=binding['principal_expires_at'])
        reference = await asyncio.to_thread(app.state.object_references.inspect, ctx.session_id, actor,
                                             'data://warehouse/main/fournisseurs')
        # Preserve only synthetic fixture diagnostics; no bearer/cookie/auth values are recorded.
        with (self.root/'provider-calls.jsonl').open('a') as stream:
            stream.write(json.dumps({'task_id':ctx.task_id, 'session_id':ctx.session_id,
                'actor_id':ctx.actor_id, 'knowledge_id':item['id'], 'documents_in_prompt':
                'Pièces jointes de cette demande' in text, 'document_read_via_private_mcp':read_via_mcp, 'fixture_only':True})+'\n')
        await emit('assistant.delta', {'text': 'Le référentiel de recette a été consulté.', 'channel':'commentary', 'message_id':'comment-'+ctx.task_id})
        await emit('assistant.message', {'text': f'Les données proviennent de [Fournisseurs]({reference["url"]}).',
            'channel':'final', 'complete':True, 'message_id':'final-'+ctx.task_id, 'sources':[{'label':'Fournisseurs', 'url':reference['url'],
                'reference_id':reference['id'], 'resource':reference['resource']}]})
        return {'ok':True}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--root', type=Path)
    parser.add_argument('--static-root', type=Path,
                        help='Explicit built or installed web directory; defaults to the repository build')
    args=parser.parse_args()
    root=(args.root or Path(tempfile.mkdtemp(prefix='harness-runtime-'))).resolve()
    if not str(root).startswith('/tmp/harness-runtime-') or root.exists() and any(root.iterdir()):
        raise ValueError('The recipe requires a new empty /tmp/harness-runtime-* directory')
    root.mkdir(exist_ok=True, parents=True)
    repo=Path(__file__).resolve().parents[2]
    static_root=(args.static_root or repo/'apps/console/dist/web').resolve()
    if not static_root.is_dir() or not (static_root/'index.html').is_file():
        raise ValueError('The static root must contain a built web index.html')
    snapshot=backend_code_snapshot(repo)
    (root/'backend-code-at-launch.json').write_text(json.dumps(snapshot, indent=2)+'\n')
    sock=socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1',0))
    port=sock.getsockname()[1]
    with sqlite3.connect(root/'source.sqlite3') as db:
        db.executescript('CREATE TABLE fournisseurs(id INTEGER PRIMARY KEY,nom TEXT,montant REAL);'
                         "INSERT INTO fournisseurs VALUES(1,'Atlas',125.0),(2,'Boréal',250.0);")
    workspace=root/'harness.toml'
    workspace.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
        'grants=["read","legacy","data.write","knowledge.propose"]\n'
        '[harness.authorization]\nmode="required"\n'
        '[sources.warehouse]\ndriver="sqlite"\nlocation='+json.dumps(str(root/'source.sqlite3'))+'\n')
    config=root/'server.json'
    config.write_text(json.dumps({'authentication_mode':'local','state':str(root/'product-state'),'host':'127.0.0.1','port':port,
        'issuer':DEMO_ISSUER,'allowed_hosts':['127.0.0.1','localhost'],
        'allowed_origins':[f'http://127.0.0.1:{port}'],
        'static_root':str(static_root),
        'workspaces':[{'id':'business','config_path':str(workspace),'groups':[DEMO_GROUP],
            'capabilities':['read','legacy','knowledge.propose'],'sources':['warehouse'],
            'managed':True,'owner_users':[user_identifier(DEMO_ISSUER,demo_subject())]}]}))
    bootstrap_demo_accounts(config)
    initialize_catalog(config,'business',confirm_source_access=True,idempotency_key='isolated-fixture-bootstrap')
    provider=LocalProviderFixture(root)
    app=create_demo_app(config, provider_manager=provider)
    provider.app=app
    (root/'ready.json').write_text(json.dumps({'url':f'http://127.0.0.1:{port}', 'root':str(root),
        'static_root': str(static_root),
        'scope':'Real backend + built renderer, local synthetic SQLite and explicit provider double; no paid model'},indent=2))
    print(json.dumps({'url':f'http://127.0.0.1:{port}', 'root':str(root)}),flush=True)
    import uvicorn
    uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning')).run(sockets=[sock])


if __name__=='__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
