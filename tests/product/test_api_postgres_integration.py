"""Opt-in real PostgreSQL + separate API/worker + loopback provider recipe.

The administrator supplies HARNESS_PERSISTENCE_TEST_DSN. This test never starts
a database or contacts a paid model, and uses an isolated relational namespace.
"""
from dataclasses import asdict, replace
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

from cryptography.fernet import Fernet
import httpx
import pytest

from harness.persistence import PersistenceSettings, connect, migration_context
from harness.product.api_connections import APIConnection
from harness.product.app import create_product_app
from harness.product.auth import user_identifier
from harness.product.config import Workspace
from harness.product.providers import ProviderManager
from backend_test import env as env, signing as signing, headers
from test_api_engine import response


pytestmark = pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
                               reason='Explicit isolated PostgreSQL test connection is required')


def listener():
    value = socket.socket()
    value.bind(('127.0.0.1', 0))
    value.listen()
    return value


def wait_events(client, sid, predicate, *, timeout=15):
    deadline = time.monotonic() + timeout
    events = []
    while time.monotonic() < deadline:
        result = client.get(f'/api/v1/sessions/{sid}/events')
        assert result.status_code == 200, result.text
        events = result.json()['events']
        if predicate(events):
            return events
        time.sleep(.05)
    raise AssertionError(events)


class WorkerProcess:
    """A real service process with only environment references in its config."""
    def __init__(self, config, connection, sock, path):
        provider_file = path.with_name(path.stem + '-providers.json')
        provider_file.write_text(json.dumps({'schema_version': 1, 'api_connections': [asdict(connection)],
                                            'api_allowed_endpoints': [connection.endpoint]}))
        provider_file.chmod(0o600)
        values = asdict(replace(config, provider_config=provider_file, port=sock.getsockname()[1], execution_role='worker'))
        path.write_text(json.dumps(values, default=str))
        path.chmod(0o600)
        self.path, self.socket, self.port = path, sock, sock.getsockname()[1]
        self.log = tempfile.TemporaryFile()
        code = ('import socket,sys,uvicorn; from harness.product.config import ProductConfig; '
                'from harness.product.app import create_product_app; '
                'config=ProductConfig.load(sys.argv[1]); app=create_product_app(config); '
                'server=uvicorn.Server(uvicorn.Config(app,log_level="error",timeout_graceful_shutdown=2)); '
                'server.run(sockets=[socket.socket(fileno=int(sys.argv[2]))])')
        self.process = subprocess.Popen([sys.executable, '-c', code, str(path), str(sock.fileno())],
            pass_fds=(sock.fileno(),), stdout=self.log, stderr=self.log)

    def ready(self):
        if self.process.poll() is not None:
            self.log.seek(0)
            raise AssertionError(self.log.read().decode(errors='replace'))
        try:
            return httpx.get(f'http://127.0.0.1:{self.port}/health/live', timeout=.2).status_code == 200
        except httpx.HTTPError:
            return False

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.log.close()


@pytest.mark.parametrize('restart_worker', [False, True], ids=['replicas', 'sigkill-resume'])
def test_api_replica_queues_worker_executes_and_other_replica_approves(env, tmp_path, monkeypatch, restart_worker):


    import uvicorn
    import harness.product.app as product_app
    from harness.core import AuthorizationPolicy
    config, authenticator, token = env
    failures = []
    original_error = product_app._provider_error
    def observe_error(error):
        failures.append(error)
        return original_error(error)
    monkeypatch.setattr(product_app, '_provider_error', observe_error)
    monkeypatch.setenv('HARNESS_FIXTURE_API_SECRET', 'fixture-api-secret')
    monkeypatch.setenv('HARNESS_FIXTURE_AUTH_STATE', Fernet.generate_key().decode())
    price_arguments = {'model_key': 'ha-consent-model', 'input_per_mtok': 2.0,
        'output_per_mtok': 8.0, 'source': 'Exact HA consent fixture; no customer data.'}
    initial_message = 'Enregistre ce tarif de test après confirmation.'
    requests, turns = [], [
        response('openai_responses', text='Je prépare le tarif demandé.', calls=[
            ('save-price', 'cost_set_price', price_arguments)]),
        response('openai_responses', text='Le tarif est enregistré.', response_id='r2'),
        response('openai_responses', text='Le tarif précédent reste enregistré.', response_id='r3'),
        response('openai_responses', calls=[('denied-source', 'execute_sql', {'db': 'hidden', 'sql': 'SELECT * FROM secrets'})], response_id='r4'),
        response('openai_responses', text='Cette source n’est pas autorisée dans votre espace de travail.', response_id='r5'),
    ]
    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.headers['Authorization'] == 'Bearer fixture-api-secret'
            submitted = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(submitted)
            prompt = (submitted.get('input') or [{}])[-1].get('content')
            answer = (response('openai_responses', text=prompt + ' terminé.', response_id=prompt.replace(' ', '-'))
                      if isinstance(prompt, str) and prompt.startswith('Benchmark ') else turns.pop(0))
            body = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_):
            pass
    model = ThreadingHTTPServer(('127.0.0.1', 0), Model)
    model_thread = threading.Thread(target=model.serve_forever, daemon=True)
    api_socket, worker_socket = listener(), listener()
    api_port, worker_port = api_socket.getsockname()[1], worker_socket.getsockname()[1]
    runtime_config = tmp_path / 'harness.toml'
    runtime_config.write_text('[harness]\nstate="business-state"\ncompatibility=true\ngrants=["read","legacy","legacy.write"]\n'
        '[sources.business]\ndriver="sqlite"\nlocation="business.sqlite"\n'
        '[sources.hidden]\ndriver="sqlite"\nlocation="hidden.sqlite"\n')
    with sqlite3.connect(tmp_path / 'business.sqlite') as source:
        source.execute('CREATE TABLE suppliers(id INTEGER)')
        source.execute('INSERT INTO suppliers VALUES(1)')
    with sqlite3.connect(tmp_path / 'hidden.sqlite') as source:
        source.execute('CREATE TABLE secrets(secret TEXT)')
        source.execute("INSERT INTO secrets VALUES('restricted-fixture-business-value')")
    workspace = Workspace('main', config_path=runtime_config, groups=('analysts',),
        capabilities=('read', 'legacy', 'legacy.write'), sources=('business', 'hidden'), managed=True, owner_users=('alice',))
    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN' if os.environ.get('HARNESS_PERSISTENCE_TEST_MIGRATION_DSN') else None,
        application_role=os.environ.get('HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'), namespace='api-integration-' + uuid4().hex)
    config = replace(config, port=api_port, persistence=settings, tenant_id='fixture-tenant',
        auth_state_key_env='HARNESS_FIXTURE_AUTH_STATE', workspaces=(workspace,), allowed_hosts=('127.0.0.1',),
        allowed_origins=(), execution_role='api', native_host_id='fixture-native-host', worker_lease_seconds=5,
        max_concurrent_per_user=32, max_concurrent_total=32)
    connection = APIConnection(id='team-api', driver='openai_responses',
        endpoint=f'http://127.0.0.1:{model.server_port}/v1/responses', api_key_env='HARNESS_FIXTURE_API_SECRET',
        workspace_ids=('main',), models=('fixture-model',), state='qualification_only', allow_insecure_loopback=True)
    def providers():
        return ProviderManager(api_connections=[connection], api_allowed_endpoints=[connection.endpoint])
    from harness.persistence.migrations import migrate_product
    migrate_product(config)
    with migration_context():
        api = create_product_app(config, authenticator=authenticator, provider_manager=providers())
        worker = create_product_app(replace(config, port=worker_port, execution_role='worker'),
                                    authenticator=authenticator, provider_manager=providers())
        runtime = worker.state.runtime_bridge.runtime(workspace)
        mutation = runtime.registry.get('legacy.cost_set_price')
        assert mutation.permission == 'legacy.write' and mutation.read_only is False
        runtime.grants = frozenset((*runtime.grants, 'data.write'))
        runtime.authorization = AuthorizationPolicy(mode='required', technical_capabilities=('catalog.refresh',))
        refreshed = runtime.call('catalog.refresh', {}, idempotency_key='fixture-catalog')
        assert refreshed.ok, refreshed.to_dict()
        runtime.grants = frozenset(workspace.capabilities)
        runtime.authorization = AuthorizationPolicy()
        def saved_prices():
            columns = ('model_key', 'platform', 'input_per_mtok', 'output_per_mtok', 'currency', 'source')
            with closing(connect(runtime.legacy_bridge.state_path / 'costs.sqlite3')) as db:
                return [dict(zip(columns, row)) for row in db.execute(
                    'SELECT model_key,platform,input_per_mtok,output_per_mtok,currency,source '
                    'FROM model_pricing WHERE model_key=?', (price_arguments['model_key'],))]
        def completed_price_writes():
            with closing(connect(runtime.store.path)) as db:
                completed = db.execute("SELECT count(*) FROM calls WHERE capability=? AND status='completed'",
                    ('legacy.cost_set_price',)).fetchone()[0]
                committed = db.execute("SELECT count(*) FROM idempotency WHERE capability=? AND status='completed'",
                    ('legacy.cost_set_price',)).fetchone()[0]
            return completed, committed
        assert saved_prices() == []
        # Operator migration handles never become service connections.
        api.state.runtime_bridge.close()
        worker.state.runtime_bridge.close()
        api.state.product_store.close()
        worker.state.product_store.close()
    api = create_product_app(config, authenticator=authenticator, provider_manager=providers())
    worker = create_product_app(replace(config, port=worker_port, execution_role='worker'),
                                authenticator=authenticator, provider_manager=providers())
    worker_processes, extra_sockets = [], []
    approval_port = api_port
    apps, sockets = [api, worker], [api_socket, worker_socket]
    if restart_worker:
        # Two independent API replicas share the durable control plane; three
        # separate worker processes compete for the same persisted task lease.
        worker.state.product_store.close()
        approval_socket = listener()
        extra_sockets.append(approval_socket)
        approval_port = approval_socket.getsockname()[1]
        approval_api = create_product_app(replace(config, port=approval_port),
            authenticator=authenticator, provider_manager=providers())
        apps, sockets = [api, approval_api], [api_socket, approval_socket]
        for number in range(3):
            sock = worker_socket if number == 0 else listener()
            if number:
                extra_sockets.append(sock)
            worker_processes.append(WorkerProcess(replace(config, native_host_id='fixture-worker-' + str(number)),
                connection, sock, tmp_path / ('worker-' + str(number) + '.json')))
    servers = [uvicorn.Server(uvicorn.Config(app, log_level='error', timeout_graceful_shutdown=2)) for app in apps]
    threads = [threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
               for server, sock in zip(servers, sockets)]
    try:
        model_thread.start()
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5
        while not all(server.started for server in servers) and time.monotonic() < deadline:
            time.sleep(.01)
        assert all(server.started for server in servers)
        deadline = time.monotonic() + 10
        while worker_processes and not all(process.ready() for process in worker_processes) and time.monotonic() < deadline:
            time.sleep(.05)
        assert all(process.ready() for process in worker_processes)
        user = headers(token())
        with httpx.Client(base_url=f'http://127.0.0.1:{api_port}', headers=user, timeout=30) as client:
            catalog = client.get('/api/v1/model-catalog', params={'workspace_id': 'main'})
            assert catalog.status_code == 200, catalog.text
            created = client.post('/api/v1/sessions', json={'workspace_id': 'main', 'connection_id': 'team-api'})
            assert created.status_code == 201, created.text
            session = created.json()
            sid = session['id']
            assert session['account_id'] == '' and session['selection']['connection_id'] == 'team-api'
            queued = client.post(f'/api/v1/sessions/{sid}/messages', json={'text': initial_message, 'idempotency_key': 'intent-1'})
            assert queued.status_code == 202, queued.text
            events = wait_events(client, sid, lambda rows: any(row['type'] in ('consent.requested', 'task.failed') for row in rows))
            if any(row['type'] == 'task.failed' for row in events) and failures:
                raise failures[0]
            assert not any(row['type'] == 'task.failed' for row in events), events
            proposal = next(row['payload'] for row in events if row['type'] == 'consent.requested')
            assert saved_prices() == [] and completed_price_writes() == (0, 0)
            if restart_worker:
                task_id = queued.json()['task_id']
                with api.state.product_store.read_db() as db:
                    lease = dict(db.execute('SELECT owner,generation FROM task_dispatch WHERE task_id=?', (task_id,)).fetchone())
                owner_number = next(number for number in range(3) if lease['owner'].startswith('fixture-worker-' + str(number) + ':'))
                crashed = worker_processes[owner_number]
                crashed.process.kill()  # SIGKILL: no lifespan or finally can run.
                assert crashed.process.wait(timeout=3) == -9
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    with api.state.product_store.read_db() as db:
                        current = dict(db.execute('SELECT owner,generation,status FROM task_dispatch WHERE task_id=?', (task_id,)).fetchone())
                    if current['generation'] > lease['generation'] and current['status'] == 'running':
                        break
                    time.sleep(.05)
                assert current['generation'] > lease['generation'] and current['owner'] != lease['owner'], current
                assert len(requests) == 1, 'Resuming a pending tool must not repeat the inference'
            # The API replica receiving this decision does not own the worker or
            # its in-memory waiter. PostgreSQL carries the decision back.
            accepted = httpx.post(f'http://127.0.0.1:{approval_port}/api/v1/decisions/' + proposal['id'],
                headers=user, json={'decision': 'accept', 'fingerprint': proposal['fingerprint']})
            assert accepted.status_code == 200, accepted.text
            # The real PG consent/tool/finalization path was measured at
            # 15.858 s. This fixture deadline leaves scheduling headroom; it
            # does not alter a production model or capability deadline.
            events = wait_events(client, sid, lambda rows: any(row['type'] in ('task.completed', 'task.failed') for row in rows), timeout=45)
            assert any(row['type'] == 'task.completed' for row in events), events
            assert sum(row['type'] == 'consent.requested' for row in events) == 1
            saved_result = json.loads(requests[1]['input'][-1]['output'])
            assert saved_result['ok'], saved_result.get('error')
            expected_prices = [{'model_key': price_arguments['model_key'], 'platform': 'api',
                'input_per_mtok': 2.0, 'output_per_mtok': 8.0, 'currency': 'USD',
                'source': price_arguments['source']}]
            assert saved_prices() == expected_prices
            assert completed_price_writes() == (1, 1)
            assert not any(row['type'] == 'artifact.ready' for row in events)
            names={tool['name'] for tool in requests[0]['tools']}
            assert len(names)==len(requests[0]['tools'])==77
            assert {'harness_read_result','document_render'}<=names
            from harness.knowledge import HUMAN_ONLY_NAMES
            from harness.transports.tool_names import public_capabilities
            previous_business={item['mcp_tool_name'] for item in public_capabilities([
                descriptor for descriptor in runtime.registry.describe()
                if descriptor['name'] not in HUMAN_ONLY_NAMES])}
            assert names-{'harness_read_result','document_render'}==previous_business|{'harness_capabilities'}
            assert 'harness_execute' not in names
            assert not any(row['type'] == 'user.message' and row['payload'].get('text') !=
                           initial_message for row in events)
            task_id = queued.json()['task_id']
            checkpoint = api.state.product_store.load_dispatch_checkpoint(task_id)
            assert checkpoint['stage'] == 'completed' and checkpoint['resume_safe']
            assert 'fixture-api-secret' not in json.dumps(checkpoint)
            assert not api.state.providers._running
            following = client.post(f'/api/v1/sessions/{sid}/messages', json={'text': 'Rappelle le tarif enregistré.', 'idempotency_key': 'intent-2'})
            assert following.status_code == 202, following.text
            next_id = following.json()['task_id']
            events = wait_events(client, sid, lambda rows: any(row['type'] in ('task.completed', 'task.failed') and row['task_id'] == next_id for row in rows))
            assert any(row['type'] == 'task.completed' and row['task_id'] == next_id for row in events), events
            assert 'Le tarif est enregistré.' in json.dumps(requests[-1], ensure_ascii=False)
            assert requests[-1]['input'][-1] == {'role': 'user', 'content': 'Rappelle le tarif enregistré.'}
            assert saved_prices() == expected_prices and completed_price_writes() == (1, 1)
            assert len(api.state.providers.accounts) == 0
            owner = user_identifier(config.issuer, 'alice')
            assert api.state.product_store.authorize_workspace('main', owner)['role'] == 'owner'
            assert not list(config.state.rglob('*.sqlite3'))
            assert not any(path.is_file() and path.suffix in ('.db', '.sqlite', '.sqlite3')
                           for path in (tmp_path / 'business-state').rglob('*'))
            if restart_worker:
                # Restore three live processes after proving failover, then run
                # an actual local burst. These measurements are observations,
                # not a promised service-level objective.
                worker_processes[owner_number].close()
                worker_processes[owner_number] = WorkerProcess(
                    replace(config, native_host_id='fixture-worker-' + str(owner_number)), connection,
                    crashed.socket, tmp_path / ('worker-restored-' + str(owner_number) + '.json'))
                deadline = time.monotonic() + 10
                while not worker_processes[owner_number].ready() and time.monotonic() < deadline:
                    time.sleep(.05)
                assert worker_processes[owner_number].ready()
                with httpx.Client(base_url=f'http://127.0.0.1:{approval_port}', headers=user, timeout=30) as replica:
                    def diagnose_burst(stage):
                        with api.state.product_store.read_db() as db:
                            states = [dict(row) for row in db.execute('''SELECT t.id,t.status,t.error_code,
                                d.generation,d.expires_at,d.updated_at FROM tasks t
                                JOIN task_dispatch d ON d.task_id=t.id WHERE t.text LIKE 'Benchmark %' ''')]
                        (tmp_path / ('api-benchmark-failure-' + stage + '.json')).write_text(json.dumps({
                            'elapsed_seconds': time.monotonic() - started, 'task_states': states,
                            'model_requests': len(requests), 'live_workers': sum(p.process.poll() is None for p in worker_processes)}, indent=2))
                        for number, process in enumerate(worker_processes):
                            size = os.fstat(process.log.fileno()).st_size
                            log = os.pread(process.log.fileno(), min(size, 65536), max(0, size - 65536)).decode(errors='replace')
                            for variable in ('HARNESS_FIXTURE_API_SECRET', 'HARNESS_FIXTURE_AUTH_STATE'):
                                secret = os.environ.get(variable)
                                if secret:
                                    log = log.replace(secret, '[REDACTED]')
                            (tmp_path / ('api-benchmark-worker-' + str(number) + '-' + stage + '.log')).write_text(log)

                    def submit(number):
                        target = client if number % 2 else replica
                        created_at = time.time()
                        created = target.post('/api/v1/sessions', json={
                            'workspace_id': 'main', 'provider_instance_id': 'team-api'})
                        assert created.status_code == 201, created.text
                        session_id = created.json()['id']
                        submitted = target.post(f'/api/v1/sessions/{session_id}/messages',
                            json={'text': 'Benchmark ' + str(number), 'idempotency_key': 'load-' + str(number)})
                        assert submitted.status_code == 202, submitted.text
                        return number, session_id, submitted.json()['task_id'], created_at
                    started = time.monotonic()
                    try:
                        with ThreadPoolExecutor(max_workers=20) as pool:
                            jobs = list(pool.map(submit, range(20)))
                    except httpx.TimeoutException:
                        diagnose_burst('submit')
                        raise
                    first_latencies, model_latencies, final_latencies = [], [], []
                    phases = {name: [] for name in ('submission_to_enqueue', 'enqueue_to_running',
                        'running_to_first_visible', 'first_visible_to_final', 'running_to_completed')}
                    for number, session_id, task_id, created_at in jobs:
                        try:
                            result = wait_events(replica, session_id, lambda rows: any(
                                row['type'] in ('task.completed', 'task.failed', 'task.interrupted') for row in rows),
                                timeout=max(.01, started + 90 - time.monotonic()))
                        except (AssertionError, httpx.TimeoutException):
                            diagnose_burst('completion')
                            raise
                        assert sum(row['type'] == 'task.completed' for row in result) == 1, result
                        assert sum(row['type'] == 'user.message' for row in result) == 1
                        # Only the common server gate publishes the canonical
                        # business final. Provider candidates stay intermediate.
                        final = [row for row in result if row['type'] == 'assistant.final']
                        expected_final = 'Benchmark ' + str(number) + ' terminé.'
                        assert len(final) == 1 and final[0]['payload']['text'] == expected_final
                        assert final[0]['payload']['channel'] == 'final'
                        assert final[0]['payload']['complete'] is True
                        assert final[0]['payload']['methodology_status'] == 'complete'
                        assert not any(row['type'] == 'assistant.message' and
                            row['payload'].get('channel') == 'final' for row in result)
                        completed = next(row for row in result if row['type'] == 'task.completed')
                        assert final[0]['sequence'] < completed['sequence']
                        history = replica.get(f'/api/v1/sessions/{session_id}/history')
                        assert history.status_code == 200, history.text
                        projected = [item for item in history.json()['items'] if item['kind'] == 'message'
                            and item.get('role') == 'assistant' and item.get('channel') == 'final']
                        assert len(projected) == 1
                        assert projected[0]['id'] == final[0]['payload']['message_id']
                        assert projected[0]['text'] == expected_final and projected[0]['complete'] is True
                        visible = [row['created_at'] for row in result
                            if row['type'] in ('assistant.message', 'assistant.delta', 'assistant.final')]
                        model_visible = [row['created_at'] for row in result
                            if row['type'] in ('assistant.message', 'assistant.delta', 'assistant.final')
                            and row['payload'].get('source') != 'harness']
                        assert model_visible
                        first_latencies.append(min(visible) - created_at)
                        model_latencies.append(min(model_visible) - created_at)
                        final_latencies.append(final[0]['created_at'] - created_at)
                        task_state = api.state.product_store.task(task_id, owner)
                        assert task_state['status'] == 'completed'
                        running_at = next(row['created_at'] for row in result if row['type'] == 'task.running')
                        completed_at = next(row['created_at'] for row in result if row['type'] == 'task.completed')
                        phases['submission_to_enqueue'].append(task_state['created_at'] - created_at)
                        phases['enqueue_to_running'].append(running_at - task_state['created_at'])
                        phases['running_to_first_visible'].append(min(visible) - running_at)
                        phases['first_visible_to_final'].append(final[0]['created_at'] - min(visible))
                        phases['running_to_completed'].append(completed_at - running_at)
                        with api.state.product_store.read_db() as db:
                            generation = db.execute('SELECT generation FROM task_dispatch WHERE task_id=?', (task_id,)).fetchone()[0]
                        assert generation == 1, 'A healthy burst must not lose and reclaim a worker lease'
                    def percentile(values, fraction):
                        return sorted(values)[math.ceil(len(values) * fraction) - 1]
                    benchmark = {'conversations': 20, 'api_replicas': 2, 'worker_processes': 3,
                        'provider': 'loopback_fixture', 'lost_final_responses': 0, 'burst_lease_reclaims': 0,
                        'performance_qualified': False,
                        'first_visible_includes_server_welcome': True,
                        'first_visible_p50_seconds': percentile(first_latencies, .5),
                        'first_visible_p95_seconds': percentile(first_latencies, .95),
                        'first_model_visible_p50_seconds': percentile(model_latencies, .5),
                        'first_model_visible_p95_seconds': percentile(model_latencies, .95),
                        'final_p50_seconds': percentile(final_latencies, .5),
                        'final_p95_seconds': percentile(final_latencies, .95),
                        'elapsed_seconds': time.monotonic() - started,
                        'phase_seconds': {name: {'p50': percentile(values, .5), 'p95': percentile(values, .95)}
                                          for name, values in phases.items()},
                        'phase_method': 'Observed task and event timestamps; quantiles are not additive. '
                            'Before running includes dispatch/admission; running includes MCP/model fixture and state operations.'}
                    (tmp_path / 'api-benchmark.json').write_text(json.dumps(benchmark, indent=2))
            state = client.get('/api/v1/admin/state')
            assert state.status_code == 200, state.text
            prepared = client.post('/api/v1/admin/users', json={'subject': 'bob', 'display_name': 'Bob',
                'workspace_id': 'main', 'profile_ids': ['user'], 'sources': ['business'],
                'connections': ['team-api'], 'expected_revision': state.json()['revision'],
                'idempotency_key': 'prepare-source-scoped-user'})
            assert prepared.status_code == 200, prepared.text
            scoped = client.post('/api/v1/sessions', headers=headers(token('bob')),
                                 json={'workspace_id': 'main', 'connection_id': 'team-api'})
            assert scoped.status_code == 201, scoped.text
            bob_sid = scoped.json()['id']
            with httpx.Client(base_url=f'http://127.0.0.1:{api_port}', headers=headers(token('bob')), timeout=10) as limited:
                task = limited.post(f'/api/v1/sessions/{bob_sid}/messages',
                                    json={'text': 'Lis la source cachée.', 'idempotency_key': 'scoped-intent'})
                assert task.status_code == 202, task.text
                denied = wait_events(limited, bob_sid, lambda rows: any(row['type'] in ('task.completed', 'task.failed') for row in rows))
                assert any(row['type'] == 'task.completed' for row in denied), denied
                assert any(row['type'] == 'tool.failed' for row in denied), denied
                model_context = json.dumps(requests[-1], ensure_ascii=False)
                assert 'capability_source_scope_denied' in model_context
                assert 'restricted-fixture-business-value' not in model_context
    finally:
        for server in servers:
            server.should_exit = True
        for thread in threads:
            thread.join(5)
        for process in worker_processes:
            process.close()
        model.shutdown()
        model.server_close()
        model_thread.join(3)
        api_socket.close()
        worker_socket.close()
        for sock in extra_sockets:
            sock.close()
    assert all(not thread.is_alive() for thread in threads)
