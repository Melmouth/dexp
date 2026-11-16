"""Opt-in non-owner RLS checks in a disposable operator-owned state cluster."""
from dataclasses import replace
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harness.data import DataService
from harness.knowledge import knowledge_scope
from harness.persistence import PersistenceSettings, migration_context, register_tree, target_for

import test_knowledge_retention as contract
import test_relations_integration as relations


pytestmark = pytest.mark.skipif(not os.environ.get('HARNESS_PERSISTENCE_TEST_DSN'),
    reason='An explicitly authorized disposable PostgreSQL state cluster is required')


@pytest.fixture
def retained(tmp_path, monkeypatch):
    settings = PersistenceSettings(mode='postgres', dsn_env='HARNESS_PERSISTENCE_TEST_DSN',
        migration_dsn_env='HARNESS_PERSISTENCE_TEST_MIGRATION_DSN',
        application_role=os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE'],
        namespace='retention-rls-' + uuid4().hex)
    register_tree(tmp_path, settings)
    monkeypatch.setattr(relations, 'DataService',
        lambda path, sources: DataService(tmp_path / 'data', sources))
    with migration_context():
        observed = relations.system.__wrapped__(tmp_path)
    value = contract.retention.__wrapped__(observed, SimpleNamespace(param=True))
    def snapshot(fixture, *, receipts=False):
        with fixture.data._connect() as db:
            schema = target_for(fixture.data.path).schema
            tables = [row[0] for row in db.core.exec_driver_sql(
                "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=%s "
                "AND tablename LIKE 'knowledge_%%' ORDER BY tablename", (schema,))]
            return {table: [tuple(row) for row in db.execute('SELECT * FROM '+table+' ORDER BY 1')]
                for table in tables if receipts or table != 'knowledge_receipts'}
    monkeypatch.setattr(contract, 'snapshot', snapshot)
    try:
        with knowledge_scope(value.context):
            yield value
    finally:
        import psycopg2
        from psycopg2 import sql
        with psycopg2.connect(os.environ['HARNESS_PERSISTENCE_TEST_MIGRATION_DSN']) as db:
            with db.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(
                    sql.Identifier(target_for(value.data.path).schema)))


@pytest.mark.parametrize('check', [
    'test_real_measured_role_variant_records_only_a_technical_receipt',
    'test_replay_and_current_check_are_read_only_and_keep_the_same_decision',
    'test_retaining_does_not_refresh_an_old_identity_index',
    'test_authority_change_at_commit_rolls_back_the_technical_receipt',
])
def test_service_contract_under_non_owner_postgres_role(retained, check):
    getattr(contract, check)(retained)


@pytest.mark.parametrize('change', [
    {'actor_id': 'another'}, {'session_id': 'another'}, {'task_id': 'another'},
    {'tenant_id': 'another'}, {'workspace_id': 'another'}, {'sources': frozenset()},
    {'permissions': frozenset({'knowledge.consult'})}, {'caller': 'human'},
])
def test_raw_receipt_select_obeys_the_current_actor_session_task_sources_and_permission(retained, change):
    decision = contract.retain(retained)
    with retained.service._db(retained.context) as db:
        assert db.execute('SELECT count(*) FROM knowledge_receipts WHERE operation=?',
            ('retain_existing',)).fetchone()[0] == 1
        assert db.execute('SELECT current_user').fetchone()[0] == os.environ['HARNESS_PERSISTENCE_TEST_APPLICATION_ROLE']
    with retained.service._db(replace(retained.context, **change)) as db:
        assert db.execute('SELECT count(*) FROM knowledge_receipts WHERE operation=?',
            ('retain_existing',)).fetchone()[0] == 0
    assert retained.service.check_retention(decision['decision_id'], context=retained.context) == decision


@pytest.mark.parametrize('field,value', [
    ('schema_version', 2), ('created', True), ('new_version', True),
    ('exploitable', True), ('business_acceptance', True), ('equivalence_established', True),
    ('validation_call_id', 'another'), ('definition_revision', 'a' * 64),
])
def test_rls_boolean_lookup_rejects_a_forged_receipt_header(retained, field, value):
    import json
    decision = contract.retain(retained)
    with retained.service._db(retained.context) as db:
        schema = target_for(retained.data.path).schema
        result = db.core.exec_driver_sql(f'SELECT "{schema}".harness_retention_binding_0007(%s,%s,%s,%s,%s::jsonb)',
            (retained.context.tenant_id, retained.context.workspace_id, retained.context.actor_id,
             'retain_existing', json.dumps({**decision, field: value}))).fetchone()[0]
        assert result is False
