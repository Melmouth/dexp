"""Host-affine SDK login jobs; API replicas share only sanitized public state.

A lost authentication owner is never replayed. The database quarantines its
account until the native host has been reconciled by the operator.
"""
from __future__ import annotations

import asyncio
import inspect
import time

from .native_policy import ProviderAdmissionError


def public_login(result, login_id, expires_at):
    """Closed projection: an SDK response cannot persist credentials or metadata."""
    from urllib.parse import urlsplit
    from .store import ProductError
    if not isinstance(result, dict) or result.get('status') not in {
            'pending', 'connected', 'failed', 'cancelled', 'expired', 'unavailable', 'disconnected'}:
        raise ProductError('invalid_provider_login', 'État de connexion invalide.', 502)
    value = {'login_id': login_id, 'status': result['status'], 'expires_at': expires_at}
    for key in ('auth_url', 'user_code', 'message'):
        item = result.get(key)
        if item is None:
            continue
        if not isinstance(item, str) or not 0 < len(item) <= 2048 or any(ord(c)<32 for c in item):
            raise ProductError('invalid_provider_login', 'Réponse de connexion invalide.', 502)
        if key=='auth_url':
            parsed=urlsplit(item)
            if (parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password
                    or parsed.fragment or parsed.port not in (None,443)):
                raise ProductError('invalid_provider_login', 'Adresse de connexion invalide.', 502)
        if result['status']=='pending' or key=='message':
            value[key]=item
    return value


class NativeAuthCoordinator:
    def __init__(self, config, store, providers, *, admission=None):
        self.config, self.store, self.providers, self.admission = config, store, providers, admission
        self.running = set()
        self.closing = False

    async def _call(self, name, *args):
        method=getattr(self.providers,name,None)
        if not callable(method):
            raise ProviderAdmissionError('provider_login_unavailable')
        value=method(*args)
        return await value if inspect.isawaitable(value) else value

    async def execute(self, claim):
        from .native_login_dispatch import native_login_lease
        from .store import ProductError
        job_id=claim['id']
        context=claim['context']
        owner,generation=claim['owner'],claim['generation']
        caller=asyncio.current_task()
        self.running.add(caller)
        binding=None
        internal_id=None
        terminal='failed'
        error_code=None
        cancelled=False
        async def renew():
            try:
                while True:
                    await asyncio.sleep(max(1,self.config.worker_lease_seconds/3))
                    await asyncio.to_thread(self.store.renew_native_login,job_id,owner,generation,
                                            ttl=self.config.worker_lease_seconds)
            except asyncio.CancelledError:
                raise
            except Exception:
                caller.cancel()
        renewer=asyncio.create_task(renew())
        try:
            with native_login_lease(self.store,job_id,owner,generation):
                record=await asyncio.to_thread(self.store.provider_login,context['payload_ref'],
                                               context['user_id'],context['provider'])
                binding=record['binding']
                if (any(binding.get(key)!=context.get(key) for key in ('user_id','workspace_id','provider','account_id','native_host_id'))
                        or context['native_host_id']!=self.config.native_host_id):
                    raise ProductError('native_login_scope_mismatch','La portée de cette connexion a changé.',409)
                if self.admission is not None:
                    value=self.admission(binding)
                    if inspect.isawaitable(value):
                        await value
                expiry=record['expires_at']
                if context['operation']=='disconnect':
                    result=await self._call('logout',binding)
                    if not isinstance(result,dict) or result.get('status') not in ('disconnected','signed_out','completed'):
                        raise ProductError('provider_logout_unconfirmed','La déconnexion n’est pas confirmée.',503)
                    public=public_login({'status':'disconnected'},job_id,expiry)
                    await asyncio.to_thread(self.store.save_provider_login,job_id,context['user_id'],context['provider'],binding,public)
                    terminal='completed'
                elif context['operation']=='start':
                    started=await self._call('start_login',binding)
                    if not isinstance(started,dict) or not isinstance(started.get('login_id'),str):
                        raise ProductError('invalid_provider_login','Identifiant de connexion manquant.',502)
                    internal_id=started['login_id']
                    result=started
                    while True:
                        job=await asyncio.to_thread(self.store.native_login_dispatch,job_id,context['user_id'])
                        if job.get('cancel_requested') or self.closing:
                            await self._call('cancel_login',binding,internal_id)
                            result={'status':'cancelled'}
                        elif time.time()>=expiry:
                            await self._call('cancel_login',binding,internal_id)
                            result={'status':'expired'}
                        public=public_login(result,job_id,expiry)
                        await asyncio.to_thread(self.store.save_provider_login,job_id,context['user_id'],context['provider'],binding,public)
                        if public['status']!='pending':
                            terminal='completed' if public['status']=='connected' else 'cancelled' if public['status']=='cancelled' else 'failed'
                            break
                        await asyncio.sleep(.2)
                        if self.admission is not None:
                            value=self.admission(binding)
                            if inspect.isawaitable(value):
                                await value
                        result=await self._call('login_status',binding,internal_id)
                else:
                    raise ProductError('native_login_operation_invalid','Opération de connexion invalide.',400)
        except asyncio.CancelledError:
            terminal='interrupted'
            error_code='native_login_owner_interrupted'
            cancelled=True
        except Exception as error:
            error_code=getattr(error,'code','provider_login_failed')
            if binding is not None:
                try:
                    with native_login_lease(self.store,job_id,owner,generation):
                        public=public_login({'status':'failed'},job_id,record['expires_at'])
                        await asyncio.to_thread(self.store.save_provider_login,job_id,context['user_id'],context['provider'],binding,public)
                except Exception:
                    pass  # Ownership loss must not overwrite another generation.
        finally:
            renewer.cancel()
            await asyncio.gather(renewer,return_exceptions=True)
            if binding is not None and internal_id is not None:
                try:
                    await self._call('cancel_login',binding,internal_id)
                except Exception:
                    terminal='interrupted'
                    error_code='native_login_cleanup_unconfirmed'
            if cancelled and error_code!='native_login_cleanup_unconfirmed':
                try:
                    current=await asyncio.to_thread(self.store.native_login_dispatch,job_id,context['user_id'])
                    if self.closing or current.get('cancel_requested'):
                        # A confirmed local stop is a cancellation, rather than
                        # an unknown owner disappearance requiring quarantine.
                        terminal='cancelled'
                        error_code=None
                except Exception:
                    pass
            try:
                await asyncio.to_thread(self.store.finish_native_login,job_id,owner,generation,terminal,error_code)
            finally:
                self.running.discard(caller)
        if cancelled:
            raise asyncio.CancelledError()

    async def close(self):
        self.closing=True
        tasks=[task for task in self.running if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks,return_exceptions=True)
