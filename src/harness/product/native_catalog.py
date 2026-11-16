"""Admit the exact MCP catalog selected by the trusted product server."""
from __future__ import annotations

from collections.abc import Mapping

from harness.clients.governed import active

from .native_policy import ProviderAdmissionError


# These capabilities exist only in the versioned product composition. The
# standalone probe keeps its exact catalog, and a governed binding can add
# only these explicit names after the product has applied its live permissions.
_PRODUCT_TOOLS = frozenset({'document_render'})


def _names(values, code):
    if (not isinstance(values, (list, tuple)) or not values
            or any(not isinstance(value, str) or not value for value in values)
            or len(values) != len(set(values))):
        raise ProviderAdmissionError(code)
    return frozenset(values)


def admit_catalog(profile, binding, actual, *, error_code):
    """Return admitted names after exact discovery and qualification checks."""
    settings = getattr(profile, 'settings', None)
    if not isinstance(settings, Mapping):
        raise ProviderAdmissionError(error_code)
    qualified = _names(settings.get('mcp_tool_names'), error_code)
    discovered = _names(actual, error_code)
    expected = qualified
    if active(binding):
        expected = _names(binding.get('mcp_tool_names'), error_code)
        if not expected <= qualified | _PRODUCT_TOOLS:
            raise ProviderAdmissionError(error_code)
    if discovered != expected:
        raise ProviderAdmissionError(error_code)
    return discovered
