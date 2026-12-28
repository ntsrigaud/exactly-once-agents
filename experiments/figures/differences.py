"""Write `differences.md`: every cell whose results differ between the two classes, and why.

A difference is one of the counts the checker compares (ADR 0008, Section 4); its reason is
written by hand in `REASONS`, by the cell's label, after the runs were read. A cell that differs
and has no reason there stops the script, so the table is never short of one. Times are not
compared: the last lines give their range in each class.
"""

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import frozen

REASONS: dict[str, str] = {}


def _restarts(rows):
    """The restarts of each cell's runs, in the runs' order."""
    cells = {}
    for row in rows:
        cells.setdefault(frozen.label(row), []).append(row["restarts"])
    return cells


def _range(rows, column):
    values = sorted((Decimal(row[column]) for row in rows if row[column]))
    return f"{values[0]} to {values[-1]}"


def draw(data, reasons=None):
    reasons = REASONS if reasons is None else reasons
    differ = frozen.differing(data)
    unexplained = sorted({cell for cell, _, _ in differ if cell not in reasons})
    if unexplained:
        raise ValueError(f"cells that differ without a reason: {', '.join(unexplained)}")
    first, second = frozen.CLASSES
    total = len(data.cells[first])
    cells = {cell for cell, _, _ in differ}
    if cells:
        lines = [
            f"{len(cells)} of {total} cells differ:",
            "",
            f"| Cell | Count | {first} | {second} | Reason |",
            "|---|---|---|---|---|",
            *(
                f"| `{cell}` | `{column}` | {a} | {b} | {reasons[cell]} |"
                for cell, column, (a, b) in differ
            ),
        ]
    else:
        lines = [
            f"No cell differs: the {total} cells have the same counts on {first} and {second},"
            " so the table of the differing cells has no row. What was compared:",
        ]
    lines += ["", "| Count | Cells compared | Cells that differ |", "|---|---|---|"]
    for column in frozen.COUNT_COLUMNS:
        count = sum(1 for _, name, _ in differ if name == column)
        lines.append(f"| `{column}` | {total} | {count} |")
    a, b = (_restarts(data.runs[name]) for name in frozen.CLASSES)
    same = sum(1 for cell in a if a[cell] == b.get(cell))
    lines += [
        "",
        f"The restarts of a run, which the checker does not compare, are also the same run by run"
        f" in {same} of {total} cells. The times differ and are not compared"
        " (ADR 0008, Section 4):",
        "",
        f"| Over the {total} cells, in ms | {first} | {second} |",
        "|---|---|---|",
    ]
    for words, column in (
        ("Median time of a cell's runs", "run_ms_median"),
        ("Median recovery of a cell's runs, cells with a crash", "recovery_ms_median"),
    ):
        ranges = [_range(data.cells[name], column) for name in frozen.CLASSES]
        lines.append(f"| {words} | {' | '.join(ranges)} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    frozen.run(draw, frozen.FIGURES / "differences.md")
