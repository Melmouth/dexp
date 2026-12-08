"""Trusted MCP user interaction; consent is never a model tool argument.

The authenticated host owns its user-elicitation callback. A host that lets the
model answer its own approval prompts is outside this trust boundary, just like
a host that gives the model write access to the runtime database or bearer key.
"""
from __future__ import annotations

from functools import partial
from copy import deepcopy
import json
import re
from uuid import uuid4
from weakref import WeakKeyDictionary, WeakValueDictionary

from harness.core import ActionContext, Failure, Result, StoreError
from harness.core.store import digest


class MCPActionGate:
    """One server-owned caller identity and approval scope per connected session.

    JSON-RPC request ids identify individual deliveries, not user consent. An
    action's stable retry key is bound to a random server session scope so retries
    of that same action reuse consent while another session cannot borrow it.
    Role is fixed by deployment; model-provided metadata cannot elevate it.
    """

    def __init__(self, runtime, *, transport, agent_role='main', actor_id=None,
                 caller_context=None, validate_authority=None, run_context=None):
        # Reuse the public identifier validation before accepting any requests.
        ActionContext(actor_id or 'local-operator', 'validation', agent_role)
        self.runtime = runtime
        self.transport = transport
        self.agent_role = agent_role
        self.actor_id = actor_id
        self.caller_context = caller_context
        self.validate_authority = validate_authority
        self.run_context = run_context
        self._sessions = WeakKeyDictionary()
        self._locks = WeakValueDictionary()
        self._local_actor = 'local:' + uuid4().hex

    def _caller(self, context, idempotency_key):
        request = context.request_context
        session = request.session
        scope = self._sessions.setdefault(session, uuid4().hex)
        if self.transport == 'streamable-http':
            from mcp.server.auth.middleware.auth_context import get_access_token
            token = get_access_token()
            if token is None:
                raise StoreError('authorization_context_required', 'Authenticated caller context is unavailable')
            # Ignore MCP _meta.client_id: it is client-controlled, not identity.
            actor = 'http:' + digest({'client': token.client_id, 'credential': token.token})
        else:
            actor = self.actor_id or self._local_actor
        if self.caller_context is not None:
            # Server composition only. Neither MCP arguments nor client metadata
            # can supply this logical task scope. Authentication above remains
            # mandatory even across an explicitly readmitted worker generation.
            caller = self.caller_context(idempotency_key)
            if not isinstance(caller, ActionContext):
                raise StoreError('authorization_context_required', 'Invalid trusted caller context')
            return caller
        action_scope = digest({'session': scope, 'action_key': idempotency_key})
        return ActionContext(actor, action_scope, self.agent_role)

    @staticmethod
    def _failure(code, message, *, details=None):
        return Result(ok=False, error=Failure(code, message, details=details or {}))

    def _delivery_failure(self,code,message,result,*,details=None,capability=None):
        """Keep an opaque receipt after execution; never copy its private body."""
        failure=self._failure(code,message,details=details)
        if isinstance(result,Result) and re.fullmatch('[a-f0-9]{32}',result.call_id or ''):
            failure.call_id=result.call_id
            if re.fullmatch('[a-f0-9]{32}',result.run_id or ''):failure.run_id=result.run_id
            reference=result.call_id
            if (capability=='harness.read_result' and isinstance(result.data,dict)
                    and isinstance(result.data.get('result_id'),str)
                    and re.fullmatch('[a-f0-9]{32}',result.data['result_id'])):
                reference=result.data['result_id']
            available=rejected=False
            try:
                row=self.runtime.store.get_call(reference)
                available=row.get('result') is not None and row.get('status') in ('completed','failed')
            except Exception:
                try:
                    self.runtime.store.get_rejection(result.call_id)
                    rejected=True
                except Exception:
                    pass
            if available:
                failure.delivery={'schema_version':1,'mode':'delivery_failed','complete':False,
                    'result_id':reference,'reader':'harness_read_result','receipt_available':True,
                    'availability_scope':'retained_in_server_journal','current_authorization_required':True,
                    'business_result_requires_receipt_read':True,'source_reexecuted_on_read':False,
                    'instruction':'The execution receipt is retained. Read it under current permissions before deciding on any retry.'}
            else:
                failure.delivery={'schema_version':1,'mode':'rejection_recorded' if rejected else 'receipt_unavailable',
                    'complete':rejected,'receipt_available':False,'rejection_event_recorded':rejected,
                    'business_result_requires_receipt_read':False,'operator_reconciliation_required':not rejected,
                    'instruction':('Admission was refused. Its refusal is journaled; no executed-result receipt exists.' if rejected else
                        'No completed receipt is available. Reconcile any modifying operation before retrying it.')}
        return failure

    async def execute(self, capability, arguments, context, *, run_id=None, idempotency_key=None,
                      observe=True):
        """Project every delivery, including an internally complete cached receipt."""
        from anyio import to_thread
        arguments = deepcopy(arguments)
        service=getattr(self.runtime,'result_delivery',None)
        token=None;result=None;delivered=None
        try:
            # ContextVars cross anyio.to_thread, so parallel deliveries cannot
            # borrow a neighbour's quota. No handler or consent/idempotency
            # claim is reached if a useful receipt cannot fit at admission.
            if service is not None and callable(getattr(service,'begin',None)):
                token=service.begin()
                started=getattr(service,'admission_started',None)
                if callable(started):started()
            result = await self._execute(capability, arguments, context,
                run_id=run_id, idempotency_key=idempotency_key)
            observer = getattr(self, 'result_observer', None)
            if observe and callable(observer):
                async def execute_prepared(name, values, key):
                    return await self._execute_prepared(name, values, context,
                        idempotency_key=key)
                result = await observer(capability, deepcopy(arguments), result, execute_prepared)
            projected = await self._authorized_projection(capability, arguments, result)
            delivery = getattr(self.runtime, 'model_delivery', None)
            if callable(delivery):
                projected = await to_thread.run_sync(partial(delivery, capability, deepcopy(arguments), projected))
                if not isinstance(projected, Result):
                    raise TypeError('Invalid model delivery')
            delivered=projected
        except StoreError as error:
            delivered=self._delivery_failure(error.code,str(error),result,details=error.details,capability=capability)
            if result is None and token is None and error.details.get('phase')=='context_admission':
                # Admission precedes run/call allocation. Mark the real refusal
                # explicitly rather than inventing an execution receipt; native
                # adapters can display it without waiting for a core call event.
                delivered.delivery={'schema_version':1,'mode':'admission_refused','complete':True,
                    'handler_executed':False,'receipt_available':False,'call_allocated':False}
                refused=getattr(service,'admission_refused',None)
                if callable(refused):
                    refused(capability,arguments,error,run_id=run_id,idempotency_key=idempotency_key)
        except Exception:
            # No unprojected fallback or exception text can cross this boundary.
            delivered=self._delivery_failure('delivery_projection_failed',
                'Le résultat ne peut pas être livré sous les droits actuels. Aucun nouvel essai automatique n’a été lancé.',result,
                capability=capability)
        finally:
            if token is not None:service.end(token,delivered)
        return delivered

    async def _authorized_projection(self, capability, arguments, result):
        from anyio import to_thread
        if self.validate_authority is not None:
            await to_thread.run_sync(partial(self.validate_authority, capability, arguments))
        service = getattr(self.runtime, 'result_delivery', None)
        materialize = getattr(service, 'materialize_retained', None)
        if callable(materialize):
            # Business projections need the canonical identity (for example a
            # governed knowledge version), never a core storage descriptor.
            result = await to_thread.run_sync(partial(materialize, result))
        projection = getattr(self.runtime, 'delivery_projection', None)
        projected = (await to_thread.run_sync(partial(projection, capability, deepcopy(arguments), result))
            if projection is not None else result)
        if not isinstance(projected, Result):
            raise TypeError('Invalid delivery projection')
        return projected

    async def _execute_prepared(self, capability, arguments, context, *, idempotency_key):
        """Execute trusted backend work inside one admitted model delivery.

        This is the same operation gate, not a second permission path. Only the
        delivery differs: its full receipt stays in the runtime journal while
        the parent observer supplies the model's bounded summary and references.
        No observer is invoked recursively, and an escaped callback must reserve
        its own delivery before executing any operation.
        """
        from anyio import to_thread
        arguments = deepcopy(arguments)
        service = getattr(self.runtime, 'result_delivery', None)
        result = None
        try:
            admit = getattr(service, 'admit_prepared', None)
            if not callable(admit) or not admit():
                return await self.execute(capability, arguments, context,
                    idempotency_key=idempotency_key, observe=False)
            result = await self._execute(capability, arguments, context,
                idempotency_key=idempotency_key)
            projected = await self._authorized_projection(capability, arguments, result)
            return await to_thread.run_sync(partial(service.check_prepared_result, capability, projected))
        except StoreError as error:
            failure = self._delivery_failure(error.code, str(error), result,
                details=error.details, capability=capability)
            if result is None and error.details.get('phase') == 'context_admission':
                failure.delivery = {'schema_version': 1, 'mode': 'admission_refused', 'complete': True,
                    'handler_executed': False, 'receipt_available': False, 'call_allocated': False}
            return failure
        except Exception:
            return self._delivery_failure('delivery_projection_failed',
                'Le résultat ne peut pas être livré sous les droits actuels. Aucun nouvel essai automatique n’a été lancé.',
                result, capability=capability)

    async def _execute(self, capability, arguments, context, *, run_id=None, idempotency_key=None):
        from anyio import Lock, fail_after, to_thread
        runtime = self.runtime
        arguments = deepcopy(arguments)
        metadata = {'run_id': run_id, 'idempotency_key': idempotency_key}
        admitted_run = False
        async def reject(code, message):
            # Admission and consent failures are rejected operations too. Record
            # them through the runtime journal so every client gets one trusted
            # failed activity, without executing the requested capability.
            def record():
                trusted_run = metadata['run_id'] if admitted_run or self.run_context is None else None
                if trusted_run is None and self.run_context is not None:
                    try:
                        trusted_run = self.run_context(None,{},None)
                    except StoreError:
                        # A revoked/expired worker can record its refusal but
                        # cannot attach it to another conversation's execution.
                        trusted_run = None
                rejected_run = trusted_run or runtime.create_run('Rejected MCP request: ' + capability)
                return runtime._reject(code, message, rejected_run, uuid4().hex, capability)
            return await to_thread.run_sync(record)
        try:
            if self.validate_authority is not None:
                await to_thread.run_sync(partial(self.validate_authority,capability,arguments))
            if self.run_context is not None:
                metadata['run_id'] = await to_thread.run_sync(partial(self.run_context,capability,arguments,run_id))
                admitted_run = True
        except StoreError as exc:
            return await reject(exc.code, str(exc))
        # Read calls have no consent requirement and preserve local test/adaptor use.
        if runtime.registry.get(capability).read_only:
            return await to_thread.run_sync(partial(runtime.call, capability, arguments, **metadata))
        try:
            caller = await to_thread.run_sync(partial(self._caller,context,idempotency_key))
        except (ValueError, LookupError, AttributeError, StoreError):
            # Missing protocol context never creates a trusted-model fallback.
            return await reject('authorization_context_required',
                                 'Le contexte de connexion nécessaire à cette modification est indisponible.')
        metadata['action_context'] = caller
        delivery_hash = digest({'capability': capability, 'arguments': arguments})
        metadata['delivery_hash'] = delivery_hash
        try:
            proposal = await to_thread.run_sync(partial(runtime.authorization_request,
                capability, arguments, idempotency_key=idempotency_key, action_context=caller, delivery_hash=delivery_hash))
        except StoreError as exc:
            return await reject(exc.code, str(exc))
        if proposal is None:
            return await to_thread.run_sync(partial(runtime.call, capability, arguments, **metadata))
        # Concurrent deliveries of one action share its prompt and durable claim.
        lock = self._locks.setdefault(proposal.scope_hash, Lock())
        async with lock:
            try:
                proposal = await to_thread.run_sync(partial(runtime.authorization_request,
                    capability, arguments, idempotency_key=idempotency_key, action_context=caller, delivery_hash=delivery_hash))
            except StoreError as exc:
                return await reject(exc.code, str(exc))
            if proposal is not None:
                session = context.request_context.session
                from mcp.types import ClientCapabilities, ElicitationCapability
                elicitation = session.client_params.capabilities.elicitation if session.client_params else None
                if (not session.check_client_capability(ClientCapabilities(elicitation=ElicitationCapability()))
                        or (elicitation is not None and elicitation.form is None and elicitation.url is not None)):
                    return await reject('authorization_required',
                        'Cette modification attend votre accord. Ce client ne propose pas de dialogue '
                        'de confirmation ; utilisez un client prenant en charge la confirmation MCP par formulaire.')
                preview = proposal.to_dict()
                labels = {'knowledge': 'Enregistrer une connaissance métier',
                          'artifact': 'Créer ou modifier un document',
                          'technical': 'Actualiser les informations techniques',
                          'configuration': 'Modifier la configuration'}
                presenter = runtime.registry.get(capability).approval_preview
                try:
                    body = (await to_thread.run_sync(presenter, proposal.arguments) if presenter else
                            json.dumps(preview['arguments'], ensure_ascii=False, indent=2))
                    if not isinstance(body, str) or not body.strip() or len(body.encode()) > runtime.max_result_bytes:
                        raise ValueError('Invalid approval preview')
                except Exception:
                    return await reject('authorization_preview_failed',
                        'Le contenu exact de la modification n’a pas pu être présenté. Aucune modification n’a été effectuée.')
                message = (labels[proposal.mutation_class] + '\n\n' + body +
                    '\n\nVotre accord porte uniquement sur cette action et ce contenu.')
                try:
                    # The reply travels through the authenticated protocol's user
                    # interaction channel; it is absent from all tool schemas.
                    with fail_after(300):
                        decision = await session.elicit_form(message, {
                            'type': 'object', 'properties': {}, 'additionalProperties': False},
                            related_request_id=context.request_context.request_id)
                except Exception:
                    runtime.emit('action.authorization_unavailable', {'scope_hash': proposal.scope_hash})
                    return await reject('authorization_unavailable',
                        'La confirmation n’a pas pu être recueillie. Aucune modification n’a été effectuée.')
                if decision.action != 'accept':
                    runtime.emit('action.authorization_declined', {'scope_hash': proposal.scope_hash})
                    return await reject('authorization_denied',
                        'La modification n’a pas été autorisée. Aucune modification n’a été effectuée.')
                try:
                    # Freeze the operation actually presented to the user. Never
                    # reopen an operations file or reuse mutable caller arguments.
                    arguments = proposal.arguments
                    if self.validate_authority is not None:
                        self.validate_authority(capability, arguments)
                    await to_thread.run_sync(partial(runtime.authorize_action,
                        capability, arguments, idempotency_key=idempotency_key,
                        action_context=caller, approved_by=caller.actor_id,
                        expected_action_fingerprint=proposal.scope_hash, delivery_hash=delivery_hash))
                except StoreError as exc:
                    return await reject(exc.code, str(exc))
            try:
                if self.validate_authority is not None:
                    self.validate_authority(capability, arguments)
            except StoreError as exc:
                return await reject(exc.code, str(exc))
            return await to_thread.run_sync(partial(runtime.call, capability, arguments, **metadata))
