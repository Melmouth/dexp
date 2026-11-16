"""Trace canonical adapters in the same historical ledger as worker calls.

An observed schema scope records which catalog tables the caller actually saw.
It is not a SQL execution or a measurement, and creates neither of those rows.
Connector profiles record their actual counts and any explicitly supplied SQL;
query coverage remains unknown unless the connector also supplies its receipt.
Paths and identities are explicit: concurrent harnesses never change process
environment variables or the worker ledger's global session identity.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import time


def _record_profile(ledger, data, context, db_path, *, protected=False):
    """Record only the validated profile, with no source access or SQL inference."""
    from harness.analysis.measure import indeterminee, mesuree

    receipt = data.get('query_evidence')
    sql = data.get('sql')
    evidence_id = None
    if isinstance(sql, str) and sql.strip():
        known = isinstance(receipt, dict)
        evidence_id = ledger.record_evidence(context.call_id, 'sql',
            data['schema'] + '.' + data['table'], db=data['db'], sql=sql,
            preprod=protected,
            row_count=receipt['returned_rows'] if known else None,
            truncated=receipt['truncated'] if known else False,
            population=receipt['population'] if known else None,
            coverage_known=known, db_path=db_path, strict=True)

    source = data['resource']
    total = data['row_count']
    measurements = [('profile.row_count', total)]
    measurements.extend(('profile.non_null.' + column, count) for column, count in data['non_null'].items())
    for metric, count in measurements:
        # Historical measure.value is REAL. Preserve the exact integer alongside
        # it and mark unavoidable floating-point loss instead of claiming exactness.
        measure = mesuree(count, source=source, approximate=float(count) != count, population=total)
        ledger.record_measure(context.call_id, metric, measure, evidence_id=evidence_id,
            thresholds={'observed_count': count, 'population': total}, db_path=db_path, strict=True)
    for metric in data['metrics']:
        percentage = metric['completeness_pct']
        measure = (indeterminee('Empty measured population; completeness ratio is undefined.', source=source)
                   if percentage is None else mesuree(percentage, source=source, population=total))
        ledger.record_measure(context.call_id, 'profile.completeness_pct.' + metric['column'], measure,
            evidence_id=evidence_id, verdict=metric['verdict'],
            thresholds={'min_completeness': metric['min_completeness'], 'population': total},
            db_path=db_path, strict=True)


def invoke_canonical(adapter, name, arguments, context, state_path):
    from harness.telemetry import evidence_ledger as ledger, mcp_logger

    state_path = Path(state_path)
    logs = state_path / 'logs'
    started = time.monotonic()
    mcp_logger._cleanup_old_logs(logs)
    mcp_logger._write_event({'ts': datetime.now().isoformat(), 'event': 'call',
                            'tool': name, 'call_id': context.call_id, 'args': {}}, logs_dir=logs)
    result = None
    try:
        from harness.data.query_session import relation_execution
        with relation_execution(check_cancelled=getattr(context, 'check_cancelled', None)):
            result = (adapter.call(name, arguments, context=context)
                      if getattr(adapter, 'receives_execution_context', False)
                      else adapter.call(name, arguments))
        if result.data is not None and (result.ok or
                isinstance(result.data, dict) and result.data.get('format') == 'tool_result'):
            from dataclasses import replace
            from harness.core import Failure
            from harness.core.registry import validate, ValidationError
            from harness.results import output_schema_for
            schema = output_schema_for('legacy.' + name)
            if schema is not None:
                try:
                    validate(result.data, schema)
                except ValidationError:
                    # Validate before any public proof is persisted: a faulty
                    # adapter can return private driver material in its data.
                    result = replace(result, ok=False, data=None,
                        backend_diagnostic={'schema_version': 1, 'data': result.data},
                        error=Failure('invalid_output_contract',
                            'The capability output does not satisfy its declared contract.'))
        return result
    finally:
        duration = round((time.monotonic() - started) * 1000)
        succeeded = result is not None and result.ok
        execution_receipts = (result.data.pop('_execution_receipts', [])
                              if result is not None and isinstance(result.data, dict) else [])
        observations = (result.data.pop('_assessment_observations', [])
                        if result is not None and isinstance(result.data, dict) else [])
        for observation in observations:
            context.record_evidence(observation, source='assessment.observation')
        traced_arguments = dict(arguments)
        # This field comes from validated adapter output, never client input.
        # Even a compact schema overview establishes which current tables were
        # observed, as did the historical describe_schema table listing.
        if succeeded and name == 'describe_schema':
            traced_arguments['_observed_scope'] = {'tables': [
                {key: table[key] for key in ('db', 'schema', 'table')}
                for table in result.data.get('tables', [])
                if table.get('schema_status') == 'current'
                and table.get('status') == 'active'
                and all(isinstance(table.get(key), str) and table[key] for key in ('db', 'schema', 'table'))]}
        try:
            ledger.record_tool_call(name, traced_arguments, 'ok' if succeeded else 'error', duration,
                call_id=context.call_id, session_id=context.run_id,
                db_path=str(state_path / 'evidence.sqlite3'), strict=True)
            # Structured plans are real source reads too, including checks that
            # subsequently prevent an unsafe aggregation. Preserve their exact
            # parameterized SQL and snapshot identity in the private ledger.
            for receipt in execution_receipts:
                ledger.record_evidence(context.call_id, 'sql', 'relation_plan',
                    sql=receipt['sql'], row_count=receipt['returned_rows'],
                    truncated=receipt['truncated'], coverage_known=True,
                    db_path=str(state_path / 'evidence.sqlite3'), strict=True)
                context.record_evidence(receipt, source='relation.query',
                                        resources=result.data.get('resources', []))
            if succeeded and name == 'profile_table' and result.data.get('format') == 'connector_profile':
                protected = result.data['db'] in adapter.service.access_policy.protected_sources
                _record_profile(ledger, result.data, context, str(state_path / 'evidence.sqlite3'),
                                protected=protected)
        except Exception:
            if result is not None:
                result.warnings.append('Historical proof ledger unavailable: this call or its measurements were not recorded in full.')
        mcp_logger._write_event({'ts': datetime.now().isoformat(),
            'event': 'result' if succeeded else 'error', 'tool': name,
            'call_id': context.call_id, 'duration_ms': duration}, logs_dir=logs)
