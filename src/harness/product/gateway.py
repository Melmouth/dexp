"""Explicit operator preparation/launch of an optional LiteLLM gateway."""
from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import secrets
import subprocess

from .gateway_config import GatewayConfig,isolated_environment,model_identifier,private_file


def _write_private(path,value):
    descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(descriptor,'w') as stream:
        stream.write(json.dumps(value,indent=2,ensure_ascii=False)+'\n')


def prepare_gateway(provider_file,connection_id,*,python,output,upstream_key_file,master_key_file=None):
    from .api_connections import APIConnection
    document=json.loads(private_file(provider_file).read_text())
    values=[entry for entry in document.get('api_connections',[]) if entry.get('id')==connection_id]
    if len(values)!=1:raise ValueError('Select exactly one declared gateway connection')
    connection=APIConnection(**values[0])
    from urllib.parse import urlsplit
    endpoint=urlsplit(connection.endpoint)
    if (connection.driver!='litellm' or endpoint.scheme!='http' or endpoint.hostname!='127.0.0.1'
            or endpoint.path!='/v1/responses' or connection.protocol!='responses' or endpoint.port is None):
        raise ValueError('The optional local OpenAI gateway requires an explicit loopback Responses endpoint')
    output=Path(output).absolute()
    if output.exists():raise ValueError('Gateway preparation requires a new private directory')
    if any(p.is_symlink() for p in (output,*output.parents)):raise ValueError('Aliased gateway directory')
    master=Path(master_key_file).absolute() if master_key_file else output/'master.key'
    if master_key_file:
        private_file(master,maximum=16384)
    models=[]
    for value in connection.models:
        if value.get('harness_compatible') is False:
            continue
        upstream=value.get('provider_model',value['id'])
        if not model_identifier(value['id']) or not model_identifier(upstream):
            raise ValueError('The optional OpenAI gateway requires explicit upstream model identifiers')
        models.append({'model_name':value['id'],'litellm_params':{
            'model':'openai/'+upstream,'api_key':'os.environ/OPENAI_API_KEY'},'model_info':{'mode':'responses'}})
    if not models:raise ValueError('At least one compatible conversation model is required')
    public={'model_list':models,'general_settings':{'master_key':'os.environ/LITELLM_MASTER_KEY',
             'background_health_checks':False},'router_settings':{'num_retries':0,'timeout':connection.timeout_seconds},
            'litellm_settings':{'telemetry':False,'num_retries':0,'request_timeout':connection.timeout_seconds,
                               'drop_params':False,'set_verbose':False,'success_callback':[],'failure_callback':[]}}
    proxy=output/'litellm.json'
    config=GatewayConfig(str(Path(python).absolute()),str(proxy),str(master),
                         str(Path(upstream_key_file).absolute()),str(output/'home'),port=endpoint.port)
    path=output/'gateway.json'
    output.mkdir(mode=0o700,parents=True)
    created=[]
    try:
        if master_key_file is None:
            descriptor=os.open(master,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(descriptor,'w') as stream:stream.write(secrets.token_urlsafe(48)+'\n')
            created.append(master)
        _write_private(proxy,public);created.append(proxy)
        _write_private(path,asdict(config));created.append(path)
    except BaseException:
        for artifact in reversed(created):artifact.unlink(missing_ok=True)
        try:output.rmdir()
        except OSError:pass
        raise
    return {'status':'prepared_not_started','config':str(path),'connection_id':connection.id,
            'declared_models':len(models),'master_key_file':str(master),'upstream_key_loaded':False,
            'inference_requests':0}


def gateway_command(path,*,discover=False):
    config=GatewayConfig.load(path)
    return [config.python,'-I',str(Path(__file__).with_name('gateway_worker.py')),
            '--config',str(Path(path).absolute()),*(['--discover'] if discover else [])]


def launch_gateway(path):
    config=GatewayConfig.load(path)
    command=gateway_command(path)
    # The caller never loads the OpenAI key. The replacement gateway process
    # admits its private files and key after constructing its own environment.
    os.execve(config.python,command,isolated_environment(config.home,config.python))


def discover_gateway_models(path):
    config=GatewayConfig.load(path)
    result=subprocess.run(gateway_command(path,discover=True),
        env=isolated_environment(config.home,config.python),capture_output=True,text=True,timeout=30)
    if result.returncode or len(result.stdout)>2_000_000:
        raise ValueError('Gateway model discovery unavailable')
    value=json.loads(result.stdout)
    if (not isinstance(value,dict) or set(value)!={'status','models','provider','inference_requests'}
            or value['status']!='listed_not_inference_qualified' or value['provider']!='openai'
            or type(value['inference_requests']) is not int or value['inference_requests']!=0
            or not isinstance(value['models'],list) or len(value['models'])>1024
            or any(not model_identifier(model) for model in value['models'])
            or len(value['models'])!=len(set(value['models']))):
        raise ValueError('Invalid gateway discovery result')
    return value
