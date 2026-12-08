#!/usr/bin/env python3
"""Explicit disposable PostgreSQL recipe; no existing service or paid inference."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET


ROOT=Path(__file__).resolve().parents[1]
POSTGRES_PARAMETERIZED_FILES=(
    'tests/test_industrialization_frozen.py',
    'tests/product/test_knowledge_authority.py',
    'tests/product/test_knowledge_diffusion.py',
    'tests/test_knowledge_publication_policy.py',
    'tests/product/test_knowledge_repair.py',
    'tests/product/test_verification_workflow.py',
    'tests/product/test_v08_integration_adversarial.py',
    'tests/product/test_read_evaluation.py',
    'tests/product/test_historical_reassessment.py',
    'tests/product/test_historical_reassessment_adversarial.py',
    'tests/product/test_reassessment_revisions.py',
    'tests/product/test_personal_knowledge.py',
    'tests/product/test_knowledge_warning_proposal.py',
    'tests/product/test_tool_methodology.py',
    'tests/product/test_methodology_observations.py',
    'tests/product/test_methodology_state.py',
    'tests/product/test_join_methodology_mcp.py',
    'tests/product/test_investigation_mcp_pipeline.py',
    'tests/product/test_knowledge_delivery.py',
    'tests/product/test_embedded_knowledge_delivery.py',
    'tests/product/test_catalog_maintenance.py',
    'tests/product/test_catalog_migration.py',
    'tests/product/test_comparison_receipts.py',
    'tests/product/test_relation_proposal_routing.py',
    'tests/product/test_migration_runtime_admission.py',
    'tests/product/test_answer_publication_boundary.py',
    'tests/test_legacy_catalogue_assurance.py',
)
POSTGRES_EXPLICIT_CASES=(
    'tests/product/test_welcome.py::test_postgres_two_replicas_race_commits_one_welcome_and_receipt',
)
SQLITE_ONLY_PARAMETERIZATIONS={
    'tests/product/test_comparison_receipts.py::test_comparison_receipt_binds_session_and_sources_before_replaying_without_rls[postgres]':
        'SQLite-specific defense without PostgreSQL row security; PostgreSQL RLS is verified by the adjacent refusal tests',
}


def select_postgres_cases(nodeids):
    """Select explicit PostgreSQL parameters, never a broad name exclusion.

    SQLite import/backup tests remain eligible when their fixture is PostgreSQL.
    Non-PostgreSQL cases are inventoried separately; any skip during the actual
    qualification still fails the recipe.
    """
    selected=[];excluded=[]
    for node in nodeids:
        file=node.split('::',1)[0]
        if file not in POSTGRES_PARAMETERIZED_FILES:
            raise ValueError('Unexpected PostgreSQL qualification collection')
        if node in SQLITE_ONLY_PARAMETERIZATIONS:
            excluded.append({'nodeid':node,'reason':SQLITE_ONLY_PARAMETERIZATIONS[node]})
            continue
        parameters=node.rsplit('[',1)[-1].removesuffix(']').split('-') if '[' in node else []
        if 'postgres' in parameters or file==POSTGRES_PARAMETERIZED_FILES[0] and not parameters:
            selected.append(node)
        else:
            excluded.append({'nodeid':node,'reason':'sqlite_fixture' if 'sqlite' in parameters
                             else 'no_postgres_fixture'})
    for file in POSTGRES_PARAMETERIZED_FILES:
        if not any(node.startswith(file+'::') and '[' in node for node in selected):
            raise ValueError('A required PostgreSQL fixture was not collected')
    return selected,excluded


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--binary-dir',type=Path,default=Path('/usr/lib/postgresql/16/bin'))
    parser.add_argument('--timeout-seconds',type=int,default=1200,
        help='Whole QA batch deadline; does not change application, benchmark or tool limits')
    args=parser.parse_args(argv)
    if not 60<=args.timeout_seconds<=3600:
        parser.error('--timeout-seconds must be between 60 and 3600')
    if args.output.exists():raise ValueError('Qualification report must be a new file')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    report={'version':1,'status':'running','temporary_cluster':True,'existing_source_services_started':False,
            'customer_sources_contacted':False,'paid_models_called':0,'application_role_nonowner':True,
            'migration_role_separate':True,'tests':[]}
    product=json.loads((ROOT/'src/harness/product_manifest.json').read_text())
    report.update(product_version=product['version'],state_schema=product['state_schema'])
    report['batch_timeout_seconds']=args.timeout_seconds
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    started=time.monotonic();running=False
    root=Path(tempfile.mkdtemp(prefix='harness-shared-state-qa-'))
    try:
        data=root/'data';socket=root/'socket';socket.mkdir(mode=0o700)
        environment=dict(os.environ)
        def pg(name,*arguments):
            process=subprocess.run([str(args.binary_dir/name),*map(str,arguments)],capture_output=True,env=environment,timeout=120)
            if process.returncode:raise RuntimeError('Disposable PostgreSQL '+name+' failed')
        try:
            pg('initdb','-D',data,'--auth-local=trust','--auth-host=reject','--no-locale','-E','UTF8')
            # A failed/timeout start can still have spawned a server. Treat
            # every start attempt as live until a stop is confirmed.
            running=True
            pg('pg_ctl','-D',data,'-l',root/'server.log','-o',"-k "+str(socket)+" -p 55483 -h ''",'start')
            import psycopg2
            from psycopg2.extensions import make_dsn
            operator=make_dsn(host=str(socket),port=55483,dbname='postgres')
            with psycopg2.connect(operator) as db,db.cursor() as cursor:
                cursor.execute('CREATE ROLE harness_state_qa_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE')
            environment.update(HARNESS_PERSISTENCE_TEST_DSN=make_dsn(host=str(socket),port=55483,dbname='postgres',user='harness_state_qa_app'),
                HARNESS_PERSISTENCE_TEST_MIGRATION_DSN=operator,HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE='harness_state_qa_app',
                HARNESS_RELATION_TEST_DSN=make_dsn(host=str(socket),port=55483,dbname='postgres',user='harness_state_qa_app'))
            collection=subprocess.run([sys.executable,'-m','pytest','--collect-only','-q',*POSTGRES_PARAMETERIZED_FILES],
                cwd=ROOT,env=environment,capture_output=True,text=True,timeout=120)
            if collection.returncode:
                args.output.with_suffix('.collection-output.txt').write_text(collection.stdout[-200000:]+collection.stderr[-20000:])
                raise RuntimeError('PostgreSQL qualification collection failed')
            nodeids=[line.strip() for line in collection.stdout.splitlines()
                     if any(line.startswith(file+'::') for file in POSTGRES_PARAMETERIZED_FILES)]
            selected,excluded=select_postgres_cases(nodeids)
            report['selection']={'postgres_parameterizations':selected,'explicit_postgres_cases':list(POSTGRES_EXPLICIT_CASES),
                                 'excluded_non_postgres_cases':excluded,
                                 'unexpected_skips_allowed':False}
            junit=root/'junit.xml'
            tests=['tests/test_relations_postgres_execution.py','tests/test_postgres_persistence.py','tests/test_context_postgres.py','tests/product/test_api_postgres_integration.py',
                   'tests/product/test_native_auth_ha.py','tests/test_ledger_degradation_scope.py',
                   'tests/product/test_product_sql_policies.py',
                   'tests/product/test_product_rls_regressions.py',
                   'tests/test_knowledge_postgres.py',
                   'tests/test_knowledge_architecture_golden.py',
                   'tests/test_state_connection_failure.py',
                   'tests/test_request_runs.py::test_late_reviewer_sql_cannot_enter_next_question_score_real_runtime_and_ledger',
                   *POSTGRES_EXPLICIT_CASES,
                   *selected]
            pytest_temporary=root/'pytest'
            process=subprocess.run([sys.executable,'-m','pytest','-q',*tests,'--junitxml='+str(junit),
                                    '--basetemp='+str(pytest_temporary)],
                                   cwd=ROOT,env=environment,capture_output=True,text=True,timeout=args.timeout_seconds)
            report['observations']={'performance_qualified':False,'ha_api_benchmarks':[],'diagnostics':[]}
            evidence=list(pytest_temporary.glob('**/api-benchmark.json'))
            evidence+=list(pytest_temporary.glob('**/api-benchmark-failure-*.json'))
            evidence+=list(pytest_temporary.glob('**/api-benchmark-worker-*.log'))
            for index,path in enumerate(sorted(evidence)):
                raw=path.read_bytes()
                if len(raw)>200000:raise ValueError('Synthetic QA evidence exceeds the receipt limit')
                destination=args.output.with_name(args.output.stem+'.evidence-'+str(index)+'-'+path.name)
                with destination.open('xb') as stream:stream.write(raw)
                entry={'file':destination.name,'sha256':hashlib.sha256(raw).hexdigest()}
                if path.name=='api-benchmark.json':
                    entry['measurements']=json.loads(raw)
                    report['observations']['ha_api_benchmarks'].append(entry)
                else:report['observations']['diagnostics'].append(entry)
            parsed=ET.parse(junit).getroot()
            report['tests']=[{'name':item.get('name'),'suite':item.get('classname'),
                              'status':'failed' if item.find('failure') is not None or item.find('error') is not None
                                       else 'skipped' if item.find('skipped') is not None else 'passed',
                              'seconds':float(item.get('time','0'))} for item in parsed.iter('testcase')]
            report['passed']=sum(item['status']=='passed' for item in report['tests'])
            report['failed']=sum(item['status']=='failed' for item in report['tests'])
            report['skipped']=sum(item['status']=='skipped' for item in report['tests'])
            report['status']='passed' if process.returncode==0 and report['tests'] and report['skipped']==0 else 'failed'
            if process.returncode:
                # Only explicitly synthetic fixtures run in this recipe. Keep
                # failures reviewable, without dumping inherited environment.
                args.output.with_suffix('.test-output.txt').write_text(process.stdout[-200000:]+process.stderr[-20000:])
        except Exception as error:
            report['status']='failed';report['error_type']=type(error).__name__
            if isinstance(error,subprocess.TimeoutExpired):
                def decoded(value):
                    return value.decode('utf-8','replace') if isinstance(value,bytes) else value or ''
                args.output.with_suffix('.timeout-output.txt').write_text(
                    decoded(error.stdout)[-200000:]+decoded(error.stderr)[-20000:])
        finally:
            if running:
                try:
                    pg('pg_ctl','-D',data,'-m','immediate','stop')
                    running=False
                    report['cluster_stopped']=True
                except Exception as error:
                    report.update(status='failed',cluster_stop_failed=True,
                                  cluster_stop_error_type=type(error).__name__)
    finally:
        # Never remove the data/socket/logs of an unconfirmed live server.
        # mkdtemp deliberately has no automatic TemporaryDirectory finalizer.
        if running:
            report.update(status='failed',cleanup_operator_required=True,
                          retained_cluster_directory=str(root))
        else:
            try:
                shutil.rmtree(root)
                report['cleanup_operator_required']=False
            except Exception as error:
                report.update(status='failed',cleanup_operator_required=True,
                              cleanup_error_type=type(error).__name__,
                              retained_cluster_directory=str(root))
        report['seconds']=round(time.monotonic()-started,3)
        args.output.write_text(json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2)+'\n')
    print(json.dumps({key:report.get(key) for key in ('status','passed','failed','skipped','seconds')},sort_keys=True))
    return 0 if report['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
