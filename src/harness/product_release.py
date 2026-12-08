"""Signed product bundles and conservative operator-owned state recovery.

This module never starts client infrastructure, models, or migrations. A bundle
activation only changes a release pointer. State recovery always targets a new
directory, so newer business knowledge cannot be overwritten by a rollback.
"""
from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager, nullcontext
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import tempfile
from typing import Iterator
import zipfile


class ProductReleaseError(ValueError):
    pass


def product_manifest() -> dict:
    return json.loads(Path(__file__).with_name('product_manifest.json').read_text(encoding='utf-8'))


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def _regular(root: Path, name: str) -> Path:
    if not isinstance(name, str) or not name or '\\' in name or ':' in name:
        raise ProductReleaseError('Invalid artifact path')
    relative = PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts or str(relative) != name:
        raise ProductReleaseError('Invalid artifact path')
    path = root.joinpath(*relative.parts)
    cursor = path
    while cursor != root:
        if cursor.is_symlink():
            raise ProductReleaseError('Symlinks are forbidden in managed product files')
        cursor = cursor.parent
    if root.is_symlink():
        raise ProductReleaseError('Symlink root is forbidden')
    return path


def _safe_root(path: Path) -> Path:
    path = Path(path).absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ProductReleaseError('Symlink ancestor in a protected product root')
    return path


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, sort_keys=True, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def sign_manifest(value: dict, private_key: Path) -> dict:
    """Sign an artifact inventory using an operator-provided Ed25519 PEM key."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = serialization.load_pem_private_key(private_key.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ProductReleaseError('An Ed25519 publisher key is required')
    unsigned = {k: v for k, v in value.items() if k != 'signature'}
    return {**unsigned, 'signature': {
        'algorithm': 'Ed25519', 'value': base64.b64encode(key.sign(_canonical(unsigned))).decode(),
    }}


def verify_bundle(root: Path, public_key: Path | None = None, *, qualification: bool = False) -> dict:
    root = _safe_root(root)
    manifest_path = _regular(root, 'product-release.json')
    value = json.loads(manifest_path.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('schema_version') != 1:
        raise ProductReleaseError('Unsupported product release manifest')
    if value.get('product') != 'data-harness-product':
        raise ProductReleaseError('Unexpected product')
    signature = value.get('signature')
    if signature is not None and not isinstance(signature, dict):
        raise ProductReleaseError('Invalid publisher signature descriptor')
    if signature is None:
        if not qualification:
            raise ProductReleaseError('Unsigned product; qualification mode must be explicit')
    else:
        if public_key is None:
            raise ProductReleaseError('A trusted publisher public key is required')
        try:
            signature_bytes = base64.b64decode(signature['value'], validate=True)
            if signature.get('algorithm') != 'Ed25519':
                raise ProductReleaseError('Unsupported publisher signature')
            _verify_ed25519(public_key, signature_bytes,
                            _canonical({k: v for k, v in value.items() if k != 'signature'}))
        except (KeyError, TypeError, ValueError):
            raise ProductReleaseError('Invalid publisher signature') from None
    files = value.get('files')
    if not isinstance(files, dict) or not files:
        raise ProductReleaseError('Missing artifact inventory')
    for name, expected in files.items():
        path = _regular(root, name)
        if (not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected)
                or not path.is_file() or digest(path) != expected):
            raise ProductReleaseError('Product artifact integrity check failed')
    actual = set()
    for path in root.rglob('*'):
        _regular(root, path.relative_to(root).as_posix())
        if path.is_file() and path != manifest_path:
            actual.add(path.relative_to(root).as_posix())
    if actual != set(files):
        raise ProductReleaseError('Unlisted or missing product artifact')
    identity = value.get('version')
    if not isinstance(identity, str) or not re.fullmatch(r'[0-9A-Za-z.+_-]{1,80}', identity):
        raise ProductReleaseError('Invalid product version')
    return value


def _verify_ed25519(public_key: Path, signature: bytes, payload: bytes) -> None:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        executable = shutil.which('openssl')
        if not executable:
            raise ProductReleaseError('Install OpenSSL with Ed25519 support before bootstrapping') from None
        key_info = subprocess.run([executable, 'pkey', '-pubin', '-in', str(public_key), '-text', '-noout'],
                                  capture_output=True, check=False, timeout=15)
        if key_info.returncode or b'ED25519' not in key_info.stdout.upper():
            raise ProductReleaseError('An Ed25519 publisher public key is required')
        with tempfile.TemporaryDirectory(prefix='publisher-verify-') as temporary:
            message, signed = Path(temporary) / 'message', Path(temporary) / 'signature'
            message.write_bytes(payload); signed.write_bytes(signature)
            verified = subprocess.run([executable, 'pkeyutl', '-verify', '-pubin', '-inkey', str(public_key),
                                       '-rawin', '-in', str(message), '-sigfile', str(signed)],
                                      capture_output=True, check=False, timeout=15)
        if verified.returncode:
            raise ProductReleaseError('Invalid publisher signature')
        return
    try:
        key = serialization.load_pem_public_key(public_key.read_bytes())
        if not isinstance(key, Ed25519PublicKey):
            raise ProductReleaseError('An Ed25519 publisher public key is required')
        key.verify(signature, payload)
    except InvalidSignature:
        raise ProductReleaseError('Invalid publisher signature') from None


def stage_verified_bundle(root: Path, destination: Path, expected: dict, *,
                          public_key: Path | None = None, qualification: bool = False) -> dict:
    """Copy an admitted inventory into a NEW private root and recheck its identity.

    No executable or dependency may be consumed from the mutable candidate after
    admission. The caller owns the private staging parent and its lifetime.
    """
    root, destination = _safe_root(root), _safe_root(destination)
    if destination.exists():
        raise ProductReleaseError('Verified staging requires a new private directory')
    destination.mkdir(mode=0o700)
    try:
        for name in [*expected['files'], 'product-release.json']:
            source = _regular(root, name)
            target = _regular(destination, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        staged = verify_bundle(destination, public_key, qualification=qualification)
        if _canonical(staged) != _canonical(expected):
            raise ProductReleaseError('Candidate product identity changed during admission')
        return staged
    except BaseException:
        shutil.rmtree(destination)
        raise


@contextmanager
def _lock(root: Path) -> Iterator[None]:
    lock = _regular(root, '.product-operation.lock')
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ProductReleaseError('Another product operation is active; inspect the operation journal') from None
    try:
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(str(os.getpid()))
        yield
    finally:
        lock.unlink(missing_ok=True)


def activate_bundle(root: Path, prefix: Path, *, public_key: Path | None = None,
                    qualification: bool = False, current_state_schema: int = 1,
                    operation_lock_held: bool = False) -> dict:
    """Stage verified immutable files and atomically activate their manifest only."""
    value = verify_bundle(root, public_key, qualification=qualification)
    if value.get('state_schema') != current_state_schema:
        raise ProductReleaseError('A reviewed state migration is required before activation')
    prefix = _safe_root(prefix)
    if prefix.is_symlink():
        raise ProductReleaseError('Invalid product prefix')
    marker = _regular(prefix, '.harness-product.json')
    if prefix.exists() and any(prefix.iterdir()) and not marker.is_file():
        raise ProductReleaseError('Refusing unmanaged nonempty product prefix')
    prefix.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not marker.exists():
        _atomic_json(marker, {'product': 'data-harness-product', 'schema_version': 1})
    elif json.loads(marker.read_text()).get('product') != 'data-harness-product':
        raise ProductReleaseError('Invalid managed prefix marker')
    inventory_hash = hashlib.sha256(_canonical(value)).hexdigest()
    release_id = value['version'] + '-' + inventory_hash[:16]
    destination = _regular(prefix, 'releases/' + release_id)
    pointer = {'schema_version': 1, 'release': release_id, 'state_schema': current_state_schema,
               'manifest_sha256': inventory_hash, 'version': value['version']}
    with nullcontext() if operation_lock_held else _lock(prefix):
        journal = _regular(prefix, 'operation.json')
        _atomic_json(journal, {'phase': 'staging', 'candidate': pointer})
        destination.parent.mkdir(exist_ok=True)
        if destination.exists():
            staged_manifest = verify_bundle(destination, public_key, qualification=qualification)
            if hashlib.sha256(_canonical(staged_manifest)).hexdigest() != inventory_hash:
                raise ProductReleaseError('Staged product identity changed during admission')
        else:
            temporary = Path(tempfile.mkdtemp(prefix='.candidate-', dir=destination.parent))
            try:
                payload = temporary / 'payload'
                stage_verified_bundle(root, payload, value, public_key=public_key,
                                      qualification=qualification)
                os.replace(payload, destination)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
        _atomic_json(journal, {'phase': 'prepared', 'candidate': pointer})
        active_pointer = _regular(prefix, 'current-product.json')
        previous = json.loads(active_pointer.read_text()) if active_pointer.exists() else None
        try:
            _atomic_json(active_pointer, pointer)
            _atomic_json(journal, {'phase': 'activated', 'candidate': pointer})
        except BaseException:
            try:
                if previous is not None:
                    _atomic_json(active_pointer, previous)
                else:
                    active_pointer.unlink(missing_ok=True)
            except OSError:
                raise ProductReleaseError('Activation pointer recovery incomplete; inspect the active manifest and journal') from None
            try:
                _atomic_json(journal, {'phase': 'failed_pointer_restored', 'candidate': pointer,
                                       'active': previous})
            except OSError:
                pass
            raise
    return pointer


def snapshot_sqlite_database(source_path:Path,target:Path,*,exclude_ephemeral=False):
    """One SQLite API snapshot implementation, shared by operator archives."""
    from harness.persistence.revisions import HEAD
    with closing(sqlite3.connect(Path(source_path).as_uri()+'?mode=ro',uri=True)) as source:
        with closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
            if exclude_ephemeral:
                tables={row[0] for row in destination.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                revision=destination.execute('SELECT version_num FROM alembic_version').fetchone()[0] if 'alembic_version' in tables else None
                if revision not in (None,'0001_state_baseline','0002_state_contracts','0003_product_industrialization','0004_catalog_maintenance','0005_conversation_artifacts','0006_module_synergy','0007_knowledge_retention',HEAD):
                    raise ProductReleaseError('Unknown SQLite state revision')
                # Scrub only the archive copy under its existing writer fence;
                # a pre-upgrade backup must not claim the new schema revision.
                destination.create_function('harness_writer_revision',0,lambda:revision or HEAD)
                for table in ('private_auth_state','provider_logins','local_auth_tokens'):
                    if table in tables:destination.execute('DELETE FROM '+table)
                destination.commit()
            if destination.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise ProductReleaseError('Backup integrity check failed')
    Path(target).chmod(0o600)


def backup_state(state: Path, output: Path, *, quiescent: bool = False) -> dict:
    """Back up databases consistently after explicitly stopping all state writers.

    Native credentials and homes are deliberately not collected. Each SQLite is
    backed up through SQLite's API (including WAL), never by copying its main file.
    Cross-database consistency requires quiescence verified by the operator.
    """
    if not quiescent:
        raise ProductReleaseError('Stop state writers and explicitly confirm quiescence')
    state, output = _safe_root(state), _safe_root(output)
    if not state.is_dir() or state.is_symlink():
        raise ProductReleaseError('Invalid state root')
    if output.exists() or state == output or state in output.parents:
        raise ProductReleaseError('Backup must target a new directory outside the active state')
    paths = []
    for path in state.rglob('*'):
        relative = path.relative_to(state)
        if any(part in {'workers', 'credentials', 'auth', 'secrets', '.codex', '.claude'} for part in relative.parts):
            continue
        if path.is_symlink():
            raise ProductReleaseError('Symlink in state; refusing an ambiguous backup')
        if path.is_file() and path.name in product_manifest()['state_database_names']:
            paths.append((path, relative))
    if not paths:
        raise ProductReleaseError('No managed databases found to back up')
    with ExitStack() as stack:
        # Keep shared ownership locks until all database snapshots are complete.
        # This also prevents a product server from starting halfway through.
        for owner in state.rglob('.owner.lock'):
            if any(part in {'workers', 'credentials', 'auth', 'secrets', '.codex', '.claude'}
                   for part in owner.relative_to(state).parts):
                continue
            _regular(state, owner.relative_to(state).as_posix())
            stream = stack.enter_context(owner.open('rb'))
            try:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except (ImportError, BlockingIOError):
                raise ProductReleaseError('Product server is active; stop writers before backup') from None
        output.mkdir(parents=True, mode=0o700)
        inventory = {}
        try:
            for path, relative in paths:
                target = output / relative
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                snapshot_sqlite_database(path,target)
                inventory[relative.as_posix()] = digest(target)
            manifest = {'schema_version': 1, 'scope': 'managed_databases_only',
                        'native_credentials_included': False, 'files': inventory}
            _atomic_json(output / 'state-backup.json', manifest)
            return manifest
        except BaseException:
            shutil.rmtree(output)
            raise


def backup_config_state(config_path: Path, output: Path, *, quiescent: bool = False,connector_registry=None) -> dict:
    """Discover all configured product/workspace state roots without connecting."""
    from harness.config import Config
    from harness.product.config import ProductConfig
    if not quiescent:
        raise ProductReleaseError('Stop state writers and explicitly confirm quiescence')
    config = ProductConfig.load(config_path)
    roots = {_safe_root(config.state)}
    for workspace in config.workspaces:
        if workspace.config_path is not None:
            roots.add(_safe_root(Config.load(workspace.config_path,connector_registry=connector_registry).state))
    # An outer root already includes its managed descendants.
    roots = sorted(root for root in roots if not any(parent in roots for parent in root.parents))
    output = _safe_root(output)
    if output.exists() or any(root == output or root in output.parents for root in roots):
        raise ProductReleaseError('Backup collection must be new and outside every state root')
    with ExitStack() as stack:
        for root in roots:
            if not root.is_dir():
                raise ProductReleaseError('A configured state root is missing; backup would be incomplete')
            for owner in root.rglob('.owner.lock'):
                if any(part in {'workers', 'credentials', 'auth', 'secrets', '.codex', '.claude'}
                       for part in owner.relative_to(root).parts):
                    continue
                _regular(root, owner.relative_to(root).as_posix())
                lock = stack.enter_context(owner.open('rb'))
                try:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except (ImportError, BlockingIOError):
                    raise ProductReleaseError('Product server is active; stop writers before backup') from None
        output.mkdir(parents=True, mode=0o700)
        try:
            states = []
            for index, root in enumerate(roots):
                alias = f'state-{index:03d}'
                item = backup_state(root, output / alias, quiescent=True)
                states.append({'path': alias, 'source_root': str(root), 'database_count': len(item['files'])})
            manifest = {'schema_version': 1, 'scope': 'configured_state_roots', 'states': states,
                        'native_credentials_included': False}
            _atomic_json(output / 'state-set.json', manifest)
            return manifest
        except BaseException:
            shutil.rmtree(output)
            raise


def restore_state(backup: Path, target: Path) -> dict:
    """Restore only into a fresh inspection directory, never over active state."""
    backup, target = _safe_root(backup), _safe_root(target)
    complete=backup/'manifest.json'
    if complete.is_file():
        value=json.loads(_regular(backup,'manifest.json').read_text())
        if value.get('kind')=='sqlite_product' and value.get('version')==4:
            raise ProductReleaseError('A complete SQLite product archive requires restore-state --config TARGET_CONFIG; restore --target is database inspection only')
    collection = _regular(backup, 'state-set.json')
    if collection.is_file():
        value = json.loads(collection.read_text())
        if (value.get('schema_version') != 1 or value.get('scope') != 'configured_state_roots'
                or not isinstance(value.get('states'), list) or not value['states'] or target.exists()):
            raise ProductReleaseError('Invalid state collection or existing restoration target')
        if any(not isinstance(state, dict) or not isinstance(state.get('path'), str) for state in value['states']):
            raise ProductReleaseError('Invalid state collection entry')
        paths = [state['path'] for state in value['states']]
        if len(set(paths)) != len(paths):
            raise ProductReleaseError('Duplicate state collection entry')
        for name in paths:
            _regular(backup, name)
            _regular(target, name)
        target.mkdir(parents=True, mode=0o700)
        try:
            restored = sum(restore_state(_regular(backup, name), _regular(target, name))['restored'] for name in paths)
            _atomic_json(target / 'restoration-inventory.json', value)
            return {'restored': restored, 'states': len(paths), 'scope': 'inspection_only', 'active_state_changed': False}
        except BaseException:
            shutil.rmtree(target)
            raise
    manifest = json.loads(_regular(backup, 'state-backup.json').read_text())
    if manifest.get('schema_version') != 1 or manifest.get('scope') != 'managed_databases_only':
        raise ProductReleaseError('Unsupported state backup')
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        raise ProductReleaseError('Empty backup inventory')
    for name, expected in files.items():
        source = _regular(backup, name)
        if not source.is_file() or digest(source) != expected:
            raise ProductReleaseError('State backup integrity check failed')
    if target.exists():
        raise ProductReleaseError('Restore target already exists; active state must never be overwritten')
    target.mkdir(parents=True, mode=0o700)
    try:
        for name in files:
            source = _regular(backup, name)
            destination = _regular(target, name)
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(source, destination)
            destination.chmod(0o600)
    except BaseException:
        shutil.rmtree(target)
        raise
    return {'restored': len(files), 'scope': 'inspection_only', 'active_state_changed': False}


def extract_product_archive(archive: Path, target: Path) -> Path:
    """Bounded extraction with aliases/traversal rejected before any write."""
    target = _safe_root(target)
    if target.exists():
        raise ProductReleaseError('Archive extraction target must be new')
    with zipfile.ZipFile(archive) as zipped:
        infos = zipped.infolist()
        if len(infos) > 100000 or sum(item.file_size for item in infos) > 4 * 1024**3:
            raise ProductReleaseError('Product archive exceeds extraction limits')
        seen = set()
        for item in infos:
            name = item.filename.rstrip('/')
            _regular(target, name)
            if name in seen or (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise ProductReleaseError('Duplicate or aliased archive member')
            seen.add(name)
        target.mkdir(parents=True, mode=0o700)
        try:
            for item in infos:
                name = item.filename.rstrip('/')
                path = _regular(target, name)
                if item.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with zipped.open(item) as source, path.open('xb') as dest:
                        shutil.copyfileobj(source, dest)
        except BaseException:
            shutil.rmtree(target)
            raise
    return target
