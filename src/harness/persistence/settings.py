"""Non-secret state connection references and deterministic logical namespaces."""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
import re
import threading
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class PersistenceSettings:
    mode: str = 'sqlite'
    dsn_env: str | None = None
    migration_dsn_env: str | None = None
    application_role: str | None = None
    namespace: str = 'default'
    auto_migrate: bool = False

    def __post_init__(self):
        if self.mode not in {'sqlite', 'postgres'}:
            raise ValueError('State persistence mode must be sqlite or postgres')
        if (not isinstance(self.namespace, str) or not self.namespace.strip()
                or len(self.namespace) > 1024 or any(ord(c) < 32 for c in self.namespace)):
            raise ValueError('State namespace must be a bounded nonempty identifier')
        if type(self.auto_migrate) is not bool:
            raise ValueError('auto_migrate must be an explicit boolean')
        for reference in (self.dsn_env,self.migration_dsn_env):
            if reference is not None and (not isinstance(reference,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',reference)):
                raise ValueError('State connection must reference an environment variable, never a DSN literal')
        if self.application_role is not None and (not isinstance(self.application_role,str)
                or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}',self.application_role)):
            raise ValueError('Invalid PostgreSQL application role')
        if self.mode == 'postgres' and not self.dsn_env:
            raise ValueError('PostgreSQL persistence requires dsn_env')
        if self.mode == 'sqlite' and any(value is not None for value in (self.dsn_env,self.migration_dsn_env,self.application_role)):
            raise ValueError('SQLite persistence cannot declare PostgreSQL credentials')

    @classmethod
    def parse(cls, value=None):
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict) or set(value) - set(cls.__dataclass_fields__):
            raise ValueError('Invalid persistence configuration')
        return cls(**value)

    def scoped(self, scope: str):
        if not isinstance(scope, str) or not scope or len(scope) > 512 or '\x00' in scope:
            raise ValueError('Persistence scope must be a bounded identifier')
        # Length-prefixing makes nested scope identities unambiguous.
        return replace(self, namespace=self.namespace + '/' + str(len(scope)) + ':' + scope)

    def database(self, logical_name: str):
        if not isinstance(logical_name, str) or not logical_name or len(logical_name) > 2048:
            raise ValueError('Logical state database name must be a bounded identifier')
        return DatabaseTarget(self, logical_name)


@dataclass(frozen=True)
class DatabaseTarget:
    settings: PersistenceSettings
    logical_name: str

    @property
    def schema(self):
        digest = hashlib.sha256((self.settings.namespace + '\0' + self.logical_name).encode()).hexdigest()
        return 'h_' + digest[:40]

    def __str__(self):
        return 'state:' + self.schema


_TREES: dict[Path, PersistenceSettings] = {}
_LOCK = threading.RLock()


def register_tree(root, settings):
    settings = PersistenceSettings.parse(settings)
    root = Path(root).resolve()
    with _LOCK:
        previous = _TREES.get(root)
        if previous is not None and previous != settings:
            # A deployment must explicitly replace its runtime before reusing a
            # physical root for a different logical authority.
            if previous.mode != settings.mode or previous.namespace != settings.namespace or previous.dsn_env != settings.dsn_env:
                raise ValueError('State root is already bound to a different persistence authority')
        _TREES[root] = settings
    return settings


def target_for(value, settings=None):
    chosen = state_target_for(value, settings)
    return chosen if chosen is not None and chosen.settings.mode == 'postgres' else None


def state_target_for(value, settings=None):
    """Resolve registered state for either backend, never an unregistered file."""
    if isinstance(value, DatabaseTarget):
        return value
    text = str(value)
    if text == ':memory:':
        return None
    if text.startswith('file:'):
        text = unquote(urlsplit(text).path)
    path = Path(text).resolve()
    if settings is not None:
        chosen = PersistenceSettings.parse(settings)
        return chosen.database(path.name)
    with _LOCK:
        choices = [(root, value) for root, value in _TREES.items()
                   if path.is_relative_to(root)]
    if not choices:
        return None
    root, chosen = max(choices, key=lambda item: len(item[0].parts))
    return chosen.database(path.relative_to(root).as_posix())
