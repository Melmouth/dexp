"""Bounded server-only catalogue receipts for a captured legacy score window."""
from __future__ import annotations

import json
import math


MAX_CALLS = 1000
MAX_ROW_BYTES = 1_000_000
MAX_READ_BYTES = 8_000_000
MAX_WIRE_BYTES = 262_144


def runtime_receipts(store, run_id):
    """Read only the selected runtime run; never open a catalogue or source."""
    from harness.data.catalog_freshness import catalog_context_required, classify_catalog_call
    envelope = {'schema_version': 1, 'run_id': run_id, 'complete': True, 'records': {}}
    consumed = 0
    try:
        with store._lock:
            size = (lambda field: 'octet_length(' + field + ')') if getattr(store._connection, 'is_postgres', False) else (
                lambda field: 'length(CAST(' + field + ' AS BLOB))')
            cursor = store._connection.execute(f'''SELECT id,capability,status,started_at,finished_at,
                CASE WHEN read_bytes<=? AND {size('arguments')}<=? THEN arguments END AS arguments,
                {size('arguments')} AS arguments_bytes,
                CASE WHEN read_bytes<=? AND {size('result')}<=? THEN result END AS result,
                {size('result')} AS result_bytes FROM (
                    SELECT limited.*,SUM(COALESCE({size('arguments')},0)+COALESCE({size('result')},0))
                        OVER (ORDER BY started_at,id ROWS UNBOUNDED PRECEDING) AS read_bytes
                    FROM (SELECT id,capability,status,started_at,finished_at,arguments,result
                        FROM calls WHERE run_id=? ORDER BY started_at,id LIMIT ?) AS limited
                ) AS bounded ORDER BY started_at,id''',
                (MAX_READ_BYTES, MAX_ROW_BYTES, MAX_READ_BYTES, MAX_ROW_BYTES, run_id, MAX_CALLS + 1))
            for index, row in enumerate(cursor):
                if index >= MAX_CALLS:
                    envelope['complete'] = False
                    break
                consumed += (row['result_bytes'] or 0) + (row['arguments_bytes'] or 0)
                if consumed > MAX_READ_BYTES:
                    envelope['complete'] = False
                    break
                if not catalog_context_required(row['capability']):
                    continue
                try:
                    call = dict(row)
                    call['arguments'] = json.loads(call['arguments'])
                    call['result'] = json.loads(call['result']) if call['result'] else None
                    value = call['result'] or {}
                    classified = classify_catalog_call(call)
                except (ValueError, TypeError, AttributeError, RecursionError):
                    continue
                if not isinstance(classified, dict):
                    continue
                receipt = {'call_id': row['id'], 'capability': row['capability'],
                    'finished_at': row['finished_at'], 'cached': value.get('cached') is True,
                    'replayed': value.get('replayed') is True,
                    'classification': {key: classified.get(key) for key in (
                        'state', 'reason', 'sources_used', 'oldest_checked_at', 'age_seconds')}}
                envelope['records'][row['id']] = receipt
                if len(json.dumps(envelope, ensure_ascii=False, allow_nan=False).encode()) > MAX_WIRE_BYTES:
                    envelope['records'].pop(row['id'])
                    envelope['complete'] = False
                    break
    except Exception:
        # An unavailable or oversized journal is missing evidence, never a
        # reason to fabricate assurance or fail an otherwise valid score call.
        envelope.update(complete=False, records={})
    return envelope


def classify_window(rows, envelope, *, run_id):
    from harness.data.catalog_freshness import catalog_context_required
    result = []
    complete = (isinstance(envelope, dict) and envelope.get('schema_version') == 1
        and envelope.get('run_id') == run_id and envelope.get('complete') is True)
    receipts = envelope.get('records', {}) if complete else {}
    if not isinstance(receipts, dict):
        receipts = {}
    for row in rows:
        capability = 'legacy.' + row['tool']
        if not catalog_context_required(capability):
            continue
        unknown = {'call_id': row['call_id'], 'state': 'unknown',
            'reason': 'catalogue_assurance_missing' if complete else 'catalogue_assurance_incomplete',
            'sources_used': [], 'oldest_checked_at': None, 'age_seconds': None}
        receipt = receipts.get(row['call_id'])
        if (row['status'] != 'ok' or not isinstance(receipt, dict)
                or receipt.get('call_id') != row['call_id'] or receipt.get('capability') != capability):
            result.append(unknown)
            continue
        at = receipt.get('finished_at')
        if type(at) not in (int, float) or not math.isfinite(at):
            result.append(unknown)
            continue
        if receipt.get('cached') or receipt.get('replayed'):
            result.append(dict(unknown, reason='catalogue_assurance_not_reobserved'))
            continue
        try:
            classified = receipt.get('classification')
            if not isinstance(classified, dict) or classified.get('state') not in ('verified', 'stale', 'unknown'):
                raise ValueError('Invalid catalogue classification')
        except Exception:
            result.append(unknown)
            continue
        result.append(dict(classified, call_id=row['call_id']))
    return tuple(result)
