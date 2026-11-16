"""A model warning deposit reaches the private UI without accepting a rule."""
import json

from harness.core import AuthorizationPolicy, Capability, Registry, Runtime
from harness.persistence import migration_context
from harness.product.knowledge_capabilities import proposal_contract

from test_knowledge_authority import system  # noqa: F401


def test_authorized_doc_add_warning_emits_one_private_pending_proposal(system):
    authority, store, data, binding = system
    content = ('Risque de double comptage pour la jointure fixture orders vers supplier_versions '
        'sur supplier_id seul : le contrat fixture déclare plusieurs versions par fournisseur '
        'et le contrôle fixture join-grain a observé la duplication des commandes. '
        'Applicable à cette jointure et à la fenêtre contrôlée ; le contrôle ne prouve pas '
        'la convention de sélection temporelle pour les autres analyses.')
    arguments = {'scope': 'table', 'db': 'business', 'schema_name': 'main', 'table_name': 'orders',
                 'category': 'warning', 'content': content, 'source': 'auto'}
    def propose(values, context):
        handled, value = authority.intercept(binding, 'legacy.doc_add', values, context.idempotency_key)
        assert handled
        return value
    registry = Registry()
    registry.register(proposal_contract(Capability('legacy.doc_add', 'Annotation', propose,
        permission='legacy.write', read_only=False, mutation_class='knowledge')))
    with migration_context():
        runtime = Runtime(registry, data.path.parent.parent / 'warning-runtime.db',
            grants=('knowledge.propose',), authorization=AuthorizationPolicy(
                mode='required', technical_capabilities=('legacy.doc_add',)))
    try:
        result = runtime.call('legacy.doc_add', arguments, idempotency_key='scoped-warning')
        assert result.ok, result.to_dict()
        assert result.data['status'] == 'proposed' and result.data['category'] == 'warning'
        assert result.data['acceptance_status'] == 'proposed'
        assert result.data['certification_status'] == 'none'
        assert not result.data['capabilities']['can_exploit']
        replay = runtime.call('legacy.doc_add', arguments, idempotency_key='scoped-warning')
        assert replay.ok and replay.replayed
        assert authority.service('space').list(view='proposals', session_id=binding['session_id'],
            context=authority.context('alice', 'space'))['total'] == 1
        assert authority.service('space').list(context=authority.context('bob', 'space'))['total'] == 0
        with store.read_db() as db:
            rows = list(db.execute("SELECT e.payload,a.actor_id FROM events e JOIN product_event_audiences a "
                "ON a.sequence=e.sequence WHERE e.type='knowledge.changed'"))
            assert len(rows) == 1 and rows[0]['actor_id'] == 'alice'
            assert json.loads(rows[0]['payload'])['change'] == 'knowledge.proposed'
            assert content not in rows[0]['payload']
            assert db.execute('SELECT count(*) FROM knowledge_dependencies').fetchone()[0] == 0
    finally:
        runtime.store.close()
