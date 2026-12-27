"""The heatmap of one durability mode: fix by fault, the rate of runs with a duplicate.

`heatmap_exit.py`, `heatmap_async.py` and `heatmap_sync.py` each draw one. A cell of the figure
holds the rate, its Wilson 95% interval and the count of runs behind it, in words, so the shade
only repeats what is written: it goes from white (no run) to dark (every run) by lightness, and
reads the same in black-and-white print. When the two classes agree on every count of the mode,
the figure says so and shows each cell once; when they do not, it draws a panel for each class
and outlines the cells that differ.
"""

import frozen
from svg import INK, NORMAL, SMALL, SOFT, TITLE, WHITE, WIDTH, Canvas

from eoa.checker.stats import wilson
from eoa.services.contract import FAULTS, FIXES

# What each fault does (ADR 0005, Section 3), in two short lines under its name.
FAULT_WORDS = {
    "none": ("no fault", ""),
    "T2": ("crash before", "the request"),
    "T3": ("reply lost,", "no crash"),
    "T4": ("crash after", "the reply"),
    "T5": ("crash after", "the writes"),
    "T6": ("crash after", "checkpoint"),
}
# What a figure adds for its durability mode, under its verdict: under exit the columns T5 and T6
# would otherwise read as crashes after something was saved (ADR 0002, F4).
NOTES = {
    "exit": (
        "Under exit nothing is saved during a run. T5 and T6 are where async and sync have",
        "saved the writes, then the checkpoint; here a crash there finds nothing saved.",
    ),
}
LEFT = 48
COLUMN = 67
ROW = 44
GAP = 2
MARGIN = 4
DARK = (0x22, 0x33, 0x44)


def shade(rate):
    """The fill of a rate: white at 0, dark at 1, linear in between."""
    return "#" + "".join(f"{round(255 + (dark - 255) * rate):02x}" for dark in DARK)


def ink(rate):
    return WHITE if rate > 0.5 else INK


def _cell(canvas, name, x, y, row, outlined):
    count, runs = int(row["duplicate_runs"]), int(row["runs"])
    rate = count / runs
    low, high = wilson(count, runs)
    width, height = COLUMN - GAP, ROW - GAP
    middle = x + width / 2
    canvas.open(f"cell-{name}-{row['fix']}-{row['fault']}")
    stroke = {"stroke": INK, "stroke_width": 2.5 if outlined else 0.6}
    canvas.shape("rect", x=x, y=y, width=width, height=height, fill=shade(rate), **stroke)
    colour = ink(rate)
    canvas.text(middle, y + 13, f"{rate:.2f}", TITLE, "middle", bold=True, fill=colour)
    canvas.text(middle, y + 25, f"[{low:.3f}, {high:.3f}]", SMALL, "middle", fill=colour)
    canvas.text(middle, y + 36, f"{count} of {runs}", SMALL, "middle", fill=colour)
    canvas.close()


def _panel(canvas, name, y, rows, outlined):
    """One grid of cells from `y` down; the `y` below it."""
    for column, fault in enumerate(FAULTS):
        middle = LEFT + column * COLUMN + (COLUMN - GAP) / 2
        canvas.text(middle, y + 9, fault, NORMAL, "middle", bold=True)
        for line, words in enumerate(FAULT_WORDS[fault]):
            if words:
                canvas.text(middle, y + 20 + 10.5 * line, words, SMALL, "middle", fill=SOFT)
    top = y + 37
    for index, fix in enumerate(FIXES):
        canvas.text(LEFT - 6, top + index * ROW + 24, fix, NORMAL, "end", bold=True)
        for column, fault in enumerate(FAULTS):
            row = rows[fix, fault]
            x, cell_y = LEFT + column * COLUMN, top + index * ROW
            _cell(canvas, name, x, cell_y, row, frozen.label(row) in outlined)
    return top + len(FIXES) * ROW


def _legend(canvas, y):
    canvas.text(MARGIN, y + 9, "Shade, the rate: 0", fill=SOFT)
    steps, width, start = 10, 14, MARGIN + 90
    for step in range(steps + 1):
        fill = shade(step / steps)
        x = start + step * width
        stroke = {"stroke": INK, "stroke_width": 0.4}
        canvas.shape("rect", x=x, y=y, width=width, height=11, fill=fill, **stroke)
    canvas.text(start + (steps + 1) * width + 5, y + 9, "1", fill=SOFT)


def draw(data, durability):
    of_mode = {
        name: [row for row in data.cells[name] if row["durability"] == durability]
        for name in frozen.CLASSES
    }
    every = [row for rows in of_mode.values() for row in rows]
    runs = frozen.one("the runs per cell", (row["runs"] for row in every))
    workload = frozen.one("the workload", (row["workload"] for row in every)).upper()
    cells = {cell for cell, _, _ in frozen.differing(data) if cell.startswith(f"{durability}/")}
    labels = [frozen.class_label(data, name) for name in frozen.CLASSES]
    title = f"Runs with a duplicate effect, durability {durability}"
    grids = {
        name: {(row["fix"], row["fault"]): row for row in rows} for name, rows in of_mode.items()
    }
    if cells:
        verb = "cell differs" if len(cells) == 1 else "cells differ"
        verdict = f"{len(cells)} {verb} between {' and '.join(labels)}, outlined."
        panels = [(name, frozen.class_label(data, name), grids[name]) for name in frozen.CLASSES]
    else:
        verdict = f"{' and '.join(labels)} agree on every count: each cell is shown once."
        panels = [("both", "", grids["arm64"])]
    canvas = Canvas(title, f"Workload {workload}, fix by fault. {verdict}")
    canvas.text(MARGIN, 13, title, TITLE, bold=True)
    method = "rate, Wilson 95% interval, runs with a duplicate."
    canvas.text(MARGIN, 27, f"{workload}, {runs} runs per cell on each class. In a cell: {method}")
    canvas.text(MARGIN, 39, verdict)
    y = 46
    for line in NOTES.get(durability, ()):
        canvas.text(MARGIN, y + 5, line)
        y += 12
    canvas.shape("line", x1=MARGIN, y1=y, x2=WIDTH - MARGIN, y2=y, stroke=SOFT, stroke_width=0.6)
    y += 4
    for name, heading, grid in panels:
        if heading:
            canvas.text(MARGIN, y + 11, f"Class {heading}", NORMAL, bold=True)
            y += 17
        y = _panel(canvas, name, y, grid, cells) + 8
    axes = "Rows: the fix. Columns: the fault, at most one in a run."
    canvas.text(MARGIN, y + 7, axes, fill=SOFT)
    _legend(canvas, y + 14)
    return canvas.render(y + 31)
