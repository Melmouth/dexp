"""User-request isolation across parent/reviewer runs and exact mutation retries."""
import json
import sqlite3
from copy import deepcopy

import pytest

from harness.clients.hooks import _welcome_line, handle_event
from harness.core import Capability, Failure, Registry, Result, Runtime
from harness.transports.tool_names import public_capabilities, split_arguments, tool_name


def event(root, client, event_name, **fields):
    return handle_event(root, client, event_name, {'session_id': 'main-session', **fields})


def state(root, client='codex'):
    with sqlite3.connect(root / '.harness/clients/hooks.sqlite3') as db:
        return json.loads(db.execute('SELECT state FROM sessions WHERE client=?', (client,)).fetchone()[0])


def discover(root, client, runtime):
    event(root, client, 'PostToolUse', tool_name='mcp__harness__harness_capabilities',
          tool_response=public_capabilities(runtime.registry.describe()))


def prompt(root, client, turn='one'):
    return event(root, client, 'UserPromptSubmit', turn_id=turn,
                 prompt='Question métier. Réponds uniquement JSON, sans capitalisation.')


def pre(root, client, name, arguments, **fields):
    return event(root, client, 'PreToolUse', tool_name='mcp__harness__' + tool_name(name),
                 tool_input=arguments, **fields)


def denied(value):
    return value.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'


def call(root, client, runtime, name, arguments, **fields):
    guidance = pre(root, client, name, arguments, **fields)
    assert not denied(guidance), guidance
    business, context = split_arguments(arguments)
    result = runtime.call(name, business, **context)
    event(root, client, 'PostToolUse', tool_name='mcp__harness__' + tool_name(name),
          tool_input=arguments, tool_response=result.to_dict(), **fields)
    return result


def runtime_fixture(tmp_path):
    from harness.plugins.evidence import register as register_evidence
    registry = Registry()
    registry.register(Capability('data.query', 'Offline read', lambda a, c:
        Result(ok=False, error=Failure('fixture_failure', 'Offline failure')) if a.get('fail') else {'rows': [[1]]}))
    register_evidence(registry)
    registry.register(Capability('note.save', 'Write note', lambda a, c: {'stored': True},
                                 read_only=False, permission='write'))
    return Runtime(registry, tmp_path / 'runtime.sqlite', grants=('read', 'write'))


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_new_request_refuses_prior_or_unknown_execution_run_but_allows_audit_target(tmp_path, client):
    runtime = runtime_fixture(tmp_path)
    discover(tmp_path, client, runtime)
    prompt(tmp_path, client)
    assert denied(pre(tmp_path, client, 'data.query', {'runtime_context': {'run_id': 'a' * 32}}))
    first = call(tmp_path, client, runtime, 'data.query', {})
    assert not denied(pre(tmp_path, client, 'data.query', {'runtime_context': {'run_id': first.run_id}}))
    prompt(tmp_path, client, 'two')
    assert state(tmp_path, client)['receipts'] == []
    assert not state(tmp_path, client).get('proofs')
    assert first.run_id in state(tmp_path, client)['internal_identifiers']
    assert denied(pre(tmp_path, client, 'data.query', {'runtime_context': {'run_id': first.run_id}}))
    audit = call(tmp_path, client, runtime, 'evidence.assess', {'run_id': first.run_id})
    assert audit.ok and audit.run_id != first.run_id
    assert audit.data['run_id'] == first.run_id
    assert audit.data['audit_run_id'] == audit.run_id
    assert not denied(pre(tmp_path, client, 'data.query', {'runtime_context': {'run_id': audit.run_id}}))


@pytest.mark.parametrize('client', ['codex', 'claude'])
def test_exact_mutation_retry_remains_historical_and_fingerprint_contains_no_business_payload(tmp_path, client):
    runtime = runtime_fixture(tmp_path)
    discover(tmp_path, client, runtime)
    prompt(tmp_path, client)
    original = {'text': 'PRIVATE_BUSINESS_TEXT', 'runtime_context': {'idempotency_key': 'PRIVATE_STABLE_KEY'}}
    first = call(tmp_path, client, runtime, 'note.save', original)
    prompt(tmp_path, client, 'two')
    retry = {**original, 'runtime_context': {**original['runtime_context'], 'run_id': first.run_id}}
    replay = call(tmp_path, client, runtime, 'note.save', retry)
    assert replay.replayed and replay.run_id == first.run_id
    saved = state(tmp_path, client)
    assert saved['request_runs']['current'] == []
    assert not saved.get('proofs')
    assert saved['receipts'][-1]['request_scope'] == 'historical'
    assert 'PRIVATE_BUSINESS_TEXT' not in json.dumps(saved)
    assert 'PRIVATE_STABLE_KEY' not in json.dumps(saved)
    assert denied(pre(tmp_path, client, 'note.save', {**retry, 'text': 'changed'}))
    assert denied(pre(tmp_path, client, 'note.save', {**retry, 'runtime_context': {'run_id': first.run_id, 'idempotency_key': 'changed'}}))
    assert denied(pre(tmp_path, client, 'data.query', {'runtime_context': {'run_id': first.run_id}}))
    next_read = call(tmp_path, client, runtime, 'data.query', {})
    assert next_read.run_id != first.run_id


def test_uncertain_already_sent_mutation_can_retry_exact_original_context(tmp_path):
    runtime = runtime_fixture(tmp_path)
    discover(tmp_path, 'codex', runtime)
    prompt(tmp_path, 'codex')
    first = call(tmp_path, 'codex', runtime, 'data.query', {})
    attempted = {'text': 'UNRETURNED_PAYLOAD', 'runtime_context': {'run_id': first.run_id, 'idempotency_key': 'uncertain'}}
    assert not denied(pre(tmp_path, 'codex', 'note.save', attempted))
    # Deliberately no PostToolUse: cancellation/transport failure left the outcome unknown.
    prompt(tmp_path, 'codex', 'two')
    assert not denied(pre(tmp_path, 'codex', 'note.save', attempted))
    assert denied(pre(tmp_path, 'codex', 'note.save', {**attempted, 'text': 'different'}))
    assert 'UNRETURNED_PAYLOAD' not in json.dumps(state(tmp_path))


@pytest.mark.parametrize('source', ['resume', 'compact'])
def test_stop_continuation_and_compaction_keep_current_run(tmp_path, source):
    runtime = runtime_fixture(tmp_path)
    discover(tmp_path, 'codex', runtime)
    prompt(tmp_path, 'codex')
    first = call(tmp_path, 'codex', runtime, 'data.query', {})
    event(tmp_path, 'codex', 'Stop', stop_hook_active=True, last_assistant_message='{}')
    assert not denied(pre(tmp_path, 'codex', 'data.query', {'runtime_context': {'run_id': first.run_id}}))
    event(tmp_path, 'codex', 'SessionStart', source=source)
    event(tmp_path, 'codex', 'PostToolUse', turn_id='one',
          tool_name='mcp__harness__harness_capabilities',
          tool_response=public_capabilities(runtime.registry.describe()))
    assert not denied(pre(tmp_path, 'codex', 'data.query', {'runtime_context': {'run_id': first.run_id}}, turn_id='resumed-client-turn'))
    assert state(tmp_path)['request_runs']['current'] == [first.run_id]
    prompt(tmp_path, 'codex', 'new-question')
    assert denied(pre(tmp_path, 'codex', 'data.query', {'runtime_context': {'run_id': first.run_id}}))


def test_subagent_can_join_parent_run_while_main_agent_cannot_inherit_one(tmp_path):
    runtime = runtime_fixture(tmp_path)
    run = runtime.create_run('parent question')
    fields = {'session_id': 'shared-session', 'agent_id': 'reviewer'}
    handle_event(tmp_path, 'claude', 'UserPromptSubmit', {**fields, 'prompt': 'Review this question.'})
    handle_event(tmp_path, 'claude', 'PostToolUse', {**fields, 'tool_name': 'mcp__harness__harness_capabilities',
        'tool_response': public_capabilities(runtime.registry.describe())})
    allowed = handle_event(tmp_path, 'claude', 'PreToolUse', {**fields, 'tool_name': 'mcp__harness__data_query',
        'tool_input': {'runtime_context': {'run_id': run}}})
    assert not denied(allowed)


def _sqlite_runtime(tmp_path):
    """Actual local queries and durable mutations, without a source service."""
    from harness.app import create_app
    from harness.config import Config
    database = tmp_path / 'suppliers.sqlite'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER)')
        db.executemany('INSERT INTO suppliers VALUES(?)', [(1,), (2,)])
        db.execute('CREATE TABLE approved_notes(content TEXT)')
    runtime = create_app(Config(tmp_path, tmp_path / 'backend', sources={
        'fixture': {'driver': 'sqlite', 'location': str(database)}}, grants=('read', 'write')))

    def save_note(arguments, context):
        with sqlite3.connect(database) as db:
            db.execute('INSERT INTO approved_notes VALUES(?)', (arguments['content'],))
        return {'stored': True}

    runtime.registry.register(Capability('legacy.doc_add', 'Save approved fixture note', save_note,
                                         read_only=False, permission='write'))
    return runtime, {'source': 'fixture', 'sql': 'SELECT COUNT(*) AS total FROM suppliers'}


def test_codex_shared_session_child_tool_turn_keeps_current_request_run(tmp_path, monkeypatch):
    """Native nested MCP hooks can share the main session but carry a child turn."""
    home = tmp_path / 'codex'
    transcript = home / 'sessions/main.jsonl'
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({'type': 'session_meta', 'payload': {
        'id': 'main-session', 'source': 'cli'}}) + '\n')
    monkeypatch.setenv('CODEX_HOME', str(home))
    fields = {'transcript_path': str(transcript)}
    runtime, arguments = _sqlite_runtime(tmp_path)
    try:
        event(tmp_path, 'codex', 'SessionStart', source='startup', **fields)
        event(tmp_path, 'codex', 'UserPromptSubmit', turn_id='main-question',
              prompt='Compte les fournisseurs, sans annotation.', **fields)
        with transcript.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {
                'type': 'message', 'role': 'assistant', 'phase': 'commentary',
                'content': [{'type': 'output_text', 'text': _welcome_line()}]}}) + '\n')
        discover(tmp_path, 'codex', runtime)
        parent = call(tmp_path, 'codex', runtime, 'data.query', arguments,
                      turn_id='main-question', **fields)
        assert parent.ok and parent.data['columns'] == ['total'] and parent.data['rows'] == [[2]]
        inherited = {**arguments, 'runtime_context': {'run_id': parent.run_id}}
        child = call(tmp_path, 'codex', runtime, 'data.query', inherited,
                     turn_id='reviewer-turn', **fields)
        assert child.ok and child.run_id == parent.run_id
        assert state(tmp_path)['request_runs']['current'] == [parent.run_id]
        assert state(tmp_path)['request_runs']['retired'] == []
        assert len(state(tmp_path)['knowledge']['analyses']) == 2
        assert not denied(pre(tmp_path, 'codex', 'data.query', inherited,
                              turn_id='main-question', **fields))
        audit = call(tmp_path, 'codex', runtime, 'evidence.assess',
                     {'run_id': parent.run_id, 'runtime_context': {'run_id': parent.run_id}},
                     turn_id='main-question', **fields)
        assert audit.ok and not state(tmp_path)['proofs']['runs'][parent.run_id]['pending']
        assert event(tmp_path, 'codex', 'Stop', turn_id='main-question',
                     last_assistant_message='{"total":2}', **fields) == {}
        prompt(tmp_path, 'codex', 'next-question')
        assert denied(pre(tmp_path, 'codex', 'data.query', inherited,
                          turn_id='late-reviewer-turn', **fields))
    finally:
        runtime.store.close()


@pytest.mark.parametrize('late_name', ['data.query', 'legacy.doc_add'])
def test_late_child_receipt_cannot_retire_new_run_or_enter_its_knowledge(tmp_path, late_name):
    runtime, arguments = _sqlite_runtime(tmp_path)
    try:
        discover(tmp_path, 'codex', runtime)
        prompt(tmp_path, 'codex', 'old-question')
        old = call(tmp_path, 'codex', runtime, 'data.query', arguments, turn_id='old-question')
        late_arguments = (arguments if late_name == 'data.query' else
                          {'content': 'Approved only for the old question', 'schema_name': 'main',
                           'table_name': 'suppliers', 'category': 'rule'})
        context = {'run_id': old.run_id}
        if late_name == 'legacy.doc_add':
            context['idempotency_key'] = 'old-approved-note'
        late_arguments = {**late_arguments, 'runtime_context': context}
        assert not denied(pre(tmp_path, 'codex', late_name, late_arguments, turn_id='old-question'))
        business, execution = split_arguments(late_arguments)
        if late_name == 'legacy.doc_add':
            # The parent explicitly approved this action for the old request;
            # the later child event must not transfer its receipt to the new one.
            from harness.core import ActionContext
            actor = ActionContext('fixture-parent', 'old-question')
            runtime.authorize_action(late_name, business, idempotency_key=execution['idempotency_key'],
                                     action_context=actor, approved_by='fixture-operator')
            execution = {**execution, 'action_context': actor}
        late = runtime.call(late_name, business, **execution)
        assert late.ok
        # Its response arrives after the parent has started a genuinely new request.
        prompt(tmp_path, 'codex', 'new-question')
        current = call(tmp_path, 'codex', runtime, 'data.query', arguments, turn_id='new-question')
        before = state(tmp_path)
        event(tmp_path, 'codex', 'PostToolUse', turn_id='old-reviewer-turn',
              tool_name='mcp__harness__' + tool_name(late_name), tool_input=late_arguments,
              tool_response=late.to_dict())
        after = state(tmp_path)
        assert after['request_runs']['current'] == [current.run_id]
        assert after['proofs'] == before['proofs']
        assert after['knowledge'] == before['knowledge']
        assert after['receipts'][-1]['request_scope'] == (
            'historical' if late_name == 'legacy.doc_add' else 'foreign')
        assert denied(pre(tmp_path, 'codex', 'data.query',
                          {**arguments, 'runtime_context': {'run_id': old.run_id}},
                          turn_id='old-reviewer-turn'))
        assert not denied(pre(tmp_path, 'codex', 'data.query',
                              {**arguments, 'runtime_context': {'run_id': current.run_id}},
                              turn_id='new-question'))
    finally:
        runtime.store.close()


def test_identified_codex_child_stop_preserves_parent_proofs_and_passive_review(tmp_path, monkeypatch):
    home = tmp_path / 'codex'
    transcript = home / 'sessions/reviewer.jsonl'
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({'type': 'session_meta', 'payload': {
        'id': 'reviewer-session', 'source': {'subagent': {'thread_spawn': {
            'parent_thread_id': 'main-session', 'agent_role': 'harness_reviewer'}}}}}) + '\n')
    monkeypatch.setenv('CODEX_HOME', str(home))
    runtime, arguments = _sqlite_runtime(tmp_path)
    try:
        discover(tmp_path, 'codex', runtime)
        prompt(tmp_path, 'codex', 'main-question')
        parent = call(tmp_path, 'codex', runtime, 'data.query', arguments, turn_id='main-question')
        saved = deepcopy(state(tmp_path))
        fields = {'session_id': 'reviewer-session', 'transcript_path': str(transcript),
                  'turn_id': 'reviewer-turn'}
        event(tmp_path, 'codex', 'UserPromptSubmit', prompt='Review the current question.', **fields)
        event(tmp_path, 'codex', 'PostToolUse', tool_name='mcp__harness__harness_capabilities',
              tool_response=public_capabilities(runtime.registry.describe()), **fields)
        child = call(tmp_path, 'codex', runtime, 'data.query',
                     {**arguments, 'runtime_context': {'run_id': parent.run_id}}, **fields)
        assert child.ok
        assert event(tmp_path, 'codex', 'Stop',
                     last_assistant_message=f'run_id={parent.run_id}; evidence_ids={child.evidence_ids}',
                     **fields) == {}
        assert state(tmp_path) == saved
        unrelated = {'session_id': 'unrelated-main-session', 'turn_id': 'other-question'}
        event(tmp_path, 'codex', 'UserPromptSubmit', prompt='A separate question.', **unrelated)
        event(tmp_path, 'codex', 'PostToolUse', tool_name='mcp__harness__harness_capabilities',
              tool_response=public_capabilities(runtime.registry.describe()), **unrelated)
        assert denied(pre(tmp_path, 'codex', 'data.query',
                          {**arguments, 'runtime_context': {'run_id': parent.run_id}}, **unrelated))
        assert state(tmp_path) == saved
        # The internal handoff does not consume or validate the parent's pending audit.
        response = event(tmp_path, 'codex', 'Stop', turn_id='main-question',
                         last_assistant_message='Deux fournisseurs.')
        assert response == {}
        assert state(tmp_path)['final_review']['assessments']['pending'] == [parent.run_id]
        assert state(tmp_path)['proofs'] == saved['proofs']
        assert state(tmp_path)['stop_requested'] is False
    finally:
        runtime.store.close()


def test_prior_failure_and_passive_final_review_do_not_pollute_new_request(tmp_path):
    runtime = runtime_fixture(tmp_path)
    discover(tmp_path, 'codex', runtime)
    prompt(tmp_path, 'codex')
    failure = call(tmp_path, 'codex', runtime, 'data.query', {'fail': True})
    assert not failure.ok and state(tmp_path)['proofs']['runs'][failure.run_id]['pending']
    event(tmp_path, 'codex', 'Stop', last_assistant_message='{}')
    assert state(tmp_path)['stop_requested'] is False
    assert 'assessment_missing' in state(tmp_path)['final_review']['findings']
    prompt(tmp_path, 'codex', 'next-question')
    saved = state(tmp_path)
    assert saved['receipts'] == [] and saved['stop_requested'] is False
    assert 'final_review' not in saved
    assert not saved.get('proofs')
    assert failure.run_id in saved['internal_identifiers']
    assert event(tmp_path, 'codex', 'Stop', last_assistant_message='{}') == {}


def test_late_reviewer_sql_cannot_enter_next_question_score_real_runtime_and_ledger(tmp_path, monkeypatch):
    from harness.telemetry import evidence_ledger as ledger
    from harness.telemetry import demonstrability_score as scorer
    ledger_path = tmp_path / 'historical.sqlite'
    monkeypatch.setattr(ledger, '_get_db_path', lambda: str(ledger_path))
    business = tmp_path / 'business.sqlite'
    with sqlite3.connect(business) as db:
        db.execute('CREATE TABLE suppliers(id INTEGER)')
        db.execute('INSERT INTO suppliers VALUES(1)')
    registry = Registry()
    def metadata(args, context):
        with sqlite3.connect(business) as db:
            assert db.execute('PRAGMA table_info(suppliers)').fetchall()
        observed = {'_observed_scope': {'tables': [{'db': 'fixture', 'schema': 'main', 'table': 'suppliers'}]}}
        ledger.record_tool_call('describe_schema', observed, 'ok', call_id=context.call_id,
                                session_id=context.run_id, db_path=str(ledger_path), strict=True)
        return {'columns': ['id']}
    def measurement(args, context):
        table = 'suppliers' if args['table'] == 'suppliers' else 'absent_table'
        try:
            with sqlite3.connect(business) as db:
                rows = db.execute('SELECT COUNT(*) FROM ' + table).fetchall()
            result = Result(data={'rows': rows})
            ledger.record_evidence(context.call_id, 'sql', 'main.' + table, db='fixture',
                sql='SELECT COUNT(*) FROM ' + table, row_count=1, population=1)
        except sqlite3.OperationalError:
            result = Result(ok=False, error=Failure('source_query_failed', 'Missing table'))
        ledger.record_tool_call('check_nulls', {**args, 'db': 'fixture', 'schema': 'main'},
            'ok' if result.ok else 'error', call_id=context.call_id, session_id=context.run_id,
            db_path=str(ledger_path), strict=True)
        return result
    def assess(args, context):
        report = scorer.collect_from_ledger(args['session_id'])
        return {'format': 'legacy_text', 'tool': 'demonstrability_score', 'text': scorer.format_report(report),
            'assessment_window': {'session_id': args['session_id'], 'since_call_id': '',
                'since_call_id_resolved': report.since_call_id_resolved,
                'last_call_id': report.last_call_id, 'calls_in_window': report.calls_in_window}}
    registry.register(Capability('legacy.describe_schema', 'Read SQLite metadata', metadata))
    registry.register(Capability('legacy.check_nulls', 'Read SQLite rows', measurement))
    registry.register(Capability('legacy.demonstrability_score', 'Assess actual historical ledger', assess))
    runtime = Runtime(registry, tmp_path / 'runtime.sqlite')
    discover(tmp_path, 'codex', runtime)
    prompt(tmp_path, 'codex', 'metadata-question')
    first = call(tmp_path, 'codex', runtime, 'legacy.describe_schema', {})
    # A real child execution enters the shared backend ledger but not the parent's local hook state.
    child = runtime.call('legacy.check_nulls', {'table': 'suppliers'}, run_id=first.run_id)
    assert child.ok and child.run_id == first.run_id
    assert state(tmp_path)['legacy_windows']['latest'][first.run_id] == first.call_id
    prompt(tmp_path, 'codex', 'second-question')
    inherited = {'table': 'missing', 'runtime_context': {'run_id': first.run_id}}
    assert denied(pre(tmp_path, 'codex', 'legacy.check_nulls', inherited))
    failed = call(tmp_path, 'codex', runtime, 'legacy.check_nulls', {'table': 'missing'})
    assert not failed.ok and failed.run_id != child.run_id
    rows = ledger.calls_for_session(failed.run_id)
    assert [row['call_id'] for row in rows] == [failed.call_id]
    report = scorer.collect_from_ledger(failed.run_id)
    assert report.calls_in_window == 1 and report.last_call_id == failed.call_id
    assert report.global_score is None and report.measured_score == 0
    audited = call(tmp_path, 'codex', runtime, 'legacy.demonstrability_score',
        {'session_id': failed.run_id, 'runtime_context': {'run_id': failed.run_id}})
    assert audited.ok
    assert not state(tmp_path)['proofs']['runs'][failed.run_id]['legacy_pending']
    assert first.run_id not in state(tmp_path)['proofs']['runs']
