"""Open the Windows desktop UI on an isolated, persistent harness client.

This operator command never submits a model prompt. Remote Control pairs the
desktop application with Codex running in the container. The server workspace,
database credentials and Docker socket are never mounted into that container.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
import tomllib
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


IMAGE = 'data-harness-qualified-clients:local'
MCP_URL = 'http://172.17.0.1:18760/mcp'
MEMORY = 3 * 1024 ** 3
MAX_OUTPUT = 4 * 1024 * 1024
SECCOMP_SHA256 = '3ed71e4293be3aa16069560d9e2b2b1a1cf82914be694fe42dd5b1f67188ab51'
# This operator launcher deliberately has no installed-runtime dependency.
# A regression test binds this small contract to harness.clients.security.
BUSINESS_APPROVAL_POLICY = {'granular': {'sandbox_approval': False, 'rules': False,
    'mcp_elicitations': True, 'request_permissions': False, 'skill_approval': False}}
BUSINESS_NATIVE_TOML = ('sandbox_mode = "read-only"\napprovals_reviewer = "user"\n'
    'approval_policy = { granular = { sandbox_approval = false, rules = false, '
    'mcp_elicitations = true, request_permissions = false, skill_approval = false } }\n')
INSPECT_FORMAT = ('{"id":{{json .Id}},"image":{{json .Image}},'
    '"running":{{json .State.Running}},"labels":{{json .Config.Labels}},'
    '"mounts":{{json .Mounts}},"readonly":{{json .HostConfig.ReadonlyRootfs}},'
    '"privileged":{{json .HostConfig.Privileged}},"caps_add":{{json .HostConfig.CapAdd}},'
    '"caps_drop":{{json .HostConfig.CapDrop}},"security":{{json .HostConfig.SecurityOpt}},'
    '"tmpfs":{{json .HostConfig.Tmpfs}},"memory":{{json .HostConfig.Memory}},'
    '"pids":{{json .HostConfig.PidsLimit}},"ports":{{json .HostConfig.PortBindings}},'
    '"network":{{json .HostConfig.NetworkMode}},"user":{{json .Config.User}},'
    '"workdir":{{json .Config.WorkingDir}},"command":{{json .Config.Cmd}}}')
OPEN_DESKTOP = r'''$ErrorActionPreference = 'Stop'
try {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $uri = [Uri]$request.url
    if ($uri.Scheme -ne 'codex' -or $uri.Host -ne 'settings' -or
        $uri.AbsolutePath -ne '/connections/remoteControl/add') { exit 2 }
    Start-Process -FilePath $uri.AbsoluteUri -ErrorAction Stop | Out-Null
    [Console]::Out.WriteLine('{"ok":true}')
} catch { [Console]::Error.WriteLine('Impossible d ouvrir Codex bureau.'); exit 1 }
'''
CHECK_DESKTOP = r'''$ErrorActionPreference = 'Stop'
try {
    $apps = @(Get-AppxPackage -Name OpenAI.Codex -ErrorAction Stop)
    if ($apps.Count -lt 1) { exit 2 }
    [Console]::Out.WriteLine('{"ok":true}')
} catch { [Console]::Error.WriteLine('Application Codex indisponible.'); exit 1 }
'''
RUN_PREFLIGHT = '''import hashlib, pathlib, runpy, sys
path = pathlib.Path(sys.argv[1])
if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != sys.argv[2]:
    raise SystemExit("Desktop preflight integrity check failed")
sys.argv = [str(path), *sys.argv[3:]]
runpy.run_path(str(path), run_name="__main__")
'''


class LauncherError(RuntimeError):
    """A safe operator-facing error, without child output or credentials."""


class MCPUnavailable(LauncherError):
    pass


def business_policy(values):
    policy = values.get('approval_policy')
    return (values.get('sandbox_mode') == 'read-only' and values.get('approvals_reviewer') == 'user'
            and policy == BUSINESS_APPROVAL_POLICY
            and all(type(value) is bool for value in policy['granular'].values()))


def require(condition, message):
    if not condition:
        raise LauncherError(message)


def canonical(path, *, directory=False):
    path = Path(path).absolute()
    require(path.resolve(strict=True) == path and ',' not in str(path),
            'Le chemin de déploiement contient un alias ou un séparateur non pris en charge.')
    require(path.is_dir() if directory else path.is_file(), 'Fichier de déploiement manquant.')
    return path


def private_file(path):
    path = canonical(path)
    require(stat.S_IMODE(path.stat().st_mode) == 0o600,
            'Un fichier privé du déploiement doit être en mode 0600.')
    return path


def safe_environment():
    return {key: value for key, value in os.environ.items() if key in {
        'PATH', 'HOME', 'LANG', 'LC_ALL', 'SYSTEMROOT', 'WINDIR', 'WSL_INTEROP',
        'WSL_DISTRO_NAME', 'WSLENV', 'TMPDIR'}}


def run(arguments, *, input_text=None, timeout=45):
    try:
        result = subprocess.run(arguments, input=input_text, text=True, capture_output=True,
                                timeout=timeout, env=safe_environment())
    except (OSError, subprocess.TimeoutExpired):
        raise LauncherError('Une commande de préparation est indisponible ou a expiré.') from None
    require(len(result.stdout) <= MAX_OUTPUT and len(result.stderr) <= MAX_OUTPUT,
            'La réponse de préparation dépasse la taille attendue.')
    return result


def checked_json(arguments, *, label, input_text=None, timeout=45):
    result = run(arguments, input_text=input_text, timeout=timeout)
    require(result.returncode == 0, label)
    try:
        value = json.loads(result.stdout)
    except (TypeError, ValueError):
        raise LauncherError(label) from None
    require(isinstance(value, dict), label)
    return value


def client_token(path):
    path = private_file(path)
    lines = path.read_text().splitlines()
    require(len(lines) == 1 and lines[0].startswith('HARNESS_MCP_TOKEN='),
            'Le fichier client doit contenir uniquement le jeton MCP.')
    token = lines[0].partition('=')[2]
    require(re.fullmatch(r'[A-Za-z0-9._~+/-]{32,}=*', token) is not None,
            'Le jeton MCP du client est invalide.')
    return token


def validate_url(value):
    parsed = urlsplit(value)
    require(parsed.scheme in {'http', 'https'} and parsed.hostname and parsed.path == '/mcp'
            and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment,
            'Adresse MCP invalide : une URL HTTP(S) sans identifiant est requise.')
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def rpc_response(response, request_id):
    """Read one bounded JSON-RPC response from JSON or MCP's SSE framing."""
    content_type = response.headers.get('Content-Type', 'application/json').split(';', 1)[0].strip().lower()
    if content_type == 'application/json':
        payload = response.read(MAX_OUTPUT + 1)
        require(len(payload) <= MAX_OUTPUT, 'Réponse MCP trop volumineuse.')
        try:
            return json.loads(payload)
        except ValueError:
            raise LauncherError('Réponse MCP invalide.') from None
    require(content_type == 'text/event-stream', 'Format de réponse MCP non pris en charge.')
    total, data = 0, []
    while total <= MAX_OUTPUT:
        line = response.readline(MAX_OUTPUT + 1 - total)
        if not line:
            break
        total += len(line)
        require(total <= MAX_OUTPUT, 'Réponse MCP trop volumineuse.')
        try:
            text = line.decode('utf-8').rstrip('\r\n')
        except UnicodeDecodeError:
            raise LauncherError('Réponse MCP invalide.') from None
        if not text:
            if not data:
                continue
            try:
                message = json.loads('\n'.join(data))
            except ValueError:
                raise LauncherError('Réponse MCP invalide.') from None
            data = []
            if isinstance(message, dict) and message.get('id') == request_id:
                return message
        elif text.startswith('data:'):
            value = text[5:]
            data.append(value[1:] if value.startswith(' ') else value)
    raise LauncherError('Réponse MCP absente du flux SSE.')


def probe_mcp(url, token):
    """Read authenticated protocol metadata without calling a business capability."""
    opener = build_opener(ProxyHandler({}), NoRedirect())
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
               'Accept': 'application/json, text/event-stream'}
    sequence = 0

    def rpc(method, params, *, notification=False):
        nonlocal sequence
        sequence += 1
        body = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if not notification:
            body['id'] = sequence
        request = Request(url, data=json.dumps(body).encode(), headers=headers, method='POST')
        try:
            with opener.open(request, timeout=3) as response:
                if response.headers.get('Mcp-Session-Id'):
                    headers['Mcp-Session-Id'] = response.headers['Mcp-Session-Id']
                value = None if notification else rpc_response(response, sequence)
        except HTTPError:
            raise LauncherError('Le service MCP répond mais refuse la vérification. Aucun redémarrage effectué.') from None
        except (URLError, TimeoutError, ConnectionError, OSError):
            raise MCPUnavailable('Le service MCP ne répond pas.') from None
        if notification:
            return None
        require(isinstance(value, dict) and value.get('id') == sequence
                and isinstance(value.get('result'), dict) and 'error' not in value,
                'Réponse MCP invalide.')
        return value['result']

    initialized = rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
        'clientInfo': {'name': 'harness-desktop-launcher', 'version': '1'}})
    require(isinstance(initialized.get('serverInfo'), dict)
            and initialized['serverInfo'].get('name') == 'Harness', 'Serveur MCP inattendu.')
    protocol = initialized.get('protocolVersion')
    require(isinstance(protocol, str) and protocol, 'Version du protocole MCP absente.')
    headers['MCP-Protocol-Version'] = protocol
    rpc('notifications/initialized', {}, notification=True)
    names, cursor = [], None
    for _ in range(20):
        listing = rpc('tools/list', {'cursor': cursor} if cursor else {})
        items = listing.get('tools')
        require(isinstance(items, list) and all(isinstance(item, dict)
                and isinstance(item.get('name'), str) for item in items), 'Découverte MCP invalide.')
        names.extend(item['name'] for item in items)
        cursor = listing.get('nextCursor')
        if not cursor:
            break
    require(not cursor and len(names) == len(set(names)) == 78 and 'harness_capabilities' in names,
            'Les 78 outils du harnais ne sont pas tous disponibles.')
    return {'authenticated': True, 'public_tools': len(names)}


def write_private_new(path, content):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(content)


@contextmanager
def launch_lock(operator):
    import fcntl
    path = operator / 'desktop-launch.lock'
    require(not path.is_symlink(), 'Verrou de lancement invalide.')
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LauncherError('Le lancement de Codex bureau est déjà en cours.') from None
        yield
    finally:
        os.close(descriptor)


def pairing_url(value, workspace):
    code = value.get('pairingCode') or value.get('manualPairingCode')
    require(isinstance(code, str) and 4 <= len(code) <= 2048
            and all(32 < ord(char) < 127 for char in code) and '://' not in code,
            'Le code de connexion à Codex bureau est absent ou invalide.')
    expires = value.get('expiresAt')
    if expires is not None:
        try:
            if type(expires) is int:
                valid = expires > time.time()
            else:
                deadline = datetime.fromisoformat(expires.replace('Z', '+00:00'))
                valid = deadline.tzinfo is not None and deadline > datetime.now(timezone.utc)
        except (AttributeError, TypeError, ValueError):
            valid = False
        require(valid, 'Le code de connexion à Codex bureau est expiré ou invalide.')
    return 'codex://settings/connections/remoteControl/add?' + urlencode({
        'pairingCode': code, 'projectPath': str(workspace), 'activate': 'true'})


class Launcher:
    def __init__(self, deployment, docker, *, image=IMAGE, mcp_url=MCP_URL):
        self.root = canonical(deployment, directory=True)
        self.workspace = canonical(self.root / 'client', directory=True)
        self.operator = canonical(self.root / 'operator', directory=True)
        require(stat.S_IMODE(self.operator.stat().st_mode) & 0o077 == 0,
                'Le dossier opérateur doit être privé.')
        require(isinstance(docker, list) and docker and all(isinstance(item, str)
                and item and '\x00' not in item for item in docker), 'Commande Docker invalide.')
        require(isinstance(image, str) and image and not image.startswith('-') and '\x00' not in image,
                'Image client invalide.')
        self.docker, self.image, self.url = docker, image, validate_url(mcp_url)
        self.home = self.operator / 'desktop-home'
        self.env_file = self.operator / 'workspace.client.env'
        self.name = 'harness-desktop-' + hashlib.sha256(str(self.root).encode()).hexdigest()[:12]
        self.labels = {'data-harness.deployment': str(self.root), 'data-harness.role': 'desktop-client'}
        self.container_id = None
        self.environment_id = None

    def seccomp_profile(self):
        path = private_file(self.operator / 'desktop-seccomp.json')
        payload = path.read_bytes()
        require(hashlib.sha256(payload).hexdigest() == SECCOMP_SHA256,
                'Le profil seccomp qualifié est absent ou a changé ; aucun repli permissif.')
        return path, json.loads(payload)

    def validate_files(self):
        token = client_token(self.env_file)
        for filename in ('AGENTS.md', '.codex/config.toml', '.codex/hooks.json'):
            canonical(self.workspace / filename)
        try:
            config = tomllib.loads((self.workspace / '.codex/config.toml').read_text())
            hooks = json.loads((self.workspace / '.codex/hooks.json').read_text())['hooks']
        except (KeyError, TypeError, ValueError):
            raise LauncherError('Le profil client exporté est invalide.') from None
        require(set(config.get('mcp_servers', {})) == {'harness'}, 'Un MCP unique est requis dans ce profil.')
        require(business_policy(config),
                'Le profil métier doit permettre les confirmations MCP humaines et refuser les escalades natives.')
        mcp = config['mcp_servers']['harness']
        require(isinstance(mcp, dict) and mcp.get('url') == self.url
                and mcp.get('bearer_token_env_var') == 'HARNESS_MCP_TOKEN',
                'Le profil MCP ne correspond pas au service de ce déploiement.')
        require(isinstance(hooks, dict) and {'SessionStart', 'UserPromptSubmit', 'PreToolUse',
                'PostToolUse', 'Stop'} <= hooks.keys(), 'Des hooks du harnais sont absents du profil.')
        return token

    def image_id(self):
        result = run([*self.docker, 'image', 'inspect', self.image, '--format', '{{.Id}}'])
        value = result.stdout.strip()
        require(result.returncode == 0 and re.fullmatch(r'sha256:[a-f0-9]{64}', value),
                'L’image qualifiée du harnais est indisponible.')
        return value

    def prepare_home(self):
        self.seccomp_profile()
        if not self.home.exists():
            self.home.mkdir(mode=0o700)
        canonical(self.home, directory=True)
        require(stat.S_IMODE(self.home.stat().st_mode) == 0o700, 'Le home du client doit être privé.')
        codex = self.home / '.codex'
        codex.mkdir(mode=0o700, exist_ok=True)
        canonical(codex, directory=True)
        require(stat.S_IMODE(codex.stat().st_mode) == 0o700, 'Le dossier Codex du client doit être privé.')
        auth = codex / 'auth.json'
        if not auth.exists():
            source = private_file(self.operator / 'workspace-home/.codex/auth.json')
            require(source.stat().st_size <= 1024 * 1024, 'Authentification source trop volumineuse.')
            write_private_new(auth, source.read_bytes())
        private_file(auth)
        config = codex / 'config.toml'
        if not config.exists():
            content = (BUSINESS_NATIVE_TOML + '\n'
                       '[features]\napps = false\nplugins = false\n\n'
                       '[projects.' + json.dumps(str(self.workspace)) + ']\ntrust_level = "trusted"\n')
            write_private_new(config, content.encode())
        self.validate_home()

    def validate_home(self):
        self.seccomp_profile()
        canonical(self.home, directory=True)
        canonical(self.home / '.codex', directory=True)
        require(stat.S_IMODE(self.home.stat().st_mode) == 0o700
                and stat.S_IMODE((self.home / '.codex').stat().st_mode) == 0o700,
                'Le home du client bureau doit être privé.')
        private_file(self.home / '.codex/auth.json')
        config = self.home / '.codex/config.toml'
        private_file(config)
        try:
            values = tomllib.loads(config.read_text())
        except ValueError:
            raise LauncherError('La configuration du client bureau est invalide.') from None
        require(business_policy(values)
                and values.get('features', {}).get('apps') is False
                and values.get('features', {}).get('plugins') is False
                and values.get('projects', {}).get(str(self.workspace), {}).get('trust_level') == 'trusted',
                'La configuration du client bureau a changé ; elle est conservée sans remplacement.')

    def inspect_container(self):
        result = run([*self.docker, 'container', 'inspect', self.name, '--format', INSPECT_FORMAT])
        if result.returncode:
            if 'No such object' in result.stderr or 'No such container' in result.stderr:
                return None
            raise LauncherError('Impossible de vérifier le conteneur bureau.')
        try:
            value = json.loads(result.stdout)
        except ValueError:
            raise LauncherError('Inspection du conteneur invalide.') from None
        require(isinstance(value, dict), 'Inspection du conteneur invalide.')
        return value

    def validate_container(self, info, image_id):
        require(isinstance(info.get('id'), str) and re.fullmatch(r'[a-f0-9]{64}', info['id']),
                'Identité du conteneur invalide.')
        require(info.get('image') == image_id, 'Le conteneur utilise une autre image ; aucune session n’a été arrêtée.')
        require(isinstance(info.get('labels'), dict) and all(info['labels'].get(key) == value
                for key, value in self.labels.items()), 'Le nom du conteneur appartient à un autre déploiement.')
        mounts = info.get('mounts', [])
        expected = {(str(self.workspace), str(self.workspace)), (str(self.home), '/home/tester')}
        require(isinstance(mounts, list) and all(isinstance(item, dict) for item in mounts)
                and len(mounts) == 2 and {(item.get('Source'), item.get('Destination')) for item in mounts} == expected
                and all(item.get('Type') == 'bind'
                        and item.get('RW') is (item.get('Destination') == '/home/tester') for item in mounts),
                'Les montages du conteneur ne correspondent pas au client isolé.')
        options = info.get('security') or []
        cap_drop = info.get('caps_drop') or []
        require(isinstance(options, list) and all(isinstance(item, str) for item in options)
                and isinstance(cap_drop, list) and all(isinstance(item, str) for item in cap_drop),
                'Les protections du conteneur sont invalides.')
        seccomp = [item.partition('=')[2] for item in options if item.startswith('seccomp=')]
        try:
            qualified_seccomp = len(seccomp) == 1 and json.loads(seccomp[0]) == self.seccomp_profile()[1]
        except ValueError:
            qualified_seccomp = False
        require(qualified_seccomp and len(options) == 2,
                'Le filtre seccomp du conteneur ne correspond pas au profil qualifié.')
        require(info.get('readonly') is True and info.get('privileged') is False
                and not info.get('caps_add') and {item.upper() for item in cap_drop} == {'ALL'}
                and any(item in ('no-new-privileges', 'no-new-privileges:true') for item in options)
                and info.get('memory') == MEMORY and info.get('pids') == 256
                and not info.get('ports') and info.get('network') in {'default', 'bridge'}
                and info.get('user') in {'tester', '1000', '1000:1000'}
                and info.get('workdir') == str(self.workspace) and info.get('command') == ['sleep', 'infinity'],
                'Les protections du conteneur ne correspondent pas au déploiement attendu.')
        tmpfs = info.get('tmpfs') or {}
        require(isinstance(tmpfs, dict) and isinstance(tmpfs.get('/tmp'), str),
                'Le stockage temporaire du client est invalide.')
        options = set(tmpfs.get('/tmp', '').split(','))
        require(set(tmpfs) == {'/tmp'} and {'rw', 'nosuid'} <= options
                and bool({'size=256m', 'size=268435456'} & options), 'Le stockage temporaire du client est inattendu.')

    def ensure_container(self, image_id):
        info = self.inspect_container()
        if info is not None:
            self.validate_container(info, image_id)
            if info.get('running') is not True:
                result = run([*self.docker, 'start', info['id']])
                require(result.returncode == 0, 'Le conteneur bureau ne démarre pas.')
        else:
            argv = [*self.docker, 'run', '-d', '--name', self.name, '--hostname', 'harnais-atelier-achats',
                '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--read-only',
                '--security-opt', 'seccomp=' + str(self.seccomp_profile()[0]),
                '--tmpfs', '/tmp:rw,nosuid,size=256m', '--memory', '3g', '--pids-limit', '256']
            for key, value in self.labels.items():
                argv += ['--label', key + '=' + value]
            argv += ['--mount', f'type=bind,src={self.workspace},dst={self.workspace},readonly',
                '--mount', f'type=bind,src={self.home},dst=/home/tester',
                '--env', 'HARNESS_CLIENT_STATE_DIR=/home/tester/.harness-client-state',
                '--env-file', str(self.env_file), '--workdir', str(self.workspace), image_id, 'sleep', 'infinity']
            require(run(argv).returncode == 0, 'Le conteneur bureau n’a pas pu être créé.')
        current = self.inspect_container()
        require(current is not None and current.get('running') is True, 'Le conteneur bureau n’est pas démarré.')
        self.validate_container(current, image_id)
        self.container_id = current['id']

    def ensure_service(self, token):
        try:
            return probe_mcp(self.url, token)
        except MCPUnavailable:
            pass
        serve = canonical(self.root / 'serve')
        log = self.operator / 'desktop-service.log'
        require(not log.is_symlink(), 'Le journal du service est invalide.')
        with log.open('ab') as stream:
            log.chmod(0o600)
            process = subprocess.Popen([str(serve)], stdin=subprocess.DEVNULL, stdout=stream,
                stderr=subprocess.STDOUT, start_new_session=True, env=safe_environment())
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                return probe_mcp(self.url, token)
            except MCPUnavailable:
                if process.poll() is not None:
                    break
                time.sleep(.25)
        raise LauncherError('Le service du harnais ne démarre pas ; consulter le journal opérateur.')

    def preflight_files(self):
        helper = canonical(self.home / '.harness-desktop/desktop_preflight.py')
        receipt = private_file(self.operator / 'desktop-preflight.json')
        try:
            expected = json.loads(receipt.read_text())['sha256']
        except (KeyError, TypeError, ValueError):
            raise LauncherError('Le reçu de vérification du client bureau est invalide.') from None
        require(isinstance(expected, str) and re.fullmatch(r'[a-f0-9]{64}', expected)
                and hashlib.sha256(helper.read_bytes()).hexdigest() == expected,
                'Le programme de vérification du client bureau a changé.')
        return expected

    def preflight_container(self):
        expected = self.preflight_files()
        require(self.container_id is not None, 'Le conteneur doit être vérifié avant ses hooks.')
        value = checked_json([*self.docker, 'exec', self.container_id, '/opt/harness/bin/python', '-I', '-c',
            RUN_PREFLIGHT, '/home/tester/.harness-desktop/desktop_preflight.py', expected,
            '--workspace', str(self.workspace)], label='La vérification des hooks du client bureau a échoué.', timeout=120)
        require(value.get('ok') is True, 'Le client bureau n’a pas validé ses hooks.')
        require(value.get('native_write_protection', {}).get('status') == 'verified'
                and value.get('native_policy', {}).get('sandbox') == 'read-only'
                and value.get('native_policy', {}).get('approval_policy') == BUSINESS_APPROVAL_POLICY
                and value.get('native_policy', {}).get('approvals_reviewer') == 'user'
                and value.get('native_policy', {}).get('native_network') == 'restricted'
                and value.get('managed_policy_protection', {}).get('status') == 'verified'
                and value.get('managed_policy_protection', {}).get('full_access_override') in {'refused', 'constrained'}
                and value.get('managed_policy', {}).get('sandbox_modes') == ['read-only']
                and value.get('managed_policy', {}).get('approval_policies') == [BUSINESS_APPROVAL_POLICY]
                and value.get('managed_policy', {}).get('approvals_reviewers') == ['user'],
                'Le client bureau n’a pas prouvé le refus des écritures natives ; aucun mode permissif de secours.')

    def remote_ready(self):
        require(self.container_id is not None, 'Le conteneur doit être vérifié avant sa connexion.')
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            value = checked_json([*self.docker, 'exec', self.container_id, 'codex', 'remote-control', 'start', '--json'],
                label='La connexion distante de Codex n’a pas démarré.', timeout=45)
            if value.get('status') == 'connected' and value.get('timedOut') is not True:
                require(isinstance(value.get('environmentId'), str) and value['environmentId'],
                        'La connexion distante ne fournit pas son identité.')
                self.environment_id = value['environmentId']
                return
            require(value.get('status') in {'connecting', 'starting'},
                    'La connexion distante de Codex est indisponible.')
            time.sleep(.5)
        raise LauncherError('Codex attend toujours sa connexion distante ; aucun jumelage n’a été lancé.')

    def open_desktop(self, powershell):
        require(self.container_id is not None and self.environment_id,
                'Le client doit être connecté avant son jumelage.')
        pair = checked_json([*self.docker, 'exec', self.container_id, 'codex', 'remote-control', 'pair', '--json'],
                            label='La connexion de Codex bureau n’a pas pu être préparée.')
        require(pair.get('environmentId') == self.environment_id, 'Le jumelage vise une autre connexion distante.')
        url = pairing_url(pair, self.workspace)
        result = checked_json([powershell, '-NoProfile', '-NonInteractive', '-Command', OPEN_DESKTOP],
            input_text=json.dumps({'url': url}), label='Codex bureau n’a pas pu être ouvert.')
        require(result.get('ok') is True, 'Codex bureau n’a pas confirmé la réception du lien.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--deployment', type=Path, required=True)
    parser.add_argument('--docker-command', default='["docker"]', help='JSON argv prefix; no shell expansion')
    parser.add_argument('--image', default=IMAGE)
    parser.add_argument('--mcp-url', default=MCP_URL)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true', help='Read-only validation; do not start services or open the app')
    modes.add_argument('--prepare-only', action='store_true', help='Prepare the isolated client without pairing or opening the app')
    args = parser.parse_args(argv)
    try:
        docker = json.loads(args.docker_command)
        launcher = Launcher(args.deployment, docker, image=args.image, mcp_url=args.mcp_url)
        powershell = shutil.which('powershell.exe')
        require(powershell is not None, 'PowerShell Windows est nécessaire pour ouvrir Codex bureau depuis WSL.')
        app = checked_json([powershell, '-NoProfile', '-NonInteractive', '-Command', CHECK_DESKTOP],
                           label='L’application Codex bureau doit être installée sous Windows.')
        require(app.get('ok') is True, 'L’application Codex bureau est indisponible.')
        token = launcher.validate_files()
        image_id = launcher.image_id()
        if args.check:
            launcher.validate_home()
            launcher.preflight_files()
            info = launcher.inspect_container()
            if info is not None:
                launcher.validate_container(info, image_id)
            readiness = probe_mcp(launcher.url, token)
            print(json.dumps({'ok': True, 'mode': 'check', 'public_tools': readiness['public_tools'],
                              'container_present': info is not None, 'app_opened': False}))
            return 0
        with launch_lock(launcher.operator):
            launcher.prepare_home()
            readiness = launcher.ensure_service(token)
            launcher.ensure_container(image_id)
            launcher.preflight_container()
            launcher.remote_ready()
            if not args.prepare_only:
                launcher.open_desktop(powershell)
        if args.prepare_only:
            print('Le harnais est prêt pour Codex bureau. Aucun jumelage ni message au modèle n’a été envoyé.')
        else:
            print('Connexion au harnais envoyée à Codex bureau. Terminez le jumelage si l’application le demande.')
        return 0
    except (LauncherError, OSError, ValueError) as error:
        # OS/JSON errors can contain file content or sensitive child output.
        message = str(error) if isinstance(error, LauncherError) else 'La préparation de Codex bureau a échoué.'
        print(message, file=__import__('sys').stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
