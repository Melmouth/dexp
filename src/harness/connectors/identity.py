"""Local, public backend identity descriptors; never connection credentials."""

from __future__ import annotations

from collections.abc import Mapping
import json
import re

from harness.graph.signals import is_sensitive_field, validate_public_text


class ConnectorIdentityError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _public(value, depth=0):
    if depth > 8:
        raise ValueError("Identity descriptor nesting exceeds its bound")
    if value is None or type(value) in (bool, int):
        return value
    if isinstance(value, str):
        return validate_public_text(value, "connector identity", maximum=4096, empty=True)
    if isinstance(value, (list, tuple)) and len(value) <= 256:
        return [_public(item, depth + 1) for item in value]
    if isinstance(value, Mapping) and len(value) <= 256:
        result = {}
        for key, item in value.items():
            validate_public_text(key, "connector identity key", maximum=128)
            if (
                is_sensitive_field(key)
                or re.search(r"(?i)password|passwd|credential|secret|token|authorization|dsn", key)
            ) and item is not None:
                raise ValueError("Identity must not contain credentials or credential references")
            result[key] = _public(item, depth + 1)
        return result
    raise ValueError("Identity descriptor must contain bounded public JSON")


def source_identity(connector, *, operator_namespace=None):
    """Return an independently validated descriptor from a trusted factory port.

    An explicit operator namespace is the compatibility fallback when the plugin
    has no endpoint descriptor. The product retains its existing builtin scope
    identities and can merge this result with its known driver coordinates.
    """
    try:
        if operator_namespace is not None:
            namespace = validate_public_text(operator_namespace, "operator namespace", maximum=256)
        else:
            namespace = None
        descriptor = getattr(connector, "identity_contract", None)
        if descriptor is None:
            if namespace is None:
                raise ConnectorIdentityError(
                    "source_namespace_required",
                    "A stable operator namespace or backend identity contract is required",
                )
            return {"operator_namespace": namespace}
        if not isinstance(descriptor, Mapping) or not descriptor:
            raise ValueError("Connector identity contract must be a nonempty public mapping")
        result = _public(descriptor)
        if namespace is not None:
            result["operator_namespace"] = namespace
        if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()) > 16384:
            raise ValueError("Connector identity contract exceeds its bound")
        return result
    except ConnectorIdentityError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ConnectorIdentityError(
            "source_identity_unavailable", "The connector public endpoint identity could not be verified"
        ) from None
