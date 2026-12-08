"""Authenticated remote product server; the existing MCP remains the business API."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
from dataclasses import asdict,is_dataclass
import json
from pathlib import Path
import time
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .auth import OIDCAuthenticator, credential_deadline
from .config import ProductConfig
from .login import COOKIE, LoginManager
from .models import DecisionCreate, MessageCreate, RevokeUser, SessionCreate, SessionRevision
from .store import ProductError, ProductStore
from .lifecycle import CompositionResources, application_lifespan
from .event_notifications import EventNotifications, wait_for_event
from .presentation_history import PRESENTATION_VERSION, PresentationHistory, filter_document_metadata
from .turn_authority import require_turn_identity


class UnavailableProviders:
    def status(self, user_id=None, workspace_id=None):
        return {'providers':{p:{'status':'unqualified','reason':'provider_not_configured','accounts':[]}
                             for p in ('codex','claude')}}

    def capabilities(self):
        return {'available':False,'reason':'provider_not_configured'}

    def authorize_binding(self, binding):
        raise ProductError('provider_not_configured','Ce moteur doit être configuré et qualifié.',503)

    async def send(self, context, text, emit):
        raise ProductError('provider_not_configured','Ce moteur doit être configuré et qualifié.',503)

    async def cancel(self, task_id):
        return False


def _provider_error(exc):
    if isinstance(exc, ProductError):
        return exc
    from .execution_errors import error_payload
    failure = error_payload(exc)
    return ProductError(failure['code'], failure['message'], 503)


def create_product_app(config: ProductConfig, *, provider_manager=None, authenticator=None,
                       login_client_factory=None, runtime_factory=None, login_factory=None, connector_registry=None):
    """Release acquired resources if trusted configuration fails to compose."""
    resources = CompositionResources()
    try:
        return _compose_product_app(config, resources=resources, provider_manager=provider_manager,
            authenticator=authenticator, login_client_factory=login_client_factory,
            runtime_factory=runtime_factory, login_factory=login_factory, connector_registry=connector_registry)
    except BaseException as error:
        resources.rejected(error)
        raise


def _compose_product_app(config: ProductConfig, *, resources: CompositionResources, provider_manager=None,
                         authenticator=None, login_client_factory=None, runtime_factory=None,
                         login_factory=None, connector_registry=None):
    """Compose only trusted injections. Production never creates a fake model or identity."""
    if config.static_root is not None and not (Path(config.static_root).resolve()/'index.html').is_file():
        raise ValueError('static_root must contain a built index.html')
    persistence = config.persistence.scoped(config.tenant_id) if config.persistence is not None else None
    store=ProductStore(config.state, persistence=persistence)
    resources.own('product store', lambda: store.close())
    from .identity import IdentityAuthenticator, IdentityService
    identity=IdentityService(store,config)
    identity.admit_mode()
    # Preserve trusted fixture injections while production always uses the
    # persisted identity authority, including stable federated identity links.
    auth=(IdentityAuthenticator(config,identity,authenticator)
          if authenticator is None or isinstance(authenticator,OIDCAuthenticator) else authenticator)
    distributed = bool(getattr(store, 'is_postgres', False))
    if provider_manager is None:
        try:
            from .providers import ProviderManager
            provider_manager=(ProviderManager.from_file(config.provider_config, **({'account_registry':store} if distributed else {}))
                              if config.provider_config else UnavailableProviders())
        except ImportError:
            provider_manager=UnavailableProviders()
    providers=provider_manager
    if hasattr(providers,'api_connections'):
        providers.tenant_id=config.tenant_id
    worker_id = config.native_host_id + ':' + uuid4().hex
    for workspace in config.workspaces:
        if workspace.managed:
            if not workspace.owner_users:
                raise ValueError('Managed workspaces require explicit bootstrap owners')
            from .auth import user_identifier
            owners = [value if config.authentication_mode=='local' or
                      len(value) == 64 and all(c in '0123456789abcdef' for c in value)
                      else identity.resolve_oidc_user_id(config.issuer,value) for value in workspace.owner_users]
            connections = tuple(connection.id for connection in getattr(providers,'api_connections',{}).values()
                if workspace.id in connection.workspace_ids and (not connection.tenant_id or connection.tenant_id==config.tenant_id))
            initialized = store.ensure_workspace(workspace.id, config.tenant_id, owners[0],
                sources=workspace.sources, connections=connections,policy_version=workspace.policy_version)
            if initialized.get('created'):
                for owner in owners[1:]:
                    store.set_member(workspace.id,owners[0],owner,'owner',sources=workspace.sources,
                                     connections=connections,expected_revision=0)
    from .admin_service import AdminService
    if connector_registry is None:
        from harness.connectors import default_registry
        connector_registry = default_registry()
    admin=AdminService(store,config,auth,providers,connector_registry=connector_registry)
    if callable(getattr(providers,'set_connection_scope',None)):
        providers.set_connection_scope(admin.connection_in_scope)
    object.__setattr__(config,'workspace',admin.workspace)
    store.admin=admin
    history=PresentationHistory(store)
    notifications=EventNotifications(store)
    resources.own('event notifications', lambda: notifications.close())
    from .artifacts import ArtifactRepository, FileObjects, S3Objects, ObjectStorageConfig
    object_config = config.object_storage or ObjectStorageConfig()
    objects = (S3Objects(object_config) if object_config.driver=='s3' else
               FileObjects(object_config.root or config.state/'private'/'objects'))
    if distributed:
        from .artifacts import filesystem_identity
        if object_config.driver=='filesystem':
            store.admit_storage_location('objects',filesystem_identity(objects.root))
        if config.execution_role in ('combined','worker'):
            for workspace in config.workspaces:
                file_root=workspace.conversation_files_root or config.state/'private'/'conversations'
                store.admit_storage_location('conversation-files:'+workspace.id,filesystem_identity(file_root))
    artifacts = ArtifactRepository(store,objects,maximum=object_config.max_bytes)
    store.artifacts = artifacts
    from .background_jobs import ProductJobs
    jobs=ProductJobs(store,config)
    from .runtime_bridge import RuntimeBridge, MCPBroker
    private_roots=[getattr(providers,'workers_root')] if getattr(providers,'workers_root',None) else []
    bridge=RuntimeBridge(config,store,private_roots=private_roots,connector_registry=connector_registry)
    resources.own('runtime bridge', lambda: bridge.close())
    from .catalog_maintenance import CatalogMaintenance
    catalog_maintenance=CatalogMaintenance(config,store,bridge)
    broker=MCPBroker(config,bridge,store)
    if callable(getattr(providers,'configure_runtime',None)):
        providers.configure_runtime(mcp_url=f'http://127.0.0.1:{config.port}/internal/mcp',
                                    mcp_identity=broker.identity,workspace_admission=bridge.admit,
                                    native_host_id=config.native_host_id,
                                    **({'account_registry':store} if distributed else {}))
        configure_async_identity=getattr(providers,'set_async_mcp_identity',None)
        if callable(configure_async_identity):
            configure_async_identity(broker.identity_async)
    if runtime_factory is None:
        runtime_factory=bridge.runtime
    kwargs={'client_factory':login_client_factory} if login_client_factory else {}
    from .local_login import LocalLoginManager
    login=(login_factory or (LocalLoginManager if config.authentication_mode=='local' else LoginManager))(config,auth,**kwargs)
    login.authentication_mode=config.authentication_mode
    if distributed:
        from .auth_state import configure_shared_login
        configure_shared_login(login, store, config.auth_state_key_env)
    running={}
    authentication_jobs={}
    native_auth_coordinator=None
    consent_waiters={}
    stopping=asyncio.Event()

    @asynccontextmanager
    async def lifespan(app):
        async with application_lifespan(store=store, providers=providers,
                bridge=bridge, broker=broker, notifications=notifications,
                catalog_maintenance=catalog_maintenance, dispatcher=dispatcher,
                native_auth_coordinator=lambda: native_auth_coordinator,
                stopping=stopping, running=running, authentication_jobs=authentication_jobs,
                distributed=distributed):
            yield

    manifest=json.loads((Path(__file__).parent.parent/'product_manifest.json').read_text())
    app=FastAPI(title=manifest['display_name'],version=manifest['version'],lifespan=lifespan,
                docs_url=None,redoc_url=None,openapi_url=None)
    app.state.runtime_bridge=bridge
    app.state.mcp_broker=broker
    app.state.product_store=store
    app.state.identity_service=identity
    app.state.providers=providers
    app.state.config=config
    app.state.login=login
    app.state.shutdown_event=stopping
    app.state.presentation_history=history
    app.state.event_notifications=notifications
    app.state.artifacts=artifacts
    app.state.admin=admin
    app.state.background_jobs=jobs
    app.state.catalog_maintenance=catalog_maintenance
    from .http_security import RequestBodyLimit
    app.add_middleware(RequestBodyLimit)
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=list(config.allowed_hosts))
    if config.allowed_origins:
        app.add_middleware(CORSMiddleware,allow_origins=list(config.allowed_origins),allow_credentials=True,
                           allow_methods=['GET','POST','PUT','DELETE'],allow_headers=['Authorization','Content-Type','Last-Event-ID','Idempotency-Key','X-Harness-Actor','X-Harness-Tenant'])

    @app.middleware('http')
    async def boundary(request,call_next):
        if stopping.is_set():
            return JSONResponse({'detail':{'code':'server_stopping'}},status_code=503)
        origin=request.headers.get('origin')
        if origin and origin not in config.allowed_origins:
            return JSONResponse({'detail':{'code':'origin_denied'}},status_code=403)
        application_path=request.scope.get('path','').removeprefix(request.scope.get('root_path',''))
        if request.method=='POST' and application_path in {'/auth/local/login','/auth/local/form'} and not origin:
            return JSONResponse({'detail':{'code':'origin_required'}},status_code=403)
        if request.method not in ('GET','HEAD','OPTIONS') and request.cookies.get(getattr(login,'cookie_name',COOKIE)) and not origin:
            return JSONResponse({'detail':{'code':'origin_required'}},status_code=403)
        length=request.headers.get('content-length')
        if length:
            try:
                from .http_security import request_limit
                if int(length)>request_limit(request.url.path):
                    return JSONResponse({'detail':{'code':'request_too_large'}},status_code=413)
            except ValueError:
                return JSONResponse({'detail':{'code':'invalid_content_length'}},status_code=400)
        response=await call_next(request)
        response.headers['X-Content-Type-Options']='nosniff'
        # Chromium sends Origin:null for form navigation under no-referrer.
        # These same-origin confirmation pages need a real Origin for CSRF
        # checks; same-origin still suppresses referrers to external sites.
        application_path=request.scope.get('path','').removeprefix(request.scope.get('root_path',''))
        confirmation_page=(application_path in {'/auth/login','/auth/callback','/auth/desktop/confirm','/auth/local/login','/auth/local/form'}
            and 'text/html' in response.headers.get('content-type',''))
        response.headers['Referrer-Policy']='same-origin' if confirmation_page else 'no-referrer'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers['Cache-Control']='no-store'
        return response

    @app.exception_handler(ProductError)
    async def product_error(request,exc):
        detail={'code':exc.code,'message':exc.message}
        if exc.details is not None:
            detail['details']=exc.details
        return JSONResponse({'detail':detail},status_code=exc.status)

    from fastapi.exceptions import RequestValidationError
    from fastapi.exception_handlers import request_validation_exception_handler

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request,exc):
        path=request.scope.get('path','').removeprefix(request.scope.get('root_path',''))
        if path.startswith(('/auth/local/','/api/v1/admin/identities')) or path=='/api/v1/me/password':
            # Pydantic's default errors embed rejected input, including secrets.
            return JSONResponse({'detail':[
                {'type':error['type'],'loc':error['loc'],'msg':error['msg']}
                for error in exc.errors()]},status_code=422)
        return await request_validation_exception_handler(request,exc)

    @app.exception_handler(ConnectionError)
    async def state_unavailable(request,exc):
        return JSONResponse({'detail':{'code':'state_unavailable',
            'message':'Le service de stockage est momentanément indisponible.'}},status_code=503)

    def request_credential(request):
        authorization=request.headers.get('authorization','')
        if authorization:
            if not authorization.startswith('Bearer '):
                raise HTTPException(401,detail={'code':'authentication_required'})
            token=authorization[7:]
        else:
            token=login.cookie_token(request)
        if not token:
            raise HTTPException(401,detail={'code':'authentication_required','message':'Connexion requise.'})
        return token

    def require_current_identity(user):
        if isinstance(auth,IdentityAuthenticator):
            identity.revalidate(user)
        if store.revoked(user):
            raise ProductError('identity_revoked','Votre connexion a été révoquée.',401)
        if store.clock()>=credential_deadline(user,config.max_token_age_seconds):
            raise ProductError('identity_expired','Votre connexion a expiré.',401)

    def principal(request:Request):
        user=auth.authenticate(request_credential(request))
        require_current_identity(user)
        expected_actor=request.headers.get('x-harness-actor')
        expected_tenant=request.headers.get('x-harness-tenant')
        if ((expected_actor is not None and expected_actor!=user.user_id) or
                (expected_tenant is not None and expected_tenant!=config.tenant_id)):
            raise ProductError('identity_changed','La connexion a changé ; reconnectez cette vue.',401)
        application_path=request.scope.get('path','').removeprefix(request.scope.get('root_path',''))
        if user.password_change_required and application_path not in {'/api/v1/me','/api/v1/me/password'}:
            raise ProductError('password_change_required','Choisissez un nouveau mot de passe avant de continuer.',403)
        if hasattr(store,'observe_identity'):
            store.observe_identity(user)
        admin.observe(user)
        return user

    def workspace_for(user,workspace_id):
        workspace=config.workspace(workspace_id)
        if not workspace:
            raise ProductError('workspace_denied','Vous ne disposez pas de cet espace.',403)
        if workspace.managed:
            return store.effective_workspace(workspace,user)
        if config.authentication_mode=='local':
            admin.require(user.user_id,workspace.id,'conversation.read')
            return workspace
        if not auth.can_access(user,workspace):
            raise ProductError('workspace_denied','Vous ne disposez pas de cet espace.',403)
        return workspace

    def accessible_workspaces(user):
        result=[]
        for workspace in admin.workspaces_for(user):
            try:
                result.append(workspace_for(user,workspace.id))
            except ProductError:
                pass
        return result

    if distributed:
        from .native_auth_jobs import NativeAuthCoordinator
        def admit_native_auth(binding):
            from .auth import Principal
            values=dict(binding.get('principal') or {})
            values['groups']=tuple(values.get('groups',()))
            user=Principal(**values)
            require_current_identity(user)
            if user.password_change_required:
                raise ProductError('password_change_required','Choisissez un nouveau mot de passe.',403)
            workspace=workspace_for(user,binding['workspace_id'])
            admin.require(user.user_id,workspace.id,'connection.use')
            if workspace.policy_version!=binding['policy_version'] or workspace.profile!=binding['profile']:
                raise ProductError('provider_login_expired','Les droits ont changé ; recommencez la connexion.',409)
            if workspace.managed:
                store.authorize_workspace(workspace.id,user.user_id,'connection.use')
        native_auth_coordinator=NativeAuthCoordinator(config,store,providers,admission=admit_native_auth)
        app.state.native_auth_coordinator=native_auth_coordinator

    if callable(getattr(providers,'set_connection_admission',None)):
        def connection_admission(binding,connection):
            store.can_use_connection(binding['user_id'],binding['workspace_id'],connection.id)
            if binding.get('session_id'):
                session=store.session(binding['session_id'],binding['user_id'])
                if session['binding_id']!=binding['binding_id']:
                    raise ProductError('session_revision_conflict','Cette conversation a changé.',409)
                store.authorize_session(binding['session_id'],binding['user_id'],write=True)
                store.require_actor_binding(binding['session_id'],binding['user_id'])
            return True
        providers.set_connection_admission(connection_admission)

    def admission_fingerprint(workspace,provider,account_id,user_id):
        from .store import fingerprint
        profile=getattr(providers,'profiles',{}).get(provider)
        profile_data=asdict(profile) if profile is not None and is_dataclass(profile) else profile
        account_data=None
        for account in getattr(providers,'accounts',()):
            if (getattr(account,'user_id',None)==user_id and getattr(account,'workspace_id',None)==workspace.id
                    and getattr(account,'provider',None)==provider and getattr(account,'account_id',None)==account_id):
                account_data={key:getattr(account,key,None) for key in
                    ('user_id','workspace_id','provider','account_id','native_identity_sha256','native_workspace_id','native_host_id')}
                break
        workspace_data=asdict(workspace)
        workspace_data['label']=admin.admission_label(workspace.id)
        value={'manifest':manifest,'workspace':workspace_data,'provider':provider,
               'account_id':account_id,'profile':profile_data,'native_account':account_data}
        if workspace.config_path:
            try:
                value['workspace_config_sha256']=hashlib.sha256(workspace.config_path.read_bytes()).hexdigest()
                from harness.config import Config as HarnessConfig
                from .source_identity import identities
                declared=HarnessConfig.load(workspace.config_path,connector_registry=bridge.connector_registry)
                value['effective_sources']=identities(declared.sources,declared.workspace,workspace.source_namespaces,connector_registry=bridge.connector_registry)
            except OSError:
                raise ProductError('workspace_configuration_unavailable','La configuration de cet espace est indisponible.',503) from None
        # Paths are identities, never file content or credentials sent to a model.
        normalized=json.loads(json.dumps(value,sort_keys=True,default=lambda x:str(x) if isinstance(x,Path) else None))
        return fingerprint(normalized)

    def _owned_session(session_id,user, *, execute=False):
        session=store.session(session_id,user.user_id)
        workspace=workspace_for(user,session['workspace_id'])
        admin.require(user.user_id,workspace.id,'conversation.execute' if execute else 'conversation.read')
        if execute:admin.require(user.user_id,workspace.id,'connection.use')
        if hasattr(store,'knowledge_authority'):
            store.knowledge_authority.authorize_conversation(session_id,user.user_id,purpose='exploit' if execute else 'history')
        if hasattr(store, 'authorize_session'):
            store.authorize_session(session_id, user.user_id, write=execute)
        # Reading history remains available when a provider/profile changes.
        # New work still requires current admission, policy and credentials.
        if not execute:
            return session
        binding=store.binding(session['binding_id'])
        if binding['user_id'] != user.user_id:
            raise ProductError('own_connection_required', 'Choisissez votre connexion pour contribuer à cette conversation.', 409)
        expected=admission_fingerprint(workspace,session['provider'],session['account_id'],user.user_id)
        if (binding['policy_version']!=workspace.policy_version or binding['profile']!=workspace.profile
                or binding.get('admission_fingerprint')!=expected):
            raise ProductError('session_readmission_required','La politique a changé ; reconnectez cette conversation.',409)
        return session

    def owned_session(session_id,user, *, execute=False):
        with admin.evaluation():
            return _owned_session(session_id,user,execute=execute)

    def authorize_action(user,workspace_id,permission,session_id=''):
        actor=getattr(user,'user_id',user)
        effective=admin.require(actor,workspace_id,permission)
        if session_id:
            knowledge.authorize_conversation(session_id,actor)
        return effective

    def can_read_documents(session, user):
        try:
            authorize_action(user,session['workspace_id'],'document.read',session_id=session['id'])
        except ProductError as error:
            if error.code != 'permission_denied':
                raise
            return False
        return True

    def present_documents(items, session, user):
        filter_document_metadata(items, lambda: can_read_documents(session,user))

    from .knowledge_authority import ProductKnowledge
    knowledge=ProductKnowledge(config,store,bridge,admin,workspace_for)
    store.knowledge_authority=knowledge
    broker.knowledge=knowledge
    admin.policy_reader=knowledge.policy_reader
    admin.policy_writer=knowledge.policy_writer
    app.state.knowledge=knowledge
    from .document_routes import mount_document_routes
    documents=mount_document_routes(app,config,store,artifacts,principal,owned_session,runtime_factory,
        create_job=jobs.create,authorize_action=authorize_action)
    broker.documents=documents
    app.state.documents=documents
    from .object_reference_routes import mount_object_reference_routes
    references=mount_object_reference_routes(app,config,store,artifacts,principal,owned_session,runtime_factory,
        authorize_action=authorize_action,knowledge_reader=knowledge.annotation_reader)
    app.state.object_references=references
    from .admin_routes import mount_admin_routes
    mount_admin_routes(app,admin,principal)
    from .identity_routes import mount_identity_routes
    mount_identity_routes(app,identity,principal)

    async def request_consent(binding,params):
        sid,tid=binding['session_id'],binding['task_id']
        try:
            await asyncio.to_thread(require_turn_identity,store,binding)
        except ProductError:
            return {'action':'cancel','content':None}
        session=(await asyncio.to_thread(store.session, sid,binding['user_id']))
        if (await asyncio.to_thread(store.task, tid,binding['user_id']))['status'] not in ('queued','running','waiting','finalizing'):
            return {'action':'cancel','content':None}
        if session['binding_id']!=binding['binding_id']:
            return {'action':'cancel','content':None}
        if params.get('requestedSchema')!={'type':'object','properties':{},'additionalProperties':False}:
            (await asyncio.to_thread(store.event, sid,'consent.unavailable',{'code':'unsupported_consent_form',
                'message':'Ce formulaire de confirmation n’est pas pris en charge par cette version.'},tid))
            return {'action':'cancel','content':None}
        # RPC request IDs change on reconnection. Consent belongs to the exact
        # content and logical task, rather than a delivery ID or a worker token.
        from .store import fingerprint
        content={key:value for key,value in params.items() if key not in ('request_id','id','relatedRequestId','related_request_id')}
        request_key=fingerprint(content)
        decision=(await asyncio.to_thread(store.request_decision, session,tid,request_key,content,config.consent_ttl_seconds))
        waiter=asyncio.Event()
        consent_waiters[decision['id']]=waiter
        (await asyncio.to_thread(store.task_state, tid,'waiting'))
        try:
            # Register waiter before checking again to avoid a first-decision race.
            current=(await asyncio.to_thread(store.decision, decision['id']))
            while current['status']=='pending':
                if (current['expires_at'] <= time.time() or stopping.is_set()
                        or (await asyncio.to_thread(store.task, tid,binding['user_id']))['status'] not in ('queued','running','waiting','finalizing')):
                    return {'action':'cancel','content':None}
                try:
                    await asyncio.wait_for(waiter.wait(),timeout=0.25)
                except asyncio.TimeoutError:
                    pass
                waiter.clear()
                current=(await asyncio.to_thread(store.decision, decision['id']))
            current=(await asyncio.to_thread(store.decision, decision['id']))
            if current['status'] not in ('accept','decline','cancel'):
                return {'action':'cancel','content':None}
            await asyncio.to_thread(require_turn_identity,store,binding)
            if (current['expires_at']<=time.time()
                    or (await asyncio.to_thread(store.session,sid,binding['user_id']))['binding_id']!=binding['binding_id']):
                return {'action':'cancel','content':None}
            return {'action':current['status'],'content':{}}
        except (asyncio.TimeoutError,ProductError):
            return {'action':'cancel','content':None}
        finally:
            consent_waiters.pop(decision['id'],None)
            (await asyncio.to_thread(store.task_state, tid,'running'))

    if callable(getattr(providers,'set_consent_handler',None)):
        providers.set_consent_handler(request_consent)

    from .turn_execution import TurnDependencies, TurnExecutor
    turn_executor = TurnExecutor(TurnDependencies(
        config=config, store=store, admin=admin, broker=broker, history=history,
        providers=providers, jobs=jobs, documents=documents, knowledge=knowledge,
        owned_session=owned_session, workspace_for=workspace_for, provider_error=_provider_error,
        running=running, stopping=stopping))
    app.state.turn_executor = turn_executor

    from .dispatch import ProductDispatcher
    dispatcher = ProductDispatcher(config, store, providers, worker_id=worker_id,
        stopping=stopping, running=running, authentication_jobs=authentication_jobs,
        execute_turn=turn_executor.run, workspace_for=workspace_for, jobs=jobs, documents=documents,
        native_auth=lambda: native_auth_coordinator, distributed=distributed)
    app.state.dispatcher = dispatcher
    run_task = dispatcher.run_turn

    def dispatch_context(user, binding):
        from .task_leases import native_account_scope
        principal_data = asdict(user)
        principal_data['expires_at'] = credential_deadline(user, config.max_token_age_seconds)
        selection = binding.get('selection') or {}
        account=providers.authorize_binding(binding)
        host=getattr(account,'native_host_id',None) or config.native_host_id
        return {'principal': principal_data, 'native_host_id': host,
                'connection_mode': selection.get('connection_mode', 'native_subscription'),
                'account_scope': native_account_scope(binding)}

    def admit_verification(user,workspace,item):
        from .frontend_catalog import validate_session_selection
        from .verification import original_verification_binding, requester_native_account
        admin.require(user.user_id, workspace.id, 'conversation.execute')
        admin.require(user.user_id, workspace.id, 'connection.use')
        configured=admin.verification_profile(workspace.id)
        original=original_verification_binding(store,user.user_id,workspace.id,item)
        if configured:
            args={key:value for key,value in configured.items() if key in
                ('provider','account_id','connection_id','provider_instance_id','model_id','model_options') and value is not None}
        else:
            if original is None:
                raise ProductError('verification_profile_required','Configurez un profil de vérification autorisé pour cet espace.',409)
            selected=original.get('selection') or {}
            args={key:selected[key] for key in ('provider_instance_id','model_id','model_options') if key in selected}
            args.update(provider=original['provider'])
            connection=original.get('connection_id')
            args['connection_id' if connection else 'account_id']=connection or original.get('account_id')
        selection=validate_session_selection(providers,workspace,user,**args)
        provider=selection['driver_kind'] if selection else args.get('provider')
        if configured and (not selection or selection.get('connection_mode') != 'enterprise_api'):
            preferred = ''
            if original and original['provider'] == provider and not original.get('connection_id'):
                preferred = original.get('account_id') or ''
            args['account_id'] = requester_native_account(providers, user.user_id, workspace.id, provider,
                preferred=preferred)
            selection = validate_session_selection(providers, workspace, user, **args)
        account_id=args.get('account_id') or ''
        admitted={'user_id':user.user_id,'workspace_id':workspace.id,'provider':provider,'account_id':account_id,
                  'profile':workspace.profile,'policy_version':workspace.policy_version,'tenant_id':config.tenant_id,
                  'execution_path':'remote'}
        if selection:admitted['selection']=selection
        if selection and selection.get('connection_mode') == 'enterprise_api':
            admitted['connection_id'] = selection['connection_id']
        elif args.get('connection_id'):
            admitted['connection_id'] = args['connection_id']
        account = providers.authorize_binding(admitted)
        if selection and selection.get('connection_mode') != 'enterprise_api':
            if getattr(account, 'connection_status', 'connected') != 'connected':
                raise ProductError('verification_account_unavailable', 'Reconnectez votre compte avant la vérification.', 409)
            selection['native_host_id'] = getattr(account, 'native_host_id', None)
        return {'provider':provider,'account_id':account_id,'selection':selection,
            'admission_fingerprint':admission_fingerprint(workspace,provider,account_id,user.user_id),
            'dispatch_context':dispatch_context(user,admitted) if distributed else None}

    from .verification import ProductVerifications
    verifications=ProductVerifications(config,store,knowledge,admit_verification)
    app.state.verifications=verifications
    async def verify_knowledge(workspace_id,item_id,user,body):
        from .providers import ProviderAdmissionError
        try:
            result=await asyncio.to_thread(verifications.create,workspace_id,item_id,user,body)
        except (ProviderAdmissionError, ValueError, OSError) as error:
            raise _provider_error(error) from None
        if not result['replayed'] and not distributed:
            running[result['task']['id']]=asyncio.create_task(run_task(result['task'],result['session'],user))
        return {key:result[key] for key in ('operation_id','session_id','status','replayed')}

    from .knowledge_routes import mount_knowledge_routes
    mount_knowledge_routes(app,knowledge,principal,verify_knowledge)

    @app.get('/api/v1/workspaces/{workspace_id}/catalog-maintenance')
    def catalog_maintenance_status(workspace_id:str,user=Depends(principal)):
        context=knowledge.context(user,workspace_id)
        if 'conversation.read' not in context.permissions:
            raise ProductError('permission_denied','Vous ne pouvez pas consulter cet espace.',403)
        return catalog_maintenance.status(workspace_id,sources=context.sources)

    @app.get('/api/v1/status')
    def status():
        native=providers.status()
        status_map=native.get('providers',{}) if isinstance(native,dict) else {}
        return {'schema_version':1,'status':'ready','version':manifest['version'],'api_version':manifest['api_version'],
                'presentation_version':PRESENTATION_VERSION,
                'authentication':{'mode':getattr(login,'authentication_mode','oidc'),'configured':login.configured,'login_url':'/auth/login'},
                'deployment_mode':getattr(login,'deployment_mode','dedicated_remote_backend_per_enterprise'),
                'providers':[{'id':name,'status':info.get('status','unqualified'),
                              'reason':info.get('reason')} for name,info in status_map.items()]}

    @app.get('/health/live')
    async def liveness():
        return {'status':'alive'}

    @app.get('/health/ready')
    def readiness():
        try:
            with store.read_db() as db:
                db.execute('SELECT 1').fetchone()
            ready = not stopping.is_set()
        except Exception:
            ready = False
        dispatch = dispatcher.health.snapshot()
        ready = ready and dispatch['ready']
        return JSONResponse({'status':'ready' if ready else 'unavailable',
                             'dispatch_status':dispatch['status'],
                             'source_services_started':False,'model_request_performed':False},
                            status_code=200 if ready else 503)

    @app.get('/api/v1/about')
    async def about():
        return {**manifest,'presentation_version':PRESENTATION_VERSION,
                'deployment_mode':getattr(login,'deployment_mode','dedicated_remote_backend_per_enterprise')}

    @app.get('/api/v1/me')
    def me(user=Depends(principal)):
        workspaces=[{'id':w.id,'label':w.label or w.id,'capabilities':list(w.capabilities),'managed':w.managed,
                     'permissions':sorted(admin.effective(user.user_id,w.id)['permissions']),
                     **({'role':store.authorize_workspace(w.id,user.user_id)['role']} if w.managed else {})}
                    for w in accessible_workspaces(user)]
        accounts=[]
        for workspace in workspaces:
            native=providers.status(user.user_id,workspace['id'])
            for provider,info in native.get('providers',{}).items():
                for account in info.get('accounts',[]):
                    accounts.append({**account,'provider':provider,'workspace_id':workspace['id']})
        summary=identity.user_summary(user.user_id) or {}
        return {**summary,'user_id':user.user_id,'display_name':user.display_name,'tenant_id':config.tenant_id,
                'username':summary.get('username',user.subject),'authentication_method':config.authentication_mode,
                'password_change_required':user.password_change_required,
                'workspace_ids':[w['id'] for w in workspaces],
                'workspaces':workspaces,'accounts':accounts,'roles':['operator'] if auth.is_operator(user) else ['business'],
                'permissions':sorted(set().union(*(set(w['permissions']) for w in workspaces))),
                'can_admin':admin.can_admin(user),
                'expires_at':credential_deadline(user,config.max_token_age_seconds),
                'identity_mode':getattr(login,'authentication_mode','oidc')}

    @app.get('/api/v1/sessions')
    def sessions(user=Depends(principal)):
        visible=[]
        for session in store.sessions(user.user_id,[w.id for w in accessible_workspaces(user)]):
            try:knowledge.authorize_conversation(session['id'],user.user_id)
            except ProductError:continue
            visible.append(session)
        return {'sessions':visible}

    @app.post('/api/v1/sessions',status_code=201)
    def create_session(body:SessionCreate,user=Depends(principal)):
        workspace=workspace_for(user,body.workspace_id)
        admin.require(user.user_id,workspace.id,'conversation.execute')
        admin.require(user.user_id,workspace.id,'connection.use')
        from .frontend_catalog import validate_session_selection
        selection=validate_session_selection(providers,workspace,user,provider=body.provider,
            account_id=body.account_id,provider_instance_id=body.provider_instance_id,
            model_id=body.model_id,model_options=body.model_options,catalog_revision=body.catalog_revision,
            connection_id=getattr(body,'connection_id',None))
        provider=selection['driver_kind'] if selection else body.provider
        account_id=body.account_id or ''
        binding={'user_id':user.user_id,'workspace_id':workspace.id,'provider':provider,
                 'account_id':account_id,'execution_path':'remote','profile':workspace.profile,
                 'policy_version':workspace.policy_version,'tenant_id':config.tenant_id}
        if getattr(body,'connection_id',None):
            binding['connection_id']=body.connection_id
        if selection is not None:
            binding['selection']=selection
            if selection.get('connection_mode')=='enterprise_api':
                binding['connection_id']=selection['connection_id']
        try:
            account=providers.authorize_binding(binding)
            if selection is not None and selection.get('connection_mode')!='enterprise_api':
                selection['native_host_id']=getattr(account,'native_host_id',None)
        except Exception as exc:
            raise _provider_error(exc) from None
        return store.create_session(user.user_id,workspace,provider,account_id,body.title,
            admission_fingerprint(workspace,provider,account_id,user.user_id),selection=selection,
            tenant_id=config.tenant_id)

    @app.post('/api/v1/sessions/{session_id}/readmit')
    def readmit(session_id:str,body:SessionRevision,user=Depends(principal)):
        session=owned_session(session_id,user)
        workspace=workspace_for(user,session['workspace_id'])
        if body.policy_version is not None and body.policy_version!=workspace.policy_version:
            raise ProductError('policy_mismatch','La politique courante doit être appliquée.',409)
        binding=store.binding(session['binding_id'])
        actor_changed=binding['user_id']!=user.user_id
        account_id=body.account_id or ''
        binding.update(account_id=account_id,policy_version=workspace.policy_version,user_id=user.user_id,
                       tenant_id=config.tenant_id)
        if getattr(body,'connection_id',None):
            binding['connection_id']=body.connection_id
        from .frontend_catalog import validate_session_selection
        requested={key:getattr(body,key) for key in ('provider_instance_id','model_id','model_options','catalog_revision')}
        previous=binding.get('selection')
        explicit_selection=any(value is not None for value in requested.values())
        if not explicit_selection and previous:
            requested={key:previous.get(key) for key in ('provider_instance_id','model_id','model_options')}
        # An old conversation has no historical selection to infer. Preserve
        # that absence instead of assigning today's default to its old turns.
        selection=(validate_session_selection(providers,workspace,user,provider=None if actor_changed else session['provider'],
            account_id=account_id,connection_id=getattr(body,'connection_id',None),**requested) if explicit_selection or previous else None)
        from .store import model_context_compatible
        if selection is not None:
            binding['selection']=selection
            binding['provider']=selection['driver_kind']
            if selection.get('connection_mode')=='enterprise_api':
                binding['connection_id']=selection['connection_id']
            else:
                binding.pop('connection_id',None)
        try:
            account=providers.authorize_binding(binding)
            if selection is not None and selection.get('connection_mode')!='enterprise_api':
                selection['native_host_id']=getattr(account,'native_host_id',None)
        except Exception as exc:
            raise _provider_error(exc) from None
        if selection is not None and not actor_changed and (
                session['provider']!=selection['driver_kind'] or session['account_id']!=account_id
                or previous is not None and not model_context_compatible(session['provider'],previous,selection)):
            raise ProductError('selection_requires_new_conversation',
                'Ce changement nécessite une nouvelle conversation pour préserver son contexte.',409)
        return store.revise(session,workspace,account_id,
            admission_fingerprint(workspace,binding['provider'],account_id,user.user_id),selection=selection,
            actor_user_id=user.user_id)

    @app.post('/api/v1/sessions/{session_id}/messages',status_code=202)
    async def message(session_id:str,body:MessageCreate,user=Depends(principal)):
        session=(await asyncio.to_thread(owned_session, session_id,user,execute=True))
        binding=(await asyncio.to_thread(store.binding, session['binding_id']))
        if binding.get('context_continuity',{}).get('requires_new_conversation'):
            raise ProductError('native_context_not_resumed',
                'Les échanges restent consultables, mais la configuration actuelle ne permet pas de reprendre leur contexte de façon vérifiée. Ouvrez une nouvelle conversation.',409)
        try:
            await asyncio.to_thread(providers.authorize_binding, binding)
        except Exception as exc:
            raise _provider_error(exc) from None
        dispatch={'dispatch_context':(await asyncio.to_thread(dispatch_context, user,binding))} if distributed else {}
        document_ids=await asyncio.to_thread(documents.resolve_references,session_id,user.user_id,body.text,body.document_ids)
        attached=await asyncio.to_thread(documents.prepare_message,session_id,user.user_id,document_ids) if document_ids else []
        task,fresh=(await asyncio.to_thread(store.create_task, session,body.text,body.idempotency_key,
                                    per_user=config.max_concurrent_per_user,total=config.max_concurrent_total,
                                    actor_user_id=user.user_id,message_context={'documents':attached} if attached else None,**dispatch))
        if fresh and not distributed:
            running[task['id']]=asyncio.create_task(run_task(task,session,user))
        return {'task_id':task['id'],'status':task['status'],'replayed':not fresh}

    @app.get('/api/v1/sessions/{session_id}/events')
    def events(session_id:str,after:int=Query(0,ge=0),user=Depends(principal)):
        from .event_collection import collect_events
        # The legacy response shape remains exact. Presentation2 clients use
        # the explicit logical/history pagination contract below.
        return collect_events(session_id,user,after,admin=admin,owned_session=owned_session,
            recover_session=broker.recover_session,history=history,
            present_documents=present_documents,require_identity=require_current_identity)

    @app.get('/api/v1/sessions/{session_id}/history')
    async def history_page(session_id:str,cursor:str|None=None,limit:int=Query(100,ge=1,le=200),user=Depends(principal)):
        (await asyncio.to_thread(owned_session, session_id,user))
        await asyncio.to_thread(broker.recover_session,session_id,user.user_id)
        result=await asyncio.to_thread(history.page,session_id,user.user_id,cursor=cursor,limit=limit)
        session=await asyncio.to_thread(owned_session, session_id,user)
        await asyncio.to_thread(present_documents,result['items'],session,user)
        await asyncio.to_thread(require_current_identity,user)
        return result

    @app.get('/api/v1/sessions/{session_id}/history/items/{item_id}/content')
    async def history_content(session_id:str,item_id:str,cursor:str|None=None,
                              limit:int=Query(64000,ge=1,le=64000),user=Depends(principal)):
        session=await asyncio.to_thread(owned_session, session_id,user)
        result=await asyncio.to_thread(history.content,session_id,user.user_id,item_id,cursor=cursor,limit=limit,
            can_read_documents=lambda: can_read_documents(session,user))
        (await asyncio.to_thread(owned_session, session_id,user))
        await asyncio.to_thread(require_current_identity,user)
        return result

    @app.get('/api/v1/sessions/{session_id}/stream')
    async def stream(request:Request,session_id:str,after:int=Query(0,ge=0),user=Depends(principal)):
        (await asyncio.to_thread(owned_session, session_id,user))
        requested=request.headers.get('last-event-id')
        if requested is not None:
            if not requested.isascii() or not requested.isdigit() or len(requested)>19:
                raise ProductError('event_cursor_invalid','Le curseur de reprise est invalide.',400)
            after=max(after,int(requested))
        if after>9223372036854775807:
            raise ProductError('event_cursor_invalid','Le curseur de reprise est invalide.',400)
        (await asyncio.to_thread(history.validate_event_cursor, session_id,after))
        viewer=user
        credential=None
        def authorize_reader(rows=None):
            nonlocal viewer, credential
            try:
                current=request_credential(request)
                if credential!=current or config.authentication_mode=='local':
                    refreshed=auth.authenticate(current)
                    if refreshed.user_id!=user.user_id:
                        raise ProductError('identity_changed','La connexion a changé.',401)
                    viewer,credential=refreshed,current
            except HTTPException:
                if store.revoked(viewer):
                    raise ProductError('identity_revoked','Votre connexion a été révoquée.',401) from None
                raise ProductError('identity_expired','Votre connexion a expiré.',401) from None
            require_current_identity(viewer)
            session=owned_session(session_id,viewer)
            if rows:
                present_documents(rows,session,viewer)

        async def generate():
            cursor=after
            subscription=notifications.subscribe(session_id)
            heartbeat=time.monotonic()
            try:
                while not stopping.is_set() and not await request.is_disconnected():
                    subscription.event.clear()
                    try:
                        await asyncio.to_thread(authorize_reader)
                        await asyncio.to_thread(broker.recover_session,session_id,user.user_id)
                        rows=await asyncio.to_thread(history.stream_events,session_id,cursor,actor_id=user.user_id)
                        await asyncio.to_thread(authorize_reader,rows)
                    except ProductError as error:
                        event='authentication.expired' if error.status==401 else 'presentation.invalidated'
                        yield f'event: {event}\ndata: '+json.dumps({'code':error.code})+'\n\n'
                        return
                    for event in rows:
                        cursor=event['sequence']
                        yield 'id: '+str(cursor)+'\nevent: '+event['type']+'\ndata: '+json.dumps(event,ensure_ascii=False)+'\n\n'
                    if rows:
                        continue
                    if time.monotonic()-heartbeat>=15:
                        yield ': keepalive\n\n'
                        heartbeat=time.monotonic()
                    await wait_for_event(subscription,stopping,timeout=0.5)
            finally:
                notifications.unsubscribe(session_id,subscription)
        return StreamingResponse(generate(),media_type='text/event-stream',headers={'X-Accel-Buffering':'no'})

    @app.post('/api/v1/decisions/{decision_id}')
    async def decide(decision_id:str,body:DecisionCreate,user=Depends(principal)):
        current=(await asyncio.to_thread(store.decision, decision_id))
        session=(await asyncio.to_thread(owned_session, current['session_id'],user))
        result=(await asyncio.to_thread(store.decide, decision_id,user.user_id,session['binding_id'],body.decision,body.fingerprint))
        waiter=consent_waiters.get(decision_id)
        if waiter:
            waiter.set()
        return {'id':result['id'],'status':result['status']}

    @app.post('/api/v1/tasks/{task_id}/delegate',status_code=202)
    async def delegate(task_id:str,body:MessageCreate,user=Depends(principal)):
        parent=(await asyncio.to_thread(store.task, task_id,user.user_id))
        session=(await asyncio.to_thread(owned_session, parent['session_id'],user,execute=True))
        workspace=(await asyncio.to_thread(workspace_for, user,session['workspace_id']))
        binding=(await asyncio.to_thread(store.binding, parent['binding_id']))
        if binding.get('role','main') != 'main':
            raise ProductError('delegation_denied','Un agent délégué ne peut pas créer une nouvelle délégation.',403)
        maximum=getattr(providers,'maximum_workers',None)
        if type(maximum) is int and maximum < 2:
            # The parent keeps its execution slot while awaiting its readers.
            # Never enqueue a child that this configured pool cannot run.
            raise ProductError('delegation_capacity',
                'La capacité configurée ne permet pas de lancer une lecture déléguée pendant cette analyse.',429)
        dispatch={'dispatch_context':(await asyncio.to_thread(dispatch_context, user,binding))} if distributed else {}
        task,fresh=(await asyncio.to_thread(store.delegate, parent,workspace,body.text,body.idempotency_key,
                                 per_user=config.max_concurrent_per_user,total=config.max_concurrent_total,**dispatch))
        child_session=(await asyncio.to_thread(store.session, task['session_id'],user.user_id))
        if fresh and not distributed:
            running[task['id']]=asyncio.create_task(run_task(task,child_session,user))
        return {'task_id':task['id'],'session_id':task['session_id'],'role':'subagent','status':task['status'],'replayed':not fresh}

    @app.post('/api/v1/tasks/{task_id}/cancel')
    async def cancel(task_id:str,user=Depends(principal)):
        task=(await asyncio.to_thread(store.task, task_id,user.user_id))
        (await asyncio.to_thread(owned_session, task['session_id'],user))
        if task['status'] not in ('queued','running','waiting','finalizing'):
            return {'task_id':task_id,'status':task['status']}
        if distributed:
            (await asyncio.to_thread(store.cancel_dispatch, task_id))
        try:
            await providers.cancel(task_id)
        except Exception:
            pass
        live=running.get(task_id)
        if live:
            live.cancel()
        (await asyncio.to_thread(store.task_state, task_id,'interrupted','cancel_requested'))
        return {'task_id':task_id,'status':'interrupted'}

    @app.get('/api/v1/capabilities')
    def capabilities(workspace_id:str,user=Depends(principal)):
        workspace=workspace_for(user,workspace_id)
        if runtime_factory is None:
            return {'capabilities':[],'status':'not_configured','provider_support':providers.capabilities()}
        runtime=runtime_factory(config.workspace(workspace.id),user)
        from harness.transports.tool_names import public_capabilities
        from .knowledge_capabilities import discovery
        effective=admin.effective(user.user_id,workspace.id)
        result=public_capabilities(discovery([runtime.registry.get(d['name']) for d in runtime.registry.describe()],effective['permissions']))
        allowed=[c for c in result if c['permission'] in workspace.capabilities or c['permission']=='knowledge.propose' and 'knowledge.propose' in effective['permissions']]
        if {'document.read','document.render'}<=effective['permissions']:
            from .document_outputs import render_descriptor
            allowed.extend(public_capabilities([render_descriptor()]))
        return {'capabilities':allowed,'status':'available','provider_support':providers.capabilities()}

    @app.post('/api/v1/admin/revoke')
    async def revoke(body:RevokeUser,user=Depends(principal)):
        if not auth.is_operator(user):
            raise ProductError('operator_required','Droits opérateur requis.',403)
        (await asyncio.to_thread(store.revoke, body.user_id))
        for tid,live in list(running.items()):
            try:
                (await asyncio.to_thread(store.task, tid,body.user_id))
            except ProductError:
                continue
            try:
                await providers.cancel(tid)
            finally:
                live.cancel()
        for waiter in consent_waiters.values():
            waiter.set()
        return {'status':'revoked'}

    from .provider_routes import account_router
    app.include_router(account_router(config,store,providers,principal,workspace_for))
    from .frontend_routes import mount_frontend_routes
    mount_frontend_routes(app,config,store,providers,principal,workspace_for,owned_session)
    from .collaboration_routes import mount_collaboration_routes
    mount_collaboration_routes(app,store,principal,workspace_for,max_token_age_seconds=config.max_token_age_seconds,
                               authorize_share=knowledge.authorize_review_share)
    from .artifacts import mount_artifact_routes
    mount_artifact_routes(app,store,artifacts,principal,owned_session,authorize_action=authorize_action)
    app.mount('/internal',broker)
    app.include_router(login.router)
    if config.static_root is not None:
        static=Path(config.static_root).resolve()
        if not (static/'index.html').is_file():
            raise ValueError('static_root must contain a built index.html')
        @app.get('/console/{asset:path}')
        async def console(asset:str):
            target=(static/asset).resolve()
            if not target.is_relative_to(static) or any(p.startswith('.') for p in Path(asset).parts):
                raise HTTPException(404)
            if target.is_dir():
                target=target/'index.html'
            if not target.is_file():
                if '.' in Path(asset).name:
                    raise HTTPException(404)
                target=static/'index.html'
            return FileResponse(target)
    return app
