"""Explicit native protocol compatibility, separate from per-binary admission.

An entry permits a known protocol adapter. Activation still requires receipts
for the exact executable hash, model, options and tool boundary.
"""
from types import MappingProxyType


CODEX_PROTOCOLS = MappingProxyType({
    'codex-cli 0.166.0': ('codex-app-server-device-code-v1', 'codex-0.166-empty-confirmation-v1'),
    'codex-cli 0.167.0': ('codex-app-server-device-code-v1', 'codex-0.167-empty-confirmation-v1'),
})


def codex_auth_protocol(version):
    record = CODEX_PROTOCOLS.get(version) if isinstance(version, str) else None
    return record[0] if record else None


def codex_empty_form_adapter(version):
    record = CODEX_PROTOCOLS.get(version) if isinstance(version, str) else None
    return record[1] if record else None
