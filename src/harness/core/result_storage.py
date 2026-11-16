"""Separate operator storage capacity from inline delivery/context limits."""
from __future__ import annotations


def storage_policy(value=None):
    if value is None:
        value = {}
    if not isinstance(value, dict) or set(value) - {'inline_max_bytes','stored_max_bytes'}:
        raise ValueError('Unknown result storage setting')
    inline = value.get('inline_max_bytes', 1_000_000)
    stored = value.get('stored_max_bytes', 64 * 1024 * 1024)
    if (type(inline) is not int or type(stored) is not int
            or not 256 <= inline <= stored <= 128 * 1024 * 1024):
        raise ValueError('Result byte limits require 256 <= inline <= stored <= 128 MiB')
    return {'inline_max_bytes': inline, 'stored_max_bytes': stored}
