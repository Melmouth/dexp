"""Only an executed complete join supplies relationship evidence for files."""
from copy import deepcopy
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile
from xml.etree import ElementTree

import pytest
from openpyxl import Workbook

from harness.compat.file_worker import FileExecution
from harness.product.file_relations import relationship_limitations, relationship_targets
from harness.spreadsheets.joins import measure_join
from harness.results.file_relations import relationship_observation
from test_file_actions_versions import files  # noqa: F401


CLI = Path(__file__).resolve().parents[1] / 'src/harness/files/cli.py'


def join(root, monkeypatch, *, how='outer', extension='csv'):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(root))
    rows = [[['id', 'amount'], ['001', 10], ['001', 20], ['002', 30], ['', 5]],
            [['ref', 'name'], ['001', 'A'], ['001', 'B'], ['003', 'C'], ['', 'D']]]
    paths = [root / ('left.' + extension), root / ('right.' + extension)]
    for path, data in zip(paths, rows):
        if extension == 'csv':
            import csv
            with path.open('w', newline='') as stream:csv.writer(stream).writerows(data)
        else:
            book = Workbook()
            for row in data:book.active.append(row)
            book.save(path);book.close()
    target = root / ('joined.' + extension)
    arguments = {'path': str(paths[0]), 'right': str(paths[1]), 'output': str(target),
                 'left_key': 'id', 'right_key': 'ref', 'how': how}
    execution = FileExecution(SimpleNamespace(_FILE_CLI_PATH=str(CLI)), 'file_join', arguments, root)
    text = execution.run('join', str(paths[0]), ['--right', str(paths[1]), '--output', str(target),
        '--left-key', 'id', '--right-key', 'ref', '--how', how], 30)
    assert not text.startswith('❌'), text
    value = execution.result(text)
    assert value['meta']['relationship_observation']['output']['sha256'] == hashlib.sha256(target.read_bytes()).hexdigest()
    return value


@pytest.mark.parametrize('extension', ['csv', 'xlsx'])
@pytest.mark.parametrize('how,total', [('inner', 4), ('left', 6), ('right', 6), ('outer', 8)])
def test_real_worker_counts_duplicates_unmatched_nulls_and_fanout(tmp_path, monkeypatch, extension, how, total):
    value = join(tmp_path, monkeypatch, how=how, extension=extension)
    observed = relationship_observation(value)
    assert observed and observed['full_input_processed'] is True
    assert observed['matched_pairs'] == 4 and observed['output_rows'] == total
    for side in ['left', 'right']:
        assert {key: observed[side][key] for key in ['rows', 'matched_rows', 'unmatched_rows',
            'null_key_rows', 'duplicate_key_rows', 'rows_multiplied', 'maximum_matches_per_row']} == {
                'rows': 4, 'matched_rows': 2, 'unmatched_rows': 2, 'null_key_rows': 1,
                'duplicate_key_rows': 1, 'rows_multiplied': 2, 'maximum_matches_per_row': 2}
    assert observed['predicate']['null_keys'] == 'never_match'
    assert observed['business_correctness_certified'] is False
    assert len(value['source_files']) == 2


def test_existing_numeric_equality_is_explicit_and_types_are_observed():
    value = measure_join([[1], [True], ['1'], [None]], [[1.0], ['1'], [None]], 0, 0,
        left_key='key', right_key='key', how='outer', output_rows=5)
    assert value['predicate']['comparison'] == 'legacy_python_value_equality'
    assert value['left']['key_types'] == ['NoneType', 'bool', 'int', 'str']
    assert value['right']['key_types'] == ['NoneType', 'float', 'str']
    assert value['matched_pairs'] == 3


def test_real_empty_inputs_are_measured_zero_without_inventing_rows(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(tmp_path))
    left, right, target = [tmp_path / name for name in ['left.csv', 'right.csv', 'empty.csv']]
    left.write_text('id\n');right.write_text('ref\n')
    execution = FileExecution(SimpleNamespace(_FILE_CLI_PATH=str(CLI)), 'file_join',
        {'path': str(left), 'right': str(right), 'output': str(target)}, tmp_path)
    text = execution.run('join', str(left), ['--right', str(right), '--output', str(target),
        '--left-key', 'id', '--right-key', 'ref', '--how', 'outer'], 30)
    assert not text.startswith('❌'), text
    observed = relationship_observation(execution.result(text))
    assert observed and observed['output_rows'] == observed['matched_pairs'] == 0
    assert observed['left']['rows'] == observed['right']['rows'] == 0


def formula_join(root, monkeypatch, *, cached):
    monkeypatch.setenv('HARNESS_REPO_ROOT', str(root))
    left, right, target = [root / name for name in ['left.xlsx', 'right.xlsx', 'joined.xlsx']]
    for path, key in [(left, '=1'), (right, 1)]:
        book = Workbook();book.active.append(['id']);book.active.append([key]);book.save(path);book.close()
    if cached:
        # An explicit stored Excel cache fixture, never evaluation of a formula.
        with zipfile.ZipFile(left) as archive:members = {name: archive.read(name) for name in archive.namelist()}
        sheet = ElementTree.fromstring(members['xl/worksheets/sheet1.xml'])
        ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        value = sheet.find("s:sheetData/s:row/s:c[@r='A2']/s:v", ns)
        assert value is not None
        value.text = '1'
        members['xl/worksheets/sheet1.xml'] = ElementTree.tostring(sheet)
        with zipfile.ZipFile(left, 'w') as archive:
            for name, data in members.items():archive.writestr(name, data)
    execution = FileExecution(SimpleNamespace(_FILE_CLI_PATH=str(CLI)), 'file_join',
        {'path': str(left), 'right': str(right), 'output': str(target)}, root)
    text = execution.run('join', str(left), ['--right', str(right), '--output', str(target),
        '--left-key', 'id', '--right-key', 'id', '--how', 'outer'], 30)
    assert not text.startswith('❌'), text
    return execution.result(text)


@pytest.mark.parametrize('cached', [False, True])
def test_formula_keys_require_stored_values_and_never_recalculate(tmp_path, monkeypatch, cached):
    value = formula_join(tmp_path, monkeypatch, cached=cached);before = deepcopy(value)
    raw = value['meta']['relationship_observation'];observed = relationship_observation(value)
    assert raw['left']['key_values']['assurance'] == 'stored_cached_formula_values_no_recalculation'
    assert raw['left']['key_values']['formula_key_rows'] == 1
    scope = {'targets': [dict(key=x['path'], **x) for x in value['source_files']]}
    measured = record(value, 'formula')
    if cached:
        assert observed and observed['matched_pairs'] == 1
        assert relationship_targets(scope, measured) == {'left.xlsx', 'right.xlsx'}
        assert relationship_limitations(scope, measured) == []
    else:
        assert observed is None and raw['complete'] is False and raw['population_complete'] is False
        assert raw['left']['null_key_rows'] is None and raw['matched_pairs'] is None
        assert raw['left']['key_values']['unavailable_key_rows'] == 1
        assert relationship_targets(scope, measured) == set()
        assert relationship_limitations(scope, measured) == ['join_key_value_unavailable']
        scope['targets'][0]['sha256'] = 'f' * 64
        assert relationship_limitations(scope, measured) == []
    assert value == before


def test_full_processing_is_distinct_from_a_truncated_preview(tmp_path, monkeypatch):
    value = join(tmp_path, monkeypatch)
    value['meta']['truncated'] = True
    assert relationship_observation(value)
    value['meta']['relationship_observation']['full_input_processed'] = False
    assert relationship_observation(value) is None


@pytest.mark.parametrize('change', ['command', 'source_sha', 'output_sha', 'row_counts', 'key'])
def test_broken_receipt_bindings_never_support_relationships(tmp_path, monkeypatch, change):
    value = join(tmp_path, monkeypatch);observed = value['meta']['relationship_observation']
    if change == 'command':value['command'] = 'inspect'
    if change == 'source_sha':observed['left']['source']['sha256'] = 'f' * 64
    if change == 'output_sha':value['publication'] = {'path': observed['output']['path'], 'sha256': 'f' * 64}
    if change == 'row_counts':observed['left']['matched_rows'] += 1
    if change == 'key':observed['predicate']['keys'][0]['source'] = 'other'
    assert relationship_observation(value) is None


def record(value, cid):
    return {'call_id': cid, 'name': 'legacy.file_join', 'result': {'ok': True, 'data': value}}


def test_each_current_input_is_bound_but_an_unrequested_or_changed_side_is_not(tmp_path, monkeypatch):
    value = join(tmp_path, monkeypatch);scope = {'targets': [dict(key=x['path'], **x) for x in value['source_files']]}
    observed = record(value, 'j')
    assert relationship_targets(scope, observed) == {'left.csv', 'right.csv'}
    scope['targets'][0]['sha256'] = 'f' * 64
    assert relationship_targets(scope, observed) == set()
    scope['targets'] = scope['targets'][1:]
    assert relationship_targets(scope, observed) == set()


def test_only_safe_recorded_key_lineage_reaches_original_inputs(tmp_path, monkeypatch):
    value = join(tmp_path, monkeypatch);scope = {'targets': [dict(key=x['path'], **x) for x in value['source_files']]}
    original = deepcopy(value['source_files'][0]);derived = dict(original, path='grouped.xlsx', sha256='e' * 64,
        resource='urn:harness:file:sha256:' + 'e' * 64)
    operations = [{'op': 'cast_columns', 'casts': [{'column': 'amount', 'type': 'decimal'}]},
                  {'op': 'aggregate_rows', 'group_by': ['id'], 'aggregations': []}]
    def parent(ops):
        return {'call_id': 'p', 'name': 'legacy.file_write', 'result': {'ok': True, 'data': {
            'format': 'file_result', 'command': 'write', 'source_files': [original],
            'publication': {'path': derived['path'], 'sha256': derived['sha256']},
            'meta': {'executed_operations': ops, 'executed_plan_sha256': hashlib.sha256(
                json.dumps(ops, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}}}}
    value['source_files'][0] = derived
    value['meta']['relationship_observation']['left']['source'] = derived
    observed = record(value, 'j')
    assert relationship_targets(scope, observed, [parent(operations), observed]) == {'left.csv', 'right.csv'}
    for bad in [[{'op': 'set_cell', 'row': 0, 'column': 'id', 'value': 'invented'}],
                [{'op': 'append_rows', 'tables': [{'headers': ['id'], 'rows': [['invented']]}]}],
                [{'op': 'filter_rows', 'predicate': {'column': 'id', 'operator': 'eq', 'value': '001'}}],
                [{'op': 'aggregate_rows', 'group_by': [], 'aggregations': []}]]:
        assert relationship_targets(scope, observed, [parent(bad), observed]) == set()


@pytest.mark.parametrize('aggregate', [False, True])
def test_real_mcp_join_into_existing_workbook_keeps_exact_receipt_and_authority(files, aggregate):
    from harness.context.results import install_result_delivery
    from harness.transports.mcp import make_server
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import ElicitResult
    from openpyxl import load_workbook

    workspace, _, runtime, _ = files
    (workspace / 'input/left.csv').write_text('id,amount\n1,10\n1,20\n2,30\n,5\n')
    (workspace / 'input/right.csv').write_text('ref,name\n1,A\n1,B\n3,C\n,D\n')
    target = workspace / 'output/workbook.xlsx'
    book = Workbook();book.active.title = 'Original';book.active.append(['retained']);book.active.append(['001'])
    book.save(target);book.close()
    install_result_delivery(runtime, budget=lambda: 4096)
    scope = {'targets': [{'key': 'input/' + name, 'path': 'input/' + name,
        'sha256': hashlib.sha256((workspace / 'input' / name).read_bytes()).hexdigest()}
        for name in ['left.csv', 'right.csv']]}
    approvals = []
    async def approve(context, params):
        approvals.append(params.message)
        return ElicitResult(action='accept', content={})
    def decode(value):return value.structuredContent or json.loads(value.content[0].text)
    async def scenario():
        async with create_connected_server_and_client_session(make_server(runtime), elicitation_callback=approve) as client:
            sources = ['left.csv', 'right.csv']; lineage = []
            if aggregate:
                for index, (name, key) in enumerate(zip(sources, ['id', 'ref'])):
                    ops = [{'op': 'aggregate_rows', 'group_by': [key], 'aggregations': [
                        {'column': key, 'function': 'count', 'as': 'source_rows'}]}]
                    derived = 'grouped_' + str(index) + '.xlsx'
                    written = decode(await client.call_tool('file_write', {'path': name, 'output': derived,
                        'ops_json': json.dumps(ops), 'semantics': 'typed-v1',
                        'runtime_context': {'idempotency_key': 'aggregate-' + str(index)}}))
                    assert written['ok'], written
                    lineage.append({'call_id': written['call_id'], 'name': 'legacy.file_write',
                        'result': runtime.store.get_call(written['call_id'])['result']})
                    sources[index] = 'output/' + derived
            result = decode(await client.call_tool('file_join', {'path': sources[0], 'right': sources[1],
                'output': 'workbook.xlsx', 'output_sheet': 'Control', 'left_key': 'id', 'right_key': 'ref',
                'how': 'outer', 'overwrite': True, 'runtime_context': {'idempotency_key': 'measured-join'}}))
            assert result['ok'], result
            before = deepcopy(runtime.store.get_call(result['call_id']))
            receipt = before['result']['data'];observed = relationship_observation(receipt)
            assert observed and observed['output_rows'] == (5 if aggregate else 8)
            assert observed['left']['rows'] == (3 if aggregate else 4)
            measured = {'call_id': result['call_id'], 'name': 'legacy.file_join', 'result': before['result']}
            assert relationship_targets(scope, measured, [*lineage, measured]) == {'input/left.csv', 'input/right.csv'}
            async def read(path):
                offset = 0; restored = {}
                while offset is not None:
                    page = decode(await client.call_tool('harness_read_result', {'result_id': result['call_id'],
                        'path': path, 'offset': offset}))
                    assert page['ok'] and page['data']['source_reexecuted'] is False
                    data = page['data']
                    if data.get('content_deferred'):
                        for child in data['children']:
                            key = child['path'].rsplit('/', 1)[1].replace('~1', '/').replace('~0', '~')
                            restored[key] = await read(child['path'])
                    else:restored.update(data['content'])
                    assert data['next_offset'] is None or data['next_offset'] > offset
                    offset = data['next_offset']
                return restored
            assert await read('/data/meta/relationship_observation') == observed
            runtime.grants = frozenset()
            denied = decode(await client.call_tool('harness_read_result', {'result_id': result['call_id'],
                'path': '/data/meta/relationship_observation'}))
            assert not denied['ok'] and denied['error']['code'] == 'permission_denied'
            assert runtime.store.get_call(result['call_id']) == before
    asyncio.run(scenario())
    assert len(approvals) == (3 if aggregate else 1)
    book = load_workbook(target)
    assert list(book['Original'].values) == [('retained',), ('001',)]
    assert book['Control'].max_row == (6 if aggregate else 9)
    book.close()
