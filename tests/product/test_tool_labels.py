"""Every actual tool receives its own functional phrase, live and after reload."""
import json
from pathlib import Path

from harness.app import create_app
from harness.config import Config
from harness.core import Capability, Registry, Runtime
from harness.product.config import Workspace
from harness.product.presentation_history import PresentationHistory
from harness.product.projection import RuntimeProjection
from harness.product.store import ProductStore
from harness.product.tool_labels import TOOL_LABELS, tool_label
from harness.transports.tool_names import public_capabilities, public_tool_names


ROOT = Path(__file__).resolve().parents[2]


def test_all_public_tools_have_explicit_distinct_labels(tmp_path):
    runtime = create_app(Config.load(workspace=tmp_path), legacy=True)
    try:
        capabilities = public_capabilities(runtime.registry.describe())
        names = public_tool_names(runtime.registry.describe())
        assert len(names) == 79
        labels = []
        for item in capabilities:
            name = item['mcp_tool_name']
            assert name in TOOL_LABELS
            assert tool_label(item['name']) == tool_label(name)
            assert tool_label('mcp__harness__' + name) == tool_label(name)
            labels.append(tool_label(name))
        labels.append(tool_label('harness_capabilities'))
        labels.append(tool_label('harness.read_result'))
        assert tool_label('harness.read_result') == tool_label('mcp__harness__harness_read_result')
        assert len(labels) == len(set(labels))
        assert all('informations' not in label for label in labels)
        assert all(not label.startswith('Appeler') for label in labels)
        assert tool_label('legacy.etl_get_sql') == 'Récupérer le SQL de construction'
    finally:
        runtime.store.close()


def test_every_reference_tool_and_native_registry_is_covered(tmp_path):
    reference = json.loads((ROOT / 'src/harness/compat/tool-manifest.json').read_text())
    assert len(reference) == 72
    assert {item['name'] for item in reference} <= TOOL_LABELS.keys()
    runtime = create_app(Config.load(workspace=tmp_path))
    try:
        for item in public_capabilities(runtime.registry.describe()):
            assert item['mcp_tool_name'] in TOOL_LABELS or item['mcp_tool_name'] == 'refresh_catalog'
            assert not tool_label(item['name']).startswith('Appeler')
    finally:
        runtime.store.close()
    assert tool_label('catalog.refresh') == tool_label('refresh_catalog')
    assert tool_label('extension.measure') != tool_label('extension.read')
    assert tool_label('extension.measure', 'Mesurer la température') == 'Mesurer la température'
    assert tool_label('extension.measure', 'Consulter les informations') == 'Appeler l’outil « extension.measure »'
    assert '<script>' not in tool_label('<script>')


def test_runtime_receipts_keep_canonical_names_and_use_precise_labels(tmp_path):
    product = ProductStore(tmp_path / 'product')
    session = product.create_session('alice', Workspace('main'), 'codex', 'personal', 'Test')
    registry = Registry()
    for name in ('etl_get_sql', 'etl_lineage', 'etl_trace_column', 'etl_search_sql'):
        registry.register(Capability('legacy.' + name, 'Fixture', lambda arguments, context: {'observed': True}))
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite3')
    runtime.subscribe('*', RuntimeProjection(product, runtime, {
        'session_id': session['id'], 'task_id': 'task-one', 'workspace_id': 'main'}))
    try:
        for name in ('etl_get_sql', 'etl_lineage', 'etl_trace_column', 'etl_search_sql'):
            assert runtime.call('legacy.' + name, {}).ok
        events = product.events(session['id'])
        for event in events:
            if event['type'].startswith('tool.'):
                payload = event['payload']
                assert payload['name'] in registry_names
                assert payload['label'] == tool_label(payload['name'])
        activities = [item for item in PresentationHistory(product).page(session['id'], 'alice')['items']
                      if item['kind'] == 'activity']
        assert len(activities) == 4
        assert len({item['label'] for item in activities}) == 4
        assert {item['name'] for item in activities} == registry_names
    finally:
        runtime.store.close()
        product.close()


registry_names = {'etl_get_sql', 'etl_lineage', 'etl_trace_column', 'etl_search_sql'}


def test_old_history_and_stream_get_new_labels_without_rewriting_journal(tmp_path):
    product = ProductStore(tmp_path / 'product')
    session = product.create_session('alice', Workspace('main'), 'codex', 'personal', 'Test')
    try:
        for index, name in enumerate(('etl_get_sql', 'etl_lineage', 'etl_trace_column')):
            product.event(session['id'], 'tool.started', {
                'activity_id': f'call-{index}', 'name': name, 'label': 'Consulter les informations',
                'status': 'running'}, 'task-one')
            product.event(session['id'], 'tool.completed', {
                'activity_id': f'call-{index}', 'label': 'Consultation des informations',
                'status': 'completed'}, 'task-one')
        before = product.events(session['id'])
        history = PresentationHistory(product)
        activities = [item for item in history.page(session['id'], 'alice')['items'] if item['kind'] == 'activity']
        assert len({item['label'] for item in activities}) == 3
        assert all(item['label'] == tool_label(item['name']) for item in activities)
        stream = history.stream_events(session['id'])
        starts = [item['payload'] for item in stream if item['type'] == 'tool.started']
        assert all(item['label'] == tool_label(item['name']) for item in starts)
        assert all('label' not in item['payload'] for item in stream if item['type'] == 'tool.completed')
        assert product.events(session['id']) == before
    finally:
        product.close()


def test_unavailable_activity_details_still_identify_the_tool(tmp_path):
    product = ProductStore(tmp_path / 'product')
    session = product.create_session('alice', Workspace('main'), 'codex', 'personal', 'Test')
    try:
        product.event(session['id'], 'tool.started', {
            'activity_id': 'large', 'name': 'etl_get_sql', 'label': 'Consulter les informations',
            'status': 'running', 'details': 'x' * 2000}, 'task-one')
        product.event(session['id'], 'tool.completed', {
            'activity_id': 'large', 'status': 'completed'}, 'task-one')
        history = PresentationHistory(product, max_item_events=1)
        activity = next(item for item in history.page(session['id'], 'alice')['items'] if item['kind'] == 'activity')
        assert activity['content_state'] == 'unavailable'
        assert activity['name'] == 'etl_get_sql'
        assert activity['label'] == tool_label('etl_get_sql')
    finally:
        product.close()
