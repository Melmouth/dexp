"""Administrator-owned model catalogue, independent of native CLI inventories.

Descriptors are presentation data. Admission always verifies an exact binary,
model and option receipt again, without inferring account entitlements.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import re

from .store import ProductError
from .native_policy import ProviderAdmissionError
from .api_connections import API_DRIVERS, MODEL_METADATA_FIELDS


def _fail(code='invalid_model_catalog', status=400):
    raise ProductError(code, 'Cette sélection de moteur doit être configurée et qualifiée.', status)


def _text(value, maximum=256):
    return isinstance(value, str) and 0 < len(value) <= maximum and not any(ord(c) < 32 for c in value)


def _scalar(value):
    return (type(value) in (str, bool, int, float) and (not isinstance(value, float) or math.isfinite(value))
            and (not isinstance(value,str) or len(value)<=256 and not any(ord(c)<32 for c in value)))


def validate_catalog_config(document):
    if document is None:
        return None
    if not isinstance(document, dict) or set(document) - {'instances', 'defaults'}:
        _fail()
    instances = document.get('instances')
    if not isinstance(instances, list) or len(instances) > 64:
        _fail()
    seen = set()
    for instance in instances:
        if (not isinstance(instance, dict) or set(instance) - {'id','driver_kind','label','connection_mode','billing_mode','models','workspace_ids','account_ids','connection_id'}
                or not all(_text(instance.get(k),128) for k in ('id','driver_kind','label')) or instance['id'] in seen
                or instance.get('connection_mode') not in ('native_subscription','enterprise_api','external')
                or instance.get('billing_mode') not in ('subscription','metered','external','unknown')):
            _fail()
        if 'connection_id' in instance and not _text(instance['connection_id'], 128):
            _fail()
        seen.add(instance['id'])
        for scope in ('workspace_ids','account_ids'):
            if scope in instance and (not isinstance(instance[scope],list) or len(instance[scope])>256
                    or any(not _text(value,128) for value in instance[scope]) or len(set(instance[scope]))!=len(instance[scope])):
                _fail()
        models = instance.get('models')
        if not isinstance(models, list) or not 1 <= len(models) <= 1024:
            _fail()
        if sum(isinstance(model, dict) and model.get('is_default') is True for model in models) > 1:
            _fail('ambiguous_model_default')
        model_ids = set()
        for model in models:
            if (not isinstance(model, dict) or set(model) - ({'id','label','is_default','options','qualified_selections','pricing'} | MODEL_METADATA_FIELDS)
                    or not _text(model.get('id')) or not _text(model.get('label')) or model['id'] in model_ids
                    or type(model.get('is_default',False)) is not bool):
                _fail()
            model_ids.add(model['id'])
            for flag in ('harness_compatible','supports_streaming','restricted_access'):
                if flag in model and type(model[flag]) is not bool:_fail()
            if model.get('lifecycle','current') not in ('current','deprecated','retired'):_fail()
            for key in ('group','disabled_reason','catalog_model','provider_model','snapshot_of','protocol'):
                if key in model and not _text(model[key]):_fail()
            if 'supported_protocols' in model and (not isinstance(model['supported_protocols'],list)
                    or len(model['supported_protocols'])>3
                    or any(item not in ('responses','chat_completions','messages') for item in model['supported_protocols'])):_fail()
            if 'chat_reasoning_efforts' in model and (not isinstance(model['chat_reasoning_efforts'],list)
                    or len(model['chat_reasoning_efforts'])>8
                    or any(not isinstance(item,str) or item not in ('none','minimal','low','medium','high','xhigh','max') for item in model['chat_reasoning_efforts'])):_fail()
            if 'max_output_tokens' in model and (type(model['max_output_tokens']) is not int or not 1 <= model['max_output_tokens'] <= 1_048_576):_fail()
            if 'maximum_input_tokens' in model and (type(model['maximum_input_tokens']) is not int or not 1 <= model['maximum_input_tokens'] <= 10_000_000):_fail()
            descriptors = model.get('options',[])
            if not isinstance(descriptors,list) or len(descriptors) > 16:
                _fail()
            keys = set()
            for option in descriptors:
                if (not isinstance(option,dict) or set(option) - {'id','label','type','role','options','default','min','max','step','available_when'}
                        or not _text(option.get('id'),64) or not re.fullmatch(r'[a-z][a-z0-9_]*',option['id'])
                        or option['id'] in keys or not _text(option.get('label'))
                        or option.get('type') not in ('select','number','boolean') or option.get('role') not in (None,'reasoning','reasoning_mode')):
                    _fail()
                keys.add(option['id'])
                if option['type'] == 'select':
                    choices = option.get('options')
                    if (not isinstance(choices,list) or not 1 <= len(choices) <= 32
                            or any(not isinstance(c,dict) or set(c)!={'value','label'} or not _scalar(c['value']) or not _text(c['label']) for c in choices)
                            or len({json.dumps(c['value']) for c in choices}) != len(choices)):
                        _fail()
                if option['type'] == 'number' and (not all(type(option.get(k)) in (int,float) and math.isfinite(option[k]) for k in ('min','max','step'))
                      or option['min'] > option['max'] or option['step'] <= 0):
                    _fail()
            by_id={option['id']:option for option in descriptors}
            for option in descriptors:
                when=option.get('available_when')
                if when is None:continue
                if (not isinstance(when,dict) or not when or option['id'] in when
                        or set(when)-set(by_id) or any(not isinstance(values,list) or not values or len(values)>32
                            or any(not _scalar(value) for value in values) for values in when.values())):
                    _fail()
                for key,values in when.items():
                    dependency=by_id[key]
                    if dependency['type']!='select' or any(not any(type(value) is type(choice['value']) and value==choice['value']
                            for choice in dependency['options']) for value in values):_fail()
            def visit(key,active=()):
                if key in active:_fail('cyclic_model_option_condition')
                for dependency in by_id[key].get('available_when',{}):visit(dependency,(*active,key))
            for key in by_id:visit(key)
            receipts=model.get('qualified_selections',[])
            if not isinstance(receipts,list) or len(receipts)>128:
                _fail()
            validate_options(model,{})
            for receipt in receipts:
                if (not isinstance(receipt,dict) or set(receipt)!={'model_options','qualification','qualification_sha256'}
                        or not isinstance(receipt['model_options'],dict) or not _text(receipt['qualification'],4096)
                        or not isinstance(receipt['qualification_sha256'],str) or not re.fullmatch('[a-f0-9]{64}',receipt['qualification_sha256'])):
                    _fail()
                validate_options(model,receipt['model_options'],defaults=False)
            pricing = model.get('pricing')
            if pricing is not None:
                if (not isinstance(pricing,dict) or set(pricing) - {'revision','currency','input_per_million','output_per_million','cached_input_per_million'}
                        or not _text(pricing.get('revision'),128) or not isinstance(pricing.get('currency'),str)
                        or not re.fullmatch('[A-Z]{3}',pricing['currency'])
                        or any(type(v) not in (int,float) or not math.isfinite(v) or v < 0 for k,v in pricing.items() if k.endswith('_per_million'))
                        or not all(k in pricing for k in ('input_per_million','output_per_million'))):
                    _fail()
    defaults = document.get('defaults')
    if defaults is not None and (not isinstance(defaults,dict) or set(defaults)!={'provider_instance_id','model_id','model_options'}):
        _fail()
    if defaults is not None:
        i=next((i for i in instances if i['id']==defaults['provider_instance_id']),None)
        m=next((m for m in i['models'] if m['id']==defaults['model_id']),None) if i else None
        if m is None:
            _fail()
        validate_options(m,defaults['model_options'])
    return json.loads(json.dumps(document,allow_nan=False))


def validate_options(model, values, *, defaults=True):
    if not isinstance(values,dict) or len(values)>16:
        _fail('invalid_model_options')
    descriptors = {item['id']:item for item in model.get('options',[])}
    if set(values)-set(descriptors):
        _fail('unknown_model_option')
    result = {k:d['default'] for k,d in descriptors.items() if defaults and 'default' in d}
    result.update(values)
    # Inactive defaults are configuration conveniences, never transmitted to a
    # model. Explicit incompatible options are rejected rather than discarded.
    while True:
        inactive=[key for key in result if any(
            not any(type(result.get(name)) is type(value) and result.get(name)==value for value in choices)
            for name,choices in descriptors[key].get('available_when',{}).items())]
        if not inactive:break
        if set(inactive)&set(values):_fail('model_option_not_applicable')
        for key in inactive:result.pop(key)
    for key,value in result.items():
        d=descriptors[key]
        if not _scalar(value):
            _fail('invalid_model_options')
        if d['type']=='select' and not any(type(value) is type(c['value']) and value==c['value'] for c in d['options']):
            _fail('invalid_model_options')
        if d['type']=='boolean' and type(value) is not bool:
            _fail('invalid_model_options')
        if d['type']=='number' and (type(value) not in (int,float) or not d['min']<=value<=d['max'] or abs((value-d['min'])/d['step']-round((value-d['min'])/d['step']))>1e-8):
            _fail('invalid_model_options')
    return result


def _configuration(manager):
    configured=getattr(manager,'frontend_catalog',None)
    if configured is not None:
        result=json.loads(json.dumps(configured))
    else:
        result={'instances': []}
        for name,profile in getattr(manager,'profiles',{}).items():
            descriptors=[{'id':key,'label':'Effort de raisonnement','type':'select','role':'reasoning',
                          'options':[{'value':value,'label':value}],'default':value}
                         for key,value in dict(getattr(profile,'model_options',{})).items()]
            result['instances'].append({'id':name,'driver_kind':name,'label':name.title(),
                              'connection_mode':'native_subscription','billing_mode':'subscription',
                              'models':[{'id':profile.model,'label':profile.model,'is_default':True,'options':descriptors}]})
    for connection in getattr(manager,'api_connections',{}).values():
        matches=[(index,instance) for index,instance in enumerate(result['instances'])
                 if instance['id']==connection.id or instance.get('connection_id')==connection.id]
        if len(matches)>1:_fail('ambiguous_api_catalog_instance',409)
        authoritative=connection.catalog_instance()
        if matches:
            index,instance=matches[0]
            if (instance['connection_mode']!='enterprise_api' or instance['driver_kind']!=connection.driver
                    or instance.get('connection_id',instance['id'])!=connection.id):
                _fail('provider_instance_conflict',409)
            # Old presentation-only subsets must not hide newly configured
            # backend models. Access remains owned by APIConnection scopes.
            authoritative['id']=instance['id']
            result['instances'][index]=authoritative
        else:
            result['instances'].append(authoritative)
    return validate_catalog_config(result)


def catalog_revision(manager):
    profiles={name:{'model':p.model,'binary':p.executable_sha256,'version':p.version,
                    'qualification':p.qualification_sha256,'catalog':p.catalog_sha256,'state':p.state}
              for name,p in getattr(manager,'profiles',{}).items()}
    api={key: connection.configuration_sha256 for key, connection in getattr(manager,'api_connections',{}).items()}
    return hashlib.sha256(json.dumps([_configuration(manager),profiles,api],sort_keys=True,separators=(',',':')).encode()).hexdigest()


def instance_revision(manager, instance):
    """A new connection cannot revoke an unrelated native model selection."""
    profile=getattr(manager,'profiles',{}).get(instance['driver_kind'])
    native=({'model':profile.model,'binary':profile.executable_sha256,'version':profile.version,
             'qualification':profile.qualification_sha256,'catalog':profile.catalog_sha256,'state':profile.state}
            if profile is not None and instance['connection_mode']=='native_subscription' else None)
    connection=getattr(manager,'api_connections',{}).get(instance.get('connection_id',instance['id']))
    content=[instance,native,connection.configuration_sha256 if connection is not None else None]
    return hashlib.sha256(json.dumps(content,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _legacy_native_revision(manager):
    # The 0.6 native demo has no instance fingerprint. Its exact old native-only
    # catalogue can still be recomputed after the first API connection is added.
    from types import SimpleNamespace
    configured=getattr(manager,'frontend_catalog',None)
    if configured is not None:
        configured=json.loads(json.dumps(configured))
        configured['instances']=[item for item in configured['instances'] if item['connection_mode']=='native_subscription']
        default=configured.get('defaults')
        if default and default['provider_instance_id'] not in {item['id'] for item in configured['instances']}:
            configured.pop('defaults',None)
    native=SimpleNamespace(profiles=getattr(manager,'profiles',{}),frontend_catalog=configured,api_connections={})
    return catalog_revision(native)


def _in_scope(manager,instance,user_id,workspace_id,account_id=None):
    if instance.get('connection_mode') == 'enterprise_api' and instance['driver_kind'] in API_DRIVERS:
        connection=getattr(manager,'api_connections',{}).get(instance.get('connection_id',instance['id']))
        if connection is None or user_id is None or workspace_id is None:
            return False
        return manager._connection_in_scope(connection,user_id,workspace_id)
    if workspace_id is not None and 'workspace_ids' in instance and workspace_id not in instance['workspace_ids']:
        return False
    if 'account_ids' not in instance or user_id is None:
        return True
    if account_id is not None:
        return account_id in instance['account_ids']
    return any(a.user_id==user_id and a.workspace_id==workspace_id and a.provider==instance['driver_kind']
               and a.account_id in instance['account_ids'] for a in getattr(manager,'accounts',[]))


def selected_profile(manager, instance, model, options):
    if instance['connection_mode']=='enterprise_api':
        if instance['driver_kind'] not in API_DRIVERS:
            _fail('driver_not_integrated',503)
        connection=getattr(manager,'api_connections',{}).get(instance.get('connection_id',instance['id']))
        if connection is None or connection.driver!=instance['driver_kind']:
            _fail('api_connection_unavailable',503)
        profile=connection.profile(model['id'],options)
        connection.verify(manager.api_allowed_endpoints, require_credential=True)
        return profile
    profile=getattr(manager,'profiles',{}).get(instance['driver_kind'])
    if profile is None or instance['connection_mode']!='native_subscription':
        _fail('driver_not_integrated',503)
    # Native adapters accept only explicitly implemented option mappings.
    supported={'codex':{'reasoning_effort'},'claude':{'effort'}}.get(instance['driver_kind'],set())
    if set(options)-supported:
        _fail('native_option_not_integrated',503)
    if model['id']==profile.model and options==dict(getattr(profile,'model_options',{})):
        result=profile
    else:
        receipt=next((r for r in model.get('qualified_selections',[]) if r['model_options']==options),None)
        if receipt is None:
            _fail('selection_not_qualified',409)
        result=replace(profile,model=model['id'],model_options=options,
                       qualification=Path(receipt['qualification']),qualification_sha256=receipt['qualification_sha256'])
    manager._verify_profile(result)
    return result


def model_catalog(manager, user_id, workspace_id):
    configuration=_configuration(manager)
    items=[]
    for instance in configuration['instances']:
        if not _in_scope(manager,instance,user_id,workspace_id):
            continue
        models=[]
        for model in instance['models']:
            public={k:v for k,v in model.items() if k in {'id','label','is_default','options','group','lifecycle','harness_compatible','supports_streaming','restricted_access'}}
            public.setdefault('options',[])
            try:
                options=validate_options(model,{})
                selected_profile(manager,instance,model,options)
                public.update(qualified=True,access_status='not_verified')
            except (ProductError,ProviderAdmissionError,ValueError,OSError) as error:
                public.update(qualified=False,access_status='not_verified',disabled_reason=getattr(error,'code','selection_not_qualified'))
            connection=getattr(manager,'api_connections',{}).get(instance.get('connection_id',instance['id'])) if instance['connection_mode']=='enterprise_api' else None
            if connection is not None:
                public['availability']=connection.model_availability(model)
                public['access_status']='listed_not_inferred' if public['availability']=='available' else 'not_verified'
                if connection.availability_checked_at:public['availability_checked_at']=connection.availability_checked_at
            models.append(public)
        enabled=any(m['qualified'] for m in models)
        reason=None if enabled else 'selection_not_qualified'
        if not enabled and instance['connection_mode']=='enterprise_api':
            compatible=[model for model in models if model.get('harness_compatible',True)
                        and model.get('lifecycle')!='retired']
            reasons={model.get('disabled_reason') for model in compatible}
            if len(reasons)==1:reason=next(iter(reasons)) or reason
        items.append({k:instance[k] for k in ('id','driver_kind','label','connection_mode','billing_mode','connection_id') if k in instance} |
                     {'status':'ready' if enabled else 'unavailable','reason':reason,'models':models})
    defaults=configuration.get('defaults')
    if defaults and not any(i['id']==defaults['provider_instance_id'] for i in items):
        defaults=None
    if defaults is None:
        candidate=next(((i,m) for i in items for m in i['models'] if m['qualified'] and m.get('is_default')),None)
        if candidate:
            i,m=candidate
            defaults={'provider_instance_id':i['id'],'model_id':m['id'],'model_options':validate_options(m,{})}
    return {'presentation_version':2,'catalog_revision':catalog_revision(manager),'instances':items,'defaults':defaults}


def validate_session_selection(providers, workspace, user, *, provider=None, account_id=None,
                               provider_instance_id=None,model_id=None,model_options=None,catalog_revision=None,
                               connection_id=None):
    # Existing trusted test doubles/legacy manager retain their original admission.
    if not hasattr(providers,'profiles') and all(v is None for v in (provider_instance_id,model_id,model_options,catalog_revision)):
        return None
    revision=globals()['catalog_revision'](providers)
    if catalog_revision is not None and catalog_revision!=revision:
        _fail('catalog_revision_conflict',409)
    configuration=_configuration(providers)
    candidates=[i for i in configuration['instances'] if _in_scope(
        providers,i,getattr(user,'user_id',None),getattr(workspace,'id',None),account_id)]
    if connection_id is not None:
        candidates=[i for i in candidates if i.get('connection_id',i['id'])==connection_id
                    and i['connection_mode']=='enterprise_api']
    administered_default=None
    if provider_instance_id is not None:
        instance=next((i for i in candidates if i['id']==provider_instance_id),None)
    else:
        # API1 callers name the driver; presentation2 instance IDs are opaque.
        # Only an explicit administrator default or an unambiguous instance may
        # resolve that old request. Never pick the first matching instance.
        candidates=[i for i in candidates if provider is None or i['driver_kind']==provider]
        default=configuration.get('defaults')
        instance=next((i for i in candidates if default and i['id']==default['provider_instance_id']),None)
        if instance is not None:
            administered_default=default
        elif len(candidates)==1:
            instance=candidates[0]
        elif len(candidates)>1:
            _fail('provider_instance_ambiguous',409)
        else:
            instance=None
    if instance is None:
        _fail('provider_instance_unavailable',503)
    if provider is not None and provider!=instance['driver_kind']:
        _fail('provider_selection_conflict')
    if administered_default is not None and model_id is None and model_options is None:
        model_id=administered_default['model_id']
        model_options=administered_default['model_options']
    model=next((m for m in instance['models'] if m['id']==model_id),None) if model_id else next((m for m in instance['models'] if m.get('is_default')),None)
    if model is None and model_id is None and len(instance['models'])==1:
        model=instance['models'][0]
    if model is None:
        _fail('model_unavailable',503)
    values=validate_options(model,{} if model_options is None else model_options)
    try:
        profile=selected_profile(providers,instance,model,values)
    except ProductError:
        raise
    except (ProviderAdmissionError,ValueError,OSError) as error:
        _fail(getattr(error,'code','selection_not_qualified'),503)
    requested={'provider_instance_id':instance['id'],'model_id':model['id'],'model_options':values,'catalog_revision':revision}
    result={**requested,'driver_kind':instance['driver_kind'],'qualification_sha256':profile.qualification_sha256,
            'instance_revision':instance_revision(providers,instance),
            'requested':dict(requested),'effective':{**requested,'status':'submitted_not_confirmed'}}
    if instance['connection_mode']=='enterprise_api':
        if account_id:
            _fail('api_native_account_conflict')
        result.update(connection_id=profile.connection.id, connection_mode='enterprise_api',
                      configuration_sha256=profile.configuration_sha256,
                      admission_scope='configured_transport_not_live_account_qualification')
    elif connection_id is not None:
        _fail('provider_selection_conflict')
    if 'pricing' in model:
        result['pricing']=model['pricing']
    return result


def profile_for_binding(manager,binding):
    selection=binding.get('selection')
    if not selection:
        return manager.profiles.get(binding['provider'])
    configuration=_configuration(manager)
    instance=next((i for i in configuration['instances'] if i['id']==selection.get('provider_instance_id')),None)
    if instance is None or instance['driver_kind']!=binding['provider']:
        _fail('provider_selection_conflict',409)
    scoped=selection.get('instance_revision')
    if scoped is not None:
        if scoped!=instance_revision(manager,instance):_fail('catalog_revision_conflict',409)
    elif selection.get('catalog_revision')!=catalog_revision(manager):
        if (instance['connection_mode']!='native_subscription'
                or selection.get('catalog_revision')!=_legacy_native_revision(manager)):
            _fail('catalog_revision_conflict',409)
    if not _in_scope(manager,instance,binding.get('user_id'),binding.get('workspace_id'),binding.get('account_id')):
        _fail('provider_instance_unavailable',403)
    model=next((m for m in instance['models'] if m['id']==selection.get('model_id')),None)
    if model is None:
        _fail('model_unavailable',409)
    options=validate_options(model,selection.get('model_options',{}))
    result=selected_profile(manager,instance,model,options)
    if instance['connection_mode']=='enterprise_api':
        if (binding.get('connection_id')!=result.connection.id
                or selection.get('connection_id')!=result.connection.id
                or selection.get('configuration_sha256')!=result.configuration_sha256):
            _fail('api_connection_configuration_changed',409)
        return result
    if result.qualification_sha256!=selection.get('qualification_sha256'):
        _fail('selection_qualification_changed',409)
    return result
