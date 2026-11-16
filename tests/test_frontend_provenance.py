"""The upstream baseline is immutable; only exact, reviewed patches are allowed."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re

import pytest


spec = importlib.util.spec_from_file_location('frontend_provenance', Path(__file__).parents[1] / 'tools/check_parity.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
COMMIT = '322f6544dfad0a3c8a0c8cbecf2c7f7874b14268'


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.fixture
def tree(tmp_path):
    console = tmp_path / 'apps/console'; console.mkdir(parents=True)
    path = console / 'apps/web/src/Chat.tsx'; path.parent.mkdir(parents=True)
    path.write_text('upstream')
    (console / 'UPSTREAM.json').write_text(json.dumps({'commit': COMMIT, 'source_files': [
        {'path': 'apps/web/src/Chat.tsx', 'sha256': sha('upstream')}]}))
    tests = tmp_path / 'tests'; tests.mkdir(); (tests / 'test_chat.py').write_text('# Actual qualification references are checked separately.\n')
    return console, path


def admit(console, **changes):
    patch = {'path': 'apps/web/src/Chat.tsx', 'upstream_sha256': sha('upstream'),
             'product_sha256': sha('product'), 'reason': 'Replace developer transport with business ports',
             'reviewed_by': 'fixture-reviewer', 'tests': ['tests/test_chat.py']}
    patch.update(changes)
    (console / 'PRODUCT_PATCHES.json').write_text(json.dumps({
        'schema_version': 1, 'upstream_commit': COMMIT, 'patches': [patch]}))


def test_unmodified_upstream_and_exact_reviewed_patch_pass(tree):
    console, path = tree
    assert gate.verify_frontend_provenance(console) == []
    path.write_text('product')
    assert gate.verify_frontend_provenance(console)
    admit(console)
    assert gate.verify_frontend_provenance(console) == []
    path.write_text('changed after review')
    assert gate.verify_frontend_provenance(console)


@pytest.mark.parametrize('change', [
    {'upstream_sha256': sha('different baseline')}, {'product_sha256': 'invalid'},
    {'reason': ''}, {'reviewed_by': ''}, {'tests': []}, {'tests': ['tests/missing.py']},
    {'tests': ['../../outside.py']}, {'path': '../outside.tsx'}, {'path': 'untracked.tsx'},
])
def test_patch_cannot_bypass_scope_or_review(tree, change):
    console, path = tree
    path.write_text('product'); admit(console, **change)
    assert gate.verify_frontend_provenance(console)


def test_duplicate_patch_and_symlink_are_refused(tree, tmp_path):
    console, path = tree
    path.write_text('product'); admit(console)
    descriptor = console / 'PRODUCT_PATCHES.json'; value = json.loads(descriptor.read_text())
    value['patches'].append(value['patches'][0]); descriptor.write_text(json.dumps(value))
    assert any('Duplicate' in message for message in gate.verify_frontend_provenance(console))
    admit(console); path.unlink(); outside = tmp_path / 'outside'; outside.write_text('product')
    path.symlink_to(outside)
    assert gate.verify_frontend_provenance(console)


def test_retained_product_diffs_reconstruct_exact_upstream_sources():
    """Each retained patch is independently reversible to its frozen source hash."""
    console = Path(__file__).parents[1] / 'apps/console'
    patches = json.loads((console / 'PRODUCT_PATCHES.json').read_text())['patches']
    upstream = {item['path']: item['sha256'] for item in
                json.loads((console / 'UPSTREAM.json').read_text())['source_files']}
    for patch in patches:
        current = (console / patch['path']).read_text().splitlines(keepends=True)
        lines = (console / patch['patch_file']).read_text().splitlines(keepends=True)
        original, cursor, position = [], 0, 2
        assert lines[0] == '--- upstream/' + patch['path'] + '\n'
        assert lines[1] == '+++ product/' + patch['path'] + '\n'
        while position < len(lines):
            header = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', lines[position])
            assert header, patch['path']
            position += 1
            start = int(header[3]) - 1
            assert start >= cursor, patch['path']
            original.extend(current[cursor:start])
            cursor = start
            while position < len(lines) and not lines[position].startswith('@@'):
                line = lines[position]
                position += 1
                assert line[:1] in (' ', '-', '+'), patch['path']
                if line[:1] in (' ', '+'):
                    assert cursor < len(current) and current[cursor] == line[1:], patch['path']
                    cursor += 1
                if line[:1] in (' ', '-'):
                    original.append(line[1:])
        original.extend(current[cursor:])
        assert sha(''.join(original)) == upstream[patch['path']] == patch['upstream_sha256']
        assert sha(''.join(current)) == patch['product_sha256']


def test_reuse_inventory_matches_the_actual_retained_product_sources():
    """The human-readable reuse inventory cannot keep superseded product hashes."""
    console = Path(__file__).parents[1] / 'apps/console'
    reuse = json.loads((console / 'PRODUCT_REUSE.json').read_text())
    for group in ('unchanged', 'modified', 'product_ports'):
        for item in reuse[group]:
            actual = hashlib.sha256((console / item['path']).read_bytes()).hexdigest()
            assert actual == item.get('product_sha256', item.get('source_sha256')), item['path']
