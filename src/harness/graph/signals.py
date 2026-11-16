"""Versioned, application-neutral facts supplied by trusted connectors.

The signal is opt-in on graph v1 objects. It describes public observations, not
adapter credentials or an executable instruction. A recorded live-origin sample
does not establish that a later read is live.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import math
import re
from urllib.parse import parse_qsl, urlsplit


SIGNAL_KEY = 'urn:harness:signal:1'
SIGNAL_VERSION = 1
EXECUTION_STATES = frozenset({'running', 'stopped', 'disabled', 'invalid', 'unknown',
    'starting', 'stopping', 'paused', 'queued', 'completed', 'failed', 'cancelled', 'waiting'})
VALIDATION_STATES = frozenset({'valid', 'invalid', 'unknown', 'validating', 'disabled'})
_SECRET_NAME = re.compile(r'(?i)(password|passwd|secret|credential|authorization|'
    r'(?:api|access|refresh|private)[_. -]?key|(?:api|access|refresh|bearer)[_. -]?token|'
    r'(?:^|[ ._/-])(?:token|dsn|pwd|cookies?)$|session[_. -]?cookie|'
    r'connection[_. -]?(?:string|url))')
# Start only at the boundary of a maximal URI-scheme character run. Without
# this boundary, a long SQL identifier is retried at every character, producing
# quadratic work before each failed ://. Detection deliberately includes an
# invalid digit/punctuation prefix: --https://user:password@host must still be
# treated as credential material rather than slipping past the boundary.
_SCHEME_RUN = r'(?<![A-Za-z0-9+.-])[A-Za-z0-9+.-]+://'
_CREDENTIAL_URL = re.compile(_SCHEME_RUN + r'[^\s/@]+@')
_URL = re.compile(_SCHEME_RUN + r'''[^\s"'<>]+''')
_BEARER = re.compile(r'(?i)\bbearer\s+\S+')
_QUERY_SECRETS = frozenset({'token', 'accesstoken', 'refreshtoken', 'apitoken', 'apikey',
    'secret', 'clientsecret', 'password', 'passwd', 'pwd', 'authorization', 'credential',
    'signature', 'sig', 'xamzcredential', 'xamzsignature', 'xgoogsignature'})


def _object(value, fields, required, path):
    if not isinstance(value, Mapping) or set(value) - set(fields) or set(required) - set(value):
        raise ValueError(f'{path} has unsupported or missing fields')
    return dict(value)


def _text(value, path, *, maximum=4096, empty=False):
    if (not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip())
            or any(ord(c) < 32 and c not in '\n\r\t' for c in value)):
        raise ValueError(f'{path} must be bounded text')
    if _CREDENTIAL_URL.search(value) or _BEARER.search(value):
        raise ValueError(f'{path} contains credential material')
    candidates = _URL.findall(value)
    if '?' in value and not any(c.isspace() for c in value):
        candidates.append(value)
    for candidate in candidates:
        try:
            query = parse_qsl(urlsplit(candidate).query, keep_blank_values=True)
        except ValueError as exc:
            raise ValueError(f'{path} contains an invalid public URL') from exc
        if any(re.sub(r'[^a-z0-9]', '', key.casefold()) in _QUERY_SECRETS and item
               for key, item in query):
            raise ValueError(f'{path} contains credential URL parameters')
    return value


def _json(value, path, depth=0):
    if depth > 8:
        raise ValueError(f'{path} exceeds the public signal nesting bound')
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, str):
        return _text(value, path, maximum=32768, empty=True)
    if isinstance(value, (list, tuple)) and len(value) <= 256:
        return [_json(v, path, depth + 1) for v in value]
    if isinstance(value, Mapping) and len(value) <= 256:
        result = {}
        for key, child in value.items():
            _text(key, path + '.key', maximum=256)
            if is_sensitive_field(key) and child not in (None, '[REDACTED]'):
                raise ValueError(f'{path} contains a non-redacted sensitive field')
            result[key] = _json(child, path, depth + 1)
        return result
    raise ValueError(f'{path} must contain bounded finite JSON data')


def _strings(value, path, *, limit=256):
    if not isinstance(value, (list, tuple)) or len(value) > limit:
        raise ValueError(f'{path} must be a bounded list')
    return [_text(item, path, maximum=4096) for item in value]


def _time(value, path):
    _text(value, path, maximum=64)
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')
    except (ValueError, OverflowError) as exc:
        raise ValueError(f'{path} must be an ISO timestamp with timezone') from exc


def validate_public_text(value, field='public text', *, maximum=4096, empty=False):
    """Shared bounded text validation for optional public graph attributes."""
    return _text(value, field, maximum=maximum, empty=empty)


def is_sensitive_field(name):
    """One credential-name policy for typed configuration and public observations."""
    return isinstance(name, str) and bool(_SECRET_NAME.search(name))


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def validate_signal(value):
    """Validate and copy the optional public signal without dropping fields."""
    signal = _object(value, {'version', 'operation', 'configuration', 'execution', 'coverage'},
                     {'version'}, 'signal')
    if type(signal['version']) is not int or signal['version'] != SIGNAL_VERSION:
        raise ValueError('Unsupported signal version')
    result = {'version': SIGNAL_VERSION}
    if 'operation' in signal:
        op = _object(signal['operation'], {'kind', 'implementation', 'enabled', 'validation'},
                     {'kind'}, 'signal.operation')
        kind = _text(op['kind'], 'signal.operation.kind', maximum=64)
        if not re.fullmatch(r'[a-z][a-z0-9_.-]*', kind):
            raise ValueError('signal.operation.kind must be a normalized identifier')
        record = {'kind': kind}
        if 'implementation' in op:
            record['implementation'] = _text(op['implementation'], 'signal.operation.implementation', maximum=512)
        if 'enabled' in op:
            if type(op['enabled']) is not bool:
                raise ValueError('signal.operation.enabled must be boolean')
            record['enabled'] = op['enabled']
        if 'validation' in op:
            validation = _object(op['validation'], {'status', 'messages'}, {'status'}, 'signal.operation.validation')
            if not isinstance(validation['status'], str) or validation['status'] not in VALIDATION_STATES:
                raise ValueError('Unsupported operation validation status')
            record['validation'] = {'status': validation['status']}
            if 'messages' in validation:
                record['validation']['messages'] = _strings(validation['messages'], 'signal.operation.validation.messages')
        result['operation'] = record
    if 'configuration' in signal:
        entries = signal['configuration']
        if not isinstance(entries, (list, tuple)) or len(entries) > 256:
            raise ValueError('signal.configuration must be a bounded list')
        configuration, names = [], set()
        for raw in entries:
            entry = _object(raw, {'name', 'value', 'kind', 'status'},
                            {'name', 'value', 'kind', 'status'}, 'signal.configuration entry')
            name = _text(entry['name'], 'signal.configuration.name', maximum=512)
            if name in names:
                raise ValueError('signal.configuration contains duplicate names')
            names.add(name)
            if not isinstance(entry['kind'], str) or entry['kind'] not in {'literal', 'expression', 'reference'}:
                raise ValueError('Unsupported configuration kind')
            if not isinstance(entry['status'], str) or entry['status'] not in {'observed', 'unresolved', 'redacted'}:
                raise ValueError('Unsupported configuration status')
            sensitive = is_sensitive_field(name)
            if sensitive and (entry['status'] != 'redacted' or entry['value'] not in (None, '[REDACTED]')):
                raise ValueError('Sensitive configuration must be redacted before ingestion')
            if entry['status'] == 'redacted' and entry['value'] not in (None, '[REDACTED]'):
                raise ValueError('Redacted configuration must not retain its value')
            configuration.append({**entry, 'name': name, 'value': _json(entry['value'], 'signal.configuration.value')})
        result['configuration'] = configuration
    if 'execution' in signal:
        execution = _object(signal['execution'], {'state', 'observed_at', 'origin', 'metrics', 'history'},
                            {'state', 'observed_at', 'origin'}, 'signal.execution')
        if (not isinstance(execution['state'], str) or execution['state'] not in EXECUTION_STATES
                or not isinstance(execution['origin'], str) or execution['origin'] not in {'live', 'artifact'}):
            raise ValueError('Unsupported execution state or origin')
        record = {'state': execution['state'], 'observed_at': _time(execution['observed_at'], 'signal.execution.observed_at'),
                  'origin': execution['origin']}
        if 'history' in execution:
            history = execution['history']
            if not isinstance(history, (list, tuple)) or len(history) > 128:
                raise ValueError('signal.execution.history must contain at most 128 recorded runs')
            records, run_ids = [], set()
            for raw in history:
                run = _object(raw, {'run_id', 'state', 'started_at', 'finished_at', 'metrics'},
                              {'run_id', 'state', 'started_at', 'finished_at'}, 'execution.history run')
                run_id = _text(run['run_id'], 'execution.history.run_id', maximum=256)
                if run_id in run_ids:
                    raise ValueError('Duplicate execution history run identity')
                run_ids.add(run_id)
                started = _time(run['started_at'], 'execution.history.started_at')
                finished = _time(run['finished_at'], 'execution.history.finished_at')
                if finished < started:
                    raise ValueError('Execution history finished before it started')
                if 'metrics' in run and (not isinstance(run['metrics'], (list, tuple)) or len(run['metrics']) > 32):
                    raise ValueError('Execution history runs allow at most 32 metrics')
                # Reuse the exact execution/metrics contract, without allowing
                # recursive histories or expanding arbitrary provider payloads.
                checked = validate_signal({'version': 1, 'execution': {
                    'state': run['state'], 'observed_at': finished, 'origin': execution['origin'],
                    **({'metrics': run['metrics']} if 'metrics' in run else {})}})['execution']
                records.append({'run_id': run_id, 'state': checked['state'], 'started_at': started,
                                'finished_at': finished, 'metrics': checked.get('metrics', [])})
            record['history'] = records
        if 'metrics' in execution:
            raw_metrics = execution['metrics']
            if not isinstance(raw_metrics, (list, tuple)) or len(raw_metrics) > 256:
                raise ValueError('signal.execution.metrics must be a bounded list')
            metrics, identities = [], set()
            for raw in raw_metrics:
                metric = _object(raw, {'name', 'value', 'unit', 'scope', 'period_seconds'},
                                 {'name', 'value', 'unit', 'scope'}, 'signal.execution.metric')
                name = _text(metric['name'], 'metric.name', maximum=128)
                unit = _text(metric['unit'], 'metric.unit', maximum=64)
                if not isinstance(metric['scope'], str) or metric['scope'] not in {'self', 'descendants'}:
                    raise ValueError('metric.scope must be self or descendants')
                value = metric['value']
                if value is not None and (not _finite(value) or value < 0):
                    raise ValueError('metric.value must be a nonnegative finite number or null')
                period = metric.get('period_seconds')
                if period is not None and (not _finite(period) or period <= 0):
                    raise ValueError('metric.period_seconds must be positive and finite')
                identity = (name, unit, metric['scope'], period)
                if identity in identities:
                    raise ValueError('Duplicate execution metric identity')
                identities.add(identity)
                metrics.append(dict(metric))
            record['metrics'] = metrics
        result['execution'] = record
    if 'coverage' in signal:
        coverage = _object(signal['coverage'], {'complete', 'omitted', 'unsupported'},
                           {'complete'}, 'signal.coverage')
        if type(coverage['complete']) is not bool:
            raise ValueError('signal.coverage.complete must be boolean')
        result['coverage'] = {'complete': coverage['complete']}
        for key in ('omitted', 'unsupported'):
            if key in coverage:
                result['coverage'][key] = _strings(coverage[key], 'signal.coverage.' + key)
    return result


def validate_expressions(value):
    """Preserve every source SQL property rather than choosing a single one."""
    if not isinstance(value, (list, tuple)) or len(value) > 256:
        raise ValueError('expressions must be a bounded list')
    result, identities = [], set()
    for raw in value:
        entry = _object(raw, {'language', 'expression', 'expression_sha256', 'name', 'source_ref', 'role'},
                        {'language', 'expression'}, 'expressions entry')
        language = _text(entry['language'], 'expression.language', maximum=64)
        expression = _text(entry['expression'], 'expression.text', maximum=1_000_000, empty=True)
        record = {'language': language, 'expression': expression}
        if 'role' in entry:
            if (not isinstance(entry['role'], str) or
                    entry['role'] not in {'result', 'precondition', 'postcondition', 'command', 'unknown'}):
                raise ValueError('Unsupported expression role')
            record['role'] = entry['role']
        if 'expression_sha256' in entry:
            digest = hashlib.sha256(expression.encode()).hexdigest()
            if entry['expression_sha256'] != digest:
                raise ValueError('expression_sha256 does not match the expression')
            record['expression_sha256'] = digest
        for name in ('name', 'source_ref'):
            if name in entry:
                record[name] = _text(entry[name], 'expression.' + name, maximum=4096)
        identity = (record.get('name'), record.get('source_ref'), language, expression)
        if identity in identities:
            raise ValueError('Duplicate expression identity')
        identities.add(identity)
        result.append(record)
    return result
