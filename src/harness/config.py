"""Explicit, portable project configuration. Secrets stay in the environment."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib

from harness.persistence import PersistenceSettings
from harness.core.authorization import AuthorizationPolicy, parse_authorization_policy


@dataclass(frozen=True)
class Config:
    workspace: Path
    state: Path
    name: str = "Data Explorer"
    instructions: str = ""
    grants: tuple[str, ...] = ("read",)
    max_calls: int = 0
    sources: dict = field(default_factory=dict)
    compatibility: bool = False
    bootstrap_catalog: bool = False
    protected_sources: dict = field(default_factory=dict)
    quality_monitoring: dict = field(default_factory=dict)
    authorization: AuthorizationPolicy = field(default_factory=AuthorizationPolicy)
    assessment: dict = field(default_factory=dict)
    persistence: PersistenceSettings | dict | None = None

    result_storage: dict = field(default_factory=dict)
    search_ranking: dict = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, 'persistence', PersistenceSettings.parse(self.persistence))
        object.__setattr__(self, 'authorization', parse_authorization_policy(self.authorization))
        from harness.core.result_storage import storage_policy
        object.__setattr__(self, 'result_storage', storage_policy(self.result_storage))
        from harness.assessment.contracts import validate_policy
        object.__setattr__(self, 'assessment', validate_policy(self.assessment))
        from harness.compat.ranking import validate_ranking_policy
        object.__setattr__(self, 'search_ranking', validate_ranking_policy(self.search_ranking))

    @classmethod
    def load(cls, path: Path | None = None, workspace: Path | None = None, *,
             connector_registry=None) -> Config:
        """Validate configuration through explicitly registered connector kinds.

        Validation never constructs or probes a connector. Applications providing
        additional kinds pass the same registry here and to ``create_app``.
        Configuration cannot import arbitrary Python modules or factories.
        """
        data = {}
        if path is not None:
            path = path.resolve()
            with path.open('rb') as stream:
                data = tomllib.load(stream)
        root = (workspace or (path.parent if path else Path.cwd())).resolve()
        if set(data) - {'harness', 'sources'}:
            raise ValueError('Unknown configuration section; expected harness or sources')
        settings = data.get('harness', {})
        if not isinstance(settings, dict):
            raise ValueError('harness must be a TOML table')
        if set(settings) - {'state', 'name', 'instructions', 'grants', 'max_calls',
                            'compatibility', 'bootstrap_catalog', 'protected_sources', 'quality_monitoring',
                            'authorization', 'assessment', 'persistence', 'result_storage', 'search_ranking'}:
            raise ValueError('Unknown harness setting')
        state_value = settings.get('state', '.harness')
        if not isinstance(state_value, str) or not state_value.strip() or '\x00' in state_value:
            raise ValueError('state must be a nonempty filesystem path')
        state = Path(state_value)
        if not state.is_absolute():
            state = root / state
        maximum = settings.get('max_calls', 0)
        if type(maximum) is not int or maximum < 0:
            raise ValueError('max_calls must be a nonnegative integer (0 means unlimited)')
        grants = settings.get('grants', ['read'])
        if not isinstance(grants, list) or not all(isinstance(x, str) and x.strip() == x and x for x in grants):
            raise ValueError('grants must be an array of permission names')
        instructions = settings.get('instructions', '')
        if not isinstance(instructions, str):
            raise ValueError('instructions must be a string')
        name = settings.get('name', 'Data Explorer')
        if not isinstance(name, str) or not name.strip():
            raise ValueError('name must be a nonempty string')
        for flag in ('compatibility', 'bootstrap_catalog'):
            if type(settings.get(flag, False)) is not bool:
                raise ValueError(f'{flag} must be a boolean')
        sources = data.get('sources', {})
        if not isinstance(sources, dict):
            raise ValueError('sources must be a TOML table')
        if connector_registry is None:
            from harness.connectors import default_registry
            connector_registry = default_registry()
        for source_name, source in sources.items():
            if not isinstance(source, dict):
                raise ValueError('Each source must be a TOML table')
            connector_registry.validate(source_name, source)
        from harness.access import validate_protected_sources
        from harness.quality_monitoring import validate_quality_monitoring
        protected = validate_protected_sources(settings.get('protected_sources', {}), sources, root)
        monitoring = validate_quality_monitoring(settings.get('quality_monitoring', {}), sources)
        return cls(root, state.resolve(), name, instructions,
                   tuple(dict.fromkeys(grants)), maximum, sources,
                   settings.get('compatibility', False), settings.get('bootstrap_catalog', False), protected, monitoring,
                   parse_authorization_policy(settings.get('authorization')), settings.get('assessment', {}), settings.get('persistence'), settings.get('result_storage', {}), settings.get('search_ranking', {}))
