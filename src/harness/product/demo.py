"""Explicit single-user loopback demo, separate from enterprise authentication.

The launcher selects this composition in Python. A production JSON configuration
cannot enable it. Native provider credentials are still obtained and checked by
the official provider, in a separate private worker home.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import html
import ipaddress
import json
import os
from pathlib import Path
import secrets
import sqlite3
from threading import RLock
import time
from urllib.parse import parse_qs,urlparse

from fastapi import HTTPException,Request
from fastapi.responses import HTMLResponse,JSONResponse,RedirectResponse

from .auth import Principal,credential_deadline,revocation_epoch,user_identifier
from .config import ProductConfig
from .login import LoginManager


DEMO_ISSUER='https://private-local-demo.invalid'
DEMO_GROUP='demo-users'
DEMO_COOKIE='harness-demo-session'
DEMO_MODE='private_local_demo'
DEMO_MARKER='.private-local-demo.json'
DEMO_ADMIN_PROFILE='demo-admin-all'


def demo_subject():
    return 'local-uid-'+str(os.getuid())


class LocalDemoIdentity:
    """Opaque identities minted internally; no client-supplied user or group."""
    def __init__(self,config):
        self.config=config
        self.tokens={}
        self._lock=RLock()

    def _remember(self,principal,now):
        with self._lock:
            self.tokens={token:value for token,value in self.tokens.items() if value.expires_at>now}
            if len(self.tokens)>=1000:
                raise HTTPException(429,detail={'code':'demo_session_capacity_reached'})
            token=secrets.token_urlsafe(48)
            self.tokens[token]=principal
        return token,principal

    def issue(self,identity='admin'):
        now=int(time.time())
        if identity not in ('admin','user','viewer'):
            raise HTTPException(400,detail={'code':'invalid_demo_identity'})
        subject=demo_subject()+('' if identity=='admin' else ':'+identity)
        label={'admin':'Démo locale','user':'Utilisateur','viewer':'Lecteur'}[identity]
        principal=Principal(user_identifier(DEMO_ISSUER,subject),subject,DEMO_ISSUER,
                            label,(DEMO_GROUP,),now,now+self.config.max_token_age_seconds)
        return self._remember(principal,now)

    def renew(self,principal):
        now=int(time.time())
        return self._remember(replace(principal,issued_at=now,
            expires_at=now+self.config.max_token_age_seconds,login_issued_at=revocation_epoch(principal)),now)

    def authenticate(self,token):
        with self._lock:
            principal=self.tokens.get(token)
        if principal is None or principal.expires_at<=time.time():
            raise HTTPException(401,detail={'code':'authentication_required','message':'Ouvrez la démo locale pour poursuivre.'})
        return principal

    def switch_bearer(self, token, current, identity):
        with self._lock:
            if self.authenticate(token)!=current:
                raise HTTPException(401,detail={'code':'identity_changed'})
            temporary,selected=self.issue(identity)
            self.tokens[token]=self.tokens.pop(temporary)
            return selected

    def workspace_ids(self,principal):
        return [w.id for w in self.config.workspaces if self.can_access(principal,w)]

    @staticmethod
    def can_access(principal,workspace):
        return (principal.issuer==DEMO_ISSUER and principal.subject in
                (demo_subject(),demo_subject()+':user',demo_subject()+':viewer')
                and DEMO_GROUP in workspace.groups)

    @staticmethod
    def is_operator(principal):
        return False


class LocalDemoLogin(LoginManager):
    authentication_mode=DEMO_MODE
    deployment_mode=DEMO_MODE
    cookie_name=DEMO_COOKIE

    def __init__(self,*args,**kwargs):
        self._session_lock=RLock()
        super().__init__(*args,**kwargs)

    @property
    def configured(self):
        return True

    def _safe_config(self):
        if self.config.host!='127.0.0.1' or self.config.issuer!=DEMO_ISSUER:
            raise HTTPException(503,detail={'code':'demo_configuration_invalid'})

    def cookie_token(self,request):
        with self._session_lock:
            token,expiry=self.cookies.get(request.cookies.get(DEMO_COOKIE),(None,0))
            return token if expiry>time.time() else None

    def _prune(self):
        with self._session_lock:
            super()._prune()

    def _issue_cookie(self,response,token,principal,request=None):
        session=secrets.token_urlsafe(48)
        expiry=credential_deadline(principal,self.config.max_token_age_seconds)
        with self._session_lock:
            if request is not None:
                self.cookies.pop(request.cookies.get(DEMO_COOKIE),None)
            self.cookies[session]=(token,expiry)
        self._set_cookie(response,session,expiry)

    @staticmethod
    def _set_cookie(response,session,expiry):
        # This cookie name is deliberately different from the production
        # __Host- cookie. Only the explicit loopback demo uses HTTP.
        response.set_cookie(DEMO_COOKIE,session,max_age=max(1,expiry-int(time.time())),
                            secure=False,httponly=True,samesite='strict',path='/')

    def _routes(self):
        # Keep the same proof-bound desktop start/exchange contract. The local
        # confirmation replaces only the enterprise authorization-code journey.
        super()._routes()
        replaced={'/auth/login','/auth/callback','/auth/desktop/confirm','/auth/logout'}
        self.router.routes[:]=[r for r in self.router.routes if getattr(r,'path','') not in replaced]

        @self.router.get('/auth/login')
        async def local_page(desktop_flow:str|None=None):
            self._prune()
            comparison=''
            hidden=''
            if desktop_flow is not None:
                flow=self.desktop.get(desktop_flow)
                if not flow:
                    raise HTTPException(400,detail={'code':'login_expired'})
                comparison='<p>Vérifiez le code dans votre application : <strong>'+html.escape(flow['comparison_code'])+'</strong>.</p>'
                hidden='<input type="hidden" name="desktop_flow" value="'+html.escape(desktop_flow)+'">'
            return HTMLResponse('<!doctype html><html lang="fr"><meta charset="utf-8"><title>Démo locale Data Explorer</title>'
                '<h1>Démo locale privée</h1><p>Cette identité est limitée à cet ordinateur. '
                'Elle ne remplace pas une connexion entreprise.</p>'+comparison+
                '<form method="post" action="/auth/demo/login">'+hidden+
                '<button type="submit">Ouvrir la démo locale</button></form></html>')

        @self.router.post('/auth/demo/login')
        async def local_login(request:Request):
            self._safe_config()
            if request.headers.get('origin') not in self.config.allowed_origins:
                raise HTTPException(403,detail={'code':'origin_required'})
            self._prune()
            raw=await request.body()
            if len(raw)>4096:
                raise HTTPException(413)
            as_json='application/json' in request.headers.get('content-type','')
            try:
                if as_json:
                    data=json.loads(raw or b'{}')
                    if not isinstance(data,dict) or set(data)-{'desktop_flow'}:
                        raise ValueError('Unknown local login field')
                else:
                    fields=parse_qs(raw.decode(),keep_blank_values=True,strict_parsing=True) if raw else {}
                    if set(fields)-{'desktop_flow'} or any(len(v)!=1 for v in fields.values()):
                        raise ValueError('Unknown local login field')
                    data={k:v[0] for k,v in fields.items()}
                flow_id=data.get('desktop_flow')
                if flow_id is not None and (not isinstance(flow_id,str) or flow_id not in self.desktop):
                    raise ValueError('Unknown desktop flow')
            except (ValueError,TypeError,UnicodeError):
                raise HTTPException(400,detail={'code':'invalid_demo_login'}) from None
            token,principal=self.authenticator.issue()
            if flow_id:
                flow=self.desktop[flow_id]
                flow.update(token=token,principal=principal,confirmed=True)
                response=HTMLResponse('<!doctype html><html lang="fr"><meta charset="utf-8"><title>Application connectée</title>'
                                      '<p>Démo locale ouverte. Vous pouvez revenir à votre application.</p></html>')
            elif as_json:
                response=JSONResponse({'status':'connected','identity_mode':DEMO_MODE})
            else:
                response=RedirectResponse('/console/',status_code=303)
            self._issue_cookie(response,token,principal,request)
            return response

        @self.router.post('/auth/demo/renew')
        def local_renew(request:Request):
            self._safe_config()
            if request.headers.get('origin') not in self.config.allowed_origins:
                raise HTTPException(403,detail={'code':'origin_required'})
            if request.headers.get('authorization'):
                raise HTTPException(401,detail={'code':'authentication_required'})
            session=request.cookies.get(DEMO_COOKIE)
            with self._session_lock:
                token=self.cookie_token(request)
                principal=self.authenticator.authenticate(token)
                store=request.app.state.product_store
                if store.revoked(principal):
                    raise HTTPException(401,detail={'code':'identity_revoked','message':'Votre connexion a été révoquée.'})
                # The cookie stays bound to the same browser session and persona.
                # A concurrent tab with that cookie sees the first renewal.
                expiry=credential_deadline(principal,self.config.max_token_age_seconds)
                if expiry-time.time()<=self.config.max_token_age_seconds/2:
                    token,principal=self.authenticator.renew(principal)
                    expiry=credential_deadline(principal,self.config.max_token_age_seconds)
                    self.cookies[session]=(token,expiry)
                response=JSONResponse({'user_id':principal.user_id,'expires_at':expiry})
                self._set_cookie(response,session,expiry)
                return response

        @self.router.post('/auth/logout')
        async def local_logout(request:Request):
            if request.headers.get('origin') not in self.config.allowed_origins:
                raise HTTPException(403,detail={'code':'origin_required'})
            with self._session_lock:
                self.cookies.pop(request.cookies.get(DEMO_COOKIE),None)
            response=JSONResponse({'status':'signed_out'})
            response.delete_cookie(DEMO_COOKIE,path='/',httponly=True,samesite='strict')
            return response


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
        with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for name in ('sessions','tasks','decisions','native_session_state','provider_logins'):
                if name in tables and db.execute('SELECT 1 FROM '+name+' LIMIT 1').fetchone():
                    raise ValueError('Refusing to adopt an existing non-demo conversation/account state')
    config.state.mkdir(parents=True,exist_ok=True,mode=0o700)
    with marker.open('x') as stream:
        os.chmod(marker,0o600)
        json.dump(identity,stream,sort_keys=True)
        stream.write('\n')


def create_demo_app(config_path:Path|str,providers_path:Path|str|None=None,*,port:int|None=None,provider_manager=None):
    from harness.config import Config
    from .app import create_product_app
    from .providers import ProviderManager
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
    selected_port=config.port if port is None else port
    config=replace(config,port=selected_port,issuer=DEMO_ISSUER,operator_groups=(),
                   allowed_hosts=('127.0.0.1','localhost'),
                   allowed_origins=(f'http://127.0.0.1:{selected_port}',f'http://localhost:{selected_port}'))
    for workspace in config.workspaces:
        if DEMO_GROUP not in workspace.groups or workspace.config_path is None or not workspace.config_path.is_relative_to(root):
            raise ValueError('Every demo workspace must be explicitly local and scoped to demo-users')
        base=Config.load(workspace.config_path)
        if not base.state.is_relative_to(root):
            raise ValueError('Business state must be separate and dedicated to this local demo')
    if provider_manager is None:
        path=Path(providers_path or config.provider_config) if (providers_path or config.provider_config) else None
        if path is None or not path.resolve().is_relative_to(root):
            raise ValueError('A private local provider configuration is required beside the demo configuration')
        provider_manager=ProviderManager.from_file(path,private_local_demo=True)
    workers=getattr(provider_manager,'workers_root',None)
    if workers is not None and (not Path(workers).resolve().is_relative_to(root) or Path(workers).resolve()==root):
        raise ValueError('Native homes must be dedicated to this local demo')
    _protect_demo_state(config,root)
    auth=LocalDemoIdentity(config)
    app=create_product_app(config,provider_manager=provider_manager,authenticator=auth,login_factory=LocalDemoLogin)
    # Demo personas are isolated opaque identities. They never exist in the
    # production composition and never borrow the original native account.
    from fastapi import Request
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel, ConfigDict
    from typing import Literal
    from .store import encode
    identities=[{'id':'admin','label':'Administrateur · Steward','profile':'admin'},
                {'id':'user','label':'Utilisateur','profile':'user'},
                {'id':'viewer','label':'Lecteur','profile':'viewer'}]
    store=app.state.product_store
    with store.read_db() as db:
        existing_personas=db.execute("SELECT value FROM meta WHERE key='demo_v08_personas_initialized'").fetchone()
    if not existing_personas:
        for workspace in config.workspaces:
            if not workspace.managed:continue
            owner=workspace.owner_users[0]
            owner=owner if len(owner)==64 and all(c in '0123456789abcdef' for c in owner) else user_identifier(DEMO_ISSUER,owner)
            for identity in identities:
                subject=demo_subject()+('' if identity['id']=='admin' else ':'+identity['id'])
                actor=user_identifier(DEMO_ISSUER,subject)
                with store.read_db() as db:
                    member=db.execute('SELECT user_id FROM collab_memberships WHERE workspace_id=? AND user_id=?',
                                      (workspace.id,actor)).fetchone()
                if member is None:
                    store.set_member(workspace.id,owner,actor,'viewer' if identity['id']=='viewer' else 'analyst',
                        sources=workspace.sources,connections=app.state.admin._configured_connections(workspace.id),expected_revision=0)
    with store.db() as db:
        initialized=db.execute("SELECT value FROM meta WHERE key='demo_v08_personas_initialized'").fetchone()
        for identity in identities if not initialized else []:
            subject=demo_subject()+('' if identity['id']=='admin' else ':'+identity['id'])
            actor=user_identifier(DEMO_ISSUER,subject)
            db.execute('INSERT OR IGNORE INTO authz_users VALUES(?,?,?)',(actor,identity['label'],'active'))
            for workspace in config.workspaces:
                profiles=['admin','steward'] if identity['id']=='admin' else [identity['id']]
                connections=app.state.admin._configured_connections(workspace.id)
                db.execute('INSERT INTO authz_assignments '
                    '(workspace_id,user_id,profile_ids,sources,connections,revision) VALUES(?,?,?,?,?,1) '
                    'ON CONFLICT(workspace_id,user_id) DO UPDATE SET profile_ids=excluded.profile_ids,revision=authz_assignments.revision+1',
                    (workspace.id,actor,encode(profiles),encode(workspace.sources),encode(connections)))
        if not initialized:
            db.execute("INSERT INTO meta(key,value) VALUES('demo_v08_personas_initialized','1')")
            db.execute('UPDATE authz_meta SET revision=revision+1 WHERE id=1')
        # This explicit loopback composition owns its own profile. Never widen
        # the production admin template, user/viewer profiles or other actors.
        from .industrial_permissions import PERMISSIONS
        all_permissions=encode(sorted(PERMISSIONS))
        profile=db.execute('SELECT permissions FROM authz_profiles WHERE id=?',(DEMO_ADMIN_PROFILE,)).fetchone()
        changed=profile is None or profile['permissions']!=all_permissions
        if profile is None:
            db.execute('INSERT INTO authz_profiles VALUES(?,?,?,?,1)',
                (DEMO_ADMIN_PROFILE,'Administrateur démo · Tous les droits',all_permissions,1))
        elif changed:
            db.execute('UPDATE authz_profiles SET permissions=?,revision=revision+1 WHERE id=?',
                (all_permissions,DEMO_ADMIN_PROFILE))
        actor=user_identifier(DEMO_ISSUER,demo_subject())
        for workspace in config.workspaces:
            assignment=db.execute('SELECT profile_ids FROM authz_assignments WHERE workspace_id=? AND user_id=?',
                (workspace.id,actor)).fetchone()
            if assignment is not None and DEMO_ADMIN_PROFILE not in json.loads(assignment['profile_ids']):
                profiles=sorted(set(json.loads(assignment['profile_ids']))|{DEMO_ADMIN_PROFILE})
                db.execute('UPDATE authz_assignments SET profile_ids=?,revision=revision+1 WHERE workspace_id=? AND user_id=?',
                    (encode(profiles),workspace.id,actor))
                changed=True
        if changed:db.execute('UPDATE authz_meta SET revision=revision+1 WHERE id=1')
    # Token administration remains an enterprise operator operation.
    app.router.routes[:]=[r for r in app.router.routes if getattr(r,'path','')!='/api/v1/admin/revoke']
    def demo_principal(request):
        authorization=request.headers.get('authorization','')
        token=authorization[7:] if authorization.startswith('Bearer ') else app.state.login.cookie_token(request)
        user=auth.authenticate(token)
        if store.revoked(user):
            raise HTTPException(401,detail={'code':'identity_revoked'})
        return token,user
    @app.get('/api/v1/demo/identities')
    def demo_identities(request:Request):
        _,user=demo_principal(request)
        current='user' if user.subject==demo_subject()+':user' else 'viewer' if user.subject==demo_subject()+':viewer' else 'admin'
        return {'items':identities,'current_id':current}
    @app.post('/api/v1/demo/identity')
    async def demo_identity(request:Request):
        if request.headers.get('origin') not in config.allowed_origins:
            raise HTTPException(403,detail={'code':'origin_required'})
        body=await request.json()
        if not isinstance(body,dict) or set(body)!={'id'} or body['id'] not in ('admin','user','viewer'):
            raise HTTPException(400,detail={'code':'invalid_demo_identity'})
        login=app.state.login
        with login._session_lock:
            old,user=demo_principal(request)
            bearer=request.headers.get('authorization','').startswith('Bearer ')
            if bearer:
                selected=auth.switch_bearer(old,user,body['id'])
            else:
                token,selected=auth.issue(body['id'])
            response=JSONResponse({'user_id':selected.user_id,'display_name':selected.display_name,
                                  'identity_mode':DEMO_MODE})
            if not bearer:
                login._issue_cookie(response,token,selected,request)
            return response
    app.add_middleware(DemoLoopbackBoundary)
    return app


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
