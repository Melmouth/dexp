"""Read Power BI semantic definitions without credentials or a DAX engine.

TMSL Database/model.bim, closed PBIP exports and a deliberately bounded TMDL
subset are observations of definitions. Values, refresh success, cardinality
and semantic engine behaviour are never inferred from source code.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import quote

from harness.data.sources import resource_id
from harness.graph import Node, Edge, Provenance, build_observation
from harness.graph.models import timestamp
from harness.graph.signals import SIGNAL_KEY, validate_public_text
from .base import validate_name
from .contracts import MetadataContract
from .dax import observe_references
from .dbt import _pairs, _constant

MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
MAX_OBJECTS = 2000


def _text(value, field, maximum=4096):
    return validate_public_text(value, "Power BI " + field, maximum=maximum)


def _expression(value):
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        value = "\n".join(value)
    return _text(value, "expression", 262144)


def validate_settings(name, settings):
    validate_name(name)
    if set(settings) - {"driver", "location", "mappings", "include_code"}:
        raise ValueError("Unknown Power BI connector setting")
    location = _text(settings.get("location"), "location")
    if "://" in location or "\x00" in location:
        raise ValueError("Power BI location must be a local definition export")
    if type(settings.get("include_code", False)) is not bool:
        raise ValueError("Power BI include_code must be boolean")
    mappings = settings.get("mappings", [])
    if not isinstance(mappings, list) or len(mappings) > 128:
        raise ValueError("Power BI mappings must be a bounded array")
    seen = set()
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {"database", "schema", "source"}:
            raise ValueError("Power BI mappings require database, schema and source")
        key = (_text(mapping["database"], "database"), _text(mapping["schema"], "schema"))
        validate_name(mapping["source"])
        if key in seen:
            raise ValueError("Duplicate Power BI mapping")
        seen.add(key)


def factory(name, settings, workspace):
    path = Path(settings["location"])
    return PowerBIConnector(name, path if path.is_absolute() else workspace / path,
                            mappings=settings.get("mappings", []), include_code=settings.get("include_code", False))


def export_project(directory, destination):
    """Capture native semantic files only; local caches/credentials are excluded.

    Destination is a closed JSON artifact accepted by this adapter and by generic
    delivery capture. Paths cannot be used to read files on subsequent discovery.
    """
    root, files = Path(directory), {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts) or path.is_symlink():
            continue
        if path.is_file() and path.suffix.lower() in {".bim", ".pbism", ".tmdl", ".pbip", ".pbir"}:
            with path.open("rb") as stream:
                data = stream.read(MAX_ARTIFACT_BYTES + 1)
            if len(data) > MAX_ARTIFACT_BYTES or len(files) >= 2048:
                raise ValueError("Power BI project exceeds its export bound")
            files[relative.as_posix()] = data.decode("utf-8")
    payload = json.dumps({"format": "powerbi-project-1", "files": files}, ensure_ascii=False).encode()
    if len(payload) > MAX_ARTIFACT_BYTES:
        raise ValueError("Power BI project exceeds its export bound")
    Path(destination).write_bytes(payload)


def _tmdl(files):
    """Literal table/column/measure/relationship declarations, not full TMDL.

    Unsupported declarations remain coverage gaps. Expressions preserve source
    lines and are subsequently handled by the same DAX reference observer.
    """
    model, gaps = {"tables": [], "relationships": []}, set()
    name = r"(?:'(?:[^']|'')*'|[^\s=]+)"
    def unquote(value):
        return value[1:-1].replace("''", "'") if value.startswith("'") else value
    for path, text in files.items():
        if not path.endswith(".tmdl"):
            continue
        lines, table, obj, indent = text.splitlines(), None, None, -1
        i = 0
        while i < len(lines):
            raw = lines[i]
            stripped = raw.strip()
            depth = len(raw) - len(raw.lstrip())
            i += 1
            if not stripped or stripped.startswith("//"):
                continue
            match = re.fullmatch(r"table\s+(" + name + r")", stripped)
            if match:
                table = {"name": unquote(match[1]), "columns": [], "measures": [], "partitions": []}
                model["tables"].append(table)
                obj, indent = table, depth
                continue
            match = re.fullmatch(r"(measure|column|partition|relationship)\s+(" + name + r")(?:\s*=\s*(.*))?", stripped)
            if match:
                kind, label, expression = match.groups()
                obj, indent = {"name": unquote(label)}, depth
                if kind == "relationship":
                    model["relationships"].append(obj)
                elif table:
                    table[{"measure": "measures", "column": "columns", "partition": "partitions"}[kind]].append(obj)
                else:
                    gaps.add("tmdl_object_without_table:" + path)
                if expression is not None:
                    continuation = []
                    while i < len(lines) and (not lines[i].strip() or (
                            len(lines[i]) - len(lines[i].lstrip()) > depth
                            and not re.match(r"[A-Za-z]+\s*:", lines[i].strip()))):
                        continuation.append(lines[i])
                        i += 1
                    body = "\n".join([expression] + continuation).strip()
                    if body.startswith('```') and body.endswith('```'):
                        body = body[3:-3].strip()
                    obj["expression"] = body
                    if kind == "column":
                        obj["type"] = "calculated"
                if kind == "partition":
                    gaps.add("tmdl_partition_source:" + path)
                continue
            prop = re.fullmatch(r"([A-Za-z]+)\s*:\s*(.*)", stripped)
            if prop and obj is not None and depth > indent:
                key, value = prop.groups()
                if key in {"dataType", "sourceColumn", "formatString", "description", "displayFolder"}:
                    obj[key] = value
                elif key in {"fromColumn", "toColumn"}:
                    ref = re.fullmatch("(" + name + r")\.(" + name + ")", value)
                    if ref:
                        prefix = "from" if key == "fromColumn" else "to"
                        obj[prefix + "Table"], obj[key] = unquote(ref[1]), unquote(ref[2])
                    else:
                        gaps.add("tmdl_relationship_endpoint:" + path)
                elif key in {"fromCardinality", "toCardinality", "crossFilteringBehavior", "securityFilteringBehavior"}:
                    obj[key] = value
                elif key == "isActive" and value in {"true", "false"}:
                    obj[key] = value == "true"
                else:
                    gaps.add("tmdl_property:" + key)
            elif stripped.startswith(("model ", "database ", "ref table ", "ref culture ")):
                continue
            else:
                gaps.add("unsupported_tmdl_declaration:" + path)
    return model, sorted(gaps)


def _load(raw):
    payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    gaps = []
    if isinstance(payload, dict) and payload.get("format") == "powerbi-project-1":
        if set(payload) != {"format", "files"} or not isinstance(payload["files"], dict) or len(payload["files"]) > 2048:
            raise ValueError("Invalid closed Power BI project")
        files = payload["files"]
        for name, value in files.items():
            path = PurePosixPath(name)
            if (not isinstance(value, str) or path.is_absolute() or ".." in path.parts or "\\" in name
                    or any(part.startswith(".") for part in path.parts)):
                raise ValueError("Unsafe Power BI project entry")
        bims = [name for name in files if name.endswith("model.bim")]
        tmdls = [name for name in files if name.endswith(".tmdl")]
        if len(bims) > 1 or (bims and tmdls):
            raise ValueError("A Power BI artifact must select exactly one semantic model/format")
        if bims:
            payload = json.loads(files[bims[0]], object_pairs_hook=_pairs, parse_constant=_constant)
        elif tmdls:
            model, gaps = _tmdl(files)
            return {"name": "SemanticModel", "model": model}, gaps
        else:
            raise ValueError("Power BI project has no semantic definition")
    if not isinstance(payload, dict):
        raise ValueError("Power BI definition must be a TMSL Database object")
    if "createOrReplace" in payload or "create" in payload:
        command = payload.get("createOrReplace", payload.get("create"))
        payload = command.get("database") if isinstance(command, dict) else None
    if not isinstance(payload, dict) or not isinstance(payload.get("model"), dict):
        raise ValueError("Power BI definition must contain a TMSL Database model")
    return payload, gaps


def _unique(records, label):
    if not isinstance(records, list) or len(records) > MAX_OBJECTS:
        raise ValueError("Power BI " + label + " exceeds the object bound")
    result = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Power BI " + label + " must contain objects")
        name = _text(record.get("name"), label + " name")
        if name.casefold() in result:
            raise ValueError("Case-insensitive Power BI " + label + " collision")
        result[name.casefold()] = record
    return list(result.values())


def _sql_identifier(value):
    return value.name if value.args.get('quoted') else value.name.translate(
        str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'))


def _column_id(source, namespace, table, column):
    return 'column://' + '/'.join(quote(value, safe='') for value in (source, namespace, table, column))


def _partition_coordinates(partition, data_sources):
    source = partition.get("source", {})
    if not isinstance(source, dict):
        return [], "unsupported_partition_source"
    if source.get("type") == "m":
        expression = _expression(source.get("expression"))
        # Literal PostgreSQL navigation only. General M evaluation, native Query,
        # parameters and data source indirection are not guessed.
        identifier = r"[A-Za-z_][A-Za-z0-9_]*"
        literal = r'"((?:[^"\n]|"")*)"'
        pattern = (r"\s*let\s+(" + identifier + r")\s*=\s*PostgreSQL\.Database\(\s*" + literal +
                   r"\s*,\s*" + literal + r"\s*\)\s*,\s*(" + identifier + r")\s*=\s*\1\s*"
                   r"\{\s*\[\s*Schema\s*=\s*" + literal + r"\s*,\s*Item\s*=\s*" + literal +
                   r"\s*\]\s*\}\s*\[Data\]\s*in\s*\4\s*")
        match = re.fullmatch(pattern, expression)
        if not match or match[1] == match[4] or any('#(' in match[index] for index in (2, 3, 5, 6)):
            return [], "unsupported_m_partition"
        return [(match[3].replace('""', '"'), match[5].replace('""', '"'), match[6].replace('""', '"'))], None
    if source.get("type") == "query":
        data_source = data_sources.get(source.get("dataSource"), {})
        details = data_source.get("connectionDetails", {})
        address = details.get('address', {}) if isinstance(details, dict) else {}
        database = address.get('database') if isinstance(address, dict) else None
        if not isinstance(database, str):
            return [], "unresolved_partition_database"
        try:
            from sqlglot import parse, exp
            from sqlglot.errors import SqlglotError
            statements = parse(_expression(source.get("query")), read="postgres")
            if len(statements) != 1:
                return [], "unsupported_query_partition"
            query = statements[0]
            if not isinstance(query, exp.Select) or query.find(exp.With):
                return [], "unsupported_query_partition"
            if sum(1 for _ in query.walk()) > 10000:
                return [], 'query_partition_ast_bound_exceeded'
            if any(not isinstance(table.this, exp.Identifier) for table in query.find_all(exp.Table)):
                return [], 'unsupported_query_partition_table_expression'
            identifier = (_sql_identifier if details.get('protocol') in {'postgresql', 'postgres'}
                          else lambda value: value.name)
            coords = [(identifier(table.args['catalog']) if table.catalog else database,
                       identifier(table.args['db']) if table.db else '', identifier(table.this))
                      for table in query.find_all(exp.Table)]
            if not coords or any(not schema for _, schema, _ in coords):
                return [], "unqualified_query_partition"
            return coords, None
        except (ValueError, TypeError, SqlglotError, RecursionError):
            return [], "unsupported_query_partition"
    return [], "unsupported_partition_source"


def _partition_bindings(partition, data_sources):
    """Only literal navigation or an identity/rename SELECT binds a source column.

    A definition attests neither a physical catalogue nor imported values. Every
    partition must resolve to the same column before a table-level binding is
    emitted. Joins, calculations, CTEs and duplicate outputs remain unavailable.
    """
    coords, reason = _partition_coordinates(partition, data_sources)
    if reason or len(coords) != 1:
        return None, {}, {'unsupported': reason or 'column_binding_requires_single_source'}
    source = partition['source']
    details = {'source_schema_verified': False, 'source_data_executed': False,
               'definition_sha256': hashlib.sha256(_expression(
                   source.get('expression') if source['type'] == 'm' else source.get('query')).encode()).hexdigest(),
               'row_conditions': []}
    if source['type'] == 'm':
        return coords[0], None, {**details, 'binding': 'literal_navigation'}
    protocol = data_sources.get(source.get('dataSource'), {}).get('connectionDetails', {}).get('protocol')
    if protocol not in {'postgresql', 'postgres'}:
        return None, {}, {'unsupported': 'query_column_binding_requires_declared_postgresql_dialect'}
    from sqlglot import exp, parse_one
    query = parse_one(_expression(source['query']), read='postgres')
    origin = query.args.get('from_')
    table = origin.this if isinstance(origin, exp.From) else None
    if (not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier)
            or any(value for key, value in query.args.items() if key not in {
                'expressions', 'from_', 'where', 'distinct', 'order', 'limit', 'offset'})
            or len(list(query.find_all(exp.Select))) != 1
            or query.args.get('joins') or query.args.get('group') or query.args.get('having')
            or query.args.get('qualify') or table.args.get('alias') and table.args['alias'].args.get('columns')):
        return None, {}, {'unsupported': 'column_binding_requires_literal_single_table_projection'}
    database = data_sources[source['dataSource']]['connectionDetails']['address']['database']
    if table.catalog and _sql_identifier(table.args['catalog']) != database:
        return None, {}, {'unsupported': 'cross_database_partition_column_binding_not_supported'}
    alias = _sql_identifier(table.args['alias'].this) if table.args.get('alias') else _sql_identifier(table.this)
    projections = {}
    for item in query.expressions:
        value = item.this if isinstance(item, exp.Alias) else item
        if isinstance(value, exp.Star) or isinstance(value, exp.Column) and isinstance(value.this, exp.Star):
            star = value.this if isinstance(value, exp.Column) else value
            if len(query.expressions) != 1 or any(star.args.values()) or isinstance(item, exp.Alias):
                return None, {}, {'unsupported': 'ambiguous_wildcard_column_binding'}
            if isinstance(value, exp.Column) and (value.catalog or value.db
                    or value.table and _sql_identifier(value.args['table']) != alias):
                return None, {}, {'unsupported': 'unresolved_projection_qualifier'}
            projections = None
            break
        if (not isinstance(value, exp.Column) or value.catalog or value.db
                or value.table and _sql_identifier(value.args['table']) != alias):
            return None, {}, {'unsupported': 'calculated_or_unresolved_partition_projection'}
        output = _sql_identifier(item.args['alias']) if isinstance(item, exp.Alias) else _sql_identifier(value.this)
        if output in projections:
            return None, {}, {'unsupported': 'ambiguous_partition_projection_name'}
        projections[output] = _sql_identifier(value.this)
    if projections == {}:
        return None, {}, {'unsupported': 'empty_partition_projection'}
    details.update(binding='literal_query_projection', row_conditions=[name for name in
        ('where', 'distinct', 'order', 'limit', 'offset') if query.args.get(name) is not None])
    return coords[0], projections, details


class PowerBIConnector:
    capabilities = frozenset({"discover"})
    metadata_contract = MetadataContract("artifact")
    discovery_scope = ("Observed TMSL/PBIP definitions and bounded literal TMDL/DAX references. "
                       "No DAX evaluation, refresh, measured cardinalities or inferred relationship propagation.")

    def __init__(self, name, path, *, mappings=(), include_code=False):
        validate_settings(name, {"location": str(path), "mappings": list(mappings), "include_code": include_code})
        self.name, self.path, self.include_code = name, Path(path), include_code
        self._identity_path = str(self.path.absolute())
        self.mappings = {(item["database"], item["schema"]): item["source"] for item in mappings}

    @property
    def identity_contract(self):
        return {"adapter": "powerbi", "artifact_path": self._identity_path,
                "mappings": [list(key) + [value] for key, value in sorted(self.mappings.items())],
                "include_code": self.include_code}

    @property
    def artifact_paths(self):
        return {"location": self.path}

    def with_artifacts(self, paths):
        if set(paths) != {"location"}:
            raise ValueError("Power BI capture must preserve its closed artifact")
        captured = type(self)(self.name, paths["location"], mappings=[
            {"database": db, "schema": schema, "source": source} for (db, schema), source in self.mappings.items()],
            include_code=self.include_code)
        captured._identity_path = self._identity_path
        return captured

    def discover(self):
        with self.path.open("rb") as stream:
            raw = stream.read(MAX_ARTIFACT_BYTES + 1)
        if len(raw) > MAX_ARTIFACT_BYTES:
            raise ValueError("Power BI artifact exceeds its byte bound")
        database, gaps = _load(raw)
        # Provenance identifies definition bytes and bindings, not the temporary
        # capture path used by a composite or a delivery receipt.
        options = {key: value for key, value in self.identity_contract.items() if key != 'artifact_path'}
        digest = hashlib.sha256(raw + json.dumps(options, sort_keys=True).encode()).hexdigest()
        provenance = Provenance("powerbi:sha256:" + digest, "declared")
        model = database["model"]
        model_name = _text(database.get("name", database.get("id", "SemanticModel")), "model name")
        namespace = "powerbi." + model_name
        tables = _unique(model.get("tables", []), "tables")
        if not tables:
            raise ValueError("Power BI model must contain tables")
        table_index = {table["name"].casefold(): table for table in tables}
        columns, measures, expressions = {}, {}, {}
        for table in tables:
            table_name = table["name"]
            columns[table_name] = _unique(table.get("columns", []), "columns")
            for measure in _unique(table.get("measures", []), "measures"):
                if measure["name"].casefold() in measures:
                    raise ValueError("Case-insensitive Power BI measure collision")
                measures[measure["name"].casefold()] = (table_name, measure)
                expressions[(table_name, measure["name"])] = _expression(measure.get("expression"))
            for column in columns[table_name]:
                if column.get("type") == "calculated" or "expression" in column:
                    expressions[(table_name, column["name"])] = _expression(column.get("expression"))
        if len(expressions) > MAX_OBJECTS or sum(map(len, columns.values())) > MAX_OBJECTS:
            raise ValueError("Power BI model exceeds its total object bound")
        for table, measure in measures.values():
            if any(column["name"].casefold() == measure["name"].casefold() for column in columns[table]):
                raise ValueError("Power BI column/measure name collision")
        nodes, edges = {}, {}
        pipeline = f"etl://{self.name}/powerbi/{quote(model_name, safe='')}"
        def edge(source, target, kind, properties=None):
            identity = hashlib.sha256((source + "\0" + target + "\0" + kind).encode()).hexdigest()
            key = f"etl://{self.name}/powerbi/edges/{identity}"
            edges[key] = Edge(key, source, target, kind, properties=properties or {}, provenance=provenance)
        def dataset(table):
            return resource_id(self.name, namespace + ".tables", table)
        def value_id(table, member):
            return resource_id(self.name, namespace + ".values." + table, member)
        def operation(table, member):
            return f"{pipeline}/expressions/{quote(table, safe='')}/{quote(member, safe='')}"
        nodes[pipeline] = Node(pipeline, "pipeline", model_name, properties={"resource_type": "semantic_model",
            "description": "Power BI semantic definitions; DAX execution is unavailable."}, provenance=provenance)
        data_sources = {entry["name"]: entry for entry in _unique(model.get("dataSources", []), "data sources")}
        for table in tables:
            table_name = table["name"]
            declarations = [{"name": column["name"], "type": column.get("dataType", "unknown")}
                            for column in columns[table_name]]
            properties = {"resource_type": "semantic_table", "columns": declarations,
                          "physical_schema_verified": False}
            if table.get("description"):
                properties["description"] = _text(table["description"], "table description", 32768)
            nodes[dataset(table_name)] = Node(dataset(table_name), "dataset", table_name, namespace + ".tables",
                                              properties=properties, provenance=provenance)
            edge(pipeline, dataset(table_name), 'contains')
            bindings = []
            for partition in _unique(table.get("partitions", []), "partitions"):
                part_name = partition["name"]
                coords, unsupported = _partition_coordinates(partition, data_sources)
                reasons = [unsupported] if unsupported else []
                inputs = []
                for db, schema, name in coords:
                    source_alias = self.mappings.get((db, schema))
                    if source_alias is None:
                        reasons.append("unmapped_partition:" + db + "." + schema)
                        continue
                    physical = resource_id(source_alias, schema, name)
                    inputs.append(physical)
                    nodes.setdefault(physical, Node(physical, "dataset", name, schema,
                        properties={"external_reference": True, "physical_schema_verified": False}, provenance=provenance))
                part_id = f"{pipeline}/partitions/{quote(table_name, safe='')}/{quote(part_name, safe='')}"
                partition_props = {"resource_type": "semantic_partition",
                    SIGNAL_KEY: {"version": 1, "operation": {"kind": "semantic.partition"},
                                 "coverage": {"complete": not reasons, "unsupported": reasons}}}
                source = partition.get('source', {})
                binding_coord, projection, binding_details = _partition_bindings(partition, data_sources)
                bindings.append((part_id, binding_coord, projection, binding_details))
                partition_props[SIGNAL_KEY]['configuration'] = [{
                    'name': 'literal_column_binding', 'kind': 'literal', 'status': 'observed',
                    'value': binding_details}]
                if self.include_code and source.get('type') in {'m', 'query'}:
                    partition_props['expressions'] = [{'language': 'm' if source['type'] == 'm' else 'sql',
                        'expression': _expression(source.get('expression') if source['type'] == 'm' else source.get('query')),
                        'name': part_name, 'source_ref': provenance.ref, 'role': 'result'}]
                if source.get('type') == 'calculated':
                    # The definition remains inspectable even when its table
                    # expression is outside literal dependency coverage.
                    text = _expression(source.get('expression'))
                    partition_props['language'] = 'dax'
                    partition_props[SIGNAL_KEY]['coverage'] = {
                        'complete': False, 'unsupported': ['calculated_table_dependency_scope_not_supported']}
                    if self.include_code:
                        partition_props['expressions'] = [{'language': 'dax', 'expression': text,
                            'name': part_name, 'source_ref': provenance.ref}]
                nodes[part_id] = Node(part_id, "operation", part_name, properties=partition_props, provenance=provenance)
                for physical in inputs:
                    edge(physical, part_id, "reads")
                edge(part_id, dataset(table_name), "writes")
                edge(pipeline, part_id, "contains")
            for column in columns[table_name]:
                semantic_column = _column_id(self.name, namespace + '.tables', table_name, column['name'])
                reasons, physical_bindings = [], []
                source_column = column.get('sourceColumn')
                if (table_name, column['name']) in expressions:
                    reasons.append('calculated_semantic_column_has_no_identity_binding')
                elif not isinstance(source_column, str) or not source_column.strip():
                    reasons.append('source_column_not_declared')
                elif not bindings:
                    reasons.append('literal_partition_not_declared')
                else:
                    source_column = _text(source_column, 'sourceColumn')
                    for part_id, coordinate, projection, details in bindings:
                        if coordinate is None:
                            reasons.append(details['unsupported'])
                            continue
                        db, schema, name = coordinate
                        source_alias = self.mappings.get((db, schema))
                        if source_alias is None:
                            reasons.append('unmapped_column_source:' + db + '.' + schema)
                            continue
                        actual_column = source_column if projection is None else projection.get(source_column)
                        if actual_column is None:
                            reasons.append('source_column_not_in_literal_projection')
                            continue
                        physical_bindings.append((source_alias, schema, name, actual_column, part_id))
                    if len({item[:4] for item in physical_bindings}) > 1:
                        reasons.append('ambiguous_partition_column_sources')
                signal = {'version': 1, 'coverage': {'complete': not reasons, 'unsupported': sorted(set(reasons))},
                    'configuration': [{'name': 'source_column_binding', 'kind': 'literal', 'status': 'observed',
                        'value': {'source_column': source_column, 'physical_schema_verified': False,
                                  'source_data_executed': False, 'scope': 'declared_partition_identity_projection'}}]}
                nodes[semantic_column] = Node(semantic_column, 'column', column['name'], namespace + '.tables',
                    properties={'dataset': dataset(table_name), 'resource_type': 'semantic_column',
                                'type': column.get('dataType', 'unknown'), SIGNAL_KEY: signal}, provenance=provenance)
                edge(dataset(table_name), semantic_column, 'contains')
                if not reasons and physical_bindings:
                    source_alias, schema, name, actual_column = physical_bindings[0][:4]
                    physical_dataset = resource_id(source_alias, schema, name)
                    physical_column = _column_id(source_alias, schema, name, actual_column)
                    nodes.setdefault(physical_column, Node(physical_column, 'column', actual_column, schema,
                        properties={'dataset': physical_dataset, 'external_reference': True,
                                    'physical_schema_verified': False}, provenance=provenance))
                    edge(physical_dataset, physical_column, 'contains')
                    edge(physical_column, semantic_column, 'lineage', {
                        'derivation': 'identity_projection', 'via_operations': [item[4] for item in physical_bindings],
                        'measurement_status': 'not_measured', SIGNAL_KEY: signal})
        measure_index = {record["name"]: table for table, record in measures.values()}
        table_columns = {table: [column["name"] for column in cols] for table, cols in columns.items()}
        observations = {}
        for (table, member), expression in expressions.items():
            observations[(table, member)] = observe_references(expression, tables=table_columns,
                                                              measures=measure_index, home_table=table)
        # Detect actual expression-reference cycles, preserving observed edges.
        dependencies = {key: set(observation.measures) | {ref for ref in observation.columns if ref in expressions}
                        for key, observation in observations.items()}
        cyclic = set()
        for start in dependencies:
            frontier, visited = list(dependencies[start]), set()
            while frontier:
                key = frontier.pop()
                if key == start:
                    cyclic.add(start)
                    break
                if key not in visited:
                    visited.add(key)
                    frontier.extend(dependencies.get(key, ()))
        for (table, member), expression in expressions.items():
            obs = observations[(table, member)]
            reasons = list(obs.unsupported) + (["cyclic_expression_dependency"] if (table, member) in cyclic else [])
            key = operation(table, member)
            is_measure = member.casefold() in measures and measures[member.casefold()][0] == table
            record = measures.get(member.casefold(), (None, {}))[1] if is_measure else next(
                column for column in columns[table] if column["name"] == member)
            props = {"resource_type": "measure" if is_measure else "calculated_column", "language": "dax",
                     "expression_sha256": hashlib.sha256(expression.encode()).hexdigest(),
                     "dax_dependencies": {"columns": [list(pair) for pair in obs.columns],
                                          "measures": [list(pair) for pair in obs.measures], "tables": list(obs.tables)},
                     SIGNAL_KEY: {"version": 1, "operation": {"kind": "semantic.dax", "implementation": "Power BI"},
                                  "coverage": {"complete": not reasons, "unsupported": reasons}}}
            if self.include_code:
                props["expressions"] = [{"language": "dax", "expression": expression, "name": member,
                                         "source_ref": provenance.ref + "/" + quote(table, safe='') + "/" + quote(member, safe=''),
                                         "expression_sha256": props["expression_sha256"], "role": "result"}]
            for label in ("description", "formatString", "displayFolder"):
                if record.get(label):
                    props[label] = _text(record[label], label, 32768)
            nodes[key] = Node(key, "operation", member, properties=props, provenance=provenance)
            output = value_id(table, member)
            nodes[output] = Node(output, "dataset", member, namespace + ".values." + table,
                properties={"resource_type": props["resource_type"], "description": props.get("description", "Observed DAX definition; no evaluated value.")},
                provenance=provenance)
            edge(key, output, "writes")
            edge(pipeline, key, "contains")
            for dep_table, dep_member in obs.measures + obs.columns:
                target = value_id(dep_table, dep_member) if (dep_table, dep_member) in expressions else dataset(dep_table)
                edge(target, key, "reads", {"referenced_column": dep_member, "reference_table": dep_table})
                if (dep_table, dep_member) not in expressions:
                    edge(_column_id(self.name, namespace + '.tables', dep_table, dep_member), key, 'reads',
                         {'referenced_column': dep_member, 'reference_table': dep_table})
            for dep_table in obs.tables:
                edge(dataset(dep_table), key, "reads")
            kpi = record.get("kpi")
            if kpi is not None:
                if not isinstance(kpi, dict):
                    raise ValueError("Power BI KPI must be an object")
                for field in ("targetExpression", "statusExpression", "trendExpression"):
                    if kpi.get(field):
                        # Preserve KPI expressions on a distinct typed operation and
                        # expose their own literal dependencies, not just base measure.
                        text = _expression(kpi[field])
                        kobs = observe_references(text, tables=table_columns, measures=measure_index, home_table=table)
                        kid = key + "/kpi/" + field
                        kprops = {"resource_type": "kpi", "language": "dax", "description": field,
                            SIGNAL_KEY: {"version": 1, "operation": {"kind": "semantic.kpi"},
                                         "coverage": {"complete": kobs.complete, "unsupported": list(kobs.unsupported)}}}
                        if self.include_code:
                            kprops["expressions"] = [{"language": "dax", "expression": text, "name": field, "source_ref": provenance.ref}]
                        nodes[kid] = Node(kid, "operation", member + " " + field, properties=kprops, provenance=provenance)
                        kspace = namespace + ".kpi." + table + "." + member
                        kout = resource_id(self.name, kspace, field)
                        nodes[kout] = Node(kout, "dataset", field, kspace,
                                           properties={"resource_type": "kpi"}, provenance=provenance)
                        edge(kid, kout, "writes")
                        edge(pipeline, kid, "contains")
                        for dep_table, dep_member in kobs.measures + kobs.columns:
                            target = value_id(dep_table, dep_member) if (dep_table, dep_member) in expressions else dataset(dep_table)
                            edge(target, kid, "reads", {"referenced_column": dep_member, "reference_table": dep_table})
                            if (dep_table, dep_member) not in expressions:
                                edge(_column_id(self.name, namespace + '.tables', dep_table, dep_member), kid, 'reads',
                                     {'referenced_column': dep_member, 'reference_table': dep_table})
                        for dep_table in kobs.tables:
                            edge(dataset(dep_table), kid, "reads")
        for relation in _unique(model.get("relationships", []), "relationships"):
            left = table_index.get(str(relation.get("fromTable", "")).casefold())
            right = table_index.get(str(relation.get("toTable", "")).casefold())
            left_column = next((column for column in table_columns.get(left["name"], [])
                                if column.casefold() == str(relation.get("fromColumn", "")).casefold()), None) if left else None
            right_column = next((column for column in table_columns.get(right["name"], [])
                                 if column.casefold() == str(relation.get("toColumn", "")).casefold()), None) if right else None
            if left is None or right is None or left_column is None or right_column is None:
                raise ValueError("Power BI relationship references an absent table/column")
            active = relation.get("isActive", True)
            if type(active) is not bool:
                raise ValueError("Power BI relationship isActive must be boolean")
            # A model relationship is a declared semantic filtering condition,
            # never a measured SQL join or inferred measure input.
            props = {"resource_type": "semantic_relationship", "name": relation["name"], "is_active": active,
                     "from_column": left_column, "to_column": right_column,
                     "from_cardinality": relation.get("fromCardinality", "many"),
                     "to_cardinality": relation.get("toCardinality", "one"),
                     "cross_filtering_behavior": relation.get("crossFilteringBehavior", "oneDirection"),
                     "security_filtering_behavior": relation.get("securityFilteringBehavior", "oneDirection"),
                     "measurement_status": "not_measured"}
            if (props['from_cardinality'] not in {'one', 'many'} or props['to_cardinality'] not in {'one', 'many'}
                    or props['cross_filtering_behavior'] not in {'oneDirection', 'bothDirections', 'automatic'}
                    or props['security_filtering_behavior'] not in {'oneDirection', 'bothDirections'}):
                raise ValueError('Unsupported Power BI relationship cardinality/filter declaration')
            # Include the relationship name in the edge identity: multiple role
            # playing relationships between the same two tables must survive.
            rid = f"{pipeline}/relationships/{quote(relation['name'], safe='')}"
            edges[rid] = Edge(rid, dataset(left["name"]), dataset(right["name"]), "join", properties=props, provenance=provenance)
        if model.get("calculationGroups") or any(table.get("calculationGroup") for table in tables):
            gaps.append("calculation_groups_not_evaluated")
        if model.get('roles'):
            gaps.append('semantic_role_filters_not_evaluated')
        if gaps:
            record = nodes[pipeline].to_dict()
            record["properties"][SIGNAL_KEY] = {"version": 1, "coverage": {"complete": False, "unsupported": sorted(set(gaps))}}
            nodes[pipeline] = Node.from_dict(record)
        # Collection time describes reading definitions, not Power BI refresh.
        observed_at = datetime.now(timezone.utc).isoformat()
        snapshot_id = "powerbi-" + hashlib.sha256((digest + observed_at).encode()).hexdigest()
        return build_observation(self.name, snapshot_id, timestamp(observed_at),
                                 tuple(nodes.values()), tuple(edges.values()), complete=True)
