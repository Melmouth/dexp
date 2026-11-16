import json
import os
from pathlib import Path
import subprocess
import sys

from harness.demo import run_demo


def test_complete_investigation_retains_context_and_evidence(tmp_path):
    result = run_demo(tmp_path)
    assert result['ok']
    assert result['report']['profile']['row_count'] == 3
    assert result['report']['findings'][0]['column'] == 'amount'
    assert len(result['report']['lineage']['edges']) == 1
    assert len(result['report']['joins']) == 1
    assert len(result['report']['annotations']) == 1
    assert result['report']['annotations'][0]['status'] == 'confirmed'
    assert result['source_context']['hits'][0]['resource'] == 'repo:pipeline.sql'
    assert result['evidence_count'] >= len(result['steps'])


def test_cli_can_resume_and_inspect_across_processes(tmp_path):
    (tmp_path / 'hello.py').write_text('print("hello")\n')
    command = [sys.executable, '-m', 'harness', '--workspace', str(tmp_path)]
    result = subprocess.run(command + ['call', 'repository.read', '--args', '{"path":"hello.py"}'],
                            capture_output=True, text=True, check=True)
    payload = json.loads(result.stdout)
    assert payload['ok']
    inspect = subprocess.run(command + ['inspect', payload['run_id']],
                             capture_output=True, text=True, check=True)
    evidence = json.loads(inspect.stdout)
    assert evidence['calls'][0]['capability'] == 'repository.read'
    assert evidence['evidence'][0]['source'] == 'repository.read'
