"""Recovered utility entrypoints operate on explicit local workspace fixtures."""
import csv
import os
import json
import sqlite3
from pathlib import Path
import subprocess
import sys

import pytest


MODULES = {'regenerate_docs.py':'harness.reporting.documentation',
           'fleet_cost_report.py':'harness.telemetry.fleet_cost_report'}


def cli(script, arguments, cwd, env=None):
    return subprocess.run([sys.executable, '-I', '-m', MODULES[script], *arguments],
                          cwd=cwd, env=env, capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize('selection', ['environment', 'cwd', 'option'])
def test_doc_regeneration_uses_workspace_and_preserves_narrative(tmp_path, selection):
    workspace = tmp_path / 'documents'
    path = workspace / 'docs/doc_fonctionnelle/server/draft-report.md'
    path.parent.mkdir(parents=True)
    start = '**[BLOC GÉNÉRÉ AUTOMATIQUEMENT — clé: TOOL_COUNT_TOTAL:server — ne pas éditer à la main]**'
    finish = '**[FIN DU BLOC GÉNÉRÉ]**'
    path.write_text(f'Introduction à conserver.\n\n{start}\n\nobsolete\n\n{finish}\n\nConclusion à conserver.\n')
    env = dict(os.environ)
    arguments = ['server']
    cwd = tmp_path
    if selection == 'environment':
        env['HARNESS_REPO_ROOT'] = str(workspace)
    elif selection == 'cwd':
        env.pop('HARNESS_REPO_ROOT', None)
        cwd = workspace
    else:
        env['HARNESS_REPO_ROOT'] = str(tmp_path / 'wrong-workspace')
        arguments.extend(['--workspace', str(workspace)])
    drift = cli('regenerate_docs.py', [*arguments, '--check'], cwd, env)
    assert drift.returncode == 1 and 'DÉRIVE' in drift.stderr
    updated = cli('regenerate_docs.py', arguments, cwd, env)
    assert updated.returncode == 0, updated.stderr
    content = path.read_text()
    assert content.startswith('Introduction à conserver.\n')
    assert content.endswith('Conclusion à conserver.\n')
    assert '**72** outils MCP' in content and 'obsolete' not in content
    fresh = cli('regenerate_docs.py', [*arguments, '--check'], cwd, env)
    assert fresh.returncode == 0, fresh.stderr
    assert path.read_text() == content


@pytest.mark.parametrize(('arguments','exit_code'), [
    (['--help'],0), (['--unknown-option'],2), (['catalog-invalidate'],2),
    (['catalog-invalidate','--source','client','--unknown'],2),
])
def test_operator_parsing_happens_before_configuration_access(monkeypatch, arguments, exit_code):
    from harness.cli import main
    def forbidden(*args, **kwargs):
        raise AssertionError('Help and invalid options must not load configuration or credentials')
    monkeypatch.setattr('harness.cli.Config.load',forbidden)
    with pytest.raises(SystemExit) as exc:
        main(arguments)
    assert exc.value.code==exit_code


def test_catalog_cli_refresh_info_and_scoped_invalidation_keep_observations(tmp_path):
    source=tmp_path/'business.sqlite'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE supplier(id INTEGER)')
    config=tmp_path/'harness.toml'
    config.write_text('[harness]\nstate="state"\ngrants=["read","data.write"]\n'
        '[harness.authorization]\nmode="trusted"\n'
        '[sources.first]\ndriver="sqlite"\nlocation="business.sqlite"\n'
        '[sources.second]\ndriver="sqlite"\nlocation="business.sqlite"\n')
    def run(*args):
        result=subprocess.run([sys.executable,'-I','-m','harness','--config',str(config),*args],
            cwd=tmp_path,capture_output=True,text=True,timeout=20)
        assert result.returncode==0, result.stderr or result.stdout
        return json.loads(result.stdout)
    refresh=run('call','catalog.refresh','--idempotency-key','initial')
    assert refresh['ok']
    before=run('call','catalog.status')['data']
    clocks={item['source']:item for item in before['source_clocks']}
    invalid=run('catalog-invalidate','--source','first')
    after={item['source']:item for item in invalid['catalog']['source_clocks']}
    assert after['first']['freshness']=='stale'
    assert after['second']==clocks['second']
    assert invalid['catalog']['resources_by_kind']==before['resources_by_kind']
    assert invalid['observations_preserved'] is True
    repeated=run('catalog-invalidate','--source','first')
    assert repeated['invalidated_at']==invalid['invalidated_at']
    failed=subprocess.run([sys.executable,'-I','-m','harness','--config',str(config),
        'catalog-invalidate','--source','missing'],cwd=tmp_path,capture_output=True,text=True,timeout=20)
    assert failed.returncode!=0
    assert run('call','catalog.status')['data']==repeated['catalog']
    assert run('call','catalog.refresh','--idempotency-key','revalidated')['ok']
    restored=run('call','catalog.status')['data']
    assert all(item['freshness']=='fresh' and 'invalidated_at' not in item for item in restored['source_clocks'])


@pytest.mark.parametrize('explicit_paths', [False, True])
def test_fleet_cli_uses_workspace_or_explicit_inputs_and_outputs(tmp_path, explicit_paths):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    csv_dir = tmp_path / 'selected-csv' if explicit_paths else workspace / 'input/codeburn-report'
    csv_dir.mkdir(parents=True)
    with (csv_dir / 'all_summary.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['User', 'Period', 'Cost (USD)', 'Saved (USD)', 'API Calls', 'Sessions', 'Projects'])
        writer.writerow(['fixture-user', 'all', '3.50', '0', '12', '2', '1'])
    with (csv_dir / 'all_models.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['User', 'Period', 'Model', 'Cost (USD)', 'Saved (USD)', 'Share (%)',
                         'Cost/Edit (USD)', 'Input Tokens', 'Output Tokens', 'Cache Read Tokens', 'Cache Write Tokens'])
        writer.writerow(['fixture-user', 'all', 'fixture-model', '3.50', '0', '100', '0', '100', '20', '0', '0'])
    env = dict(os.environ, HARNESS_REPO_ROOT=str(workspace))
    arguments = []
    expected = workspace / 'output/strategy-cost-report.md'
    if explicit_paths:
        expected = tmp_path / 'chosen-output/report.md'
        arguments = ['--csv-dir', str(csv_dir), '--transcripts-root', str(tmp_path / 'empty-transcripts'),
                     '--output-pdf', str(expected.with_suffix('.pdf')),
                     '--output-md', str(expected), '--output-html', str(expected.with_suffix('.html'))]
    result = cli('fleet_cost_report.py', arguments, tmp_path, env)
    assert result.returncode == 0, result.stderr
    content = expected.read_text()
    assert 'fixture-user' in content
    if explicit_paths:
        assert 'fixture-user' in expected.with_suffix('.html').read_text()
        assert expected.with_suffix('.pdf').read_bytes().startswith(b'%PDF-')
        assert not (workspace / 'output/strategy-cost-report.md').exists()
    assert not (tmp_path / 'output').exists()


def test_fleet_help_exposes_explicit_input_paths(tmp_path):
    result = cli('fleet_cost_report.py', ['--help'], tmp_path)
    assert result.returncode == 0
    assert '--csv-dir' in result.stdout and '--transcripts-root' in result.stdout


