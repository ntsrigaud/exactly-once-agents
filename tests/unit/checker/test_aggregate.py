"""The aggregation: one row per cell with Wilson 95% intervals (ticket 3.1, AC6; ADR 0008).

The runs below are judged by the checker itself (`write_verdict`), so the aggregate is computed
from verdicts as the matrix runner leaves them. The expected Wilson bounds are the reference
values of `test_wilson.py`'s method (exact bisection of the score test), not `wilson`'s output.
"""

from __future__ import annotations

import csv
from collections.abc import Callable
from pathlib import Path

import pytest

from eoa.checker.__main__ import main
from eoa.checker.aggregate import COLUMNS, aggregate
from eoa.checker.verdict import write_verdict

CHARGE = "payments.charge"
EMAIL = "email.send"

MakeRun = Callable[..., Path]


def crashed(crash_at: float, end_at: float, end: str = "run_complete") -> list[tuple[float, str]]:
    events = [(0.0, "run_start"), (5.0, "worker_start"), (crash_at, "crash")]
    if end == "run_complete":
        events += [(crash_at + 5, "restart"), (crash_at + 10, "worker_start")]
    return [*events, (end_at, end)]


@pytest.fixture
def runs(tmp_path: Path, make_run: MakeRun) -> Path:
    """Seven judged runs of three cells, written out of cell order."""
    root = tmp_path / "runs"

    def judged(run_id: str, **fields: object) -> None:
        write_verdict(make_run(run_id, root=root, **fields))

    duplicate = {"charge_id": 2, "email_id": 1, "done": True}
    # sync/none/T4: two runs with duplicates (one charge too many, then two), one clean run.
    judged(
        "t4-1",
        fault="T4",
        ledger=[(CHARGE, 1), (CHARGE, 2), (EMAIL, 1)],
        state=duplicate,
        events=crashed(400, 2000),
    )
    judged(
        "t4-2",
        fault="T4",
        ledger=[(CHARGE, 1), (CHARGE, 2), (CHARGE, 3), (EMAIL, 1)],
        state=duplicate,
        events=crashed(500, 3000),
    )
    judged("t4-3", fault="T4", events=crashed(300, 1000))
    # sync/none/none: two clean runs without a crash.
    judged("none-1")
    judged("none-2")
    # async/none/T2: one run that failed with no effect, one clean run.
    judged(
        "t2-1",
        durability="async",
        fault="T2",
        ledger=[],
        state={},
        events=crashed(100, 350, end="run_failed"),
    )
    judged("t2-2", durability="async", fault="T2", events=crashed(100, 1100))
    return root


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def test_the_columns_are_the_cell_then_its_counts_bounds_and_times() -> None:
    assert COLUMNS == (
        "workload",
        "durability",
        "fix",
        "fault",
        "runs",
        "failed_runs",
        "duplicate_runs",
        "duplicate_low",
        "duplicate_high",
        "missing_runs",
        "missing_low",
        "missing_high",
        "belief_mismatch_runs",
        "belief_mismatch_low",
        "belief_mismatch_high",
        "duplicates",
        "duplicates_per_run",
        "recovery_ms_median",
        "recovery_ms_max",
        "run_ms_median",
        "run_ms_max",
    )


def test_the_aggregate_command_writes_one_row_per_cell(runs: Path, tmp_path: Path) -> None:
    out = tmp_path / "cells.csv"
    assert main(["aggregate", str(runs), str(out)]) == 0
    assert out.read_text(encoding="utf-8").splitlines()[0] == ",".join(COLUMNS)
    # Cells in the order of the axes: durability (exit, async, sync), fix, then fault.
    assert read_rows(out) == [
        {
            "workload": "w1",
            "durability": "async",
            "fix": "none",
            "fault": "T2",
            "runs": "2",
            # The failed run is counted in its own column, and in every other one.
            "failed_runs": "1",
            "duplicate_runs": "0",
            "duplicate_low": "0.0000",
            "duplicate_high": "0.6576",
            "missing_runs": "1",
            "missing_low": "0.0945",
            "missing_high": "0.9055",
            "belief_mismatch_runs": "0",
            "belief_mismatch_low": "0.0000",
            "belief_mismatch_high": "0.6576",
            "duplicates": "0",
            "duplicates_per_run": "0.0000",
            "recovery_ms_median": "625.000",
            "recovery_ms_max": "1000.000",
            "run_ms_median": "725.000",
            "run_ms_max": "1100.000",
        },
        {
            "workload": "w1",
            "durability": "sync",
            "fix": "none",
            "fault": "none",
            "runs": "2",
            "failed_runs": "0",
            "duplicate_runs": "0",
            "duplicate_low": "0.0000",
            "duplicate_high": "0.6576",
            "missing_runs": "0",
            "missing_low": "0.0000",
            "missing_high": "0.6576",
            "belief_mismatch_runs": "0",
            "belief_mismatch_low": "0.0000",
            "belief_mismatch_high": "0.6576",
            "duplicates": "0",
            "duplicates_per_run": "0.0000",
            # No run of the cell crashed: there is no recovery time to summarise.
            "recovery_ms_median": "",
            "recovery_ms_max": "",
            "run_ms_median": "900.000",
            "run_ms_max": "900.000",
        },
        {
            "workload": "w1",
            "durability": "sync",
            "fix": "none",
            "fault": "T4",
            "runs": "3",
            "failed_runs": "0",
            # Two of the three runs have a duplicate; the three duplicates are 1 per run.
            "duplicate_runs": "2",
            "duplicate_low": "0.2077",
            "duplicate_high": "0.9385",
            "missing_runs": "0",
            "missing_low": "0.0000",
            "missing_high": "0.5615",
            "belief_mismatch_runs": "2",
            "belief_mismatch_low": "0.2077",
            "belief_mismatch_high": "0.9385",
            "duplicates": "3",
            "duplicates_per_run": "1.0000",
            "recovery_ms_median": "1600.000",
            "recovery_ms_max": "2500.000",
            "run_ms_median": "2000.000",
            "run_ms_max": "3000.000",
        },
    ]


def test_aggregate_returns_the_rows_it_would_write(runs: Path) -> None:
    rows = aggregate(runs)
    assert [(row["durability"], row["fault"], row["runs"]) for row in rows] == [
        ("async", "T2", "2"),
        ("sync", "none", "2"),
        ("sync", "T4", "3"),
    ]
    assert all(tuple(row) == COLUMNS for row in rows)


def test_a_run_directory_without_a_verdict_fails_the_command_naming_it(
    runs: Path, tmp_path: Path, make_run: MakeRun, capsys: pytest.CaptureFixture[str]
) -> None:
    make_run("t4-unjudged", root=runs, fault="T4")
    out = tmp_path / "cells.csv"
    assert main(["aggregate", str(runs), str(out)]) == 2
    error = capsys.readouterr().err
    assert "t4-unjudged" in error
    assert "verdict.json" in error
    assert not out.exists()


def test_a_file_beside_the_run_directories_is_not_a_run(runs: Path) -> None:
    before = aggregate(runs)
    (runs / "matrix.log").write_text("18 cells\n", encoding="utf-8")
    assert aggregate(runs) == before


def test_a_directory_without_a_run_directory_cannot_be_aggregated(tmp_path: Path) -> None:
    empty = tmp_path / "runs"
    empty.mkdir()
    with pytest.raises(ValueError, match="no run directory"):
        aggregate(empty)


def test_a_verdict_that_lacks_a_field_cannot_be_aggregated(runs: Path) -> None:
    (runs / "none-1" / "verdict.json").write_text('{"duplicates": 0}', encoding="utf-8")
    with pytest.raises(ValueError, match="none-1"):
        aggregate(runs)
