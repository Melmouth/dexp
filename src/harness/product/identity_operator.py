"""Explicit offline identity maintenance; no HTTP, source or model access."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import sys


COMMANDS = frozenset({'prepare-local-accounts','recover-local-admin','map-sso-identity',
                      'validate-identity-transition','activate-identity-mode','bootstrap-demo-accounts'})


def add_arguments(commands):
    for name in sorted(COMMANDS):
        command=commands.add_parser(name,help='Explicit offline identity operation; secrets via stdin or a private file')
        command.add_argument('--config',type=Path,required=True)
        if name not in {'validate-identity-transition'}:
            command.add_argument('--quiescent',action='store_true',required=True)
        if name in {'prepare-local-accounts','recover-local-admin'}:
            secret=command.add_mutually_exclusive_group(required=True)
            secret.add_argument('--input-file',type=Path)
            secret.add_argument('--input-stdin',action='store_true')
        if name=='recover-local-admin':
            command.add_argument('--user-id',required=True)
        if name=='map-sso-identity':
            command.add_argument('--user-id',required=True)
            command.add_argument('--issuer',required=True)
            command.add_argument('--subject',required=True)
        if name in {'validate-identity-transition','activate-identity-mode'}:
            command.add_argument('--mode',choices=('local','oidc'),required=True)
            command.add_argument('--identity-map',type=Path)
        if name=='activate-identity-mode':
            command.add_argument('--confirm-tested-login',action='store_true',required=True,
                help='Attest the target authentication journey was tested on an isolated restored copy')
        if name=='bootstrap-demo-accounts':
            command.add_argument('--confirm-private-demo',action='store_true',required=True)


def read_private_input(path=None,*,stream=None):
    """Bounded JSON, private owner-only file and directory, no symlink traversal."""
    if path is None:
        raw=(stream or sys.stdin).read(65_537)
    else:
        path=Path(path).expanduser().absolute()
        if any(part.is_symlink() for part in (path,*path.parents)):
            raise ValueError('Identity input must not traverse symlinks')
        parent=path.parent.stat()
        if parent.st_uid!=os.getuid() or stat.S_IMODE(parent.st_mode)!=0o700:
            raise ValueError('Identity input directory must be owned by the operator with mode 0700')
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'r',encoding='utf-8') as handle:
            info=os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600:
                raise ValueError('Identity input must be an operator-owned regular file with mode 0600')
            raw=handle.read(65_537)
    if len(raw)>65_536:
        raise ValueError('Identity input is too large')
    def pairs(values):
        result={}
        for key,value in values:
            if key in result:raise ValueError('Duplicate identity input field')
            result[key]=value
        return result
    return json.loads(raw,object_pairs_hook=pairs)


@contextmanager
def identity_service(config_path):
    from .config import ProductConfig
    from .identity import IdentityService
    from .store import ProductStore
    config=ProductConfig.load(config_path)
    settings=config.persistence.scoped(config.tenant_id) if config.persistence else None
    store=ProductStore(config.state,persistence=settings)
    try:
        yield IdentityService(store,config)
    finally:
        store.close()


def execute(args):
    if args.command=='bootstrap-demo-accounts':
        from .demo import bootstrap_demo_accounts
        return bootstrap_demo_accounts(args.config)
    payload=read_private_input(args.input_file) if hasattr(args,'input_file') else None
    with identity_service(args.config) as service:
        if args.command=='prepare-local-accounts':
            if not isinstance(payload,dict) or set(payload)!={'accounts'} or not isinstance(payload['accounts'],list) or not 1<=len(payload['accounts'])<=100:
                raise ValueError('Expected a bounded accounts list')
            # Validate the complete input before creating any account.
            fields={'username','password','display_name','user_id','credential_admin'}
            from .identity import normalize_username, _password
            from .admin_service import identifier
            seen_ids=set();seen_names=set()
            for account in payload['accounts']:
                if (not isinstance(account,dict) or set(account)-fields or
                        not {'username','password','display_name','user_id'}<=set(account) or
                        any(not isinstance(account[key],str) for key in ('username','password','display_name','user_id')) or
                        ('credential_admin' in account and type(account['credential_admin']) is not bool)):
                    raise ValueError('Invalid account declaration')
                _,normalized=normalize_username(account['username'])
                _password(account['password'])
                identifier(account['user_id'])
                if (not 1<=len(account['display_name'].strip())<=200
                        or any(ord(c)<32 for c in account['display_name'])
                        or account['user_id'] in seen_ids or normalized in seen_names):
                    raise ValueError('Invalid or duplicate account identity')
                seen_ids.add(account['user_id']);seen_names.add(normalized)
            items=[service.bootstrap_local(account['username'],account['password'],account['display_name'],
                       user_id=account['user_id'],force_change=True,
                       credential_admin=account.get('credential_admin',False)) for account in payload['accounts']]
            return {'status':'prepared','accounts':items}
        if args.command=='recover-local-admin':
            if not isinstance(payload,dict) or set(payload)!={'password'} or not isinstance(payload['password'],str):
                raise ValueError('Expected one password field')
            return service.recover_local_admin(args.user_id,payload['password'],force_change=True)
        if args.command=='map-sso-identity':
            return service.link_oidc(args.user_id,args.issuer,args.subject)
        links=read_private_input(args.identity_map) if args.identity_map else []
        if not isinstance(links,list):raise ValueError('Expected an explicit list of identity mappings')
        validation=service.validate_mode(args.mode,oidc_links=links)
        if args.command=='validate-identity-transition':return validation
        return service.switch_mode(args.mode,oidc_links=links)
