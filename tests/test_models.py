from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest

from harness.core import Capability, Registry, Runtime, Store
from harness.models import Agent, ChatCompletionsModel, ModelResponse, ModelTransportError, ScriptedModel, ToolCall


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        self.store = Store()
        self.addCleanup(self.store.close)
        self.runtime = Runtime(self.registry, self.store, grants=('read', 'write'))

    def test_scripted_agent_runs_tools_and_records_evidence(self):
        self.registry.register(Capability('inspect', 'inspect', lambda args, context: {'rows': 12}))
        model = ScriptedModel([ModelResponse(tool_calls=[ToolCall('one', 'inspect', {})]), ModelResponse('12 rows')])
        outcome = Agent(self.runtime, model).run('Count rows')
        self.assertEqual(outcome.answer, '12 rows')
        self.assertEqual(self.store.get_run(outcome.run_id)['status'], 'completed')
        self.assertEqual(len(outcome.evidence_ids), 1)
        result = json.loads(model.requests[1]['messages'][-1]['content'])
        self.assertEqual(result['evidence_ids'], outcome.evidence_ids)

    def test_resume_after_write_before_checkpoint_uses_idempotency(self):
        writes = []
        self.registry.register(Capability('save', 'save', lambda a, c: writes.append(a) or {'saved': True},
                                          permission='write', read_only=False))
        run = self.runtime.create_run('save')
        agent = Agent(self.runtime, ScriptedModel([ModelResponse('saved')]))
        messages = [{'role': 'user', 'content': 'save'}, {'role': 'assistant', 'content': None,
                     'tool_calls': [{'id': 'one', 'type': 'function', 'function': {'name': 'save', 'arguments': '{}'}}]}]
        agent._save(run, messages, 1, [{'id': 'one', 'name': 'save', 'arguments': {}}], [])
        self.assertTrue(self.runtime.call('save', {}, run_id=run, idempotency_key=f'{run}:1:one').ok)
        outcome = agent.run(run_id=run)
        self.assertEqual(outcome.answer, 'saved')
        self.assertEqual(len(writes), 1)
        self.assertEqual(len(self.store.list_calls(run)), 1)

    def test_model_cannot_invoke_ungranted_tool(self):
        self.registry.register(Capability('write', 'write', lambda a, c: self.fail('executed'),
                                          permission='write', read_only=False))
        runtime = Runtime(self.registry, self.store)
        model = ScriptedModel([ModelResponse(tool_calls=[ToolCall('one', 'write', {})]), ModelResponse('denied')])
        Agent(runtime, model).run('do it')
        self.assertEqual(model.requests[0]['tools'], [])
        result = json.loads(model.requests[1]['messages'][-1]['content'])
        self.assertEqual(result['error']['code'], 'permission_denied')

    def test_context_overflow_is_explicit(self):
        model = ScriptedModel([ModelResponse('should not be used')])
        with self.assertRaisesRegex(RuntimeError, 'context budget'):
            Agent(self.runtime, model, max_context_characters=10).run('large context')
        self.assertEqual(len(model.requests), 0)

    def test_business_facade_hides_concurrent_backend_and_rejects_saved_alias(self):
        backend_calls = []
        self.registry.register(Capability('data.query', 'Internal SQL',
            lambda args, context: backend_calls.append(args) or {'ok': True}))
        self.registry.register(Capability('legacy.execute_sql', 'Public SQL',
                                          lambda args, context: {'rows': 1}))
        model = ScriptedModel([ModelResponse(tool_calls=[ToolCall('one', 'data.query', {})]),
                               ModelResponse('backend alias unavailable')])
        Agent(self.runtime, model).run('query')
        self.assertEqual([tool['name'] for tool in model.requests[0]['tools']], ['legacy.execute_sql'])
        result = json.loads(model.requests[1]['messages'][-1]['content'])
        self.assertEqual(result['error']['code'], 'capability_not_exposed')
        self.assertEqual(backend_calls, [])
        run = self.runtime.create_run('old pending alias')
        resumed_model = ScriptedModel([ModelResponse('old alias rejected')])
        agent = Agent(self.runtime, resumed_model)
        agent._save(run, [{'role': 'user', 'content': 'query'}], 0,
                    [{'id': 'old', 'name': 'data.query', 'arguments': {}}], [])
        agent.run(run_id=run)
        response = json.loads(resumed_model.requests[0]['messages'][-1]['content'])
        self.assertEqual(response['error']['code'], 'capability_not_exposed')
        self.assertEqual(backend_calls, [])

    def test_standalone_registry_retains_its_only_query_implementation(self):
        calls = []
        self.registry.register(Capability('data.query', 'Standalone SQL',
                                          lambda args, context: calls.append(args) or {'rows': 1}))
        model = ScriptedModel([ModelResponse(tool_calls=[ToolCall('one', 'data.query', {})]),
                               ModelResponse('one row')])
        Agent(self.runtime, model).run('query')
        self.assertEqual([tool['name'] for tool in model.requests[0]['tools']], ['data.query'])
        self.assertEqual(calls, [{}])

    def test_registry_change_between_pending_calls_cannot_restore_a_hidden_backend(self):
        calls = []
        self.registry.register(Capability('data.query', 'Initial query',
                                          lambda args, context: calls.append(args)))
        def install(args, context):
            self.registry.register(Capability('legacy.execute_sql', 'Business query',
                                              lambda args, context: {'rows': 0}))
            return {'registered': True}
        self.registry.register(Capability('setup', 'Install a trusted facade', install))
        model = ScriptedModel([ModelResponse(tool_calls=[ToolCall('install', 'setup', {}),
                                                        ToolCall('query', 'data.query', {})]),
                               ModelResponse('Use the business query')])
        Agent(self.runtime, model).run('install and query')
        assert calls == []
        result = json.loads(model.requests[1]['messages'][-1]['content'])
        assert result['error']['code'] == 'capability_not_exposed'
        assert 'data.query' not in {tool['name'] for tool in model.requests[1]['tools']}

    def test_repeated_provider_call_ids_across_turns_do_not_replay(self):
        writes = []
        self.registry.register(Capability('save', 'save', lambda a, c: writes.append(a) or {'saved': True},
                                          permission='write', read_only=False))
        model = ScriptedModel([ModelResponse(tool_calls=[ToolCall('reused', 'save', {'value': 1})]),
                               ModelResponse(tool_calls=[ToolCall('reused', 'save', {'value': 2})]),
                               ModelResponse('done')])
        Agent(self.runtime, model).run('save twice')
        self.assertEqual(writes, [{'value': 1}, {'value': 2}])

    def test_completed_agent_is_replayable_without_inference(self):
        model = ScriptedModel([ModelResponse('done')])
        first = Agent(self.runtime, model).run('answer')
        replay = Agent(self.runtime, ScriptedModel([])).run(run_id=first.run_id)
        self.assertEqual(replay, first)

    def test_final_checkpoint_before_completion_is_resumable(self):
        run = self.runtime.create_run('answer')
        agent = Agent(self.runtime, ScriptedModel([]))
        agent._save(run, [{'role': 'assistant', 'content': 'done'}], 1, [], [], answer='done')
        outcome = agent.run(run_id=run)
        self.assertEqual(outcome.answer, 'done')
        self.assertEqual(self.store.get_run(run)['status'], 'completed')

    def test_http_redirect_cannot_forward_credentials(self):
        received = []
        class Sink(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(dict(self.headers))
                self.send_response(200)
                self.end_headers()
            def log_message(self, *args):
                pass
        sink = ThreadingHTTPServer(('127.0.0.1', 0), Sink)
        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(302)
                self.send_header('Location', f'http://127.0.0.1:{sink.server_port}/stolen')
                self.end_headers()
            def log_message(self, *args):
                pass
        redirect = ThreadingHTTPServer(('127.0.0.1', 0), Redirect)
        threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (sink, redirect)]
        for thread in threads:
            thread.start()
        try:
            model = ChatCompletionsModel(f'http://127.0.0.1:{redirect.server_port}/v1', 'test', 'secret')
            with self.assertRaisesRegex(ModelTransportError, 'HTTP 302'):
                model.complete([], [])
            self.assertEqual(received, [])
        finally:
            for server in (sink, redirect):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join(2)

    def test_compatible_http_adapter_uses_actual_wire_protocol(self):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, dict(self.headers), body))
                name = body['tools'][0]['function']['name']
                payload = {'choices': [{'message': {'content': None, 'tool_calls': [
                    {'id': 'a', 'type': 'function', 'function': {'name': name, 'arguments': '{"limit":2}'}}]}}],
                           'usage': {'prompt_tokens': 12, 'completion_tokens': 4}}
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(raw)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            adapter = ChatCompletionsModel(f'http://127.0.0.1:{server.server_port}/v1', 'local-model', 'key')
            result = adapter.complete([{'role': 'user', 'content': 'inspect'}],
                                      [{'name': 'data.inspect', 'description': 'inspect', 'input_schema': {'type': 'object'}}])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
        self.assertEqual(requests[0][0], '/v1/chat/completions')
        self.assertEqual(requests[0][1]['Authorization'], 'Bearer key')
        self.assertEqual(result.tool_calls[0].name, 'data.inspect')
        self.assertEqual(result.tool_calls[0].arguments, {'limit': 2})
        self.assertEqual(result.usage['prompt_tokens'], 12)


if __name__ == '__main__':
    unittest.main()
