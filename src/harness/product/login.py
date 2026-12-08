"""Product identity login, separate from native provider account authentication."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import html
import os
import secrets
import time
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from .auth import credential_deadline
from .models import ClosedModel


COOKIE = '__Host-harness-session'


def challenge(value):
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).rstrip(b'=').decode()


class DesktopStart(ClosedModel):
    challenge: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')


class DesktopExchange(ClosedModel):
    flow_id: str = Field(min_length=32, max_length=128)
    verifier: str = Field(pattern=r'^[A-Za-z0-9._~-]{43,128}$')


@dataclass
class LoginState:
    verifier: str
    nonce: str
    expires: float
    desktop_id: str | None = None


class LoginManager:
    cookie_name = COOKIE

    def __init__(self, config, authenticator, *, client_factory=httpx.AsyncClient):
        self.config = config
        self.authenticator = authenticator
        self.client_factory = client_factory
        self.pending = {}
        self.cookies = {}
        self.desktop = {}
        self.router = APIRouter()
        self._routes()

    @property
    def configured(self):
        c = self.config
        return bool(c.authorization_endpoint and c.token_endpoint and c.client_id and c.redirect_uri)

    def _prune(self):
        now = time.time()
        if callable(getattr(self.pending, 'prune', None)):
            for state in (self.pending, self.cookies, self.desktop):
                state.prune()
            return
        self.pending = {k:v for k,v in self.pending.items() if v.expires > now}
        self.cookies = {k:v for k,v in self.cookies.items() if v[1] > now}
        self.desktop = {k:v for k,v in self.desktop.items() if v['expires_at'] > now}

    def cookie_token(self, request):
        value = request.cookies.get(self.cookie_name)
        if not value:
            return None
        token, expiry = self.cookies.get(value, (None, 0))
        return token if expiry > time.time() else None

    def _issue_cookie(self, response, token, principal, request=None):
        if request is not None:
            previous=request.cookies.get(COOKIE)
            if previous:
                self.cookies.pop(previous,None)
        sid = secrets.token_urlsafe(48)
        effective_expiry = credential_deadline(principal, self.config.max_token_age_seconds)
        self.cookies[sid] = (token, effective_expiry)
        response.set_cookie(COOKIE, sid, max_age=max(1, effective_expiry - int(time.time())),
                            secure=True, httponly=True, samesite='lax', path='/')

    def _safe_config(self):
        if not self.configured:
            raise HTTPException(503, detail={'code':'login_not_configured','message':'La connexion entreprise doit être configurée.'})
        for value in (self.config.authorization_endpoint, self.config.token_endpoint, self.config.redirect_uri):
            u = urlparse(value)
            if u.scheme != 'https' or not u.netloc or u.username or u.password or u.fragment:
                raise HTTPException(503, detail={'code':'login_configuration_invalid'})

    def _consume_callback(self, request, state, code, error):
        self._safe_config()
        self._prune()
        pending = self.pending.pop(state, None)
        browser_state = request.cookies.get('__Host-harness-login', '')
        if (not pending or not state or not hmac.compare_digest(state,browser_state)
                or pending.expires <= time.time() or error or not code or len(code)>8192):
            raise HTTPException(400, detail={'code':'login_failed','message':'Connexion expirée ou refusée.'})
        return pending

    def _verify_callback_tokens(self, tokens, pending):
        access = tokens['access_token']
        principal = self.authenticator.authenticate(access)
        # Verify ID token and nonce too, not unverified decoded claims.
        import jwt
        id_token = tokens['id_token']
        key = self.authenticator.keys.get_signing_key_from_jwt(id_token).key
        identity = jwt.decode(id_token, key, algorithms=list(self.config.algorithms),
                              audience=self.config.client_id, issuer=self.config.issuer,
                              options={'require':['iss','aud','sub','exp','iat','nonce']}, leeway=5)
        if identity['sub'] != principal.subject or not hmac.compare_digest(identity['nonce'], pending.nonce):
            raise ValueError('Identity mismatch')
        return access, principal

    def _complete_callback(self, request, pending, access, principal):
        if pending.desktop_id:
            flow = self.desktop.get(pending.desktop_id)
            if not flow or flow['expires_at'] <= time.time():
                raise HTTPException(400, detail={'code':'login_expired'})
            flow.update(token=access, principal=principal, confirm=secrets.token_urlsafe(48),confirmed=False)
            response = HTMLResponse('<!doctype html><html lang="fr"><meta charset="utf-8"><title>Connexion bureau</title>'
                '<h1>Connecter cette application bureau</h1><p>Vérifiez que le code affiché dans votre application est : '
                '<strong>'+html.escape(flow['comparison_code'])+'</strong>.</p><p>Compte : '+html.escape(principal.display_name)+'.</p>'
                '<form method="post" action="/auth/desktop/confirm"><input type="hidden" name="flow_id" value="'+html.escape(pending.desktop_id)+'">'
                '<input type="hidden" name="confirmation" value="'+html.escape(flow['confirm'])+'">'
                '<button type="submit">Connecter mon application bureau</button></form></html>')
        else:
            response = RedirectResponse('/console/', status_code=303)
        self._issue_cookie(response, access, principal,request)
        response.delete_cookie('__Host-harness-login',path='/',secure=True,httponly=True,samesite='lax')
        response.headers['Cache-Control']='no-store'
        return response

    def _confirm_desktop(self, request, raw):
        # Parse a tiny URL-encoded form without requiring multipart support.
        from urllib.parse import parse_qs
        if len(raw)>4096:
            raise HTTPException(413)
        try:
            data=parse_qs(raw.decode(),strict_parsing=True)
        except (ValueError,UnicodeError):
            raise HTTPException(400,detail={'code':'invalid_confirmation'}) from None
        flow_id=data.get('flow_id',[''])[0];confirmation=data.get('confirmation',[''])[0]
        flow=self.desktop.get(flow_id)
        token=self.cookie_token(request)
        if not flow or flow['expires_at']<=time.time() or not flow.get('confirm') or not token:
            raise HTTPException(400,detail={'code':'login_expired'})
        principal=self.authenticator.authenticate(token)
        if (principal.user_id!=flow['principal'].user_id or not hmac.compare_digest(confirmation,flow['confirm'])):
            raise HTTPException(403,detail={'code':'login_scope_mismatch'})
        # One CAS: another API may exchange the pairing immediately after
        # confirmation, so there must be no second write to consumed state.
        flow.update(confirmed=True,confirm=None)
        return HTMLResponse('<!doctype html><html lang="fr"><meta charset="utf-8"><title>Connexion réussie</title>'
                            '<p>Application connectée. Vous pouvez fermer cette page.</p></html>')

    def _routes(self):
        router = self.router

        @router.get('/auth/config')
        def authentication_config():
            return {'mode':getattr(self.config,'authentication_mode','oidc'),'login_url':'/auth/login'}

        @router.get('/auth/login')
        def login(desktop_flow: str | None = None):
            self._safe_config()
            self._prune()
            if len(self.pending) >= 1000:
                raise HTTPException(429, detail={'code':'login_capacity_reached'})
            if desktop_flow and desktop_flow not in self.desktop:
                raise HTTPException(400, detail={'code':'login_expired'})
            state, verifier, nonce = (secrets.token_urlsafe(48) for _ in range(3))
            self.pending[state] = LoginState(verifier, nonce, time.time()+300, desktop_flow)
            params = {'response_type':'code','client_id':self.config.client_id,
                      'redirect_uri':self.config.redirect_uri,'scope':'openid profile',
                      'state':state,'nonce':nonce,'code_challenge':challenge(verifier),'code_challenge_method':'S256'}
            sep = '&' if '?' in self.config.authorization_endpoint else '?'
            response = RedirectResponse(self.config.authorization_endpoint+sep+urlencode(params), status_code=302)
            # Browser-bound state stops login CSRF, including attacker-controlled auth-code responses.
            response.set_cookie('__Host-harness-login', state, max_age=300, secure=True,
                                httponly=True, samesite='lax', path='/')
            return response

        @router.get('/auth/callback')
        async def callback(request: Request, state: str = '', code: str = '', error: str = ''):
            pending = await run_in_threadpool(self._consume_callback, request, state, code, error)
            data = {'grant_type':'authorization_code','client_id':self.config.client_id,
                    'redirect_uri':self.config.redirect_uri,'code':code,'code_verifier':pending.verifier}
            if self.config.client_secret_env:
                secret = os.environ.get(self.config.client_secret_env)
                if not secret:
                    raise HTTPException(503, detail={'code':'login_configuration_invalid'})
                data['client_secret'] = secret
            try:
                async with self.client_factory(timeout=10, follow_redirects=False) as client:
                    response = await client.post(self.config.token_endpoint, data=data)
                    response.raise_for_status()
                    tokens = response.json()
                access, principal = await run_in_threadpool(self._verify_callback_tokens, tokens, pending)
            except Exception:
                raise HTTPException(401, detail={'code':'login_failed','message':'La connexion entreprise a échoué.'}) from None
            return await run_in_threadpool(self._complete_callback, request, pending, access, principal)

        @router.post('/auth/logout')
        def logout(request: Request):
            value = request.cookies.get(COOKIE)
            if value:
                self.cookies.pop(value, None)
            response=JSONResponse({'status':'signed_out'})
            response.delete_cookie(COOKIE,path='/',secure=True,httponly=True,samesite='lax')
            return response

        @router.post('/auth/desktop/start')
        def desktop_start(body: DesktopStart):
            self._safe_config()
            self._prune()
            if len(self.desktop)>=1000:
                raise HTTPException(429,detail={'code':'login_capacity_reached'})
            flow_id=secrets.token_urlsafe(48)
            flow={'challenge':body.challenge,'expires_at':time.time()+300,
                  'comparison_code':f'{secrets.randbelow(1000000):06d}','confirmed':False}
            self.desktop[flow_id]=flow
            return {'flow_id':flow_id,'login_url':'/auth/login?desktop_flow='+flow_id,
                    'expires_at':flow['expires_at'],'comparison_code':flow['comparison_code']}

        @router.post('/auth/desktop/confirm')
        async def desktop_confirm(request: Request):
            raw = await request.body()
            return await run_in_threadpool(self._confirm_desktop, request, raw)

        @router.post('/auth/desktop/exchange')
        def desktop_exchange(request: Request,body: DesktopExchange):
            self._prune()
            flow=self.desktop.get(body.flow_id)
            if not flow or not hmac.compare_digest(challenge(body.verifier),flow['challenge']):
                raise HTTPException(400,detail={'code':'login_expired'})
            if not flow['confirmed']:
                return JSONResponse({'status':'pending'},status_code=202)
            try:
                flow = self.desktop.pop(body.flow_id)
            except KeyError:
                raise HTTPException(400, detail={'code':'login_expired'}) from None
            if (not flow.get('confirmed') or flow['expires_at']<=time.time()
                    or not hmac.compare_digest(challenge(body.verifier),flow['challenge'])):
                raise HTTPException(400,detail={'code':'login_expired'})
            principal=self.authenticator.authenticate(flow['token'])
            response=JSONResponse({'status':'connected'})
            self._issue_cookie(response,flow['token'],principal,request)
            return response
