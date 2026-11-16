"""Compatibility import for the shared, provider-neutral SQL observation domain."""

from harness.relations.observations import (
    GENERIC_SCOPE_DESCRIPTION,
    inspect_statement,
    observe_joins,
    predicate_key,
    relation_key,
)

__all__ = ["GENERIC_SCOPE_DESCRIPTION", "inspect_statement", "observe_joins", "predicate_key", "relation_key"]
