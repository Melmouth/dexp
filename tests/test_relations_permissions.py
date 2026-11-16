"""Conditional permissions apply to the exact prepared action before consent."""
import pytest

from harness.core import Capability, Registry, Runtime


def runtime_for(policy, *, prepare=None):
    seen, registry = [], Registry()
    registry.register(Capability('relation.edit', 'Edit or approve a relationship',
        lambda arguments, context: seen.append(arguments) or arguments,
        input_schema={'type': 'object', 'properties': {'action': {'type': 'string'}},
                      'required': ['action'], 'additionalProperties': False},
        permission='knowledge.write', read_only=False, mutation_class='knowledge',
        prepare_action=prepare, action_permissions=policy))
    return Runtime(registry, grants=('knowledge.write',)), seen


def test_permissions_evaluate_prepared_action_and_cannot_mutate_approved_arguments():
    runtime, seen = runtime_for(lambda args: ('knowledge.approve',) if args['action'] == 'approve' else (),
                               prepare=lambda args: {'action': args['action'].lower()})
    assert runtime.call('relation.edit', {'action': 'APPROVE'}, idempotency_key='a').error.code == 'permission_denied'
    assert not seen
    runtime.grants |= {'knowledge.approve'}
    assert runtime.call('relation.edit', {'action': 'APPROVE'}, idempotency_key='a').data == {'action': 'approve'}

    def modifies_its_copy(args):
        args['action'] = 'unapproved replacement'
        return ()

    runtime, seen = runtime_for(modifies_its_copy)
    assert runtime.call('relation.edit', {'action': 'edit'}, idempotency_key='b').data == {'action': 'edit'}


@pytest.mark.parametrize('invalid', ['knowledge.approve', ['knowledge.approve'], ('*',), (None,), ('',)])
def test_invalid_policy_output_fails_closed(invalid):
    runtime, seen = runtime_for(lambda args: invalid)
    result = runtime.call('relation.edit', {'action': 'edit'}, idempotency_key='a')
    assert result.error.code == 'action_permission_failed' and not seen


def test_policy_failure_never_runs_handler_or_leaks_private_exception():
    def broken(args):
        raise RuntimeError('private backend connection detail')

    runtime, seen = runtime_for(broken)
    result = runtime.call('relation.edit', {'action': 'edit'}, idempotency_key='a')
    assert result.error.code == 'action_permission_failed' and not seen
    assert 'private backend' not in result.error.message
