"""Business conclusions stay short without losing evidence or executable joins."""
from contextlib import contextmanager
from dataclasses import replace
import json
import sqlite3

import pytest

from harness.knowledge import KnowledgeContext, KnowledgeError, KnowledgeService, install_schema
from harness.knowledge.business_text import business_text, support


CTX = KnowledgeContext('company', 'space', 'alice', {'business'},
    {'knowledge.propose', 'knowledge.consult', 'knowledge.accept', 'knowledge.exploit.personal'},
    session_id='session-0123456789abcdef', task_id='task-0123456789abcdef', caller='model')


@pytest.fixture
def service(tmp_path):
    @contextmanager
    def connect():
        with sqlite3.connect(tmp_path / 'knowledge.sqlite3') as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            yield db
    with connect() as db:
        install_schema(db)
    return KnowledgeService(connect)


def propose(service, **kwargs):
    return service.propose(kind='annotation', content='Les avoirs réduisent le montant net facturé.',
        scope={'resource': 'data://business/main/invoices'}, category='rule',
        provenance={'ref': 'source-contract'}, idempotency_key='proposal', context=CTX, **kwargs)


def test_business_title_search_and_separate_evidence_are_real_stored_fields(service):
    item = propose(service, title='Traitement des avoirs', evidence={
        'controls': [{'resource': 'data://business/main/invoices', 'rows': 38}],
        'limits': ['Montants hors taxes.'], 'api_key': 'never-store-this-secret'})
    assert item['title'] == 'Traitement des avoirs'
    assert item['summary'] == item['content']
    assert item['status'] == 'proposed' and item['acceptance_status'] == 'proposed'
    assert item['provenance']['support']['controls'][0]['rows'] == 38
    assert 'never-store-this-secret' not in json.dumps(item)
    human = replace(CTX, caller='human')
    assert service.list(view='personal_history', q='traitement des avoirs', context=human)['total'] == 1
    assert service.list(view='personal_history', q='réduisent', context=human)['total'] == 1
    assert service.list(view='personal_history', context=replace(human, actor_id='bob'))['total'] == 0


@pytest.mark.parametrize('text,code', [
    ('mot ' * 101, 'knowledge_business_text_too_long'),
    ('é' * 801, 'knowledge_business_text_too_long'),
    ('Règle de ' + CTX.session_id, 'knowledge_business_text_internal_reference'),
    ('Règle de ' + CTX.task_id, 'knowledge_business_text_internal_reference'),
    ('Règle\ud800', 'knowledge_business_text_invalid'),
])
def test_bad_conclusion_fails_before_any_mutation(service, text, code):
    with pytest.raises(KnowledgeError) as error:
        service.propose(kind='annotation', content=text, scope={'resource': 'data://business/main/invoices'},
            category='rule', provenance='control', idempotency_key='bad', context=CTX)
    assert error.value.code == code
    with service.connect_factory() as db:
        for table in ('knowledge_objects', 'knowledge_versions', 'knowledge_receipts', 'knowledge_outbox'):
            assert db.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0


def test_business_numbers_identifiers_and_unicode_remain_allowed():
    text = 'Le seuil de tolérance est de 5 % et 100 €. Référence métier abcdef0123456789abcdef0123456789.'
    assert business_text('annotation', text, {}, 'rule', CTX)['summary'] == text
    assert len(business_text('annotation', 'mot ' * 100, {}, 'tip', CTX)['summary'].split()) == 100


@pytest.mark.parametrize('value', [{'observation': '\ud800'}, {'result': float('nan')}, {}, [], 'prose'])
def test_malformed_evidence_has_typed_error(value):
    with pytest.raises(KnowledgeError) as error:
        support(value)
    assert error.value.code == 'knowledge_evidence_invalid'


def test_complete_composite_temporal_join_is_never_summarized_in_place(service):
    definition = {'schema_version': 1, 'name': 'Fournisseur applicable à la facture',
        'description': 'Conditions intégrales de rapprochement. ' * 80,
        'source': 'data://business/main/invoices', 'target': 'data://business/main/suppliers',
        'keys': [{'source': 'supplier_id', 'target': 'id'}, {'source': 'organization_id', 'target': 'org'}],
        'conditions': {'op': 'eq', 'left': {'side': 'target', 'column': 'deleted'},
                       'right': {'type': 'boolean', 'value': False}},
        'temporal': {'at': {'side': 'source', 'column': 'posting_date'},
            'start': {'side': 'target', 'column': 'valid_from'}, 'end': {'side': 'target', 'column': 'valid_to'}},
        'cardinality': 'N:1', 'provenance': {'ref': 'dbt-model', 'method': 'observed'}}
    item = service.propose(kind='relation', content=definition, scope={}, provenance='discriminating-control',
        title='Fournisseur historique', summary='Chaque facture utilise le fournisseur de son organisation valable à sa date comptable.',
        evidence={'controls': ['Vérification des bornes, suppressions et multiplicités.']},
        idempotency_key='join', context=CTX)
    assert item['content']['description'] == definition['description']
    assert sorted(item['content']['keys'], key=lambda pair: pair['source']) == sorted(definition['keys'], key=lambda pair: pair['source'])
    assert item['content']['conditions'] == definition['conditions']
    assert item['content']['temporal']['end_inclusive'] is False
    assert item['summary'] != item['content']['description']
    assert service.list(view='personal_history', q='date comptable', context=replace(CTX, caller='human'))['total'] == 1
    assert service.get(item['id'], context=CTX)['content'] == item['content']


def test_automatic_relation_title_cannot_smuggle_internal_origin():
    with pytest.raises(KnowledgeError) as error:
        business_text('relation', {'name': 'Jointure ' + CTX.session_id}, {}, '', CTX, summary='Une règle exploitable.')
    assert error.value.code == 'knowledge_business_text_internal_reference'


def test_model_cannot_forge_presentation_and_conflicting_summary(service):
    item = service.propose(kind='annotation', content='Les avoirs réduisent le net.',
        scope={'resource': 'data://business/main/invoices'}, category='rule',
        provenance={'ref': 'control', '_harness_business': {'title': 'Faux', 'summary': 'Faux'}},
        idempotency_key='forged', context=CTX)
    assert item['title'] != 'Faux' and item['summary'] == item['content']
    with pytest.raises(KnowledgeError) as error:
        propose(service, summary='Une conclusion contradictoire.')
    assert error.value.code == 'knowledge_business_text_conflict'


def test_old_long_immutable_version_readable_after_new_short_revision(service):
    # Seed through the same historical operator path, never bypass immutable triggers.
    with service.connect_factory() as db:
        db.execute('CREATE TABLE resources(id TEXT PRIMARY KEY,source TEXT NOT NULL)')
        db.execute('INSERT INTO resources VALUES(?,?)', ('data://business/main/invoices', 'business'))
        db.execute('CREATE TABLE annotations(id TEXT PRIMARY KEY,resource TEXT,kind TEXT,text TEXT,status TEXT,provenance TEXT,created_at TEXT)')
        old = 'Ancienne conclusion complète. ' * 100
        db.execute('INSERT INTO annotations VALUES(?,?,?,?,?,?,?)',
            ('old', 'data://business/main/invoices', 'rule', old, 'confirmed', 'legacy', '2026-01-01'))
    operator = replace(CTX, caller='operator', permissions={'knowledge.migrate'})
    report = service.import_legacy(idempotency_key='import', context=operator,
        actor_map={'annotations:old': 'alice'}, proof_verifier=lambda record: {
            'actor_id': 'alice', 'original_hash': record['original_hash'], 'receipt_id': 'fixture-exact-acceptance'})
    identifier = report['items'][0]['id']
    # Operator import retains the unmodified text, even though new proposals are bounded.
    item = service.get(identifier, context=replace(CTX, caller='human'))
    assert item['content'] == old
    assert service.history(identifier, context=replace(CTX, caller='human'))['items'][0]['content'] == old
    revised = service.revise(identifier, content='Les avoirs réduisent le montant net.',
        expected_revision=item['state_revision'], version_id=item['version_id'],
        idempotency_key='short-revision', context=CTX)
    assert len(revised['content']) < 100 and revised['category'] == item['category'] == 'rule'
    assert any(version['content'] == old for version in service.history(identifier, context=replace(CTX, caller='human'))['items'])
    with service.connect_factory() as db:
        assert old in [json.loads(row[0]) for row in db.execute('SELECT content_json FROM knowledge_versions')]


def test_product_contract_handles_legacy_schema_none_without_changing_tool_name():
    from harness.core import Capability
    from harness.product.knowledge_capabilities import proposal_contract
    cap = Capability('legacy.doc_add', 'Add note', lambda args, ctx: {}, permission='doc.write', read_only=False)
    result = proposal_contract(cap)
    assert result.name == cap.name and result.input_schema['properties']['evidence']
    assert result.permission == 'knowledge.propose' and cap.input_schema is None


@pytest.mark.parametrize('changed', [{'title': 'Autre titre'}, {'evidence': {'control': 'other'}}])
def test_revision_idempotency_includes_new_presentation_and_evidence(service, changed):
    item = propose(service)
    args = dict(content='Les avoirs sont déduits du net.', expected_revision=item['state_revision'],
        version_id=item['version_id'], idempotency_key='revise', context=CTX,
        title='Avoirs déduits', evidence={'control': 'original'})
    revised = service.revise(item['id'], **args)
    assert service.revise(item['id'], **args)['replayed']
    with pytest.raises(KnowledgeError) as error:
        service.revise(item['id'], **dict(args, **changed))
    assert error.value.code == 'idempotency_conflict'
    assert service.get(item['id'], context=CTX)['version_id'] == revised['version_id']
