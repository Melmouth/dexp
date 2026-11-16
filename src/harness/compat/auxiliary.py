"""Owned catalogue, configuration and telemetry services behind stable tool names.

No process bootstrap, provider SDK or mutable module replacement participates
in dispatch. Each call receives its workspace, actor and evidence window.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import json

from harness.core import Failure, Result, StoreError
from harness.telemetry.context import TelemetryContext, context_scope, current_actor
from harness.telemetry.tools import TOOLS as USAGE_TOOLS, UsageTools
from harness.telemetry.usage_tracker import UsageDataUnavailable
from harness.analysis.settings_tools import TOOLS as SETTINGS_TOOLS, configure
from harness.results.capture import Capture, record, item_scope, failure, unavailable

KNOWLEDGE_TOOLS = frozenset({'km_lookup', 'km_add', 'km_delete', 'km_list', 'km_stats',
    'km_find_path', 'km_healthcheck', 'km_health_report', 'doc_add', 'doc_confirm',
    'doc_delete', 'doc_lookup', 'doc_search', 'doc_search_batch'})
SEARCH_TOOLS = frozenset({'search_columns', 'search_columns_batch', 'column_index_stats'})
TOOLS = USAGE_TOOLS | SETTINGS_TOOLS | KNOWLEDGE_TOOLS | SEARCH_TOOLS | {'demonstrability_score', 'perf_report'}


def _propagate_control_failure(error):
    """Cancellation and authority failures terminate composite work immediately."""
    if isinstance(error, StoreError):
        raise error
    code = getattr(error, 'code', None)
    if code in {'query_timeout', 'relation_deadline_exceeded', 'relation_cancelled'}:
        raise StoreError(code, 'Execution was interrupted; no further controls were started.') from None


class CanonicalAuxiliary:
    receives_execution_context = True

    def __init__(self, service, workspace, state_path, access_policy, ranking_policy=None):
        self.service, self.workspace, self.state_path = service, Path(workspace), Path(state_path)
        self.access_policy, self.ranking_policy = access_policy, ranking_policy or {}
        # Only the exposed workspace can contain imported usage transcripts.
        # Native provider homes/secrets are never searched by a model tool.
        self.transcripts = self.workspace / 'input' / 'transcripts'
        self.usage = UsageTools(self.state_path, self.transcripts)

    @staticmethod
    def handles(name):
        return name in TOOLS

    @property
    def catalog_path(self):
        return str(self.service.path if self.service is not None else self.state_path / 'catalog.sqlite3')

    def _stores(self):
        from harness.knowledge.annotation_store import AnnotationStore
        from harness.knowledge.join_store import JoinCatalog
        sources = tuple(self.service.sources) if self.service is not None else None
        return (JoinCatalog(self.catalog_path, sources=sources), AnnotationStore(self.catalog_path, sources=sources))

    def _index(self):
        from harness.data.catalog_index import ColumnIndex
        index = ColumnIndex(self.catalog_path)
        index.configure_ranking(self.ranking_policy)
        return index

    def _governed(self):
        from harness.knowledge import peek_context
        actor = peek_context()
        if actor is None or self.service is None:
            return None
        from .governed import AnnotationView, RelationView
        with self.service._connect() as database:
            items = self.service.knowledge.visible_in_db(database, purpose='exploit', context=actor)
        used = {}
        class Annotations(AnnotationView):
            def render(self, items):
                items = list(items)
                record('knowledge_rows', {'items': items})
                text = super().render(items)
                record('_knowledge_dependencies', list(self.used.values()))
                return text
        class Relations(RelationView):
            def render(self, items):
                items = list(items)
                record('knowledge_rows', {'items': items})
                text = super().render(items)
                record('_knowledge_dependencies', list(self.used.values()))
                return text
        record('_knowledge_dependencies', [])
        return Relations([item for item in items if item['kind'] == 'relation'], used), Annotations(
            [item for item in items if item['kind'] == 'annotation'], used), used

    def _knowledge(self, name, args):
        governed = self._governed()
        catalog, annotations = governed[:2] if governed else self._stores()
        if governed and name in {'km_add', 'km_delete', 'doc_add', 'doc_confirm', 'doc_delete'}:
            raise PermissionError('Governed mutations require the authorized knowledge proposal service')
        if name == 'km_lookup':
            text, tables = catalog.lookup(**args)
            return text + ('\n\n' + annotations.lookup_batch(tables) if tables else '')
        if name == 'km_list':
            return catalog.list_all(**args)
        if name == 'km_stats':
            if governed:
                record('stats', {'total': len(catalog.items)})
            return catalog.stats()
        if name == 'km_add':
            for key in ('source_db', 'target_db'):
                if args.get(key) in self.access_policy.protected_sources:
                    raise PermissionError('Knowledge declarations require an unprotected resource identity')
            if args.get('source_db') != args.get('target_db'):
                raise ValueError('Column-pair declarations cannot represent a cross-source relationship')
            return catalog.add(**args)
        if name == 'km_delete':
            return catalog.delete(args['join_id'])
        if name == 'km_find_path':
            if governed:
                from harness.data.sources import parse_resource
                def resolve(side):
                    matches = {item['content'][endpoint] for item in catalog.items for endpoint in ('source', 'target')
                        if parse_resource(item['content'][endpoint])[2] == args[side + '_table']
                        and (not args.get(side + '_schema') or parse_resource(item['content'][endpoint])[1] == args[side + '_schema'])}
                    if len(matches) != 1:
                        raise ValueError('A path endpoint must resolve to one authorized resource')
                    return next(iter(matches))
                result = self.service.relationships.paths(resolve('source'), resolve('target'),
                    max_depth=args.get('max_depth', 4))
                record('paths', result)
                return ''
            text, tables, columns = catalog.find_path(**args)
            return text + ('\n\n' + annotations.lookup_batch(tables, columns=columns) if tables else '')
        if name in {'km_healthcheck', 'km_health_report'}:
            if governed:
                from .governed import health_call
                from harness.knowledge import peek_context
                result = health_call(self.service, name, args, peek_context())
                record('health', result['relations'])
                return ''
            if name == 'km_health_report':
                return catalog.health_summary(**args)
            return self._health(catalog, args)
        if name == 'doc_add':
            if args.get('db') in self.access_policy.protected_sources:
                raise PermissionError('Annotations require an unprotected resource identity')
            return annotations.add(**args)
        if name == 'doc_confirm':
            return annotations.confirm(args['annotation_id'], confirmed_by=current_actor())
        if name == 'doc_delete':
            return annotations.delete(args['annotation_id'])
        if name == 'doc_lookup':
            return annotations.lookup_full(**args)
        if name == 'doc_search':
            return annotations.search(**args)
        if name == 'doc_search_batch':
            return self._batch(annotations.search, args, annotation=True)
        raise ValueError('Unsupported knowledge operation')

    def _health(self, catalog, args):
        if self.service is None:
            unavailable('source_unavailable', 'Relationship health requires an execution connector.')
            return ''
        ids = [int(value.strip()) for value in args.get('join_ids', '').split(',') if value.strip()] or None
        joins = catalog.get_joins_for_check(args.get('schema', ''), args.get('context', ''), ids)
        reports, receipts, observations = [], [], []
        from harness.data.sources import resource_id
        from .query_broker import QueryDispatcher
        dispatcher = QueryDispatcher(self.service, observation_recorder=observations.append)
        threshold = args.get('orphan_threshold', .20)
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
            raise ValueError('Invalid orphan threshold')
        for row in joins:
            checks = {}
            try:
                for side in ('source', 'target'):
                    exists = dispatcher.execute({'operation':'column_exists', 'source':row[side+'_db'],
                        'schema':row[side+'_schema'], 'table':row[side+'_table'], 'column':row[side+'_column']})
                    checks['existence_'+side] = {'passed':bool(exists['rows']), 'column':row[side+'_column']}
                if not all(value['passed'] for value in checks.values()):
                    report = {'status':'unhealthy', 'checks':checks, 'reason':'An observed table or column is absent.'}
                    catalog.update_health(row['id'], False, json.dumps(report, ensure_ascii=False))
                elif row['is_scd2']:
                    report = {'status':'skipped', 'checks':checks,
                        'reason':'Complete temporal conditions are required; previous measurements are retained.'}
                else:
                    definition = {'schema_version':1, 'name':'Relationship '+str(row['id']),
                        'source':resource_id(row['source_db'],row['source_schema'],row['source_table']),
                        'target':resource_id(row['target_db'],row['target_schema'],row['target_table']),
                        'keys':[{'source':row['source_column'],'target':row['target_column']}],
                        'cardinality':row['cardinality'], 'provenance':{'method':'declared','ref':'stored-pair:'+str(row['id'])}}
                    validation = self.service.relationships.validate(definition=definition)
                    receipts.extend(validation.pop('_execution_receipts', []))
                    measured = validation.get('measurements', {})
                    source, target = measured.get('source_matches'), measured.get('target_matches')
                    if source is None or target is None or not source['rows'] or not target['rows']:
                        report={'status':'skipped','checks':checks,'validation':validation,
                            'reason':'The measured population cannot establish cardinality; previous results are retained.'}
                    else:
                        expected_source, expected_target = row['cardinality'].split(':')
                        cardinality_ok = ((expected_source != '1' or target['max_matches'] <= 1)
                            and (expected_target != '1' or source['max_matches'] <= 1))
                        actual = ('N' if target['max_matches']>1 else '1')+':'+('N' if source['max_matches']>1 else '1')
                        ratio = source['unmatched_rows']/source['rows']
                        checks.update(cardinality={'passed':cardinality_ok,'actual':actual,'declared':row['cardinality']},
                            orphans={'passed':ratio<=threshold,'rate':ratio,'threshold':threshold,
                                'orphans':source['unmatched_rows'],'total_child':source['rows']})
                        healthy=cardinality_ok and ratio<=threshold
                        report={'status':'healthy' if healthy else 'unhealthy','checks':checks,'validation':validation,
                            'scope':'Stored equality keys only; no business grain or temporal rule inferred.'}
                        catalog.update_health(row['id'],healthy,json.dumps(report,ensure_ascii=False))
            except Exception as error:
                _propagate_control_failure(error)
                failure('measurement_unavailable','A relationship measurement failed; its previous health was retained.')
                report={'status':'error','checks':checks,'reason':'The relationship could not be measured.'}
            reports.append({'id':row['id'],**report})
        record('health',reports)
        record('_execution_receipts',receipts)
        record('_assessment_observations',observations)
        return ''

    @staticmethod
    def _batch(function, args, *, annotation=False):
        queries = args.pop('queries')
        if not queries:
            raise ValueError('A batch requires at least one query')
        results = []
        allowed = {'query', 'limit', 'scope', 'category', 'db', 'schema_name'} if annotation else {'query', 'limit', 'db', 'schema', 'data_type'}
        for index, item in enumerate(queries):
            value = {'query': item} if isinstance(item, str) else dict(item)
            label = value.pop('label', value.get('query', ''))
            if set(value) - allowed or not isinstance(value.get('query'), str):
                raise ValueError('Invalid batch query')
            with item_scope(index):
                try:
                    result = function(**dict(args, **value))
                except Exception as error:
                    _propagate_control_failure(error)
                    failure('search_failed', 'The selected search could not complete.')
                    result = ''
                results.append(f'{label}\n{result}')
        return '\n\n'.join(results)

    def _assessment(self, args, context):
        from harness.telemetry import demonstrability_score as scoring
        from .catalogue_assurance import runtime_receipts, classify_window
        sid = args.get('session_id') or getattr(context, 'run_id', '')
        receipt = runtime_receipts(context.store, sid) if context is not None else None
        report = scoring.collect_from_ledger(sid, since_call_id=args.get('since_call_id') or None,
            catalog_freshness_provider=lambda rows: classify_window(rows, receipt, run_id=sid))
        record('report', report)
        return scoring.format_report(report), {'session_id': report.session_id,
            'since_call_id': args.get('since_call_id', ''), 'since_call_id_resolved': report.since_call_id_resolved,
            'last_call_id': report.last_call_id, 'calls_in_window': report.calls_in_window}

    def call(self, name, arguments, context=None):
        self.state_path.mkdir(parents=True, exist_ok=True)
        capture = Capture(name, arguments, max_bytes=getattr(getattr(context, 'runtime', None), 'max_stored_result_bytes', 64 * 1024 * 1024))
        scope = TelemetryContext(self.workspace, self.state_path, current_actor(),
            getattr(context, 'run_id', ''), getattr(context, 'call_id', ''), self.transcripts)
        args, text, window = deepcopy(arguments), '', None
        with context_scope(scope), capture.scope():
            try:
                if name in USAGE_TOOLS:
                    text = self.usage.call(name, args)
                elif name in SETTINGS_TOOLS:
                    from harness.analysis.settings import QualityRegistry
                    text = configure(QualityRegistry(self.catalog_path), name, args)
                elif name in KNOWLEDGE_TOOLS:
                    text = self._knowledge(name, args)
                elif name in SEARCH_TOOLS:
                    index = self._index()
                    text = (index.stats() if name == 'column_index_stats' else
                        self._batch(index.search, args) if name.endswith('_batch') else index.search(**args))
                elif name == 'demonstrability_score':
                    text, window = self._assessment(args, context)
                elif name == 'perf_report':
                    from harness.telemetry.mcp_perf import aggregate, render_report
                    hours = args.get('hours', 24)
                    report = aggregate(hours, args.get('min_calls', 1))
                    record('report', report)
                    record('hours', hours)
                    text = render_report(report, hours)
                else:
                    raise ValueError('Unknown auxiliary operation')
            except PermissionError:
                failure('knowledge_forbidden', 'This operation requires the governed knowledge workflow.')
            except UsageDataUnavailable:
                unavailable('usage_unavailable', 'No supported billing evidence is available for the selected account and period.')
            except ValueError:
                failure('legacy_operation_failed' if name.startswith('cost_') else 'invalid_arguments',
                        'The operation arguments or required configuration are invalid.')
            except StoreError:
                raise
            except Exception as error:
                _propagate_control_failure(error)
                if name == 'demonstrability_score':
                    unavailable('assessment_unavailable', 'The assessment ledger could not be read.')
                else:
                    failure('operation_failed', 'The operation could not complete; no result was inferred.')
        data = capture.result(text=text, preprod_active=self.access_policy.active, assessment_window=window)
        if '_knowledge_dependencies' in data['data']:
            data['knowledge_dependencies'] = data['data'].pop('_knowledge_dependencies')
        observations = data['data'].pop('_assessment_observations', [])
        if observations:
            data['_assessment_observations'] = observations
        receipts = data['data'].pop('_execution_receipts', [])
        if receipts:
            data['_execution_receipts'] = receipts
            data['meta']['executed'] = True
        ok = data['status'] == 'completed'
        error = None if ok else Failure(data['meta']['errors'][0]['code'], data['meta']['errors'][0]['message'])
        return Result(ok=ok, data=data, error=error)
