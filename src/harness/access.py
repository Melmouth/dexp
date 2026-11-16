"""Explicit session access to protected sources, independent of transports and providers.

The gate covers source access and measurements. Previously observed global
catalog metadata is not a live source read. Production mappings describe identity;
they never redirect reads or writes to another source.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import threading


ACTIVATION_PASSPHRASE = 'HERE BE DRAGONS'


class SourceAccessDenied(PermissionError):
    code = 'source_access_denied'


@dataclass(frozen=True)
class _ActorScope:
    store: object
    workspace_id: str
    user_id: str
    sources: frozenset[str]
    expires_at: float
    session_id: str
    read_only: bool = False


def validate_protected_sources(value, sources, workspace=None):
    if not isinstance(value, dict):
        raise ValueError('protected_sources must map protected aliases to production aliases')
    for alias, production in value.items():
        if not isinstance(production, str) or alias not in sources or production not in sources:
            raise ValueError('protected_sources aliases and production targets must be configured sources')
        if alias == production or production in value:
            raise ValueError('protected_sources cannot contain self references, chains or cycles')
        # SQL is not schema-confined. Two aliases of the same configured
        # connection cannot truthfully promise distinct access permissions.
        settings = sources[alias]
        if settings.get('driver') in ('sqlite', 'postgres'):
            def identity(candidate):
                location = candidate.get('location')
                if candidate.get('driver') == 'sqlite' and isinstance(location, str):
                    path = Path(location)
                    path = (Path(workspace or Path.cwd()) / path).resolve()
                    try:
                        stat = path.stat()
                        return ('sqlite_file', stat.st_dev, stat.st_ino)
                    except OSError:
                        return ('sqlite_path', str(path))
                return (candidate.get('driver'), location)
            if any(other not in value and identity(candidate) == identity(settings)
                   for other, candidate in sources.items()):
                raise ValueError('Protected and unprotected SQL sources cannot share a configured connection')
    return dict(value)


class SourceAccessPolicy:
    def __init__(self, protected_sources=None):
        self.protected_sources = dict(protected_sources or {})
        self._active = False
        self._lock = threading.Condition(threading.RLock())
        self._readers = 0
        self._closing = False
        self._local = threading.local()
        self._actor = ContextVar('harness_source_actor_' + str(id(self)), default=None)
        self._actor_required = False
        self._actor_activations = {}

    def require_actor_scope(self):
        """Enable fail-closed product mode; standalone runtimes keep local gates."""
        self._actor_required = True

    @property
    def actor_scoped(self):
        return self._actor_required

    @contextmanager
    def actor_scope(self, *, store, workspace_id, user_id, sources, expires_at, session_id='', read_only=False):
        # This context is installed by the authenticated server, never from tool
        # arguments. ContextVars separate concurrent tasks and can be copied into
        # the trusted parent SQL dispatcher without transporting source secrets.
        if type(read_only) is not bool:
            raise ValueError('Source access mode must be explicit')
        scope = _ActorScope(store, workspace_id, user_id, frozenset(sources), expires_at, session_id, read_only)
        token = self._actor.set(scope)
        try:
            self._current_actor()
            yield
        finally:
            self._actor.reset(token)

    def _current_actor(self):
        actor = self._actor.get()
        if actor is None:
            if self._actor_required:
                raise SourceAccessDenied('Authenticated source access context is required.')
            return None
        if actor.store.clock() >= actor.expires_at:
            raise SourceAccessDenied('The authenticated source access context has expired.')
        return actor

    @staticmethod
    def _actor_sources(actor):
        try:
            managed = actor.store.collaboration_enabled(actor.workspace_id)
            sources = (actor.sources & frozenset(actor.store.source_scope(actor.workspace_id, actor.user_id))
                       if managed else actor.sources)
            if actor.session_id:
                access = actor.store.authorize_session(actor.session_id, actor.user_id, write=not actor.read_only)
                if access['workspace_id'] != actor.workspace_id or not actor.read_only and access['requires_own_binding']:
                    raise SourceAccessDenied('This actor no longer owns the active source connection.')
                if managed:
                    sources &= frozenset(access['effective_sources'])
            return sources
        except PermissionError:
            raise
        except Exception as error:
            # ProductError is deliberately not imported into the portable core.
            # Revocation and unavailable authority fail closed before source IO.
            raise SourceAccessDenied('Current source permissions cannot be verified.') from error

    def _actor_activation(self, actor, source):
        if actor.store.collaboration_enabled(actor.workspace_id):
            return actor.store.source_activation(actor.workspace_id, actor.user_id, source, session_id=actor.session_id)
        with self._lock:
            state = self._actor_activations.get((actor.workspace_id, actor.user_id, actor.session_id, source))
            return {'source_id': source, 'revision': state[0] if state else 0,
                    'expires_at': state[1] if state else None,
                    'active': bool(state and state[1] > actor.store.clock())}

    def _actor_set_activations(self, actor, sources, *, active, ttl_seconds=300):
        if actor.store.collaboration_enabled(actor.workspace_id):
            actor.store.set_source_activations(actor.workspace_id, actor.user_id, sources,
                                               active=active, ttl_seconds=ttl_seconds, session_id=actor.session_id)
            return
        with self._lock:
            for source in sources:
                key = (actor.workspace_id, actor.user_id, actor.session_id, source)
                previous = self._actor_activations.get(key, (0, 0))
                self._actor_activations[key] = (previous[0] + 1, actor.store.clock() + ttl_seconds if active else 0)

    def _actor_require(self, actor, source, mutation=False):
        if actor.read_only and mutation:
            raise SourceAccessDenied('This source context is read-only.')
        if source not in self._actor_sources(actor):
            raise SourceAccessDenied('The selected source is outside this actor’s authorized scope.')
        if source in self.protected_sources:
            if mutation:
                raise SourceAccessDenied('Knowledge and policy writes to protected sources are disabled.')
            if not self._actor_activation(actor, source)['active']:
                raise SourceAccessDenied('Explicit temporary activation is required for this actor and source.')

    @property
    def active(self):
        actor = self._current_actor()
        if actor is not None:
            sources = self._actor_sources(actor) & self.protected_sources.keys()
            return bool(sources) and all(self._actor_activation(actor, source)['active']
                                         for source in sources)
        with self._lock:
            return self._active

    def allowed(self, source):
        try:
            actor = self._current_actor()
            if actor is not None:
                self._actor_require(actor, source)
                return True
        except Exception:
            # Do not treat an unavailable/expired authority as an open source.
            # allowed() is a predicate used by catalog filtering, not an audit.
            return False
        with self._lock:
            return (self._active and not self._closing) or source not in self.protected_sources

    def require(self, source, *, mutation=False):
        actor = self._current_actor()
        if actor is not None:
            self._actor_require(actor, source, mutation)
            return
        with self._lock:
            if source in self.protected_sources:
                if mutation:
                    raise SourceAccessDenied('Knowledge and policy writes to protected sources are disabled; no production redirection is performed.')
                if not self._active or (self._closing and not getattr(self._local, 'depth', 0)):
                    raise SourceAccessDenied('Protected source access is closed for this runtime session; explicit activation is required.')

    @contextmanager
    def operation(self, sources=(), *, mutation=False):
        actor = self._current_actor()
        if actor is not None:
            sources = tuple(sources)
            for source in sources:
                self._actor_require(actor, source, mutation)
            yield
            # A revocation or token expiry during a query must also prevent its
            # result from reaching a cache or the caller after the IO finishes.
            self._current_actor()
            for source in sources:
                self._actor_require(actor, source, mutation)
            return
        protected = any(source in self.protected_sources for source in sources)
        if not protected:
            yield
            return
        with self._lock:
            for source in sources:
                self.require(source, mutation=mutation)
            self._readers += 1
            self._local.depth = getattr(self._local, 'depth', 0) + 1
        try:
            yield
        finally:
            with self._lock:
                self._local.depth -= 1
                self._readers -= 1
                self._lock.notify_all()

    def activate(self, confirm):
        actor = self._current_actor()
        if actor is not None:
            if confirm != ACTIVATION_PASSPHRASE:
                raise SourceAccessDenied('Activation requires the exact confirmation phrase HERE BE DRAGONS.')
            ttl = min(300, int(actor.expires_at - actor.store.clock()))
            if ttl < 1:
                raise SourceAccessDenied('The authenticated source access context has expired.')
            sources = sorted(self._actor_sources(actor) & self.protected_sources.keys())
            if sources:
                self._actor_set_activations(actor, sources, active=True, ttl_seconds=ttl)
            return self.status()
        with self._lock:
            if confirm != ACTIVATION_PASSPHRASE:
                raise SourceAccessDenied('Activation requires the exact confirmation phrase HERE BE DRAGONS.')
            while self._closing:
                self._lock.wait()
            self._active = True
            return self.status()

    def deactivate(self):
        actor = self._current_actor()
        if actor is not None:
            sources = sorted(self._actor_sources(actor) & self.protected_sources.keys())
            if sources:
                self._actor_set_activations(actor, sources, active=False)
            return self.status()
        with self._lock:
            self._closing = True
            while self._readers:
                self._lock.wait()
            self._active = False
            self._closing = False
            self._lock.notify_all()
            return self.status()

    def status(self):
        actor = self._current_actor()
        if actor is not None:
            sources = sorted(self._actor_sources(actor) & self.protected_sources.keys())
            states = [self._actor_activation(actor, source) for source in sources]
            return {'active': bool(states) and all(state['active'] for state in states), 'protected_sources': sources,
                    'activations': states, 'scope': 'Authenticated actor and workspace only; temporary and revision-bound.'}
        with self._lock:
            return {'active': self._active, 'protected_sources': sorted(self.protected_sources),
                    'scope': 'This runtime session only; replayed receipts do not change access.'}

    def replay_warning(self):
        return 'Historical receipt only; current session source access is ' + ('active.' if self.active else 'inactive.')

    def register(self, registry):
        """Native deployments can activate the same gate without compatibility."""
        from harness.core import Capability
        for name, method, write in (('status', self.status, False), ('activate', self.activate, True),
                                     ('deactivate', self.deactivate, True)):
            schema = {'type': 'object', 'properties': {}, 'additionalProperties': False}
            if name == 'activate':
                schema.update(properties={'confirm': {'type': 'string'}}, required=['confirm'])
            registry.register(Capability('access.' + name, 'Session access to explicitly protected sources',
                lambda arguments, context, method=method: method(**arguments), input_schema=schema,
                permission='access.write' if write else 'read', read_only=not write,
                invalidates=('catalog', 'legacy') if write else (),
                execution_guard=lambda arguments: self.operation(),
                replay_warning=self.replay_warning if write else None))
