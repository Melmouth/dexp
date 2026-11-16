"""Translate local dbt artifacts into the common graph, without executing dbt."""

from __future__ import annotations

from collections import deque
import hashlib
import json
import math
from pathlib import Path
from urllib.parse import quote

from harness.data.sources import resource_id
from harness.graph import Edge, Node, Provenance
from harness.graph.models import timestamp

from .base import CONNECTOR_API_VERSION, validate_name
from .relation_observations import DIALECTS, dialect_name


MANIFEST_VERSIONS = frozenset(range(8, 13))
RUN_RESULTS_VERSIONS = frozenset({5, 6})
MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
_OPERATIONS = frozenset({"model", "seed", "snapshot", "test", "analysis", "operation", "sql_operation"})
_PHYSICAL = frozenset({"model", "seed", "snapshot"})
MATERIALIZATION_REVISION = 3


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"dbt {field} must be a nonempty string without NUL")
    return value


def _object(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"dbt {field} must be an object")
    return value


def _declared_metadata(node, tests, *, provenance_ref, observed_at):
    """Retain documentation without promoting project declarations to live types."""
    from harness.graph.signals import validate_public_text

    result = {"authority": "declared", "physical_schema_verified": False}
    description = node.get("description")
    if description:
        result["description"] = validate_public_text(description, "dbt description", maximum=32768)
    columns = node.get("columns", {})
    if not isinstance(columns, dict) or len(columns) > 10000:
        raise ValueError("dbt declared columns must be a bounded mapping")
    declarations = []
    for key, column in columns.items():
        column = _object(column, "declared column")
        name = column.get("name", key)
        value = {"name": validate_public_text(name, "dbt declared column name", maximum=4096)}
        for original, public in (("data_type", "type"), ("description", "description")):
            if column.get(original):
                value[public] = validate_public_text(
                    column[original], "dbt declared column " + original, maximum=32768
                )
        declarations.append(value)
    if declarations:
        if len({column["name"] for column in declarations}) != len(declarations):
            raise ValueError("dbt declared column names must be unique")
        result["columns"] = declarations
    from .dbt_keys import declared_key_hypotheses

    result.update(declared_key_hypotheses(node, tests, provenance_ref=provenance_ref, observed_at=observed_at))
    return result if len(result) > 2 else {}


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("dbt artifact contains duplicate JSON keys")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("dbt artifact contains a non-finite number")


def _read(path):
    if not path.is_file():
        raise ValueError("dbt artifact must be an existing regular file")
    with path.open("rb") as stream:
        payload = stream.read(MAX_ARTIFACT_BYTES + 1)
    if len(payload) > MAX_ARTIFACT_BYTES:
        raise ValueError("dbt artifact exceeds the size limit")
    try:
        return _object(
            json.loads(payload.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant),
            "artifact",
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("dbt artifact must contain valid UTF-8 JSON") from exc


def _metadata(artifact, kind, versions):
    metadata = _object(artifact.get("metadata"), "metadata")
    version = metadata.get("dbt_schema_version")
    supported = {f"https://schemas.getdbt.com/dbt/{kind}/v{v}.json": v for v in versions}
    if not isinstance(version, str) or version not in supported:
        raise ValueError(f"Unsupported dbt {kind} schema version")
    return metadata, supported[version], timestamp(metadata.get("generated_at"))


def validate_settings(name, settings):
    validate_name(name)
    if set(settings) - {
        "driver",
        "location",
        "run_results",
        "mappings",
        "include_sql",
        "extract_relations",
        "sql_dialect",
    }:
        raise ValueError("Unknown dbt connector setting")
    for field in ("location", "run_results"):
        if field == "run_results" and field not in settings:
            continue
        path = _text(settings.get(field), field)
        if "://" in path:
            raise ValueError("dbt artifacts must use local paths, not URLs")
    if type(settings.get("include_sql", False)) is not bool:
        raise ValueError("dbt include_sql must be boolean")
    if type(settings.get("extract_relations", False)) is not bool:
        raise ValueError("dbt extract_relations must be boolean")
    if settings.get("extract_relations", False) and not settings.get("include_sql", False):
        raise ValueError("dbt extract_relations requires include_sql because predicates can contain literals")
    if "sql_dialect" in settings and dialect_name(settings["sql_dialect"]) not in DIALECTS:
        raise ValueError("Unsupported dbt sql_dialect")
    mappings = settings.get("mappings")
    if not isinstance(mappings, list) or not mappings:
        raise ValueError("dbt mappings must be a nonempty array")
    origins, destinations = set(), set()
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {"database", "schema", "source"}:
            raise ValueError("Each dbt mapping requires database, schema and source")
        database = _text(mapping["database"], "mapping database")
        schema = _text(mapping["schema"], "mapping schema")
        validate_name(mapping["source"])
        origin, destination = (database, schema), (mapping["source"], schema)
        if origin in origins or destination in destinations:
            raise ValueError("Ambiguous dbt source mapping")
        origins.add(origin)
        destinations.add(destination)


def factory(name, settings, workspace):
    def path(value):
        value = Path(value)
        return value if value.is_absolute() else workspace / value

    return DbtConnector(
        name,
        path(settings["location"]),
        mappings=settings["mappings"],
        run_results=path(settings["run_results"]) if "run_results" in settings else None,
        include_sql=settings.get("include_sql", False),
        extract_relations=settings.get("extract_relations", False),
        sql_dialect=settings.get("sql_dialect"),
    )


class DbtConnector:
    """Metadata producer for manifest v8–v12 and optional run-results v5–v6.

    Column declarations are not physical observations. SQL text is opt-in because
    compiled expressions can contain literals supplied by the dbt project.
    """

    api_version = CONNECTOR_API_VERSION
    capabilities = frozenset({"discover"})
    discovery_scope = (
        "dbt declared datasets, operation dependencies and explicit canonical relations; "
        "optional conservative SQL ON-predicate extraction with unsupported observations. "
        "No physical columns, inferred business conditions, column lineage or live SQL measurements. "
        "Macros, exposures, metrics and semantic models are outside this adapter scope."
    )

    def __init__(
        self,
        name,
        path,
        *,
        mappings,
        run_results=None,
        include_sql=False,
        extract_relations=False,
        sql_dialect=None,
    ):
        settings = {
            "location": str(path),
            "mappings": mappings,
            "include_sql": include_sql,
            "extract_relations": extract_relations,
        }
        if sql_dialect is not None:
            settings["sql_dialect"] = sql_dialect
        if run_results is not None:
            settings["run_results"] = str(run_results)
        validate_settings(name, settings)
        self.name, self.path = name, Path(path)
        self.run_results = Path(run_results) if run_results is not None else None
        self.include_sql = include_sql
        self.extract_relations = extract_relations
        self.sql_dialect = sql_dialect
        self.mappings = {(m["database"], m["schema"]): m["source"] for m in mappings}
        self.materialization_contract = None
        self._identity_paths = {"location": str(self.path.absolute()),
            **({"run_results": str(self.run_results.absolute())} if self.run_results else {})}

    def discover(self):
        manifest = _read(self.path)
        metadata, version, observed_at = _metadata(manifest, "manifest", MANIFEST_VERSIONS)
        project = _text(metadata.get("project_name") or metadata.get("project_id"), "project identity")
        raw_nodes = _object(manifest.get("nodes"), "nodes")
        raw_sources = _object(manifest.get("sources"), "sources")
        disabled = _object(manifest.get("disabled", {}), "disabled")
        active = {}
        dependencies = {}
        for collection, source in ((raw_nodes, False), (raw_sources, True)):
            for unique_id, value in collection.items():
                _text(unique_id, "unique_id")
                node = _object(value, "node")
                if node.get("unique_id") != unique_id:
                    raise ValueError("dbt unique_id differs from its artifact key")
                config = _object(node.get("config", {}), "node config")
                if type(config.get("enabled", True)) is not bool:
                    raise ValueError("dbt enabled must be boolean")
                if not config.get("enabled", True):
                    continue
                kind = node.get("resource_type")
                if (
                    not isinstance(kind, str)
                    or (source and kind != "source")
                    or (not source and kind not in _OPERATIONS)
                ):
                    raise ValueError("Unsupported dbt node resource_type")
                if unique_id in active:
                    raise ValueError("Duplicate dbt unique_id across collections")
                active[unique_id] = node
                refs = _object(node.get("depends_on", {}), "depends_on").get("nodes", [])
                if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
                    raise ValueError("dbt node dependencies must be an array of unique IDs")
                if len(set(refs)) != len(refs):
                    raise ValueError("Duplicate dbt node dependency")
                dependencies[unique_id] = refs
        for refs in dependencies.values():
            for ref in refs:
                if ref not in active:
                    reason = (
                        "disabled" if ref in disabled or ref in raw_nodes or ref in raw_sources else "missing"
                    )
                    raise ValueError(f"dbt dependency references a {reason} node: {ref}")
        self._acyclic(dependencies)

        artifacts = {
            "manifest": manifest,
            "mappings": sorted(
                (database, schema, source) for (database, schema), source in self.mappings.items()
            ),
            "include_sql": self.include_sql,
        }
        # Keep the pre-relations observer identity byte-for-byte when extraction
        # is disabled. Changing even a default-only digest would invalidate an
        # existing snapshot with the same dbt artifact timestamp on upgrade.
        if self.extract_relations:
            artifacts.update(extract_relations=True, sql_dialect=self.sql_dialect)
        runs = {}
        if self.run_results is not None:
            results = _read(self.run_results)
            result_metadata, _, result_time = _metadata(results, "run-results", RUN_RESULTS_VERSIONS)
            manifest_invocation = metadata.get("invocation_id")
            if (
                manifest_invocation is not None
                and result_metadata.get("invocation_id") is not None
                and manifest_invocation != result_metadata["invocation_id"]
            ):
                raise ValueError("dbt manifest and run_results belong to different invocations")
            observed_at = max(observed_at, result_time)
            records = results.get("results")
            if not isinstance(records, list):
                raise ValueError("dbt run_results results must be an array")
            for record in records:
                record = _object(record, "run result")
                unique_id = record.get("unique_id")
                if not isinstance(unique_id, str) or unique_id not in active or unique_id in runs:
                    raise ValueError("dbt run result has an unknown or duplicate unique_id")
                status = _text(record.get("status"), "run status")
                if status not in {
                    "success",
                    "error",
                    "skipped",
                    "fail",
                    "pass",
                    "warn",
                    "runtime error",
                    "partial success",
                    "no-op",
                }:
                    raise ValueError("Unsupported dbt run result status")
                duration = record.get("execution_time")
                if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
                    raise ValueError("dbt execution_time must be finite and nonnegative")
                runs[unique_id] = {"status": status, "execution_time": duration}
            artifacts["run_results"] = results
        try:
            digest = hashlib.sha256(
                json.dumps(
                    artifacts, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ).encode()
            ).hexdigest()
        except (ValueError, RecursionError) as exc:
            raise ValueError("dbt artifacts must contain finite, bounded JSON") from exc
        provenance = Provenance("dbt:sha256:" + digest, method="declared")
        pipeline = f"etl://{self.name}/pipelines/{quote(project, safe='')}"
        nodes = {
            pipeline: Node(
                pipeline,
                "pipeline",
                project,
                properties={"adapter": "dbt", "manifest_version": version},
                provenance=provenance,
            )
        }
        edges = {}
        datasets, operations = {}, {}

        def edge(source, target, kind, identity="", **properties):
            key = (
                "urn:harness:edge:"
                + hashlib.sha256(
                    "\x00".join((self.name, kind, source, target, identity)).encode()
                ).hexdigest()
            )
            edges[key] = Edge(key, source, target, kind, properties, provenance)

        outputs = set()
        from .dbt_keys import tests_by_model

        declared_tests = tests_by_model(active)
        for unique_id, node in sorted(active.items()):
            kind = node["resource_type"]
            name = _text(node.get("name"), "node name")
            config = node.get("config", {})
            materialized = config.get("materialized")
            physical = kind == "source" or (kind in _PHYSICAL and materialized != "ephemeral")
            if physical:
                database, schema = (
                    _text(node.get("database"), "database"),
                    _text(node.get("schema"), "schema"),
                )
                source = self.mappings.get((database, schema))
                if source is None:
                    raise ValueError(f"Missing dbt source mapping for database/schema: {database}/{schema}")
                alias = _text(
                    node.get("identifier") if kind == "source" else node.get("alias"), "relation identifier"
                )
                dataset = resource_id(source, schema, alias)
                if kind != "source" and dataset in outputs:
                    raise ValueError("Multiple dbt operations declare the same physical output")
                if kind != "source":
                    outputs.add(dataset)
                datasets[unique_id] = dataset
                dataset_properties = {"database": database}
                declared = _declared_metadata(node, declared_tests.get(unique_id, ()),
                    provenance_ref=provenance.ref, observed_at=observed_at)
                if declared:
                    dataset_properties["declared_schema"] = declared
                    if declared.get("description"):
                        dataset_properties["description"] = declared["description"]
                        dataset_properties["description_authority"] = "declared"
                nodes.setdefault(
                    dataset,
                    Node(
                        dataset,
                        "dataset",
                        alias,
                        schema,
                        properties=dataset_properties,
                        provenance=provenance,
                    ),
                )
            if kind == "source":
                continue
            operation = f"etl://{self.name}/operations/{quote(unique_id, safe='')}"
            operations[unique_id] = operation
            properties = {"adapter": "dbt", "unique_id": unique_id, "resource_type": kind}
            if materialized is not None:
                properties["materialized"] = _text(materialized, "materialized")
            expression = node.get("compiled_code", node.get("compiled_sql"))
            if expression is not None:
                if not isinstance(expression, str):
                    raise ValueError("dbt compiled SQL must be a string")
                properties["expression_sha256"] = hashlib.sha256(expression.encode()).hexdigest()
                properties["language"] = node.get("language", "sql")
                if not isinstance(properties["language"], str) or properties["language"] not in {
                    "sql",
                    "python",
                }:
                    raise ValueError("Unsupported dbt transformation language")
                if self.include_sql:
                    properties["expression"] = expression
            if unique_id in runs:
                properties["run_result"] = runs[unique_id]
            nodes[operation] = Node(
                operation, "operation", name, properties=properties, provenance=provenance
            )
            edge(pipeline, operation, "contains")
            if physical:
                edge(operation, datasets[unique_id], "writes")
        for unique_id, refs in sorted(dependencies.items()):
            if unique_id not in operations and refs:
                raise ValueError("dbt source cannot declare operation dependencies")
            for ref in refs:
                if ref in datasets:
                    edge(datasets[ref], operations[unique_id], "reads")
                else:
                    edge(operations[ref], operations[unique_id], "lineage")
        self._relations(active, dependencies, datasets, operations, nodes, metadata, provenance, edge)
        from harness.graph import build_observation

        snapshot_id = "dbt-v" + str(MATERIALIZATION_REVISION) + "-" + digest
        from .contracts import MaterializationContract

        self.materialization_contract = MaterializationContract(
            self.name, digest, MATERIALIZATION_REVISION, snapshot_id, "dbt-" + digest)
        return build_observation(
            self.name, snapshot_id, observed_at, tuple(nodes.values()), tuple(edges.values()), complete=True
        )

    @property
    def metadata_contract(self):
        from .contracts import MetadataContract

        return MetadataContract("artifact", self.sql_dialect)

    @property
    def artifact_paths(self):
        return {"location": self.path, **({"run_results": self.run_results} if self.run_results else {})}

    @property
    def identity_contract(self):
        return {"adapter": "dbt", "artifact_paths": self._identity_paths,
                "interpretation_revision": MATERIALIZATION_REVISION,
                "mappings": sorted((database, schema, source) for (database, schema), source in self.mappings.items()),
                "include_sql": self.include_sql, "extract_relations": self.extract_relations,
                "sql_dialect": self.sql_dialect}

    def with_artifacts(self, paths):
        if set(paths) != set(self.artifact_paths):
            raise ValueError("dbt capture must preserve its exact artifact set")
        captured = type(self)(
            self.name,
            paths["location"],
            run_results=paths.get("run_results"),
            mappings=[
                {"database": database, "schema": schema, "source": source}
                for (database, schema), source in self.mappings.items()
            ],
            include_sql=self.include_sql,
            extract_relations=self.extract_relations,
            sql_dialect=self.sql_dialect,
        )
        captured._identity_paths = dict(self._identity_paths)
        return captured

    def _relations(self, active, dependencies, datasets, operations, nodes, metadata, provenance, edge):
        from harness.relations import validate_definition

        dataset_ids = set(datasets.values())
        for unique_id, node in sorted(active.items()):
            meta = _object(node.get("meta", node.get("config", {}).get("meta", {})), "node meta")
            harness_meta = _object(meta.get("harness", {}), "harness metadata")
            declarations = harness_meta.get("relations", [])
            if not isinstance(declarations, list) or len(declarations) > 128:
                raise ValueError("dbt meta.harness.relations must be an array of at most 128 definitions")
            names = set()
            for declaration in declarations:
                definition = validate_definition(declaration)
                if definition["provenance"]["method"] != "declared":
                    raise ValueError("dbt explicit relation provenance must use method declared")
                if definition["name"] in names:
                    raise ValueError("Duplicate explicit relation name in dbt node metadata")
                names.add(definition["name"])
                if definition["source"] not in dataset_ids or definition["target"] not in dataset_ids:
                    raise ValueError("dbt explicit relation endpoints must be declared physical datasets")
                edge(
                    definition["source"],
                    definition["target"],
                    "join",
                    f"{unique_id}:declared:{definition['name']}",
                    relation_definition=definition,
                    type="declared_relation",
                    declared_by=unique_id,
                )
            if not self.extract_relations or unique_id not in operations:
                continue
            operation_id = operations[unique_id]
            operation = nodes[operation_id]
            properties = operation.to_dict()["properties"]
            expression = properties.get("expression")
            if expression is None:
                properties["relation_observation"] = {
                    "status": "unavailable",
                    "reasons": ["No compiled SQL was provided"],
                    "provenance": provenance.to_dict(),
                }
            elif properties.get("language") != "sql":
                properties["relation_observation"] = {
                    "status": "unsupported",
                    "reasons": ["Only compiled SQL relations can be extracted"],
                    "expression_sha256": properties["expression_sha256"],
                    "provenance": provenance.to_dict(),
                }
            else:
                # Resolve only physically declared dependencies of this model.
                # Ephemeral models may add dependencies, but their compiled CTE
                # remains unsupported until its scope can be conserved exactly.
                refs, pending = set(), list(dependencies[unique_id])
                while pending:
                    ref = pending.pop()
                    if ref in refs:
                        continue
                    refs.add(ref)
                    if ref not in datasets:
                        pending.extend(dependencies[ref])
                tables = {}
                for ref in refs & set(datasets):
                    record = active[ref]
                    name = (
                        record.get("identifier")
                        if record["resource_type"] == "source"
                        else record.get("alias")
                    )
                    tables[(record["database"], record["schema"], name)] = datasets[ref]
                from harness.relations.observations import observe_joins

                reviewed, limits = observe_joins(
                    expression,
                    tables=tables,
                    columns={},
                    dialect=self.sql_dialect or metadata.get("adapter_type"),
                    operation=unique_id,
                    provenance_ref=provenance.ref + "#" + unique_id,
                )
                supported = [record for record in reviewed if record.get("status") == "observed"]
                blocked = [record for record in reviewed if record.get("status") != "observed"]
                observation = {
                    "status": "supported"
                    if supported
                    else "unsupported"
                    if blocked or limits
                    else "no_joins",
                    "expression_sha256": properties["expression_sha256"],
                    "scope": "join_on_and_observed_population",
                    "relation_count": len(supported),
                    "complete": not blocked and not limits,
                    "reasons": list(
                        dict.fromkeys(
                            [
                                *limits,
                                *(reason for record in blocked for reason in record.get("limitations", [])),
                            ]
                        )
                    ),
                    "provenance": provenance.to_dict(),
                }
                properties["relation_observation"] = observation
                contexts = {
                    record["population_scope_ref"]: record["population_context"]
                    for record in reviewed
                    if record.get("population_scope_ref") and record.get("population_context")
                }
                if contexts:
                    properties["relation_population_contexts"] = contexts
                for observed in supported:
                    index = observed["position"]
                    definition = observed["definition"]
                    edge(
                        definition["source"],
                        definition["target"],
                        "join",
                        f"{unique_id}:observed:{index}",
                        relation_definition=definition,
                        type="sql_join",
                        observed_in=operation_id,
                        join_type=observed["join_type"],
                        expression_sha256=observation["expression_sha256"],
                        scope=observed["semantic_scope"],
                        source_alias=observed["source_alias"],
                        target_alias=observed["target_alias"],
                        population_scope_ref=observed["population_scope_ref"],
                        population_scope_unresolved=observed.get("population_status") == "unresolved",
                    )
            nodes[operation_id] = Node(
                operation.id,
                operation.kind,
                operation.name,
                operation.namespace,
                properties,
                operation.provenance,
            )

    @staticmethod
    def _acyclic(dependencies):
        remaining = {key: len(refs) for key, refs in dependencies.items()}
        children = {key: [] for key in dependencies}
        for key, refs in dependencies.items():
            for ref in refs:
                children[ref].append(key)
        queue = deque(key for key, count in remaining.items() if not count)
        visited = 0
        while queue:
            visited += 1
            for child in children[queue.popleft()]:
                remaining[child] -= 1
                if remaining[child] == 0:
                    queue.append(child)
        if visited != len(dependencies):
            raise ValueError("dbt operation dependencies contain a cycle")
