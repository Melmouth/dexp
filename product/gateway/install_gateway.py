#!/usr/bin/env python3
"""Install the optional pinned gateway; never start it or read provider keys."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import venv


_MANAGED={'schema_version':1,'product':'data-harness-optional-gateway'}


def _private_file(path):
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
            or info.st_mode & 0o077 or info.st_size>2_000_000):
        raise ValueError('Invalid managed installation file')
    return path


def _private_directory(path):
    if any(part.is_symlink() for part in (path,*path.parents)):
        raise ValueError('Gateway prefix must not contain aliases')
    path.mkdir(parents=True,exist_ok=True,mode=0o700)
    info=path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
        raise ValueError('Gateway installation directories must be private')


def _atomic_json(path,value):
    descriptor,temporary=tempfile.mkstemp(prefix='.'+path.name+'-',dir=path.parent)
    try:
        with os.fdopen(descriptor,'w') as stream:
            stream.write(json.dumps(value,indent=2)+'\n');stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def _prefix_lock(prefix):
    import fcntl
    _private_directory(prefix)
    marker=prefix/'.harness-gateway.json'
    if not marker.exists() and not marker.is_symlink() and any(path.name!='.install.lock' for path in prefix.iterdir()):
        raise ValueError('Gateway prefix is not product-managed')
    descriptor=os.open(prefix/'.install.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
            raise ValueError('Invalid gateway installer lock')
        try:fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Gateway installation is already in progress') from None
        if marker.exists() or marker.is_symlink():
            if json.loads(_private_file(marker).read_text())!=_MANAGED:
                raise ValueError('Unknown gateway prefix marker')
        elif any(path.name!='.install.lock' for path in prefix.iterdir()):
            raise ValueError('Gateway prefix is not product-managed')
        else:_atomic_json(marker,_MANAGED)
        yield
    finally:
        os.close(descriptor)


def _locked_versions(text):
    result={}
    for name,version in re.findall(r'^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]\n]+\])?==([^\s;\\]+)',text,re.M):
        name=re.sub(r'[-_.]+','-',name).lower()
        if name in result:raise ValueError('Duplicated locked distribution')
        result[name]=version
    if not result:raise ValueError('No locked gateway distributions')
    return result


def _safe_environment(prefix):
    home=prefix/'installer-home';temporary=prefix/'installer-tmp'
    _private_directory(home);_private_directory(temporary)
    return {'PATH':'/usr/bin:/bin','HOME':str(home),'TMPDIR':str(temporary),
            'LANG':'C.UTF-8','PYTHONNOUSERSITE':'1','PIP_CONFIG_FILE':os.devnull}


def _verified(environment,versions,safe):
    python=environment/'bin/python'
    if not python.is_file():return False
    code=('from importlib.metadata import version; import json,sys; '
          'expected=json.loads(sys.argv[1]); '
          'sys.exit(0 if all(version(name)==wanted for name,wanted in expected.items()) else 1)')
    for command in ([str(python),'-I','-c',code,json.dumps(versions,separators=(',',':'))],
                    [str(python),'-I','-m','pip','--isolated','check']):
        try:process=subprocess.run(command,env=safe,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120)
        except (OSError,subprocess.TimeoutExpired):return False
        if process.returncode:return False
    return True


def install(prefix,*,offline=False,wheelhouse=None):
    source=Path(__file__).resolve().parent
    contract=json.loads((source/'manifest.json').read_text())
    lock=source/'requirements-litellm.txt'
    digest=hashlib.sha256(lock.read_bytes()).hexdigest()
    if (contract.get('schema_version')!=1 or contract.get('engine')!='litellm'
            or digest!=contract.get('requirements_sha256')):
        raise ValueError('Gateway dependency lock integrity failed')
    if platform.system()!='Linux' or platform.machine() not in ('x86_64','amd64') or sys.version_info[:3]!=(3,11,15):
        raise ValueError('Use the qualified CPython 3.11.15 Linux x86_64 gateway environment or a qualified external proxy')
    versions=_locked_versions(lock.read_text())
    if versions.get('litellm')!=contract['version']:
        raise ValueError('Gateway version differs from its dependency lock')
    prefix=Path(prefix).absolute()
    completion={'schema_version':1,'version':contract['version'],'requirements_sha256':digest}
    with _prefix_lock(prefix):
        releases=prefix/'releases';_private_directory(releases)
        safe=_safe_environment(prefix)
        current=prefix/'current.json';environment=None
        if current.exists() or current.is_symlink():
            value=json.loads(_private_file(current).read_text())
            relative=value.get('python') if isinstance(value,dict) else None
            if (not isinstance(relative,str) or Path(relative).is_absolute() or '..' in Path(relative).parts
                    or len(Path(relative).parts)!=4 or Path(relative).parts[0]!='releases'
                    or Path(relative).parts[-2:]!=('bin','python')):
                raise ValueError('Invalid active gateway pointer')
            candidate=(prefix/relative).parent.parent
            if any(part.is_symlink() for part in (candidate,*candidate.parents)):
                raise ValueError('Aliased gateway environment')
            marker=candidate/'.complete.json'
            if (all(value.get(key)==item for key,item in completion.items()) and marker.is_file()
                    and json.loads(_private_file(marker).read_text())==completion
                    and _verified(candidate,versions,safe)):
                environment=candidate
        if environment is None:
            # Never reuse a half-installed environment or mutate the active
            # release. A failed install leaves its previous pointer intact.
            environment=Path(tempfile.mkdtemp(prefix='litellm-'+contract['version']+'-'+digest[:16]+'-',dir=releases))
            venv.EnvBuilder(with_pip=True).create(environment)
            python=environment/'bin/python'
            command=[str(python),'-I','-m','pip','--isolated','install','--disable-pip-version-check','--no-input',
                     '--require-hashes','--no-deps','--only-binary=:all:','--no-cache-dir','-r',str(lock)]
            if offline:command.append('--no-index')
            if wheelhouse:command.extend(['--find-links',str(Path(wheelhouse).absolute())])
            process=subprocess.run(command,env=safe,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1800)
            if process.returncode or not _verified(environment,versions,safe):
                raise ValueError('Locked optional gateway installation failed; active pointer preserved')
            _atomic_json(environment/'.complete.json',completion)
        python=environment/'bin/python'
        value={**completion,'python':str(python.relative_to(prefix))}
        _atomic_json(current,value)
    return {'status':'installed_not_started','version':contract['version'],
            'python':str(python),'provider_keys_loaded':False,'inference_requests':0}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix',type=Path,required=True)
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--wheelhouse',type=Path)
    args=parser.parse_args(argv)
    try:
        result=install(args.prefix,offline=args.offline,wheelhouse=args.wheelhouse)
        print(json.dumps(result))
        return 0
    except Exception:
        print('Optional gateway installation failed; inspect platform, prefix and locked dependencies.',file=sys.stderr)
        return 1


if __name__=='__main__':raise SystemExit(main())
