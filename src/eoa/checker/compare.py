"""The cross-architecture comparison of two aggregates (plan Section 4.5, ADR 0008).

Runs are deterministic (ADR 0006), so the aggregates of two architectures must hold the same
cells with the same counts. `compare(a, b)` reads two files written by
`eoa.checker.aggregate.write_cells` and returns one line per cell that differs, in the order of
the axes:

- `<cell>: <column> <a's count> != <b's count>, ...` for a cell whose counts differ, over the
  columns of `COUNT_COLUMNS`;
- `<cell>: only in <file>` for a cell only one of them holds.

It returns nothing when they agree. The intervals follow from the counts, and the times differ
between hosts by nature, so neither is compared. Every line it returns is a difference the
report must explain.

A file that is not such an aggregate raises `InputError` (a `ValueError`, `eoa.checker.files`)
naming it, so a damaged artifact is never reported as a difference between the architectures,
nor as their agreement: an empty or damaged file, a header that lacks a compared column or
names a column twice, a row with a value too few or too many (a truncated file; the error gives
its line and values), a cell off the axes of the contract (`AXES`: the aggregate writes the
values of a `RunConfig` only, and two files that hold the same unknown cell would otherwise
agree), a cell listed twice, a count that is not a decimal integer as the aggregate writes one
(`30`: no sign, no space, no leading zero), and a file without any cell. This module imports no
psycopg.
"""

from __future__ import annotations

from pathlib import Path

from eoa.checker.aggregate import CELL_COLUMNS, Cell, cell_label, cell_order
from eoa.checker.files import InputError, decimal, read_table
from eoa.services.contract import DURABILITIES, FAULTS, FIXES, WORKLOADS

COUNT_COLUMNS = (
    "runs",
    "failed_runs",
    "duplicate_runs",
    "missing_runs",
    "belief_mismatch_runs",
    "duplicates",
)
# The values a cell takes in each of its columns: those of the contract, never a copy.
AXES = dict(zip(CELL_COLUMNS, (WORKLOADS, DURABILITIES, FIXES, FAULTS), strict=True))


def read_cells(path: Path) -> dict[Cell, tuple[int, ...]]:
    """The counts of each cell of the aggregate `path`, in the order of `COUNT_COLUMNS`."""
    header, rows = read_table(path)
    absent = [name for name in (*CELL_COLUMNS, *COUNT_COLUMNS) if name not in header]
    if absent:
        raise InputError(f"{path} is not an aggregate: it lacks the column {', '.join(absent)}")
    if not rows:
        raise InputError(f"{path} holds no cell: an aggregate has a row for each cell it covers")
    cells: dict[Cell, tuple[int, ...]] = {}
    for line, row in rows:
        for name, axis in AXES.items():
            if row[name] not in axis:
                raise InputError(
                    f"{path} line {line}: {name} {row[name]!r} is not one of {axis}, the values"
                    " the contract gives it"
                )
        cell: Cell = (row["workload"], row["durability"], row["fix"], row["fault"])
        if cell in cells:
            raise InputError(f"{path} lists the cell {cell_label(cell)} more than once")
        counts: list[int] = []
        for name in COUNT_COLUMNS:
            count = decimal(row[name])
            if count is None:
                raise InputError(
                    f"{path} line {line}, cell {cell_label(cell)}: {name} {row[name]!r} is not a"
                    " count as the aggregate writes one"
                )
            counts.append(count)
        cells[cell] = tuple(counts)
    return cells


def compare(a: Path, b: Path) -> list[str]:
    """One line per cell whose counts differ or that only one aggregate holds; none if equal."""
    cells_a = read_cells(a)
    cells_b = read_cells(b)
    lines: list[str] = []
    for cell in sorted(set(cells_a) | set(cells_b), key=cell_order):
        label = cell_label(cell)
        if cell not in cells_b:
            lines.append(f"{label}: only in {a}")
        elif cell not in cells_a:
            lines.append(f"{label}: only in {b}")
        elif cells_a[cell] != cells_b[cell]:
            differences = [
                f"{name} {count_a} != {count_b}"
                for name, count_a, count_b in zip(
                    COUNT_COLUMNS, cells_a[cell], cells_b[cell], strict=True
                )
                if count_a != count_b
            ]
            lines.append(f"{label}: {', '.join(differences)}")
    return lines
