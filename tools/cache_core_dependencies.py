#!/usr/bin/env python3
"""Explicit installation-time cache of hashed core wheels; tests stay offline."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv


ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='Explicitly permit public dependency downloads')
    parser.add_argument('--profile',choices=('core','product'),default='core')
    args = parser.parse_args(argv)
    target = ROOT/'dist'
    target.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='harness-core-wheels-') as directory:
        temporary = Path(directory)
        lock = temporary/'requirements-core.txt'
        command=['uv','export','--frozen','--no-dev','--no-default-groups','--no-emit-project',
                                  '--no-header','--no-annotate','--format','requirements.txt','--offline',
                                  '--output-file',str(lock)]
        if args.profile=='product':
            for extra in ('data','mcp','product','artifacts'):command.extend(['--extra',extra])
        process = subprocess.run(command, cwd=ROOT, capture_output=True)
        if process.returncode:
            raise ValueError('Core dependency export failed')
        raw = lock.read_bytes()
        spec = importlib.util.spec_from_file_location('_core_installer', ROOT/'install.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        installer.validate_locked_requirements(raw)
        identity = hashlib.sha256(raw).hexdigest()
        wheelhouse = target/(args.profile+'-wheels')/identity[:16]
        wheelhouse.mkdir(parents=True,exist_ok=True)
        if any(wheelhouse.iterdir()):
            installer.validate_wheelhouse(wheelhouse, [raw])
        if args.download:
            environment = temporary/'installer'
            venv.EnvBuilder(with_pip=True).create(environment)
            python = environment/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
            home=temporary/'home';home.mkdir()
            safe={'PATH':os.environ.get('PATH',''),'HOME':str(home),'PIP_CONFIG_FILE':os.devnull}
            for key in ('SYSTEMROOT','WINDIR','TEMP','TMP','LANG'):
                if key in os.environ:safe[key]=os.environ[key]
            command=[str(python),'-I','-m','pip','--isolated','download','--disable-pip-version-check',
                     '--no-input','--require-hashes','--no-deps','--only-binary=:all:',
                     '-r',str(lock),'--dest',str(wheelhouse)]
            process=subprocess.run(command,env=safe,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=300)
            if process.returncode:
                raise ValueError('Locked core dependency download failed')
        wheel_hashes = installer.validate_wheelhouse(wheelhouse, [raw])
        result={'schema_version':1,'profile':args.profile,'requirements_sha256':identity,'wheelhouse':str(wheelhouse),
                'python':list(sys.version_info[:2]),'platform':sys.platform,
                'wheel_hashes':wheel_hashes}
        (target/(args.profile+'-wheelhouse.json')).write_text(json.dumps(result,indent=2)+'\n')
        print(json.dumps({'status':'cached','wheels':len(result['wheel_hashes']),'source_or_model_requests':0}))
    return 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,subprocess.SubprocessError):
        print('Core wheel cache preparation failed; inspect the locked installation inputs.',file=sys.stderr)
        raise SystemExit(1)
