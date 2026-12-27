"""The latency chart of one class: the benchmark of the fix's per-call overhead.

`latency_arm64.py` and `latency_amd64.py` each draw one. A row is a fix value: its p50 (a filled
circle) and its p99 (an open diamond) on one linear axis from 0, their values beside them, and
the p50 minus the p50 of `none`. That difference is one of two medians over all calls of a fix
value, not a median of paired differences (docs/testing.md, The Benchmark), and the figure says
so. Each class has its own figure with its own axis: their times are not one sample.
"""

import math
from decimal import Decimal

import frozen
from svg import GRID, INK, NORMAL, SMALL, SOFT, TITLE, WHITE, WIDTH, Canvas

MARGIN = 4
LEFT = 50
RIGHT = 270
P50, P99, MORE = 326, 380, 450
ROW = 24
TOP = 104
TICKS = 5


def _axis(highest):
    """`(step, end)`: at most `TICKS` steps of 1, 2 or 5 times a power of ten, to `highest`."""
    step = Decimal(1)
    while True:
        for factor in (1, 2, 5):
            if step * factor * TICKS >= highest:
                step *= factor
                return step, step * math.ceil(highest / step)
        step *= 10


def _circle(canvas, x, y):
    canvas.shape("circle", cx=x, cy=y, r=4, fill=INK)


def _diamond(canvas, x, y):
    x_text, left, right = (f"{value:.2f}" for value in (x, x - 5, x + 5))
    path = f"M{x_text} {y - 5:g} L{right} {y:g} L{x_text} {y + 5:g} L{left} {y:g} Z"
    canvas.shape("path", d=path, fill=WHITE, stroke=INK, stroke_width=1.4)


def draw(data, name):
    rows, method = data.bench[name], data.method[name]
    arch = frozen.one("the architecture", (row["arch"] for row in rows))
    calls = frozen.one("the calls per fix value", (row["count"] for row in rows))
    none = Decimal(next(row["p50_ms"] for row in rows if row["fix"] == "none"))
    step, end = _axis(max(Decimal(row["p99_ms"]) for row in rows))
    bottom = TOP + len(rows) * ROW

    def at(value):
        return LEFT + float(Decimal(value) / end) * (RIGHT - LEFT)

    title = f"Time of one {method['tool']} call, class {name} ({arch})"
    blocks = f"{method['repetitions']} repetitions of {method['calls']}"
    made = f"{calls} calls per fix value ({blocks}), durability {method['durability']}, no fault."
    canvas = Canvas(title, f"p50 and p99 per fix value, {calls} calls each, in milliseconds.")
    canvas.text(MARGIN, 13, title, TITLE, bold=True)
    canvas.text(MARGIN, 27, made)
    canvas.text(MARGIN, 39, "The last column is a difference of two medians, not of paired calls.")
    _circle(canvas, LEFT + 4, 58)
    canvas.text(LEFT + 12, 61, "p50 (median)")
    _diamond(canvas, LEFT + 96, 58)
    canvas.text(LEFT + 105, 61, "p99")
    heads = ((P50, "p50", "ms"), (P99, "p99", "ms"), (MORE, "p50 minus", "none, ms"))
    for x, first, second in heads:
        canvas.text(x, TOP - 22, first, SMALL, "end", bold=True)
        canvas.text(x, TOP - 11, second, SMALL, "end", fill=SOFT)
    for index in range(int(end / step) + 1):
        x = at(index * step)
        canvas.shape("line", x1=x, y1=TOP - 4, x2=x, y2=bottom, stroke=GRID, stroke_width=0.6)
        canvas.text(x, bottom + 12, f"{index * step}", SMALL, "middle", fill=SOFT)
    canvas.shape("line", x1=LEFT, y1=bottom, x2=RIGHT, y2=bottom, stroke=INK, stroke_width=0.8)
    for index, row in enumerate(rows):
        p50, p99 = Decimal(row["p50_ms"]), Decimal(row["p99_ms"])
        y = TOP + index * ROW + ROW / 2
        canvas.open(f"fix-{row['fix']}")
        canvas.text(LEFT - 8, y + 3, row["fix"], NORMAL, "end", bold=True)
        canvas.shape("line", x1=at(p50), y1=y, x2=at(p99), y2=y, stroke=SOFT, stroke_width=1.2)
        _diamond(canvas, at(p99), y)
        _circle(canvas, at(p50), y)
        canvas.text(P50, y + 3, f"{p50:.3f}", NORMAL, "end")
        canvas.text(P99, y + 3, f"{p99:.3f}", NORMAL, "end")
        more = "0" if row["fix"] == "none" else f"{p50 - none:+.3f}"
        canvas.text(MORE, y + 3, more, NORMAL, "end")
        canvas.close()
    canvas.text((LEFT + RIGHT) / 2, bottom + 25, "time of one call, ms", SMALL, "middle", fill=SOFT)
    own = "The axis is this class's own: the two classes are not one sample."
    canvas.text(MARGIN, bottom + 40, own, fill=SOFT)
    return canvas.render(bottom + 46)
