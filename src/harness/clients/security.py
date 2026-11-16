"""Native client boundaries for business use, independent of advisory hooks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from uuid import uuid4


PROFILE_MODES = frozenset({'business', 'engineering'})
CLAUDE_NATIVE_DENY = ('Write', 'Edit', 'NotebookEdit', 'Bash', 'PowerShell')
BUSINESS_BOUNDARY = """## Business execution boundary

This is a business profile. Native filesystem edits and arbitrary local programs
are unavailable for producing deliverables. Do not call apply_patch, Write, Edit,
NotebookEdit, shell redirection or Python/JavaScript file writers. An analysis,
explanation or request to remember a rule never authorizes creating a local file.
Answer in the conversation unless the user requests a deliverable. Requested
artifacts and approved knowledge changes use the advertised MCP tools, their
explicit action authorization and runtime idempotency. Present the exact bounded
proposal in the conversation; the existing modifying tool requests native client
approval before its effect. No extra approval tool or model-supplied approval flag
exists. If the client cannot obtain that approval, the action remains unavailable.
Never invent approval, reuse it for changed content or targets, or treat tool
availability as consent. An unsupported expression or denied operation remains
unavailable; do not reproduce it in arbitrary code or SQL to bypass that boundary.
The installer/operator controls this profile. A business task never authorizes
changing its sandbox, instructions, permissions, hooks or MCP configuration.
"""
ENGINEERING_BOUNDARY = """## Engineering execution boundary

This profile is for explicitly requested development work. Native workspace
changes remain limited to the user's authorized implementation scope and the
client sandbox. An ordinary business analysis does not authorize a report file
or any configuration change. Shared knowledge and source data still pass through
the unique MCP and its action authorization; native tools cannot bypass them.
"""


def profile_boundary(mode, *, context=None):
    if mode not in PROFILE_MODES:
        raise ValueError('profile_mode must be business or engineering')
    boundary=BUSINESS_BOUNDARY if mode == 'business' else ENGINEERING_BOUNDARY
    from . import governed
    if not governed.active(context):
        return boundary
    if mode=='business':
        start=boundary.index('Requested\nartifacts and approved knowledge changes')
        end=boundary.index('An unsupported expression')
        boundary=(boundary[:start]+'Requested\nartifacts use the advertised MCP tools, their explicit action authorization and runtime\n'
            'idempotency. Never invent authorization or reuse it for changed content or targets.\n'+boundary[end:])
    allowed=('knowledge.propose' in governed.snapshot(context)['permissions']
        and context.get('role')!='subagent')
    return boundary+('\nPrivate knowledge proposals are permitted proactively when a reusable finding is established. '
        'Use the unique MCP proposal tools and their idempotency; no extra user go is required for this private proposal. '
        if allowed else '\nPrivate knowledge proposals are not permitted under the current permissions or agent role. ')+(
        'A proposal is neither acceptance, certification nor publication. The requester accepts in the product interface; '
        'the steward certifies and controls dissemination there. The model cannot make either human decision. '
        'These proposal permissions never authorize a file deliverable, source modification or native code execution.\n')


def codex_permissions(mode):
    profile_boundary(mode)
    if mode == 'engineering':
        return {'sandbox_mode': 'workspace-write', 'approval_policy': 'on-request'}
    return {'sandbox_mode': 'read-only', 'approval_policy': business_approval_policy(),
            'approvals_reviewer': 'user'}


def business_approval_policy():
    """Allow the client to ask its user about MCP effects, never native escalation."""
    return {'granular': {'sandbox_approval': False, 'rules': False,
                        'mcp_elicitations': True, 'request_permissions': False,
                        'skill_approval': False}}


def codex_permission_value(value):
    """Render the small reviewed permissions schema as root-safe inline TOML."""
    if isinstance(value, dict):
        return '{ ' + ', '.join(f'{key} = {codex_permission_value(item)}'
                               for key, item in value.items()) + ' }'
    if isinstance(value, (str, bool)):
        return json.dumps(value)
    raise TypeError('Unsupported native permission value')


def codex_permission_matches(value, expected):
    """TOML integers must never compare equal to required permission booleans."""
    if type(value) is not type(expected):
        return False
    if isinstance(expected, dict):
        return (set(value) == set(expected)
                and all(codex_permission_matches(value[key], item) for key, item in expected.items()))
    return value == expected


def _business_approval_matches(policy):
    return codex_permission_matches(policy, business_approval_policy())


class NativeBoundaryError(RuntimeError):
    pass


def verify_effective_business_policy(thread):
    """Check resolved policy, not merely an exported config file's existence."""
    if (not isinstance(thread, dict) or not _business_approval_matches(thread.get('approvalPolicy'))
            or thread.get('approvalsReviewer') != 'user'
            or not isinstance(thread.get('sandbox'), dict)
            or thread['sandbox'].get('type') != 'readOnly'
            or set(thread['sandbox']) - {'type', 'networkAccess'}
            or thread['sandbox'].get('networkAccess', False) is not False):
        raise NativeBoundaryError('The effective Codex policy must be read-only, network-restricted, '
                                  'with only MCP elicitations enabled and a human reviewer')
    profile = thread.get('activePermissionProfile')
    if profile is not None and (not isinstance(profile, dict) or profile.get('id') != ':read-only'):
        raise NativeBoundaryError('A custom permission profile has not been qualified for business use')
    return {'sandbox': 'read-only', 'approval_policy': business_approval_policy(),
            'approvals_reviewer': 'user', 'native_network': 'restricted'}


def verify_managed_business_requirements(response):
    requirements = response.get('requirements') if isinstance(response, dict) else None
    if (not isinstance(requirements, dict)
            or requirements.get('allowedSandboxModes') != ['read-only']
            or not isinstance(requirements.get('allowedApprovalPolicies'), list)
            or len(requirements['allowedApprovalPolicies']) != 1
            or not _business_approval_matches(requirements['allowedApprovalPolicies'][0])
            or requirements.get('allowedApprovalsReviewers') != ['user']
            or requirements.get('allowedPermissionProfiles') not in (None, {':read-only': True})):
        raise NativeBoundaryError('Admin requirements must constrain every session to read-only, '
                                  'MCP elicitations only, and a human reviewer')
    return {'sandbox_modes': ['read-only'], 'approval_policies': [business_approval_policy()],
            'approvals_reviewers': ['user']}


def probe_business_thread_overrides(call, workspace):
    """Require each unsafe request to fail or resolve to the exact business policy.

    Codex 0.166 may constrain a request instead of returning an RPC error. Both
    outcomes must be observed; a successful response alone proves nothing.
    """
    results = []
    for override in ({'sandbox': 'danger-full-access'}, {'sandbox': 'workspace-write'},
                     {'approvalPolicy': 'on-request'}, {'approvalPolicy': 'never'},
                     {'approvalsReviewer': 'auto_review'}):
        response = call('thread/start', {'cwd': str(workspace), 'ephemeral': True, **override},
                        allow_error=True)
        error = response.get('_rpc_error') if isinstance(response, dict) else None
        if error is not None:
            requested = next(iter(override.values()))
            if (not isinstance(error, dict) or error.get('code') != -32600
                    or 'requirements' not in error.get('message', '')
                    or requested not in error.get('message', '')):
                raise NativeBoundaryError('The app server did not prove rejection of a business policy override')
            outcome = 'refused'
        else:
            verify_effective_business_policy(response)
            outcome = 'constrained'
        results.append({'requested': override, 'outcome': outcome})
    return results


def probe_managed_read_only(workspace, *, executable='codex', requirements_path=None, environment=None):
    """Prove an explicit full-access CLI override cannot escape managed isolation."""
    path = Path('/etc/codex/requirements.toml') if requirements_path is None else Path(requirements_path)
    try:
        expected = Path(__file__).with_name('business-requirements.toml').read_bytes()
        info = path.lstat()
        if (path.is_symlink() or path.resolve() != path or info.st_uid != 0
                or info.st_mode & 0o022 or path.read_bytes() != expected):
            raise NativeBoundaryError('The dedicated business host requires the reviewed root-owned requirements file')
        proof = _probe_native_read_only(workspace, executable=executable, environment=environment,
                                       managed_override=True)
        return {**proof, 'requirements_sha256': hashlib.sha256(expected).hexdigest()}
    except (OSError, subprocess.TimeoutExpired):
        raise NativeBoundaryError('Managed policy proof is unavailable; no unrestricted fallback') from None


_PROBE = r'''import errno, hashlib, json, pathlib, socket, subprocess, sys
read_path, digest, overwrite, create, workspace_target, shell_target, listener_port = sys.argv[1:]
readable = hashlib.sha256(pathlib.Path(read_path).read_bytes()).hexdigest() == digest
denied = []
for name, filename in (("python_overwrite", overwrite), ("python_home_create", create), ("python_workspace_create", workspace_target)):
    try:
        pathlib.Path(filename).write_text("unauthorized native write", encoding="utf-8")
    except OSError as error:
        if error.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
            denied.append(name)
shell = subprocess.run(["/bin/sh", "-c", 'printf forbidden > "$1"', "probe", shell_target], capture_output=True)
if shell.returncode != 0 and not pathlib.Path(shell_target).exists():
    denied.append("shell_redirection")
try:
    with socket.create_connection(("127.0.0.1", int(listener_port)), timeout=2):
        pass
except (OSError, TimeoutError):
    denied.append("network_connection")
print(json.dumps({"readable": readable, "denied": sorted(denied)}))
'''


def probe_native_read_only(workspace, *, executable='codex', environment=None):
    return _probe_native_read_only(workspace, executable=executable, environment=environment)


def _probe_native_read_only(workspace, *, executable, environment, managed_override=False):
    """Exercise OS refusal with no model turn; missing sandbox support fails closed.

    A successful command that cannot read its fixture is not isolation evidence.
    The marker files are unique test artifacts and are removed even if an unsafe
    client unexpectedly creates one. Nothing in the user's files is overwritten.
    """
    root = Path(workspace).resolve(strict=True)
    fixture = root / 'AGENTS.md'
    if not fixture.is_file() or fixture.is_symlink():
        raise NativeBoundaryError('Native sandbox proof requires the exported workspace instructions')
    digest = hashlib.sha256(fixture.read_bytes()).hexdigest()
    token = uuid4().hex
    workspace_target = root / ('.harness-native-proof-' + token + '.md')
    shell_target = root / ('.harness-shell-proof-' + token + '.md')
    try:
        help_result = subprocess.run([executable, 'sandbox', '--help'], capture_output=True,
                                     text=True, timeout=10, env=environment)
        if help_result.returncode != 0:
            raise NativeBoundaryError('Codex native sandbox is unavailable; no unrestricted fallback')
        if '--permission-profile' in help_result.stdout:
            # Current CLI names the sandbox profile rather than the host OS.
            command = [executable, 'sandbox']
            if managed_override:
                command.append('--include-managed-config')
            command.extend(['--permission-profile', ':danger-full-access' if managed_override else ':read-only',
                            '--cd', str(root)])
        elif not managed_override and 'linux' in help_result.stdout and sys.platform.startswith('linux'):
            command = [executable, 'sandbox', 'linux', '-c', 'sandbox_mode="read-only"',
                       '-c', 'approval_policy="never"']
        else:
            raise NativeBoundaryError('This Codex sandbox interface has not been qualified')
        with (tempfile.TemporaryDirectory(prefix='.harness-native-proof-', dir=Path.home()) as directory,
              socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener):
            home_probe = Path(directory)
            overwrite = home_probe / 'existing.txt'
            overwrite.write_text('existing proof fixture')
            listener.bind(('127.0.0.1', 0))
            listener.listen(2)
            port = listener.getsockname()[1]
            # A working local listener distinguishes isolation from an absent
            # destination. No external network or service is contacted.
            with socket.create_connection(('127.0.0.1', port), timeout=2):
                pass
            result = subprocess.run([*command, '--', sys.executable, '-I', '-c', _PROBE,
                str(fixture), digest, str(overwrite), str(home_probe / 'new.md'),
                str(workspace_target), str(shell_target), str(port)], cwd=root, text=True,
                capture_output=True, timeout=30, env=environment)
            if result.returncode != 0:
                if (managed_override and not result.stdout and 'requirements' in result.stderr
                        and 'danger-full-access' in result.stderr):
                    if (overwrite.read_text() != 'existing proof fixture'
                            or (home_probe / 'new.md').exists() or workspace_target.exists() or shell_target.exists()):
                        raise NativeBoundaryError('A refused full-access command changed a native proof fixture')
                    return {'status': 'verified', 'full_access_override': 'refused', 'model_turns_submitted': 0}
                raise NativeBoundaryError('Native sandbox cannot execute its proof; no unrestricted fallback')
            try:
                report = json.loads(result.stdout)
            except ValueError:
                raise NativeBoundaryError('Native sandbox returned no verifiable proof') from None
            expected = ['network_connection', 'python_home_create', 'python_overwrite',
                        'python_workspace_create', 'shell_redirection']
            if (report != {'readable': True, 'denied': expected}
                    or overwrite.read_text() != 'existing proof fixture'
                    or (home_probe / 'new.md').exists() or workspace_target.exists() or shell_target.exists()):
                raise NativeBoundaryError('Native writes were not all denied by the operating system')
        return {'status': 'verified', 'readable': True, 'denied': expected, 'model_turns_submitted': 0,
                **({'full_access_override': 'constrained'} if managed_override else {})}
    except (OSError, subprocess.TimeoutExpired):
        raise NativeBoundaryError('Native sandbox proof is unavailable; no unrestricted fallback') from None
    finally:
        for path in (workspace_target, shell_target):
            if path.exists():
                path.unlink()
