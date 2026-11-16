"""Policy-enforced execution with durable evidence and conservative write recovery."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterable
from uuid import uuid4

from .contracts import Failure, Result
from .registry import Registry, ValidationError, validate
from .store import Store, StoreError, digest, encode
from .authorization import (ActionContext, ActionRequest, AuthorizationPolicy,
                            SERVER_POLICY_ACTOR, authorization_exists, issue_authorization,
                            parse_authorization_policy, revoke_authorization)


@dataclass
class ExecutionContext:
    runtime: 'Runtime'
    run_id: str
    call_id: str
    capability: str
    evidence_ids: list[str] = field(default_factory=list)
    idempotency_key: str = ''

    @property
    def store(self) -> Store:
        return self.runtime.store

    def check_cancelled(self) -> None:
        self.store.check_active(self.run_id)

    def record_evidence(self, data: Any, source: str = '', resources: Iterable[str] = ()) -> str:
        if len(encode(data).encode()) > self.runtime.max_stored_result_bytes:
            raise ValueError('Evidence exceeds the configured storage budget')
        evidence_id = self.store.record_evidence(self.run_id, self.call_id, data, source or self.capability, tuple(resources))
        self.evidence_ids.append(evidence_id)
        return evidence_id

    def emit(self, topic: str, payload: dict) -> None:
        self.runtime.emit(topic, payload, self.run_id, self.call_id)

    def invalidate(self, *tags: str) -> None:
        self.store.invalidate(tuple(tags))
        self.emit('cache.invalidated', {'tags': list(tags)})


class Runtime:
    """A runtime is trusted local orchestration, not a sandbox for hostile plugins.

    Cancellation/deadlines are checked at call boundaries and cooperatively inside
    handlers. They cannot interrupt an arbitrary synchronous Python function.
    Direct construction preserves the trusted local API. Applications accepting
    model calls must pass the deployed Config.authorization (required by default).
    """

    def __init__(self, registry: Registry, store: Store | str | Path = ':memory:',
                 grants: Iterable[str] = ('read',), max_calls: int = 0,
                 max_result_bytes: int = 1_000_000, cache_namespace: str | None = None,
                 authorization: AuthorizationPolicy | dict | None = None, result_metadata: Callable | None = None,
                 automatic_authorization: Callable[[ActionRequest], bool] | None = None,
                 max_stored_result_bytes: int = 64 * 1024 * 1024):
        if type(max_calls) is not int or max_calls < 0:
            raise ValueError('max_calls must be a nonnegative integer (0 means unlimited)')
        if type(max_result_bytes) is not int or max_result_bytes < 256:
            raise ValueError('max_result_bytes must be at least 256')
        if type(max_stored_result_bytes) is not int or not max_result_bytes <= max_stored_result_bytes <= 128 * 1024 * 1024:
            raise ValueError('Stored result budget must cover inline delivery and remain at most 128 MiB')
        if result_metadata is not None and not callable(result_metadata):
            raise ValueError('result_metadata must be a trusted callable')
        if automatic_authorization is not None and not callable(automatic_authorization):
            raise ValueError('automatic_authorization must be a trusted callable')
        self.result_metadata = result_metadata
        self.automatic_authorization = automatic_authorization
        self.registry = registry
        self.store = store if isinstance(store, Store) else Store(store)
        self.grants = frozenset(grants)
        self.max_calls = max_calls
        self.max_result_bytes = max_result_bytes
        self.max_stored_result_bytes = max_stored_result_bytes
        self.cache_namespace = cache_namespace or uuid4().hex
        self.authorization = (AuthorizationPolicy(mode='trusted') if authorization is None
                              else parse_authorization_policy(authorization))
        self._subscribers: dict[str, list[Callable[[dict], None]]] = {}

    def _delivery_result(self, result: Result) -> Result:
        """Keep the canonical receipt intact; defer only its live representation."""
        serialized = encode(result.to_dict())
        if len(serialized.encode()) <= self.max_result_bytes:
            return result
        canonical = self.store.get_call(result.call_id)['result']
        reference = {'result_id': result.call_id, 'journal_sha256': digest(canonical),
                     'bytes': len(encode(canonical).encode()), 'reader': 'harness_read_result',
                     'arguments': {'result_id': result.call_id, 'path': '/data'}}
        return replace(result, data={'format': 'stored_result', 'reference': reference},
                       methodology=None,
                       delivery={'schema_version': 1, 'mode': 'stored', 'complete': False,
                                 'original_retained': True, **reference})

    def create_run(self, goal: str = '', max_calls: int | None = None, timeout: float | None = None) -> str:
        if timeout is not None and timeout <= 0:
            raise ValueError('timeout must be positive')
        return self.store.create_run(goal, max_calls if max_calls is not None else self.max_calls,
                                     time.time() + timeout if timeout is not None else None)

    def cancel(self, run_id: str) -> None:
        self.store.set_run_status(run_id, 'cancelled')

    def complete(self, run_id: str) -> None:
        self.store.set_run_status(run_id, 'completed')

    def subscribe(self, topic: str, listener: Callable[[dict], None], *, consumer_id=None,
                  run_id=None, authorize_run=None):
        if consumer_id is not None:
            from .event_delivery import DurableEventConsumer
            listener=DurableEventConsumer(self.store,consumer_id,listener,topic=topic,
                authorize_run=authorize_run,run_id=run_id)
        self._subscribers.setdefault(topic, []).append(listener)
        return listener

    def emit(self, topic: str, payload: dict, run_id: str | None = None, call_id: str | None = None) -> None:
        sequence = self.store.event(topic, payload, run_id, call_id)
        event = {'sequence': sequence, 'topic': topic, 'payload': payload, 'run_id': run_id, 'call_id': call_id}
        for listener in list(self._subscribers.get(topic, [])) + list(self._subscribers.get('*', [])):
            try:
                listener(event)
            except Exception as exc:
                # Observability listeners cannot turn a successful side effect into
                # a failed operation. Delivery is best effort; the event journal is durable.
                self.store.event('subscriber.failed', {'topic': topic, 'error_type': type(exc).__name__}, run_id, call_id)

    def _reject(self, code: str, message: str, run_id: str, call_id: str, name: str, *, details=None) -> Result:
        result = Result(ok=False, error=Failure(code, message, details=details or {}), run_id=run_id, call_id=call_id)
        try:
            role = self.registry.get(name).execution_role
        except KeyError:
            role = 'operation'
        payload = {'capability': name, 'code': code}
        if role == 'assessment':
            payload['execution_role'] = role
        self.emit('call.rejected', payload, run_id, call_id)
        return result

    def _check_action_permissions(self, capability, arguments):
        additional = ()
        if capability.action_permissions is not None:
            try:
                additional = capability.action_permissions(deepcopy(arguments))
            except Exception:
                raise StoreError('action_permission_failed', 'Action permission policy could not be evaluated') from None
            if (not isinstance(additional, tuple) or len(additional) > 32
                    or any(not isinstance(permission, str) or not permission or len(permission) > 256
                           or permission == '*' or permission != permission.strip()
                           or any(ord(character) < 32 for character in permission) for permission in additional)):
                raise StoreError('action_permission_failed', 'Action permission policy returned an invalid permission set')
            missing = [permission for permission in additional if permission not in self.grants]
            if missing and '*' not in self.grants:
                raise StoreError('permission_denied', 'Required additional permission: ' + ', '.join(sorted(set(missing))))
        return tuple(sorted({capability.permission, *additional}))

    def _prepare_action(self, name, arguments, idempotency_key, action_context, delivery_hash=None):
        """Validate and freeze exact inputs before requesting or consuming consent."""
        try:
            capability = self.registry.get(name)
        except KeyError:
            raise StoreError('unknown_capability', 'Capability is not registered') from None
        if capability.permission not in self.grants and '*' not in self.grants:
            raise StoreError('permission_denied', f'Required permission: {capability.permission}')
        if not capability.read_only and not idempotency_key:
            raise StoreError('idempotency_required', 'Mutating calls require an idempotency key')
        if idempotency_key is not None and (not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 256):
            raise StoreError('invalid_arguments', 'Idempotency key must contain 1–256 characters')
        try:
            if not isinstance(arguments, dict):
                raise ValidationError('Arguments must be an object')
            arguments = deepcopy(arguments)
            validate(arguments, capability.input_schema or {'type': 'object'})
            encoded_args = encode(arguments)
            if len(encoded_args.encode()) > self.max_result_bytes:
                raise ValidationError('Arguments exceed the configured budget')
            input_hash = digest({'capability': name, 'arguments': arguments})
            if delivery_hash is not None and (not isinstance(delivery_hash, str)
                    or not re.fullmatch(r'[a-f0-9]{64}', delivery_hash)):
                raise StoreError('invalid_arguments', 'Invalid trusted delivery fingerprint')
            raw_hash = delivery_hash or input_hash
            self._check_action_permissions(capability, arguments)
            if action_context is not None and not isinstance(action_context, ActionContext):
                raise StoreError('authorization_invalid', 'Action context must come from a trusted adapter')
            if not capability.read_only and action_context is not None and action_context.agent_role != 'main':
                raise StoreError('authorization_denied', 'Delegated agents cannot perform modifying actions')
            if self.authorization.requires(capability) and action_context is None:
                raise StoreError('authorization_context_required',
                                 'A trusted caller context is required for this modifying action')
            if not capability.read_only:
                receipt = self.store.action_receipt(capability, idempotency_key, input_hash, delivery_hash,
                    context=action_context, requires_authorization=self.authorization.requires(capability), grants=self.grants)
                if receipt is not None:
                    return capability, arguments, input_hash, None, receipt, raw_hash
            if not capability.read_only and capability.prepare_action is not None:
                try:
                    prepared = capability.prepare_action(deepcopy(arguments))
                except StoreError:
                    raise
                except PermissionError:
                    raise StoreError('access_denied', 'Action preparation cannot access the requested resource') from None
                except (ValidationError, ValueError, TypeError):
                    raise
                except Exception:
                    raise StoreError('action_preparation_failed', 'Action preparation failed before authorization') from None
                if not isinstance(prepared, dict):
                    raise ValidationError('Prepared action arguments must be an object')
                arguments = deepcopy(prepared)
                validate(arguments, capability.input_schema or {'type': 'object'})
                encoded_args = encode(arguments)
                if len(encoded_args.encode()) > self.max_result_bytes:
                    raise ValidationError('Prepared arguments exceed the configured budget')
            request_hash = digest({'capability': name, 'arguments': arguments})
        except (ValidationError, ValueError, TypeError) as exc:
            details = getattr(exc, 'details', None) or {
                'issues': [{'path': '$', 'code': 'arguments_constraint'}], 'issues_truncated': False,
                'repair_policy': 'repair_reported_paths_preserve_other_arguments'}
            raise StoreError('invalid_arguments', str(exc), details=details) from None
        self._check_action_permissions(capability, arguments)
        if action_context is not None and not isinstance(action_context, ActionContext):
            raise StoreError('authorization_invalid', 'Action context must come from a trusted adapter')
        if not capability.read_only and action_context is not None and action_context.agent_role != 'main':
            raise StoreError('authorization_denied', 'Delegated agents cannot perform modifying actions')
        request = None
        if self.authorization.requires(capability):
            if action_context is None:
                raise StoreError('authorization_context_required',
                                 'A trusted caller context is required for this modifying action')
            request = ActionRequest(name, capability.mutation_class, action_context,
                                    encoded_args, idempotency_key)
        return capability, arguments, request_hash, request, None, raw_hash

    def authorization_request(self, name: str, arguments: dict[str, Any], *,
                              idempotency_key: str | None = None,
                              action_context: ActionContext | None = None,
                              delivery_hash: str | None = None) -> ActionRequest | None:
        """Return the exact validated action only if user authorization is needed.

        This is a trusted adapter API. Existing consent for this exact scope is
        reused, including readback of a previously completed authorized receipt.
        """
        _, _, _, request, _, _ = self._prepare_action(name, arguments, idempotency_key, action_context, delivery_hash)
        if request is None or authorization_exists(self.store, request):
            return None
        if self.automatic_authorization is not None and self.automatic_authorization(request) is True:
            issue_authorization(self.store, request, approved_by=SERVER_POLICY_ACTOR,
                                ttl_seconds=self.authorization.grant_ttl_seconds)
            return None
        return request

    def authorize_action(self, name: str, arguments: dict[str, Any], *,
                         idempotency_key: str | None = None,
                         action_context: ActionContext | None = None,
                         approved_by: str, ttl_seconds: int | None = None,
                         expected_action_fingerprint: str | None = None,
                         delivery_hash: str | None = None) -> str | None:
        """Record a decision made by an authenticated UI or local operator.

        Never expose this method as a model tool. Capability permissions do not
        constitute consent; neither do strings or flags in model arguments.
        """
        _, _, _, request, receipt, _ = self._prepare_action(
            name, arguments, idempotency_key, action_context, delivery_hash)
        fingerprint = receipt['scope_hash'] if receipt else (request.scope_hash if request else None)
        if expected_action_fingerprint is not None and fingerprint != expected_action_fingerprint:
            raise StoreError('authorization_scope_mismatch', 'The prepared action changed since it was presented')
        if receipt is not None:
            return receipt['authorization_id']
        if request is None:
            return None
        ttl = self.authorization.grant_ttl_seconds if ttl_seconds is None else ttl_seconds
        if type(ttl) is not int or not 1 <= ttl <= self.authorization.grant_ttl_seconds:
            raise ValueError('Authorization TTL exceeds the configured policy')
        return issue_authorization(self.store, request, approved_by=approved_by, ttl_seconds=ttl)

    def revoke_action_authorization(self, identifier: str, *, revoked_by: str) -> None:
        """Trusted operator API; a claimed effect cannot be undone by revocation."""
        revoke_authorization(self.store, identifier, revoked_by=revoked_by)

    def call(self, name: str, arguments: dict[str, Any], *, run_id: str | None = None,
             idempotency_key: str | None = None, action_context: ActionContext | None = None,
             delivery_hash: str | None = None) -> Result:
        """Execute or read an exact receipt.

        ``delivery_hash`` is an adapter-only fingerprint of the original input,
        calculated before freezing external resources. It conveys no consent and
        must never become a model-facing parameter.
        """
        run_id = run_id or self.create_run(name)
        call_id = uuid4().hex
        try:
            capability, arguments, request_hash, request, receipt, raw_hash = self._prepare_action(
                name, arguments, idempotency_key, action_context, delivery_hash)
        except StoreError as exc:
            return self._reject(exc.code, str(exc), run_id, call_id, name, details=exc.details)
        key = idempotency_key if not capability.read_only else None
        try:
            if receipt is not None:
                self.store.check_active(run_id)
                replay = receipt['result']
            else:
                replay = self.store.claim_call(run_id, call_id, name, arguments, key, request_hash,
                    action_authorization=request, raw_request_hash=raw_hash,
                    required_permissions=self._check_action_permissions(capability, arguments),
                    execution_role=capability.execution_role)
        except StoreError as exc:
            return self._reject(exc.code, str(exc), run_id, call_id, name, details=exc.details)
        if replay is not None:
            result = Result.from_dict(replay)
            result.replayed = True
            if capability.replay_warning is not None:
                result.warnings.append(capability.replay_warning())
            self.emit('call.replayed', {'capability': name, 'original_call_id': result.call_id, 'execution_role': capability.execution_role}, run_id, call_id)
            return self._delivery_result(result)
        context = ExecutionContext(self, run_id, call_id, name, idempotency_key=key or '')
        if not capability.read_only and capability.invalidates:
            context.invalidate(*capability.invalidates)
        cache_key = digest({'namespace': self.cache_namespace, 'request_hash': request_hash,
            **({'output_schema': capability.output_schema} if capability.output_schema is not None else {})})
        versions = self.store.tag_versions(tuple(capability.cache_tags))
        self.emit('call.started', {'capability': name}, run_id, call_id)
        started = time.monotonic()
        try:
            with capability.execution_guard(arguments) if capability.execution_guard else nullcontext():
                cached = self.store.cache_get(cache_key) if capability.cache_ttl else None
                if cached is not None:
                    result = Result.from_dict(cached)
                    result.cached = True
                    result.replayed = False
                else:
                    context.check_cancelled()
                    output = capability.handler(arguments, context)
                    result = output if isinstance(output, Result) else Result(data=output)
                    context.check_cancelled()
            result.run_id, result.call_id = run_id, call_id
            if not isinstance(result.ok, bool) or (not result.ok and result.error is None):
                raise ValueError('A failed result must have a structured error')
            # Cached data already passed the same version-pinned backend
            # contract before server assessment metadata was attached. That
            # metadata must not be reinterpreted as backend output on replay.
            if result.ok and capability.output_schema is not None and cached is None:
                try:
                    validate(result.data, capability.output_schema)
                except ValidationError:
                    # Invalid backend fields may contain raw driver diagnostics.
                    # Preserve them only in the private operator journal, never
                    # in the failed public result or its evidence copy.
                    result = replace(result, ok=False, data=None,
                        backend_diagnostic={'schema_version': 1, 'data': result.data},
                        error=Failure('invalid_output_contract',
                            'The capability output does not satisfy its declared contract.'))
            if result.backend_diagnostic is not None:
                if result.ok:
                    result = replace(result, backend_diagnostic=None)
                else:
                    result.error = replace(result.error, details={**result.error.details,
                        'backend_diagnostic_retained': True,
                        'backend_diagnostic_sha256': digest(result.backend_diagnostic)})
            serialized = encode(result.to_journal_dict())
            if len(serialized.encode()) > self.max_stored_result_bytes:
                result = Result(ok=False, error=Failure('result_storage_limit', 'Result exceeds the declared storage capacity',
                                                       details={'bytes': len(serialized.encode()),
                                                           'sha256': digest(result.to_journal_dict()),
                                                           **({'backend_diagnostic_retained': False}
                                                              if result.backend_diagnostic is not None else {})}),
                                run_id=run_id, call_id=call_id)
        except StoreError as exc:
            result = Result(ok=False, error=Failure(exc.code, str(exc), details=exc.details), run_id=run_id, call_id=call_id)
        except PermissionError:
            result = Result(ok=False, error=Failure('access_denied', 'Access to the requested source or operation is not authorized in this session.'),
                            run_id=run_id, call_id=call_id)
        except Exception as exc:
            # Do not expose exception text: drivers may include connection strings,
            # credentials or query data. Plugins can return a safe explicit Failure.
            result = Result(ok=False, error=Failure('execution_failed', 'Capability execution failed',
                                                   details={'exception_type': type(exc).__name__}),
                            run_id=run_id, call_id=call_id)
        authorization_evidence = None
        if not capability.read_only:
            policy_authorized = False
            if request is not None and self.automatic_authorization is not None:
                with self.store._lock:
                    policy_authorized = self.store._connection.execute(
                        'SELECT 1 FROM action_authorizations WHERE claimed_call_id=? AND approved_by_hash=?',
                        (call_id, digest(SERVER_POLICY_ACTOR))).fetchone() is not None
            authorization_evidence = self.store.record_evidence(run_id, call_id,
                {'schema_version': 1, 'mode': self.authorization.mode,
                'consent_bound': request is not None and not policy_authorized,
                **({'policy_authorized': True} if policy_authorized else {}),
                'mutation_class': capability.mutation_class,
                'idempotency_reserved': key is not None}, source='action.authorization')
        for evidence_id in context.evidence_ids:
            if evidence_id not in result.evidence_ids:
                result.evidence_ids.append(evidence_id)
        if (self.result_metadata is not None and capability.execution_role != 'assessment'
                and not result.cached and (result.data is None or isinstance(result.data, dict))):
            try:
                metadata = self.result_metadata(deepcopy(replace(result, backend_diagnostic=None)), context)
                if not isinstance(metadata, dict) or set(metadata) - {'assessment_facts', 'assessment_facts_truncated'}:
                    raise ValueError('Invalid result metadata')
                candidate = {**(result.data or {}), **metadata}
                if not metadata and result.data is None:
                    candidate = None
                if len(encode(candidate).encode()) > self.max_stored_result_bytes - 4096:
                    raise ValueError('Result metadata exceeds available result budget')
                result.data = candidate
            except Exception:
                # Instrumentation cannot erase a real result, especially after
                # a modifying action. Its absence remains an assessment limit.
                if isinstance(result.data, dict):
                    result.data.pop('assessment_facts', None)
                    result.data.pop('assessment_facts_truncated', None)
                result.warnings.append('Contextual fact references are unavailable; no additional measurement was performed.')
        evidence_id = self.store.record_evidence(run_id, call_id, {
            'capability': name, 'ok': result.ok, 'data': result.data,
            'error': result.to_dict()['error'], 'cached': result.cached,
            'duration_seconds': time.monotonic() - started,
        }, source=name)
        result.evidence_ids.append(evidence_id)
        if authorization_evidence is not None:
            result.evidence_ids.append(authorization_evidence)
        # Any attempted mutation can have partial effects. Invalidate even on
        # failure and never silently retry a failed/uncertain write.
        if not capability.read_only and capability.invalidates:
            context.invalidate(*capability.invalidates)
        self.store.finish_call(call_id, result.to_journal_dict(), uncertain=not capability.read_only and not result.ok)
        if result.ok and capability.cache_ttl and not result.cached:
            self.store.cache_put(cache_key, result.to_dict(), capability.cache_ttl, versions)
        self.emit('call.completed' if result.ok else 'call.failed',
                  {'capability': name, 'evidence_ids': result.evidence_ids, 'cached': result.cached,
                   'error_code': result.error.code if result.error else None}, run_id, call_id)
        return self._delivery_result(result)
