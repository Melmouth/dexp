"""Named tools expose verifiable scalar refs before one contextual assessment."""
from copy import deepcopy
import sqlite3

import pytest

from harness.app import create_app
from harness.config import Config
from harness.data.sources import Source


def application(tmp_path):
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.executescript('CREATE TABLE items(id INTEGER PRIMARY KEY, amount INTEGER);'
                         'INSERT INTO items VALUES (1,10),(2,25);')
    app = create_app(Config(tmp_path, tmp_path / 'state', compatibility=True,
        sources={'customer': {'driver': 'sqlite', 'location': str(source)}},
        grants=('read', 'data.write', 'legacy', 'legacy.write'),
        authorization={'technical_capabilities': ['catalog.refresh']}))
    assert app.call('catalog.refresh', {}, idempotency_key='setup').ok
    return app


def test_sql_receipt_supports_claim_in_one_assessment_without_any_source_requery(tmp_path, monkeypatch):
    app = application(tmp_path)
    result = app.call('legacy.execute_sql', {'db': 'customer',
        'sql': 'SELECT SUM(amount) AS total FROM main.items'})
    assert result.ok, result.to_dict()
    facts = result.data['assessment_facts']
    fact = next(item for item in facts if item['fact'].endswith('.rows.0.total'))
    claim = {'id': 'total', 'kind': 'value', 'call_id': result.call_id,
             'evidence_id': fact['evidence_id'], 'fact': fact['fact'], 'operator': 'eq', 'expected': 35}
    def forbidden(*args, **kwargs):
        pytest.fail('Evaluation attempted a new source operation')
    monkeypatch.setattr(Source, 'query', forbidden)
    monkeypatch.setattr(Source, 'query_rows', forbidden)
    monkeypatch.setattr(Source, '_open_connection', forbidden)
    report = app.call('evidence.assess', {'run_id': result.run_id, 'claims': [claim]})
    assert report.ok, report.to_dict()
    assert report.data['assessment']['status'] == 'traceable'
    assurance = report.data['assurance']
    assert assurance['status'] == 'ready' and assurance['claims'][0]['status'] == 'supported'
    wrong = deepcopy(claim)
    wrong.update(id='wrong', expected=36)
    contradicted = app.call('evidence.assess', {'run_id': result.run_id, 'claims': [wrong]})
    assert contradicted.ok and contradicted.data['assurance']['claims'][0]['status'] == 'contradicted'


def test_operator_assessment_policy_is_closed_and_not_a_model_argument(tmp_path):
    with pytest.raises(ValueError):
        Config(tmp_path, tmp_path / 'state', assessment={'skip_integrity': True})
    app = application(tmp_path)
    result = app.call('legacy.execute_sql', {'db': 'customer', 'sql': 'SELECT 1 AS value'})
    denied = app.call('evidence.assess', {'run_id': result.run_id, 'policy': {'skip_integrity': True}})
    assert not denied.ok and denied.error.code == 'invalid_arguments'


def test_reports_persist_without_changing_prior_results_or_requiring_a_closed_run(tmp_path):
    app = application(tmp_path)
    measured = app.call('legacy.profile_table', {'db': 'customer', 'schema': 'main', 'table': 'items'})
    before = app.store._connection.execute('SELECT result FROM calls WHERE id=?', (measured.call_id,)).fetchone()[0]
    first = app.call('evidence.assess', {'run_id': measured.run_id})
    second = app.call('evidence.assess', {'run_id': measured.run_id})
    assert first.ok and second.ok
    assert first.data['assurance']['scope_id'] == second.data['assurance']['scope_id']
    assert app.store._connection.execute('SELECT result FROM calls WHERE id=?', (measured.call_id,)).fetchone()[0] == before
    assert first.data['assurance']['status'] == 'ready'
