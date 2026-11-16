"""Versioned public model facts, independent of provider credentials and access.

The shipped roster does not discover an account or approve an inference. Its
purpose is to bound documented options and keep non-conversation/retired models
visible without admitting them to the business tool loop.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import re


_PUBLIC_FIELDS = frozenset({
    'id', 'label', 'catalog_model', 'group', 'lifecycle', 'harness_compatible',
    'supports_streaming', 'protocol', 'disabled_reason', 'context_tokens',
    'max_output_tokens', 'maximum_input_tokens', 'options', 'restricted_access',
    'snapshot_of', 'provider_model', 'supported_protocols', 'chat_reasoning_efforts',
})
_OVERRIDE_FIELDS = _PUBLIC_FIELDS | {'is_default', 'pricing', 'provider_model'}
_THINKING = frozenset({'reasoning_effort', 'reasoning_mode'})
_REASONING_WITHOUT_EFFORT_ENUM = frozenset({
    'o3-pro', 'gpt-6-cyber', 'gpt-5.6-cyber',
    'gpt-daybreak-red-latest', 'gpt-daybreak-blue-latest',
})
_SAMPLING = frozenset({'temperature', 'top_p', 'top_logprobs', 'logprobs'})


@lru_cache(maxsize=1)
def _official_openai():
    path = Path(__file__).with_name('catalogs') / 'openai.json'
    value = json.loads(path.read_text(encoding='utf-8'))
    if (value.get('schema_version') != 1 or value.get('provider') != 'openai'
            or not isinstance(value.get('models'), list) or len(value['models']) > 256):
        raise ValueError('Unsupported embedded model roster')
    identifiers = [model.get('id') for model in value['models']]
    if (any(not isinstance(identifier, str) or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,255}', identifier)
            for identifier in identifiers) or len(identifiers) != len(set(identifiers))):
        raise ValueError('Invalid embedded model identifiers')
    return value


def load_model_roster(reference='openai'):
    """Read one bundled, allowlisted roster. Never accept a URL or file path."""
    if reference != 'openai':
        raise ValueError('Unknown model catalogue reference')
    return deepcopy(_official_openai())


def model_descriptor(model_id):
    """Return known public facts; an unknown ID is never guessed by prefix."""
    for model in _official_openai()['models']:
        if model['id'] == model_id:
            return deepcopy(model)
    return None


def _override_options(base, options):
    if not isinstance(options, (list, tuple)):
        raise ValueError('Model options must be declared descriptors')
    official = {option['id']: option for option in base.get('options', ())}
    seen = set()
    for option in options:
        if not isinstance(option, dict):
            raise ValueError('Model options must be declared descriptors')
        name = option.get('id')
        if not isinstance(name, str) or name in seen:
            raise ValueError('Model options require distinct identifiers')
        seen.add(name)
        if name not in _THINKING:
            if option.get('role') in {'reasoning', 'reasoning_mode'}:
                raise ValueError('Thinking roles require their documented option identifier')
            continue  # Other typed settings remain owned by the API contract.
        if (name not in official or option.get('type') != 'select'
                or option.get('role') != official[name]['role']):
            raise ValueError('Thinking option is not documented for this model')
        allowed = {choice['value'] for choice in official[name]['options']}
        choices = option.get('options')
        if (not isinstance(choices, list) or not choices
                or any(not isinstance(choice, dict) or not isinstance(choice.get('value'), str)
                       or choice['value'] not in allowed for choice in choices)):
            raise ValueError('Thinking options exceed the documented model contract')
        values = [choice['value'] for choice in choices]
        default = option.get('default', official[name].get('default'))
        if (len(values) != len(set(values)) or not isinstance(default, str) or default not in values):
            raise ValueError('Thinking options exceed the documented model contract')


def expand_model_catalog(reference, inline_overrides=()):
    """Expand a named roster and apply explicit, model-specific configuration.

    ``None`` resolves only the inline declarations. An alias can name
    ``catalog_model`` to retain the upstream model's option
    contract. Unknown inline models stay explicit administrator declarations;
    the public roster supplies no invented capabilities for them.
    """
    roster = load_model_roster('openai' if reference is None else reference)
    models = [{key: deepcopy(value) for key, value in model.items() if key in _PUBLIC_FIELDS}
              for model in roster['models']] if reference is not None else []
    indexed = {model['id']: index for index, model in enumerate(models)}
    if not isinstance(inline_overrides, (list, tuple)):
        raise ValueError('Inline model overrides must be an explicit list')
    seen = set()
    for raw in inline_overrides:
        value = {'id': raw} if isinstance(raw, str) else deepcopy(raw)
        if (not isinstance(value, dict) or set(value) - _OVERRIDE_FIELDS
                or not isinstance(value.get('id'), str) or not value['id'] or value['id'] in seen):
            raise ValueError('Invalid or duplicated inline model override')
        seen.add(value['id'])
        source = value.get('catalog_model', value.get('provider_model', value['id']))
        base = model_descriptor(source)
        if base is None and ('catalog_model' in value or 'provider_model' in value):
            raise ValueError('Unknown upstream model catalogue reference')
        if base is not None:
            if 'provider_model' in value:
                target = model_descriptor(value['provider_model'])
                if target is None or target['catalog_model'] != base['catalog_model']:
                    raise ValueError('Provider model and catalogue model do not match')
                base = target
                source = value['provider_model']
            existing = model_descriptor(value['id'])
            if existing is not None and existing['catalog_model'] != base['catalog_model']:
                raise ValueError('A documented model identifier cannot alias another family')
            if existing is not None:
                if 'provider_model' in value and value['provider_model'] != value['id']:
                    raise ValueError('A documented model identifier must retain its exact target')
                # A canonical metadata reference must never restore a retired
                # snapshot or turn an official snapshot into a moving alias.
                base = existing
                source = value['id']
            immutable = (_PUBLIC_FIELDS - {'id', 'label', 'catalog_model', 'provider_model', 'group', 'options'})
            if any(key in value and (type(value[key]) is not type(base.get(key))
                                     or value[key] != base.get(key)) for key in immutable):
                raise ValueError('Public model capability facts cannot be widened by an override')
            if 'options' in value:
                _override_options(base, value['options'])
            merged = {key: deepcopy(item) for key, item in base.items() if key in _PUBLIC_FIELDS}
            merged.update(value)
            merged['catalog_model'] = base['catalog_model']
            if value['id'] != source:
                merged['provider_model'] = source
        else:
            merged = value
        merged.setdefault('label', value['id'])
        if value['id'] in indexed:
            models[indexed[value['id']]] = merged
        else:
            indexed[value['id']] = len(models)
            models.append(merged)
    if len(models) > 256:
        raise ValueError('Expanded model catalogue exceeds the supported size')
    default = roster['default_model'] if roster['default_model'] in indexed else None
    return {'provider': 'openai', 'default_model': default,
            'models': models, 'provenance': deepcopy(roster['provenance'])}


def validate_model_options(model_id, options, *, protocol='responses', catalog_model=None):
    """Bound known thinking settings before an HTTP request is constructed.

    Unknown administrator models remain subject to their configured descriptor
    and transport validation; this function never fabricates their support.
    """
    model = model_descriptor(model_id) or model_descriptor(catalog_model)
    if model is None:
        return False
    if model['lifecycle'] == 'retired' or model['harness_compatible'] is False:
        raise ValueError('This model is not compatible with the business conversation')
    if protocol not in model['supported_protocols']:
        raise ValueError('Function calling requires Responses for this model')
    if not isinstance(options, dict):
        raise ValueError('Model options must be an object')
    descriptors = {option['id']: option for option in model['options']}
    for name in _THINKING & options.keys():
        descriptor = descriptors.get(name)
        if (descriptor is None or not isinstance(options[name], str)
                or options[name] not in {choice['value'] for choice in descriptor['options']}):
            raise ValueError('Thinking option is not documented for this model')
    if (_SAMPLING & options.keys()
            and ('reasoning_effort' in descriptors
                 or model['catalog_model'] in _REASONING_WITHOUT_EFFORT_ENUM)):
        effort = options.get('reasoning_effort', descriptors.get('reasoning_effort', {}).get('default'))
        if effort != 'none':
            raise ValueError('Sampling parameters require documented reasoning effort none')
    if protocol != 'responses' and options.get('reasoning_mode') is not None:
        raise ValueError('Reasoning execution mode requires Responses')
    if protocol == 'chat_completions':
        base = model['catalog_model']
        if base in {'gpt-6-astra', 'gpt-6.1-sol', 'gpt-6.1-terra'}:
            raise ValueError('Function calling requires Responses for this model')
        if base in {'gpt-6-sol', 'gpt-6-luna'} and options.get('reasoning_effort', 'medium') != 'none':
            raise ValueError('Reasoning with function calling requires Responses for this model')
    return True
