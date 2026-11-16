"""Pure, bounded observations over already recorded execution evidence.

No connector or ledger is opened here. Query receipts are built inside the
trusted parent process and preserve result cardinality separately from source
population. Historical prose and caller arguments never become measured facts.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timezone
from decimal import Decimal
import hashlib
import json
import math
import re

MAX_FACTS = 3000
MAX_ROWS = 1000
MAX_RECEIPT_BYTES = 262144
MAX_STRING = 8192
_FIELD = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,127}\Z')


def _json(value):
    if isinstance(value, (dict, list)):
        return value
    try:
        def unique(pairs):
            result = {}
            for key, item in pairs:
                if key in result:
                    raise ValueError('Duplicate key')
                result[key] = item
            return result
        return json.loads(value, object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (TypeError, ValueError, RecursionError):
        return None


def _scalar(value):
    if value is None or type(value) in (bool, int):
        return True, value
    if type(value) is float:
        return math.isfinite(value), value
    if isinstance(value, str):
        return len(value) <= MAX_STRING, value
    if isinstance(value, Decimal):
        text = str(value)
        return value.is_finite() and len(text) <= MAX_STRING, text
    if isinstance(value, (datetime, date, time)):
        return True, value.isoformat()
    return False, None


def _count(value):
    return type(value) is int and value >= 0


def _equal(left, right):
    try:
        return json.dumps(left, sort_keys=True, allow_nan=False, separators=(',', ':')) == json.dumps(
            right, sort_keys=True, allow_nan=False, separators=(',', ':'))
    except (ValueError, TypeError, RecursionError):
        return False


def _body(value):
    return {key: item for key, item in value.items()
            if key not in ('assessment_facts', 'assessment_facts_truncated')}


def sql_observation(source, sql, parameters, result, *, query_index=0, error_code=None):
    """Build a closed receipt of actual backend output, without SQL or parameters.

    Decimal/date values retain their exact public string representation. No
    numeric conversion or inference of business semantics is performed.
    """
    from harness.compat.query_broker import encode
    statement = hashlib.sha256(sql.encode()).hexdigest()
    parameter_hash = hashlib.sha256(json.dumps(encode(parameters), sort_keys=True,
        ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()).hexdigest()
    observation = {'schema_version': 1, 'kind': 'sql', 'query_index': query_index,
        'source': source, 'query_sha256': statement, 'parameters_sha256': parameter_hash,
        'facts': {}, 'coverage': {'returned_rows': None, 'total_result_rows': None,
            'source_population': None, 'truncated': None, 'receipt_truncated': False, 'read_snapshot': None},
        'checks': [], 'freshness': {'measurement_at': datetime.now(timezone.utc).isoformat()},
        'limits': ['sql_semantics_not_evaluated', 'source_population_unknown']}
    if error_code is not None:
        observation['execution_status'] = 'failed'
        observation['error_code'] = error_code
        return observation
    observation['execution_status'] = 'completed'
    columns, rows = result['columns'], result['rows']
    observation['coverage'].update(returned_rows=len(rows), total_result_rows=result.get('total'),
                                   truncated=result['truncated'])
    facts = observation['facts']
    facts['returned_rows'] = len(rows)
    if _count(result.get('total')):
        facts['total_result_rows'] = result['total']
    counts = Counter(columns)
    omitted = len(rows) > MAX_ROWS
    # Leave room for fixed envelope keys and UTF-8 JSON punctuation.
    budget = 2048
    for index, row in enumerate(rows[:MAX_ROWS]):
        if len(row) > 300:
            omitted = True
        for position, value in enumerate(row[:300]):
            valid, scalar = _scalar(value)
            if not valid:
                omitted = True
                continue
            names = [f'rows.{index}.columns.{position}']
            column = columns[position]
            if counts[column] == 1 and _FIELD.fullmatch(column):
                names.append(f'rows.{index}.{column}')
            for name in names:
                size = len(json.dumps({name: scalar}, ensure_ascii=False, allow_nan=False).encode()) + 2
                if len(facts) >= MAX_FACTS or budget + size > MAX_RECEIPT_BYTES:
                    omitted = True
                    break
                facts[name] = scalar
                budget += size
    observation['coverage']['receipt_truncated'] = omitted
    if omitted:
        observation['limits'].append('receipt_facts_omitted')
    return observation


def _terminal_evidence(call, result, evidence):
    """Select a concordant runtime result record, never a similarly shaped user field."""
    for item, value in evidence:
        if (item.get('source') == call['capability'] and isinstance(value, dict)
                and value.get('capability') == call['capability']
                and type(value.get('ok')) is bool and value['ok'] == result.get('ok')
                and _equal(value.get('data'), result.get('data')) and _equal(value.get('error'), result.get('error'))
                and type(value.get('cached')) is bool and value['cached'] == result.get('cached')
                and 'duration_seconds' in value):
            return item['id']
    return None


def _base(call, refs):
    return {'call_id': call['id'], 'capability': call['capability'], 'kind': 'unknown',
        'execution_status': call['status'], 'evidence_ids': refs, 'resources': [],
        'facts': {}, 'fact_evidence': {}, 'coverage': {'returned_rows': None, 'total_result_rows': None,
            'source_population': None, 'truncated': None, 'receipt_truncated': False, 'read_snapshot': None},
        'checks': [], 'freshness': {}, 'limits': [], 'scopes': [], 'cached': False, 'replayed': False}


def _facts(observation, value, evidence_id, prefix='', *, depth=0):
    """Flatten backend facts with bounded depth; never follow arbitrary object protocols."""
    if depth > 12 or len(observation['facts']) >= MAX_FACTS:
        observation['coverage']['receipt_truncated'] = True
        return
    good, scalar = _scalar(value)
    if good and prefix:
        observation['facts'][prefix] = scalar
        observation['fact_evidence'][prefix] = evidence_id
    elif isinstance(value, dict):
        for key, child in value.items():
            if len(observation['facts']) >= MAX_FACTS:
                observation['coverage']['receipt_truncated'] = True
                break
            if isinstance(key, str) and _FIELD.fullmatch(key):
                _facts(observation, child, evidence_id, f'{prefix}.{key}' if prefix else key, depth=depth + 1)
            else:
                observation['coverage']['receipt_truncated'] = True
    elif isinstance(value, list):
        for index, child in enumerate(value[:MAX_ROWS]):
            if len(observation['facts']) >= MAX_FACTS:
                observation['coverage']['receipt_truncated'] = True
                break
            _facts(observation, child, evidence_id, f'{prefix}.{index}', depth=depth + 1)
        if len(value) > MAX_ROWS:
            observation['coverage']['receipt_truncated'] = True
    else:
        observation['coverage']['receipt_truncated'] = True


def _result_evidence(call, result, owned):
    """Select only the exact, already recorded result body for this call."""
    terminal = _terminal_evidence(call, result, owned)
    for item, value in owned:
        if (item.get('source') == call['capability'] and isinstance(value, dict)
                and isinstance(result.get('data'), dict) and _equal(value, _body(result['data']))):
            return item['id']
    return terminal


def _table_facts(observation, block, evidence_id, prefix):
    """Retain positional cells and unique aliases without retyping SQL values."""
    columns, rows = block.get('columns'), block.get('rows')
    if (not isinstance(columns, list) or not all(isinstance(column, str) for column in columns)
            or not isinstance(rows, list)):
        observation['coverage']['receipt_truncated'] = True
        return False
    counts = Counter(columns)
    omitted = len(rows) > MAX_ROWS or len(columns) > 300
    for index, row in enumerate(rows[:MAX_ROWS]):
        if len(observation['facts']) >= MAX_FACTS:
            omitted = True
            break
        if not isinstance(row, (list, tuple)) or len(row) != len(columns):
            omitted = True
            continue
        for position, value in enumerate(row[:300]):
            if len(observation['facts']) >= MAX_FACTS:
                omitted = True
                break
            good, scalar = _scalar(value)
            if not good:
                omitted = True
                continue
            _facts(observation, scalar, evidence_id, f'{prefix}.rows.{index}.columns.{position}')
            column = columns[position]
            if counts[column] == 1 and _FIELD.fullmatch(column):
                _facts(observation, scalar, evidence_id, f'{prefix}.rows.{index}.{column}')
    _facts(observation, len(rows), evidence_id, prefix + '.returned_rows')
    if _count(block.get('total')):
        _facts(observation, block['total'], evidence_id, prefix + '.total_result_rows')
    if omitted:
        observation['coverage']['receipt_truncated'] = True
    return True


def _structured_result(observation, data, evidence_id):
    from harness.core.observations import claim_availability, result_observation_view

    view = result_observation_view(data)
    if view is None:
        return False
    family = view['family']
    sql_receipts_authoritative = (family == 'query' and observation['kind'] == 'sql'
        and any(scope.get('fact_prefix', '').startswith('queries.') for scope in observation['scopes']))
    kind = {'query': 'sql', 'quality': 'profile', 'search': 'metadata', 'document': 'artifact',
            'knowledge': 'knowledge', 'configuration': 'configuration', 'cost': 'configuration',
            'access': 'access', 'usage': 'usage', 'performance': 'performance',
            'assessment': 'assessment'}.get(family, 'unknown')
    availability = claim_availability(data)
    if data.get('format') == 'connector_measurement' and availability is not None:
        if availability['claims'].get('observation') is not True:
            kind = 'metadata'
    if data.get('format') == 'file_result':
        command = data.get('command')
        if command not in {'inspect', 'read', 'search', 'write', 'join', 'export'}:
            return False
        files = [item for item in data['source_files'] if isinstance(item, dict)
            and isinstance(item.get('sha256'), str) and re.fullmatch('[a-f0-9]{64}', item['sha256'])
            and item.get('resource') == 'urn:harness:file:sha256:' + item['sha256']]
        if command in {'inspect', 'read', 'search'} and not files:
            observation['limits'].append('file_snapshot_unestablished')
            return True
        observation['kind'] = 'document' if command in {'inspect', 'read', 'search'} else 'artifact'
        observation['resources'].extend(item['resource'] for item in files)
        meta = data['meta']
        # A whole-file count is explicit producer metadata; returned rows alone
        # are never reinterpreted as the source population.
        for key in ('rows_total', 'rows_returned', 'columns_total', 'rows_exported', 'truncated'):
            if key in meta:
                _facts(observation, meta[key], evidence_id, 'meta.' + key)
        payload = data['data']
        headers = payload.get('headers', payload.get('columns'))
        if command in {'read', 'search'} and isinstance(headers, list) and isinstance(payload.get('rows'), list):
            _table_facts(observation, {'columns': headers, 'rows': payload['rows'],
                'total': meta.get('rows_total'), 'truncated': meta.get('truncated')}, evidence_id, 'data')
        observation['coverage'].update(returned_rows=meta.get('rows_returned'),
            source_population=meta.get('rows_total') if _count(meta.get('rows_total')) else None,
            truncated=meta.get('truncated') if type(meta.get('truncated')) is bool else None)
        observation['limits'].append('file_snapshot_only')
        return True
    observation['kind'] = kind
    payload = view['payload']
    if (not sql_receipts_authoritative and isinstance(payload, dict)
            and (view['executed'] or kind not in {'sql', 'profile', 'usage', 'performance'})):
        prefix = 'measurements' if data.get('format') == 'connector_measurement' else 'data'
        _facts(observation, payload, evidence_id, prefix)
    if not view['executed'] and kind in {'sql', 'profile', 'usage', 'performance'}:
        observation['limits'].append('source_measurement_not_executed')
    for resource in view['resources'] if isinstance(view['resources'], list) else []:
        if isinstance(resource, str):
            observation['resources'].append(resource)
    state = view['source_state']
    if isinstance(state, dict):
        if isinstance(state.get('read_snapshot'), str):
            observation['coverage']['read_snapshot'] = state['read_snapshot']
        if (view['executed'] and kind in {'sql', 'profile', 'usage', 'performance'}
                and isinstance(state.get('observed_at'), str)):
            observation['freshness']['measurement_at'] = state['observed_at']
    coverage = view['coverage']
    if isinstance(coverage, dict) and not sql_receipts_authoritative:
        for key in observation['coverage']:
            if key in coverage:
                observation['coverage'][key] = coverage[key]
    # SQL broker observations already carry the positional cells, exact query
    # cardinality and per-query failures. A second projection of the same blocks
    # must neither count another query nor replace known coverage with unknowns.
    blocks = [] if sql_receipts_authoritative else view['blocks']
    for index, block in enumerate(blocks[:1000]):
        if not isinstance(block, dict):
            observation['coverage']['receipt_truncated'] = True
            continue
        prefix = f'blocks.{index}'
        status = block.get('status', 'completed' if data.get('format') == 'connector_measurement' else None)
        completed = status == 'completed'
        if completed:
            _table_facts(observation, block, evidence_id, prefix)
        block_coverage = {'returned_rows': len(block.get('rows', [])) if isinstance(block.get('rows'), list) else None,
            'total_result_rows': block.get('total') if _count(block.get('total')) else None,
            'source_population': None, 'truncated': block.get('truncated') if type(block.get('truncated')) is bool else None,
            'receipt_truncated': observation['coverage']['receipt_truncated'],
            'read_snapshot': state.get('read_snapshot') if isinstance(state, dict) else None}
        observation['scopes'].append({'fact_prefix': prefix + '.',
            'execution_status': 'completed' if completed else 'failed', 'coverage': block_coverage,
            'freshness': dict(observation['freshness']), 'limits': ['source_population_unknown']})
    if len(blocks) > 1000:
        observation['coverage']['receipt_truncated'] = True
    if view['limitations']:
        observation['limits'].append('producer_reported_limits')
    return True


def _relation_query_receipt(value, result_data, *, query_index):
    """Validate an execution receipt against the concordant result snapshot.

    These receipts contain execution cardinality, not the queried business cells.
    Exact cells and measured dimensions come from the verified terminal result.
    SQL and bind hashes stay private; no SQL parsing or query is performed here.
    """
    if (not isinstance(value, dict) or set(value) != {'sql', 'parameters_hash', 'returned_rows', 'truncated', 'read_snapshot'}
            or not isinstance(value['sql'], str) or not value['sql']
            or not isinstance(value['parameters_hash'], str) or not re.fullmatch('[a-f0-9]{64}', value['parameters_hash'])
            or not _count(value['returned_rows']) or type(value['truncated']) is not bool
            or not isinstance(value['read_snapshot'], str) or not re.fullmatch('[a-f0-9]{32}', value['read_snapshot'])):
        return None
    if result_data.get('format') not in {'connector_measurement', 'versioned_relation'}:
        return None
    state = result_data.get('source_state')
    snapshot = state.get('read_snapshot') if isinstance(state, dict) else None
    snapshot = result_data.get('read_snapshot', snapshot)
    if snapshot != value['read_snapshot']:
        return None
    return {'schema_version': 1, 'kind': 'sql', 'query_index': query_index,
        'execution_status': 'completed', 'facts': {'returned_rows': value['returned_rows']},
        'coverage': {'returned_rows': value['returned_rows'], 'total_result_rows': None,
            'source_population': None, 'truncated': value['truncated'], 'receipt_truncated': False,
            'read_snapshot': value['read_snapshot']}, 'freshness': {},
        'limits': ['sql_semantics_not_evaluated', 'source_population_unknown']}


def _typed_result(observation, data, evidence_id, capability):
    """Only known backend result contracts are interpreted; legacy text is opaque."""
    name = capability.removeprefix('legacy.')
    form = data.get('format')
    if _structured_result(observation, data, evidence_id):
        return
    if capability == 'data.query':
        observation['kind'] = 'sql'
        columns, rows = data.get('columns'), data.get('rows')
        if isinstance(columns, list) and isinstance(rows, list):
            for index, row in enumerate(rows[:MAX_ROWS]):
                if not isinstance(row, list):
                    observation['coverage']['receipt_truncated'] = True
                    continue
                if len(row) > 300:
                    observation['coverage']['receipt_truncated'] = True
                for position, value in enumerate(row[:300]):
                    # A SQL cell is scalar; recursively flattening an unexpected
                    # container would invent field semantics absent from SQL.
                    valid, value = _scalar(value)
                    if not valid:
                        observation['coverage']['receipt_truncated'] = True
                        continue
                    _facts(observation, value, evidence_id, f'rows.{index}.columns.{position}')
                    column = columns[position] if position < len(columns) else None
                    if isinstance(column, str) and _FIELD.fullmatch(column) and columns.count(column) == 1:
                        _facts(observation, value, evidence_id, f'rows.{index}.{column}')
            observation['coverage'].update(returned_rows=len(rows),
                total_result_rows=len(rows) if data.get('truncated') is False else None,
                truncated=data.get('truncated'),
                receipt_truncated=observation['coverage']['receipt_truncated'] or len(rows) > MAX_ROWS)
        if isinstance(data.get('observed_at'), str):
            observation['freshness']['measurement_at'] = data['observed_at']
        observation['limits'].extend(['sql_semantics_not_evaluated', 'source_population_unknown'])
    elif capability == 'data.investigate' and isinstance(data.get('profile'), dict) and data['profile'].get('status') == 'measured':
        _typed_result(observation, data['profile'], evidence_id, 'data.profile')
    elif form == 'connector_profile' or capability == 'data.profile':
        observation['kind'] = 'profile'
        for key in ('row_count', 'non_null'):
            if key in data:
                _facts(observation, data[key], evidence_id, key)
        for metric in data.get('metrics', []):
            if isinstance(metric, dict) and isinstance(metric.get('column'), str) and _FIELD.fullmatch(metric['column']):
                _facts(observation, {key: metric[key] for key in ('non_null', 'nulls', 'completeness_pct', 'min_completeness')
                                    if key in metric}, evidence_id, 'metrics.' + metric['column'])
                threshold = metric.get('min_completeness')
                verdict = metric.get('verdict')
                status = {'pass': 'pass', 'fail': 'violation'}.get(verdict, 'unknown')
                reason = ('quality_threshold_not_configured' if threshold is None else
                          'empty_measured_population' if metric.get('completeness_pct') is None else
                          'recorded_completeness_verdict')
                observation['checks'].append({'name': 'completeness_' + metric['column'],
                    'status': status, 'reason': reason, 'required': threshold is not None,
                    'fact_prefix': 'metrics.' + metric['column'] + '.'})
            else:
                observation['coverage']['receipt_truncated'] = True
        total = data.get('row_count')
        if _count(total):
            observation['coverage'].update(source_population=total, truncated=False)
        if isinstance(data.get('observed_at'), str):
            observation['freshness']['measurement_at'] = data['observed_at']
        if isinstance(data.get('resource'), str):
            observation['resources'].append(data['resource'])
        observation['limits'].append('profile_dimensions_only')
    elif form == 'versioned_relation' and ('validations' in data or 'measurements' in data):
        observation['kind'] = 'relation'
        validations = data.get('validations', [data])
        if isinstance(validations, list):
            for index, validation in enumerate(validations[:100]):
                if not isinstance(validation, dict):
                    continue
                _facts(observation, validation.get('measurements', {}), evidence_id,
                       f'validation.{index}.measurements')
                status = validation.get('status')
                mapped = {'valid': 'pass', 'invalid': 'violation', 'incomplete': 'unknown'}.get(status, 'unknown')
                observation['checks'].append({'name': f'relation_validation_{index}', 'status': mapped,
                                              'reason': 'recorded_relation_validation'})
        for key in ('read_snapshot',):
            if isinstance(data.get(key), str):
                observation['coverage'][key] = data[key]
        if isinstance(data.get('resources'), list):
            observation['resources'].extend(x for x in data['resources'] if isinstance(x, str))
        if 'rows' in data:
            _facts(observation, data['rows'], evidence_id, 'rows')
            observation['coverage'].update(returned_rows=len(data['rows']) if isinstance(data['rows'], list) else None,
                                            truncated=data.get('truncated'))
    elif (form in ('canonical_graph', 'canonical_metadata') or name in ('describe_schema', 'etl_lineage', 'etl_impact')
          or capability in ('data.graph', 'data.lineage', 'data.search', 'data.snapshots', 'data.investigate',
                            'data.refresh', 'data.ingest', 'catalog.refresh', 'catalog.status')):
        observation['kind'] = 'metadata'
        for key in ('total', 'table_count', 'column_count', 'node_count', 'edge_count', 'truncated',
                    'scan_truncated', 'depth_limited', 'tables_truncated', 'columns_truncated'):
            if key in data:
                _facts(observation, data[key], evidence_id, key)
        limits = data.get('limitations', [])
        if limits:
            observation['limits'].append('metadata_coverage_limits')
        known_flags = [data[key] for key in ('truncated', 'scan_truncated', 'depth_limited',
                                            'tables_truncated', 'columns_truncated') if type(data.get(key)) is bool]
        observation['coverage']['truncated'] = any(known_flags) if known_flags else None
        dates = []
        for table in data.get('tables', []):
            if isinstance(table, dict) and isinstance(table.get('columns_observed_at'), str):
                dates.append(table['columns_observed_at'])
        if isinstance(data.get('columns_observed_at'), str):
            dates.append(data['columns_observed_at'])
        for value in data.get('graph_observations', {}).values() if isinstance(data.get('graph_observations'), dict) else ():
            if isinstance(value, dict) and isinstance(value.get('observed_at'), str):
                dates.append(value['observed_at'])
        parsed = []
        for value in dates:
            try:
                point = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if point.utcoffset() is not None:
                    parsed.append((point.timestamp(), value))
            except (ValueError, OverflowError, OSError):
                observation['limits'].append('metadata_timestamp_invalid')
        if parsed:
            observation['freshness']['catalog_observed_at'] = min(parsed)[1]
    elif name in ('doc_add', 'doc_confirm', 'doc_delete', 'km_add', 'km_delete') or capability in (
            'data.annotate', 'data.confirm', 'data.relate', 'data.threshold'):
        observation['kind'] = 'knowledge'
        # A successful modifying result is an execution receipt, not an invented
        # proof of consent or business truth. Authorization is owned by runtime.
        if observation['execution_status'] == 'completed':
            _facts(observation, True, evidence_id, 'operation_completed')
    elif name in ('file_write', 'file_join', 'export_query_to_file', 'document.render'):
        observation['kind'] = 'artifact'
        for key in ('sha256', 'bytes', 'row_count', 'truncated', 'created', 'replaced'):
            if key in data:
                _facts(observation, data[key], evidence_id, key)
    elif form == 'legacy_text':
        observation['limits'].append('historical_text_not_interpreted')


def collect_observations(snapshot):
    """Return bounded observations without IO, source calls or caller-supplied facts."""
    observations, limits = [], []
    evidence_map = {}
    for item in snapshot.get('evidence', []):
        raw = item.get('data')
        if not isinstance(raw, str) or hashlib.sha256(raw.encode()).hexdigest() != item.get('sha256'):
            continue
        data = _json(raw)
        if data is not None:
            evidence_map[item.get('id')] = (item, data)
    calls = {item['id']: item for item in [*snapshot.get('calls', []), *snapshot.get('related_calls', [])]}
    for call in snapshot.get('calls', []):
        result = _json(call.get('result'))
        refs = result.get('evidence_ids', []) if isinstance(result, dict) else []
        refs = refs if isinstance(refs, list) else []
        owned = [evidence_map[ref] for ref in refs if isinstance(ref, str) and ref in evidence_map
                 and evidence_map[ref][0].get('call_id') == call['id']
                 and evidence_map[ref][0].get('run_id') == call['run_id']]
        if isinstance(result, dict) and result.get('cached') is True:
            for ref in refs:
                if not isinstance(ref, str) or ref not in evidence_map:
                    continue
                item, value = evidence_map[ref]
                original = calls.get(item.get('call_id'))
                previous = _json(original.get('result')) if original else None
                if (original and isinstance(previous, dict) and previous.get('ok') is True
                        and original['capability'] == call['capability']
                        and _equal(_json(original['arguments']), _json(call['arguments']))
                        and _equal(previous.get('data'), result.get('data')) and (item, value) not in owned):
                    owned.append((item, value))
        observation = _base(call, [item['id'] for item, _ in owned])
        terminal = _result_evidence(call, result, owned) if isinstance(result, dict) else None
        if isinstance(result, dict):
            observation['cached'] = result.get('cached') is True
            observation['replayed'] = result.get('replayed') is True
        relation_index = 0
        for item, value in owned:
            if item.get('source') == 'relation.query':
                value = (_relation_query_receipt(value, result.get('data', {}), query_index=relation_index)
                    if terminal is not None and isinstance(result, dict) and isinstance(result.get('data'), dict) else None)
                if value is None:
                    observation['limits'].append('invalid_relation_query_receipt')
                    continue
                relation_index += 1
            if (item.get('source') != 'assessment.observation' or not isinstance(value, dict)
                    or type(value.get('schema_version')) is not int or value['schema_version'] != 1
                    or value.get('kind') != 'sql'):
                if item.get('source') != 'relation.query' or value is None:
                    continue
            observation['kind'] = 'sql'
            index = value.get('query_index')
            if type(index) is not int or not 0 <= index <= 10000:
                observation['limits'].append('invalid_query_receipt')
                continue
            prefix = f'queries.{index}'
            omitted = False
            for name, fact in value.get('facts', {}).items():
                good, scalar = _scalar(fact)
                if isinstance(name, str) and len(name) <= 240 and good:
                    path = prefix + '.' + name
                    _facts(observation, scalar, item['id'], path)
                    omitted = omitted or path not in observation['facts']
                else:
                    omitted = True
            if isinstance(value.get('source'), str):
                observation['resources'].append('source:' + value['source'])
            coverage = value.get('coverage', {})
            if isinstance(coverage, dict):
                coverage = dict(coverage)
                if omitted:
                    coverage['receipt_truncated'] = True
                # Each query has its own snapshot. Never add result counts of
                # heterogeneous queries or reinterpret them as a source population.
                previous_omission = observation['coverage']['receipt_truncated'] is True
                for key in observation['coverage']:
                    observation['coverage'][key] = coverage.get(key)
                if previous_omission:
                    observation['coverage']['receipt_truncated'] = True
                observation['scopes'].append({'fact_prefix': prefix + '.',
                    'execution_status': value.get('execution_status', 'failed'), 'coverage': dict(coverage),
                    'freshness': dict(value.get('freshness', {})), 'limits': list(value.get('limits', []))})
            for key, date_value in value.get('freshness', {}).items():
                if key in ('catalog_observed_at', 'etl_generated_at', 'measurement_at', 'business_as_of') and isinstance(date_value, str):
                    observation['freshness'][key] = date_value
            observation['limits'].extend(code for code in value.get('limits', [])
                                         if isinstance(code, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,127}', code))
        if isinstance(result, dict):
            if terminal is not None and isinstance(result.get('data'), dict):
                _typed_result(observation, result['data'], terminal, call['capability'])
                if observation['kind']=='metadata':
                    from harness.data.catalog_freshness import classify_catalog_call
                    observation['catalog_freshness']=classify_catalog_call(call)
        if observation['kind'] == 'sql':
            if len(observation['scopes']) > 1:
                def union_flag(name):
                    flags = [scope['coverage'].get(name) for scope in observation['scopes']]
                    return True if any(value is True for value in flags) else False if all(value is False for value in flags) else None
                observation['coverage'].update(returned_rows=None, total_result_rows=None, source_population=None,
                    read_snapshot=None, truncated=union_flag('truncated'),
                    receipt_truncated=observation['coverage']['receipt_truncated'] is True or union_flag('receipt_truncated'))
                observation['limits'].append('independent_query_snapshots')
            observation['scopes'].sort(key=lambda item: item['fact_prefix'])
        if observation['kind'] in ('knowledge', 'artifact'):
            authorization = next(((item, value) for item, value in owned
                if item.get('source') == 'action.authorization' and isinstance(value, dict)
                and type(value.get('schema_version')) is int and value['schema_version'] == 1), None)
            authority_check = ('policy_authorized', 'server_policy_authorization') if (
                authorization and authorization[1].get('policy_authorized') is True) else (
                'consent_bound', 'human_authorization')
            for field, name in (authority_check, ('idempotency_reserved', 'mutation_idempotency')):
                value = authorization[1].get(field) if authorization else None
                known = type(value) is bool
                observation['checks'].append({'name': name, 'status': 'pass' if known and value else 'unknown',
                    'reason': 'authorization_receipt_verified' if known and value else 'authorization_not_established'})
                if known:
                    _facts(observation, value, authorization[0]['id'], 'authorization.' + field)
        observation['resources'] = sorted(set(observation['resources']))[:100]
        observation['limits'] = sorted(set(observation['limits']))
        observations.append(observation)
    if snapshot.get('truncated'):
        limits.append('snapshot_truncated')
    return {'schema_version': 1, 'observations': observations, 'limits': limits}


def fact_references(result, context):
    """Expose existing fact references before assessment, without invented proof.

    Called by the trusted runtime after the handler. Only already recorded body
    and SQL observations are considered. Cached result metadata stays unchanged.
    """
    if (result.data is not None and not isinstance(result.data, dict)) or result.cached or result.replayed:
        return {}
    raw = result.to_dict()
    raw.update(run_id=context.run_id, call_id=context.call_id)
    evidence = []
    for identifier in dict.fromkeys([*context.evidence_ids, *result.evidence_ids]):
        try:
            item = context.store.get_evidence(identifier)
        except (KeyError, ValueError):
            continue
        if item.get('call_id') != context.call_id or item.get('run_id') != context.run_id:
            continue
        encoded = json.dumps(item['data'], sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if hashlib.sha256(encoded.encode()).hexdigest() != item.get('sha256'):
            continue
        evidence.append({**item, 'data': encoded})
    call = {'id': context.call_id, 'run_id': context.run_id, 'capability': context.capability,
            'status': 'completed' if result.ok else 'failed', 'arguments': '{}', 'result': raw}
    observed = collect_observations({'calls': [call], 'evidence': evidence})['observations'][0]
    entries = []
    for name, value in observed['facts'].items():
        eid = observed['fact_evidence'].get(name)
        if not eid:
            continue
        kind = ('null' if value is None else 'boolean' if type(value) is bool else 'integer' if type(value) is int
                else 'number' if type(value) is float else 'string')
        entries.append({'evidence_id': eid, 'fact': name, 'type': kind})
    return {'assessment_facts': entries[:200], 'assessment_facts_truncated': len(entries) > 200} if entries else {}
