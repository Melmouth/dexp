"""The isolated legacy worker only sees an authorized KM projection."""
import json
import sqlite3

from harness.compat import LegacyBridge
from harness.data import DataService, Source
from harness.knowledge import KnowledgeContext, install_schema, knowledge_scope
from harness.persistence import migration_context


def test_legacy_batch_search_never_reads_global_raw_knowledge(tmp_path):
    source = tmp_path / 'source.sqlite3'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE orders(id INTEGER)')
    data = DataService(tmp_path / 'data', [Source('business', 'sqlite', str(source))])
    data.refresh('business')
    bridge = LegacyBridge(tmp_path / 'public', state_path=tmp_path / 'legacy', data_service=data)
    data.annotate('data://business/main/orders', 'UNAUTHORIZED_OLD_RULE', provenance='unreviewed global legacy', confirmed=True)
    with migration_context(), data._connect() as db:
        install_schema(db)
    def actor(name, caller='model'):
        return KnowledgeContext('tenant', 'workspace', name, {'business'},
            {'knowledge.propose', 'knowledge.accept', 'knowledge.consult', 'knowledge.exploit.personal'},
            'conversation', 'task', caller=caller)
    with knowledge_scope(actor('alice')):
        item = data.knowledge.propose(kind='annotation', content='SAFE_RULE', category='rule',
            scope={'resource': 'data://business/main/orders'}, provenance='measured scope', idempotency_key='propose')
    data.knowledge.decide(item['id'], decision='accept', expected_revision=item['state_revision'],
        idempotency_key='accept', context=actor('alice', caller='human'))
    with knowledge_scope(actor('alice')):
        own = bridge.call('doc_search_batch', {'queries': ['rule']}, grants=('legacy',))
    assert own.ok, own.to_dict()
    assert 'SAFE_RULE' in own.data['text'] and 'UNAUTHORIZED_OLD_RULE' not in json.dumps(own.data)
    assert own.data['knowledge_dependencies'][0]['id'] == item['id']
    with knowledge_scope(actor('bob')):
        other = bridge.call('doc_search_batch', {'queries': ['rule']}, grants=('legacy',))
    assert other.ok, other.to_dict()
    assert 'SAFE_RULE' not in json.dumps(other.data) and 'UNAUTHORIZED_OLD_RULE' not in json.dumps(other.data)
    assert other.data['knowledge_dependencies'] == []
