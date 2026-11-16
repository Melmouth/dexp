#!/usr/bin/env python3
"""Source/model-free health recipe for an already built LOCAL product image.

Never pulls an image, uses a remote Docker context, or mounts customer state.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4


def qualify(image,output,*,expected_version):
    output=Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError('A new container qualification receipt is required')
    if (not isinstance(image,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,511}',image)
            or not isinstance(expected_version,str) or not re.fullmatch(r'\d+\.\d+\.\d+',expected_version)):
        raise ValueError('Explicit local image and product version required')
    output.parent.mkdir(parents=True,exist_ok=True)
    identity=uuid4().hex;name='harness-qa-'+identity;volume=name+'-state'
    report={'product_version':expected_version,'status':'failed','scope':'Actual local container; disposable SQLite product state and loopback-only health',
            'image_pull_performed':False,'existing_state_mounted':False,'customer_sources_contacted':False,
            'identity_provider_contacted':False,'paid_model_requests':0}
    container_id=None;volume_created=False
    with tempfile.TemporaryDirectory(prefix='harness-container-qa-') as temporary:
        root=Path(temporary)
        environment={key:os.environ[key] for key in ('PATH','LANG') if key in os.environ}
        environment.update(HOME=str(root),DOCKER_CONFIG=str(root/'docker-config'))
        def docker(*arguments,timeout=30,required=True):
            command=[shutil.which('docker') or 'docker','--host','unix:///var/run/docker.sock',*arguments]
            process=subprocess.run(command,env=environment,stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=timeout,text=True)
            if len(process.stdout)>2_000_000 or required and process.returncode:
                raise RuntimeError('Local Docker qualification operation failed')
            return process
        try:
            docker('image','inspect',image,'--format','{{.Id}}')
            docker('volume','create','--label','data-harness.qualification='+identity,volume)
            volume_created=True
            if docker('volume','inspect',volume,'--format','{{ index .Labels "data-harness.qualification" }}').stdout.strip()!=identity:
                raise RuntimeError('Qualification volume is not owned by this run')
            config_dir=root/'config';config_dir.mkdir(mode=0o755)
            value={'state':'/var/lib/harness/state/product','tenant_id':'container-qualification',
                'host':'0.0.0.0','port':8787,'allowed_hosts':['127.0.0.1','localhost'],
                'allowed_origins':[],'issuer':'https://identity.qualification.invalid',
                'audience':'container-qualification','jwks_url':'https://identity.qualification.invalid/jwks',
                'workspaces':[],'static_root':'/opt/data-harness/web'}
            (config_dir/'server.json').write_text(json.dumps(value));(config_dir/'server.json').chmod(0o644)
            result=docker('run','--detach','--name',name,'--pull','never','--network','none',
                '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                '--label','data-harness.qualification='+identity,
                '--tmpfs','/tmp:rw,noexec,nosuid,size=64m,mode=1777',
                '--mount','type=volume,source='+volume+',target=/var/lib/harness',
                '--mount','type=bind,source='+str(config_dir)+',target=/run/harness/config,readonly',
                image,'serve','--config','/run/harness/config/server.json')
            container_id=result.stdout.strip()
            if not re.fullmatch(r'[a-f0-9]{64}',container_id):
                raise RuntimeError('Invalid qualification container identity')
            deadline=time.monotonic()+30;ready=False
            while time.monotonic()<deadline:
                live=docker('exec',container_id,'python3','-I','/opt/harness-healthcheck.py','--kind','live',required=False)
                if live.returncode==0:
                    state=docker('exec',container_id,'python3','-I','/opt/harness-healthcheck.py','--kind','ready',required=False)
                    if state.returncode==0:
                        ready=True;break
                time.sleep(.2)
            if not ready:
                raise RuntimeError('Local qualification container did not become ready')
            result=docker('exec',container_id,'/opt/data-harness/runtime/bin/harness-product','manifest')
            if json.loads(result.stdout).get('version')!=expected_version:
                raise RuntimeError('Installed container product version mismatch')
            metadata=json.loads(docker('inspect',container_id).stdout)[0]
            if (metadata['HostConfig'].get('NetworkMode')!='none'
                    or not metadata['HostConfig'].get('ReadonlyRootfs')
                    or metadata['Config'].get('User') in ('','0','root')):
                raise RuntimeError('Container security contract differs from the recipe')
            report.update(status='passed',health={'live':'passed','ready':'passed'},
                          nonroot=True,readonly_root=True,network='none')
        except Exception as exc:
            report['error_type']=type(exc).__name__
        finally:
            cleanup=True
            if container_id and re.fullmatch(r'[a-f0-9]{64}',container_id):
                try:
                    owner=docker('inspect',container_id,'--format','{{ index .Config.Labels "data-harness.qualification" }}').stdout.strip()
                    if owner!=identity:
                        raise RuntimeError('Qualification container ownership changed')
                    docker('rm','--force',container_id)
                except Exception:
                    cleanup=False
            if volume_created:
                try:
                    owner=docker('volume','inspect',volume,'--format','{{ index .Labels "data-harness.qualification" }}').stdout.strip()
                    if owner!=identity:
                        raise RuntimeError('Qualification volume ownership changed')
                    docker('volume','rm',volume)
                except Exception:
                    cleanup=False
            report['cleanup']='completed' if cleanup else 'operator_inspection_required'
            if not cleanup:
                report['status']='failed'
            output.write_text(json.dumps(report,indent=2)+'\n')
    return 0 if report['status']=='passed' else 1


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',required=True)
    parser.add_argument('--expected-product-version',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        return qualify(args.image,args.output,expected_version=args.expected_product_version)
    except Exception:
        print('Local container qualification could not start.',file=__import__('sys').stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
