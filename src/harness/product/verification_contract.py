"""Typed KM review scope and outcomes, derived from server-bound evidence only.

The ordinary methodology engine remains the executor. This contract adds one
exact-target obligation; it neither certifies knowledge nor interprets prose as
proof. A completed provider task is deliberately not a verification outcome.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json

from harness.knowledge.cardinality import cardinality_contradicts, observed_cardinality, preserves_definition
from harness.relations.models import definition_revision
from .store import ProductError


@dataclass(frozen=True, slots=True)
class VerificationContract:
    snapshot_json: str

    @property
    def snapshot(self):
        return json.loads(self.snapshot_json)

    @property
    def request(self):
        return ('Vérifie sur les données la relation sélectionnée et sa cardinalité.'
            if self.snapshot['kind'] == 'relation' else
            'Vérifie la connaissance sélectionnée sur son périmètre et distingue les preuves des hypothèses.')

    def intent(self):
        from .methodology_intent import classify_intent
        from .analytical_contract import obligation_contract
        # Default fields come from the ordinary contract, never from the JSON
        # content or narrative of the stored knowledge object.
        value = classify_intent('')
        relation = self.snapshot['kind'] == 'relation'
        value.update(kind='analysis', empirical_required=True,
            requested_claims=['relation_effects'] if relation else ['observation'],
            requested_deliverables=[], analysis_scope='relation' if relation else 'data',
            authority='server_verification_target', basis=['server_verification_target'])
        value['analytical_contract'] = obligation_contract('', kind='analysis',
            claims=value['requested_claims'], period_required=False)
        value['analytical_contract']['authority'] = 'server_verification_target'
        return value

    def assess(self, records):
        """Only committed, currently authorized runtime records are accepted."""
        snapshot = self.snapshot
        base = {'schema_version': 1, 'object_id': snapshot['id'],
            'version_id': snapshot['version_id'], 'revision': snapshot['revision'],
            'status': 'blocked', 'reason': 'target_not_observed', 'checks': [], 'evidence_ids': []}
        if snapshot['kind'] != 'relation':
            # Free-form claims are not closed assertions. Their investigation
            # can supply evidence, but cannot establish their truth by itself.
            from .analytical_contract import result_observation
            from harness.compat.semantics import resolve
            for record in records:
                result = record.get('result') or {}
                if result.get('ok') is not True:
                    continue
                semantics = resolve(record.get('name', '').removeprefix('legacy.'))
                observation = result_observation(semantics, result.get('data')) if semantics else None
                resource = snapshot.get('scope', {}).get('resource')
                if observation and observation.get('measured') and resource in observation.get('subjects', ()):
                    base.update(status='partial', reason='annotation_claim_requires_review')
                    base['checks'] = [{'kind': 'observation', 'status': 'observed'}]
                    base['evidence_ids'].extend(result.get('evidence_ids') or [])
            return base
        expected = snapshot['content']
        for record in records:
            if record.get('name', '').removeprefix('legacy.') not in {'validate_join', 'data.validate_relation'}:
                continue
            result = record.get('result') or {}
            report = result.get('data')
            if result.get('ok') is not True or not isinstance(report, dict):
                continue
            if result.get('cached') is True or result.get('replayed') is True:
                applicability = (result.get('methodology') or {}).get('review', {}).get('applicability', {})
                if not all(applicability.get(axis) is True for axis in ('source', 'population', 'period', 'state', 'freshness')):
                    continue
            actual = report.get('definition')
            if not isinstance(actual, dict) or not preserves_definition(expected, actual):
                continue
            if report.get('relation_revision') != definition_revision(actual):
                continue
            measured, _, _ = observed_cardinality(report, report.get('source_state') or {})
            if report.get('status') not in {'valid', 'invalid', 'incomplete'}:
                continue
            base['evidence_ids'] = list(dict.fromkeys(result.get('evidence_ids') or []))
            base['checks'] = [{'kind': 'relation_definition', 'status': 'matched'},
                {'kind': 'cardinality', 'status': 'observed' if measured != 'unknown' else 'unmeasured'}]
            original_assumptions = (actual.get('cardinality', 'unknown') == expected.get('cardinality', 'unknown')
                and bool(expected.get('source_grain')) and bool(expected.get('target_grain')))
            if measured != 'unknown' and (cardinality_contradicts(expected.get('cardinality', 'unknown'), measured)
                    or report.get('status') == 'invalid' and original_assumptions):
                base.update(status='contradicted', reason='relation_checks_failed')
            elif report.get('status') == 'valid' and measured != 'unknown':
                base.update(status='performed', reason='relation_checked_on_observed_scope')
            else:
                base.update(status='partial', reason='relation_checks_incomplete')
        return base

    def pending(self, records, available):
        outcome = self.assess(records)
        if outcome['status'] in {'performed', 'contradicted'}:
            return None
        relation = self.snapshot['kind'] == 'relation'
        actions = []
        tools = []
        if relation and outcome['status'] == 'blocked' and 'validate_join' in available:
            definition = deepcopy(self.snapshot['content'])
            if definition.get('source_grain') and definition.get('target_grain'):
                actions = [{'name': 'validate_join', 'arguments': {'definition': definition}}]
            else:
                tools = ['validate_join']
        return {'kind': 'verification_target', 'key': self.snapshot['version_id'],
            'message': ('Contrôler la définition complète de la relation sélectionnée, sur sa population, '
                'sans remplacer ses rôles, filtres ou conditions temporelles. Une mesure absente reste une limite.'
                if relation else 'Les preuves de cette connaissance doivent être examinées sur sa portée exacte ; '
                'l’exécution de la tâche ne confirme pas automatiquement son affirmation.'),
            'actions': actions, 'available_tools': tools, 'blocked': not actions and not tools,
            'reasons': [outcome['reason']]}


def load_contract(knowledge, store, binding):
    """Resolve a server-created private review, including its subsequent tasks."""
    with store.read_db() as db:
        row = db.execute('''SELECT c.content FROM knowledge_verifications v
            JOIN product_task_context c ON c.task_id=v.task_id AND c.actor_id=v.actor_id
                AND c.session_id=v.session_id AND c.kind='model'
            JOIN tasks current_task ON current_task.id=? AND current_task.session_id=v.session_id
                AND current_task.user_id=v.actor_id
            WHERE v.actor_id=? AND v.workspace_id=? AND v.session_id=?''',
            (binding['task_id'], binding['user_id'], binding['workspace_id'], binding['session_id'])).fetchone()
    if row is None:
        return None
    ctx = knowledge.context(binding['user_id'], binding['workspace_id'], binding['session_id'],
        binding['task_id'], caller='model')
    if ctx.verification_target is None:
        raise ProductError('knowledge_verification_context_invalid',
            'Le contexte de ce réexamen est indisponible ; relancez-le depuis la fiche.', 409)
    snapshot = json.loads(row['content'])['verification']
    return VerificationContract(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))
