"""Standalone gateway entry; only this process reads the upstream key.

Executed using the independently installed LiteLLM Python, not the product's
environment. Imports before credential admission use only the standard library.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys


def _discover(module,upstream_key,master_key):
    import httpx
    with httpx.Client(timeout=20,follow_redirects=False,trust_env=False) as client:
        with client.stream('GET','https://api.openai.com/v1/models',
                           headers={'Authorization':'Bearer '+upstream_key}) as response:
            if response.status_code!=200:raise ValueError('Gateway model discovery unavailable')
            content=bytearray()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content)>2_000_000:raise ValueError('Model inventory too large')
    value=json.loads(content)
    data=value.get('data') if isinstance(value,dict) else None
    if not isinstance(data,list) or len(data)>1024:raise ValueError('Invalid model inventory')
    ids=set()
    for item in data:
        model=item.get('id') if isinstance(item,dict) else None
        if (not module.model_identifier(model) or upstream_key in model or master_key in model):
            raise ValueError('Invalid model inventory')
        ids.add(model)
    return {'status':'listed_not_inference_qualified','models':sorted(ids),
            'provider':'openai','inference_requests':0}


def main(argv=None):
    import argparse
    from importlib.metadata import version
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True)
    parser.add_argument('--discover',action='store_true')
    args=parser.parse_args(argv)
    specification=importlib.util.spec_from_file_location('harness_gateway_config',Path(__file__).with_name('gateway_config.py'))
    module=importlib.util.module_from_spec(specification)
    sys.modules[specification.name]=module
    specification.loader.exec_module(module)
    result_descriptor=None
    try:
        config=module.GatewayConfig.load(args.config)
        if version('litellm')!=config.version:raise ValueError('Unqualified gateway installation')
        # Validate public routing configuration before loading any credential.
        public=module.private_file(config.proxy_config)
        module.validate_proxy_config(public)
        environment=module.isolated_environment(config.home,config.python)
        os.environ.clear();os.environ.update(environment)
        os.environ['OPENAI_API_KEY']=module.read_key(config.upstream_key_file)
        os.environ['LITELLM_MASTER_KEY']=module.read_key(config.master_key_file)
        if os.environ['OPENAI_API_KEY']==os.environ['LITELLM_MASTER_KEY']:
            raise ValueError('Gateway and upstream credentials must be distinct')
        os.chdir(config.home)
        # Keep a dedicated descriptor for our bounded public discovery result.
        # Third-party imports/logging never own stdout, including discovery.
        result_descriptor=os.dup(1) if args.discover else None
        descriptor=os.open(os.devnull,os.O_WRONLY)
        os.dup2(descriptor,1);os.dup2(descriptor,2);os.close(descriptor)
        if args.discover:
            value=_discover(module,os.environ['OPENAI_API_KEY'],os.environ['LITELLM_MASTER_KEY'])
            os.write(result_descriptor,(json.dumps(value)+'\n').encode())
            return 0
        # Third-party startup/logging must never print environment, prompts or
        # authorization data. Public usage/errors remain owned by the product.
        from litellm import run_server
        sys.argv=['litellm','--config',str(public),'--host','127.0.0.1','--port',str(config.port),'--num_workers','1']
        run_server()
        return 0
    except Exception:
        if args.discover:
            value=json.dumps({'status':'unavailable','models':None,'inference_requests':0})+'\n'
            if result_descriptor is None:print(value,end='')
            else:os.write(result_descriptor,value.encode())
        else:
            # Before redirection, this fixed message also contains no secrets.
            print('Gateway startup failed; inspect private operator configuration.',file=sys.stderr)
        return 1
    finally:
        if result_descriptor is not None:os.close(result_descriptor)


if __name__=='__main__':raise SystemExit(main())
