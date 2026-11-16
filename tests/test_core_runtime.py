from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest

from harness.core import Capability, ContextItem, Failure, Registry, Result, Runtime, Store, select_context


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        self.store = Store()
        self.addCleanup(self.store.close)
        self.runtime = Runtime(self.registry, self.store, grants=('read', 'write'))

    def test_permission_is_enforced_before_replay(self):
        writes = []
        self.registry.register(Capability('save', 'save', lambda a, c: writes.append(a) or a,
                                          permission='write', read_only=False))
        done = self.runtime.call('save', {'x': 1}, idempotency_key='a')
        self.assertTrue(done.ok)
        denied = Runtime(self.registry, self.store).call('save', {'x': 1}, idempotency_key='a')
        self.assertEqual(denied.error.code, 'permission_denied')
        self.assertEqual(len(writes), 1)

    def test_write_key_required_and_arguments_cannot_change(self):
        writes = []
        self.registry.register(Capability('save', 'save', lambda a, c: writes.append(a) or a,
                                          permission='write', read_only=False))
        self.assertEqual(self.runtime.call('save', {}).error.code, 'idempotency_required')
        first = self.runtime.call('save', {'x': 1}, idempotency_key='a')
        replay = self.runtime.call('save', {'x': 1}, idempotency_key='a')
        self.assertTrue(replay.replayed)
        self.assertEqual(first.evidence_ids, replay.evidence_ids)
        conflict = self.runtime.call('save', {'x': 2}, idempotency_key='a')
        self.assertEqual(conflict.error.code, 'idempotency_conflict')
        self.assertEqual(len(writes), 1)

    def test_uncertain_write_is_not_retried(self):
        writes = []
        def write_then_fail(a, c):
            writes.append(a)
            raise RuntimeError('password=secret')
        self.registry.register(Capability('save', 'save', write_then_fail, permission='write', read_only=False))
        first = self.runtime.call('save', {}, idempotency_key='a')
        self.assertEqual(first.error.code, 'execution_failed')
        self.assertNotIn('secret', str(first.to_dict()))
        self.assertEqual(self.runtime.call('save', {}, idempotency_key='a').error.code, 'outcome_unknown')
        self.assertEqual(len(writes), 1)

    def test_two_process_connections_reserve_only_one_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'journal.db'
            first_store, second_store = Store(path), Store(path)
            self.addCleanup(first_store.close)
            self.addCleanup(second_store.close)
            started, release = threading.Event(), threading.Event()
            writes = []
            def slow_write(a, c):
                writes.append(a)
                started.set()
                release.wait(3)
                return {'saved': True}
            self.registry.register(Capability('save', 'save', slow_write, permission='write', read_only=False))
            first = Runtime(self.registry, first_store, grants=('write',))
            second = Runtime(self.registry, second_store, grants=('write',))
            with ThreadPoolExecutor(max_workers=2) as executor:
                future = executor.submit(first.call, 'save', {}, idempotency_key='a')
                self.assertTrue(started.wait(2))
                try:
                    denied = second.call('save', {}, idempotency_key='a')
                    self.assertEqual(denied.error.code, 'outcome_unknown')
                finally:
                    release.set()
                self.assertTrue(future.result().ok)
            self.assertTrue(second.call('save', {}, idempotency_key='a').replayed)
            self.assertEqual(len(writes), 1)

    def test_budget_reservation_is_atomic(self):
        calls = []
        self.registry.register(Capability('read', 'read', lambda a, c: calls.append(1) or {}))
        run = self.runtime.create_run(max_calls=1)
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: self.runtime.call('read', {}, run_id=run), range(8)))
        self.assertEqual(sum(result.ok for result in results), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.store.get_run(run)['calls'], 1)

    def test_cache_invalidation_connects_mutations_to_reads(self):
        state = {'value': 1, 'reads': 0}
        def read(a, c):
            state['reads'] += 1
            return {'value': state['value']}
        def write(a, c):
            state['value'] = a['value']
            return {'saved': True}
        self.registry.register(Capability('read', 'read', read, cache_ttl=60, cache_tags=('catalog',)))
        self.registry.register(Capability('write', 'write', write, permission='write', read_only=False,
                                          invalidates=('catalog',)))
        first = self.runtime.call('read', {})
        cached = self.runtime.call('read', {})
        self.assertTrue(cached.cached)
        self.assertEqual(state['reads'], 1)
        self.runtime.call('write', {'value': 2}, idempotency_key='update')
        refreshed = self.runtime.call('read', {})
        self.assertFalse(refreshed.cached)
        self.assertEqual(refreshed.data, {'value': 2})
        self.assertEqual(state['reads'], 2)
        self.assertEqual(self.store.get_evidence(first.evidence_ids[-1])['data']['data'], {'value': 1})

    def test_failed_mutation_also_invalidates(self):
        state = {'value': 1}
        self.registry.register(Capability('read', 'read', lambda a, c: dict(state), cache_ttl=60, cache_tags=('catalog',)))
        def mutate(a, c):
            state['value'] = 2
            raise RuntimeError()
        self.registry.register(Capability('write', 'write', mutate, permission='write', read_only=False, invalidates=('catalog',)))
        self.runtime.call('read', {})
        self.runtime.call('write', {}, idempotency_key='w')
        self.assertEqual(self.runtime.call('read', {}).data['value'], 2)

    def test_subscriber_failure_does_not_lose_success(self):
        self.registry.register(Capability('read', 'read', lambda a, c: {'answer': 42}))
        def fail(event):
            raise ValueError('bad subscriber')
        self.runtime.subscribe('*', fail)
        result = self.runtime.call('read', {})
        self.assertTrue(result.ok)
        self.assertIn('subscriber.failed', [e['topic'] for e in self.store.events(result.run_id)])

    def test_cancelled_run_cannot_execute(self):
        self.registry.register(Capability('read', 'read', lambda a, c: self.fail('executed after cancellation')))
        run = self.runtime.create_run()
        self.runtime.cancel(run)
        self.assertEqual(self.runtime.call('read', {}, run_id=run).error.code, 'run_closed')

    def test_validation_rejects_boolean_integer_unknown_properties(self):
        schema = {'type': 'object', 'properties': {'limit': {'type': 'integer', 'minimum': 1}},
                  'required': ['limit'], 'additionalProperties': False}
        self.registry.register(Capability('read', 'read', lambda a, c: a, input_schema=schema))
        for args in ({'limit': True}, {'limit': 0}, {}, {'limit': 2, 'extra': 1}):
            self.assertEqual(self.runtime.call('read', args).error.code, 'invalid_arguments')
        self.assertTrue(self.runtime.call('read', {'limit': 2}).ok)

    def test_registration_rejects_silent_schema_and_mutation_downgrade(self):
        with self.assertRaises(ValueError):
            self.registry.register(Capability('bad', 'bad', lambda a, c: {}, input_schema={'type': 'string', 'pattern': 'x'}))
        with self.assertRaises(ValueError):
            self.registry.register(Capability('bad', 'bad', lambda a, c: {}, read_only=False))

    def test_bounded_results_and_evidence(self):
        self.registry.register(Capability('read', 'read', lambda a, c: 'x' * 1000))
        result = Runtime(self.registry, self.store, max_result_bytes=256).call('read', {})
        self.assertTrue(result.ok)
        self.assertEqual(result.data['format'], 'stored_result')
        self.assertEqual(len(result.evidence_ids), 1)
        self.assertEqual(self.store.get_evidence(result.evidence_ids[0])['data']['data'], 'x' * 1000)
        self.assertEqual(self.store.get_call(result.call_id)['result']['data'], 'x' * 1000)

    def test_context_selection_is_bounded_and_reports_omissions(self):
        result = select_context([ContextItem('large', 'x' * 1000, 2), ContextItem('small', 'useful', 1)], 100)
        self.assertLessEqual(result.characters, 100)
        self.assertEqual(result.included_sources, ('small',))
        self.assertEqual(result.omitted_sources, ('large',))


if __name__ == '__main__':
    unittest.main()
