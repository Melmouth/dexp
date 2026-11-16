"""Configured gateway models, truthful capabilities and isolated selections."""
from dataclasses import asdict, replace
from types import SimpleNamespace

import httpx
import pytest

from harness.product.api_connections import APIConnection
from harness.product.api_transport import APITransport
from harness.product.frontend_catalog import (
    catalog_revision, model_catalog, profile_for_binding, validate_options, validate_session_selection,
)
from harness.product.native_policy import ProviderAdmissionError
from harness.product.providers import ProviderManager
from harness.product.store import ProductError
from test_frontend_catalog import manager as manager  # noqa: F401


def gateway(monkeypatch, **values):
    monkeypatch.setenv('GATEWAY_SELECTOR_KEY', 'fixture-gateway-only')
    return APIConnection(id='gateway', driver='litellm', protocol='responses',
        endpoint='http://127.0.0.1:9191/v1/responses', api_key_env='GATEWAY_SELECTOR_KEY',
        workspace_ids=('main',), state='qualification_only', allow_insecure_loopback=True,
        **values)


def test_full_configured_roster_remains_visible_with_account_and_harness_eligibility(monkeypatch):
    connection=gateway(monkeypatch, model_catalog='openai', default_model='gpt-6-luna',
                       available_models=('gpt-6-luna',), availability_checked_at='2026-11-08T17:00:00Z')
    manager=ProviderManager(api_connections=[connection], api_allowed_endpoints=[connection.endpoint])
    result=model_catalog(manager,'alice','main')
    rows={row['id']:row for row in result['instances'][0]['models']}
    assert len(rows)==len(connection.models)>100
    assert rows['gpt-6-luna']['qualified'] and rows['gpt-6-luna']['availability']=='available'
    assert rows['gpt-6-luna']['access_status']=='listed_not_inferred'
    assert not rows['gpt-6-astra']['qualified'] and rows['gpt-6-astra']['disabled_reason']=='api_model_not_available'
    assert any(not row.get('harness_compatible',True) for row in rows.values())
    assert result['defaults']['model_id']=='gpt-6-luna'
    assert 'GATEWAY_SELECTOR_KEY' not in str(result) and 'fixture-gateway-only' not in str(result)
    assert 'https://' not in str(result)  # No private endpoint or upstream credential in a selector.


def test_empty_account_roster_does_not_admit_all_declared_models(monkeypatch):
    connection=gateway(monkeypatch, models=('gpt-6-luna','gpt-6-astra'), available_models=())
    with pytest.raises(ProviderAdmissionError) as caught:connection.profile('gpt-6-luna',{})
    assert caught.value.code=='api_model_not_available'
    result=model_catalog(ProviderManager(api_connections=[connection],api_allowed_endpoints=[connection.endpoint]),'alice','main')
    assert result['defaults'] is None
    assert all(not row['qualified'] for row in result['instances'][0]['models'])


def test_manual_gateway_alias_inherits_exact_known_model_contract_and_access(monkeypatch):
    connection=gateway(monkeypatch,models=({'id':'agent','catalog_model':'gpt-6-luna','label':'Assistant métier'},),
                       available_models=('gpt-6-luna',))
    assert [row['id'] for row in connection.models]==['agent']
    model=connection.models[0]
    assert model['provider_model']=='gpt-6-luna'
    assert connection.model_availability(model)=='available'
    profile=connection.profile('agent',{'reasoning_effort':'max','reasoning_mode':'pro'})
    transport=APITransport(profile)
    try:
        payload=transport.payload([], 'Policy', [])
        assert payload['model']=='agent' and payload['reasoning']=={'effort':'max','mode':'pro'}
    finally:
        import asyncio
        asyncio.run(transport.close())
    assert connection.model_aliases['agent']==['gpt-6-luna']
    assert APIConnection(**asdict(connection))==connection


@pytest.mark.parametrize('model,options',[
    ('gpt-6-astra',{'reasoning_effort':'none'}),
    ('gpt-6.1-sol',{'reasoning_effort':'minimal'}),
    ('gpt-6-luna',{'reasoning_effort':'ultra'}),
    ('gpt-4o',{'reasoning_effort':'high'}),
    ('gpt-4o',{'reasoning_mode':'pro'}),
    ('gpt-6-luna',{'reasoning_mode':'execute-shell'}),
])
def test_inline_known_ids_cannot_invent_thinking_options(monkeypatch,model,options):
    connection=gateway(monkeypatch,models=(model,))
    with pytest.raises(ProviderAdmissionError):connection.profile(model,options)


def test_nonstreaming_pro_model_preserves_declared_transport_and_output_ceiling(monkeypatch):
    connection=gateway(monkeypatch,models=('gpt-5.5-pro','gpt-4o'),max_output_tokens=32768)
    pro=connection.profile('gpt-5.5-pro',{'reasoning_effort':'high'})
    classic=connection.profile('gpt-4o',{})
    transports=[APITransport(pro),APITransport(classic)]
    try:
        assert transports[0].payload([],'Policy',[])['stream'] is False
        assert transports[0].payload([],'Policy',[])['max_output_tokens']==32768
        assert transports[1].payload([],'Policy',[])['max_output_tokens']==16384
    finally:
        import asyncio
        async def close():
            for transport in transports:await transport.close()
        asyncio.run(close())
    with pytest.raises(ProviderAdmissionError) as caught:
        connection.profile('gpt-4o',{'max_output_tokens':32768})
    assert caught.value.code=='api_model_output_limit_exceeded'


def test_snapshot_access_is_never_inferred_from_canonical_family_access(monkeypatch):
    connection=gateway(monkeypatch,model_catalog='openai',available_models=('gpt-5.4',))
    snapshot=next(row for row in connection.models if row.get('snapshot_of')=='gpt-5.4')
    assert connection.model_availability(snapshot)=='unavailable'
    assert snapshot['id'] not in connection.model_aliases


def test_full_roster_serialization_preserves_exact_models_and_capabilities(monkeypatch):
    connection=gateway(monkeypatch,model_catalog='openai',default_model='gpt-6-luna')
    restored=APIConnection(**asdict(connection))
    assert restored==connection
    assert restored.configuration_sha256==connection.configuration_sha256


def test_old_api_presentation_subset_cannot_hide_backend_configured_models(monkeypatch):
    connection=gateway(monkeypatch,model_catalog='openai',default_model='gpt-6-luna')
    old=connection.catalog_instance()
    old['models']=[next(model for model in old['models'] if model['id']=='gpt-6-luna')]
    manager=ProviderManager(api_connections=[connection],api_allowed_endpoints=[connection.endpoint],
                            frontend_catalog={'instances':[old]})
    result=model_catalog(manager,'alice','main')
    assert len(result['instances'])==1
    assert len(result['instances'][0]['models'])==len(connection.models)


def test_api_roster_never_replaces_native_instance_or_ambiguous_mapping(monkeypatch):
    connection=gateway(monkeypatch,models=('gpt-6-luna',))
    native={**connection.catalog_instance(),'driver_kind':'codex','connection_mode':'native_subscription',
            'billing_mode':'subscription'}
    manager=ProviderManager(api_connections=[connection],frontend_catalog={'instances':[native]})
    with pytest.raises(ProductError) as collision:model_catalog(manager,'alice','main')
    assert collision.value.code=='provider_instance_conflict'
    one=connection.catalog_instance();two={**one,'id':'second-api-view'}
    manager.frontend_catalog={'instances':[one,two]}
    with pytest.raises(ProductError) as ambiguous:model_catalog(manager,'alice','main')
    assert ambiguous.value.code=='ambiguous_api_catalog_instance'


@pytest.mark.parametrize('model', ['gpt-4o','gpt-4.1','gpt-6-luna','gpt-6-sol'])
def test_explicit_legacy_chat_connection_uses_only_documented_compatible_options(monkeypatch,model):
    monkeypatch.setenv('GATEWAY_SELECTOR_KEY','fixture-gateway-only')
    connection=APIConnection(id='chat',driver='litellm',protocol='chat_completions',
        endpoint='http://127.0.0.1:9191/v1/chat/completions',api_key_env='GATEWAY_SELECTOR_KEY',
        workspace_ids=('main',),state='qualification_only',allow_insecure_loopback=True,models=(model,))
    descriptor=connection.catalog_instance()['models'][0]
    selected=connection.profile(model,{})
    if model in ('gpt-6-luna','gpt-6-sol'):
        assert selected.model_options=={'reasoning_effort':'none'}
        assert [choice['value'] for choice in descriptor['options'][0]['options']]==['none']
        with pytest.raises(ProviderAdmissionError):connection.profile(model,{'reasoning_effort':'high'})
    else:
        assert selected.model_options=={}
    with pytest.raises(ProviderAdmissionError):connection.profile(model,{'reasoning_mode':'pro'})
    assert all(option['id']!='reasoning_mode' for option in descriptor['options'])
    assert APIConnection(**asdict(connection))==connection


def test_direct_official_alias_admits_documented_snapshot_but_pinned_snapshot_stays_exact(monkeypatch):
    monkeypatch.setenv('GATEWAY_SELECTOR_KEY','fixture-gateway-only')
    connection=APIConnection(id='direct',driver='openai_responses',endpoint='https://api.openai.com/v1/responses',
        api_key_env='GATEWAY_SELECTOR_KEY',workspace_ids=('main',),models=('gpt-4.1','gpt-4.1-2025-04-14'))
    assert 'gpt-4.1-2025-04-14' in connection.model_aliases['gpt-4.1']
    assert 'gpt-4.1' not in connection.model_aliases.get('gpt-4.1-2025-04-14',())
    assert 'gpt-4o' not in connection.model_aliases['gpt-4.1']
    assert APIConnection(**asdict(connection))==connection


def test_direct_compatible_endpoint_keeps_explicit_configured_route_alias(monkeypatch):
    import asyncio
    monkeypatch.setenv('GATEWAY_SELECTOR_KEY','fixture-gateway-only')
    connection=APIConnection(id='compatible',driver='openai_responses',endpoint='https://compatible.example/v1/responses',
        api_key_env='GATEWAY_SELECTOR_KEY',workspace_ids=('main',),
        models=({'id':'agent','catalog_model':'gpt-4.1'},))
    transport=APITransport(connection.profile('agent',{}))
    try:assert transport.payload([],'Policy',[])['model']=='agent'
    finally:asyncio.run(transport.close())


@pytest.mark.parametrize('declaration,returned',[
    ('gpt-5.4-2026-03-05','gpt-5.4'),
    ('gpt-6-luna','gpt-6-astra'),
    ('gpt-6-luna','operator-invented-snapshot'),
    ({'id':'agent','catalog_model':'gpt-6-luna'},'gpt-6-astra'),
    ({'id':'agent','catalog_model':'gpt-6-luna'},'operator-other-route'),
    ({'id':'agent','catalog_model':'gpt-5.4-2026-03-05'},'gpt-5.4'),
])
def test_manual_response_alias_cannot_widen_known_model_selection(monkeypatch,declaration,returned):
    identifier=declaration if isinstance(declaration,str) else declaration['id']
    with pytest.raises(ProviderAdmissionError) as rejected:
        gateway(monkeypatch,models=(declaration,),model_aliases={identifier:[returned]})
    assert rejected.value.code=='invalid_api_model_aliases'


def test_manual_response_alias_keeps_documented_snapshot_and_unknown_gateway_contract(monkeypatch):
    documented=gateway(monkeypatch,models=('gpt-4.1',),
                       model_aliases={'gpt-4.1':['gpt-4.1-2025-04-14']})
    assert documented.model_aliases['gpt-4.1']==['gpt-4.1-2025-04-14']
    unknown=gateway(monkeypatch,models=('client-route',),
                    model_aliases={'client-route':['operator-declared-model']})
    assert unknown.model_aliases['client-route']==['operator-declared-model']
    assert APIConnection(**asdict(documented))==documented


def test_documented_mobile_alias_and_full_direct_roster_roundtrip_preserve_closed_targets(monkeypatch):
    monkeypatch.setenv('GATEWAY_SELECTOR_KEY','fixture-gateway-only')
    connection=APIConnection(id='direct',driver='openai_responses',endpoint='https://api.openai.com/v1/responses',
        api_key_env='GATEWAY_SELECTOR_KEY',workspace_ids=('main',),model_catalog='openai')
    assert connection.model_aliases['gpt-5.6']==['gpt-5.6-sol']
    assert APIConnection(**asdict(connection))==connection


@pytest.mark.parametrize('model',['gpt-6-astra','gpt-6.1-sol','gpt-6.1-terra'])
def test_incompatible_chat_protocol_has_priority_over_option_diagnostics(monkeypatch,model):
    connection=APIConnection(id='chat',driver='litellm',protocol='chat_completions',
        endpoint='http://127.0.0.1:9191/v1/chat/completions',api_key_env='GATEWAY_SELECTOR_KEY',
        workspace_ids=('main',),state='qualification_only',allow_insecure_loopback=True,models=(model,))
    with pytest.raises(ProviderAdmissionError) as rejected:
        connection.profile(model,{'reasoning_mode':'standard'})
    assert rejected.value.code=='api_model_protocol_not_supported'


def test_conditional_options_resolve_transitive_defaults_and_reject_cycles(monkeypatch):
    def option(name,default,dependency=None):
        return {'id':name,'label':name,'type':'select','default':default,
                'options':[{'value':value,'label':value} for value in ('on','off')],
                **({'available_when':dependency} if dependency else {})}
    # Reverse dependency order catches one-pass pruning: C disappears only
    # after A was removed because B is off.
    descriptors=[option('c','on',{'a':['on']}),option('a','on',{'b':['on']}),option('b','off')]
    model={'id':'custom','options':descriptors}
    assert validate_options(model,{})=={'b':'off'}
    assert validate_options(model,{'b':'on'})=={'c':'on','a':'on','b':'on'}
    with pytest.raises(ProductError) as caught:validate_options(model,{'c':'on'})
    assert caught.value.code=='model_option_not_applicable'
    with pytest.raises(ProviderAdmissionError):
        gateway(monkeypatch,models=({'id':'custom','options':[
            option('a','on',{'b':['on']}),option('b','on',{'a':['on']})]},))


def test_adding_or_revoking_api_connection_does_not_revoke_unrelated_native_binding(manager,monkeypatch):
    legacy=validate_session_selection(manager,SimpleNamespace(id='main'),SimpleNamespace(user_id='alice'),
                                      provider_instance_id='enterprise',account_id='personal')
    old_revision=catalog_revision(manager)
    scoped={**legacy};legacy.pop('instance_revision')  # Actual 0.6 persisted selection format.
    manager.api_connections={'gateway':gateway(monkeypatch,models=('gpt-6-luna',))}
    assert catalog_revision(manager)!=old_revision
    for selected in (legacy,scoped):
        assert profile_for_binding(manager,{'provider':'codex','selection':selected}).model=='model-b'
    with pytest.raises(ProductError) as stale:
        validate_session_selection(manager,SimpleNamespace(id='main'),SimpleNamespace(user_id='alice'),
            provider_instance_id='enterprise',account_id='personal',catalog_revision=old_revision)
    assert stale.value.code=='catalog_revision_conflict'
    manager.api_connections={}
    assert profile_for_binding(manager,{'provider':'codex','selection':scoped}).model=='model-b'
    manager.profiles['codex']=replace(manager.profiles['codex'],version='unreviewed')
    with pytest.raises(ProductError):profile_for_binding(manager,{'provider':'codex','selection':scoped})


def test_conditional_defaults_do_not_send_incompatible_sampler_options(monkeypatch):
    effort={'id':'reasoning_effort','label':'Effort','role':'reasoning','type':'select','default':'medium',
            'options':[{'value':value,'label':value} for value in ('none','medium')]}
    temperature={'id':'temperature','label':'Température','type':'number','min':0,'max':1,'step':.1,
                 'default':.2,'available_when':{'reasoning_effort':['none']}}
    connection=gateway(monkeypatch,models=({'id':'custom','options':[effort,temperature]},))
    model=connection.models[0]
    assert validate_options(model,{})=={'reasoning_effort':'medium'}
    assert validate_options(model,{'reasoning_effort':'none'})=={'reasoning_effort':'none','temperature':.2}
    with pytest.raises(ProductError) as rejected:validate_options(model,{'temperature':.5})
    assert rejected.value.code=='model_option_not_applicable'
    with pytest.raises(ProviderAdmissionError):connection.profile('custom',{'temperature':.5})


def test_nonstreaming_json_response_keeps_function_calls_without_fabricated_deltas(monkeypatch):
    import asyncio
    received=[]
    async def scenario():
        connection=gateway(monkeypatch,models=('gpt-5.5-pro',))
        def reply(request):
            received.append(__import__('json').loads(request.content))
            return httpx.Response(200,json={'id':'pro-response','model':'gpt-5.5-pro','status':'completed',
                'output':[{'type':'function_call','call_id':'one','name':'describe_schema','arguments':'{"db":"main"}'}],
                'usage':{'input_tokens':5,'output_tokens':7}})
        adapter=APITransport(connection.profile('gpt-5.5-pro',{}),http_transport=httpx.MockTransport(reply))
        deltas=[]
        async def delta(text):deltas.append(text)
        try:
            turn=await adapter.turn([],'Policy',[],delta)
            assert turn.calls[0].name=='describe_schema' and turn.calls[0].arguments=={'db':'main'}
            assert turn.usage=={'input_tokens':5,'output_tokens':7} and deltas==[]
        finally:await adapter.close()
    asyncio.run(scenario())
    assert received[0]['stream'] is False
