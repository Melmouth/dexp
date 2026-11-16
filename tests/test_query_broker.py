"""Registered connectors and isolated file services preserve typed bounded results."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import csv
import datetime
import decimal
import json
from pathlib import Path
import socket
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from harness.access import SourceAccessPolicy
from harness.app import create_app
from harness.compat import LegacyBridge
from harness.compat.query_broker import (QueryClient, QueryDispatcher, QueryFailure,
                                         decode, encode, receive, send, serve)
from harness.config import Config
from harness.core import ActionContext
from harness.connectors import default_registry
from harness.data.service import DataService
from harness.data.sources import Source


class CustomQuery:
    api_version = 1
    capabilities = frozenset({'discover', 'query'})
    query_dialect = 'postgres'

    def __init__(self, name='business', callback=None):
        self.name, self.callback, self.calls = name, callback, []

    def discover(self):
        raise AssertionError('Queries must not trigger discovery')

    def query(self, sql, parameters=(), limit=100):
        self.calls.append((sql, parameters, limit))
        return self.callback(sql, parameters, limit) if self.callback else {
            'columns': ['amount', 'date', 'elapsed', 'payload'],
            'rows': [[decimal.Decimal('123456789.123456789'), datetime.date(2026, 11, 3),
                      datetime.timedelta(hours=36), b'\x00\xff']], 'truncated': False}


def test_custom_backend_sql_dialect_comes_from_its_trusted_port_before_query(tmp_path):
    from harness.connectors import MetadataContract
    connector = CustomQuery(callback=lambda *args: {'columns': ['update'], 'rows': [[42]], 'truncated': False})
    connector.metadata_contract = MetadataContract('live', 'sqlite')
    connector.query_dialect = 'sqlite'
    service = DataService(tmp_path / 'state', connectors=[connector])
    dispatcher = QueryDispatcher(service)
    request = {'source': 'business', 'sql': 'SELECT [update] FROM records', 'parameters': [],
               'max_rows': 1, 'include_total': False}
    assert dispatcher.execute(request)['rows'] == [[42]]
    assert not hasattr(connector, 'source') and len(connector.calls) == 1
    connector.query_dialect = 'postgres'
    with pytest.raises(QueryFailure):
        dispatcher.execute(request)
    assert len(connector.calls) == 1
    connector.metadata_contract = MetadataContract('live')
    connector.query_dialect = None
    with pytest.raises(QueryFailure) as absent:
        dispatcher.execute(request)
    assert absent.value.code == 'query_operation_unsupported' and len(connector.calls) == 1
    connector.query_dialect = 'unqualified-dialect'
    with pytest.raises(QueryFailure):
        dispatcher.execute(request)
    assert len(connector.calls) == 1


@pytest.mark.parametrize('driver', ['sqlite', 'postgres'])
def test_legacy_backend_explicit_source_dialect_remains_supported_without_modern_ports(tmp_path, driver):
    from harness.connectors.contracts import metadata_contract
    connector = CustomQuery(callback=lambda *args: {'columns': ['one'], 'rows': [[1]], 'truncated': False})
    connector.query_dialect = None
    connector.source = SimpleNamespace(driver=driver)
    service = DataService(tmp_path / 'state', connectors=[connector])
    descriptor = metadata_contract(connector)
    assert descriptor.dialect == driver and descriptor.origin == 'unspecified'
    statement = 'SELECT [update] FROM records' if driver == 'sqlite' else 'SELECT 1 AS one'
    request = {'source': 'business', 'sql': statement, 'parameters': [], 'max_rows': 1, 'include_total': False}
    dispatcher = QueryDispatcher(service)
    assert dispatcher.execute(request)['rows'] == [[1]]
    assert len(connector.calls) == 1
    # An explicit unsupported modern port is not replaced by the legacy one.
    connector.query_dialect = 'unknown-dialect'
    with pytest.raises(QueryFailure):
        dispatcher.execute(request)
    assert len(connector.calls) == 1


@pytest.mark.parametrize('driver', [None, 'unknown-dialect', 'mysql'])
def test_legacy_backend_unknown_or_absent_source_dialect_fails_before_query(tmp_path, driver):
    connector = CustomQuery()
    connector.query_dialect = None
    connector.source = SimpleNamespace(driver=driver)
    service = DataService(tmp_path / 'state', connectors=[connector])
    request = {'source': 'business', 'sql': 'SELECT 1', 'parameters': [], 'max_rows': 1, 'include_total': False}
    with pytest.raises(QueryFailure) as failure:
        QueryDispatcher(service).execute(request)
    assert failure.value.code == 'query_operation_unsupported' and connector.calls == []


def test_explicit_dialect_ports_take_priority_over_legacy_driver_and_keep_conflicts_visible(tmp_path):
    from harness.connectors import MetadataContract
    connector = CustomQuery(callback=lambda *args: {'columns': ['one'], 'rows': [[1]], 'truncated': False})
    connector.source = SimpleNamespace(driver='postgres')
    connector.metadata_contract = MetadataContract('artifact', 'sqlite')
    connector.query_dialect = 'sqlite'
    service = DataService(tmp_path / 'state', connectors=[connector])
    request = {'source': 'business', 'sql': 'SELECT [update] FROM records', 'parameters': [],
               'max_rows': 1, 'include_total': False}
    dispatcher = QueryDispatcher(service)
    assert dispatcher.execute(request)['rows'] == [[1]]
    connector.query_dialect = 'postgres'
    with pytest.raises(QueryFailure) as failure:
        dispatcher.execute(request)
    assert failure.value.code == 'query_operation_unsupported' and len(connector.calls) == 1


def app(tmp_path, connector=None):
    registry = default_registry()
    if connector is None:
        db = tmp_path / 'source.sqlite'
        with sqlite3.connect(db) as connection:
            connection.execute('CREATE TABLE measurements(id INTEGER PRIMARY KEY, label TEXT)')
            connection.executemany('INSERT INTO measurements VALUES(?,?)', ((i, 'supplier % ' + str(i)) for i in range(12001)))
        settings = {'driver': 'sqlite', 'location': str(db)}
    else:
        registry.register('fixture', lambda *args: connector)
        settings = {'driver': 'fixture'}
    return create_app(Config(tmp_path, tmp_path / 'state', grants=('read', 'legacy', 'legacy.write'),
                             compatibility=True, sources={'business': settings}), connector_registry=registry)


def approved_export(runtime, name, arguments, *, idempotency_key, run_id=None):
    """The fixture operator explicitly requests each concrete export through the real consent API."""
    context = ActionContext('fixture-operator', 'query-broker-export-test')
    runtime.authorize_action(name, arguments, action_context=context,
                             idempotency_key=idempotency_key, approved_by='fixture-operator')
    return runtime.call(name, arguments, run_id=run_id, idempotency_key=idempotency_key, action_context=context)


def test_codec_roundtrip_preserves_native_values_and_does_not_interpret_json_maps():
    original = {'values': [decimal.Decimal('123456789.123456789'), datetime.datetime(2026, 11, 3, 4, 5, tzinfo=datetime.timezone.utc),
                           datetime.date(2026, 11, 3), datetime.time(4, 5, 6), datetime.timedelta(days=-1, seconds=2),
                           b'\x00\xff', {'t': 'decimal', 'v': 'this is ordinary JSON'}, None, True, 7.25]}
    assert decode(json.loads(json.dumps(encode(original)))) == original
    with pytest.raises(QueryFailure):
        decode({'t': 'pickle', 'v': 'untrusted'})
    with pytest.raises(QueryFailure):
        encode(object())
    left, right = socket.socketpair()
    try:
        send(left, original)
        assert receive(right) == original
        with pytest.raises(QueryFailure, match='budget'):
            send(left, 'x' * 1000, maximum=100)
    finally:
        left.close()
        right.close()
    class Counter:
        def __init__(self):
            self.sent = []
        def sendall(self, payload):
            self.sent.append(len(payload))
    counter = Counter()
    send(counter, [[1, 2, 3]] * 10000)
    assert len(counter.sent) == 2
    counter = Counter()
    with pytest.raises(QueryFailure):
        send(counter, [[1, 2, 3]] * 10000, maximum=1000)
    assert counter.sent == []


def test_real_sqlite_workers_support_query_default_batch_and_large_export(tmp_path):
    runtime = app(tmp_path)
    try:
        run = runtime.create_run()
        query = runtime.call('legacy.execute_sql', {'sql': "SELECT id FROM measurements WHERE label LIKE '%supplier%' ORDER BY id LIMIT 2"}, run_id=run)
        assert query.ok and query.data['blocks'][0]['rows'] == [[0], [1]], query.to_dict()
        batch = runtime.call('legacy.execute_sql_batch', {'queries': [
            {'label': 'first', 'db': 'business', 'sql': 'SELECT 11 AS value'},
            {'label': 'second', 'sql': 'SELECT 22 AS value'}]}, run_id=run)
        assert batch.ok and [block['label'] for block in batch.data['blocks']] == ['first', 'second']
        exported = approved_export(runtime, 'legacy.export_query_to_file', {'sql': 'SELECT * FROM measurements ORDER BY id',
            'path': 'complete.csv', 'max_rows': 12001}, run_id=run, idempotency_key='full-export')
        assert exported.ok and 'truncated: false' in exported.data['text'], exported.to_dict()
        with (tmp_path / 'output/complete.csv').open() as stream:
            assert len(list(csv.reader(stream))) == 12002
        bounded = approved_export(runtime, 'legacy.export_query_to_file', {'sql': 'SELECT * FROM measurements ORDER BY id',
            'path': 'bounded.csv', 'max_rows': 12000}, run_id=run, idempotency_key='bounded-export')
        assert bounded.ok and 'truncated: true' in bounded.data['text']
        replay = approved_export(runtime, 'legacy.export_query_to_file', {'sql': 'SELECT * FROM measurements ORDER BY id',
            'path': 'complete.csv', 'max_rows': 12001}, run_id=run, idempotency_key='full-export')
        assert replay.ok and replay.replayed
        with sqlite3.connect(tmp_path / 'state/legacy/evidence.sqlite3') as db:
            calls = db.execute('SELECT tool, status FROM tool_call WHERE session_id=?', (run,)).fetchall()
        assert len(calls) == 4 and all(status == 'ok' for _, status in calls)
    finally:
        runtime.store.close()


def test_registered_custom_connector_receives_real_worker_queries_and_keeps_export_types(tmp_path):
    connector = CustomQuery()
    runtime = app(tmp_path, connector)
    try:
        query = runtime.call('legacy.execute_sql', {'db': 'business', 'sql': 'SELECT amount FROM source'})
        assert query.ok and query.data['blocks'][0]['rows'][0][0] == '123456789.123456789', query.to_dict()
        assert len(connector.calls) == 1
        result = approved_export(runtime, 'legacy.export_query_to_file', {'db': 'business', 'sql': 'SELECT amount FROM source',
            'path': 'amount.csv'}, idempotency_key='custom-export')
        assert result.ok, result.to_dict()
        with (tmp_path / 'output/amount.csv').open() as stream:
            data = list(csv.reader(stream))
        assert data[1][0] == '123456789.123456789' and data[1][1] == '2026-11-03'
    finally:
        runtime.store.close()


def test_unknown_truncated_total_is_explicit_and_still_permits_bounded_export(tmp_path):
    connector = CustomQuery(callback=lambda sql, params, limit: {'columns': ['n'], 'rows': [[1]], 'truncated': True})
    runtime = app(tmp_path, connector)
    try:
        result = runtime.call('legacy.execute_sql', {'db': 'business', 'sql': 'SELECT n FROM arbitrary'})
        assert not result.ok and result.error.code == 'query_total_unavailable', result.to_dict()
        result = approved_export(runtime, 'legacy.export_query_to_file', {'db': 'business', 'sql': 'SELECT n FROM arbitrary',
            'path': 'truncated.csv'}, idempotency_key='unknown-total-export')
        assert result.ok and 'truncated: true' in result.data['text']
    finally:
        runtime.store.close()


def test_private_query_authentication_sql_gate_and_cleanup(tmp_path):
    connector = CustomQuery()
    service = DataService(tmp_path / 'state', connectors=[connector])
    with serve(QueryDispatcher(service)) as endpoint:
        client = QueryClient(endpoint)
        assert client.query('business', 'SELECT 1')['total'] == 1
        bad = QueryClient({**endpoint, 'token': 'incorrect'})
        with pytest.raises(QueryFailure, match='private query channel'):
            bad.query('business', 'SELECT 1')
        with pytest.raises(QueryFailure):
            client.query('business', 'DELETE FROM source')
        assert len(connector.calls) == 1
        address = endpoint['address']
    if endpoint['family'] == 'unix':
        assert not Path(address).exists()


def test_private_query_client_preserves_typed_values_parameters_and_count(tmp_path):
    connector = CustomQuery()
    service = DataService(tmp_path / 'state', connectors=[connector])
    with serve(QueryDispatcher(service, 'business')) as endpoint:
        result = QueryClient(endpoint).query('business', 'SELECT 1', parameters={'param': 7})
        assert result['total'] == 1 and result['truncated'] is False
        assert result['rows'][0][0] == decimal.Decimal('123456789.123456789')
        assert connector.calls == [('SELECT 1', {'param': 7}, 500)]


def test_broker_holds_protected_source_lease_until_query_returns(tmp_path):
    entered, release = threading.Event(), threading.Event()
    def read(sql, params, limit):
        entered.set()
        assert release.wait(5)
        return {'columns': ['n'], 'rows': [[1]], 'truncated': False}
    policy = SourceAccessPolicy({'restricted': 'production'})
    service = DataService(tmp_path / 'state', connectors=[CustomQuery('restricted', read)], access_policy=policy)
    with serve(QueryDispatcher(service)) as endpoint:
        client = QueryClient(endpoint)
        with pytest.raises(QueryFailure) as rejected:
            client.query('restricted', 'SELECT 1')
        assert rejected.value.code == 'source_access_denied' and not entered.is_set()
        policy.activate('HERE BE DRAGONS')
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = pool.submit(client.query, 'restricted', 'SELECT 1')
            assert entered.wait(3)
            closing = pool.submit(policy.deactivate)
            assert not closing.done()
            release.set()
            assert result.result(timeout=3)['total'] == 1
            closing.result(timeout=3)
        assert not policy.active


def test_queries_stay_in_trusted_connector_without_starting_worker(tmp_path, monkeypatch):
    import subprocess
    runtime = app(tmp_path, CustomQuery())
    monkeypatch.setenv('CUSTOM_CONNECTOR_PRIVATE_TOKEN', 'private-connector-fixture')
    def forbidden(*args, **kwargs):
        raise AssertionError('Source query must not bootstrap an independent worker')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    try:
        result = runtime.call('legacy.execute_sql', {'db': 'business', 'sql': 'SELECT 1'})
        assert result.ok
        assert 'private-connector-fixture' not in json.dumps(result.to_dict())
    finally:
        runtime.store.close()


def test_source_timeout_is_classified_without_retry_or_other_executor(tmp_path):
    def timeout(sql, parameters, limit):
        raise TimeoutError('private source diagnostic')
    connector = CustomQuery(callback=timeout)
    service = DataService(tmp_path / 'state', connectors=[connector])
    bridge = LegacyBridge(tmp_path / 'workspace', data_service=service)
    result = bridge.call('execute_sql', {'db': 'business', 'sql': 'SELECT 1'})
    assert not result.ok and result.error.code == 'query_timeout'
    assert len(connector.calls) == 1
    assert 'private source diagnostic' not in json.dumps(result.to_dict())


def test_pg_typed_rows_keep_types_percent_literals_and_export_probe_without_network(monkeypatch):
    values = [(decimal.Decimal('123.456'), datetime.datetime(2026, 11, 3), b'bytes'),
              (decimal.Decimal('789.012'), datetime.datetime(2026, 11, 4), b'more')]
    executed, named = [], []
    class Cursor:
        description = [('amount',), ('observed',), ('bytes',)]
        rowcount = 2
        def __init__(self):
            self.remaining = list(values)
        def execute(self, *args):
            executed.append(args)
        def fetchmany(self, count):
            result, self.remaining = self.remaining[:count], self.remaining[count:]
            return result
    class Connection:
        def cursor(self, **kwargs):
            named.append(bool(kwargs.get('name')))
            return Cursor()
    @contextmanager
    def connection(source, timeout_seconds=15):
        assert timeout_seconds == 120
        yield Connection()
    monkeypatch.setattr(Source, 'connect', connection)
    source = Source('pg', 'postgres', 'PRIVATE_DSN_NAME')
    sql = "SELECT amount FROM t WHERE label LIKE '%supplier%'"
    result = source.query_rows(sql, max_rows=1)
    assert result == {'columns': ['amount', 'observed', 'bytes'], 'rows': values[:1], 'truncated': True, 'total': 2}
    exported = source.query_rows(sql, max_rows=2, include_total=False)
    assert not exported['truncated'] and exported['total'] == 2
    assert named == [False, True] and executed == [(sql,), (sql,)]


def test_unsupported_metadata_source_and_ambiguous_default_fail_without_source_io(tmp_path):
    class Metadata(CustomQuery):
        capabilities = frozenset({'discover'})
    service = DataService(tmp_path / 'state', connectors=[Metadata('metadata'), CustomQuery('one'), CustomQuery('two')])
    bridge = LegacyBridge(tmp_path / 'workspace', data_service=service)
    result = bridge.call('execute_sql', {'db': 'metadata', 'sql': 'SELECT 1'})
    assert not result.ok and result.error.code == 'query_unsupported', result.to_dict()
    result = bridge.call('execute_sql', {'sql': 'SELECT 1'})
    assert not result.ok and result.error.code == 'query_source_unknown', result.to_dict()
    assert all(not connector.calls for connector in service.connector_registry)


def test_mixed_pg_sqlite_profile_selects_resolved_pg_alias_before_adapter(tmp_path, monkeypatch):
    from harness.core import Failure, Result
    from harness.results.capture import Capture
    from harness.results import validate_tool_result
    database = tmp_path / 'local.sqlite'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE sample(n INTEGER)')
    service = DataService(tmp_path / 'state', [Source('warehouse', 'postgres', 'NO_NETWORK_DSN', 'silver'),
                                              Source('local', 'sqlite', str(database))])
    bridge = LegacyBridge(tmp_path / 'workspace', {'warehouse': 'NO_NETWORK_DSN'}, data_service=service)
    observed = []
    def worker(name, arguments, **kwargs):
        # The adapter boundary receives resolved arguments and resolves defaults in
        # _invoke; exercise that same pure resolution in this isolated double.
        resolved, _ = bridge._resolved_arguments(name, arguments)
        observed.append((name, resolved['db']))
        # Dispatch is the subject of this fixture. No source measurement is
        # fabricated merely to satisfy the adapter's output contract.
        captured = Capture(name, resolved)
        captured.failure('fixture_connector_selected', 'Source execution disabled in the dispatch fixture.',
                         unavailable=True)
        data = captured.result(text='', preprod_active=False)
        validate_tool_result(data, name)
        return Result(ok=False, data=data,
                      error=Failure('fixture_connector_selected', 'No network called.'))
    monkeypatch.setattr(bridge.measurements, 'call', worker)
    result = bridge.call('profile_table', {'schema': 'silver', 'table': 'supplier'})
    assert not result.ok and result.error.code == 'fixture_connector_selected', result.to_dict()
    assert observed == [('profile_table', 'warehouse')]
    assert result.data['status'] == 'unavailable' and result.data['meta']['executed'] is False


def test_batch_preserves_failure_and_does_not_retry_a_nontransient_source_error(tmp_path):
    def execute(sql, parameters, limit):
        if 'invalid' in sql:
            raise ValueError('PRIVATE_DIAGNOSTIC_MUST_NOT_LEAK')
        return {'columns': ['n'], 'rows': [[1]], 'truncated': False}
    connector = CustomQuery(callback=execute)
    runtime = app(tmp_path, connector)
    try:
        result = runtime.call('legacy.execute_sql_batch', {'db': 'business', 'queries': [
            {'sql': 'SELECT 1'}, {'sql': 'SELECT invalid'}, {'sql': 'SELECT 2'}]})
        assert not result.ok and result.error.code == 'query_execution_failed', result.to_dict()
        assert len(connector.calls) == 3
        assert 'PRIVATE_DIAGNOSTIC' not in json.dumps(result.to_dict())
    finally:
        runtime.store.close()


def test_typed_postgres_retries_only_connection_failures_within_deadline(monkeypatch):
    import psycopg2
    from harness.data import sources
    source = Source('pg', 'postgres', 'NO_NETWORK_DSN')
    attempts, delays = [], []
    expected = {'columns': ['n'], 'rows': [(1,)], 'truncated': False, 'total': 1}
    class ConnectionLost(psycopg2.OperationalError):
        @property
        def pgcode(self):
            return '08006'
    def transient(self, *args):
        attempts.append(args)
        if len(attempts) == 1:
            raise RuntimeError('connection unavailable') from psycopg2.OperationalError('connection refused: private connection detail')
        if len(attempts) == 2:
            raise ConnectionLost('private detail')
        return expected
    monkeypatch.setattr(Source, '_query_rows_once', transient)
    monkeypatch.setattr(sources.time, 'sleep', delays.append)
    assert source.query_rows('SELECT 1') == expected
    assert len(attempts) == 3 and delays == [0.5, 1.0]
    assert all(1 <= args[3] <= 120 for args in attempts)

    class Cancelled(psycopg2.OperationalError):
        @property
        def pgcode(self):
            return '57014'
    class Authentication(psycopg2.OperationalError):
        @property
        def pgcode(self):
            return '28P01'
    for error in (Cancelled('cancelled'), psycopg2.ProgrammingError('bad SQL'),
                  Authentication('invalid password'), psycopg2.OperationalError('password authentication failed')):
        attempts.clear()
        delays.clear()
        def permanent(self, *args):
            attempts.append(args)
            raise error
        monkeypatch.setattr(Source, '_query_rows_once', permanent)
        with pytest.raises(type(error)):
            source.query_rows('SELECT 1')
        assert len(attempts) == 1 and delays == []

    attempts.clear()
    monkeypatch.setattr(Source, '_query_rows_once', transient)
    clock = iter([0, 0, 1])
    monkeypatch.setattr(sources.time, 'monotonic', lambda: next(clock))
    with pytest.raises(RuntimeError):
        source.query_rows('SELECT 1', timeout_seconds=1)
    assert len(attempts) == 1 and delays == []
