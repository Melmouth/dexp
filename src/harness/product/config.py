"""Administrator-owned product configuration, never writable from chat tools."""
from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlparse
from harness.context import ContextPolicy


def _identifier(value, field_name):
    if not isinstance(value, str) or not value or len(value) > 256 or any(ord(x) < 32 for x in value):
        raise ValueError(f'{field_name} must be a bounded identifier')
    return value


@dataclass(frozen=True)
class Workspace:
    id: str
    config_path: Path | None = None
    exposed_root: Path | None = None
    groups: tuple[str, ...] = ()
    users: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ('read',)
    sources: tuple[str, ...] = ()
    profile: str = 'business-remote'
    policy_version: str = '1'
    source_namespaces: dict[str,str] = field(default_factory=dict)
    managed: bool = False
    owner_users: tuple[str, ...] = ()
    documents_root: Path | None = None
    conversation_files_root: Path | None = None
    label: str | None = None

    def __post_init__(self):
        _identifier(self.id, 'workspace.id')
        if self.label is not None:
            _identifier(self.label, 'workspace.label')
            if not self.label.strip():
                raise ValueError('workspace.label must contain a visible name')
        for name in ('groups', 'users', 'capabilities', 'sources', 'owner_users'):
            values = getattr(self, name)
            if not isinstance(values, (tuple, list)) or any(not isinstance(x, str) or not x or len(x) > 256 for x in values):
                raise ValueError(f'workspace.{name} must be an explicit list of identifiers')
            object.__setattr__(self, name, tuple(values))
        if type(self.managed) is not bool or (self.owner_users and not self.managed):
            raise ValueError('Managed workspace ownership must be explicit')
        if (not isinstance(self.source_namespaces,dict) or set(self.source_namespaces)-set(self.sources)
                or any(not isinstance(v,str) or not v or len(v)>256 for v in self.source_namespaces.values())):
            raise ValueError('source_namespaces must map configured sources to stable namespace identifiers')
        object.__setattr__(self,'source_namespaces',dict(self.source_namespaces))
        _identifier(self.profile, 'workspace.profile')
        _identifier(self.policy_version, 'workspace.policy_version')
        if '*' in self.capabilities:
            raise ValueError('Workspace permissions require an explicit list')
        if self.exposed_root is not None:
            object.__setattr__(self, 'exposed_root', Path(self.exposed_root).resolve())
        if self.config_path is not None:
            object.__setattr__(self, 'config_path', Path(self.config_path).resolve())
        for name in ('documents_root','conversation_files_root'):
            value=getattr(self,name)
            if value is not None:
                object.__setattr__(self,name,Path(value).resolve())
        if self.documents_root and self.conversation_files_root and (
                self.documents_root.is_relative_to(self.conversation_files_root)
                or self.conversation_files_root.is_relative_to(self.documents_root)):
            raise ValueError('Shared read-only documents and private conversation files must be disjoint')


@dataclass(frozen=True)
class CatalogRefreshPolicy:
    workspace_id: str
    connector: str
    interval_seconds: int = 300
    max_age_seconds: int = 900
    max_duration_seconds: int = 60
    delivery_contract: str = 'auto'
    delivery_location: Path | None = None
    delivery_run_results: Path | None = None
    delivery_receipt: Path | None = None

    def __post_init__(self):
        _identifier(self.workspace_id, 'catalog_refresh.workspace_id')
        from harness.connectors.base import validate_name
        validate_name(self.connector)
        for name, maximum in (('interval_seconds',86400),('max_age_seconds',604800),
                              ('max_duration_seconds',300)):
            value=getattr(self,name)
            if type(value) is not int or not 1<=value<=maximum:
                raise ValueError(f'catalog_refresh.{name} must be between 1 and {maximum}')
        if self.max_age_seconds<self.interval_seconds:
            raise ValueError('Catalog maximum age cannot be shorter than its refresh interval')
        if self.delivery_contract not in ('auto','snapshot_only','live_observation','current_delivery'):
            raise ValueError('Unknown catalog delivery contract')
        for name in ('delivery_location','delivery_run_results','delivery_receipt'):
            value=getattr(self,name)
            if value is None:continue
            if (not isinstance(value,(str,Path)) or not str(value) or len(str(value))>4096
                    or '://' in str(value) or any(ord(c)<32 for c in str(value))
                    or not Path(value).is_absolute()):
                raise ValueError(f'catalog_refresh.{name} must be an absolute local file path')
            object.__setattr__(self,name,Path(value).resolve())
        if self.delivery_contract=='current_delivery' and self.delivery_location is None:
            raise ValueError('Current delivery requires an explicit authoritative delivery location')
        if any(getattr(self,name) is not None for name in ('delivery_location','delivery_run_results','delivery_receipt')) and (
                self.delivery_contract!='current_delivery' or self.delivery_location is None):
            raise ValueError('Delivery paths require the explicit current_delivery contract and location')
        if (self.delivery_run_results is not None
                and self.delivery_run_results.name==self.delivery_location.name):
            raise ValueError('Delivery artifacts require distinct file basenames for receipt identity')


@dataclass(frozen=True)
class CatalogRefreshConfig:
    interval_seconds: int = 0
    policies: tuple[CatalogRefreshPolicy,...] = ()

    def __post_init__(self):
        if type(self.interval_seconds) is not int or not 0<=self.interval_seconds<=300:
            raise ValueError('Catalog scheduler interval must be between 0 (off) and 300 seconds')
        if not isinstance(self.policies,(tuple,list)):
            raise ValueError('Catalog refresh policies must be an explicit list')
        policies=tuple(CatalogRefreshPolicy(**item) if isinstance(item,dict) else item for item in self.policies)
        if any(not isinstance(item,CatalogRefreshPolicy) for item in policies):
            raise ValueError('Invalid catalog refresh policy')
        if len({(item.workspace_id,item.connector) for item in policies})!=len(policies):
            raise ValueError('Catalog refresh policies must have unique workspace/connector identities')
        object.__setattr__(self,'policies',policies)
        if self.interval_seconds and not policies:
            raise ValueError('Enabled catalog maintenance requires explicit connector policies')
        if self.interval_seconds and any(item.interval_seconds+item.max_duration_seconds+self.interval_seconds>
                item.max_age_seconds for item in policies):
            raise ValueError('Catalog cadence, duration budget and polling margin exceed the maximum age')

    @classmethod
    def parse(cls,value):
        if type(value) is int and value==0:return cls()
        if isinstance(value,cls):return value
        if isinstance(value,dict):return cls(**value)
        raise ValueError('catalog_refresh must be 0 (off) or an explicit typed policy')


@dataclass(frozen=True)
class ProductConfig:
    state: Path
    host: str = '127.0.0.1'
    port: int = 8787
    allowed_origins: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = ('localhost', '127.0.0.1', '[::1]')
    authentication_mode: str = 'oidc'
    local_login_window_seconds: int = 300
    local_login_account_limit: int = 12
    local_login_peer_limit: int = 40
    local_login_global_limit: int = 300
    issuer: str = ''
    audience: str = ''
    jwks_url: str = ''
    algorithms: tuple[str, ...] = ('RS256',)
    groups_claim: str = 'groups'
    operator_groups: tuple[str, ...] = ()
    workspaces: tuple[Workspace, ...] = ()
    max_token_age_seconds: int = 3600
    max_concurrent_per_user: int = 2
    max_concurrent_total: int = 16
    consent_ttl_seconds: int = 300
    max_task_seconds: int = 1800
    provider_config: Path | None = None
    authorization_endpoint: str = ''
    token_endpoint: str = ''
    client_id: str = ''
    redirect_uri: str = ''
    client_secret_env: str | None = None
    static_root: Path | None = None
    trust_proxy_headers: bool = False
    tenant_id: str = 'default'
    persistence: object = None
    execution_role: str = 'combined'
    native_host_id: str = 'local'
    auth_state_key_env: str | None = None
    worker_lease_seconds: int = 30
    object_storage: object = None
    catalog_refresh: CatalogRefreshConfig = field(default_factory=CatalogRefreshConfig)
    context_policy: ContextPolicy = field(default_factory=ContextPolicy)

    def __post_init__(self):
        object.__setattr__(self, 'state', Path(self.state).resolve())
        object.__setattr__(self,'catalog_refresh',CatalogRefreshConfig.parse(self.catalog_refresh))
        object.__setattr__(self,'context_policy',ContextPolicy.parse(self.context_policy))
        _identifier(self.tenant_id, 'tenant_id')
        if self.authentication_mode not in ('local', 'oidc'):
            raise ValueError('authentication_mode must be local or oidc')
        if type(self.local_login_window_seconds) is not int or not 10<=self.local_login_window_seconds<=3600:
            raise ValueError('local_login_window_seconds must be between 10 and 3600')
        for key in ('local_login_account_limit','local_login_peer_limit','local_login_global_limit'):
            if type(getattr(self,key)) is not int or not 1<=getattr(self,key)<=100000:
                raise ValueError(key+' must be between 1 and 100000')
        _identifier(self.native_host_id, 'native_host_id')
        if self.execution_role not in ('combined', 'api', 'worker'):
            raise ValueError('Invalid execution role')
        if type(self.worker_lease_seconds) is not int or not 5 <= self.worker_lease_seconds <= 300:
            raise ValueError('worker_lease_seconds must be between 5 and 300')
        if self.persistence is not None:
            from harness.persistence import PersistenceSettings
            settings = self.persistence
            if isinstance(settings, dict):
                settings = PersistenceSettings(**settings)
            if not isinstance(settings, PersistenceSettings):
                raise ValueError('Invalid persistence configuration')
            object.__setattr__(self, 'persistence', settings)
            if settings.auto_migrate:
                raise ValueError('Product startup cannot apply state migrations; use the explicit operator command')
            if settings.mode == 'postgres' and not self.auth_state_key_env:
                raise ValueError('PostgreSQL mode requires auth_state_key_env')
        if self.execution_role!='combined' and (self.persistence is None or self.persistence.mode!='postgres'):
            raise ValueError('Separate API/worker roles require PostgreSQL persistence')
        if self.auth_state_key_env is not None:
            import re
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', self.auth_state_key_env):
                raise ValueError('auth_state_key_env must name an environment variable')
        if self.object_storage is not None:
            from .artifacts import ObjectStorageConfig
            storage = ObjectStorageConfig(**self.object_storage) if isinstance(self.object_storage,dict) else self.object_storage
            if not isinstance(storage,ObjectStorageConfig):
                raise ValueError('Invalid private object storage configuration')
            object.__setattr__(self,'object_storage',storage)
        for name in ('allowed_origins', 'allowed_hosts', 'algorithms', 'operator_groups', 'workspaces'):
            values = getattr(self, name)
            if not isinstance(values, (tuple, list)):
                raise ValueError(f'{name} must be an explicit list')
            if name != 'workspaces' and any(not isinstance(x, str) or not x for x in values):
                raise ValueError(f'{name} must contain strings')
            if name == 'workspaces' and any(not isinstance(x, Workspace) for x in values):
                raise ValueError('workspaces must contain Workspace records')
            object.__setattr__(self, name, tuple(values))
        try:
            bind = ipaddress.ip_address(self.host)
        except ValueError:
            raise ValueError('Bind host must be a concrete or wildcard IP address') from None
        if bind.is_multicast or type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError('Invalid bind address or port')
        if not self.allowed_hosts or '*' in self.allowed_hosts:
            raise ValueError('Explicit allowed_hosts are required')
        for origin in self.allowed_origins:
            parsed = urlparse(origin)
            if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1'}):
                raise ValueError('Origins must be HTTPS or explicit local development origins')
            if parsed.path not in ('', '/') or parsed.query or parsed.fragment or parsed.username:
                raise ValueError('Origin must contain only scheme and authority')
        if any(a not in {'RS256', 'RS384', 'RS512', 'ES256', 'ES384', 'EdDSA'} for a in self.algorithms) or not self.algorithms:
            raise ValueError('Only explicit asymmetric JWT algorithms are supported')
        for name in ('max_token_age_seconds', 'max_concurrent_per_user', 'max_concurrent_total',
                     'consent_ttl_seconds', 'max_task_seconds'):
            if type(getattr(self, name)) is not int or getattr(self, name) <= 0:
                raise ValueError(f'{name} must be a positive integer')
        if self.max_token_age_seconds > 3600 or self.consent_ttl_seconds > 3600:
            raise ValueError('Token and consent lifetimes must be bounded to one hour')
        if len({w.id for w in self.workspaces}) != len(self.workspaces):
            raise ValueError('Workspace identifiers must be unique')
        if any(policy.workspace_id not in {workspace.id for workspace in self.workspaces}
                for policy in self.catalog_refresh.policies):
            raise ValueError('Catalog refresh policy requires a configured workspace')
        if self.trust_proxy_headers:
            raise ValueError('Forwarded headers are not trusted by this application; terminate TLS at the controlled ingress')

    @classmethod
    def load(cls, path: str | Path):
        path = Path(path).resolve()
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError('Configuration must be an object')
        allowed = set(cls.__dataclass_fields__)
        if set(value) - allowed:
            raise ValueError('Unknown product configuration field')
        value['state'] = (path.parent / value.get('state', '.product-state')).resolve()
        for key in ('allowed_origins', 'allowed_hosts', 'algorithms', 'operator_groups'):
            if key in value:
                if not isinstance(value[key], list):
                    raise ValueError(f'{key} must be an array')
                value[key] = tuple(value[key])
        workspaces = []
        for raw in value.pop('workspaces', []):
            raw = dict(raw)
            for key in ('groups', 'users', 'capabilities', 'sources', 'owner_users'):
                if key in raw:
                    if not isinstance(raw[key], list):
                        raise ValueError(f'workspace.{key} must be an array')
                    raw[key] = tuple(raw[key])
            if raw.get('exposed_root'):
                raw['exposed_root'] = path.parent / raw['exposed_root']
            if raw.get('config_path'):
                raw['config_path'] = path.parent / raw['config_path']
            for key in ('documents_root','conversation_files_root'):
                if raw.get(key):
                    raw[key]=path.parent/raw[key]
            workspaces.append(Workspace(**raw))
        value['workspaces'] = tuple(workspaces)
        if value.get('static_root'):
            value['static_root'] = path.parent / value['static_root']
        if value.get('provider_config'):
            value['provider_config'] = path.parent / value['provider_config']
        return cls(**value)

    def workspace(self, workspace_id):
        return next((w for w in self.workspaces if w.id == workspace_id), None)
