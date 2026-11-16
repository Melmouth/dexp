"""Qualification receipts must never leave a stale successful result after failure."""
import importlib.util
import json
from pathlib import Path

import pytest


def test_disposable_postgres_startup_failure_replaces_stale_success_and_cleans_state(tmp_path, monkeypatch):
    path=Path(__file__).resolve().parents[2]/'tools/qualify_product_postgres.py'
    spec=importlib.util.spec_from_file_location('_product_pg_qualification',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    monkeypatch.setattr(module,'pg_bin',lambda name:str(tmp_path/('missing-'+name)))
    temporary=tmp_path/'cluster'
    def make_directory(*args,**kwargs):
        temporary.mkdir()
        return str(temporary)
    monkeypatch.setattr(module.tempfile,'mkdtemp',make_directory)
    output=tmp_path/'result.json';output.write_text(json.dumps({'status':'passed','stale':True}))
    with pytest.raises(FileNotFoundError):module.qualify(output)
    report=json.loads(output.read_text())
    assert report['status']=='failed' and report['error_type']=='FileNotFoundError'
    assert report['cluster_stopped'] and not report['existing_source_services_started']
    assert 'stale' not in report
    assert not temporary.exists()


def test_shared_state_recipe_selects_postgres_fixtures_without_hiding_sqlite_import_tests():
    path=Path(__file__).resolve().parents[2]/'tools/qualify_shared_persistence.py'
    spec=importlib.util.spec_from_file_location('_shared_state_selection',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    frozen,authority,adversarial,read_evaluation,*reassessment=module.POSTGRES_PARAMETERIZED_FILES
    nodes=[frozen+'::test_declaration',frozen+'::test_sqlite_import_is_preserved[postgres]',
           frozen+'::test_sqlite_import_is_preserved[sqlite]',
           authority+'::test_permissions[postgres-False]',authority+'::test_permissions[sqlite-False]',
           adversarial+'::test_privacy[postgres]',adversarial+'::test_privacy[sqlite]',
           adversarial+'::test_pdf_local[pdf]',
           read_evaluation+'::test_revalidation_uses_new_transaction_after_concurrent_revocation[postgres-True]',
           read_evaluation+'::test_revalidation_uses_new_transaction_after_concurrent_revocation[sqlite-True]']
    extra_selected=[file+'::test_reassessment[postgres]' for file in reassessment]
    extra_excluded=[file+'::test_reassessment[sqlite]' for file in reassessment]
    nodes.extend(extra_selected+extra_excluded)
    selected,excluded=module.select_postgres_cases(nodes)
    assert selected==[nodes[0],nodes[1],nodes[3],nodes[5],nodes[8],*extra_selected]
    assert {item['nodeid'] for item in excluded}=={nodes[2],nodes[4],nodes[6],nodes[7],nodes[9],*extra_excluded}
    assert 'tests/product/test_reassessment_revisions.py' in reassessment
    assert module.POSTGRES_EXPLICIT_CASES == (
        'tests/product/test_welcome.py::test_postgres_two_replicas_race_commits_one_welcome_and_receipt',)
    with pytest.raises(ValueError,match='required PostgreSQL fixture'):
        module.select_postgres_cases(nodes[:5])


def test_postgres_recipe_excludes_only_the_explicit_sqlite_without_rls_case():
    import importlib.util
    from pathlib import Path
    path=Path(__file__).resolve().parents[2]/'tools/qualify_shared_persistence.py'
    spec=importlib.util.spec_from_file_location('postgres_qualification_exact_exclusion',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    nodes=[file+'::test_current_source[postgres]' for file in module.POSTGRES_PARAMETERIZED_FILES]
    excluded_case=next(iter(module.SQLITE_ONLY_PARAMETERIZATIONS))
    selected,excluded=module.select_postgres_cases(nodes+[excluded_case])
    assert selected==nodes
    assert excluded==[{'nodeid':excluded_case,'reason':module.SQLITE_ONLY_PARAMETERIZATIONS[excluded_case]}]
    assert any(node.startswith('tests/product/test_comparison_receipts.py::') for node in selected)


def test_connector_qualification_checks_exact_audited_total_instead_of_text(tmp_path):
    from decimal import Decimal
    import sqlite3
    from harness.app import create_app
    from harness.config import Config
    spec = importlib.util.spec_from_file_location('_exact_connector_measurement',
        Path(__file__).resolve().parents[2] / 'tools/qualify_product_postgres.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    database = tmp_path / 'source.sqlite3'
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE measures(value INTEGER)')
        connection.execute('INSERT INTO measures VALUES (160)')
    runtime = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True,
        sources={'client': {'driver': 'sqlite', 'location': str(database)}},
        grants=('read', 'legacy'), authorization={'mode': 'trusted'}))
    try:
        result = runtime.call('legacy.execute_sql', {
            'db': 'client', 'sql': 'SELECT sum(value) AS total FROM measures'})
        assert result.ok
        assert module.exact_total(runtime, result, Decimal('160'))
        assert not module.exact_total(runtime, result, Decimal('60'))
    finally:
        runtime.store.close()
