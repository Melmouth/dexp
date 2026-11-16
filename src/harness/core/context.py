"""Bounded context selection with explicit provenance and truncation metadata."""
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class ContextItem:
    source: str
    text: str
    priority: int = 0


@dataclass(frozen=True)
class ContextSelection:
    text: str
    included_sources: tuple[str, ...]
    omitted_sources: tuple[str, ...]
    characters: int


def select_context(items: Iterable[ContextItem], max_characters: int = 12000) -> ContextSelection:
    """Select whole snippets. Character budgets are explicit, not token estimates."""
    if type(max_characters) is not int or max_characters < 0:
        raise ValueError('max_characters must be nonnegative')
    selected, included, omitted = [], [], []
    used = 0
    for item in sorted(items, key=lambda item: item.priority, reverse=True):
        block = f'[Source: {item.source}]\n{item.text}\n'
        if used + len(block) <= max_characters:
            selected.append(block)
            included.append(item.source)
            used += len(block)
        else:
            omitted.append(item.source)
    return ContextSelection(''.join(selected), tuple(included), tuple(omitted), used)
