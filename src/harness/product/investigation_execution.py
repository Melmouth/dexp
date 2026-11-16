"""Execute only concrete server-prepared investigation work through the MCP gate.

The coordinator never interprets SQL cells or model suggestions as executable
work. The review owns scope; the runtime owns authority, effects and receipts.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import inspect
import json
import re


_READ_ACTIONS = frozenset({
    "doc_lookup", "doc_search", "km_lookup", "km_list", "describe_schema",
    "profile_table", "profile_column", "check_duplicates", "check_nulls",
    "check_cardinality", "check_orphans", "validate_join", "harness_read_result",
})
_RELATION_PROPOSALS = frozenset({"km_add", "data_relate"})
_ANNOTATION_PROPOSALS = frozenset({"doc_add"})
_PROPOSAL_ACTIONS = _RELATION_PROPOSALS | _ANNOTATION_PROPOSALS
_LOCAL_CAPITALIZATION_READS = frozenset({"doc_lookup", "doc_search", "km_lookup", "km_list"})
_CAPITALIZATION_KINDS = frozenset({"annotation_review", "annotation_proposal", "relation_proposal"})


def prior_capitalization(store, binding, request):
    """Read prior dispositions on explicit resumption, without scheduling work.

    Only opaque references and historical outcomes leave this reader. The
    ordinary result reader must reauthorize any underlying evidence; a previous
    outcome never grants permission, proves current applicability or retries a
    mutation. Latest review dispositions take precedence over older attempts.
    """
    from .methodology_intent import normalized
    intent = binding.get('methodology_intent') or {}
    permissions = set(binding.get('permissions', ()))
    value = normalized(request)
    requested = (intent.get('capitalization_requested') and intent.get('reuse_requested')) or (
        re.search(r'\b(?:repren\w*|repris\w*|reessai\w*|reessaie\w*|reessay\w*|reprise|retry|resume|reconcile)\b', value)
        and re.search(r'\b(?:annotations?|jointures?|connaissances?|capitalisation|km|knowledge|relations?)\b', value))
    if (not requested or intent.get('capitalization_forbidden')
            or not permissions.intersection({'knowledge.propose', '*'})):
        return None
    event_limit, item_limit = 64, 32
    with store.read_db() as db:
        rows = db.execute('''SELECT e.sequence,e.task_id,e.type,e.payload FROM events e
            JOIN tasks t ON t.id=e.task_id
            WHERE e.session_id=? AND e.task_id<>? AND t.user_id=?
                AND e.type IN ('internal.methodology.review','internal.investigation.action')
                AND NOT EXISTS (SELECT 1 FROM product_event_audiences a
                    WHERE a.sequence=e.sequence AND a.actor_id<>?)
            ORDER BY e.sequence DESC LIMIT ?''',
            (binding['session_id'], binding['task_id'], binding['user_id'],
             binding['user_id'], event_limit + 1)).fetchall()
    by_attempt, reviewed = {}, set()
    for row in rows[:event_limit]:
        payload = json.loads(row['payload'])
        if not isinstance(payload, dict):
            continue
        task = row['task_id']
        if row['type'] == 'internal.methodology.review':
            if task in reviewed:
                continue
            capitalization = payload.get('capitalization') or {}
            dispositions = capitalization.get('attempts') if isinstance(capitalization, dict) else None
            if not isinstance(dispositions, list):
                continue
            reviewed.add(task)
        elif task in reviewed or payload.get('kind') not in _CAPITALIZATION_KINDS:
            continue
        else:
            from .investigation_plan import capitalization_state
            dispositions = capitalization_state(allowed=True, forbidden=False, compared=False,
                known=False, work=[], records=[], attempts=[payload])['attempts']
        for disposition in dispositions:
            if not isinstance(disposition, dict) or not isinstance(disposition.get('key'), str):
                continue
            key = (task, disposition['key'])
            if key not in by_attempt:
                by_attempt[key] = {'task_id': task, 'sequence': row['sequence'],
                    **{field: deepcopy(disposition.get(field)) for field in
                       ('key', 'kind', 'status', 'error_code', 'call_id', 'run_id')}}
    pending = [item for item in by_attempt.values() if item['status'] in
        {'admission_refused', 'failed', 'reconciliation_required', 'awaiting_comparison'}]
    return {'schema_version': 1, 'scope': 'same_session_and_actor', 'historical': True,
        'items': pending[:item_limit], 'complete': len(rows) <= event_limit and len(pending) <= item_limit,
        'scanned_events': min(len(rows), event_limit), 'event_limit': event_limit, 'item_limit': item_limit,
        'automatic_retry': False, 'current_authorization_required': True,
        'instruction': 'Ces états historiques répondent à la demande de reprise. Relire les reçus accessibles '
            'et les connaissances actuelles avant toute décision ; ne pas rejouer une opération incertaine.'}


def action_identity(name, arguments):
    return hashlib.sha256(json.dumps([name, arguments], ensure_ascii=False,
        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def opportunity_identity(action):
    """Stable business work, independent of a renewable assistance token."""
    key = action.get('obligation')
    if not isinstance(key, str) or not key:
        return None
    family = 'relation' if action.get('kind') == 'relation_proposal' else 'annotation'
    if key in {'annotation_review', 'annotation_proposal'}:
        key = 'annotation'
    return action_identity(family, {'obligation': key})


def prepared_actions(verdict, *, deduplicate=True):
    """Select closed actions, never synthesize missing grain, SQL or prose."""
    seen = set()
    items = [(item, True) for item in verdict.get('pending', ())]
    items.extend((item, False) for item in verdict.get('advisory', ()))
    for item, required in items:
        if not isinstance(item, dict) or item.get("blocked") is True:
            continue
        for action in item.get("actions", ()):
            if not isinstance(action, dict) or action.get("requires_arguments"):
                continue
            name, arguments = action.get("name"), action.get("arguments")
            if not isinstance(arguments, dict) or name not in _READ_ACTIONS | _PROPOSAL_ACTIONS:
                continue
            if name in _RELATION_PROPOSALS and (set(arguments) != {"assistance_id"}
                    or not isinstance(arguments["assistance_id"], str)):
                continue
            if name in _ANNOTATION_PROPOSALS:
                reference = action.get('_source_reference')
                candidate = item.get('candidate_reference')
                fact_id = item.get('fact_id')
                if (item.get('kind') != 'annotation_proposal' or not isinstance(fact_id, str)
                        or item.get('key') != fact_id or not isinstance(reference, dict)
                        or not isinstance(candidate, dict) or not arguments.get('evidence')):
                    continue
                # Both references originate in the authorized result review,
                # never in model prose. Keep their exact receipt identity.
                source = reference.get('arguments') or {}
                support = candidate.get('arguments') or {}
                if (reference.get('name') != 'harness_read_result'
                        or candidate.get('name') != 'harness_read_result'
                        or not source.get('result_id') or source.get('result_id') != support.get('result_id')
                        or source.get('view_sha256') != support.get('view_sha256')
                        or not source.get('view_sha256')):
                    continue
            # A previous result is only reread to resolve a prepared action. It
            # does not itself establish progress or authorize the referenced work.
            key = action_identity(name, arguments)
            if not deduplicate or key not in seen:
                seen.add(key)
                yield {"name": name, "arguments": deepcopy(arguments), "key": key,
                    "kind": item.get("kind"), "obligation": item.get("key"), 'required': required}


class InvestigationExecution:
    """Task-scoped monotone execution with durable retry identities.

    On interruption a started operation remains uncertain. It is not replayed
    automatically: retained tool receipts and normal runtime recovery own that
    reconciliation. This also applies to read operations with material cost.
    """

    def __init__(self, binding, *, review, record, history=()):
        self.binding, self.review, self.record = binding, review, record
        self.lock = asyncio.Lock()
        self.attempted = {row["key"] for row in history
            if isinstance(row, dict) and isinstance(row.get("key"), str)}
        self.receipts = [deepcopy(row) for row in history
            if isinstance(row, dict) and row.get('status') in {'completed', 'failed'}]
        self.proposed = {opportunity_identity(row) for row in history
            if isinstance(row, dict) and row.get('name') in _PROPOSAL_ACTIONS}
        self.ready_scope = next((deepcopy(row) for row in history
            if isinstance(row, dict) and row.get('status') == 'scope_frozen'), None)
        self.verdict = None
        self._attempts = {}
        for row in history:
            if isinstance(row, dict) and isinstance(row.get('key'), str):
                self._attempts[row['key']] = deepcopy(row)
        self._publish_attempts()

    def _publish_attempts(self):
        self.binding['investigation_attempts'] = tuple(deepcopy(list(self._attempts.values())))

    async def _record(self, value):
        result = self.record(value)
        if inspect.isawaitable(result):
            await result
        if isinstance(value.get('key'), str):
            self._attempts[value['key']] = deepcopy(value)
            self._publish_attempts()

    async def prepare(self, execute=None, *, seal=True):
        async with self.lock:
            self.binding["answer_publication_ready"] = False
            verdict = await self.review()
            scope = self.ready_scope
            # Only the currently selected predicates may start a proactive
            # check. Newly discovered branches cannot grow this preparation.
            explorations = {action['obligation'] for action in prepared_actions(verdict, deduplicate=False)
                if action['kind'] == 'relational_exploration'} if scope is None else set()
            while execute is not None:
                if verdict.get('decision') == 'partial':
                    break
                if verdict.get('decision') == 'complete':
                    if scope is None:
                        scope = self._scope(verdict)
                actions = [action for action in prepared_actions(verdict)
                    if action["key"] not in self.attempted
                    and self._admitted(action, scope, explorations=explorations)]
                if not actions:
                    break
                # Dependencies are re-evaluated after each committed operation.
                # Internal composite tools parallelize independent measurements.
                action = actions[0]
                self.attempted.add(action["key"])
                if action['name'] in _PROPOSAL_ACTIONS:
                    self.proposed.add(opportunity_identity(action))
                await self._record({**action, "status": "started"})
                result = await execute(action["name"], action["arguments"],
                    "investigation:" + self.binding["task_id"] + ":" + action["key"])
                ok = result.ok if hasattr(result, "ok") else result.get("ok") is True
                error = getattr(result, "error", None) if hasattr(result, "ok") else result.get("error")
                code = getattr(error, "code", None) if not isinstance(error, dict) else error.get("code")
                delivery = getattr(result, 'delivery', None) if hasattr(result, 'ok') else result.get('delivery')
                details = getattr(error, 'details', None) if not isinstance(error, dict) else error.get('details')
                handler_executed = None
                for facts in (details, delivery):
                    if isinstance(facts, dict) and type(facts.get('handler_executed')) is bool:
                        handler_executed = facts['handler_executed']
                receipt = {"key": action["key"], "name": action["name"],
                    'kind': action['kind'], 'obligation': action['obligation'],
                    "status": "completed" if ok else "failed", "error_code": code,
                    "call_id": getattr(result, "call_id", None) if hasattr(result, 'ok') else result.get('call_id'),
                    "run_id": getattr(result, "run_id", None) if hasattr(result, 'ok') else result.get('run_id'),
                    'handler_executed': handler_executed}
                self.receipts.append(receipt)
                await self._record(receipt)
                verdict = await self.review()
                if (self.ready_scope is None and scope is not None and ok and receipt['call_id']
                        and action['name'] in _READ_ACTIONS - _LOCAL_CAPITALIZATION_READS):
                    # A measured predicate can yield several independent facts.
                    # Admit only facts backed by this exact new execution receipt.
                    derived = self._scope(verdict, source_call_id=receipt['call_id'])
                    scope = {**scope,
                        'read_keys': sorted(set(scope['read_keys']) | set(derived['read_keys'])),
                        'opportunities': sorted(set(scope['opportunities']) | set(derived['opportunities']))}
            self.verdict = verdict
            if seal and verdict.get('decision') == 'complete':
                await self._freeze_scope(scope or self._scope(verdict))
            self.binding["answer_publication_ready"] = verdict.get("decision") == "complete"
            self.binding["investigation_preflight"] = verdict
            return verdict

    @staticmethod
    def _scope(verdict, *, source_call_id=None):
        if source_call_id is not None:
            def supported(item):
                references = [item.get('candidate_reference')]
                if item.get('candidate_reference') is None:
                    references.extend(action.get('_source_reference') for action in item.get('actions', ())
                        if isinstance(action, dict))
                return any(isinstance(ref, dict) and ref.get('name') == 'harness_read_result'
                    and (ref.get('arguments') or {}).get('result_id') == source_call_id for ref in references)
            verdict = {field: [item for item in verdict.get(field, ()) if supported(item)]
                for field in ('pending', 'advisory')}
        # Several distinct findings can share the same local comparison. The
        # read executes once, but freezing must retain every original finding.
        actions = [action for action in prepared_actions(verdict, deduplicate=False)
            if action['kind'] in _CAPITALIZATION_KINDS
            and action['name'] in _LOCAL_CAPITALIZATION_READS | _PROPOSAL_ACTIONS]
        return {'status': 'scope_frozen',
            'read_keys': sorted(action['key'] for action in actions
                if action['name'] in _LOCAL_CAPITALIZATION_READS),
            'opportunities': sorted({identity for action in actions
                if (identity := opportunity_identity(action)) is not None})}
    async def seal_scope(self):
        """Freeze at composition, never after an early metadata observation."""
        async with self.lock:
            if self.verdict and self.verdict.get('decision') == 'complete':
                await self._freeze_scope(self._scope(self.verdict))

    async def _freeze_scope(self, scope):
        if self.ready_scope is not None:
            return
        # Recovery cannot expand optional work after final composition starts.
        await self._record(scope)
        self.ready_scope = scope

    def _admitted(self, action, scope, *, explorations=()):
        proposal = action['name'] in _PROPOSAL_ACTIONS
        opportunity = opportunity_identity(action)
        if proposal and (opportunity is None or opportunity in self.proposed):
            return False
        if action['required']:
            return True
        if action['kind'] == 'relational_exploration':
            return action['obligation'] in explorations and action['name'] in _READ_ACTIONS
        if scope is None:
            return True
        if action['kind'] not in _CAPITALIZATION_KINDS:
            return False
        if proposal:
            # A local comparison may prepare one deposit for the SAME fact.
            return opportunity in scope['opportunities']
        return (action['name'] in _LOCAL_CAPITALIZATION_READS
            and action['key'] in scope['read_keys'])

    def delivery(self):
        verdict = self.verdict or {}
        plan = verdict.get("investigation_plan") or verdict.get("state", {}).get("investigation_plan") or {}
        required = verdict.get("pending", ())
        advice = verdict.get("advisory", ())
        return {"schema_version": 1, "authority": "server_investigation_review",
            "ready": self.binding.get("answer_publication_ready") is True,
            "plan_revision": plan.get("revision"),
            "required_count": len(required), "opportunity_count": len(advice),
            'executed_count': len(self.receipts),
            'executed_results': [{
                'tool': item['name'], 'status': item['status'], 'error_code': item.get('error_code'),
                'read': {'name': 'harness_read_result', 'arguments': {'result_id': item['call_id']}}
                    if item.get('call_id') else None,
            } for item in self.receipts[-8:]],
            'executed_results_complete': len(self.receipts) <= 8,
            "instruction": (
                "Les contrôles nécessaires disponibles sont terminés. Réponds une seule fois à toute la demande, "
                "avec les limites pertinentes. Les opportunités de capitalisation ne retardent pas la réponse."
                if self.binding.get("answer_publication_ready") else
                "Poursuis les seuls contrôles nécessaires à la demande. Donne des avancements courts ; "
                "ne rédige pas encore de synthèse complète. Une indisponibilité reste une limite explicite."),
            "required": [{key: deepcopy(item[key]) for key in ("kind", "message", "available_tools",
                "requires_arguments", "definition_reference", "completion_action_reference") if key in item}
                for item in required[:8]],
            "capitalization": deepcopy(verdict.get("capitalization") or plan.get("capitalization")),
            **({'prior_capitalization': deepcopy(self.binding['prior_capitalization'])}
               if isinstance(self.binding.get('prior_capitalization'), dict) else {})}
