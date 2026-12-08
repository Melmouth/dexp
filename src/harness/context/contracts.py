"""Model-facing tool declarations, separate from MCP transport metadata."""
from __future__ import annotations

from copy import deepcopy


def model_tool_contracts(schemas):
    """Return exactly the declared inputs shared by native context accounting.

    Output schemas, icons, annotations and private MCP metadata remain on the
    transport objects. They are not part of the function declarations supplied
    to the model. Copy inputs so callers cannot mutate an admitted catalogue.
    """
    values = list(schemas.values()) if isinstance(schemas, dict) else schemas
    if (not isinstance(values, (list, tuple)) or any(
            not isinstance(item, dict) or not isinstance(item.get('name'), str)
            or not isinstance(item.get('inputSchema'), dict)
            or 'description' in item and not isinstance(item['description'], str)
            for item in values)):
        raise ValueError('Invalid model tool declarations')
    return [{key: deepcopy(item[key]) for key in ('name', 'description', 'inputSchema')
             if key in item} for item in values]
