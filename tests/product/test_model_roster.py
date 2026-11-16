"""Public documentation is a bounded option contract, never an account entitlement."""
from copy import deepcopy

import pytest

from harness.product.model_roster import (
    expand_model_catalog,
    load_model_roster,
    model_descriptor,
    validate_model_options,
)


def descriptor(model_id, option_id='reasoning_effort'):
    return next(option for option in model_descriptor(model_id)['options'] if option['id'] == option_id)


def test_documented_index_aliases_and_snapshots_are_complete_and_separate_from_access():
    roster = load_model_roster()
    assert roster['schema_version'] == 1
    assert roster['provenance']['official_index_model_count'] == 106
    assert roster['provenance']['checked_at'] == '2026-11-08'
    assert roster['provenance']['account_access_verified'] is False
    assert len(roster['models']) == 173
    assert len({model['id'] for model in roster['models']}) == len(roster['models'])
    assert sum(model['harness_compatible'] for model in roster['models']) == 54
    assert all(model['sources'] and all(url.startswith('https://developers.openai.com/')
                                      for url in model['sources']) for model in roster['models'])
    assert all('access_status' not in model for model in roster['models'])
    assert model_descriptor('gpt-5.6')['catalog_model'] == 'gpt-5.6-sol'
    assert 'snapshot_of' not in model_descriptor('gpt-5.6')  # Official moving alias, not a pinned snapshot.
    assert model_descriptor('gpt-6-astra-2099-01-01') is None


def test_roster_has_no_io_extension_point_and_returns_isolated_values():
    for reference in ('https://example.org/models.json', '../other', '/tmp/models.json', 'unknown', {}):
        with pytest.raises(ValueError, match='Unknown model catalogue'):
            load_model_roster(reference)
    first = load_model_roster()
    first['models'][0]['options'].clear()
    first['provenance']['account_access_verified'] = True
    assert load_model_roster()['models'][0]['options']
    assert load_model_roster()['provenance']['account_access_verified'] is False


@pytest.mark.parametrize('model_id,expected,default', [
    ('gpt-6-astra', ['low', 'medium', 'high', 'xhigh', 'max'], 'medium'),
    ('gpt-6.1-sol', ['low', 'medium', 'high', 'xhigh', 'max'], 'medium'),
    ('gpt-6-luna', ['none', 'low', 'medium', 'high', 'xhigh', 'max'], 'medium'),
    ('gpt-5.6-terra', ['none', 'low', 'medium', 'high', 'xhigh', 'max'], 'medium'),
    ('gpt-5.5', ['none', 'low', 'medium', 'high', 'xhigh'], 'medium'),
    ('gpt-5.4', ['none', 'low', 'medium', 'high', 'xhigh'], 'none'),
    ('gpt-5-mini', ['minimal', 'low', 'medium', 'high'], 'medium'),
    ('gpt-5-pro', ['high'], 'high'),
    ('gpt-5.5-pro', ['medium', 'high', 'xhigh'], 'high'),
])
def test_efforts_defaults_follow_each_model_instead_of_one_global_enum(model_id, expected, default):
    option = descriptor(model_id)
    assert [choice['value'] for choice in option['options']] == expected
    assert option['default'] == default
    for effort in expected:
        assert validate_model_options(model_id, {'reasoning_effort': effort}) is True
    with pytest.raises(ValueError, match='not documented'):
        validate_model_options(model_id, {'reasoning_effort': 'ultra'})


@pytest.mark.parametrize('model_id,options', [
    ('gpt-6-astra', {'reasoning_effort': 'none'}),
    ('gpt-5.5', {'reasoning_effort': 'max'}),
    ('gpt-5.5', {'reasoning_mode': 'pro'}),
    ('gpt-6-luna', {'reasoning_effort': []}),
    ('gpt-6-luna', {'reasoning_effort': True}),
    ('gpt-6-luna', {'reasoning_mode': {'mode': 'pro'}}),
    ('gpt-6-cyber', {'reasoning_effort': 'high'}),
])
def test_unknown_or_undocumented_thinking_is_rejected_before_provider_call(model_id, options):
    with pytest.raises(ValueError, match='not documented'):
        validate_model_options(model_id, options)


def test_mode_is_independent_from_effort_and_service_tier():
    option = descriptor('gpt-6.1-sol', 'reasoning_mode')
    assert option['default'] == 'standard'
    assert option['role'] == 'reasoning_mode'
    assert [choice['value'] for choice in option['options']] == ['standard', 'pro']
    assert validate_model_options('gpt-6-luna', {'reasoning_mode': 'pro', 'reasoning_effort': 'none'})
    assert all(option['id'] != 'service_tier' for option in model_descriptor('gpt-6.1-sol')['options'])
    with pytest.raises(ValueError, match='requires Responses'):
        validate_model_options('gpt-6-luna', {'reasoning_mode': 'pro'}, protocol='chat_completions')


def test_tool_protocol_limitations_are_distinct_from_effort_support():
    for model_id in ('gpt-6-astra', 'gpt-6.1-sol', 'gpt-6.1-terra'):
        with pytest.raises(ValueError, match='requires Responses'):
            validate_model_options(model_id, {}, protocol='chat_completions')
    for model_id in ('gpt-6-sol', 'gpt-6-luna'):
        with pytest.raises(ValueError, match='requires Responses'):
            validate_model_options(model_id, {}, protocol='chat_completions')
        assert validate_model_options(model_id, {'reasoning_effort': 'none'}, protocol='chat_completions')


@pytest.mark.parametrize('model_id,options,allowed', [
    ('gpt-6-luna', {'temperature': 0.5}, False),
    ('gpt-6-astra', {'temperature': 1}, False),
    ('gpt-6-luna', {'temperature': 0.5, 'reasoning_effort': 'none'}, True),
    ('gpt-5.4-mini', {'temperature': 0.5}, True),
    ('gpt-5-mini', {'temperature': 1}, False),
    ('o3-pro', {'temperature': 1}, False),
    ('gpt-6-cyber', {'temperature': 0.5}, False),
    ('gpt-4.1', {'temperature': 0.5}, True),
])
def test_sampling_respects_effective_model_effort_including_omitted_defaults(model_id, options, allowed):
    if allowed:
        assert validate_model_options(model_id, options)
    else:
        with pytest.raises(ValueError, match='Sampling parameters require'):
            validate_model_options(model_id, options)


def test_legacy_pro_has_functions_but_no_fabricated_streaming():
    for model_id in ('gpt-5.5-pro', 'o3-pro'):
        model = model_descriptor(model_id)
        assert model['harness_compatible'] is True
        assert model['supports_streaming'] is False
    # The suffix does not determine transport support; these Pro versions stream.
    assert model_descriptor('gpt-5.4-pro')['supports_streaming'] is True
    assert model_descriptor('gpt-5.2-pro')['supports_streaming'] is True
    # Its model page does not document an effort selector. Do not infer one.
    assert model_descriptor('o3-pro')['options'] == []


@pytest.mark.parametrize('model_id', [
    'gpt-image-2', 'text-embedding-3-large', 'omni-moderation-latest',
    'gpt-realtime', 'gpt-oss-120b', 'gpt-3.5-turbo',
])
def test_non_conversation_external_and_retired_models_are_inventory_only(model_id):
    model = model_descriptor(model_id)
    assert model['harness_compatible'] is False
    assert model['disabled_reason']
    with pytest.raises(ValueError, match='not compatible'):
        validate_model_options(model_id, {})
    with pytest.raises(ValueError, match='capability facts'):
        expand_model_catalog('openai', [{'id': model_id, 'harness_compatible': True}])


def test_declared_only_catalog_resolves_known_aliases_without_enabling_the_full_roster():
    result = expand_model_catalog(None, ['gpt-6-astra', {'id': 'economique', 'catalog_model': 'gpt-6-luna'}])
    assert [model['id'] for model in result['models']] == ['gpt-6-astra', 'economique']
    alias = result['models'][1]
    assert alias['catalog_model'] == 'gpt-6-luna'
    assert alias['provider_model'] == 'gpt-6-luna'
    assert alias['options'] == model_descriptor('gpt-6-luna')['options']
    assert alias['label'] == 'GPT-6 Luna'
    assert validate_model_options('economique', {'reasoning_effort': 'none'}, catalog_model=alias['catalog_model'])


def test_snapshot_alias_keeps_exact_target_while_retaining_canonical_capabilities():
    snapshot = 'gpt-5.4-2026-03-05'
    alias = expand_model_catalog(None, [{'id': 'stable', 'catalog_model': snapshot}])['models'][0]
    assert alias['provider_model'] == snapshot
    assert alias['snapshot_of'] == 'gpt-5.4'
    assert alias['catalog_model'] == 'gpt-5.4'
    assert alias['options'] == model_descriptor(snapshot)['options']
    assert validate_model_options('stable', {'reasoning_effort': 'none'}, catalog_model=snapshot)
    retired = 'gpt-audio-mini-2025-10-06'
    with pytest.raises(ValueError, match='not compatible'):
        validate_model_options(retired, {}, catalog_model='gpt-audio-mini')


def test_alias_target_cannot_cross_a_documented_family_or_restore_a_retired_snapshot():
    with pytest.raises(ValueError, match='do not match'):
        expand_model_catalog(None, [{'id': 'custom', 'catalog_model': 'gpt-6-luna',
                                     'provider_model': 'gpt-6-astra'}])
    with pytest.raises(ValueError, match='another family'):
        expand_model_catalog(None, [{'id': 'gpt-6-astra', 'catalog_model': 'gpt-6-luna'}])
    with pytest.raises(ValueError, match='capability facts'):
        expand_model_catalog(None, [{'id': 'custom', 'catalog_model': 'gpt-audio-mini',
                                     'provider_model': 'gpt-audio-mini-2025-10-06', 'lifecycle': 'current'}])
    retired = expand_model_catalog(None, [{'id': 'gpt-audio-mini-2025-10-06',
                                           'catalog_model': 'gpt-audio-mini'}])['models'][0]
    assert retired['lifecycle'] == 'retired'
    with pytest.raises(ValueError, match='exact target'):
        expand_model_catalog(None, [{'id': 'gpt-5.4-2026-03-05', 'provider_model': 'gpt-5.4'}])


def test_administrators_can_narrow_known_choices_without_inventing_capabilities():
    option = descriptor('gpt-6-luna')
    option.update(default='low', options=[{'value': 'low', 'label': 'Rapide'}])
    override = {'id': 'gpt-6-luna', 'label': 'Économique', 'is_default': True, 'options': [option]}
    result = expand_model_catalog('openai', [override])
    model = next(model for model in result['models'] if model['id'] == 'gpt-6-luna')
    assert model['label'] == 'Économique' and model['options'] == [option]
    assert len(result['models']) == 173
    assert model_descriptor('gpt-6-luna')['options'] != [option]
    for change in ({'context_tokens': 10**12}, {'supports_streaming': 1}, {'restricted_access': False}):
        with pytest.raises(ValueError, match='capability facts'):
            expand_model_catalog(None, [{'id': 'gpt-6-luna', **change}])


@pytest.mark.parametrize('mutation', [
    {'options': [{'value': 'ultra', 'label': 'Ultra'}], 'default': 'ultra'},
    {'options': [{'value': [], 'label': 'Bad'}]},
    {'default': []},
    {'role': 'execution'},
    {'id': 'arbitrary', 'role': 'reasoning'},
    {'id': []},
    {'options': [{'value': 'low', 'label': 'A'}, {'value': 'low', 'label': 'B'}], 'default': 'low'},
])
def test_malformed_or_widened_thinking_override_fails_closed(mutation):
    option = descriptor('gpt-6-luna')
    option.update(mutation)
    with pytest.raises(ValueError):
        expand_model_catalog('openai', [{'id': 'gpt-6-luna', 'options': [option]}])


def test_unknown_admin_models_remain_explicit_and_do_not_gain_guessed_thinking():
    explicit = {'id': 'customer-private', 'label': 'Client', 'options': []}
    result = expand_model_catalog(None, [explicit])
    assert result['models'] == [explicit]
    assert validate_model_options('customer-private', {'reasoning_effort': 'custom'}) is False
    for overrides in ([explicit, deepcopy(explicit)], [{'id': 'a', 'catalog_model': 'not-documented'}],
                      [{'id': 'a', 'secret': 'forbidden'}]):
        with pytest.raises(ValueError):
            expand_model_catalog('openai', overrides)

