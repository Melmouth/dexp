"""Qualify an installed business image offline, without auth or model turns.

Run with its installed Python (-I) in an ephemeral, unprivileged container using
the reviewed seccomp profile. Keep desktop_preflight.py beside this script. The
qualification creates only temporary fixtures and a separate empty Codex home.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

from harness.clients.security import (NativeBoundaryError, codex_permission_value, codex_permissions,
                                      probe_business_thread_overrides, probe_managed_read_only, probe_native_read_only,
                                      verify_effective_business_policy, verify_managed_business_requirements)


def isolated_environment(home):
    allowed = {'PATH', 'HOME', 'LANG', 'LC_ALL', 'LC_CTYPE', 'SYSTEMROOT', 'WINDIR', 'TMPDIR', 'TMP', 'TEMP'}
    return {**{key: value for key, value in os.environ.items() if key in allowed}, 'CODEX_HOME': str(home)}


def qualify():
    spec = importlib.util.spec_from_file_location('harness_qualification_rpc',
                                                Path(__file__).with_name('desktop_preflight.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory(prefix='.harness-boundary-qualification-', dir=Path.home()) as directory:
        fixture = Path(directory)
        home, workspace = fixture / 'codex-home', fixture / 'workspace'
        home.mkdir()
        workspace.mkdir()
        (home / 'config.toml').write_text(''.join(f'{key} = {codex_permission_value(value)}\n'
                                                 for key, value in codex_permissions('business').items()))
        (workspace / 'AGENTS.md').write_text('Temporary native isolation fixture. No model turn is requested.\n')
        environment = isolated_environment(home)
        with module.Rpc(environment=environment) as rpc:
            requirements = verify_managed_business_requirements(rpc.call('configRequirements/read', {}))
            policy = verify_effective_business_policy(rpc.call('thread/start', {
                'cwd': str(workspace), 'ephemeral': True}))
            overrides = probe_business_thread_overrides(rpc.call, workspace)
            managed = probe_managed_read_only(workspace, environment=environment)
            native = probe_native_read_only(workspace, environment=environment)
        return {'ok': True, 'model_turns_submitted': 0, 'auth_used': False,
                'native_policy': policy, 'managed_policy': requirements,
                'managed_policy_protection': managed, 'native_write_protection': native,
                'thread_override_protection': overrides}


def main():
    if not sys.flags.isolated:
        raise SystemExit('Use the installed interpreter with -I')
    try:
        report = qualify()
    except Exception as error:
        report = {'ok': False, 'model_turns_submitted': 0,
                  'error': str(error) if isinstance(error, NativeBoundaryError) else type(error).__name__}
    print(json.dumps(report))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
