"""Local credentials use the same web cookie and desktop pairing contract."""
from __future__ import annotations

import hmac
import html
import secrets
import time
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import Field, SecretStr
from starlette.concurrency import run_in_threadpool

from .auth import credential_deadline
from .login import COOKIE, LoginManager, LoginState
from .models import ClosedModel
from .store import ProductError


class LocalLogin(ClosedModel):
    username: str = Field(min_length=1,max_length=128)
    password: SecretStr = Field(min_length=1,max_length=1024)
    desktop_flow: str | None = Field(default=None,min_length=32,max_length=128)


class LocalLoginManager(LoginManager):
    def __init__(self,config,authenticator,**kwargs):
        self.identity=authenticator.identity
        self.secure_cookie=True
        super().__init__(config,authenticator,**kwargs)

    @property
    def configured(self):
        return True

    def configure_demo_cookie(self,cookie_name='harness-demo-session'):
        if self.config.host not in ('127.0.0.1','localhost','::1'):
            raise ValueError('Demo cookies require an explicit loopback server')
        self.cookie_name=cookie_name
        self.secure_cookie=False
        self.deployment_mode='private_local_demo'

    def _safe_config(self):
        # Even pending desktop flows stop immediately after operator cutover.
        with self.identity._db() as db:
            self.identity._mode(db,required='local')

    def cookie_token(self,request):
        return request.cookies.get(self.cookie_name)

    def _issue_cookie(self,response,token,principal,request=None):
        if request is not None:
            previous=request.cookies.get(self.cookie_name)
            if previous and previous!=token:self.identity.revoke_token(previous)
        expiry=credential_deadline(principal,self.config.max_token_age_seconds)
        response.set_cookie(self.cookie_name,token,max_age=max(1,int(expiry-time.time())),
                            secure=self.secure_cookie,httponly=True,samesite='lax',path='/')

    def _complete_callback(self,request,pending,access,principal):
        response=super()._complete_callback(request,pending,access,principal)
        return response

    def _login(self,request,body):
        self._safe_config()
        if body.desktop_flow:
            flow=self.desktop.get(body.desktop_flow)
            if not flow or flow['expires_at']<=time.time():
                raise HTTPException(400,detail={'code':'login_expired'})
        peer=request.client.host if request.client else 'unknown'
        token,principal=self.identity.login(body.username,body.password.get_secret_value(),peer)
        if body.desktop_flow:
            return self._complete_callback(request,LoginState('', '',time.time()+300,body.desktop_flow),token,principal)
        response=JSONResponse({'status':'connected','password_change_required':principal.password_change_required})
        self._issue_cookie(response,token,principal,request)
        return response

    def _form(self,desktop_flow=None,*,message='',status_code=200):
        self._safe_config();self._prune()
        if desktop_flow and desktop_flow not in self.desktop:
            raise HTTPException(400,detail={'code':'login_expired'})
        if len(self.pending)>=1000:raise HTTPException(429,detail={'code':'login_capacity_reached'})
        state=secrets.token_urlsafe(48)
        self.pending[state]=LoginState('', '',time.time()+300,desktop_flow)
        escaped=html.escape(state,quote=True)
        error=('<p role="alert">'+html.escape(message)+'</p>') if message else ''
        response=HTMLResponse('<!doctype html><html lang="fr"><meta charset="utf-8"><title>Connexion Data Explorer</title>'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<style>body{font:16px system-ui;color:#233042;background:#f6f8fa;margin:0;padding:3rem 1rem}'
            'main{max-width:24rem;margin:auto;background:white;padding:2rem;border-radius:12px}'
            'h1{font-size:1.4rem}label{display:block;margin:1rem 0}input{box-sizing:border-box;width:100%;'
            'padding:.7rem;margin-top:.4rem;border:1px solid #bbc7d0;border-radius:6px}'
            'button{background:#006e97;color:white;border:0;border-radius:6px;padding:.8rem 1rem}'
            '[role=alert]{color:#a32020}</style><main><h1>Connexion Data Explorer</h1>'+error+
            '<form method="post" action="/auth/local/form">'
            f'<input type="hidden" name="state" value="{escaped}">'
            '<label>Identifiant <input name="username" autocomplete="username" maxlength="128" required></label>'
            '<label>Mot de passe <input type="password" name="password" autocomplete="current-password" maxlength="1024" required></label>'
            '<button type="submit">Se connecter</button></form></main></html>',status_code=status_code)
        response.set_cookie('__Host-harness-login' if self.secure_cookie else 'harness-demo-login',state,
            max_age=300,secure=self.secure_cookie,httponly=True,samesite='lax',path='/')
        return response

    def _routes(self):
        super()._routes()
        # Keep the existing desktop start/confirmation/exchange implementation;
        # only the provider-specific entry, callback and logout are replaced.
        self.router.routes[:]=[r for r in self.router.routes if r.path not in ('/auth/login','/auth/callback','/auth/logout')]

        @self.router.get('/auth/login')
        def login(desktop_flow:str|None=None):
            return self._form(desktop_flow)

        @self.router.post('/auth/local/login')
        def local_login(request:Request,body:LocalLogin):
            return self._login(request,body)

        @self.router.post('/auth/local/form')
        async def local_form(request:Request):
            raw=await request.body()
            if len(raw)>16384:raise HTTPException(413)
            try:data=parse_qs(raw.decode(),strict_parsing=True)
            except (ValueError,UnicodeError):raise HTTPException(400,detail={'code':'login_failed'}) from None
            state=data.get('state',[''])[0]
            browser=request.cookies.get('__Host-harness-login' if self.secure_cookie else 'harness-demo-login','')
            if not state or not hmac.compare_digest(state,browser):raise HTTPException(400,detail={'code':'login_failed'})
            pending=await run_in_threadpool(self.pending.pop,state,None)
            if not pending or pending.expires<=time.time():raise HTTPException(400,detail={'code':'login_expired'})
            try:body=LocalLogin(username=data.get('username',[''])[0],password=data.get('password',[''])[0],desktop_flow=pending.desktop_id)
            except ValueError:raise HTTPException(400,detail={'code':'login_failed'}) from None
            try:
                response=await run_in_threadpool(self._login,request,body)
            except ProductError as error:
                if error.code not in {'authentication_required','login_rate_limited','login_capacity_reached'}:raise
                message=('Identifiant ou mot de passe incorrect.' if error.code=='authentication_required'
                         else 'Connexion temporairement limitée ; réessayez dans quelques instants.')
                return await run_in_threadpool(self._form,pending.desktop_id,message=message,status_code=error.status)
            if not pending.desktop_id:
                from fastapi.responses import RedirectResponse
                redirected=RedirectResponse('/console/',status_code=303)
                for key,value in response.headers.raw:
                    if key==b'set-cookie':redirected.headers.append('set-cookie',value.decode())
                response=redirected
            response.delete_cookie('__Host-harness-login' if self.secure_cookie else 'harness-demo-login',path='/',secure=self.secure_cookie,httponly=True,samesite='lax')
            return response

        @self.router.post('/auth/logout')
        def logout(request:Request):
            token=self.cookie_token(request)
            if token:self.identity.revoke_token(token)
            response=JSONResponse({'status':'signed_out'})
            response.delete_cookie(self.cookie_name,path='/',secure=self.secure_cookie,httponly=True,samesite='lax')
            return response
