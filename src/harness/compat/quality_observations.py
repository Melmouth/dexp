"""Explicit monitoring observations and their provenance for named quality tools."""
from __future__ import annotations

from dataclasses import asdict

from harness.analysis.errors import AnalysisError
from harness.analysis.plans import PlanExecutor, ReadPlan, ReadStep
from harness.analysis.quality import FreshnessInput, VolumeInput, QualityEngine
from harness.core import Failure, Result
from harness.quality_monitoring import normalize_monitoring, monitoring_query, monitoring_rows, MAX_OVERVIEW_ROWS


def read_monitoring(service, configuration, *, target=None):
    settings = normalize_monitoring(configuration)
    connector = service.connector_registry.get(settings['source'])
    if getattr(connector, 'query_dialect', None) != 'postgres' or 'relation_session' not in connector.capabilities:
        raise AnalysisError('unsupported_connector_capability', 'This monitoring mapping requires PostgreSQL read snapshots.')
    with service.access_policy.operation((connector.name,)), connector.relation_session() as session:
        plan = ReadPlan((ReadStep('monitoring', 'Monitoring configuré', monitoring_query(settings, target=target),
            limit=2 if target else MAX_OVERVIEW_ROWS + 1),), 'postgres')
        receipt = PlanExecutor(session, 'postgres').execute(plan)[0]
        if receipt['status'] != 'completed':
            raise AnalysisError(receipt['error']['code'], receipt['error']['message'])
        result = receipt['result']
        rows = monitoring_rows(result['columns'], result['rows'])
        if target is not None and (result['truncated'] or len(rows) > 1
                or any((row['schema_name'], row['table_name']) != target for row in rows)):
            raise AnalysisError('query_result_invalid', 'The monitoring observation is ambiguous or outside the requested table.')
        return rows, list(session.receipts), {'source': connector.name, 'schema': settings['schema'],
            'table': settings['table'], 'read_snapshot': session.snapshot_id,
            'truncated': result['truncated'] or len(rows) > MAX_OVERVIEW_ROWS,
            'returned_observations': len(rows)}


def score_inputs(row):
    freshness = None if row is None or row['delay_hours'] is None else FreshnessInput(
        delay_hours=row['delay_hours'], frequency=row['frequency'], dmt_verdict=row['verdict'])
    volume = None if row is None or row['row_count'] is None else VolumeInput(
        current_rows=row['row_count'], previous_rows=row['previous_row_count'] or 0,
        reference_label='référence configurée')
    return freshness, volume


def overview(service, alias, configuration, settings):
    service.access_policy.require(alias)
    if configuration is None:
        return Result(ok=False, error=Failure('quality_monitoring_unavailable',
            'No freshness monitoring is configured for this source; select an explicit timestamp with check_freshness.'))
    rows, receipts, scope = read_monitoring(service, configuration)
    engine = QualityEngine(settings)
    reports = []
    for row in rows[:MAX_OVERVIEW_ROWS]:
        freshness, volume = score_inputs(row)
        reports.append(engine.score_table(alias, row['schema_name'], row['table_name'],
            freshness=freshness, volume=volume))
    limitations = ['Only the explicitly configured monitoring is observed; absent tables and other quality dimensions are not measured.']
    if scope['truncated']:
        limitations.append('The monitoring overview is a bounded selection by table name, not a global severity ranking.')
    return Result(data={'format': 'tool_result', 'schema_version': 1, 'tool': 'quality_overview',
        'family': 'quality', 'status': 'completed', 'data': {'reports': [asdict(report) for report in reports]},
        'blocks': [], 'meta': {'executed': True, 'coverage': {'returned_tables': len(reports),
            'truncated': scope['truncated']}, 'claim_availability': {'schema_version': 1,
                'claims': {'observation': True, 'quality': any(report.coverage > 0 for report in reports)}},
            'scope': {'kind': 'configured_monitoring', **scope}, 'limitations': limitations},
        'text': engine.format_overview(reports), '_execution_receipts': receipts})
