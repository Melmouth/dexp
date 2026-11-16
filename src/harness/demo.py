"""Hermetic integration fixture, not the future ETL acceptance environment."""
from pathlib import Path
import sqlite3
from uuid import uuid4

from harness.core import Registry, Runtime
from harness.data import DataService, Source
from harness.plugins.repository import register as register_repository


def run_demo(root: Path) -> dict:
    root = root / uuid4().hex[:12]
    root.mkdir(parents=True)
    database = root / 'fixture.sqlite3'
    with sqlite3.connect(database) as db:
        db.executescript('''
            CREATE TABLE source_orders(id INTEGER PRIMARY KEY, amount REAL);
            CREATE TABLE orders(id INTEGER PRIMARY KEY, amount REAL);
            INSERT INTO source_orders VALUES(1,12),(2,NULL),(3,18);
            INSERT INTO orders SELECT * FROM source_orders;
        ''')
    (root / 'pipeline.sql').write_text('INSERT INTO orders SELECT * FROM source_orders;\n')
    registry = Registry()
    service = DataService(root / 'catalog', [Source('sample', 'sqlite', str(database))])
    service.register(registry)
    register_repository(registry, root)
    runtime = Runtime(registry, root / 'runtime.db', grants=('read', 'data.write', 'data.approve'))
    run_id = runtime.create_run('Investigate incomplete amounts and connect observations to source context')
    steps = []

    def call(name, arguments, key=None):
        result = runtime.call(name, arguments, run_id=run_id, idempotency_key=key)
        steps.append({'capability': name, 'ok': result.ok, 'evidence_ids': result.evidence_ids,
                      'error': result.to_dict()['error']})
        if not result.ok:
            raise RuntimeError(f'Demo failed: {name}: {result.error}')
        return result

    resource = 'data://sample/main/orders'
    call('data.refresh', {'source': 'sample'}, 'refresh')
    call('data.relate', {'source': 'data://sample/main/source_orders', 'target': resource,
                         'kind': 'lineage', 'provenance': 'demo:pipeline.sql'}, 'lineage')
    call('data.relate', {'source': 'data://sample/main/source_orders', 'target': resource,
                         'kind': 'join', 'provenance': 'demo:primary-keys',
                         'details': {'source_column': 'id', 'target_column': 'id'}}, 'join')
    annotation = call('data.annotate', {'resource': resource, 'text': 'Amounts must be complete',
                                       'kind': 'rule', 'provenance': 'demo:explicit-requirement'}, 'annotation')
    call('data.confirm', {'annotation_id': annotation.data['id']}, 'confirmation')
    call('data.threshold', {'resource': resource, 'column': 'amount', 'min_completeness': 100}, 'threshold')
    code = call('repository.search', {'query': 'SELECT', 'path': 'pipeline.sql'})
    report = call('data.investigate', {'resource': resource})
    replay = runtime.call('data.annotate', {'resource': resource, 'text': 'Amounts must be complete',
                                          'kind': 'rule', 'provenance': 'demo:explicit-requirement'},
                          run_id=run_id, idempotency_key='annotation')
    restricted = Runtime(registry, runtime.store, grants=('read',))
    denied = restricted.call('data.threshold', {'resource': resource, 'column': 'amount',
                                              'min_completeness': 0}, run_id=run_id, idempotency_key='denied')
    runtime.complete(run_id)
    evidence = runtime.store.list_evidence(run_id)
    ok = (bool(report.data['findings']) and bool(report.data['joins']) and bool(code.data['hits'])
          and replay.replayed and not denied.ok)
    return {'ok': ok, 'mode': 'deterministic local fixture; no LLM or external database',
            'run_id': run_id, 'state': str(root), 'steps': steps,
            'report': report.data, 'source_context': code.data,
            'checks': {'mutation_replayed_once': replay.replayed, 'unauthorized_write_blocked': not denied.ok},
            'evidence_count': len(evidence)}
