"""Explicit loopback demo infrastructure using the standard local identity service.

The launcher selects this composition in Python. A production JSON configuration
cannot enable it. Native provider credentials are still obtained and checked by
the official provider, in a separate private worker home.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import replace
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlparse

from fastapi.responses import JSONResponse

from .auth import user_identifier
from .config import ProductConfig


DEMO_ISSUER='https://private-local-demo.invalid'
DEMO_GROUP='demo-users'
DEMO_COOKIE='harness-demo-session'
DEMO_MODE='private_local_demo'
DEMO_MARKER='.private-local-demo.json'
DEMO_ACCOUNTS_MARKER='demo_local_accounts_v1'


def demo_subject():
    return 'local-uid-'+str(os.getuid())


class DemoLoopbackBoundary:
    def __init__(self,app):
        self.app=app

    async def __call__(self,scope,receive,send):
        if scope['type']=='http':
            host=(scope.get('client') or ('',0))[0]
            headers=dict(scope.get('headers',[]))
            try:
                local=ipaddress.ip_address(host).is_loopback
            except ValueError:
                local=False
            if not local or any(key in headers for key in (b'forwarded',b'x-forwarded-for',b'x-forwarded-host',b'x-forwarded-proto',b'x-real-ip')):
                await JSONResponse({'detail':{'code':'private_local_demo_only'}},status_code=403)(scope,receive,send)
                return
        await self.app(scope,receive,send)


def _protect_demo_state(config,root):
    if not config.state.is_relative_to(root) or config.state==root:
        raise ValueError('A demo requires its own state directory beneath the demo configuration directory')
    marker=config.state/DEMO_MARKER
    if marker.is_symlink():
        raise ValueError('Demo marker must not be a symlink')
    identity={'schema_version':1,'mode':DEMO_MODE,'issuer':DEMO_ISSUER,'owner_uid':os.getuid()}
    if marker.exists():
        if json.loads(marker.read_text())!=identity:
            raise ValueError('Existing state belongs to a different demo or local owner')
        return
    database=config.state/'product.sqlite3'
    if database.exists():
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for name in ('sessions','tasks','decisions','native_session_state','provider_logins'):
                if name in tables and db.execute('SELECT 1 FROM '+name+' LIMIT 1').fetchone():
                    raise ValueError('Refusing to adopt an existing non-demo conversation/account state')
    config.state.mkdir(parents=True,exist_ok=True,mode=0o700)
    with marker.open('x') as stream:
        os.chmod(marker,0o600)
        json.dump(identity,stream,sort_keys=True)
        stream.write('\n')


def _demo_configuration(config_path,*,port=None):
    from harness.config import Config
    config_path=Path(config_path).resolve()
    root=config_path.parent
    config=ProductConfig.load(config_path)
    if config.host!='127.0.0.1' or config.issuer not in ('',DEMO_ISSUER):
        raise ValueError('The private demo requires an explicit IPv4 loopback configuration and its reserved issuer')
    for origin in config.allowed_origins:
        parsed=urlparse(origin)
        if parsed.hostname not in {'localhost','127.0.0.1'}:
            raise ValueError('A private demo cannot authorize remote browser origins')
    if set(config.allowed_hosts)-{'localhost','127.0.0.1','[::1]'}:
        raise ValueError('A private demo cannot authorize remote hostnames')
    legacy_subjects={demo_subject()+suffix for suffix in ('',':user',':viewer',':user2',':steward')}
    def actor(value):
        return user_identifier(DEMO_ISSUER,value) if value in legacy_subjects else value
    workspaces=tuple(replace(workspace,owner_users=tuple(actor(value) for value in workspace.owner_users),
                             users=tuple(actor(value) for value in workspace.users)) for workspace in config.workspaces)
    selected_port=config.port if port is None else port
    config=replace(config,port=selected_port,issuer=DEMO_ISSUER,operator_groups=(),authentication_mode='local',workspaces=workspaces,
                   allowed_hosts=('127.0.0.1','localhost'),
                   allowed_origins=(f'http://127.0.0.1:{selected_port}',f'http://localhost:{selected_port}'))
    for workspace in config.workspaces:
        if DEMO_GROUP not in workspace.groups or workspace.config_path is None or not workspace.config_path.is_relative_to(root):
            raise ValueError('Every demo workspace must be explicitly local and scoped to demo-users')
        base=Config.load(workspace.config_path)
        if not base.state.is_relative_to(root):
            raise ValueError('Business state must be separate and dedicated to this local demo')
    return config,root


def create_demo_app(config_path:Path|str,providers_path:Path|str|None=None,*,port:int|None=None,provider_manager=None):
    from .app import create_product_app
    from .providers import ProviderManager
    config,root=_demo_configuration(config_path,port=port)
    if provider_manager is None:
        path=Path(providers_path or config.provider_config) if (providers_path or config.provider_config) else None
        if path is None or not path.resolve().is_relative_to(root):
            raise ValueError('A private local provider configuration is required beside the demo configuration')
        provider_manager=ProviderManager.from_file(path,private_local_demo=True)
    workers=getattr(provider_manager,'workers_root',None)
    if workers is not None and (not Path(workers).resolve().is_relative_to(root) or Path(workers).resolve()==root):
        raise ValueError('Native homes must be dedicated to this local demo')
    _protect_demo_state(config,root)
    # The demo uses the same password/session authority as any local deployment.
    # Account creation is an explicit install operation, never a server startup.
    app=create_product_app(config,provider_manager=provider_manager)
    app.state.login.configure_demo_cookie(cookie_name=DEMO_COOKIE)
    app.add_middleware(DemoLoopbackBoundary)
    return app


def bootstrap_demo_accounts(config_path):
    """Install five password accounts once; preserve the historical actor keys.

    Only the explicit demo installer/operator calls this function. Restarting the
    app never creates accounts or regrants assignments removed by an administrator.
    """
    from .admin_service import AdminService
    from .identity import IdentityService
    from .providers import ProviderManager
    from .store import ProductStore,encode
    config,root=_demo_configuration(config_path)
    _protect_demo_state(config,root)
    settings=config.persistence.scoped(config.tenant_id) if config.persistence else None
    store=ProductStore(config.state,persistence=settings)
    try:
        with store.read_db() as db:
            if db.execute('SELECT value FROM meta WHERE key=?',(DEMO_ACCOUNTS_MARKER,)).fetchone():
                return {'status':'already_initialized','accounts_preserved':True}
            preserved_assignments={(row['workspace_id'],row['user_id']) for row in db.execute('SELECT workspace_id,user_id FROM authz_assignments')}
        if config.provider_config and not config.provider_config.resolve().is_relative_to(root):
            raise ValueError('Demo provider configuration must stay beneath the demo directory')
        providers=(ProviderManager.from_file(config.provider_config,private_local_demo=True)
                   if config.provider_config else None)
        accounts=(('admin','','Administrateur',['admin','steward']),
                  ('user1',':user','Utilisateur 1',['user']),
                  ('user2',':user2','Utilisateur 2',['user']),
                  ('viewer1',':viewer','Lecteur',['viewer']),
                  ('steward',':steward','AI Steward',['user','steward']))
        # Ensure collaboration scope before AdminService projects its templates.
        for workspace in config.workspaces:
            if workspace.managed:
                owner=workspace.owner_users[0]
                connections=tuple(connection.id for connection in getattr(providers,'api_connections',{}).values()
                    if workspace.id in connection.workspace_ids and (not connection.tenant_id or connection.tenant_id==config.tenant_id))
                store.ensure_workspace(workspace.id,config.tenant_id,owner,sources=workspace.sources,
                    connections=connections,policy_version=workspace.policy_version)
        service=IdentityService(store,config)
        service.admit_mode()
        items=[]
        for username,suffix,display_name,profiles in accounts:
            actor=user_identifier(DEMO_ISSUER,demo_subject()+suffix)
            items.append(service.bootstrap_local(username,'1234',display_name,user_id=actor,
                force_change=False,credential_admin=username=='admin',demo=True))
        admin=AdminService(store,config,None,providers)
        for username,suffix,display_name,profiles in accounts:
            actor=user_identifier(DEMO_ISSUER,demo_subject()+suffix)
            for workspace in config.workspaces:
                connections=admin._configured_connections(workspace.id)
                if workspace.managed:
                    with store.read_db() as db:
                        member=db.execute('SELECT user_id FROM collab_memberships WHERE workspace_id=? AND user_id=?',
                                          (workspace.id,actor)).fetchone()
                    if member is None:
                        owner=workspace.owner_users[0]
                        store.set_member(workspace.id,owner,actor,'viewer' if username=='viewer1' else 'analyst',
                            sources=workspace.sources,connections=connections,expected_revision=0)
                if (workspace.id,actor) not in preserved_assignments:
                    with store.db() as db:
                        # Existing access changes win, including a suspended account.
                        db.execute("INSERT INTO authz_assignments "
                            "(workspace_id,user_id,profile_ids,sources,connections,revision,status) VALUES(?,?,?,?,?,1,'active') "
                            "ON CONFLICT(workspace_id,user_id) DO UPDATE SET profile_ids=excluded.profile_ids",
                            (workspace.id,actor,encode(profiles),encode(workspace.sources),encode(connections)))
        with store.db() as db:
            db.execute('INSERT INTO meta(key,value) VALUES(?,?)',(DEMO_ACCOUNTS_MARKER,'1'))
            db.execute('UPDATE authz_meta SET revision=revision+1 WHERE id=1')
        return {'status':'initialized','accounts':items,'historical_user_ids_preserved':True}
    finally:
        store.close()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--providers',type=Path)
    parser.add_argument('--port',type=int)
    args=parser.parse_args(argv)
    try:
        app=create_demo_app(args.config,args.providers,port=args.port)
        from .server import run_product_server
        run_product_server(app,host='127.0.0.1',port=app.state.config.port)
        return 0
    except Exception:
        print('Local demo could not start. Verify the dedicated loopback configuration.',file=__import__('sys').stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
