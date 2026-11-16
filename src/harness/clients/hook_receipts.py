"""Record only verified hook-trust configuration changes made by the operator preflight."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import tomllib


class HookTrustError(ValueError):
    pass


def fingerprint(payload):
    return hashlib.sha256(payload).hexdigest()


def apply_trusted_hooks(document, hooks):
    expected = deepcopy(document)
    if not isinstance(hooks, list) or not 1 <= len(hooks) <= 5:
        raise HookTrustError('A trust receipt must describe the verified hook batch')
    seen = set()
    for hook in hooks:
        if (not isinstance(hook, dict) or set(hook) != {'key', 'trusted_hash'}
                or any(not isinstance(value, str) or not value or len(value) > 1024 for value in hook.values())
                or hook['key'] in seen):
            raise HookTrustError('Invalid or duplicate trusted hook')
        seen.add(hook['key'])
        expected.setdefault('hooks', {}).setdefault('state', {}).setdefault(hook['key'], {})['trusted_hash'] = hook['trusted_hash']
    return expected


class HookTrustJournal:
    """An operator-owned audit receipt, never an authorization for a model action."""

    def __init__(self, config_path: Path, receipt_path: Path):
        self.config, self.receipt = Path(config_path), Path(receipt_path)
        for path in (self.config, self.receipt):
            if path.resolve() != path.absolute() or path.is_symlink():
                raise HookTrustError('Hook trust paths must not use aliases')
        if not self.config.is_file() or not self.receipt.parent.is_dir():
            raise HookTrustError('Hook trust requires the dedicated desktop home')
        self.before = self.config.read_bytes()
        if len(self.before) > 1024 * 1024:
            raise HookTrustError('Hook trust configuration is oversized')
        self.document = tomllib.loads(self.before.decode())

    def record(self, hooks):
        after = self.config.read_bytes()
        if len(after) > 1024 * 1024 or tomllib.loads(after.decode()) != apply_trusted_hooks(self.document, hooks):
            raise HookTrustError('Configuration changed outside the verified hook trust batch')
        update = {'before_sha256': fingerprint(self.before), 'after_sha256': fingerprint(after), 'hooks': hooks}
        record = {'schema_version': 1, 'config_path': str(self.config), 'updates': []}
        if self.receipt.exists():
            if self.receipt.is_symlink() or self.receipt.stat().st_size > 1024 * 1024:
                raise HookTrustError('Hook trust receipt is invalid')
            record = json.loads(self.receipt.read_text())
            if (set(record) != {'schema_version', 'config_path', 'updates'} or record['schema_version'] != 1
                    or record['config_path'] != str(self.config) or not isinstance(record['updates'], list)
                    or len(record['updates']) >= 128):
                raise HookTrustError('Hook trust receipt has an unexpected format')
            if record['updates'] and record['updates'][-1]['after_sha256'] != update['before_sha256']:
                # Another operator configuration change starts a distinct chain.
                # Old receipts remain in the previous activation's backup.
                record['updates'] = []
        record['updates'].append(update)
        descriptor, temporary = tempfile.mkstemp(prefix='.hook-trust-', dir=self.receipt.parent)
        try:
            with os.fdopen(descriptor, 'w') as stream:
                json.dump(record, stream, sort_keys=True)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.receipt)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return update
