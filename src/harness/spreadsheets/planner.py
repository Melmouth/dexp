"""Conservative physical plans for the existing declarative workbook contract.

Only an immediately consumed values-only copy can remain a logical view. No
operation is reordered or removed from its analytical report; workbook-dependent
admission is performed by the workbook adapter before execution.
"""

from __future__ import annotations

from dataclasses import dataclass

from .contracts import LEGACY_SHEET_OPERATIONS, WORKBOOK_OPERATIONS


@dataclass(frozen=True)
class AggregateCopy:
    start: int
    end: int
    destination: str


def aggregate_copy(operations: list[dict], index: int) -> AggregateCopy | None:
    operation = operations[index]
    if operation.get("op") != "copy_sheet" or operation.get("values_only") is not True:
        return None
    destination = operation.get("name")
    if not isinstance(destination, str) or index + 1 == len(operations):
        return None
    first = operations[index + 1]
    selected = first.get("sheet")
    if selected not in (None, destination):
        return None
    end, aggregated = index, False
    for cursor in range(index + 1, len(operations)):
        item = operations[cursor]
        same_selection = all(item.get(key) == first.get(key)
                             for key in ("sheet", "source_range", "header_row", "table_name"))
        if not same_selection:
            break
        if item.get("op") not in {"filter_rows", "aggregate_rows", "sort_rows"}:
            # Do not split the original logical tabular batch. Its subsequent
            # operations still depend on the original row/cell provenance.
            if item.get("op") not in WORKBOOK_OPERATIONS | LEGACY_SHEET_OPERATIONS:
                return None
            break
        if any(key in item for key in ("source_range", "header_row", "table_name")):
            return None
        end = cursor
        aggregated |= item["op"] == "aggregate_rows"
    return AggregateCopy(index, end, destination) if aggregated else None
