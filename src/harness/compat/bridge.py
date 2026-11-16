from __future__ import annotations

import json
import math
import os
from pathlib import Path
from contextlib import contextmanager

from .contracts import input_schema


WRITES = frozenset({
    'km_add', 'km_delete', 'km_healthcheck', 'doc_add', 'doc_delete', 'doc_confirm',
    'quality_set_spof', 'quality_set_threshold', 'cost_set_price', 'cost_set_rse_factor',
    'cost_set_carbon_intensity', 'usage_refresh_cache', 'file_write', 'file_join', 'export_query_to_file',
    'etl_refresh_snapshot', 'preprod_activate', 'preprod_deactivate',
})

LEGACY_PROTECTED_SOURCES = {'raw_preprod': 'raw', 'dwh_preprod': 'dwh', 'dmt_preprod': 'dmt'}


class LegacyBridge:
    def __init__(self, workspace: Path, sources: dict[str, str] | None = None, timeout: float = 180,
                 state_path: Path | None = None, *, data_service=None, catalog_orchestrator=None,
                 access_policy=None, quality_monitoring=None, ranking_policy=None):
        from harness.access import SourceAccessPolicy
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.state_path = Path(state_path).resolve() if state_path is not None else self.workspace / '.harness' / 'legacy'
        self.sources = sources or {}
        if data_service is None and self.sources:
            from harness.data.service import DataService
            from harness.data.sources import Source
            # Explicit standalone source mappings use the same connector ports.
            # Constructing this local catalog performs no discovery/source I/O.
            data_service = DataService(self.state_path.parent / 'data',
                sources=[Source(alias, 'postgres', environment) for alias, environment in self.sources.items()],
                access_policy=access_policy or SourceAccessPolicy(LEGACY_PROTECTED_SOURCES))
        self.data_service = data_service
        self.catalog_orchestrator = catalog_orchestrator
        self.access_policy = access_policy or getattr(data_service, 'access_policy', None) or SourceAccessPolicy(LEGACY_PROTECTED_SOURCES)
        self.quality_monitoring = dict(quality_monitoring or {})
        from .ranking import validate_ranking_policy
        self.ranking_policy = (validate_ranking_policy(ranking_policy or {})
            if ranking_policy is not None or data_service is not None else None)
        self.canonical = None
        self.metadata = None
        self.measurements = None
        self.queries = None
        self.relationships = None
        self.shared_catalog = None
        if data_service is not None:
            from .canonical import CanonicalCompatibility
            from .metadata import CanonicalMetadata
            from .measurements import CanonicalMeasurements
            from .catalog_bridge import SharedCatalog
            self.shared_catalog = SharedCatalog(data_service)
            self.shared_catalog.install()
            self.canonical = CanonicalCompatibility(data_service)
            self.metadata = CanonicalMetadata(data_service)
            self.measurements = CanonicalMeasurements(data_service, quality_monitoring=self.quality_monitoring)
            from .queries import CanonicalQueries
            self.queries = CanonicalQueries(data_service, timeout=timeout)
            from .relationships import CanonicalRelationships
            self.relationships = CanonicalRelationships(data_service, self.workspace, self.state_path)
            data_service.relationships.sync_legacy()
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('timeout must be positive and finite')
        self.timeout = timeout
        from .auxiliary import CanonicalAuxiliary
        self.auxiliary = CanonicalAuxiliary(data_service, self.workspace, self.state_path,
            self.access_policy, ranking_policy=self.ranking_policy)

    @property
    def _preprod_active(self):
        return self.access_policy.active

    @staticmethod
    def manifest():
        return json.loads(Path(__file__).with_name('tool-manifest.json').read_text())

    def call(self, name: str, arguments: dict, *, grants=('legacy',),
             idempotency_key: str | None = None, run_id: str | None = None):
        """Public local API: the same permissions and idempotence as CLI/MCP.

        ``_invoke`` is a private trusted transport primitive. Neither Python API
        is a sandbox against code running in the same interpreter.
        """
        from harness.core import Registry, Runtime
        if isinstance(grants, str):
            raise ValueError('grants must be a collection of permission names')
        registry = Registry()
        self.register(registry)
        runtime = Runtime(registry, self.state_path / 'bridge-runtime.sqlite3', grants=grants)
        try:
            result = runtime.call('legacy.' + name, arguments, run_id=run_id,
                                  idempotency_key=idempotency_key)
            if isinstance(result.data,dict) and result.data.get('format')=='file_result' and 'text' not in result.data:
                from .file_worker import legacy_text
                result.data=dict(result.data,text=legacy_text(result.data))
            return result
        finally:
            runtime.store.close()

    def _file_arguments(self, name: str, arguments: dict, *, workspace=None) -> dict:
        """Resolve the original file conventions before enforcing workspace scope.

        Workers receive absolute paths, so neither their cwd nor a second
        input/output fallback can change the validated destination. The rules
        mirror the recovered file_paths module without changing process-wide
        environment variables to select its repository root.
        """
        workspace = self.workspace if workspace is None else workspace
        resolved = dict(arguments)
        modes = {'path': 'edit' if name == 'file_write' else
                         'output' if name == 'export_query_to_file' else 'read',
                 'right': 'read', 'output': 'output', 'ops_file': 'direct'}
        for key, mode in modes.items():
            value = arguments.get(key)
            if not value:
                continue
            path = Path(value)
            if '..' in path.parts:
                raise ValueError('Parent traversal is outside the exposed file scope')
            candidate = path if path.is_absolute() else workspace / path
            if not path.is_absolute():
                if mode == 'edit':
                    if not candidate.exists():
                        via_input = workspace / 'input' / path
                        if via_input.exists():
                            candidate = via_input
                        elif len(path.parts) == 1:
                            candidate = workspace / 'output' / path
                elif mode == 'read' and len(path.parts) == 1 and not candidate.exists():
                    candidate = workspace / 'input' / path
                elif mode == 'output' and len(path.parts) == 1:
                    candidate = workspace / 'output' / path
            # Check lexical hidden paths as well as their symlink destinations.
            # Keep the absolute lexical path when passing it to the original
            # implementation: atomic replacement of a symlink retains its
            # historical behaviour, while the fallback has already been fixed.
            lexical = candidate.relative_to(workspace)
            destination = candidate.resolve().relative_to(workspace)
            if any(part.startswith('.') for scope in (lexical, destination) for part in scope.parts):
                raise ValueError('Private runtime and hidden files are outside the exposed file scope')
            resolved[key] = str(candidate)
        return resolved

    def _prepare_action(self, name, arguments):
        """Freeze operation inputs and file versions before presenting consent.

        The worker receives inline operations afterwards; changing the source
        file while the user reviews the proposal cannot change the approved lot.
        """
        if (self.data_service is None and getattr(self, 'file_publications', None) is None
                or name not in ('file_write', 'file_join', 'export_query_to_file')):
            return arguments
        if name == 'file_write' and 'content' in arguments:
            return arguments
        from .file_actions import prepare_file_action
        publications = getattr(self, 'file_publications', None)
        preparation = {'state_reader': publications.file_state} if publications is not None else {}
        if 'expected_files' in arguments:
            # Prepared retries are immutable, including after their own write.
            # Current file state is checked only when an effect would execute.
            if name == 'file_write':
                self._validate_spreadsheet_plan(arguments.get('ops_json', ''))
            return prepare_file_action(self.workspace, self.state_path, name, arguments, **preparation)
        from harness.core import StoreError
        try:
            resolved = self._file_arguments(name, arguments)
        except (ValueError, OSError, RuntimeError):
            raise StoreError('file_scope_denied',
                'File paths must stay inside the exposed workspace and outside private or hidden directories.') from None
        if name != 'file_write' or not arguments.get('ops_file'):
            if name == 'file_write':
                self._validate_spreadsheet_plan(resolved.get('ops_json', ''))
            return prepare_file_action(self.workspace, self.state_path, name, resolved, **preparation)
        if arguments.get('ops_json'):
            raise ValueError('ops_json and ops_file are mutually exclusive')
        import stat
        from .artifacts import _directory
        relative = Path(resolved['ops_file']).relative_to(self.workspace)
        with _directory(self.workspace, relative.parts[:-1]) as directory:
            descriptor = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > 1_048_576:
                    raise ValueError('The operations file must be a regular JSON file of at most 1 MiB')
                payload = stream.read(1_048_577)
        if len(payload) > 1_048_576:
            raise ValueError('The operations file exceeds the publication limit')
        operations = json.loads(payload)
        if not isinstance(operations, list):
            raise ValueError('The operations file must contain a single JSON array')
        self._validate_spreadsheet_plan(operations)
        prepared = dict(resolved)
        prepared.pop('ops_file', None)
        prepared['ops_json'] = json.dumps(operations, ensure_ascii=False, allow_nan=False)
        return prepare_file_action(self.workspace, self.state_path, name, prepared, **preparation)

    @staticmethod
    def _validate_spreadsheet_plan(value):
        # The original optional ops_json defaults to an empty string for an
        # empty creation or unchanged copy. It denotes no operations, not a
        # malformed new declarative plan.
        if value == '':
            return
        from harness.spreadsheets import SpreadsheetError, needs_plan, validate_plan
        from harness.core import StoreError
        try:
            if isinstance(value, str) and (len(value) > 1_048_576 or len(value.encode('utf-8')) > 1_048_576):
                raise SpreadsheetError('spreadsheet_plan_limit', 'Le plan dépasse la limite de 1 Mio.')
            operations = json.loads(value) if isinstance(value, str) else value
            if isinstance(operations, list) and needs_plan(operations):
                validate_plan(operations)
        except SpreadsheetError as error:
            raise StoreError(error.code, error.message) from None
        except (ValueError, TypeError, RecursionError):
            raise StoreError('invalid_spreadsheet_plan', 'Le plan doit être un unique tableau JSON valide.') from None

    def _invoke(self, name: str, arguments: dict, *, run_id: str = '', call_id: str = '',
                file_workspace: Path | None = None, observation_recorder=None, catalogue_receipts=None,
                max_stored_result_bytes=64 * 1024 * 1024):
        """Execute a validated request; callers must enforce policy beforehand."""
        from harness.core import Failure, Result
        from harness.core.registry import ValidationError, validate
        tool = next((item for item in self.manifest() if item['name'] == name), None)
        if tool is None:
            return Result(ok=False, error=Failure('unknown_tool', 'Unknown compatibility tool'))
        try:
            validate(arguments, input_schema(tool))
            json.dumps(arguments, allow_nan=False)
        except (ValidationError, ValueError, TypeError) as exc:
            return Result(ok=False, error=Failure('invalid_arguments', str(exc)))
        from harness.files.service import TOOLS as FILE_TOOLS, call as file_call
        if name in FILE_TOOLS:
            try:
                resolved = self._file_arguments(name, arguments, workspace=file_workspace)
            except (ValueError, OSError, RuntimeError):
                return Result(ok=False, error=Failure('file_scope_denied',
                    'File paths must stay inside the exposed workspace and outside private or hidden directories.'))
            resolved, default_source = self._resolved_arguments(name, resolved)
            fetch = None
            if self.data_service is not None:
                from harness.connectors.query_execution import QueryDispatcher
                dispatcher = QueryDispatcher(self.data_service, default_source, timeout=self.timeout,
                    observation_recorder=observation_recorder)
                def fetch(sql, db='dwh', max_rows=50_000, batch_size=5000):
                    result = dispatcher.execute({'source': db, 'sql': sql, 'parameters': [],
                        'max_rows': max_rows, 'include_total': False})
                    return result['columns'], result['rows'], result['truncated']
            return file_call(name, resolved, file_workspace or self.workspace, query_executor=fetch)
        if name == 'quality_overview':
            return Result(ok=False, error=Failure('quality_monitoring_unavailable',
                'No freshness monitoring is configured for this source.'))
        return Result(ok=False, error=Failure('connector_runtime_required',
            'This operation requires its configured catalog and connector service.'))

    def _invoke_file_traced(self, name, arguments, context, *, file_workspace=None, observation_recorder=None):
        from .tracing import invoke_canonical
        from .files import FileAdapter
        return invoke_canonical(FileAdapter(self, observation_recorder, file_workspace),
            name, arguments, context, self.state_path)

    def _resolved_arguments(self, name, arguments):
        """Select an actual configured alias before applying any gate or default."""
        from harness.data.sources import Source
        resolved = dict(arguments)
        if self.data_service is None:
            return resolved, 'dwh' if 'dwh' in self.sources else None
        requested = resolved.get('db')
        connectors = list(self.data_service.connector_registry)
        aliases = {connector.name for connector in connectors}
        default = requested if requested in aliases else None
        if default is None and requested in (None, '', 'dwh'):
            schema = next((resolved[key] for key in ('schema', 'schema_name', 'source_schema', 'schema1', 'child_schema')
                           if resolved.get(key)), None)
            candidates = [connector for connector in connectors if 'query' in connector.capabilities
                          and (schema is None or getattr(connector, 'namespace', None) == schema)]
            if schema is not None and not candidates:
                with self.data_service._connect() as db:
                    observed = {row[0] for row in db.execute(
                        "SELECT DISTINCT source FROM resources WHERE namespace=? AND kind='dataset' AND status='active'", (schema,))}
                candidates = [connector for connector in connectors if 'query' in connector.capabilities and connector.name in observed]
            identities = {(source.driver, source.location) if isinstance(source := getattr(connector, 'source', None), Source)
                          else ('connector', connector.name) for connector in candidates}
            if len(identities) == 1:
                default = candidates[0].name
        tool = next(item for item in self.manifest() if item['name'] == name)
        if name in {'check_scd2_consistency', 'audit_table'} and default is not None:
            resolved.setdefault('db', default)
        for argument in tool['arguments']:
            key = argument['name']
            if key in ('db', 'source_db', 'target_db') and argument.get('default') == 'dwh':
                if key not in resolved or (resolved[key] == 'dwh' and 'dwh' not in aliases):
                    if default is not None:
                        resolved[key] = default
        return resolved, default

    @contextmanager
    def _access_guard(self, name, arguments):
        if self.relationships is not None and self.relationships.handles(name, arguments):
            # Complete definitions resolve ownership and execution domains in
            # the application service; never guess a historical default source.
            yield
            return
        resolved, default = self._resolved_arguments(name, arguments)
        mutation = name in {'km_add', 'km_delete', 'km_healthcheck', 'doc_add', 'doc_delete',
                            'doc_confirm', 'quality_set_threshold', 'quality_set_spof'}
        aliases = set()
        def inspect(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in ('db', 'source_db', 'target_db') and isinstance(item, str):
                        aliases.add(default if item == 'dwh' and 'dwh' not in self.sources and default else item)
                    elif isinstance(item, (dict, list)):
                        inspect(item)
            elif isinstance(value, list):
                for item in value:
                    inspect(item)
        inspect(resolved)
        if name in ('quality_overview', 'quality_score'):
            for alias in tuple(aliases):
                monitoring = self.quality_monitoring.get(alias)
                if monitoring:
                    aliases.add(monitoring['source'])
        if name in ('check_scd2_consistency', 'audit_table') and default:
            aliases.add(default)
        # Identifier-only mutations inspect recorded ownership before execution.
        if self.data_service is not None and name in ('doc_confirm', 'doc_delete', 'km_delete', 'km_healthcheck'):
            with self.data_service._connect() as db:
                if name.startswith('doc_'):
                    aliases.update(row[0] for row in db.execute('SELECT db FROM data_annotations WHERE id=?',
                                   (resolved['annotation_id'],)))
                else:
                    query = 'SELECT source_db,target_db FROM join_catalog'
                    parameters = ()
                    if name == 'km_delete':
                        query += ' WHERE id=?'
                        parameters = (resolved['join_id'],)
                    aliases.update(alias for row in db.execute(query, parameters) for alias in row)
        with self.access_policy.operation(tuple(aliases), mutation=mutation):
            yield

    def _actor_access_result(self, name, arguments):
        """An empty actor scope has no protected gate for a worker to activate."""
        if name not in ('preprod_status', 'preprod_activate', 'preprod_deactivate'):
            return None
        status = self.access_policy.status()
        if name == 'preprod_activate':
            status = self.access_policy.activate(arguments['confirm'])
        elif name == 'preprod_deactivate':
            status = self.access_policy.deactivate()
        unconfigured = not status['protected_sources']
        text = '🔒 Accès protégé : ' + ('ACTIVE' if status['active'] else 'INACTIVE')
        if unconfigured:
            text += ' — aucune source protégée configurée dans le périmètre autorisé.'
        from harness.core import Result
        return Result(data={'format': 'tool_result', 'schema_version': 1,
            'tool': name, 'family': 'access', 'status': 'completed',
            'data': {'active': status['active'], 'protected_sources': status['protected_sources'],
                     'status': 'not_configured' if unconfigured else 'configured'},
            'blocks': [], 'meta': {'executed': False, 'coverage': {},
                'claim_availability': {'schema_version': 1, 'claims': {'observation': False}},
                'scope': {'authority': 'authenticated_actor'}, 'limitations': []},
            'text': text})

    def register(self, registry):
        from harness.core import Capability
        from .action_preview import preview as approval_preview
        from .semantics import for_name
        from harness.results import output_schema_for
        for tool in self.manifest():
            write = tool['name'] in WRITES
            permission = 'legacy.approve' if tool['name'] == 'doc_confirm' else ('legacy.write' if write else 'legacy')
            def handler(arguments, context, name=tool['name']):
                context.check_cancelled()
                access_result = self._actor_access_result(name, arguments)
                if access_result is not None:
                    return access_result
                observation_errors = []
                def observe(data):
                    try:
                        context.record_evidence(data, source='assessment.observation')
                    except Exception:
                        observation_errors.append(True)
                if name == 'etl_refresh_snapshot' and self.catalog_orchestrator is not None:
                    result = self.catalog_orchestrator.refresh(context)
                    return result
                extended = self.relationships is not None and self.relationships.handles(name, arguments)
                resolved, _ = (arguments, None) if extended else self._resolved_arguments(name, arguments)
                from harness.knowledge import peek_context
                actor = peek_context()
                if actor is not None and self.data_service is not None and name in ('km_healthcheck', 'km_health_report') and not extended:
                    from .governed import health_call
                    from harness.core import Result
                    result = Result(data=health_call(self.data_service, name, arguments, actor))
                elif extended:
                    from .tracing import invoke_canonical
                    result = invoke_canonical(self.relationships, name, arguments, context, self.state_path)
                elif (self.data_service is not None or getattr(self, 'file_publications', None) is not None
                        ) and name in ('file_write', 'file_join', 'export_query_to_file'):
                    from .file_actions import execute_file_action
                    result = execute_file_action(self.workspace, self.state_path, name, arguments,
                        lambda prepared, staging: self._invoke_file_traced(name, prepared, context,
                            file_workspace=staging, observation_recorder=observe),
                        publications=getattr(self, 'file_publications', None), context=context)
                elif self.metadata is not None and self.metadata.handles(name):
                    from .tracing import invoke_canonical
                    result = invoke_canonical(self.metadata, name, resolved, context, self.state_path)
                elif self.canonical is not None and self.canonical.handles(name):
                    from .tracing import invoke_canonical
                    from harness.data.observations import ObservedCanonicalAdapter
                    result = invoke_canonical(ObservedCanonicalAdapter(self.canonical, context),
                                              name, arguments, context, self.state_path)
                elif self.measurements is not None and self.measurements.handles(name, resolved):
                    from .tracing import invoke_canonical
                    result = invoke_canonical(self.measurements, name, resolved, context, self.state_path)
                elif self.queries is not None and self.queries.handles(name):
                    from .tracing import invoke_canonical
                    result = invoke_canonical(self.queries, name, resolved, context, self.state_path)
                elif self.auxiliary.handles(name):
                    from .tracing import invoke_canonical
                    result = invoke_canonical(self.auxiliary, name, resolved, context, self.state_path)
                else:
                    from .tracing import invoke_canonical
                    from .files import FileAdapter
                    result = invoke_canonical(FileAdapter(self, observe), name, arguments, context, self.state_path)
                if observation_errors:
                    result.warnings.append('Assessment observations could not be fully recorded; no missing coverage is inferred.')
                if self.relationships is not None and not extended:
                    result = self.relationships.enrich(name, resolved, result)
                    if result.ok and name in ('km_add', 'km_delete', 'km_healthcheck'):
                        self.data_service.relationships.sync_legacy()
                if not result.ok and isinstance(result.data, dict) and result.data.get('format') == 'tool_result':
                    # Retain successful blocks of a partial operation before
                    # runtime fact extraction. This never emits a success or
                    # retries the operation which failed.
                    context.record_evidence(result.data, source='legacy.' + name)
                if result.ok:
                    from harness.knowledge import peek_context
                    if self.shared_catalog is not None and (name.startswith(('km_', 'doc_'))) and peek_context() is None:
                        coverage = self.shared_catalog.report()
                        result.data['knowledge_coverage'] = coverage
                        if any(coverage[key] for key in ('unprojected_native_annotations', 'unprojected_native_joins',
                                                       'unresolved_legacy_annotation_scopes', 'unresolved_legacy_joins',
                                                       'legacy_temporal_relations_requiring_completion')):
                            result.warnings.append('Some knowledge entries cannot be represented by this tool; inspect knowledge_coverage.')
                    context.record_evidence(result.data, source='legacy.' + name)
                    if name in WRITES:
                        context.emit('catalog.changed', {'operation': name})
                return result
            from .descriptions import BUSINESS_DESCRIPTIONS
            description = BUSINESS_DESCRIPTIONS[tool['name']]
            registry.register(Capability('legacy.' + tool['name'], description, handler,
                semantics=for_name(tool['name']),
                output_schema=output_schema_for('legacy.' + tool['name'], canonical=self.data_service is not None),
                input_schema=input_schema(tool, canonical=self.metadata is not None),
                action_permissions=(lambda arguments: ('legacy.approve',) if arguments.get('action') == 'approve' else ())
                    if tool['name'] == 'km_add' else None,
                permission=permission, read_only=not write,
                execution_role='assessment' if tool['name'] == 'demonstrability_score' else 'operation',
                approval_preview=lambda arguments, name=tool['name']: approval_preview(self, name, arguments),
                mutation_class=('artifact' if tool['name'] in ('file_write', 'file_join', 'export_query_to_file') else
                                'technical' if tool['name'] in ('etl_refresh_snapshot', 'usage_refresh_cache', 'km_healthcheck') else
                                'knowledge' if tool['name'] in ('km_add', 'km_delete', 'doc_add', 'doc_delete', 'doc_confirm',
                                                               'quality_set_spof', 'quality_set_threshold') else 'configuration'),
                prepare_action=lambda arguments, name=tool['name']: self._prepare_action(name, arguments),
                invalidates=('legacy', 'catalog') if write else (), cache_tags=('legacy',),
                execution_guard=lambda arguments, name=tool['name']: self._access_guard(name, arguments),
                replay_warning=self.access_policy.replay_warning if tool['name'] in ('preprod_activate', 'preprod_deactivate') else None))
