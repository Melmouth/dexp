"""Operator configuration for an optional, independently installed gateway.

No upstream credential is loaded by the backend or this configuration reader.
The standalone gateway process owns the explicit key files and environment.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat

LITELLM_VERSION = '1.108.3'
LITELLM_WHEEL_SHA256 = '4ac55c4a80be5b131659b1f42487de96fed69c6717745953c74fede1d6a5113c'


def private_file(path, *, maximum=2_000_000):
    path=Path(path).absolute()
    info=path.lstat()
    if (path.resolve(strict=True)!=path or not stat.S_ISREG(info.st_mode)
            or info.st_uid!=os.getuid() or info.st_mode & 0o077 or info.st_size>maximum):
        raise ValueError('A private regular operator file is required')
    return path


def read_key(path):
    path=private_file(path,maximum=16384)
    descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(descriptor,'r') as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode & 0o077 or info.st_size>16384):
            raise ValueError('A private regular operator file is required')
        value=stream.read(16385).strip()
    if not value or any(ord(c)<33 or ord(c)>126 for c in value):
        raise ValueError('Invalid gateway credential file')
    return value


@dataclass(frozen=True)
class GatewayConfig:
    python: str
    proxy_config: str
    master_key_file: str
    upstream_key_file: str
    home: str
    port: int = 18781
    version: str = LITELLM_VERSION
    schema_version: int = 1

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version!=1 or self.version!=LITELLM_VERSION:
            raise ValueError('Unqualified gateway version')
        if type(self.port) is not int or not 1024<=self.port<=65535:
            raise ValueError('Invalid gateway port')
        for name in ('python','proxy_config','master_key_file','upstream_key_file','home'):
            value=getattr(self,name)
            if (not isinstance(value,str) or not Path(value).is_absolute()
                    or any(ord(c)<32 for c in value) or '..' in Path(value).parts):
                raise ValueError('Gateway paths must be explicit absolute operator paths')
        if self.master_key_file==self.upstream_key_file:
            raise ValueError('Gateway and upstream credentials must be distinct')

    @classmethod
    def load(cls,path):
        value=json.loads(private_file(path).read_text())
        if not isinstance(value,dict) or set(value)-set(cls.__dataclass_fields__):
            raise ValueError('Invalid gateway configuration')
        return cls(**value)


def isolated_environment(home,python):
    """No operator/source/native/provider credentials are inherited."""
    home=Path(home)
    if any(path.is_symlink() for path in (home,*home.parents)):
        raise ValueError('Gateway home cannot contain symlinks')
    home.mkdir(parents=True,exist_ok=True,mode=0o700)
    info=home.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
        raise ValueError('Gateway home must be private')
    return {'PATH':str(Path(python).parent)+os.pathsep+'/usr/bin'+os.pathsep+'/bin',
            'HOME':str(home),'LANG':'C.UTF-8','PYTHONNOUSERSITE':'1',
            'LITELLM_LOCAL_MODEL_COST_MAP':'True','LITELLM_MODE':'PRODUCTION',
            'LITELLM_TELEMETRY_DISABLED':'True','DO_NOT_TRACK':'1'}


def model_identifier(value):
    return isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}',value) is not None


def validate_proxy_config(path):
    """Admit only the optional helper's bounded, secret-free OpenAI routing."""
    value=json.loads(private_file(path).read_text())
    if not isinstance(value,dict) or set(value)!={'model_list','general_settings','router_settings','litellm_settings'}:
        raise ValueError('Invalid optional gateway routing configuration')
    if value['general_settings']!={'master_key':'os.environ/LITELLM_MASTER_KEY','background_health_checks':False}:
        raise ValueError('Invalid optional gateway authentication configuration')
    router=value['router_settings']
    if (not isinstance(router,dict) or set(router)!={'num_retries','timeout'}
            or type(router['num_retries']) is not int or router['num_retries']!=0
            or type(router['timeout']) is not int or not 1<=router['timeout']<=3600):
        raise ValueError('Invalid optional gateway execution configuration')
    expected={'telemetry':False,'num_retries':0,'request_timeout':router['timeout'],
              'drop_params':False,'set_verbose':False,'success_callback':[],'failure_callback':[]}
    if value['litellm_settings']!=expected:
        raise ValueError('Invalid optional gateway execution configuration')
    if not isinstance(value['model_list'],list) or not 1<=len(value['model_list'])<=1024:
        raise ValueError('Gateway models must be explicitly declared')
    names=set()
    for model in value['model_list']:
        if (not isinstance(model,dict) or set(model)!={'model_name','litellm_params','model_info'}
                or not model_identifier(model['model_name']) or model['model_name'] in names
                or model['model_info']!={'mode':'responses'}):
            raise ValueError('Invalid optional gateway model route')
        names.add(model['model_name'])
        params=model['litellm_params']
        if (not isinstance(params,dict) or set(params)!={'model','api_key'}
                or params['api_key']!='os.environ/OPENAI_API_KEY'
                or not isinstance(params['model'],str) or not params['model'].startswith('openai/')
                or not model_identifier(params['model'][len('openai/'):])):
            raise ValueError('Invalid optional gateway upstream route')
    return value
