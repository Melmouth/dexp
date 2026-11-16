"""Versioned, provider-neutral observations for an ETL and data graph.

This is the harness interchange format, not a claim to implement an external
graph standard. Objects are immutable; ``to_dict`` returns independent JSON data.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from types import MappingProxyType
from urllib.parse import quote, unquote, urlsplit


SCHEMA_VERSION = 1
NODE_KINDS = frozenset({'dataset', 'column', 'operation', 'pipeline'})
EDGE_KINDS = frozenset({'lineage', 'reads', 'writes', 'join', 'contains', 'control'})
LINEAGE_KINDS = frozenset({'lineage', 'reads', 'writes'})
MAX_NODES = 10000
MAX_EDGES = 50000
MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024


def _text(value, field_name: str, *, empty=False, maximum=4096) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError(f'{field_name} must be a nonempty string')
    if len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ValueError(f'{field_name} contains invalid characters or is too long')
    return value


def _uri(value, field_name: str) -> str:
    value = _text(value, field_name)
    if (re.search(r"[^A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]", value)
            or re.search(r'%(?![0-9A-Fa-f]{2})', value)):
        raise ValueError(f'{field_name} must be a valid encoded URI')
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not (parsed.netloc or parsed.path) or parsed.username or parsed.password:
            raise ValueError()
        if parsed.netloc:
            # Accessing port also rejects invalid authority syntax.
            parsed.port
    except ValueError as exc:
        raise ValueError(f'{field_name} must be a URI without credentials') from exc
    return value


def _freeze(value, path='properties', depth=0):
    if depth > 32:
        raise ValueError(f'{path} exceeds the supported JSON nesting depth')
    if isinstance(value, str) and len(value) > 1_000_000:
        raise ValueError(f'{path} contains an oversized string')
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f'{path} must contain finite JSON numbers')
        return value
    if isinstance(value, Mapping):
        if len(value) > 10000:
            raise ValueError(f'{path} contains an oversized object')
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f'{path} must have string keys')
        return MappingProxyType({key: _freeze(item, path, depth + 1) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        if len(value) > 10000:
            raise ValueError(f'{path} contains an oversized array')
        return tuple(_freeze(item, path, depth + 1) for item in value)
    raise ValueError(f'{path} must contain JSON values only')


def _thaw(value):
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _properties(value):
    if not isinstance(value, Mapping):
        raise ValueError('properties must be a JSON object')
    # Semantic extensions are versioned independently from the structural graph.
    # Unknown producer properties remain data; declared common signals must obey
    # their complete contract instead of being silently partially interpreted.
    from .signals import SIGNAL_KEY, validate_expressions, validate_signal
    if SIGNAL_KEY in value:
        validate_signal(value[SIGNAL_KEY])
    if SIGNAL_KEY in value and 'expressions' in value:
        validate_expressions(value['expressions'])
    return _freeze(value)


def _object(value, fields, required, name):
    if not isinstance(value, Mapping):
        raise ValueError(f'{name} must be an object')
    if set(value) - fields:
        raise ValueError(f'{name} contains unknown fields')
    if required - set(value):
        raise ValueError(f'{name} is missing required fields')
    return dict(value)


def timestamp(value: str) -> str:
    _text(value, 'observed_at', maximum=64)
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')
    except (ValueError, OverflowError) as exc:
        raise ValueError('observed_at must be an ISO timestamp with a timezone') from exc


@dataclass(frozen=True)
class Provenance:
    ref: str
    method: str = 'observed'
    confidence: float | None = None

    def __post_init__(self):
        _text(self.ref, 'provenance.ref')
        if self.method not in ('observed', 'declared', 'inferred'):
            raise ValueError('provenance.method must be observed, declared or inferred')
        if self.confidence is not None and (type(self.confidence) not in (int, float)
                or not math.isfinite(self.confidence) or not 0 <= self.confidence <= 1):
            raise ValueError('provenance.confidence must be null or a number between 0 and 1')

    def to_dict(self):
        return {'ref': self.ref, 'method': self.method, 'confidence': self.confidence}

    @classmethod
    def from_dict(cls, value):
        return cls(**_object(value, {'ref', 'method', 'confidence'}, {'ref'}, 'provenance'))


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    name: str
    namespace: str = ''
    properties: Mapping = field(default_factory=dict)
    provenance: Provenance | None = None

    def __post_init__(self):
        _uri(self.id, 'node.id')
        if not isinstance(self.kind, str) or self.kind not in NODE_KINDS:
            raise ValueError('Unsupported node kind')
        _text(self.name, 'node.name')
        _text(self.namespace, 'node.namespace', empty=True)
        if not isinstance(self.provenance, Provenance):
            raise ValueError('node.provenance is required')
        object.__setattr__(self, 'properties', _properties(self.properties))
        if urlsplit(self.id).scheme == 'data' and self.kind != 'dataset':
            raise ValueError('The data URI scheme identifies dataset nodes only')
        if self.kind == 'dataset':
            parsed = urlsplit(self.id)
            parts = parsed.path.split('/')
            if (parsed.scheme != 'data' or not re.fullmatch(r'[A-Za-z0-9_-]+', parsed.netloc)
                    or len(parts) != 3 or not all(parts[1:]) or parsed.query or parsed.fragment):
                raise ValueError('Dataset IDs must use data://source/namespace/name')
            values = tuple(unquote(item) for item in parts[1:])
            if values != (self.namespace, self.name):
                raise ValueError('Dataset name and namespace must match its resource ID')
            if any(quote(item, safe='') != encoded for item, encoded in zip(values, parts[1:])):
                raise ValueError('Dataset resource IDs must use canonical percent encoding')
        if 'columns' in self.properties:
            columns = self.properties['columns']
            if self.kind != 'dataset' or not isinstance(columns, tuple):
                raise ValueError('Only dataset nodes may have a columns array')
            names = set()
            for column in columns:
                if not isinstance(column, Mapping):
                    raise ValueError('Dataset columns must be objects')
                name = _text(column.get('name'), 'column.name')
                if name in names:
                    raise ValueError('Dataset column names must be unique')
                names.add(name)
                if 'type' in column and not isinstance(column['type'], str):
                    raise ValueError('Column type must be a string')
                for boolean in ('nullable', 'primary_key'):
                    if boolean in column and column[boolean] is not None and type(column[boolean]) is not bool:
                        raise ValueError(f'Column {boolean} must be boolean or null')

    def to_dict(self):
        return {'id': self.id, 'kind': self.kind, 'name': self.name, 'namespace': self.namespace,
                'properties': _thaw(self.properties), 'provenance': self.provenance.to_dict()}

    @classmethod
    def from_dict(cls, value):
        payload = _object(value, {'id', 'kind', 'name', 'namespace', 'properties', 'provenance'},
                          {'id', 'kind', 'name', 'provenance'}, 'node')
        payload['provenance'] = Provenance.from_dict(payload['provenance'])
        return cls(**payload)


@dataclass(frozen=True)
class Edge:
    id: str
    source: str
    target: str
    kind: str
    properties: Mapping = field(default_factory=dict)
    provenance: Provenance | None = None

    def __post_init__(self):
        _uri(self.id, 'edge.id')
        _uri(self.source, 'edge.source')
        _uri(self.target, 'edge.target')
        if not isinstance(self.kind, str) or self.kind not in EDGE_KINDS:
            raise ValueError('Unsupported edge kind')
        if not isinstance(self.provenance, Provenance):
            raise ValueError('edge.provenance is required')
        if self.source == self.target and self.kind == 'contains':
            raise ValueError('Containment edges require distinct endpoints')
        object.__setattr__(self, 'properties', _properties(self.properties))

    def to_dict(self):
        return {'id': self.id, 'source': self.source, 'target': self.target, 'kind': self.kind,
                'properties': _thaw(self.properties), 'provenance': self.provenance.to_dict()}

    @classmethod
    def from_dict(cls, value):
        payload = _object(value, {'id', 'source', 'target', 'kind', 'properties', 'provenance'},
                          {'id', 'source', 'target', 'kind', 'provenance'}, 'edge')
        payload['provenance'] = Provenance.from_dict(payload['provenance'])
        return cls(**payload)


@dataclass(frozen=True)
class GraphSnapshot:
    connector: str
    snapshot_id: str
    observed_at: str
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    complete: bool = True
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self):
        if not isinstance(self.connector, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', self.connector):
            raise ValueError('connector must contain letters, digits, underscores or dashes')
        _text(self.snapshot_id, 'snapshot_id', maximum=512)
        object.__setattr__(self, 'observed_at', timestamp(self.observed_at))
        if type(self.complete) is not bool:
            raise ValueError('complete must be boolean')
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError('Unsupported graph schema_version; expected 1')
        for field_name, kind, limit in (('nodes', Node, MAX_NODES), ('edges', Edge, MAX_EDGES)):
            items = getattr(self, field_name)
            if not isinstance(items, (tuple, list)) or any(not isinstance(item, kind) for item in items):
                raise ValueError(f'{field_name} must be a sequence of {kind.__name__} objects')
            if len(items) > limit:
                raise ValueError(f'{field_name} exceeds the snapshot size limit')
            if len({item.id for item in items}) != len(items):
                raise ValueError(f'Duplicate {field_name} IDs')
            object.__setattr__(self, field_name, tuple(items))
        if len(self.canonical_json().encode()) > MAX_SNAPSHOT_BYTES:
            raise ValueError('Snapshot exceeds the 16 MiB serialized size limit')

    def validate(self):
        # Construction and from_dict always validate; nested data is immutable.
        return self

    def to_dict(self):
        return {'schema_version': self.schema_version, 'connector': self.connector,
                'snapshot_id': self.snapshot_id, 'observed_at': self.observed_at,
                'complete': self.complete, 'nodes': [node.to_dict() for node in self.nodes],
                'edges': [edge.to_dict() for edge in self.edges]}

    def canonical_json(self):
        payload = self.to_dict()
        for key in ('nodes', 'edges'):
            payload[key].sort(key=lambda item: item['id'])
        return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)

    @property
    def digest(self):
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()

    @classmethod
    def from_dict(cls, value):
        payload = _object(value, {'schema_version', 'connector', 'snapshot_id', 'observed_at',
                                 'complete', 'nodes', 'edges'},
                          {'schema_version', 'connector', 'snapshot_id', 'observed_at', 'complete', 'nodes', 'edges'},
                          'snapshot')
        for field_name, kind in (('nodes', Node), ('edges', Edge)):
            if not isinstance(payload[field_name], (list, tuple)):
                raise ValueError(f'{field_name} must be an array')
            if len(payload[field_name]) > (MAX_NODES if field_name == 'nodes' else MAX_EDGES):
                raise ValueError(f'{field_name} exceeds the snapshot size limit')
            payload[field_name] = tuple(kind.from_dict(item) for item in payload[field_name])
        return cls(**payload)
