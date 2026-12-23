"""The aggregation: one row per cell of the matrix, with Wilson 95% intervals (plan Section 4.5).

`aggregate(runs)` reads every run directory directly under `runs` (ADR 0005, Section 5): its
`config.json` for the cell (workload, durability, fix, fault), its `verdict.json`, and its
`events.jsonl` for whether the run ended with `run_failed`. It gives one row per cell, in the
order of the axes, with the columns of `COLUMNS`:

- `runs`, the cell's run count, and `failed_runs`, those that ended with `run_failed`. A failed
  run is counted in every other column like any run: it is never dropped. `runs` is the run
  count it finds: the aggregation requires no number of runs per cell (the matrix makes 30, ADR
  0008, Section 2), so a cell with fewer or more is reported with its own count and interval.
- For the runs with at least one duplicate (`duplicate_runs`), with at least one missing effect
  (`missing_runs`) and with a belief mismatch (`belief_mismatch_runs`): the count, and the
  Wilson 95% bounds of its rate over `runs` (`*_low`, `*_high`, 4 decimals).
- `duplicates`, the cell's duplicates in all, and `duplicates_per_run`, their mean over `runs`.
- The median and the maximum of `recovery_ms`, over the runs that crashed (empty when none
  did), and of `run_ms`, in milliseconds with 3 decimals.

A run directory without a `verdict.json` raises `InputError` (a `ValueError`,
`eoa.checker.files`) naming it, as does a directory with no run directory at all: an aggregate
never silently covers fewer runs than were made. Nor does it cover more: a run directory whose
`config.json` is not the configuration of the run the directory is named after (a copied
directory) raises, and so does a run id seen twice (a link to a run directory), so no run is
counted twice. A `verdict.json` that is not a verdict, an event of another run, and any file
that is empty or damaged raise `InputError` naming the file. ADR 0008 records these rules. This
module imports no psycopg.
"""

from __future__ import annotations

import csv
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from eoa.checker.files import InputError, read_object
from eoa.checker.stats import wilson
from eoa.checker.verdict import read_config, read_events
from eoa.services.contract import DURABILITIES, FAULTS, FIXES, WORKLOADS, RunConfig, Verdict

CELL_COLUMNS = ("workload", "durability", "fix", "fault")
# The outcomes whose runs are counted and given an interval.
RATES = ("duplicate", "missing", "belief_mismatch")
COLUMNS = (
    *CELL_COLUMNS,
    "runs",
    "failed_runs",
    *(f"{rate}_{part}" for rate in RATES for part in ("runs", "low", "high")),
    "duplicates",
    "duplicates_per_run",
    "recovery_ms_median",
    "recovery_ms_max",
    "run_ms_median",
    "run_ms_max",
)

# A cell: its values on the axes of `CELL_COLUMNS`.
Cell = tuple[str, str, str, str]
_AXES = (WORKLOADS, DURABILITIES, FIXES, FAULTS)


@dataclass(frozen=True)
class Run:
    """One judged run: its configuration, its verdict, and whether it ended with `run_failed`."""

    config: RunConfig
    verdict: Verdict
    failed: bool


def cell_order(cell: Cell) -> tuple[tuple[int, str], ...]:
    """A sort key that puts cells in the order of the axes; an unknown value sorts last."""
    return tuple(
        (axis.index(value) if value in axis else len(axis), value)
        for axis, value in zip(_AXES, cell, strict=True)
    )


def cell_label(cell: Cell) -> str:
    return "/".join(cell)


def read_run(run_dir: Path) -> Run:
    path = run_dir / "verdict.json"
    if not path.is_file():
        raise InputError(f"run directory {run_dir} has no verdict.json")
    data = read_object(path, "the run's verdict")
    try:
        verdict = Verdict.from_json(data)
        # The cell's mean divides the duplicates: a count no float holds cannot be summarised.
        float(verdict.duplicates)
    except (TypeError, ValueError, OverflowError, RecursionError) as error:
        # `RecursionError`: the `repr` of a value nested just under the depth the decoder reads,
        # in the message of the contract's error.
        raise InputError(f"{path} is not a verdict: {error}") from error
    config = read_config(run_dir)
    failed = any(event.name == "run_failed" for event in read_events(run_dir, config.run_id))
    return Run(config=config, verdict=verdict, failed=failed)


def _ms(values: Sequence[float]) -> tuple[str, str]:
    """The median and the maximum of `values`, or two empty cells without a value."""
    if not values:
        return "", ""
    return f"{statistics.median(values):.3f}", f"{max(values):.3f}"


def cell_row(cell: Cell, runs: Sequence[Run]) -> dict[str, str]:
    verdicts = [run.verdict for run in runs]
    n = len(verdicts)
    counts = {
        "duplicate": sum(1 for verdict in verdicts if verdict.duplicates > 0),
        "missing": sum(1 for verdict in verdicts if verdict.missing > 0),
        "belief_mismatch": sum(1 for verdict in verdicts if verdict.belief_mismatch),
    }
    row = dict(zip(CELL_COLUMNS, cell, strict=True))
    row["runs"] = str(n)
    row["failed_runs"] = str(sum(1 for run in runs if run.failed))
    for rate in RATES:
        low, high = wilson(counts[rate], n)
        row[f"{rate}_runs"] = str(counts[rate])
        row[f"{rate}_low"] = f"{low:.4f}"
        row[f"{rate}_high"] = f"{high:.4f}"
    duplicates = sum(verdict.duplicates for verdict in verdicts)
    row["duplicates"] = str(duplicates)
    row["duplicates_per_run"] = f"{duplicates / n:.4f}"
    row["recovery_ms_median"], row["recovery_ms_max"] = _ms(
        [verdict.recovery_ms for verdict in verdicts if verdict.recovery_ms is not None]
    )
    row["run_ms_median"], row["run_ms_max"] = _ms([verdict.run_ms for verdict in verdicts])
    return row


def aggregate(runs: Path) -> list[dict[str, str]]:
    """One row per cell of the run directories under `runs`, in the order of the axes."""
    cells: dict[Cell, list[Run]] = {}
    seen: dict[str, Path] = {}
    for run_dir in sorted(path for path in runs.iterdir() if path.is_dir()):
        run = read_run(run_dir)
        config = run.config
        first = seen.get(config.run_id)
        if first is not None:
            raise InputError(
                f"run {config.run_id!r} is listed twice under {runs}, as {first.name} and as"
                f" {run_dir.name}: a run is counted once"
            )
        seen[config.run_id] = run_dir
        cell = (config.workload, config.durability, config.fix, config.fault)
        cells.setdefault(cell, []).append(run)
    if not cells:
        raise InputError(f"{runs} holds no run directory")
    return [cell_row(cell, cells[cell]) for cell in sorted(cells, key=cell_order)]


def write_cells(runs: Path, out: Path) -> list[dict[str, str]]:
    """Aggregate the run directories under `runs` and write the rows to the CSV file `out`."""
    rows = aggregate(runs)
    with out.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows
