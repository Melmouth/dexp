"""Transport-neutral contracts. Plugins receive data and an execution context."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, TYPE_CHECKING

from .semantics import CapabilitySemantics

if TYPE_CHECKING:
    from .runtime import ExecutionContext


@dataclass(frozen=True)
class Failure:
    code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class Result:
    ok: bool = True
    data: Any = None
    error: Failure | None = None
    evidence_ids: list[str] = field(default_factory=list)
    run_id: str = ''
    call_id: str = ''
    cached: bool = False
    replayed: bool = False
    warnings: list[str] = field(default_factory=list)
    methodology: dict[str, Any] | None = None
    delivery: dict[str, Any] | None = None
    # Private operator material. It belongs only to calls.result and must never
    # become model data, an evidence payload, a transport field, or repr output.
    backend_diagnostic: dict[str, Any] | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        # Exclude the private field before recursively copying dataclass values.
        # Public serialization must not even traverse the private payload.
        result = asdict(replace(self, backend_diagnostic=None))
        result.pop('backend_diagnostic')
        if self.methodology is None:
            result.pop('methodology')
        if self.delivery is None:
            result.pop('delivery')
        return result

    def to_journal_dict(self) -> dict[str, Any]:
        """Serialize the private operator journal; never use this on a wire."""
        result = self.to_dict()
        if self.backend_diagnostic is not None:
            result['backend_diagnostic'] = deepcopy(self.backend_diagnostic)
        return result

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> 'Result':
        value = dict(value)
        if value.get('error') is not None:
            value['error'] = Failure(**value['error'])
        return cls(**value)


@dataclass(frozen=True)
class Capability:
    name: str
    description: str
    handler: Callable[[dict[str, Any], 'ExecutionContext'], Any]
    input_schema: dict[str, Any] | None = None
    permission: str = 'read'
    read_only: bool = True
    cache_ttl: float = 0
    cache_tags: tuple[str, ...] = ()
    invalidates: tuple[str, ...] = ()
    execution_guard: Callable | None = field(default=None, repr=False, compare=False)
    replay_warning: Callable[[], str] | None = field(default=None, repr=False, compare=False)
    mutation_class: str = 'configuration'
    approval_preview: Callable | None = field(default=None, repr=False, compare=False)
    # Trusted, read-only normalization of action inputs before consent. For
    # example, snapshot an operations file as inline declarative operations.
    prepare_action: Callable[[dict[str, Any]], dict[str, Any]] | None = field(default=None, repr=False, compare=False)
    # Additional permissions for a validated action branch under one public tool.
    # The callable is trusted backend policy, never supplied in tool arguments.
    action_permissions: Callable[[dict[str, Any]], tuple[str, ...]] | None = field(default=None, repr=False, compare=False)
    execution_role: str = 'operation'
    semantics: CapabilitySemantics | None = None
    output_schema: dict[str, Any] | None = None

    def __post_init__(self):
        if self.execution_role not in ('operation', 'assessment') or (self.execution_role == 'assessment' and not self.read_only):
            raise ValueError('Assessment capabilities must be read-only and declare a supported execution role')
        from .authorization import MUTATION_CLASSES
        if not isinstance(self.mutation_class, str) or self.mutation_class not in MUTATION_CLASSES:
            raise ValueError('Invalid capability mutation class')
        if self.action_permissions is not None and not callable(self.action_permissions):
            raise ValueError('Action permissions must be a trusted callable')
        if self.semantics is not None and not isinstance(self.semantics, CapabilitySemantics):
            raise ValueError('Capability semantics must be a trusted typed descriptor')

    def describe(self) -> dict[str, Any]:
        result = {
            'name': self.name, 'description': self.description,
            'input_schema': self.input_schema or {'type': 'object'},
            'permission': self.permission, 'read_only': self.read_only,
            'cache_ttl': self.cache_ttl, 'cache_tags': list(self.cache_tags),
            'invalidates': list(self.invalidates),
            'mutation_class': self.mutation_class if not self.read_only else None,
            'execution_role': self.execution_role,
        }
        if self.semantics is not None:
            result['semantics'] = self.semantics.describe()
        if self.output_schema is not None:
            result['output_schema'] = self.output_schema
        return result
