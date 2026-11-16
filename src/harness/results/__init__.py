"""Shared backend result contracts, independent of transport and model hosts."""

from .contracts import (
    bind_registry, is_tool_result, output_schema_for, result_wire_schema,
    tool_result_schema, validate_tool_result,
)

__all__ = [
    'bind_registry', 'is_tool_result', 'output_schema_for', 'result_wire_schema',
    'tool_result_schema', 'validate_tool_result',
]
