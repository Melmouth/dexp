"""Compose closed, attested artifact producers into one metadata source.

The bundle is data, never an import recipe. Only explicitly registered artifact
factories are eligible. All bytes are embedded, so the existing delivery capture
attests the entire composition without reading neighbouring files.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
from urllib.parse import quote

from harness.graph import Node, Edge, build_observation
from harness.graph.models import timestamp
from .base import validate_name
from .contracts import MaterializationContract, MetadataContract, artifact_paths, metadata_contract
from .dbt import _pairs, _constant

MAX_BUNDLE_BYTES = 32 * 1024 * 1024
MAX_COMPONENTS = 16
# Trusted backend revision, never accepted from bundle/settings data. Bump when
# a later parser upgrade changes the interpretation of an unchanged artifact.
MATERIALIZATION_REVISION = 3


def validate_settings(name, settings):
    validate_name(name)
    if set(settings) - {"driver", "location"}:
        raise ValueError("Unknown composite connector setting")
    location = settings.get("location")
    if not isinstance(location, str) or not location.strip() or "\x00" in location or "://" in location:
        raise ValueError("Composite location must be a nonempty local file path")


def factory(name, settings, workspace, *, registry=None):
    location = Path(settings["location"])
    return CompositeConnector(name, location if location.is_absolute() else workspace / location, registry=registry)


def write_bundle(destination, components, *, observed_at=None):
    """Operator-only export of already produced artifact bytes; no collection.

    Components: {id, settings, artifacts:{location:Path, run_results:Path?}}.
    The original artifact timestamps/provenance remain intact in the graph.
    """
    records = []
    for component in components:
        if set(component) != {"id", "settings", "artifacts"}:
            raise ValueError("Bundle component needs id, settings and artifacts")
        files = {}
        for field, path in component["artifacts"].items():
            with Path(path).open("rb") as stream:
                payload = stream.read(MAX_BUNDLE_BYTES + 1)
            if len(payload) > MAX_BUNDLE_BYTES:
                raise ValueError("Component artifact exceeds the bundle bound")
            files[field] = {"text": payload.decode("utf-8"), "sha256": hashlib.sha256(payload).hexdigest()}
        records.append({"id": component["id"], "settings": deepcopy(component["settings"]), "artifacts": files})
    bundle = {"format": "harness-metadata-bundle-1", "observed_at": timestamp(
        observed_at or datetime.now(timezone.utc).isoformat()), "components": records}
    payload = json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(payload) > MAX_BUNDLE_BYTES:
        raise ValueError("Metadata bundle exceeds the delivery bound")
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".metadata-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return hashlib.sha256(payload).hexdigest()


class CompositeConnector:
    capabilities = frozenset({"discover"})
    metadata_contract = MetadataContract("artifact")
    discovery_scope = "Closed composition of registered artifact producers; no live measurements or code execution."

    def __init__(self, name, path, *, registry=None):
        validate_settings(name, {"location": str(path)})
        self.name, self.path, self.registry = name, Path(path), registry
        self._identity_path = str(self.path.absolute())
        self.materialization_contract = None

    @property
    def artifact_paths(self):
        return {"location": self.path}

    def with_artifacts(self, paths):
        if set(paths) != {"location"}:
            raise ValueError("Composite capture requires exactly one closed bundle")
        captured = type(self)(self.name, paths["location"], registry=self.registry)
        captured._identity_path = self._identity_path
        return captured

    @property
    def identity_contract(self):
        # Capture relocation must not change identity; content is snapshot identity.
        return {"adapter": "composite", "format": 1, "artifact_path": self._identity_path,
                "interpretation_revision": MATERIALIZATION_REVISION}

    def discover(self):
        from . import default_registry
        registry = self.registry or default_registry()
        with self.path.open("rb") as stream:
            raw = stream.read(MAX_BUNDLE_BYTES + 1)
        if len(raw) > MAX_BUNDLE_BYTES:
            raise ValueError("Metadata bundle exceeds the delivery bound")
        bundle = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
        if (not isinstance(bundle, dict) or set(bundle) != {"format", "observed_at", "components"}
                or bundle["format"] != "harness-metadata-bundle-1"):
            raise ValueError("Unsupported closed metadata bundle")
        observed_at = timestamp(bundle["observed_at"])
        components = bundle["components"]
        if not isinstance(components, list) or not 1 <= len(components) <= MAX_COMPONENTS:
            raise ValueError("Metadata bundle requires 1 to 16 components")
        nodes, edges, ids = {}, {}, set()
        complete = True
        with tempfile.TemporaryDirectory(prefix="harness-metadata-") as directory:
            root = Path(directory)
            for component in components:
                if not isinstance(component, dict) or set(component) != {"id", "settings", "artifacts"}:
                    raise ValueError("Invalid metadata component")
                member = component["id"]
                validate_name(member)
                if member in ids:
                    raise ValueError("Duplicate metadata component identity")
                ids.add(member)
                settings, files = deepcopy(component["settings"]), component["artifacts"]
                if (not isinstance(settings, dict) or settings.get("driver") == "composite"
                        or not isinstance(files, dict) or not files or set(files) - {"location", "run_results"}
                        or "location" not in files or {"location", "run_results"} & set(settings)):
                    raise ValueError("Component paths must come only from embedded artifact bytes")
                folder = root / member
                folder.mkdir()
                for field, entry in files.items():
                    if not isinstance(entry, dict) or set(entry) != {"text", "sha256"} or not isinstance(entry["text"], str):
                        raise ValueError("Invalid embedded artifact")
                    payload = entry["text"].encode("utf-8")
                    if hashlib.sha256(payload).hexdigest() != entry["sha256"]:
                        raise ValueError("Embedded artifact checksum mismatch")
                    path = folder / (field + ".artifact")
                    path.write_bytes(payload)
                    settings[field] = str(path)
                connector = registry.create_artifact_component(self.name, settings, folder)
                if metadata_contract(connector).origin != "artifact" or connector.capabilities != frozenset({"discover"}):
                    raise ValueError("Composite components must be metadata-only artifact connectors")
                declared = artifact_paths(connector)
                if set(declared) != set(files) or any(declared[key] != Path(settings[key]) for key in files):
                    raise ValueError("Component attempted to read outside its closed artifact set")
                snapshot = connector.discover()
                complete = complete and snapshot.complete
                # Preserve shared physical identities; scope producer-local operations
                # even when two native projects have the same name or unique IDs.
                replacements = {node.id: f"etl://{self.name}/components/{quote(member, safe='')}/{quote(node.id, safe='')}"
                                for node in snapshot.nodes if node.kind not in {"dataset", "column"}}
                def rewrite(value, field=None):
                    if isinstance(value, str):
                        # Reference fields are structural. Source code, names,
                        # hashes and provenance remain byte-for-byte observations
                        # even when a literal happens to equal an entity URI.
                        return replacements.get(value, value) if field in {
                            'id', 'source', 'target', 'observed_in', 'operation_id',
                            'writer_operation_id', 'pipeline_id', 'parent_flow_id', 'via_operations'} else value
                    if isinstance(value, list):
                        return [rewrite(child, field) for child in value]
                    if isinstance(value, dict):
                        return {key: rewrite(child, key) for key, child in value.items()}
                    return value
                for node in snapshot.nodes:
                    record = rewrite(node.to_dict())
                    incoming = Node.from_dict(record)
                    existing = nodes.get(incoming.id)
                    if existing and existing.to_dict() != incoming.to_dict():
                        same_identity=(existing.kind,existing.name,existing.namespace)==(
                            incoming.kind,incoming.name,incoming.namespace)
                        same_column_dataset=(incoming.kind=='column' and isinstance(incoming.properties.get('dataset'),str)
                            and bool(incoming.properties['dataset'])
                            and existing.properties.get('dataset')==incoming.properties['dataset'])
                        if not same_identity or not (incoming.kind=='dataset' or same_column_dataset):
                            raise ValueError("Metadata components have conflicting entity identities")
                        # Retain every producer declaration, never choose conflicting schemas.
                        old = existing.to_dict()
                        previous_props, incoming_props = old['properties'], record['properties']
                        conflicts = set(previous_props.get('declaration_conflicts', []))
                        conflicts.update(key for key in previous_props.keys() & incoming_props.keys()
                                         if key not in {'component_observations','declaration_conflicts','external_reference'}
                                         and previous_props[key] != incoming_props[key])
                        props = {key: value for key, value in (previous_props | incoming_props).items()
                                 if key not in conflicts and key not in {'component_observations','declaration_conflicts'}}
                        if not (previous_props.get('external_reference') and incoming_props.get('external_reference')):
                            props.pop('external_reference', None)
                        if conflicts:
                            props['declaration_conflicts'] = sorted(conflicts)
                        observations = old["properties"].get("component_observations", [
                            {"properties": {k: v for k, v in old["properties"].items() if k != "component_observations"},
                             "provenance": old["provenance"]}])
                        props["component_observations"] = observations + [{"properties": record["properties"],
                                                                          "provenance": record["provenance"]}]
                        old["properties"] = props
                        incoming = Node.from_dict(old)
                    nodes[incoming.id] = incoming
                for edge in snapshot.edges:
                    record = rewrite(edge.to_dict())
                    record["id"] = f"etl://{self.name}/components/{quote(member, safe='')}/edges/{quote(edge.id, safe='')}"
                    edges[record["id"]] = Edge.from_dict(record)
        # Artifact bytes alone are insufficient: a connector upgrade can
        # interpret the same closed definition more precisely. Immutable old
        # snapshots remain addressable, while a changed graph gets a new ID.
        interpreted=json.dumps({'complete':complete,
            'nodes':[nodes[key].to_dict() for key in sorted(nodes)],
            'edges':[edges[key].to_dict() for key in sorted(edges)]},
            ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        # Even a release whose interpretation leaves this particular graph
        # unchanged needs a fresh, authority-bound revision receipt.
        identity=hashlib.sha256(hashlib.sha256(raw).digest()+hashlib.sha256(interpreted).digest()
            +str(MATERIALIZATION_REVISION).encode()).hexdigest()
        snapshot_id='composite-'+identity
        self.materialization_contract=MaterializationContract(self.name,hashlib.sha256(raw).hexdigest(),
            MATERIALIZATION_REVISION,snapshot_id,'composite-'+hashlib.sha256(raw).hexdigest())
        return build_observation(self.name, snapshot_id, observed_at,
                                 tuple(nodes.values()), tuple(edges.values()), complete=complete)
