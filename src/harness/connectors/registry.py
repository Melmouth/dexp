"""Factories and configured instances, registered explicitly by trusted code."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re

from .base import CONNECTOR_API_VERSION, Connector, validate_connector, validate_name


Factory = Callable[[str, dict, Path], Connector]
Validator = Callable[[str, dict], None]


@dataclass(frozen=True)
class Registration:
    factory: Factory
    validate_settings: Validator | None
    delivery_settings: Callable | None = None
    resolve_settings: Callable | None = None
    artifact_composition: bool = False


class ConnectorRegistry:
    """Configuration selects a known factory, never an import path.

    ``validate`` is a configuration-only operation. Factories must likewise defer
    source I/O until an explicit connector operation. ``create`` is repeatable
    and does not register instances; use ``bind`` when composing an application.
    """

    def __init__(self):
        self._factories: dict[str, Registration] = {}
        self._instances: dict[str, Connector] = {}
        self.collector_factory: Callable | None = None

    def register(
        self,
        kind: str,
        factory: Factory,
        *,
        validate_settings: Validator | None = None,
        delivery_settings: Callable | None = None,
        resolve_settings: Callable | None = None,
        artifact_composition: bool = False,
    ) -> None:
        if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", kind):
            raise ValueError("Connector kind must be a lowercase identifier")
        if kind in self._factories:
            raise ValueError(f"Connector kind already registered: {kind}")
        if (
            not callable(factory)
            or (validate_settings is not None and not callable(validate_settings))
            or (delivery_settings is not None and not callable(delivery_settings))
            or (resolve_settings is not None and not callable(resolve_settings))
            or type(artifact_composition) is not bool
        ):
            raise ValueError("Connector factory and validator must be callable")
        self._factories[kind] = Registration(factory, validate_settings, delivery_settings, resolve_settings,
                                               artifact_composition)
        # A previous worker recipe cannot silently discard a newly added kind.
        self.collector_factory = None

    def set_collector_factory(self, factory: Callable) -> None:
        """Declare trusted code that reconstructs this registry in a fresh process.

        Only a top-level function reference crosses the process boundary. Never
        pass registry/connector instances, closures or configured secret values.
        Declare this after registering every extension. Configuration files cannot
        select or import it.
        """
        from types import FunctionType
        if not isinstance(factory, FunctionType) or factory.__qualname__ != factory.__name__ or factory.__closure__:
            raise ValueError("Collector registry factory must be a top-level trusted function")
        self.collector_factory = factory

    def resolve_settings(self, name: str, settings: dict, workspace: Path) -> dict:
        """Freeze adapter-owned relative coordinates before relocating configuration.

        This pure configuration port never constructs a connector or reads its
        source. Extensions with relative paths declare their own resolver; an
        extension without one promises that its settings are location independent.
        """
        self.validate(name, settings)
        resolver = self._factories[settings["driver"]].resolve_settings
        original = deepcopy(settings)
        updated = resolver(original, Path(workspace)) if resolver is not None else original
        if not isinstance(updated, dict) or updated.get("driver") != settings["driver"]:
            raise ValueError("Connector settings resolver must preserve its registered driver")
        self.validate(name, updated)
        return deepcopy(updated)

    def configure_delivery(self, name, settings, location, run_results=None):
        self.validate(name, settings)
        adapter = self._factories[settings["driver"]].delivery_settings
        if adapter is None:
            raise ValueError("Connector factory does not declare delivery configuration")
        updated = adapter(deepcopy(settings), location, run_results)
        self.validate(name, updated)
        return updated

    def kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._factories))

    def validate(self, name: str, settings: dict) -> None:
        validate_name(name)
        if not isinstance(settings, dict):
            raise ValueError("Connector settings must be a table")
        kind = settings.get("driver")
        if not isinstance(kind, str) or kind not in self._factories:
            raise ValueError("Unknown connector driver; register its factory explicitly")
        validator = self._factories[kind].validate_settings
        if validator is not None:
            validator(name, deepcopy(settings))

    def create(self, name: str, settings: dict, workspace: Path) -> Connector:
        self.validate(name, settings)
        connector = self._factories[settings["driver"]].factory(name, deepcopy(settings), Path(workspace))
        validate_connector(connector)
        if connector.name != name:
            raise ValueError("Connector factory returned a different configured name")
        return connector

    def create_artifact_component(self, name: str, settings: dict, workspace: Path) -> Connector:
        """Admit composition before invoking any selected source factory.

        Configuration cannot opt in. Trusted registration explicitly promises a
        closed metadata-only artifact constructor; runtime contract checks remain
        a second fence against an incorrect implementation of that promise.
        """
        validate_name(name)
        if not isinstance(settings, dict):
            raise ValueError('Artifact component settings must be a mapping')
        registration = self._factories.get(settings.get('driver')) if isinstance(settings.get('driver'),str) else None
        if registration is None or not registration.artifact_composition:
            raise ValueError('Connector factory is not admitted for closed artifact composition')
        connector = self.create(name, settings, workspace)
        from .contracts import metadata_contract
        if metadata_contract(connector).origin != 'artifact' or connector.capabilities != frozenset({'discover'}):
            raise ValueError('Artifact component factory violated its metadata-only registration')
        return connector

    def bind(self, connector: Connector) -> None:
        validate_connector(connector)
        if connector.name in self._instances:
            raise ValueError(f"Connector instance already registered: {connector.name}")
        self._instances[connector.name] = connector

    def get(self, name: str) -> Connector:
        try:
            return self._instances[name]
        except KeyError:
            raise ValueError(f"Unknown connector: {name}") from None

    def describe(self) -> list[dict]:
        return [
            {
                "name": name,
                "api_version": getattr(connector, "api_version", CONNECTOR_API_VERSION),
                "capabilities": sorted(connector.capabilities),
                "discovery_scope": getattr(
                    connector, "discovery_scope", "Coverage is connector-specific and unspecified"
                ),
            }
            for name, connector in sorted(self._instances.items())
        ]

    def __iter__(self):
        return iter(self._instances.values())

    def __len__(self):
        return len(self._instances)
