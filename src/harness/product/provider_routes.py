"""Authenticated account lifecycle, separate from model tools and business mutations."""
from __future__ import annotations

import inspect
import time
from asyncio import to_thread
from dataclasses import asdict
from uuid import uuid4
from urllib.parse import urlparse
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import Field

from .models import ClosedModel
from .store import ProductError, fingerprint


class ProviderLoginStart(ClosedModel):
    workspace_id: str = Field(min_length=1,max_length=128)


class ProviderLogout(ProviderLoginStart):
    account_id: str = Field(min_length=1,max_length=128)


def account_router(config,store,providers,principal,workspace_for):
    router=APIRouter()

    async def call(name,*args):
        method=getattr(providers,name,None)
        if not callable(method):
            raise ProductError('provider_login_unavailable','La connexion de ce fournisseur n’est pas disponible dans cette version.',503)
        try:
            # Native providers keep their async subprocess lifecycle on the
            # event loop; synchronous account/repository readers use a worker.
            result=method(*args) if inspect.iscoroutinefunction(method) else await to_thread(method,*args)
            return await result if inspect.isawaitable(result) else result
        except ProductError:
            raise
        except Exception as exc:
            code=getattr(exc,'code','provider_login_failed')
            messages={
                'provider_not_configured':'Votre administrateur doit configurer ce fournisseur.',
                'provider_login_not_authorized':'Ce fournisseur n’est pas activé pour cet environnement.',
                'native_workspace_not_configured':'Votre administrateur doit configurer l’organisation autorisée chez ce fournisseur.',
                'native_login_not_qualified':'Le parcours de connexion de ce fournisseur n’est pas encore qualifié pour cette version.',
                'login_capacity_reached':'Trop de connexions sont en cours. Réessayez plus tard.',
                'account_changed_requires_readmission':'Le compte a changé. Actualisez le contexte avant de reprendre.',
            }
            raise ProductError(code,messages.get(code,'La connexion fournisseur n’a pas pu être terminée.'),503) from None

    def public(result):
        if not isinstance(result,dict):
            raise ProductError('invalid_provider_login','Réponse de connexion fournisseur invalide.',502)
        status=result.get('status','pending')
        if status not in {'pending','connected','failed','cancelled','expired','unavailable'}:
            raise ProductError('invalid_provider_login','État de connexion fournisseur invalide.',502)
        answer={'status':status}
        for key in ('login_id','user_code','message','expires_at'):
            if key in result:
                value=result[key]
                if key=='expires_at':
                    if not isinstance(value,(int,float)) or isinstance(value,bool):
                        raise ProductError('invalid_provider_login','Expiration fournisseur invalide.',502)
                elif not isinstance(value,str) or len(value)>2048 or any(ord(c)<32 for c in value):
                    raise ProductError('invalid_provider_login','Réponse fournisseur invalide.',502)
                answer[key]=value
        if result.get('auth_url'):
            u=urlparse(result['auth_url'])
            if u.scheme!='https' or not u.netloc or u.username or u.password or u.fragment:
                raise ProductError('invalid_provider_login','Adresse de connexion fournisseur non admise.',502)
            answer['auth_url']=result['auth_url']
        return answer

    def login_binding(user,workspace,provider,account_id):
        if hasattr(store,'admin'):store.admin.require(user.user_id,workspace.id,'connection.use')
        return {'user_id':user.user_id,'workspace_id':workspace.id,'provider':provider,
                'account_id':account_id,'execution_path':'remote','profile':workspace.profile,
                'policy_version':workspace.policy_version,'role':'main'}

    def queue(user,workspace,provider,account_id,operation):
        from .task_leases import native_account_scope
        if workspace.managed:
            store.authorize_workspace(workspace.id,user.user_id,'connection.use')
        job_id=uuid4().hex
        binding=login_binding(user,workspace,provider,account_id)
        host_id=config.native_host_id
        for account in getattr(providers,'accounts',[]):
            if (account.user_id==user.user_id and account.workspace_id==workspace.id
                    and account.provider==provider and account.account_id==account_id):
                host_id=getattr(account,'native_host_id',None) or host_id
                break
        expires=min(time.time()+600,user.expires_at,user.issued_at+config.max_token_age_seconds)
        binding.update(native_host_id=host_id,principal=asdict(user),auth_operation=operation)
        initial={'login_id':job_id,'status':'pending','expires_at':expires}
        context={'user_id':user.user_id,'workspace_id':workspace.id,
            'provider':provider,'account_id':account_id,'native_host_id':host_id,
            'account_scope':native_account_scope(binding),'operation':operation,'payload_ref':job_id,
            # Permit bounded SDK cleanup after the UI/identity deadline. This
            # grace never authorizes another login or an inference.
            'deadline_at':expires+30}
        job=store.create_native_auth_flow(job_id,binding,initial,context)
        return distributed_status(job['id'],provider,user)

    def distributed_status(login_id,provider,user,*,authorize_completion=True):
        current=flow(login_id,provider,user,authorize_completion=authorize_completion)
        job=store.native_login_dispatch(login_id,user.user_id)
        value=dict(current['public_state'])
        status=job['status']
        if status in ('expired','interrupted'):
            value={'login_id':login_id,'status':'expired','expires_at':current['expires_at'],
                   'message':'La connexion a été interrompue. Faites vérifier cet hôte avant de reprendre.'}
        elif status=='cancelled':
            value={'login_id':login_id,'status':'cancelled','expires_at':current['expires_at']}
        elif status=='failed':
            if value.get('status') not in ('failed','expired','unavailable'):
                value={'login_id':login_id,'status':'failed','expires_at':current['expires_at']}
        elif job.get('cancel_requested'):
            value={'login_id':login_id,'status':'pending','expires_at':current['expires_at'],
                   'message':'Annulation en cours.'}
        from .native_auth_jobs import public_login
        return public_login(value,login_id,current['expires_at'])

    def flow(login_id,provider,user,*,authorize_completion=True):
        value=store.provider_login(login_id,user.user_id,provider)
        workspace=workspace_for(user,value['binding']['workspace_id'])
        if authorize_completion and hasattr(store,'admin'):
            store.admin.require(user.user_id,workspace.id,'connection.use')
        if (value['binding']['policy_version']!=workspace.policy_version
                or value['binding']['profile']!=workspace.profile):
            raise ProductError('provider_login_expired','La politique a changé ; recommencez cette connexion.',409)
        return value

    def cancel_distributed(login_id,provider,user):
        flow(login_id,provider,user,authorize_completion=False)
        store.cancel_native_login(login_id,user.user_id)
        return distributed_status(login_id,provider,user,authorize_completion=False)

    @router.get('/api/v1/connections')
    async def connections(workspace_id: str, user=Depends(principal)):
        workspace=await to_thread(workspace_for,user,workspace_id)
        return await call('public_connections',user.user_id,workspace.id)

    @router.post('/api/v1/providers/{provider}/login',status_code=202)
    async def start(provider:Literal['codex','claude'],body:ProviderLoginStart,user=Depends(principal)):
        workspace=await to_thread(workspace_for,user,body.workspace_id)
        provider_status=await to_thread(providers.status,user.user_id,workspace.id)
        slots=provider_status.get('providers',{}).get(provider,{}).get('accounts',[])
        account_id=slots[0]['account_id'] if slots else fingerprint({'user':user.user_id,'workspace':workspace.id,'provider':provider})[:32]
        binding=login_binding(user,workspace,provider,account_id)
        if getattr(store,'is_postgres',False):
            return await to_thread(queue,user,workspace,provider,account_id,'start')
        result=public(await call('start_login',binding))
        login_id=result.get('login_id')
        if not isinstance(login_id,str) or not login_id:
            raise ProductError('invalid_provider_login','Identifiant de connexion manquant.',502)
        await to_thread(store.save_provider_login,login_id,user.user_id,provider,binding,result)
        return result

    @router.get('/api/v1/providers/{provider}/login/{login_id}')
    async def status(provider:Literal['codex','claude'],login_id:str,user=Depends(principal)):
        if getattr(store,'is_postgres',False):
            return await to_thread(distributed_status,login_id,provider,user)
        current=await to_thread(flow,login_id,provider,user)
        if current['expires_at']<=time.time():
            try:
                await call('cancel_login',current['binding'],login_id)
            except ProductError:
                pass
            result={'login_id':login_id,'status':'expired'}
            await to_thread(store.save_provider_login,login_id,user.user_id,provider,current['binding'],result)
            return result
        result=public(await call('login_status',current['binding'],login_id))
        result['login_id']=login_id
        await to_thread(store.save_provider_login,login_id,user.user_id,provider,current['binding'],result)
        return result

    @router.post('/api/v1/providers/{provider}/login/{login_id}/cancel')
    async def cancel(provider:Literal['codex','claude'],login_id:str,user=Depends(principal)):
        if getattr(store,'is_postgres',False):
            return await to_thread(cancel_distributed,login_id,provider,user)
        current=await to_thread(flow,login_id,provider,user,authorize_completion=False)
        cancelled=await call('cancel_login',current['binding'],login_id)
        if cancelled is not True:
            raise ProductError('provider_login_cancellation_unconfirmed','L’arrêt de cette connexion n’a pas été confirmé.',409)
        result={'login_id':login_id,'status':'cancelled'}
        await to_thread(store.save_provider_login,login_id,user.user_id,provider,current['binding'],result)
        return result

    @router.post('/api/v1/providers/{provider}/logout')
    async def logout(provider:Literal['codex','claude'],body:ProviderLogout,user=Depends(principal)):
        workspace=await to_thread(workspace_for,user,body.workspace_id)
        provider_status=await to_thread(providers.status,user.user_id,workspace.id)
        slots=provider_status.get('providers',{}).get(provider,{}).get('accounts',[])
        if body.account_id not in {slot['account_id'] for slot in slots}:
            raise ProductError('provider_account_denied','Ce compte fournisseur ne vous appartient pas.',403)
        binding=login_binding(user,workspace,provider,body.account_id)
        if getattr(store,'is_postgres',False):
            return JSONResponse(await to_thread(queue,user,workspace,provider,body.account_id,'disconnect'),status_code=202)
        result=await call('logout',binding)
        if not isinstance(result,dict) or result.get('ok') is False or result.get('status') not in {'disconnected','signed_out','completed'}:
            raise ProductError('provider_logout_unconfirmed','La déconnexion du fournisseur n’a pas été confirmée.',503)
        # Native metadata/tokens remain private even if a provider returns extras.
        return {'status':'signed_out','provider':provider}

    return router
