#!/usr/bin/env python3
"""Stage an admitted release as a secret-free, content-addressed image context.

No Docker daemon, source, identity provider or model is contacted. The operator
chooses a qualified CPython/Debian base image, its digest and the runtime UID.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import sys


PINNED_IMAGE=re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._/:+-]*@sha256:[a-f0-9]{64}\Z')
FILES=('Dockerfile','compose.example.yaml','prepare_context.py','healthcheck.py')


def _bootstrap():
    root=Path(__file__).resolve().parents[2]
    source=root/'product_bundle.py'
    if not source.is_file():
        source=root/'src/harness/product_release.py'
    spec=importlib.util.spec_from_file_location('_trusted_product_bundle', source)
    module=importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode=True
    spec.loader.exec_module(module)
    return module


def prepare(bundle, output, *, base_image, public_key=None, qualification=False,
            runtime_uid=10001, runtime_gid=10001):
    if not isinstance(base_image,str) or not PINNED_IMAGE.fullmatch(base_image):
        raise ValueError('A qualified base image pinned by SHA256 digest is required')
    for value in (runtime_uid,runtime_gid):
        if type(value) is not int or not 1 <= value <= 2147483647:
            raise ValueError('A non-root runtime UID/GID is required')
    tools=_bootstrap()
    bundle=Path(bundle).absolute();output=Path(output).absolute()
    tools._safe_root(output)
    if output.exists() or output.is_relative_to(bundle) or bundle.is_relative_to(output):
        raise ValueError('Image context must be a new directory outside the bundle')
    manifest=tools.verify_bundle(bundle, public_key, qualification=qualification)
    for name in manifest['files']:
        path=Path(name)
        if (any(part.startswith('.env') for part in path.parts)
                or path.name in {'auth.json','credentials.json'}
                or path.suffix.lower() in {'.key','.pem','.db','.sqlite','.sqlite3'}):
            raise ValueError('Private runtime material is forbidden in an image context')
    if (type(manifest.get('state_schema')) is not int or manifest['state_schema']<1
            or 'install_server.py' not in manifest['files']):
        raise ValueError('A complete product server bundle is required')
    if public_key is not None:
        public_key=Path(public_key).absolute()
        if public_key.is_symlink() or not public_key.is_file() or public_key.stat().st_size>16384:
            raise ValueError('A regular publisher public key is required')
    output.mkdir(mode=0o700,parents=True)
    try:
        tools.stage_verified_bundle(bundle, output/'bundle', manifest,
                                    public_key=public_key, qualification=qualification)
        source=Path(__file__).resolve().parent
        admission='--qualification' if qualification else '--public-key /build/publisher.pub'
        dockerfile=(source/'Dockerfile').read_text()
        dockerfile=dockerfile.replace('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}', 'FROM '+base_image)
        dockerfile=dockerfile.replace('ARG RUNTIME_UID=10001','ARG RUNTIME_UID='+str(runtime_uid))
        dockerfile=dockerfile.replace('ARG RUNTIME_GID=10001','ARG RUNTIME_GID='+str(runtime_gid))
        dockerfile=dockerfile.replace('@ADMISSION@',admission).replace('@STATE_SCHEMA@',str(manifest['state_schema']))
        (output/'Dockerfile').write_text(dockerfile)
        shutil.copyfile(source/'healthcheck.py',output/'healthcheck.py')
        (output/'publisher.pub').write_bytes(public_key.read_bytes() if public_key else b'')
        # Fail closed if a caller later adds secrets or checkout files to this
        # context. Docker receives only this admitted allowlist.
        (output/'.dockerignore').write_text('*\n!Dockerfile\n!.dockerignore\n!healthcheck.py\n!publisher.pub\n!bundle/\n!bundle/**\n')
        value={'schema_version':1,'product_version':manifest['version'],
               'publisher_signature_verified':'signature' in manifest,'qualification_only':bool(qualification),
               'base_image':base_image,'runtime_uid':runtime_uid,'runtime_gid':runtime_gid,
               'source_services_started':False,'model_requests':0,
               'files':{p.relative_to(output).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(output.rglob('*')) if p.is_file()}}
        (output/'context-manifest.json').write_text(json.dumps(value,indent=2)+'\n')
        return value
    except BaseException:
        shutil.rmtree(output)
        raise


def render_compose(image,output):
    """Pin the application image before Compose sees any private environment."""
    if not isinstance(image,str) or not PINNED_IMAGE.fullmatch(image):
        raise ValueError('The application image must be pinned by SHA256 digest')
    output=Path(output).absolute()
    _bootstrap()._safe_root(output)
    if output.exists():
        raise ValueError('The deployment manifest destination must be new')
    source=(Path(__file__).resolve().parent/'compose.example.yaml').read_text()
    placeholder='${HARNESS_IMAGE:?set a qualified image reference including @sha256}'
    if source.count(placeholder)!=1:
        raise ValueError('Unexpected deployment image contract')
    output.parent.mkdir(parents=True,exist_ok=True)
    descriptor=output.open('x')
    try:
        output.chmod(0o600)
        descriptor.write(source.replace(placeholder,image))
    finally:
        descriptor.close()
    return {'status':'deployment_manifest_prepared_not_started','image':image,
            'source_services_started':False,'model_requests':0}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--bundle',type=Path)
    mode.add_argument('--runtime-image',help='Render the Compose manifest with this immutable application image')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--base-image')
    parser.add_argument('--public-key',type=Path)
    parser.add_argument('--qualification',action='store_true')
    parser.add_argument('--runtime-uid',type=int,default=10001)
    parser.add_argument('--runtime-gid',type=int,default=10001)
    args=parser.parse_args(argv)
    try:
        if args.runtime_image:
            if args.base_image or args.public_key or args.qualification:
                raise ValueError('Image admission arguments do not apply to a service manifest')
            print(json.dumps(render_compose(args.runtime_image,args.output)))
            return 0
        if not args.base_image:
            raise ValueError('A pinned base image is required')
        value=prepare(args.bundle,args.output,base_image=args.base_image,public_key=args.public_key,
                      qualification=args.qualification,runtime_uid=args.runtime_uid,runtime_gid=args.runtime_gid)
        print(json.dumps({k:v for k,v in value.items() if k!='files'}))
        return 0
    except Exception:
        print('Image context preparation failed; check release signature, paths and pinned image.',file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
