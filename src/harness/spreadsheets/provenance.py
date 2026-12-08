"""Exact spreadsheet provenance stored independently from Python cell objects.

Identity rows share their column mapping. Aggregate origins keep ordered unique
coordinates as packed integers; origin dataclasses are constructed on demand.
Neither representation samples dependencies or changes the logical ref count.
"""
from __future__ import annotations

from array import array
from collections.abc import Sequence
from itertools import chain, islice


class ProvenanceLimitError(ValueError):
    """The complete ordered dependency set would exceed its logical budget."""


class _SequenceEquality:
    __slots__ = ()

    def __eq__(self, other):
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(left == right for left, right in zip(self, other))

    __hash__ = None


class SourceCellRow(_SequenceEquality, Sequence):
    """One source row and shared source-column identities, plus derived cells."""
    __slots__ = ('source', 'row', 'columns', 'origin_type', '_extra')

    def __init__(self, source, row, columns, origin_type):
        self.source, self.row, self.columns = source, row, columns
        self.origin_type, self._extra = origin_type, None

    def __len__(self):
        return len(self.columns) + (len(self._extra) if self._extra is not None else 0)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self))) ]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        if index >= len(self.columns):
            return self._extra[index - len(self.columns)]
        column = self.columns[index]
        return () if column is None else (self.origin_type(self.source, self.row, column),)

    def append(self, origins):
        if self._extra is None:
            self._extra = []
        self._extra.append(origins)

    @property
    def reference_count(self):
        return sum(column is not None for column in self.columns) + (
            sum(len(value) for value in self._extra) if self._extra is not None else 0)

    def cell_reference_count(self, index):
        if index < len(self.columns):
            return int(self.columns[index] is not None)
        return len(self._extra[index - len(self.columns)])

    def select(self, indices):
        if self._extra is None:
            return SourceCellRow(self.source, self.row, tuple(self.columns[i] for i in indices), self.origin_type)
        return ProjectedCellRow(self, tuple(indices))


class ProjectedCellRow(_SequenceEquality, Sequence):
    """A column projection retaining its parent's complete cell dependencies."""
    __slots__ = ('_parent', '_indices', '_extra')

    def __init__(self, parent, indices):
        self._parent, self._indices, self._extra = parent, indices, None

    def __len__(self):
        return len(self._indices) + (len(self._extra) if self._extra is not None else 0)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        if index >= len(self._indices):
            return self._extra[index - len(self._indices)]
        source_index = self._indices[index]
        return () if source_index is None else self._parent[source_index]

    def append(self, origins):
        if self._extra is None:
            self._extra = []
        self._extra.append(origins)

    def cell_reference_count(self, index):
        if index >= len(self._indices):
            return len(self._extra[index - len(self._indices)])
        source_index = self._indices[index]
        if source_index is None:
            return 0
        if isinstance(self._parent, (SourceCellRow, ProjectedCellRow)):
            return self._parent.cell_reference_count(source_index)
        return len(self._parent[source_index])

    @property
    def reference_count(self):
        return sum(self.cell_reference_count(index) for index in range(len(self)))

    def select(self, indices):
        if self._extra is None:
            return ProjectedCellRow(self._parent, tuple(self._indices[i] for i in indices))
        return ProjectedCellRow(self, tuple(indices))


class PackedOrigins(_SequenceEquality, Sequence):
    """An immutable ordered set of row/column/cell origin coordinates.

    A coordinate uses a 32-bit group index and a 32-bit source-row index. Current
    public limits are far below those bounds; an explicit overflow is preferable
    to truncating an origin. Column origins have a zero row component.
    """
    __slots__ = ('_groups', '_codes', '_origin_type', '_kind')

    def __init__(self, groups, codes, origin_type, kind):
        self._groups, self._codes = tuple(groups), codes
        self._origin_type, self._kind = origin_type, kind

    def __len__(self):
        return len(self._codes)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        code = self._codes[index]
        source, column = self._groups[code >> 32]
        row = code & 0xFFFFFFFF
        if self._kind == 'cell':
            return self._origin_type(source, row, column)
        if self._kind == 'row':
            return self._origin_type(source, row)
        return self._origin_type(source, column)


def compact_unique(values, *, maximum=None):
    """Deduplicate complete origin coordinates in their first occurrence order."""
    iterator = iter(values)
    prefix = tuple(islice(iterator, 5))
    if len(prefix) < 5:
        result = tuple(dict.fromkeys(prefix))
        if maximum is not None and len(result) > maximum:
            raise ProvenanceLimitError()
        return result
    groups, group_ids, seen, codes = [], {}, set(), array('Q')
    origin_type, kind = None, None
    for value in chain(prefix, iterator):
        current_kind = 'cell' if hasattr(value, 'row') and hasattr(value, 'column') else (
            'row' if hasattr(value, 'row') else 'column')
        if origin_type is None:
            origin_type, kind = type(value), current_kind
        elif type(value) is not origin_type or current_kind != kind:
            raise TypeError('Provenance must contain one origin type')
        key = (value.source, getattr(value, 'column', None))
        group = group_ids.get(key)
        if group is None:
            group = len(groups)
            group_ids[key] = group
            groups.append(key)
        row = getattr(value, 'row', 0)
        if type(row) is not int or not 0 <= row <= 0xFFFFFFFF or group > 0xFFFFFFFF:
            raise OverflowError('Provenance coordinate exceeds its storage bounds')
        code = (group << 32) | row
        if code not in seen:
            if maximum is not None and len(codes) >= maximum:
                raise ProvenanceLimitError()
            seen.add(code)
            codes.append(code)
    result = PackedOrigins(groups, codes, origin_type, kind)
    return tuple(result) if len(result) <= 4 else result


def reference_count(rows):
    """Count logical dependencies without expanding identity rows."""
    return sum(row.reference_count if isinstance(row, (SourceCellRow, ProjectedCellRow))
               else sum(len(cell) for cell in row) for row in rows)


def select_cell_row(row, indices):
    return row.select(indices) if isinstance(row, (SourceCellRow, ProjectedCellRow)) else [row[i] for i in indices]
