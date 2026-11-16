import ast
from pathlib import Path
import sqlite3

import pytest

from harness.compat import LegacyBridge
from harness.core import Registry, Runtime


def test_all_original_tools_have_registered_compatibility_contracts(tmp_path):
    manifest = LegacyBridge.manifest()
    assert len(manifest) == 72
    registry = Registry()
    LegacyBridge(tmp_path).register(registry)
    assert len(registry.describe()) == 72
    assert not registry.get('legacy.file_join').read_only
    assert not registry.get('legacy.doc_confirm').read_only
    assert registry.get('legacy.doc_confirm').permission == 'legacy.approve'


def test_named_runtime_has_no_dynamic_historical_server_bootstrap():
    root = Path(__file__).parents[1] / 'src/harness/compat'
    assert not (root / 'worker.py').exists()
    tree = ast.parse((root / 'bridge.py').read_text())
    assert not any(isinstance(node,ast.ImportFrom) and 'legacy.scripts' in (node.module or '') for node in ast.walk(tree))



@pytest.fixture
def bridge(tmp_path):
    pytest.importorskip('psycopg2')
    return LegacyBridge(tmp_path)


def test_compat_actual_catalog_is_empty_and_knowledge_persists(bridge):
    result = bridge.call('km_stats', {})
    assert result.ok, result.to_dict()
    assert 'Total : 0' in result.data['text']
    result = bridge.call('km_add', {'source_schema': 'main', 'source_table': 'orders', 'source_column': 'id',
        'target_schema': 'main', 'target_table': 'raw_orders', 'target_column': 'id', 'cardinality': '1:1'}, grants=('legacy.write',), idempotency_key='add-join')
    assert result.ok
    assert 'Total : 1' in bridge.call('km_stats', {}).data['text']
    with sqlite3.connect(bridge.state_path / 'catalog.sqlite3') as db:
        present = db.execute("SELECT 1 FROM sqlite_master WHERE name='freshness_schema_default'").fetchone()
        assert present is None or db.execute('SELECT COUNT(*) FROM freshness_schema_default').fetchone()[0] == 0


def test_compat_gates_and_cost_seeds(bridge):
    assert 'INACTIVE' in bridge.call('preprod_status', {}).data['text']
    assert bridge.call('preprod_activate', {'confirm': 'HERE BE DRAGONS'}, grants=('legacy.write',), idempotency_key='activate').ok
    assert 'INACTIVE' not in bridge.call('preprod_status', {}).data['text']
    assert bridge.call('preprod_deactivate', {}, grants=('legacy.write',), idempotency_key='deactivate').ok
    assert 'INACTIVE' in bridge.call('preprod_status', {}).data['text']
    assert '0 lignes tarifaires' in bridge.call('cost_lookup', {}).data['text']


def test_compat_reads_actual_csv_and_blocks_missing_file(bridge):
    path = bridge.workspace / 'sample.csv'
    path.write_text('id,name\n1,Alice\n2,Bob\n')
    result = bridge.call('file_read', {'path': str(path), 'limit': 1})
    assert result.ok, result.to_dict()
    assert 'Alice' in result.data['text']
    assert not bridge.call('file_read', {'path': str(path) + '.absent'}).ok


def test_compat_permissions_before_worker_start(tmp_path):
    registry = Registry()
    LegacyBridge(tmp_path).register(registry)
    runtime = Runtime(registry, grants=['read'])
    assert not runtime.call('legacy.km_stats', {}).ok
    assert not (tmp_path / '.harness/legacy').exists()


@pytest.mark.parametrize('timeout',[0,-1,True,float('nan'),float('inf')])
def test_compat_rejects_invalid_deadline_configuration(tmp_path, timeout):
    with pytest.raises(ValueError, match='timeout'):
        LegacyBridge(tmp_path, timeout=timeout)


def test_compat_arbitrary_source_annotation(bridge):
    bridge.sources = {'warehouse': 'WAREHOUSE_DSN'}
    result = bridge.call('doc_add', {'scope': 'table', 'db': 'warehouse', 'schema_name': 'main',
        'table_name': 'orders', 'category': 'rule', 'content': 'Net amount excludes taxes'}, grants=('legacy.write',), idempotency_key='add-note')
    assert result.ok, result.to_dict()
    result = bridge.call('doc_lookup', {'db': 'warehouse', 'schema_name': 'main', 'table_name': 'orders'})
    assert result.ok and 'Net amount' in result.data['text']


def test_sample_compiler_quotes_identifiers_and_uses_explicit_current_scope():
    from harness.data.sampling import sample_statement
    plain = sample_statement('public', 'orders', ['id'], dialect='postgres', seed='fixture')
    assert '_record_end_date' not in plain
    history = sample_statement('public','orders',['id','_record_end_date'],
        dialect='postgres',seed='fixture',current=True)
    assert '"_record_end_date" IS NULL' in history
    quoted = sample_statement('public; DROP TABLE users', 'orders', ['id'],dialect='postgres',seed='fixture')
    assert '"public; DROP TABLE users"."orders"' in quoted
    with pytest.raises(ValueError):
        sample_statement('public\x00','orders',['id'],dialect='postgres',seed='fixture')


@pytest.mark.parametrize('sql', [
    'COMMIT; SET default_transaction_read_only=off; SELECT 1',
    'SELECT 1; SELECT 2',
    "SELECT set_config('default_transaction_read_only','off',false)",
    'WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x',
])
def test_recovered_sql_gate_rejects_transaction_escape(sql):
    from harness.sql_policy import validate_readonly_sql
    with pytest.raises(ValueError):
        validate_readonly_sql(sql)


def test_recovered_quality_never_scores_missing_evidence_as_perfect(tmp_path):
    from harness.analysis.quality import QualityEngine, CompletenessInput
    from harness.analysis.settings import QualityRegistry
    engine = QualityEngine(QualityRegistry(str(tmp_path / 'quality.sqlite3')))
    missing = engine.score_table('warehouse', 'public', 'orders')
    assert missing.global_score is None and missing.coverage == 0
    partial = engine.score_table('warehouse', 'public', 'orders', completeness=CompletenessInput({'amount': 100}))
    assert partial.global_score is None and 0 < partial.coverage < 1
