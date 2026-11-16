"""Administrator-owned API connections, independent of native OAuth accounts.

Secrets are environment references and are resolved only by the HTTP transport.
Configuration admission never claims that a customer account/model was tested.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import ipaddress
import json
import os
import re
from typing import Mapping
from urllib.parse import urlsplit

from .native_policy import ProviderAdmissionError


API_DRIVERS = frozenset({'openai_responses', 'anthropic_messages', 'litellm'})
API_STATES = frozenset({'disabled', 'qualification_only', 'pilot_authorized', 'production_authorized'})
OPTIONS = frozenset({'reasoning_effort', 'reasoning_mode', 'max_output_tokens', 'temperature'})
MODEL_METADATA_FIELDS = frozenset({'group', 'lifecycle', 'harness_compatible', 'disabled_reason',
    'protocol', 'supports_streaming', 'catalog_model', 'provider_model', 'max_output_tokens',
    'maximum_input_tokens','restricted_access','snapshot_of','supported_protocols','chat_reasoning_efforts'})


def _text(value, field_name, maximum=512):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(c) < 32 for c in value)):
        raise ProviderAdmissionError('invalid_api_' + field_name)
    return value


def _identifiers(values, field_name):
    if not isinstance(values, (tuple, list)) or len(values) > 1024:
        raise ProviderAdmissionError('invalid_api_' + field_name)
    result = tuple(_text(value, field_name, 256) for value in values)
    if len(set(result)) != len(result):
        raise ProviderAdmissionError('invalid_api_' + field_name)
    return result


def endpoint(value, *, allow_insecure_loopback=False):
    _text(value, 'endpoint', 4096)
    try:
        parsed = urlsplit(value)
        parsed.port
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError()
        if parsed.scheme == 'https':
            return value.rstrip('/')
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = parsed.hostname == 'localhost'
        if parsed.scheme == 'http' and loopback and allow_insecure_loopback:
            return value.rstrip('/')
    except ValueError:
        pass
    raise ProviderAdmissionError('api_endpoint_not_admitted')


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def validate_api_options(driver, values, *, protocol=None):
    if not isinstance(values, Mapping) or set(values) - OPTIONS:
        raise ProviderAdmissionError('api_model_option_not_supported')
    result = dict(values)
    if 'reasoning_effort' in values:
        choices = ({'low', 'medium', 'high', 'max'} if driver == 'anthropic_messages' else
                   {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'})
        if not isinstance(values['reasoning_effort'], str) or values['reasoning_effort'] not in choices:
            raise ProviderAdmissionError('api_model_option_not_supported')
    if 'reasoning_mode' in values and (protocol != 'responses' or values['reasoning_mode'] not in ('standard','pro')):
        raise ProviderAdmissionError('api_model_option_not_supported')
    if 'max_output_tokens' in values and (
            type(values['max_output_tokens']) is not int or not 1 <= values['max_output_tokens'] <= 131072):
        raise ProviderAdmissionError('api_model_option_not_supported')
    if 'temperature' in values and (type(values['temperature']) not in (int, float)
                                   or not 0 <= values['temperature'] <= 1):
        raise ProviderAdmissionError('api_model_option_not_supported')
    return result


@dataclass(frozen=True)
class APIConnection:
    id: str
    driver: str
    endpoint: str
    api_key_env: str
    workspace_ids: tuple[str, ...]
    models: tuple[dict | str, ...] = ()
    label: str = 'Connexion API'
    user_ids: tuple[str, ...] = ()
    tenant_id: str | None = None
    owner_user_id: str | None = None
    state: str = 'disabled'
    authorization_reference: str | None = None
    default_model: str | None = None
    model_aliases: Mapping[str, list[str]] = field(default_factory=dict)
    allow_insecure_loopback: bool = False
    timeout_seconds: int = 120
    max_response_bytes: int = 16 * 1024 * 1024
    max_output_tokens: int = 4096
    protocol: str | None = None
    model_catalog: str | None = None
    available_models: tuple[str, ...] | None = None
    availability_checked_at: str | None = None

    def __post_init__(self):
        _text(self.id, 'connection_id', 128)
        _text(self.label, 'label', 256)
        if self.driver not in API_DRIVERS or self.state not in API_STATES:
            raise ProviderAdmissionError('invalid_api_connection')
        protocols={'openai_responses':('responses',),'anthropic_messages':('messages',),
                   'litellm':('chat_completions','responses')}
        protocol=protocols[self.driver][0] if self.protocol is None else self.protocol
        if protocol not in protocols[self.driver]:
            raise ProviderAdmissionError('api_protocol_not_supported')
        object.__setattr__(self,'protocol',protocol)
        if type(self.allow_insecure_loopback) is not bool:
            raise ProviderAdmissionError('invalid_api_connection')
        object.__setattr__(self, 'endpoint', endpoint(self.endpoint,
            allow_insecure_loopback=self.allow_insecure_loopback))
        if (not isinstance(self.api_key_env, str)
                or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', self.api_key_env)):
            raise ProviderAdmissionError('api_secret_reference_required')
        for name in ('workspace_ids', 'user_ids'):
            object.__setattr__(self, name, _identifiers(getattr(self, name), name))
        if not self.workspace_ids:
            raise ProviderAdmissionError('api_workspace_scope_required')
        for name in ('tenant_id', 'owner_user_id', 'authorization_reference'):
            if getattr(self, name) is not None:
                _text(getattr(self, name), name, 2048)
        for name, maximum in (('timeout_seconds', 3600), ('max_response_bytes', 64 * 1024 * 1024),
                              ('max_output_tokens', 131072)):
            if type(getattr(self, name)) is not int or not 1 <= getattr(self, name) <= maximum:
                raise ProviderAdmissionError('invalid_api_' + name)
        if self.available_models is not None:
            object.__setattr__(self,'available_models',_identifiers(self.available_models,'available_models'))
        if self.availability_checked_at is not None:
            _text(self.availability_checked_at,'availability_checked_at',128)
            from datetime import datetime
            try:stamp=datetime.fromisoformat(self.availability_checked_at.replace('Z','+00:00'))
            except (ValueError,TypeError):raise ProviderAdmissionError('invalid_api_availability_timestamp') from None
            if stamp.tzinfo is None:raise ProviderAdmissionError('invalid_api_availability_timestamp')
        from .model_roster import expand_model_catalog
        try:expanded=expand_model_catalog(self.model_catalog,self.models)
        except (ValueError,KeyError,TypeError):raise ProviderAdmissionError('invalid_api_model_catalog') from None
        object.__setattr__(self,'models',tuple(expanded['models']))
        if not isinstance(self.models, (tuple, list)) or not 1 <= len(self.models) <= 1024:
            raise ProviderAdmissionError('api_models_required')
        models, ids = [], set()
        allowed = {'id', 'label', 'is_default', 'options', 'pricing', 'context_tokens'} | MODEL_METADATA_FIELDS
        for model in self.models:
            value = {'id': model, 'label': model} if isinstance(model, str) else deepcopy(model)
            if not isinstance(value, dict) or set(value) - allowed:
                raise ProviderAdmissionError('invalid_api_model')
            _text(value.get('id'), 'model', 256)
            value.setdefault('label', value['id'])
            _text(value['label'], 'model_label', 256)
            if value['id'] in ids:
                raise ProviderAdmissionError('duplicate_api_model')
            ids.add(value['id'])
            if 'context_tokens' in value and (type(value['context_tokens']) is not int or value['context_tokens'] < 1):
                raise ProviderAdmissionError('invalid_api_context_tokens')
            for flag in ('harness_compatible','supports_streaming','restricted_access'):
                if flag in value and type(value[flag]) is not bool:
                    raise ProviderAdmissionError('invalid_api_model_metadata')
            if value.get('lifecycle','current') not in ('current','deprecated','retired'):
                raise ProviderAdmissionError('invalid_api_model_metadata')
            for key in ('group','disabled_reason','catalog_model','provider_model','snapshot_of','protocol'):
                if key in value:_text(value[key],'model_metadata',256)
            if 'supported_protocols' in value and (not isinstance(value['supported_protocols'],list)
                    or len(value['supported_protocols'])>3
                    or any(item not in ('responses','chat_completions','messages') for item in value['supported_protocols'])
                    or len(set(value['supported_protocols']))!=len(value['supported_protocols'])):
                raise ProviderAdmissionError('invalid_api_model_metadata')
            if 'chat_reasoning_efforts' in value and (not isinstance(value['chat_reasoning_efforts'],list)
                    or len(value['chat_reasoning_efforts'])>8
                    or any(not isinstance(item,str) or item not in ('none','minimal','low','medium','high','xhigh','max') for item in value['chat_reasoning_efforts'])):
                raise ProviderAdmissionError('invalid_api_model_metadata')
            if 'max_output_tokens' in value and (type(value['max_output_tokens']) is not int or not 1 <= value['max_output_tokens'] <= 1_048_576):
                raise ProviderAdmissionError('invalid_api_model_output_limit')
            if 'maximum_input_tokens' in value and (type(value['maximum_input_tokens']) is not int or not 1 <= value['maximum_input_tokens'] <= 10_000_000):
                raise ProviderAdmissionError('invalid_api_model_input_limit')
            models.append(value)
        default = self.default_model or (models[0]['id'] if len(models) == 1 else None)
        if default is not None and default not in ids:
            raise ProviderAdmissionError('invalid_api_default_model')
        for model in models:
            model['is_default'] = model['id']==default if self.default_model else model.get('is_default', model['id'] == default)
            if type(model['is_default']) is not bool:
                raise ProviderAdmissionError('invalid_api_default_model')
        if sum(model['is_default'] for model in models) > 1:
            raise ProviderAdmissionError('invalid_api_default_model')
        object.__setattr__(self, 'models', tuple(models))
        # Configuration is data, including custom gateway aliases. Validate its
        # option descriptors once, before any account or model is contacted.
        from .frontend_catalog import validate_catalog_config
        from .store import ProductError
        try:validate_catalog_config({'instances':[self.catalog_instance()]})
        except ProductError:raise ProviderAdmissionError('invalid_api_model_catalog') from None
        aliases = {}
        if not isinstance(self.model_aliases, Mapping) or set(self.model_aliases) - ids:
            raise ProviderAdmissionError('invalid_api_model_aliases')
        for name, values in self.model_aliases.items():
            aliases[name] = list(_identifiers(values, 'model_aliases'))
        from .model_roster import load_model_roster,model_descriptor
        documented=load_model_roster()['models']
        for value in models:
            physical=value.get('provider_model') or (value.get('catalog_model') if not value.get('snapshot_of') else None)
            known=model_descriptor(value['id']) or model_descriptor(physical)
            target=(model_descriptor(known.get('catalog_model')) or known
                    if known is not None and not known.get('snapshot_of') else known)
            snapshots=([item['id'] for item in documented if item.get('snapshot_of')==target['id']
                        and item.get('lifecycle')!='retired' and item.get('harness_compatible',False)]
                       if target is not None and not target.get('snapshot_of') else [])
            if known is not None:
                admitted={value['id'],known['id'],target['id'],*snapshots}
                if not set(aliases.get(value['id'],())).issubset(admitted):
                    raise ProviderAdmissionError('invalid_api_model_aliases')
            if physical and physical!=value['id']:
                aliases[value['id']]=list(dict.fromkeys([*aliases.get(value['id'],[]),physical]))
            if self.driver=='openai_responses' and snapshots:
                # Only an official moving alias admits its documented active
                # snapshots. Configuration cannot widen a pinned selection or
                # an alias tied to a known upstream target to another model.
                aliases[value['id']]=list(dict.fromkeys([*aliases.get(value['id'],[]),*snapshots]))
        object.__setattr__(self, 'model_aliases', aliases)

    def in_scope(self, user_id, workspace_id, tenant_id=None):
        return (workspace_id in self.workspace_ids
                and self.in_identity_scope(user_id, tenant_id))

    def in_identity_scope(self, user_id, tenant_id=None):
        """Immutable account/tenant ceiling, also required for delegated spaces."""
        return ((not self.user_ids or user_id in self.user_ids)
                and (not self.owner_user_id or user_id == self.owner_user_id)
                and (not self.tenant_id or tenant_id == self.tenant_id))

    def verify(self, allowed_endpoints, *, require_credential=False):
        if self.state == 'disabled':
            raise ProviderAdmissionError('api_connection_disabled')
        if self.endpoint not in allowed_endpoints:
            raise ProviderAdmissionError('api_endpoint_not_admitted')
        if self.state == 'qualification_only':
            parsed = urlsplit(self.endpoint)
            try:
                local = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                local = parsed.hostname == 'localhost'
            if not local:
                raise ProviderAdmissionError('qualification_endpoint_must_be_loopback')
        elif not self.authorization_reference:
            raise ProviderAdmissionError('api_authorization_reference_required')
        if require_credential and not self.credential_available():
            raise ProviderAdmissionError('api_credential_unavailable')

    def credential_available(self):
        """Local configuration check, never a provider/account entitlement probe."""
        value = os.environ.get(self.api_key_env)
        return (isinstance(value, str) and bool(value) and len(value) <= 16384
                and not any(character in value for character in '\r\n\0'))

    @property
    def configuration_sha256(self):
        return _digest(self.__dict__)

    def secret(self):
        value = os.environ.get(self.api_key_env)
        if not self.credential_available():
            raise ProviderAdmissionError('api_credential_unavailable',
                'La connexion API doit être configurée par votre administrateur.')
        return value

    def public(self):
        return {'connection_id': self.id, 'provider': self.driver, 'label': self.label,
                'connection_mode': 'enterprise_api', 'billing_mode': 'metered',
                'status': 'disabled' if self.state == 'disabled' else 'configured' if self.credential_available() else 'unavailable',
                'credential_status': 'configured' if self.credential_available() else 'unavailable',
                'workspace_ids': list(self.workspace_ids)}

    def catalog_instance(self):
        models = [{key: deepcopy(value) for key, value in self.protocol_model(model).items() if key != 'context_tokens'}
                  for model in self.models]
        return {'id': self.id, 'connection_id': self.id, 'driver_kind': self.driver, 'label': self.label,
                'connection_mode': 'enterprise_api', 'billing_mode': 'metered',
                'workspace_ids': list(self.workspace_ids), 'models': models}

    def protocol_model(self, model):
        """Narrow presentation/defaults to an explicitly selected protocol."""
        result=deepcopy(model)
        if self.protocol=='chat_completions' and self.protocol in result.get('supported_protocols',()):
            options=[]
            for option in result.get('options',()):
                if option['id']=='reasoning_mode':continue
                if option['id']=='reasoning_effort' and 'chat_reasoning_efforts' in result:
                    choices=[choice for choice in option['options'] if choice['value'] in result['chat_reasoning_efforts']]
                    if choices:
                        option['options']=choices
                        if option.get('default') not in {choice['value'] for choice in choices}:
                            option['default']=choices[0]['value']
                options.append(option)
            result['options']=options
        return result

    def model_availability(self, model):
        if self.available_models is None:return 'unknown'
        physical=model.get('provider_model') or (model.get('catalog_model') if not model.get('snapshot_of') else None)
        return ('available' if model['id'] in self.available_models
                or physical in self.available_models else 'unavailable')

    def profile(self, model, options):
        descriptor=next((self.protocol_model(value) for value in self.models if value['id']==model),None)
        if descriptor is None:
            raise ProviderAdmissionError('api_model_not_admitted')
        if not descriptor.get('harness_compatible',True) or descriptor.get('lifecycle')=='retired':
            raise ProviderAdmissionError(descriptor.get('disabled_reason','api_model_not_compatible'))
        if self.protocol not in descriptor.get('supported_protocols',[descriptor.get('protocol',self.protocol)]):
            raise ProviderAdmissionError('api_model_protocol_not_supported')
        if self.model_availability(descriptor)=='unavailable':
            raise ProviderAdmissionError('api_model_not_available')
        values=validate_api_options(self.driver,options,protocol=self.protocol)
        # Inline administrator descriptors remain closed when supplied. String
        # declarations retain the historical typed transport defaults.
        if descriptor.get('options'):
            from .frontend_catalog import validate_options
            from .store import ProductError
            try:values=validate_options(descriptor,values)
            except ProductError:raise ProviderAdmissionError('api_model_option_not_supported') from None
        from .model_roster import validate_model_options
        try:validate_model_options(model,values,protocol=self.protocol,
                                   catalog_model=descriptor.get('provider_model') or descriptor.get('catalog_model'))
        except (ValueError,KeyError,TypeError):raise ProviderAdmissionError('api_model_option_not_supported') from None
        limit=descriptor.get('max_output_tokens',131072)
        if values.get('max_output_tokens',1)>limit:
            raise ProviderAdmissionError('api_model_output_limit_exceeded')
        return APIProfile(self, model, values)


@dataclass(frozen=True)
class APIProfile:
    connection: APIConnection
    model: str
    model_options: Mapping = field(default_factory=dict)

    @property
    def provider(self):
        return self.connection.driver

    @property
    def model_descriptor(self):
        return next(value for value in self.connection.models if value['id']==self.model)

    @property
    def default_max_output_tokens(self):
        return min(self.connection.max_output_tokens,self.model_descriptor.get('max_output_tokens',131072))

    @property
    def configuration_sha256(self):
        return _digest({'connection': self.connection.configuration_sha256,
                        'model': self.model, 'model_options': dict(self.model_options)})

    @property
    def qualification_sha256(self):
        # Native receipts remain native. API admission is explicitly configured,
        # and never converted into a fabricated live-account qualification.
        return None
