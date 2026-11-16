#!/usr/bin/env python3
"""Explicit operator qualification in a new disposable local PostgreSQL cluster.

This is never invoked by product startup or installation. No existing database
or client infrastructure is started, reconfigured or seeded.
"""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import getpass
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def exact_total(runtime, result, expected: Decimal) -> bool:
    """Match the exact recorded measurement, never a substring of presentation."""
    from harness.assessment.collectors import collect_observations
    observations = collect_observations(runtime.store.evidence_snapshot(result.run_id))['observations']
    selected = [item for item in observations if item['call_id'] == result.call_id]
    if len(selected) != 1 or selected[0]['coverage']['total_result_rows'] != 1:
        return False
    value = selected[0]['facts'].get('queries.0.rows.0.total')
    if type(value) not in (int, str, Decimal):
        return False
    try:
        measured = Decimal(value)
        return measured.is_finite() and measured == expected
    except (ValueError, InvalidOperation):
        return False


def qualify_connector(dsn: str, state: Path) -> dict:
    """Exercise the shipped operator bootstrap and business tools on real PG."""
    import psycopg2
    from psycopg2.extensions import make_dsn, parse_dsn
    from harness.product_admin import initialize_catalog
    from harness.product.config import ProductConfig
    from harness.product.runtime_bridge import RuntimeBridge
    from harness.product.store import ProductStore
    with psycopg2.connect(dsn) as db, db.cursor() as cursor:
        cursor.execute('CREATE TABLE public.harness_probe(id integer,amount numeric(12,2))')
        cursor.execute('INSERT INTO public.harness_probe VALUES (1,10),(2,20),(3,30)')
        cursor.execute('CREATE ROLE harness_product_qa_reader LOGIN')
        cursor.execute('GRANT USAGE ON SCHEMA public TO harness_product_qa_reader')
        cursor.execute('GRANT SELECT ON public.harness_probe TO harness_product_qa_reader')
    variable = 'HARNESS_PRODUCT_QUALIFICATION_READER_DSN'
    previous = os.environ.get(variable)
    os.environ[variable] = make_dsn(**{**parse_dsn(dsn), 'user':'harness_product_qa_reader'})
    store = bridge = None
    try:
        configuration = state/'connector'; configuration.mkdir()
        workspace = configuration/'harness.toml'
        workspace.write_text('[harness]\nstate="business-state"\ncompatibility=true\n'
            'grants=["read","legacy","data.write"]\n'
            '[sources.warehouse]\ndriver="postgres"\nlocation="'+variable+'"\nschema="public"\nschemas="accessible"\n')
        server = configuration/'server.json'
        server.write_text(json.dumps({'state':str(configuration/'product-state'),
            'issuer':'https://identity.example.test','workspaces':[{'id':'business',
                'config_path':str(workspace),'capabilities':['read','legacy'],'sources':['warehouse']}]}))
        initialized = initialize_catalog(server,'business',confirm_source_access=True)
        config = ProductConfig.load(server)
        store = ProductStore(config.state); bridge = RuntimeBridge(config,store)
        runtime = bridge.runtime(config.workspace('business'))
        schema = runtime.call('legacy.describe_schema',{'schema':'public','db':'warehouse'})
        query = runtime.call('legacy.execute_sql',{'sql':'SELECT sum(amount) AS total FROM public.harness_probe','db':'warehouse'})
        denied = runtime.call('legacy.execute_sql',{'sql':'DELETE FROM public.harness_probe','db':'warehouse'})
        checks = {'catalog_ready':initialized['catalog']['initialized'] is True,
                  'legacy_schema':schema.ok and 'harness_probe' in str(schema.data),
                  'legacy_query':query.ok and exact_total(runtime, query, Decimal('60')),
                  'source_write_denied':not denied.ok}
        # No connector/config edits: a newly granted schema and its subsequent
        # structural changes must be seen by the next normal collection.
        with psycopg2.connect(dsn) as db, db.cursor() as cursor:
            cursor.execute('CREATE SCHEMA business_updates')
            cursor.execute('CREATE TABLE business_updates.arrivals(id integer, label text)')
            cursor.execute("INSERT INTO business_updates.arrivals VALUES(7,'Current observation')")
            cursor.execute('GRANT USAGE ON SCHEMA business_updates TO harness_product_qa_reader')
            cursor.execute('GRANT SELECT ON business_updates.arrivals TO harness_product_qa_reader')
        service=runtime.data_service
        service.refresh('warehouse')
        described=runtime.call('legacy.describe_schema',{'schema':'business_updates','db':'warehouse'})
        checks['automatic_new_schema']=described.ok and 'arrivals' in str(described.data)
        measured=service.profile('data://warehouse/business_updates/arrivals')
        checks['automatic_schema_measurement']=measured['row_count']==1
        with psycopg2.connect(dsn) as db, db.cursor() as cursor:
            cursor.execute('ALTER TABLE business_updates.arrivals ADD COLUMN business_code text')
        service.refresh('warehouse')
        changed=runtime.call('legacy.describe_schema',{'schema':'business_updates','db':'warehouse'})
        checks['automatic_new_column']=changed.ok and 'business_code' in str(changed.data)
        with psycopg2.connect(dsn) as db, db.cursor() as cursor:
            cursor.execute('REVOKE SELECT ON business_updates.arrivals FROM harness_product_qa_reader')
        service.refresh('warehouse')
        node=service.graph_store.get_node('data://warehouse/business_updates/arrivals')
        checks['revoked_table_removed']=node['status']=='missing'
        if not all(checks.values()):
            raise RuntimeError('Live product connector checks failed: '+','.join(k for k,v in checks.items() if not v))
        with psycopg2.connect(dsn) as db, db.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM public.harness_probe')
            if cursor.fetchone()[0]!=3:
                raise RuntimeError('Read-only source boundary failed')
        return checks
    finally:
        try:
            if bridge:
                bridge.close()
        finally:
            try:
                if store:
                    store.close()
            finally:
                if previous is None:
                    os.environ.pop(variable, None)
                else:
                    os.environ[variable] = previous


def pg_bin(name: str) -> str:
    """Resolve installed PostgreSQL tools; never install or start a system service."""
    candidate = shutil.which(name)
    if candidate:
        return candidate
    for directory in sorted(Path('/usr/lib/postgresql').glob('*/bin'), reverse=True):
        executable = directory / name
        if executable.is_file() and os.access(executable, os.X_OK):
            return str(executable)
    raise FileNotFoundError('PostgreSQL binary unavailable: ' + name)


def qualify(output: Path):
    from harness.product_release import product_manifest
    state = Path(tempfile.mkdtemp(prefix='harnesspg-q-'))
    data, sockets = state / 'pgdata', state / 'socket'
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {'schema_version':1, 'product_version':product_manifest()['version'],
              'scope':'disposable_local_postgresql_connector', 'status':'running',
              'isolated_cluster':True, 'existing_source_services_started':False, 'models_called':0}
    output.write_text(json.dumps(report,indent=2)+'\n')
    try:
        sockets.mkdir(mode=0o700)
        initialization = subprocess.run([pg_bin('initdb'), '-D', str(data), '--auth-local=trust',
                                          '--auth-host=reject', '--encoding=UTF8', '--locale=C.UTF-8'],
                                         capture_output=True, check=False)
        if initialization.returncode:
            raise RuntimeError('Disposable cluster initialization failed')
        with (data / 'postgresql.conf').open('a') as stream:
            stream.write("\nlisten_addresses = ''\nport = 55439\nunix_socket_directories = '" + str(sockets) + "'\n")
        started = False
        log_path = output.with_suffix('.log')
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run([pg_bin('pg_ctl'), '-D', str(data), '-l', str(state / 'postgres.log'), '-w', 'start'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            started = True
            from psycopg2.extensions import make_dsn
            dsn = make_dsn(host=str(sockets), port=55439,
                           user=getpass.getuser(), dbname='postgres')
            connector_checks = qualify_connector(dsn, state)
            report.update(status='passed', product_connector_checks=connector_checks)
        finally:
            if started:
                stopped = subprocess.run([pg_bin('pg_ctl'), '-D', str(data), '-w', '-m', 'fast', 'stop'],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                if stopped.returncode:
                    # Preserve the cluster if it could not be stopped. Never
                    # remove the data directory of an alive database process.
                    raise RuntimeError('Disposable cluster shutdown failed')
        report['cluster_stopped'] = True
        output.write_text(json.dumps(report, indent=2) + '\n')
        return report
    except BaseException as exc:
        report.update(status='failed',error_type=type(exc).__name__,
                      cluster_stopped=not (data/'postmaster.pid').exists())
        output.write_text(json.dumps(report,indent=2)+'\n')
        raise
    finally:
        # A failed shutdown keeps its directory and diagnostic PID for recovery.
        if not (data / 'postmaster.pid').exists():
            shutil.rmtree(state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', required=True,
                        help='Explicitly authorize this disposable local database qualification')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/qualification/postgres.json')
    args = parser.parse_args()
    result = qualify(args.output)
    print(json.dumps(result))
    return 0 if result['status']=='passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
