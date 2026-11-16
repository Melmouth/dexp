"""Shared client hooks. Local receipts contain identifiers, never tool payloads."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import sqlite3
from harness.persistence import connect_local_state
import sys
import time

from .export import EVENTS
from . import discovery, guards, knowledge, proofs, routing, workflows
from harness.transports.tool_names import is_public_capability, split_arguments, tool_name

MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024
MAX_WELCOME_PROMPTS = 3
MAX_INTERNAL_IDENTIFIERS = 2000
MAX_WRITE_RETRIES = 2000
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_EVIDENCE_ID = re.compile(r"[a-f0-9]{32}\Z")
_INTERNAL_LABEL = re.compile(r'\b(?:(?:audit_|last_|since_)?(?:run|call)|evidence|session)_ids?\b', re.I)
_DISPLAYED_IDENTIFIER = re.compile(r'(?<![a-fA-F0-9])[a-fA-F0-9]{32}(?![a-fA-F0-9])')


def _remember_identifiers(state, result):
    """Retain bounded opaque receipts across turns, never source payloads."""
    if not isinstance(result, dict):
        return
    values = [result.get('run_id'), result.get('call_id')]
    if isinstance(result.get('evidence_ids'), list):
        values += result['evidence_ids']
    remembered = dict.fromkeys(state.get('internal_identifiers', []))
    for value in values:
        if isinstance(value, str) and _EVIDENCE_ID.fullmatch(value):
            remembered.pop(value, None)
            remembered[value] = None
    state['internal_identifiers'] = list(remembered)[-MAX_INTERNAL_IDENTIFIERS:]


def _exposes_internal_identifiers(text, state):
    """Known execution IDs or explicitly labelled audit IDs, not business hashes."""
    if not isinstance(text, str):
        return False
    known = set(state.get('internal_identifiers', []))
    for receipt in state.get('receipts', []):
        known.update(receipt.get('evidence_ids', []))
        known.update(value for key in ('run_id', 'call_id') if (value := receipt.get(key)))
    for run_id, record in state.get('proofs', {}).get('runs', {}).items():
        known.add(run_id)
        known.update(value for key, value in record.items() if key.endswith('_call_id') and value)
    if any(match.group().lower() in known for match in _DISPLAYED_IDENTIFIER.finditer(text)):
        return True
    # Also catch invented/previous audit identifiers beside their technical label.
    # A 32-character business key alone is never sufficient to trigger the guard.
    return any(_DISPLAYED_IDENTIFIER.search(text[match.end():match.end() + 256])
               for match in _INTERNAL_LABEL.finditer(text))


def _welcome_line():
    from harness.product_release import product_manifest

    try:
        version = metadata.version('data-harness')
    except metadata.PackageNotFoundError:
        version = None
    label = (f'v{version}' if isinstance(version, str)
             and re.fullmatch(r'[0-9][A-Za-z0-9.!+_-]{0,63}', version) else 'version indisponible')
    return f'🔧 **{product_manifest()["display_name"]} {label} — Bonjour !**'


def _transcript_path(client, payload):
    """Only read the client's own conversation journal, never arbitrary hook paths."""
    raw = payload.get('transcript_path')
    if not isinstance(raw, str) or not raw or '\x00' in raw:
        return None
    home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')) if client == 'codex' \
        else Path(os.environ.get('CLAUDE_CONFIG_DIR', Path.home() / '.claude'))
    allowed = (home / ('sessions' if client == 'codex' else 'projects')).resolve()
    try:
        path = Path(raw)
        if path.is_symlink():
            return None
        path = path.resolve(strict=True)
        if path.is_relative_to(allowed) and path.suffix == '.jsonl' and path.is_file():
            return path
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _is_subagent(client, payload):
    """Use client metadata to distinguish an internal handoff from a public answer."""
    agent_id = payload.get('agent_id')
    if client == 'claude':
        # agent_type alone also exists for a main session launched with --agent.
        return isinstance(agent_id, str) and 0 < len(agent_id) <= 512
    path = _transcript_path(client, payload)
    if path is None:
        return False
    try:
        with path.open('rb') as stream:
            first = stream.readline(64 * 1024 + 1)
        if len(first) > 64 * 1024:
            return False
        row = json.loads(first)
        meta = row.get('payload', {})
        source = meta.get('source')
        return (row.get('type') == 'session_meta' and meta.get('id') == payload.get('session_id')
                and isinstance(source, dict) and isinstance(source.get('subagent'), dict)
                and isinstance(source['subagent'].get('thread_spawn'), dict)
                and bool(source['subagent']['thread_spawn'].get('parent_thread_id')))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _new_welcome(client, payload):
    path = _transcript_path(client, payload)
    return {'status': 'pending', 'line': _welcome_line(), 'prompt_requests': 0,
            'correction_requested': False, 'strict_output': False,
            'position': 'unverified', 'proof': None,
            'transcript': hashlib.sha256(str(path).encode()).hexdigest() if path else None,
            'offset': path.stat().st_size if path else 0}


def _assistant_text(record, client):
    if not isinstance(record, dict):
        return None
    if client == 'codex':
        if record.get('type') != 'response_item':
            return None
        message = record.get('payload')
        if not isinstance(message, dict) or message.get('type') != 'message':
            return None
        if message.get('channel') not in (None, 'commentary', 'final'):
            return None
        if message.get('phase') not in (None, 'commentary', 'final', 'final_answer'):
            return None
    else:
        if record.get('type') != 'assistant':
            return None
        message = record.get('message')
    if not isinstance(message, dict) or message.get('role') != 'assistant':
        return None
    content = message.get('content')
    if not isinstance(content, list):
        return None
    return '\n'.join(part['text'] for part in content if isinstance(part, dict)
                     and part.get('type') in ('text', 'output_text') and isinstance(part.get('text'), str))


def _transcript_messages(client, payload, welcome):
    path = _transcript_path(client, payload)
    if path is None:
        return [], False
    identity = hashlib.sha256(str(path).encode()).hexdigest()
    if welcome['transcript'] not in (None, identity):
        return [], False
    offset = welcome['offset']
    try:
        with path.open('rb') as stream:
            if offset > path.stat().st_size:
                return [], False
            if offset:
                stream.seek(offset - 1)
                if stream.read(1) != b'\n':
                    stream.readline(MAX_TRANSCRIPT_BYTES)
            else:
                stream.seek(0)
            raw = stream.read(MAX_TRANSCRIPT_BYTES + 1)
    except OSError:
        return [], False
    complete = len(raw) <= MAX_TRANSCRIPT_BYTES
    raw = raw[:MAX_TRANSCRIPT_BYTES]
    messages = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            complete = False
            continue
        text = _assistant_text(record, client)
        if text and text.strip():
            messages.append(text)
    return messages, complete


def _starts_with_welcome(text, line):
    if not isinstance(text, str):
        return False
    first = next((item for item in text.splitlines() if item.strip()), '')
    return first == line


def _observe_welcome(client, payload, welcome, event):
    messages, complete = _transcript_messages(client, payload, welcome)
    for index, text in enumerate(messages):
        if _starts_with_welcome(text, welcome['line']):
            position = 'late' if index else 'first' if complete else 'unverified'
            welcome.update(status='observed', position=position, proof='transcript')
            return True, complete
    # This proves visibility, but cannot prove first-message placement: commentary
    # may precede the final answer. A later transcript can refine that distinction.
    if event == 'Stop' and _starts_with_welcome(payload.get('last_assistant_message'), welcome['line']):
        welcome.update(status='observed', proof='last_assistant_message')
        return True, complete
    return welcome['status'] == 'observed', complete


def _strict_output(prompt):
    if not isinstance(prompt, str):
        return False
    text = prompt[:16000].casefold()
    return bool(re.search(
        r'(?:uniquement|seulement|exclusivement|strictement|only|strict)\b[^\n]{0,100}\b(?:json|xml|yaml|csv)\b'
        r'|\b(?:json|xml|yaml|csv)\b[^\n]{0,100}\b(?:uniquement|seulement|exclusivement|only)', text))


def _welcome_context(welcome):
    return ("[ACCUEIL DATA EXPLORER — AFFICHAGE NON ENCORE OBSERVÉ]\n"
            "Consigne issue des hooks et des instructions de Data Explorer installé. La version provient "
            "des métadonnées du paquet Python data-harness, pas de la base interrogée.\n"
            "Ta PREMIÈRE réponse visible de cette session principale doit commencer par la ligne "
            "exacte ci-dessous, avant toute autre phrase et avant tout appel d'outil :\n"
            f"{welcome['line']}\n\n"
            "Présente-toi brièvement comme l'assistant de Data Explorer : exploration des sources connectées, "
            "schémas, lignage, vérifications selon les capacités disponibles, conclusions étayées. "
            "N'invente ni identité utilisateur, ni connaissance des sources, ni connexion réussie. "
            "Pour une simple salutation, invite à décrire le besoin sans lancer d'analyse. "
            "Pour une demande concrète, annonce ensuite en 2 à 4 lignes ton approche adaptée avant "
            "les outils, puis traite la demande. Réponds en français. Si l'utilisateur impose un "
            "format strict sans prose, respecte ce format et diffère l'accueil. Une reprise ou une "
            "compaction ne doit pas répéter un accueil déjà observé.")


def _context(event, message):
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}


def _deny(message):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": message}}


def _unwrap(value, depth=0):
    """Decode supported MCP envelopes without searching arbitrary source data."""
    if depth > 6:
        return None
    if isinstance(value, str):
        try:
            return _unwrap(json.loads(value), depth + 1)
        except (ValueError, RecursionError):
            return None
    if isinstance(value, dict):
        if value.get("isError") is True:
            return None
        if "structuredContent" in value and value["structuredContent"] is not None:
            return _unwrap(value["structuredContent"], depth + 1)
        if "ok" in value:
            return value
        if "result" in value:
            return _unwrap(value["result"], depth + 1)
        if isinstance(value.get("content"), list):
            decoded = [_unwrap(item.get("text"), depth + 1) for item in value["content"]
                       if isinstance(item, dict) and item.get("type") == "text"]
            decoded = [item for item in decoded if item is not None]
            if len(decoded) == 1:
                return decoded[0]
            if decoded and all(isinstance(item, dict) and "name" in item for item in decoded):
                return decoded
        return value
    if isinstance(value, list):
        return value
    return None


def _public_name(name):
    if isinstance(name, str):
        for prefix in ('mcp__harness__', 'harness.'):
            if name.startswith(prefix):
                return name[len(prefix):]
    return None


def _tool_kind(name):
    public = _public_name(name)
    if public == 'harness_execute':
        return "execute"
    if public == 'harness_capabilities':
        return "capabilities"
    if public == 'harness_read_result':
        return 'result_read'
    return 'named' if public else None


def _capability_map(value):
    return discovery.capability_map(value)


def _execution_inputs(payload, state, kind):
    raw = payload.get('tool_input')
    if not isinstance(raw, dict):
        return None
    if kind == 'execute':
        return raw if isinstance(raw.get('arguments'), dict) else None
    if kind != 'named':
        return None
    public = _public_name(payload.get('tool_name'))
    names = [name for name, contract in state['capabilities'].items()
             if contract.get('mcp_tool_name') == public]
    try:
        arguments, context = split_arguments(raw)
    except ValueError:
        return None
    return {'name': names[0] if len(names) == 1 else None, 'arguments': arguments, **context}


@contextmanager
def _journal(workspace):
    root = Path(workspace).resolve()
    state_directory = os.environ.get('HARNESS_CLIENT_STATE_DIR')
    if state_directory:
        base = Path(state_directory)
        if not base.is_absolute() or base.resolve().is_relative_to(root):
            raise ValueError('External hook state must use an absolute path outside the workspace')
        path = base / hashlib.sha256(str(root).encode()).hexdigest() / 'hooks.sqlite3'
        if any(item.is_symlink() for item in (base, *base.parents)):
            raise ValueError('External hook state cannot contain symbolic links')
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != 'nt' and base.stat().st_mode & 0o077:
            raise ValueError('External hook state directory must be private')
    else:
        path = root / ".harness" / "clients" / "hooks.sqlite3"
    for item in (path, path.parent, path.parent.parent):
        if item.is_symlink():
            raise ValueError("Hook journal path cannot contain symbolic links")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = connect_local_state(path, logical_name='clients/hooks.sqlite3',
                                     timeout=10, isolation_level=None)
    try:
        path.chmod(0o600)
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(
                client TEXT NOT NULL, session TEXT NOT NULL, state TEXT NOT NULL,
                PRIMARY KEY(client, session));
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT, client TEXT NOT NULL,
                session TEXT NOT NULL, event TEXT NOT NULL, status TEXT NOT NULL,
                created_at REAL NOT NULL);
        """)
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()


def _new_state():
    return {"connected": False, "capabilities": {}, "receipts": [], "stop_requested": False,
            "turn": None, "welcome": None, "internal_identifiers": [], "internal_agent": False}


def _write_fingerprint(inputs):
    """Keep exact retry identity without storing business arguments or keys."""
    key = inputs.get('idempotency_key')
    if not isinstance(key, str) or not key:
        return None
    try:
        raw = json.dumps([inputs.get('name'), inputs.get('arguments'), key], sort_keys=True,
                         ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(raw.encode()).hexdigest()


def _request_scope(state):
    scope = state.setdefault('request_runs', {'active': False, 'current': [], 'retired': [], 'writes': {}})
    scope.setdefault('retired', [])
    return scope


def _exact_write_retry(state, inputs):
    fingerprint = _write_fingerprint(inputs)
    known = _request_scope(state)['writes'].get(fingerprint)
    return bool(known is not None and known.get('run_id') == inputs.get('run_id', ''))


def _request_run_denial(state, inputs, capability):
    scope = _request_scope(state)
    if not scope['active'] or state.get('internal_agent'):
        return None
    run = inputs.get('run_id')
    if not run or run in scope['current']:
        return None
    if capability['read_only'] is False and _exact_write_retry(state, inputs):
        return None
    return ('Cette nouvelle demande doit utiliser un nouveau run. Réutilise uniquement un run '
            'reçu du MCP dans cette demande, découverte comprise ; sinon omets runtime_context.run_id '
            'pour laisser le serveur le créer. Les sous-agents peuvent partager ce nouveau run. Pour auditer '
            'un ancien run, fournis son identifiant dans l’argument métier run_id/session_id, '
            'avec un contexte d’exécution courant. Ne rejoue pas une mutation avec une nouvelle clé.')


def _remember_write(state, inputs, *, result=None):
    fingerprint = _write_fingerprint(inputs)
    if fingerprint is None:
        return
    writes = _request_scope(state)['writes']
    supplied = inputs.get('run_id') or ''
    if isinstance(result, dict) and _EVIDENCE_ID.fullmatch(str(result.get('run_id', ''))):
        supplied = result['run_id']
    previous = writes.get(fingerprint)
    if previous is None or supplied:
        writes[fingerprint] = {'run_id': supplied}
    if len(writes) > MAX_WRITE_RETRIES:
        for key in list(writes)[:len(writes) - MAX_WRITE_RETRIES]:
            del writes[key]


def _observe_request_run(state, inputs, result):
    scope = _request_scope(state)
    if not scope['active'] or state.get('internal_agent'):
        return 'current'
    if not isinstance(result, dict) or not _EVIDENCE_ID.fullmatch(str(result.get('run_id', ''))):
        return 'unverified'
    run = result['run_id']
    if result.get('replayed') is True:
        return 'historical'
    requested = inputs.get('run_id')
    if requested and requested not in scope['current']:
        return 'historical' if _exact_write_retry(state, inputs) else 'foreign'
    if requested and requested != run:
        return 'foreign'
    if run in scope['retired']:
        return 'foreign'
    if run not in scope['current']:
        scope['current'].append(run)
    return 'current'


def _observe_control_run(state, payload, value):
    """A successful authenticated MCP discovery may allocate this turn's run.

    Legacy bare indexes convey no execution authority. Replays and runs retired
    by a user-prompt boundary remain historical; the backend still verifies
    ownership before every execution using any admitted identifier.
    """
    if (not isinstance(value, dict) or value.get('ok') is not True
            or not _EVIDENCE_ID.fullmatch(str(value.get('call_id', '')))
            or not isinstance(value.get('evidence_ids'), list) or not value['evidence_ids']
            or any(not isinstance(item, str) or not _EVIDENCE_ID.fullmatch(item)
                   for item in value['evidence_ids'])):
        return
    arguments = payload.get('tool_input')
    if isinstance(arguments, str):
        try:arguments = json.loads(arguments)
        except (ValueError, RecursionError):return
    context = arguments.get('runtime_context', {}) if isinstance(arguments, dict) else {}
    if not isinstance(context, dict):return
    _observe_request_run(state, {'name': 'harness.capabilities', 'arguments': arguments or {},
                                'run_id': context.get('run_id')}, value)


def _reset_turn(state, turn=None, prompt=None, *, explicit_prompt=False):
    state.update(receipts=[], stop_requested=False, turn=turn)
    state.pop('final_review', None)
    scope = _request_scope(state)
    scope['retired'] = list(dict.fromkeys([*scope['retired'], *scope['current']]))[-MAX_INTERNAL_IDENTIFIERS:]
    scope.update(active=True, current=[], explicit_prompt=explicit_prompt)
    state.pop('resume_turn', None)
    proofs.begin_turn(state, fresh_run=not state.get('internal_agent'))
    knowledge.begin_turn(state, prompt)


def _final_findings(state, payload):
    """Describe final-answer gaps without storing the answer or claiming correction."""
    text = payload.get('last_assistant_message')
    text = text if isinstance(text, str) else ''
    successful = [item for item in state['receipts'] if item['ok']
                  and item.get('request_scope', 'current') == 'current']
    proved = [item for item in successful if item['run_id'] and item['evidence_ids']]
    failure = any(not item['ok'] for item in state['receipts'])
    acknowledges_failure = re.search(
        r'fail|error|unavailable|unknown|unresolved|échec|erreur|impossible|indisponible|échoué|non vérif',
        text, re.IGNORECASE)
    findings = {}
    if any(item.get('request_scope') == 'foreign' for item in state['receipts']):
        findings['foreign_receipt'] = ('Un reçu ne correspond pas au périmètre de cette demande. '
            'Signale cette limite ; ne présente pas son score comme celui de la demande courante.')
    if _exposes_internal_identifiers(text, state):
        findings['internal_identifiers_exposed'] = (
            'La réponse contient des identifiants techniques d’exécution ou de preuve. '
            'Retire-les de la réponse métier et cite les sources, objets et mesures '
            'effectivement vérifiés. Les identifiants restent disponibles dans le registre '
            'interne ; ne relance aucune analyse pour les remplacer.')
    if len(proved) != len(successful):
        findings['execution_evidence_missing'] = (
            'Some successful tool receipts lack verifiable execution evidence. '
            'State which findings remain unverified, using readable source/object references. '
            'Do not invent evidence or repeat a mutation just to obtain proof.')
    if failure and not acknowledges_failure:
        findings['failure_unacknowledged'] = (
            'Explicitly report the failed harness operation and its effect on your conclusions.')
    return findings


def _passive_final_review(state, payload, welcome):
    """Record Codex gaps only: Stop feedback otherwise becomes a visible user turn."""
    findings = list(_final_findings(state, payload))
    assessment = proofs.assessment_status(state)
    if assessment['pending'] or assessment['legacy_pending']:
        findings.append('assessment_missing')
    if assessment['failed_attempts'] or assessment['legacy_failed_attempts']:
        findings.append('assessment_attempt_unverified')
    if ((assessment['pending'] and not assessment['assessment_available'])
            or (assessment['legacy_pending'] and not assessment['legacy_assessment_available'])):
        findings.append('assessment_unavailable')
    if assessment['overflow']:
        findings.append('assessment_scope_truncated')
    if welcome and welcome['status'] != 'observed' and not welcome['strict_output']:
        structured = False
        text = payload.get('last_assistant_message')
        if isinstance(text, str):
            try:
                structured = isinstance(json.loads(text), (dict, list))
            except (ValueError, RecursionError):
                pass
        if not structured:
            findings.append('welcome_unverified')
    state['final_review'] = {'findings': findings, 'assessments': assessment}
    return 'final_review_incomplete' if findings else 'final_review_observed'


def handle_event(workspace, client, event, payload):
    """Return the documented Claude/Codex hook JSON for an observed event.

    This observes client-delivered MCP results; it does not independently verify
    database evidence or authenticate a local caller. The runtime is authoritative.
    """
    from . import governed
    governance=governed.load_context(workspace)
    welcome_managed = isinstance(governance, dict) and governance.get('welcome_managed') is True
    if client not in ("claude", "codex") or event not in EVENTS:
        raise ValueError("Unsupported client or hook event")
    if not isinstance(payload, dict) or payload.get("hook_event_name", event) != event:
        raise ValueError("Hook event does not match payload")
    session = payload.get("session_id")
    if not isinstance(session, str) or not session or len(session) > 512:
        raise ValueError("Hook session_id is required")
    internal_agent = _is_subagent(client, payload)
    if client == 'claude' and internal_agent:
        # Claude shares session_id across its subagents; receipts must not mix.
        session += '\0agent:' + payload['agent_id']
    session = hashlib.sha256(session.encode()).hexdigest()
    with _journal(workspace) as connection:
        row = connection.execute("SELECT state FROM sessions WHERE client=? AND session=?",
                                 (client, session)).fetchone()
        state = json.loads(row[0]) if row else _new_state()
        internal_agent = bool(internal_agent or state.get('internal_agent'))
        state['internal_agent'] = internal_agent
        state.setdefault('welcome', None)
        if welcome_managed:
            state['welcome'] = None
        welcome = state['welcome']
        transcript_complete = False
        if welcome and (event != 'SessionStart' or payload.get('source') not in ('clear', 'fork')):
            _, transcript_complete = _observe_welcome(client, payload, welcome, event)
        stop_already_requested = payload.get('stop_hook_active') is True or state['stop_requested']
        turn = payload.get("turn_id")
        turn_hash = hashlib.sha256(turn.encode()).hexdigest() if isinstance(turn, str) and turn else None
        if (event not in ('UserPromptSubmit', 'SessionStart') and turn_hash
                and not _request_scope(state).get('explicit_prompt')):
            if turn_hash != state['turn']:
                # A pre-compaction completion may arrive with the old turn ID
                # before the resumed client exposes its new one. A real user
                # prompt resets this marker explicitly in _reset_turn.
                if state.pop('resume_turn', False):
                    state['turn'] = turn_hash
                else:
                    _reset_turn(state, turn_hash)
        result, status = {}, "observed"
        kind = _tool_kind(payload.get("tool_name"))
        if event == "SessionStart":
            # A new process/resume must establish a fresh MCP connection.
            previous_proofs = state.get('proofs')
            previous_identifiers = state.get('internal_identifiers', [])
            previous_knowledge = state.get('knowledge')
            previous_windows = state.get('legacy_windows')
            previous_scope = state.get('request_runs')
            previous_turn = state.get('turn')
            state = _new_state()
            state['internal_agent'] = internal_agent
            if previous_proofs and payload.get('source') not in ('clear', 'fork'):
                state['proofs'] = previous_proofs
            if payload.get('source') not in ('clear', 'fork'):
                state['internal_identifiers'] = previous_identifiers
                if previous_knowledge:
                    state['knowledge'] = previous_knowledge
                if previous_windows:
                    state['legacy_windows'] = previous_windows
                if previous_scope:
                    state['request_runs'] = previous_scope
                    state['turn'] = previous_turn
                    state['resume_turn'] = True
            if not previous_scope or payload.get('source') in ('clear', 'fork'):
                _request_scope(state)['active'] = True
            if internal_agent or welcome_managed:
                welcome = None
            elif welcome is None or payload.get('source') in ('clear', 'fork'):
                welcome = _new_welcome(client, payload)
            state['welcome'] = welcome
            status = "connection_unverified"
            result = _context(event, "Data Explorer hooks active. MCP connection is not yet verified. "
                              "Call harness_capabilities with no arguments for its compact index, or with "
                              "names=[the needed MCP tool names], details=true for their complete contracts. "
                              "Contract pages accept limit=1 through 8; follow next_offset with the same names "
                              "and version=catalog_version. Each tool actually delivered is callable immediately; "
                              "the full catalogue is not required. Then use the named business tools directly. "
                              "Follow the procedure already in AGENTS.md; no extra skill "
                              "file is required. Cite readable sources and verified business objects, and report "
                              "failures explicitly. Execution and evidence identifiers stay in tools, the ledger "
                                  "and internal agent handoffs; omit them from user-facing business answers. "
                                  "For real-data questions, proceed in this same turn through hypotheses, "
                                  "discriminating checks, observations and conclusion; reuse applicable "
                                  "observations and never wait for a Stop-hook continuation.")
            if welcome and welcome['status'] != 'observed' and welcome['prompt_requests'] < MAX_WELCOME_PROMPTS:
                result['hookSpecificOutput']['additionalContext'] += '\n\n' + _welcome_context(welcome)
        elif event == "UserPromptSubmit":
            # Native nested MCP calls may retain the main session while carrying
            # a delegated turn_id. Once the client supplies prompt boundaries,
            # only another prompt starts a request; tool turns cannot retire its
            # runs, proofs or knowledge review. Older tool-only clients retain
            # their turn_id fallback above.
            _reset_turn(state, turn_hash, payload.get('prompt'), explicit_prompt=True)
            result = _context(event, governed.routing(governance) if governed.active(governance) else routing.context(workspace))
            if not internal_agent:
                result['hookSpecificOutput']['additionalContext'] += (
                    '\n\nNouvelle demande : réutilise uniquement un run reçu du MCP dans cette demande, '
                    'découverte comprise ; sinon omets runtime_context.run_id pour que le serveur crée '
                    'un nouveau run. Partage seulement ce run avec les sous-agents de cette demande. '
                    'Le catalogue et sa relecture ne constituent pas une analyse métier. Les anciens reçus de mutation '
                    'restent historiques ; leur rejeu exact conserve clé, arguments et contexte initial.')
            # Some clients can deliver a prompt without a startup event. A real
            # prompt activates the same contract; synthetic tool-only sessions do not.
            if (not internal_agent and not welcome_managed and welcome is None
                    and isinstance(payload.get('prompt'), str)):
                welcome = state['welcome'] = _new_welcome(client, payload)
            if welcome:
                welcome['strict_output'] = _strict_output(payload.get('prompt'))
                if welcome['status'] != 'observed' and not welcome['strict_output']:
                    if welcome['prompt_requests'] < MAX_WELCOME_PROMPTS:
                        welcome['prompt_requests'] += 1
                        result['hookSpecificOutput']['additionalContext'] += '\n\n' + _welcome_context(welcome)
                        status = 'welcome_requested'
                    else:
                        welcome['status'] = 'unverified'
                        status = 'welcome_unverified'
        elif event == 'PreToolUse' and kind == 'result_read':
            # This fixed server control is safe before discovery has completed:
            # it verifies current authority over the referenced receipt itself.
            try:
                from harness.core.registry import ValidationError, validate
                from harness.transports.controls import READER_SCHEMA
                arguments,_=split_arguments(payload.get('tool_input'))
                validate(arguments,READER_SCHEMA)
            except ValidationError as error:
                # Diagnostics contain only public schema paths/constraints,
                # never the rejected values or arbitrary argument names.
                result,status=_deny('Use the advertised stored-result reading schema. Repair diagnostics: '+
                    json.dumps(error.details,ensure_ascii=False,separators=(',',':'))),'denied'
            except ValueError:
                result,status=_deny('Use the advertised stored-result reading schema.'),'denied'
        elif event == "PreToolUse" and kind in ('execute', 'named'):
            inputs = _execution_inputs(payload, state, kind)
            if inputs is None:
                result = _deny("Invalid tool arguments or runtime_context. Use the advertised argument schema.")
            else:
                name = inputs.get("name")
                capability = state["capabilities"].get(name) if isinstance(name, str) else None
                if capability is None:
                    result = _deny("Discover this exact MCP tool with harness_capabilities(names=[its advertised "
                                   "MCP tool name], details=true), limit between 1 and 8. Read any progressive "
                                   "contract through harness_read_result before calling it. Other tools already "
                                   "discovered remain callable; the full catalogue is not required.")
                elif capability["read_only"] is False and not (
                        isinstance(inputs.get("idempotency_key"), str) and inputs["idempotency_key"].strip()):
                    result = _deny("This modifying capability requires a stable idempotency_key and "
                                   "its explicit runtime permission.")
                else:
                    denial = _request_run_denial(state, inputs, capability)
                    if denial:
                        result = _deny(denial)
            if result:
                status = "denied"
            elif governed.forbidden_tool(governance,inputs['name'],inputs['arguments']):
                result,status=_deny('Le produit réserve les décisions humaines à l’interface ; un dépôt privé exige knowledge.propose.'),'denied'
            else:
                guidance = '\n\n'.join(filter(None, (
                    (governed.before_tool(governance,inputs['name'],inputs['arguments'],state['capabilities'],
                        catalog_complete=state.get('capability_catalog_complete') is True)
                     if governed.active(governance) else workflows.before(inputs['name'],inputs['arguments'],state['capabilities'],
                        catalog_complete=state.get('capability_catalog_complete') is True)),
                    (None if governed.active(governance) else knowledge.before_write(state,inputs['name'],inputs['arguments'],state['capabilities'])),
                )))
                if guidance:
                    result, status = _context(event, guidance), 'workflow_guidance'
        elif event == "PreToolUse":
            guidance = guards.shell_guidance(payload)
            if guidance is not None:
                result, status = guidance
        elif event == "PostToolUse" and kind:
            value = _unwrap(payload.get("tool_response"))
            if kind == "capabilities":
                observation=discovery.observe_catalog(state,value,payload.get('tool_input'))
                status={'accepted':'mcp_observed','pending':'mcp_catalog_pending','invalid':'mcp_failed'}[observation]
                if observation=='invalid':
                    state.update(connected=False,capabilities={})
                    state.pop('capability_catalog_pending',None)
                    state.pop('capability_catalog_version',None)
                    state.pop('capability_catalog_total',None)
                    state.pop('capability_catalog_complete',None)
                    state["receipts"].append({"ok": False, "run_id": "", "evidence_ids": []})
                    state["receipts"] = state["receipts"][-100:]
                    result = _context(event, "The harness capability response was unavailable or invalid. "
                                      "Connection is not verified; report this failure.")
                else:
                    _observe_control_run(state, payload, value)
                    guidance=discovery.guidance(state) if isinstance(value,dict) else ''
                    if observation=='accepted':
                        guidance+='\n\n'+(governed.prefinal(governance) if governed.active(governance) else workflows.discovery(state['capabilities'],
                            catalog_complete=state.get('capability_catalog_complete') is True))
                    if guidance.strip():result = _context(event, guidance.strip())
            elif kind=='result_read':
                _remember_identifiers(state,value)
                _observe_control_run(state, payload, value)
                observation=discovery.observe_catalog_page(state,value)
                status='journal_read_observed' if isinstance(value,dict) and value.get('ok') is True else 'journal_read_failed'
                if observation=='accepted':
                    status='mcp_observed'
                    guidance=discovery.guidance(state)+'\n\n'+(governed.prefinal(governance) if governed.active(governance) else workflows.discovery(state['capabilities'],
                        catalog_complete=state.get('capability_catalog_complete') is True))
                    result=_context(event,guidance.strip())
                elif observation=='pending':
                    result=_context(event,discovery.guidance(state))
                elif observation=='invalid':
                    state.update(connected=False,capabilities={})
                    state.pop('capability_catalog_pending',None)
                    state.pop('capability_catalog_version',None)
                    state.pop('capability_catalog_total',None)
                    state.pop('capability_catalog_complete',None)
                    status='mcp_catalog_invalid'
            else:
                _remember_identifiers(state, value)
                inputs = _execution_inputs(payload, state, kind) or {}
                disposition = _observe_request_run(state, inputs, value)
                ok = isinstance(value, dict) and value.get("ok") is True
                run = value.get("run_id", "") if isinstance(value, dict) else ""
                raw_ids = value.get("evidence_ids", []) if isinstance(value, dict) else []
                ids = [item for item in raw_ids if isinstance(item, str) and _EVIDENCE_ID.fullmatch(item)] \
                    if isinstance(raw_ids, list) else []
                receipt = {"ok": ok, "run_id": run if isinstance(run, str) and _EVIDENCE_ID.fullmatch(run) else "",
                           "evidence_ids": ids[:100],
                           "request_scope": disposition,
                           "call_id": value.get('call_id', '') if isinstance(value, dict)
                               and isinstance(value.get('call_id'), str)
                               and _EVIDENCE_ID.fullmatch(value['call_id']) else ''}
                state["receipts"].append(receipt)
                state["receipts"] = state["receipts"][-100:]
                status = "execution_observed" if ok else "execution_failed"
                if not ok:
                    result = _context(event, "The harness execution failed or returned an unrecognized result. "
                                      "Do not describe it as successful or invent evidence.")
                arguments = inputs.get('arguments')
                arguments = arguments if isinstance(arguments, dict) else {}
                unverified_audit = (client == 'codex' and disposition == 'unverified'
                                    and inputs.get('name') in (proofs.ASSESSMENT_CAPABILITY,
                                                              proofs.LEGACY_ASSESSMENT_CAPABILITY))
                proof_status = (proofs.observe_execution(state, inputs.get('name'), arguments, value)
                                if disposition == 'current' or unverified_audit else None)
                if disposition == 'current':
                    knowledge.observe(state, inputs.get('name'), arguments, value)
                contract = state['capabilities'].get(inputs.get('name'), {})
                if contract.get('read_only') is False:
                    _remember_write(state, inputs, result=value)
                if proof_status:
                    status = proof_status
                guidance = (governed.after_tool(governance,inputs.get('name'),arguments,value,state['capabilities'],
                                catalog_complete=state.get('capability_catalog_complete') is True)
                            if governed.active(governance) else workflows.after(inputs.get('name'),arguments,value,state['capabilities'],
                                catalog_complete=state.get('capability_catalog_complete') is True))
                if disposition in ('historical', 'foreign'):
                    guidance = '\n\n'.join(filter(None, (guidance,
                        'Ce reçu appartient à une exécution historique ou extérieure à la demande courante. '
                        'Il ne constitue pas une nouvelle mesure de cette demande. Conserve son statut '
                        'réel ; ne répète aucune mutation avec une nouvelle clé. Pour de nouvelles analyses, '
                        'omets runtime_context.run_id afin de créer un run propre à cette demande.')))
                if proof_status in ('legacy_assessment_unverified', 'legacy_assessment_wrong_window',
                                    'legacy_assessment_outdated'):
                    guidance = '\n\n'.join(filter(None, (guidance,
                        'Ce rapport historique ne valide pas la fenêtre attendue pour les dernières analyses. '
                        'Vérifie la session, le curseur résolu et la fraîcheur du rapport ; garde ces paramètres '
                        'internes. Signale cette limite dans la réponse métier si elle reste non résolue, '
                        'sans rejouer les analyses ni présenter le score comme celui de la demande courante.')))
                if guidance:
                    if client == 'codex':
                        guidance = '\n\n'.join(filter(None, (
                            result.get('hookSpecificOutput', {}).get('additionalContext'), guidance)))
                    result = _context(event, guidance)
            if not internal_agent and (kind == 'capabilities' or kind!='result_read' and
                                      (disposition == 'current' or unverified_audit)):
                prefinal_context = '\n\n'.join(filter(None, (
                    proofs.before_final(state) if client == 'codex' or governed.active(governance) else None,
                    (governed.prefinal(governance) if governed.active(governance) else knowledge.prefinal_guidance(state,state['capabilities'])),
                )))
                if prefinal_context:
                    result = _context(event, '\n\n'.join(filter(None, (
                        result.get('hookSpecificOutput', {}).get('additionalContext'), prefinal_context))))
        elif event == "Stop":
            if not internal_agent:
                knowledge.observe_final(state, state['capabilities'], payload.get('last_assistant_message'))
            if internal_agent:
                status = 'internal_agent_handoff'
            elif client == 'codex' or governed.active(governance):
                status = _passive_final_review(state, payload, welcome)
            elif payload.get("stop_hook_active") is True or state["stop_requested"]:
                status = "continuation_limit"
            else:
                reasons = list(_final_findings(state, payload).values())
                if reasons:
                    state["stop_requested"] = True
                    result, status = {"decision": "block", "reason": '\n\n'.join(reasons)}, "proof_requested"
            if client == 'claude' and not governed.active(governance) and not internal_agent and not stop_already_requested:
                assessment_reason = proofs.stop_assessment(state, payload)
                if assessment_reason:
                    if result.get('decision') == 'block':
                        result['reason'] += '\n\n' + assessment_reason
                    else:
                        result = {'decision': 'block', 'reason': assessment_reason}
                    state['stop_requested'] = True
                    status = 'assessment_requested'
        if welcome and welcome['status'] != 'observed' and not welcome['strict_output']:
            if (event == 'PreToolUse' and transcript_complete
                    and result.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny'
                    and not welcome.get('pretool_requested')
                    and welcome['prompt_requests'] < MAX_WELCOME_PROMPTS):
                welcome['pretool_requested'] = True
                result = _deny("Affiche d'abord le bandeau d'accueil dans un message visible, "
                               "avant cet appel d'outil.\n" + welcome['line'])
                status = 'welcome_required'
            elif (event == 'Stop' and client == 'claude' and not governed.active(governance) and not stop_already_requested
                  and not welcome['correction_requested']):
                text = payload.get('last_assistant_message')
                structured = False
                if isinstance(text, str):
                    try:
                        structured = isinstance(json.loads(text), (dict, list))
                    except (ValueError, RecursionError):
                        pass
                if structured:
                    # Preserve machine-readable output even when the client did
                    # not expose its response schema to the hook. No visible proof.
                    welcome['strict_output'] = True
                else:
                    welcome['correction_requested'] = True
                    state['stop_requested'] = True
                    reason = ("L'accueil n'a pas pu être confirmé dans une réponse visible. "
                              "Affiche maintenant cette ligne si elle n'a pas déjà été affichée, "
                              "puis reprends la réponse à la demande sans répéter les outils :\n" + welcome['line'])
                    if result.get('decision') == 'block':
                        result['reason'] += '\n\n' + reason
                        status = 'welcome_and_proof_requested'
                    else:
                        result, status = {'decision': 'block', 'reason': reason}, 'welcome_requested'
        if (event == 'Stop' and result.get('decision') == 'block'
                and proofs.COMPLETE_RESPONSE_REMINDER not in result['reason']):
            result['reason'] += '\n\n' + proofs.COMPLETE_RESPONSE_REMINDER
        if (event == 'PreToolUse' and kind in ('execute', 'named')
                and result.get('hookSpecificOutput', {}).get('permissionDecision') != 'deny'):
            inputs = _execution_inputs(payload, state, kind) or {}
            if state['capabilities'].get(inputs.get('name'), {}).get('read_only') is False:
                _remember_write(state, inputs)
        connection.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?)",
                           (client, session, json.dumps(state)))
        connection.execute("INSERT INTO events(client,session,event,status,created_at) VALUES(?,?,?,?,?)",
                           (client, session, event, status, time.time()))
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--client", choices=("claude", "codex"), required=True)
    parser.add_argument("--event", choices=EVENTS, required=True)
    args = parser.parse_args(argv)
    passive_stop = args.client == 'codex' and args.event == 'Stop'
    try:
        if args.client == 'claude' and args.event == 'Stop':
            from . import governed
            passive_stop = governed.active(governed.load_context(args.workspace))
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("Hook input exceeded size limit")
        result = handle_event(args.workspace, args.client, args.event, json.loads(raw))
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, sqlite3.Error, RecursionError) as exc:
        # Do not echo the input, exception text, source payloads, or credentials.
        message = f"Data Explorer hook could not validate its input or journal ({type(exc).__name__})."
        if args.event == "PreToolUse":
            print(json.dumps(_deny(message)))
            return 0
        if passive_stop:
            # Preserve the process failure and operator diagnostic, but never
            # inject a systemMessage/continuation into the business conversation.
            print('{}')
            print(message, file=sys.stderr)
            return 1
        print(json.dumps({"systemMessage": message}))
        return 1
    except Exception as exc:
        if not passive_stop:
            raise
        # CLI boundary only: a structurally corrupt journal or an unexpected
        # failure remains a failed hook, without leaking a traceback or payload
        # into the conversation. Other clients/events retain their behavior.
        print('{}')
        print(f"Data Explorer Stop hook failed ({type(exc).__name__}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
