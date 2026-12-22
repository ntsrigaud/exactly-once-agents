"""The cross-architecture comparison of two aggregates (ticket 3.1, AC7; ADR 0008).

Runs are deterministic, so the two architectures must agree on every count of every cell: the
comparison lists each cell whose counts differ and each cell only one aggregate holds, and
prints nothing when they agree. Times differ between hosts and are never compared.
"""

from __future__ import annotations

import csv
from collections.abc import Mapping
from pathlib import Path

import pytest

from eoa.checker.__main__ import main
from eoa.checker.aggregate import COLUMNS
from eoa.checker.compare import COUNT_COLUMNS, compare

Cell = tuple[str, str, str]

ROW: Mapping[str, str] = {
    "workload": "w1",
    "runs": "30",
    "failed_runs": "0",
    "duplicate_runs": "0",
    "duplicate_low": "0.0000",
    "duplicate_high": "0.1135",
    "missing_runs": "0",
    "missing_low": "0.0000",
    "missing_high": "0.1135",
    "belief_mismatch_runs": "0",
    "belief_mismatch_low": "0.0000",
    "belief_mismatch_high": "0.1135",
    "duplicates": "0",
    "duplicates_per_run": "0.0000",
    "recovery_ms_median": "",
    "recovery_ms_max": "",
    "run_ms_median": "900.000",
    "run_ms_max": "950.000",
}


def write_cells(path: Path, cells: Mapping[Cell, Mapping[str, str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=COLUMNS)
        writer.writeheader()
        for (durability, fix, fault), changed in cells.items():
            writer.writerow(
                {**ROW, "durability": durability, "fix": fix, "fault": fault, **changed}
            )
    return path


T4_DUPLICATES = {
    "duplicate_runs": "30",
    "duplicate_low": "0.8865",
    "duplicate_high": "1.0000",
    "belief_mismatch_runs": "30",
    "duplicates": "30",
    "duplicates_per_run": "1.0000",
}


def test_the_compared_columns_are_the_counts() -> None:
    assert COUNT_COLUMNS == (
        "runs",
        "failed_runs",
        "duplicate_runs",
        "missing_runs",
        "belief_mismatch_runs",
        "duplicates",
    )


def test_two_aggregates_that_agree_print_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cells = {("sync", "none", "none"): {}, ("sync", "none", "T4"): T4_DUPLICATES}
    arm64 = write_cells(tmp_path / "arm64.csv", cells)
    # The other architecture is slower, and lists its cells in another order.
    slower = {
        cell: {**changed, "run_ms_median": "1400.000", "run_ms_max": "2100.000"}
        for cell, changed in reversed(cells.items())
    }
    amd64 = write_cells(tmp_path / "amd64.csv", slower)
    assert main(["compare", str(arm64), str(amd64)]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_every_cell_whose_counts_differ_is_listed_with_the_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arm64 = write_cells(
        tmp_path / "arm64.csv",
        {
            ("async", "none", "T2"): {},
            ("sync", "none", "none"): {},
            ("sync", "none", "T4"): T4_DUPLICATES,
        },
    )
    amd64 = write_cells(
        tmp_path / "amd64.csv",
        {
            ("async", "none", "T2"): {"failed_runs": "1", "missing_runs": "1"},
            ("sync", "none", "none"): {},
            ("sync", "none", "T4"): {},
        },
    )
    assert main(["compare", str(arm64), str(amd64)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "w1/async/none/T2: failed_runs 0 != 1, missing_runs 0 != 1",
        "w1/sync/none/T4: duplicate_runs 30 != 0, belief_mismatch_runs 30 != 0,"
        " duplicates 30 != 0",
    ]


def test_every_cell_present_in_only_one_aggregate_is_listed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arm64 = write_cells(
        tmp_path / "arm64.csv", {("sync", "none", "none"): {}, ("sync", "none", "T5"): {}}
    )
    amd64 = write_cells(
        tmp_path / "amd64.csv", {("exit", "none", "T6"): {}, ("sync", "none", "none"): {}}
    )
    assert main(["compare", str(arm64), str(amd64)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"w1/exit/none/T6: only in {amd64}",
        f"w1/sync/none/T5: only in {arm64}",
    ]


def test_compare_returns_the_lines_it_would_print(tmp_path: Path) -> None:
    arm64 = write_cells(tmp_path / "arm64.csv", {("sync", "none", "T4"): T4_DUPLICATES})
    amd64 = write_cells(tmp_path / "amd64.csv", {("sync", "none", "T4"): {"runs": "29"}})
    assert compare(arm64, arm64) == []
    assert compare(arm64, amd64) == [
        "w1/sync/none/T4: runs 30 != 29, duplicate_runs 30 != 0, belief_mismatch_runs 30 != 0,"
        " duplicates 30 != 0"
    ]


def test_a_file_that_is_not_an_aggregate_cannot_be_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arm64 = write_cells(tmp_path / "arm64.csv", {("sync", "none", "none"): {}})
    other = tmp_path / "other.csv"
    other.write_text("cell,rate\nsync/none/none,0\n", encoding="utf-8")
    assert main(["compare", str(arm64), str(other)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "other.csv" in captured.err


def test_an_aggregate_that_lists_a_cell_twice_cannot_be_compared(tmp_path: Path) -> None:
    twice = tmp_path / "twice.csv"
    write_cells(twice, {("sync", "none", "none"): {}})
    row = twice.read_text(encoding="utf-8").splitlines()[1]
    with twice.open("a", encoding="utf-8", newline="") as out:
        out.write(row + "\n")
    with pytest.raises(ValueError, match="twice"):
        compare(twice, twice)
