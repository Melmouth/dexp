"""A disposable QA cluster is removed only after its stop is confirmed."""
import importlib.util
import json
from pathlib import Path
import subprocess

import psycopg2
import pytest


@pytest.fixture
def qualifier(tmp_path,monkeypatch):
    script=Path(__file__).resolve().parents[1]/'tools/qualify_shared_persistence.py'
    spec=importlib.util.spec_from_file_location('shared_qualification_cleanup_fixture',script)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root=tmp_path/'private-qa-cluster'
    output=tmp_path/'report.json'
    calls=[]
    faults={'start':False,'stop':None,'tests':False,'collection':False,'test_timeout':False}

    def directory(**_kwargs):
        root.mkdir(mode=0o700)
        return str(root)

    class Database:
        def __enter__(self):return self
        def __exit__(self,*_args):pass
        def cursor(self):return self
        def execute(self,*_args):pass

    def run(command,**_kwargs):
        name=Path(command[0]).name
        calls.append((name,command[-1]))
        if command[1:3]==['-m','pytest']:
            if '--collect-only' in command:
                if faults['collection']:
                    return subprocess.CompletedProcess(command,1,stdout='synthetic collection failure',stderr='')
                frozen,authority,adversarial,*additional=module.POSTGRES_PARAMETERIZED_FILES
                nodes=[frozen+'::test_snapshot_has_no_rows_and_covers_policies_native_ddl_and_fence',
                    frozen+'::test_head_two_upgrade_preserves_rows_and_fences_preopened_writer[sqlite]',
                    frozen+'::test_head_two_upgrade_preserves_rows_and_fences_preopened_writer[postgres]',
                    authority+'::test_raw_product_sql_hides_known_history_after_canonical_acl_revocation[sqlite]',
                    authority+'::test_raw_product_sql_hides_known_history_after_canonical_acl_revocation[postgres]',
                    adversarial+'::test_private_proposal_details_stay_private_in_stream_history_and_direct_content[sqlite]',
                    adversarial+'::test_private_proposal_details_stay_private_in_stream_history_and_direct_content[postgres]',
                    adversarial+'::test_named_mcp_reads_original_md_pdf_with_locators_and_current_read_acl[pdf]']
                nodes.extend(file+'::test_fixture['+backend+']' for file in additional
                             for backend in ('sqlite','postgres'))
                return subprocess.CompletedProcess(command,0,stdout='\n'.join(nodes)+'\n',stderr='')
            faults['observed_batch_timeout']=_kwargs['timeout']
            if faults['test_timeout']:
                raise subprocess.TimeoutExpired(command,_kwargs['timeout'],
                    output=b'fixture progress before timeout',stderr=b'fixture diagnostic')
            target=Path(next(item.split('=',1)[1] for item in command if item.startswith('--junitxml=')))
            pytest_temporary=Path(next(item.split('=',1)[1] for item in command if item.startswith('--basetemp=')))
            pytest_temporary.mkdir()
            (pytest_temporary/'api-benchmark.json').write_text(json.dumps({
                'conversations':20,'performance_qualified':False,'lost_final_responses':0,'burst_lease_reclaims':0}))
            failure='<failure>synthetic test failure</failure>' if faults['tests'] else ''
            target.write_text('<testsuite><testcase classname="synthetic" name="fixture" time="0">'+failure+'</testcase></testsuite>')
            return subprocess.CompletedProcess(command,int(faults['tests']),stdout='',stderr='')
        if name=='initdb':
            (root/'data').mkdir()
            (root/'data'/'PG_VERSION').write_text('16\n')
        if name=='pg_ctl' and command[-1]=='start':
            (root/'data'/'postmaster.pid').write_text('synthetic-private-qa-owner\n')
            if faults['start']:return subprocess.CompletedProcess(command,1,stdout=b'',stderr=b'')
        if name=='pg_ctl' and command[-1]=='stop':
            if faults['stop']=='timeout':raise subprocess.TimeoutExpired(command,120)
            if faults['stop']=='exit':return subprocess.CompletedProcess(command,1,stdout=b'',stderr=b'')
            (root/'data'/'postmaster.pid').unlink()
        return subprocess.CompletedProcess(command,0,stdout=b'',stderr=b'')

    monkeypatch.setattr(module.tempfile,'mkdtemp',directory)
    monkeypatch.setattr(module.subprocess,'run',run)
    monkeypatch.setattr(psycopg2,'connect',lambda *_args,**_kwargs:Database())
    return module,root,output,calls,faults


@pytest.mark.parametrize('failure',['exit','timeout'])
def test_stop_failure_preserves_cluster_and_overrides_passed_tests(qualifier,failure):
    module,root,output,calls,faults=qualifier
    faults['stop']=failure
    assert module.main(['--output',str(output)])==1
    report=json.loads(output.read_text())
    assert report['passed']==1 and report['failed']==0
    assert report['status']=='failed' and report['cluster_stop_failed']
    assert report['cleanup_operator_required']
    assert report['retained_cluster_directory']==str(root)
    assert (root/'data'/'postmaster.pid').is_file()
    assert root.stat().st_mode & 0o077==0
    assert ('pg_ctl','stop') in calls


def test_confirmed_stop_removes_only_its_own_cluster(qualifier):
    module,root,output,calls,_faults=qualifier
    unrelated=root.parent/'unrelated-service';unrelated.mkdir()
    (unrelated/'retained').write_text('leave alone')
    assert module.main(['--output',str(output)])==0
    report=json.loads(output.read_text())
    assert report['status']=='passed' and report['cluster_stopped']
    assert report['cleanup_operator_required'] is False
    assert report['selection']['unexpected_skips_allowed'] is False
    assert len(report['selection']['postgres_parameterizations'])==len(module.POSTGRES_PARAMETERIZED_FILES)+1
    assert len(report['selection']['excluded_non_postgres_cases'])==len(module.POSTGRES_PARAMETERIZED_FILES)+1
    assert report['selection']['explicit_postgres_cases']==list(module.POSTGRES_EXPLICIT_CASES)
    assert report['observations']['performance_qualified'] is False
    observed=report['observations']['ha_api_benchmarks'][0]
    assert observed['measurements']['conversations']==20
    assert (output.parent/observed['file']).is_file()
    assert not root.exists() and (unrelated/'retained').read_text()=='leave alone'
    assert ('pg_ctl','stop') in calls


def test_failed_start_still_stops_or_retains_a_potentially_running_server(qualifier):
    module,root,output,calls,faults=qualifier
    faults.update(start=True,stop='exit')
    assert module.main(['--output',str(output)])==1
    report=json.loads(output.read_text())
    assert report['status']=='failed' and report['cleanup_operator_required']
    assert report['cluster_stop_failed']
    assert (root/'data'/'postmaster.pid').is_file()
    assert ('pg_ctl','stop') in calls


def test_test_failure_is_reported_after_confirmed_cleanup(qualifier):
    module,root,output,_calls,faults=qualifier
    faults['tests']=True
    assert module.main(['--output',str(output)])==1
    report=json.loads(output.read_text())
    assert report['status']=='failed' and report['failed']==1
    assert report['cluster_stopped'] and not report['cleanup_operator_required']
    assert not root.exists()


def test_collection_failure_is_reported_and_owned_cluster_is_stopped(qualifier):
    module,root,output,calls,faults=qualifier
    faults['collection']=True
    assert module.main(['--output',str(output)])==1
    report=json.loads(output.read_text())
    assert report['status']=='failed' and report['error_type']=='RuntimeError'
    assert report['cluster_stopped'] and not report['cleanup_operator_required']
    assert ('pg_ctl','stop') in calls and not root.exists()
    assert output.with_suffix('.collection-output.txt').read_text()=='synthetic collection failure'


def test_batch_deadline_is_explicit_and_timeout_preserves_failure_and_cleanup(qualifier):
    module,root,output,calls,faults=qualifier
    faults['test_timeout']=True
    assert module.main(['--output',str(output),'--timeout-seconds','300'])==1
    report=json.loads(output.read_text())
    assert report['status']=='failed' and report['error_type']=='TimeoutExpired'
    assert report['batch_timeout_seconds']==faults['observed_batch_timeout']==300
    assert report['cluster_stopped'] and not root.exists()
    assert ('pg_ctl','stop') in calls
    assert output.with_suffix('.timeout-output.txt').read_text()==(
        'fixture progress before timeoutfixture diagnostic')


@pytest.mark.parametrize('budget',['59','3601'])
def test_invalid_batch_deadline_fails_before_creating_any_cluster(qualifier,budget):
    module,root,output,calls,_faults=qualifier
    with pytest.raises(SystemExit) as caught:
        module.main(['--output',str(output),'--timeout-seconds',budget])
    assert caught.value.code==2 and not calls and not root.exists() and not output.exists()
