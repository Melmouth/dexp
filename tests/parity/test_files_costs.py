"""Reference/current comparisons on real local files and consumption fixtures."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import types

import pytest

from .helpers import ROOT, DIRECTORIES, load_module, load_server_functions
from .test_local import normalized

SESSION = '11111111-1111-4111-8111-111111111111'


@pytest.fixture
def costs_pair(tmp_path, monkeypatch):
    projects = tmp_path / 'transcripts'
    project = projects / 'fixture-project'
    project.mkdir(parents=True)
    event = {'type': 'assistant', 'sessionId': SESSION, 'timestamp': '2026-01-01T12:00:00Z',
             'message': {'id': 'msg_parity_1', 'model': 'parity-model',
                         'usage': {'input_tokens': 1000, 'output_tokens': 200,
                                   'cache_creation_input_tokens': 300, 'cache_read_input_tokens': 100}}}
    unknown = {**event, 'message': {'id': 'msg_parity_unknown', 'model': 'unpriced-model',
                                  'usage': {'input_tokens': 100, 'output_tokens': 20}}}
    (project / (SESSION + '.jsonl')).write_text('\n'.join(json.dumps(x) for x in [event, event, unknown]) + '\n')
    result = []
    for variant in ('reference', 'current'):
        if variant == 'reference':
            costs = load_module('cost_registry')
            usage = load_module('usage_tracker')
            render = load_module('usage_render')
            codeburn = load_module('codeburn_bridge')
            monkeypatch.setattr(costs.CostRegistry, '_seed_if_empty', lambda *args: None)
            monkeypatch.setattr(costs, 'CURRENT_USER', 'parity-user')
            monkeypatch.setattr(usage, 'CURRENT_USER', 'parity-user')
        else:
            from harness.telemetry import cost_registry as costs, usage_tracker as usage
            from harness.telemetry import codeburn_bridge as codeburn
            monkeypatch.setattr(costs, 'current_actor', lambda: 'parity-user')
            monkeypatch.setattr(usage, 'current_actor', lambda: 'parity-user')
        path = tmp_path / (variant + '-cost.sqlite3')
        registry = costs.CostRegistry(str(path))
        registry.set_price('parity-model', 2, 10, source='fixture', effective_from='2026-01-01')
        tracker = usage.UsageTracker(registry, projects_dir=projects)
        bridge = types.SimpleNamespace(export=lambda **kwargs: codeburn.CodeburnResult(False, reason='fixture unavailable'))
        if variant == 'reference':
            server = load_server_functions('reference', {
                '_usage': lambda registry=registry, tracker=tracker: (registry, tracker), '_render': render,
                '_codeburn_bridge': lambda bridge=bridge: bridge,
                'compare_models': codeburn.compare_models, '_usage_cache': {},
            })
        else:
            from harness.compat.auxiliary import CanonicalAuxiliary
            from harness.access import SourceAccessPolicy
            server = CanonicalAuxiliary(None, tmp_path, tmp_path/'modern', SourceAccessPolicy())
            server.usage._registry, server.usage._tracker, server.usage._codeburn = registry, tracker, bridge
        result.append((server, registry, tracker))
    return result


COST_CASES = [
    ('usage_session_cost', {'session_id': SESSION}),
    ('usage_report', {'days': 0, 'group_by': 'both'}),
    ('usage_top_sessions', {'days': 0}),
    ('usage_compare_codeburn', {'days': 0}),
    ('usage_refresh_cache', {}),
    ('cost_lookup', {'model': 'parity-model'}),
    ('cost_lookup', {'model': 'unpriced-model'}),
    ('cost_set_price', {'model_key': 'second-model', 'input_per_mtok': 3, 'output_per_mtok': 12, 'source': 'fixture'}),
    ('cost_set_rse_factor', {'model_key': 'parity-model', 'wh_per_mtok_input': 10, 'source': 'fixture', 'zone': 'TEST'}),
    ('cost_set_carbon_intensity', {'zone': 'TEST', 'gco2e_per_kwh': 30, 'year': 2026, 'source': 'fixture'}),
    ('cost_rse_report', {}),
]


@pytest.mark.parametrize(('tool', 'arguments'), COST_CASES, ids=[f'{n}-{i}' for i, (n, _) in enumerate(COST_CASES)])
def test_cost_tools_match_reference(costs_pair, tool, arguments):
    reference, old_registry, _ = costs_pair[0]
    modern, new_registry, _ = costs_pair[1]
    text = getattr(reference, tool)(**arguments)
    assert 'impossible :' not in text
    result = modern.call(tool, arguments)
    assert result.ok, result.to_dict()
    from harness.results import validate_tool_result
    validate_tool_result(result.data, tool)
    # Compare the complete persisted business values, not abbreviated presentation.
    for method in ('list_prices','list_rse','list_carbon_intensity'):
        assert normalized(getattr(old_registry,method)()) == normalized(getattr(new_registry,method)())
    if tool.startswith('usage_') and tool not in {'usage_refresh_cache','usage_compare_codeburn'}:
        payload=result.data['data']
        aggregate = payload.get('aggregate') or payload['sessions'][0]['aggregate']
        assert aggregate['api_calls'] == 2 and aggregate['unpriced_calls'] == 1
        assert aggregate['cost_usd'] == pytest.approx(.00477)


def test_usage_deduplication_unknown_model_and_prices_persist(costs_pair):
    aggregates = []
    for _, registry, tracker in costs_pair:
        aggregate = tracker.report(days=0)
        assert aggregate.api_calls == 2
        assert aggregate.unpriced_calls == 1
        assert aggregate.cost_usd == pytest.approx(0.00477)
        aggregates.append(asdict(aggregate))
        # A fresh instance must read the changed tariff and price the same records.
        registry.set_price('parity-model', 4, 20, source='updated fixture')
        reopened = type(registry)(registry.db_path)
        assert reopened.get_price('parity-model').per_mtok['input'] == 4
    assert aggregates[0] == aggregates[1]


def test_perf_report_computes_same_statistics_from_jsonl(tmp_path, monkeypatch):
    logs = tmp_path / 'logs'
    logs.mkdir()
    (logs / 'mcp_fixture.jsonl').write_text('\n'.join(json.dumps(e) for e in [
        {'event': 'call', 'tool': 'profile_table'},
        {'event': 'result', 'tool': 'profile_table', 'duration_ms': 10},
        {'event': 'error', 'tool': 'profile_table', 'duration_ms': 30},
        {'event': 'result', 'tool': 'search_columns', 'duration_ms': 5},
    ]) + '\nnot valid json\n')
    outputs = []
    for variant in ('reference', 'current'):
        parent = load_module('knowledge_manager', 'reference').__package__
        logger = types.ModuleType(parent + '.mcp_logger')
        logger._LOGS_DIR, logger._RETENTION_HOURS = logs, 24
        logger.log_sub_timing = lambda *args, **kwargs: None
        monkeypatch.setitem(sys.modules, logger.__name__, logger)
        if variant == 'reference':
            module = load_module('mcp_perf', variant)
            monkeypatch.setattr(module, '_LOGS_DIR', logs)
        else:
            from harness.telemetry import mcp_perf as module
            monkeypatch.setattr(module, '_logs_dir', lambda: logs)
        stats = module.aggregate(hours=0)
        assert stats['profile_table'].count == 2
        assert stats['profile_table'].errors == 1
        assert stats['profile_table'].p50 == 20
        outputs.append(module.render_report(stats, hours=0))
    assert outputs[0] == outputs[1]


def test_demonstrability_from_actual_sqlite_ledger_matches(tmp_path, monkeypatch):
    """Keep four reference dimensions; remove unsourced global cache-age assurance."""
    outputs, reports = [], []
    for variant in ('reference', 'current'):
        if variant == 'reference':
            ledger = load_module('evidence_ledger', variant)
            monkeypatch.setattr(ledger, '_SESSION_ID', 'parity-session')
        else:
            from harness.telemetry import evidence_ledger as ledger
            monkeypatch.setattr(ledger, 'current_session', lambda: 'parity-session')
        monkeypatch.setattr(ledger, '_local', threading.local())
        monkeypatch.setattr(ledger, '_get_db_path', lambda variant=variant: str(tmp_path / f'{variant}-evidence.sqlite3'))
        ledger.reset_degradation_for_tests()
        for tool, cid in [('profile_table', 'first'), ('execute_sql', 'second')]:
            ledger.record_tool_call(tool, {'db':'dwh', 'schema': 'public', 'table': 'orders'}, 'ok', call_id=cid)
            ledger.record_evidence(cid, 'sql', 'public.orders', db='dwh', sql='SELECT count(*) FROM public.orders', row_count=1, population=3)
        if variant == 'reference':
            demon = load_module('demonstrability_score', variant)
        else:
            from harness.telemetry import demonstrability_score as demon
        collect = demon.collect_from_ledger
        def captured_report(*args, collect=collect, **kwargs):
            report = collect(*args, **kwargs)
            reports.append(report)
            return report
        monkeypatch.setattr(demon, 'collect_from_ledger', captured_report)
        report = demon.collect_from_ledger('parity-session', column_index_age_hours=1, etl_snapshot_age_hours=2)
        outputs.append(normalized(demon.format_report(report)))
        with sqlite3.connect(ledger._get_db_path()) as connection:
            assert connection.execute('SELECT count(*) FROM tool_call').fetchone()[0] == 2
            assert connection.execute('SELECT count(*) FROM evidence').fetchone()[0] == 2
    reference, current = reports
    assert [dimension.name for dimension in reference.dimensions] == [
        dimension.name for dimension in current.dimensions] == [
            'provenance', 'measurement_quality', 'information_loss', 'freshness', 'reproducibility']
    reference_dimensions = {dimension.name: asdict(dimension) for dimension in reference.dimensions}
    current_dimensions = {dimension.name: asdict(dimension) for dimension in current.dimensions}
    # Existing intentional wording repair: raw SQL lies outside the explicit
    # target provenance metric, rather than proving that no table was queried.
    precise_limit = ('Aucun accès à cible explicite couvert par cette dimension dans ce tour ; '
                     'execute_sql et execute_sql_batch ne sont pas évalués ici')
    assert precise_limit in outputs[1]
    assert current_dimensions['provenance']['details'] == (precise_limit,)
    current_dimensions['provenance']['details'] = reference_dimensions['provenance']['details']
    for name in ('provenance', 'measurement_quality', 'information_loss', 'reproducibility'):
        assert current_dimensions[name] == reference_dimensions[name]
    # No frozen Result.methodology proof exists in this historical ledger.
    # Recent global index/ETL ages therefore establish no catalogue assurance.
    assert reference_dimensions['freshness']['measured'] is True
    assert current_dimensions['freshness']['measured'] is False
    assert current_dimensions['freshness']['applicable'] is True
    assert current_dimensions['freshness']['score'] == 0.0
    assert current_dimensions['freshness']['verdict'] == 'N/A'
    assert 'garantie catalogue absente ou incomplète' in current_dimensions['freshness']['reason']
    assert reference.coverage == 0.5 and current.coverage == 0.2857
    assert 'couverture de 50%' in outputs[0] and 'couverture de 29%' in outputs[1]
    assert reference.global_score is current.global_score is None
    assert reference.grade == current.grade == '?'
    assert reference.not_applicable == current.not_applicable
    for field in ('session_id', 'since_ts', 'since_call_id_resolved', 'calls_in_window', 'last_call_id'):
        assert getattr(reference, field) == getattr(current, field)


def file_server(variant):
    if variant == 'reference':
        return load_server_functions(variant, {'_FILE_CLI_PATH': str(DIRECTORIES[variant].parent / 'data_files_cli.py')})
    from harness.files.service import call, TOOLS
    from harness.compat import LegacyBridge
    server = types.SimpleNamespace(fetch_rows_bounded=None)
    contracts = {tool['name']: tool for tool in LegacyBridge.manifest()}
    def named(name):
        fields = [argument['name'] for argument in contracts[name]['arguments']]
        def execute(*args, **kwargs):
            arguments = dict(zip(fields, args), **kwargs)
            result = call(name, arguments, Path(os.environ['HARNESS_REPO_ROOT']), server.fetch_rows_bounded)
            return result.data['text'] if result.ok else '❌ ' + result.error.code
        return execute
    for name in TOOLS:
        setattr(server, name, named(name))
    return server


@pytest.mark.parametrize('extension', ['csv', 'xlsx'])
@pytest.mark.parametrize(('tool', 'arguments'), [('file_inspect', {}), ('file_read', {'columns': 'name', 'offset': 1, 'limit': 1}), ('file_search', {'query': 'alice', 'column': 'name'})])
def test_file_read_tools_match_on_real_files(tmp_path, monkeypatch, extension, tool, arguments):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(tmp_path))
    path = tmp_path / f'input.{extension}'
    if extension == 'csv':
        path.write_text('id,name\n1,Alice\n2,Bob\n')
    else:
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(['id','name']); book.active.append([1,'Alice']); book.active.append([2,'Bob'])
        book.save(path)
    results = [getattr(file_server(v), tool)(path=str(path), **arguments) for v in ('reference','current')]
    if tool == 'file_inspect':
        # Only the declared additive discovery fields differ. Every historical
        # field, sample, inferred type and pagination fact still matches exactly.
        reference_data, reference_meta = results[0].split('\n\nmeta: ', 1)
        current_data, current_meta = results[1].split('\n\nmeta: ', 1)
        reference_data, reference_meta = json.loads(reference_data), json.loads(reference_meta)
        current_data, current_meta = json.loads(current_data), json.loads(current_meta)
        expected_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        assert current_data.pop('sha256') == current_meta.pop('sha256') == expected_sha
        from harness.spreadsheets import contract_summary
        assert current_data.pop('write_plan') == contract_summary()
        for column in current_data['columns']:
            assert column.pop('inference_only') is True
            assert column.pop('physical_types_sample_only') is False
            assert column.pop('physical_types') == [
                'integer' if extension == 'xlsx' and column['name'] == 'id' else 'string']
        if extension == 'xlsx':
            workbook = current_data.pop('workbook')
            assert workbook['editing_supported'] is True
            assert workbook['sheets'][0]['name'] == current_data['active_sheet']
            assert workbook['sheets'][0]['dimensions'] == 'A1:B3'
            assert workbook['sheets'][0]['formula_count'] == 0
        assert reference_data == current_data
        assert reference_meta == current_meta
    else:
        assert results[0] == results[1]
    assert '❌' not in results[0]


@pytest.mark.parametrize('extension', ['csv', 'xlsx'])
def test_file_writes_and_joins_match_and_failed_batch_is_atomic(tmp_path, monkeypatch, extension):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(tmp_path))
    source = tmp_path / 'source.csv'; source.write_text('id,quantity,price\n1,2,3\n2,4,5\n')
    right = tmp_path / 'right.csv'; right.write_text('id,name\n1,Alice\n2,Bob\n')
    outputs = []
    for variant in ('reference','current'):
        server = file_server(variant)
        target = tmp_path / variant / f'out.{extension}'
        target.parent.mkdir()
        operations = [{'op':'add_computed_column','name':'total','expression':'quantity * price'},
                      {'op':'sort_rows','by':[{'column':'total','order':'desc'}]}]
        result = server.file_write(str(source), ops_json=json.dumps(operations), output=str(target))
        assert '❌' not in result, result
        joined = target.parent / f'joined.{extension}'
        result = server.file_join(str(target), str(right), str(joined), 'id', 'id', how='left')
        assert '❌' not in result, result
        outputs.append(server.file_read(str(joined)))
        before = target.read_bytes()
        result = server.file_write(str(target), ops_json=json.dumps([
            {'op':'add_column','name':'must_not_persist','default':'value'}, {'op':'unknown_operation'}]), overwrite=True)
        assert '❌' in result
        assert target.read_bytes() == before
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize('extension', ['csv', 'xlsx'])
def test_query_export_wrapper_matches_with_injected_rows(tmp_path, monkeypatch, extension):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(tmp_path))
    outputs = []
    for variant in ('reference','current'):
        server = file_server(variant)
        if variant == 'reference':
            scripts = DIRECTORIES[variant].parent
            spec = importlib.util.spec_from_file_location(f'parity_file_paths_{variant}', scripts / 'file_paths.py')
            paths = importlib.util.module_from_spec(spec); spec.loader.exec_module(paths)
            sql = load_module('sql_generators', variant)
            preprod = load_module('preprod', variant)
            server.__dict__.update({'_file_paths': paths, '_validate_readonly_sql': sql._validate_readonly_sql,
                'check_gate': preprod.check_gate, 'preprod_banner': preprod.preprod_banner})
        server.fetch_rows_bounded = lambda *a, **kw: (['id','name'], [(1,'Alice'),(2,'Bob')], False)
        target = tmp_path / variant / f'query.{extension}'
        target.parent.mkdir()
        result = server.export_query_to_file('SELECT id,name FROM orders', str(target), format=extension, max_rows=2)
        assert '❌' not in result, result
        outputs.append(server.file_read(str(target)))
    assert outputs[0] == outputs[1]


def test_pdf_utility_runs_in_both_versions(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(tmp_path))
    markdown = tmp_path / 'report.md'; markdown.write_text('# Parity report\n\n| id | value |\n|---|---|\n| 1 | 42 |\n')
    for variant in ('reference', 'current'):
        target = tmp_path / f'{variant}.pdf'
        command = [sys.executable, str(DIRECTORIES[variant].parent / 'md_to_pdf.py')] if variant == 'reference' else [sys.executable, '-I', '-m', 'harness.reporting.pdf_cli']
        proc = subprocess.run([*command,
                               '--input', str(markdown), '--title', 'Parity report', '--output', str(target)],
                              capture_output=True, text=True, timeout=20)
        assert proc.returncode == 0, proc.stderr
        assert target.read_bytes().startswith(b'%PDF-')
        assert target.stat().st_size > 1000


@pytest.mark.parametrize('script', [
    'data_files_cli.py', 'md_to_pdf.py', 'doctor.py', 'backup_join_catalog.py',
    'build_column_index.py', 'run_km_healthcheck.py', 'fleet_cost_report.py',
    'doc_facts.py', 'regenerate_docs.py',
])
def test_recovered_utilities_offer_help_without_accessing_services(tmp_path, script):
    canonical = {
        'data_files_cli.py':['harness.files.cli'], 'md_to_pdf.py':['harness.reporting.pdf_cli'],
        'doctor.py':['harness','doctor'], 'backup_join_catalog.py':['harness.persistence.catalog_backup'],
        'build_column_index.py':['harness','call'], 'run_km_healthcheck.py':['harness','call'],
        'fleet_cost_report.py':['harness.telemetry.fleet_cost_report'],
        'doc_facts.py':['harness.reporting.source_facts'], 'regenerate_docs.py':['harness.reporting.documentation'],
    }
    command=[sys.executable,'-I','-m',*canonical[script]]
    result = subprocess.run([*command, '--help'],
                            cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'usage:' in result.stdout.lower()


@pytest.mark.parametrize(('tool', 'arguments'), [
    ('cost_set_price', {'model_key':'invalid', 'input_per_mtok':-1, 'output_per_mtok':2}),
    ('cost_set_rse_factor', {'model_key':'invalid', 'wh_per_mtok_input':10, 'source':''}),
])
def test_cost_validation_failures_are_structured_at_public_boundary(tmp_path, tool, arguments):
    from harness.compat import LegacyBridge
    result = LegacyBridge(tmp_path).call(tool, arguments, grants=('legacy','legacy.write'),
                                         idempotency_key='invalid-price')
    assert not result.ok, result.to_dict()
    assert result.error.code == 'legacy_operation_failed'


def test_model_price_persists_across_worker_and_bridge_instances(tmp_path):
    from harness.compat import LegacyBridge
    written = LegacyBridge(tmp_path).call('cost_set_price', {'model_key':'fixture-model',
        'input_per_mtok':2, 'output_per_mtok':10, 'source':'fixture tariff'},
        grants=('legacy.write',), idempotency_key='fixture-price')
    assert written.ok, written.to_dict()
    read = LegacyBridge(tmp_path).call('cost_lookup', {'model':'fixture-model'})
    assert read.ok and 'fixture tariff' in read.data['text']
    with sqlite3.connect(LegacyBridge(tmp_path).state_path / 'costs.sqlite3') as connection:
        assert connection.execute("SELECT count(*) FROM model_pricing WHERE model_key='fixture-model'").fetchone()[0] > 0
