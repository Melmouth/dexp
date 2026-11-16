"""Trusted product transactions and bounded locks; never a model-facing API.

Actor identity comes from the existing server service arguments. Background and
operator operations are classified explicitly. An unscoped raw SQL connection
does not inherit these service permissions.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import inspect

from harness.persistence.security import current_state_scope, state_scope


@dataclass(frozen=True)
class Operation:
    name: str
    resources: tuple[tuple[str, str], ...] = ()


_OPERATION = ContextVar('harness_product_operation', default=Operation('internal'))


def current_operation():
    return _OPERATION.get()


def resolve_store_resources(store):
    """Resolve immutable ownership before locking, then take a stable order."""
    resources = set(current_operation().resources)
    from .task_leases import current_lease
    lease = current_lease()
    if lease is not None and lease[0] is store:
        resources.add(('task_id', str(lease[1])))
    references = {'task_id': ('tasks', 'id'), 'decision_id': ('decisions', 'id'),
                  'binding_id': ('bindings', 'id')}
    unresolved = [(kind, identity) for kind, identity in resources if kind in references]
    if unresolved:
        # These parent relationships never change. A missing/forbidden row is
        # still rejected by the original service; this lookup grants nothing.
        with store.read_db() as probe:
            for kind, identity in unresolved:
                table, key = references[kind]
                row = probe.execute(f'SELECT session_id FROM {table} WHERE {key}=?', (identity,)).fetchone()
                if row is not None:
                    resources.add(('conversation', str(row['session_id'])))
    return tuple(sorted(resources))


@contextmanager
def store_scope():
    """Only a trusted store entry, not connect(), supplies service authority."""
    scope = current_state_scope()
    if scope.actor_id is not None or scope.service:
        yield
    else:
        with state_scope(service=True):
            yield


def _actor(values, name):
    if name == 'principal':
        return getattr(values.get('principal'), 'user_id', None)
    if name == 'user':
        value = values.get('user')
        return getattr(value, 'user_id', value)
    if name == 'session_actor':
        return values.get('actor_user_id') or values.get('session', {}).get('user_id')
    if name == 'parent_actor':
        return values.get('parent', {}).get('user_id')
    return values.get(name)


def _resources(name, values):
    result = set()
    session = (values.get('session_id') or values.get('session', {}).get('id')
               or values.get('parent', {}).get('session_id'))
    if session:
        result.add(('conversation', str(session)))
    workspace = values.get('workspace_id') or getattr(values.get('workspace'), 'id', None)
    # Membership changes already lock the workspace row. Independent sessions
    # must not acquire an exclusive workspace-wide advisory lock.
    if workspace and name in {'ensure_workspace', 'set_member', 'reconcile_workspace_configuration'}:
        result.add(('workspace', str(workspace)))
    for key in ('task_id', 'decision_id', 'binding_id', 'job_id'):
        if values.get(key):
            result.add((key, str(values[key])))
    if name in {'create_task', 'delegate'}:
        result.add(('admission', 'capacity'))
    if name in {'replace_provider_connections', 'save_provider_connections', 'bootstrap_provider_connections'}:
        result.add(('registry', 'connections'))
    return tuple(sorted(result))


def operation(*, actor=None):
    """Classify existing service methods without changing their signatures."""
    def decorate(method):
        signature = inspect.signature(method)

        @wraps(method)
        def call(*args, **kwargs):
            values = signature.bind(*args, **kwargs).arguments
            identity = _actor(values, actor) if actor else None
            outer = current_state_scope()
            workspace = values.get('workspace_id') or getattr(values.get('workspace'), 'id', None)
            if actor is not None and identity is None:
                from .store import ProductError
                raise ProductError('state_identity_required', 'Identité du traitement absente.', 403)
            if outer.actor_id is not None and not outer.service:
                from .store import ProductError
                if identity is not None and identity != outer.actor_id:
                    raise ProductError('state_actor_conflict', 'L’identité du traitement a changé.', 403)
                if outer.workspace_id is not None and workspace is not None and workspace != outer.workspace_id:
                    raise ProductError('state_workspace_conflict', 'L’espace du traitement a changé.', 403)
                identity = outer.actor_id
                workspace = workspace or outer.workspace_id
            resources = set(current_operation().resources) | set(_resources(method.__name__, values))
            token = _OPERATION.set(Operation(method.__name__, tuple(sorted(resources))))
            try:
                # A nested trusted helper keeps its caller's identity. Only an
                # unscoped internal entry receives explicit service authority.
                if identity is None:
                    identity, workspace = outer.actor_id, workspace or outer.workspace_id
                with state_scope(identity, workspace, service=identity is None):
                    return method(*args, **kwargs)
            finally:
                _OPERATION.reset(token)
        return call
    return decorate


ACTOR_OPERATIONS = {
    'session': 'user_id', 'sessions': 'user_id', 'delete_session': 'user_id',
    'create_session': 'user_id', 'revise': 'session_actor', 'create_task': 'session_actor',
    'task': 'user_id', 'decide': 'user_id', 'revoked': 'principal', 'delegate': 'parent_actor',
    'save_provider_login': 'user_id', 'provider_login': 'user_id',
    'observe_identity': 'principal', 'authorize_workspace': 'user_id', 'source_scope': 'user_id',
    'effective_workspace': 'user', 'members': 'actor_user_id', 'set_member': 'actor_user_id',
    'reconcile_workspace_configuration': 'actor_user_id', 'authorize_capability': 'user_id',
    'can_use_connection': 'user_id', 'authorize_session': 'user_id', 'file_session_scope': 'user_id',
    'require_actor_binding': 'actor_user_id', 'share_session': 'actor_user_id',
    'session_shares': 'actor_user_id', 'leave_session': 'user_id', 'activate_source': 'user_id',
    'set_source_activations': 'user_id', 'source_activation': 'user_id', 'deactivate_source': 'user_id',
    'native_login_dispatch': 'user_id', 'cancel_native_login': 'user_id',
    'artifacts_for_session': 'actor', 'rename_session': 'user_id', 'accept_native_title': 'user_id',
}

SERVICE_OPERATIONS = frozenset({
    'event', 'binding', 'task_state', 'recover', 'events', 'page_events', 'request_decision', 'decision',
    'revoke', 'seal_children', 'seal_childless', 'pending_children', 'claim_runtime_scope', 'native_session',
    'update_native_session', 'collaboration_enabled', 'ensure_workspace',
    'admit_storage_location', 'runtime_scope', 'adopt_runtime_scope', 'bind_runtime_run',
    'authorize_runtime_run', 'enqueue_dispatch', 'assert_dispatch', 'validate_dispatch', 'claim_dispatch',
    'renew_dispatch', 'finish_dispatch', 'cancel_dispatch', 'dispatch_checkpoint',
    'load_dispatch_checkpoint', 'enqueue_native_login', 'create_native_auth_flow',
    'clear_native_account_quarantine', 'claim_native_login', 'assert_native_login',
    'renew_native_login', 'finish_native_login', 'load_provider_accounts',
    'upsert_provider_account', 'bootstrap_provider_accounts', 'save_provider_accounts',
    'load_provider_connections', 'provider_connections_revision', 'load_provider_connections_revision',
    'bootstrap_provider_connections', 'replace_provider_connections', 'save_provider_connections',
})


def bind_store_operations(cls):
    """An explicit closed inventory makes new unclassified entries detectable."""
    for name, actor in ACTOR_OPERATIONS.items():
        setattr(cls, name, operation(actor=actor)(getattr(cls, name)))
    for name in SERVICE_OPERATIONS:
        setattr(cls, name, operation()(getattr(cls, name)))
    return cls
