"""The frozen results, read for the figures and for `RESULTS.md` (`experiments/results/`).

`load()` gives them as `Frozen`; `run(draw, default)` is the command line every script here
has: `python3 -I experiments/figures/<script>.py [<out>]` writes the one file the script draws,
the committed one by default. `docker/tests/test_figures.py` runs each script again and
compares the bytes.

The interval is the checker's own (`eoa.checker.stats.wilson`) and the order of the cells the
contract's axes, both from `src/`, which load with the standard library alone. The checker's
comparison does not (`eoa.checker.compare` reaches httpx through the workload), so its columns
are listed here again, and a test holds them equal.
"""

import json
import sys
from dataclasses import dataclass
from pathlib import Path

FIGURES = Path(__file__).resolve().parent
ROOT = FIGURES.parents[1]
RESULTS = ROOT / "experiments" / "results"
sys.path.insert(0, str(ROOT / "src"))

from eoa.checker.files import read_table  # noqa: E402

CLASSES = ("arm64", "amd64")
# `eoa.checker.compare.COUNT_COLUMNS` (ADR 0008, Section 4).
COUNT_COLUMNS = (
    "runs",
    "failed_runs",
    "duplicate_runs",
    "missing_runs",
    "belief_mismatch_runs",
    "duplicates",
)


@dataclass
class Frozen:
    """The frozen files; each mapping is by class, each row a mapping of its columns."""

    cells: dict[str, list[dict[str, str]]]
    runs: dict[str, list[dict[str, str]]]
    versions: dict[str, dict]
    bench: dict[str, list[dict[str, str]]]
    method: dict[str, dict]
    bench_versions: dict[str, dict]
    containers: list[dict[str, str]]
    sources: dict


def _rows(name):
    return [row for _, row in read_table(RESULTS / name)[1]]


def _json(name):
    return json.loads((RESULTS / name).read_text(encoding="utf-8"))


def load():
    return Frozen(
        cells={name: _rows(f"matrix-cells-{name}.csv") for name in CLASSES},
        runs={name: _rows(f"matrix-runs-{name}.csv") for name in CLASSES},
        versions={name: _json(f"matrix-versions-{name}.json") for name in CLASSES},
        bench={name: _rows(f"bench-{name}/bench.csv") for name in CLASSES},
        method={name: _json(f"bench-{name}/method.json") for name in CLASSES},
        bench_versions={name: _json(f"bench-{name}/versions.json") for name in CLASSES},
        containers=_rows("matrix-containers.csv"),
        sources=_json("sources.json"),
    )


def label(row):
    """The cell of a row, `<durability>/<fix>/<fault>`, as the matrix file writes it."""
    return f"{row['durability']}/{row['fix']}/{row['fault']}"


def class_label(data, name):
    """The class with its machine name, `amd64 (x86_64)`."""
    return f"{name} ({data.versions[name]['arch']})"


def differing(data):
    """`(cell, column, value per class)` for each count that differs, in the cells' order."""
    first, second = ({label(row): row for row in data.cells[name]} for name in CLASSES)
    if list(first) != list(second):
        raise ValueError("the two aggregates do not hold the same cells")
    return [
        (cell, column, (first[cell][column], second[cell][column]))
        for cell in first
        for column in COUNT_COLUMNS
        if first[cell][column] != second[cell][column]
    ]


def one(what, values):
    """The one value `values` hold; an error when there are several, which a figure would hide."""
    found = set(values)
    if len(found) != 1:
        raise ValueError(f"{what} is not one value: {', '.join(sorted(map(str, found)))}")
    return found.pop()


def run(draw, default):
    """Write what `draw(load())` gives to the path the command line names, or to `default`."""
    if len(sys.argv) > 2:
        print(f"usage: {Path(sys.argv[0]).name} [<out>]", file=sys.stderr)
        raise SystemExit(2)
    out = Path(sys.argv[1]) if len(sys.argv) == 2 else default
    out.write_bytes(draw(load()).encode("utf-8"))
    print(out)
