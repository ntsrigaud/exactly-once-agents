"""The published results computed again (ticket 6.2, #216, AC3): `python -m eoa.checker.frozen`.

`verify` reads the frozen files of `experiments/results/`, which the image carries, and computes
both aggregates again from their rows, one per run. The tests run it on those files as they are,
then on copies with one value changed, where it must name the cell. `agree` compares the cells of
a new execution with the published ones, whatever their run counts.
"""

from __future__ import annotations

import csv
import hashlib
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from eoa.checker.aggregate import COLUMNS
from eoa.checker.frozen import main

RESULTS = Path(__file__).resolve().parents[3] / "experiments" / "results"
# Another test may write Python's cache there while the directory is copied (#296).
NO_CACHE = shutil.ignore_patterns("__pycache__")
ALL_WELL = [
    "digests: 16 of 16 files are the ones SHA256SUMS lists",
    "arm64: 2160 runs give 72 cells: 0 differ from the published table",
    "amd64: 2160 runs give 72 cells: 0 differ from the published table",
    "arm64 and amd64: 72 cells: 0 differ between the two",
    "benchmark arm64: 4000 times give 4 rows: 0 differ from the published table",
    "benchmark amd64: 4000 times give 4 rows: 0 differ from the published table",
    "verify: the published numbers follow from the published runs",
]
# A status neither Docker nor Python gives of itself, as either gives 1: scripts/reproduce.sh
# reads it as a difference, and any other but 0 as a verification that was not made.
DIFFERENT = 10
T4 = {"durability": "sync", "fix": "none", "fault": "T4"}

Row = dict[str, str]


@pytest.fixture
def results(tmp_path: Path) -> Path:
    """A copy of the frozen results that a test may change."""
    return Path(shutil.copytree(RESULTS, tmp_path / "results", ignore=NO_CACHE))


def change(path: Path, edit: Callable[[list[Row]], list[Row]]) -> None:
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        columns = list(reader.fieldnames or ())
        rows = edit(list(reader))
    with path.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def first(rows: list[Row], **changed: str) -> list[Row]:
    """The rows, with `changed` in the first one of the cell sync/none/T4."""
    row = next(row for row in rows if {key: row[key] for key in T4} == T4)
    row.update(changed)
    return rows


def freeze_again(results: Path) -> None:
    """Write SHA256SUMS over the changed files, so that only the numbers are wrong."""
    path = results / "SHA256SUMS"
    names = [line.split("  ", 1)[1] for line in path.read_text(encoding="utf-8").splitlines()]
    sums = [
        f"{hashlib.sha256((results / name).read_bytes()).hexdigest()}  {name}\n" for name in names
    ]
    path.write_text("".join(sums), encoding="utf-8")


def test_the_published_numbers_follow_from_the_published_runs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = main(["verify", str(RESULTS)])
    captured = capsys.readouterr()
    assert (status, captured.err) == (0, "")
    assert captured.out.splitlines() == ALL_WELL


@pytest.mark.parametrize("name", ["arm64", "amd64"])
def test_a_changed_cell_is_named_with_both_values(
    name: str, results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    change(results / f"matrix-cells-{name}.csv", lambda rows: first(rows, run_ms_max="1.000"))
    freeze_again(results)
    assert main(["verify", str(results)]) == DIFFERENT
    lines = capsys.readouterr().out.splitlines()
    assert f"{name}: 2160 runs give 72 cells: 1 differ from the published table" in lines
    (named,) = (line for line in lines if "w1/sync/none/T4" in line)
    assert named.startswith(f"  {name} w1/sync/none/T4: run_ms_max is 1.000 in the table, ")
    assert named.endswith(" from its runs")
    assert lines[-1] == "verify: 1 difference, named above"


def test_a_changed_run_is_seen_in_its_cell_and_between_the_classes(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    change(results / "matrix-runs-arm64.csv", lambda rows: first(rows, duplicates="0"))
    freeze_again(results)
    assert main(["verify", str(results)]) == DIFFERENT
    out = capsys.readouterr().out
    assert "arm64 w1/sync/none/T4: duplicate_runs is 30 in the table, 29 from its runs" in out
    # The published tables still agree with each other: only what is computed again does not.
    assert "arm64 and amd64: 72 cells: 0 differ between the two" in out


def test_a_cell_that_differs_between_the_classes_is_named(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    change(results / "matrix-cells-amd64.csv", lambda rows: first(rows, duplicate_runs="29"))
    freeze_again(results)
    assert main(["verify", str(results)]) == DIFFERENT
    out = capsys.readouterr().out
    assert "arm64 and amd64: 72 cells: 1 differ between the two" in out
    assert "  w1/sync/none/T4: duplicate_runs 30 != 29" in out


def test_a_cell_or_a_run_that_is_gone_is_named(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def without(rows: list[Row]) -> list[Row]:
        return [row for row in rows if {key: row[key] for key in T4} != T4]

    change(results / "matrix-cells-arm64.csv", without)
    change(results / "matrix-runs-amd64.csv", without)
    freeze_again(results)
    assert main(["verify", str(results)]) == DIFFERENT
    out = capsys.readouterr().out
    assert "  arm64 w1/sync/none/T4: its runs are there, the table has no row of it" in out
    assert "  amd64 w1/sync/none/T4: the table has a row of it, none of its runs is there" in out


def test_a_file_that_is_not_the_listed_one_is_named(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (results / "sources.json").open("a", encoding="utf-8") as target:
        target.write("\n")
    (results / "matrix-containers.csv").unlink()
    (results / "extra.csv").write_text("a\n", encoding="utf-8")
    assert main(["verify", str(results)]) == DIFFERENT
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "digests: 14 of 16 files are the ones SHA256SUMS lists"
    assert "  matrix-containers.csv: listed, and not there" in lines
    assert "  sources.json: not the file that was listed" in lines
    assert "  extra.csv: there, and not listed" in lines
    assert lines[-1] == "verify: 3 differences, named above"


def test_a_changed_time_of_the_benchmark_is_seen(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def slower(rows: list[Row]) -> list[Row]:
        rows[0]["p50_ms"] = "1.000000"
        return rows

    change(results / "bench-arm64" / "bench.csv", slower)
    freeze_again(results)
    assert main(["verify", str(results)]) == DIFFERENT
    out = capsys.readouterr().out
    assert "benchmark arm64: 4000 times give 4 rows: 1 differ from the published table" in out
    assert "  benchmark arm64 none/aarch64: p50_ms is 1.000000 in the table, 6.099740 from" in out


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"duplicates": "x"}, "duplicates 'x'"),
        ({"failed": "yes"}, "failed 'yes'"),
        ({"run_ms": "nan"}, "run_ms nan"),
        ({"fault": "T9"}, "fault 'T9'"),
        ({"run_id": "20261226T020816Z-w1-exit-none-none-s000"}, "more than once"),
    ],
)
def test_a_row_that_is_no_run_cannot_be_judged(
    changed: Row, reason: str, results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    change(results / "matrix-runs-arm64.csv", lambda rows: first(rows, **changed))
    assert main(["verify", str(results)]) == 2
    err = capsys.readouterr().err
    assert "matrix-runs-arm64.csv line " in err
    assert reason in err


def test_a_missing_or_foreign_table_ends_with_2(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (results / "matrix-cells-arm64.csv").write_text("cell,rate\na,1\n", encoding="utf-8")
    assert main(["verify", str(results)]) == 2
    assert "matrix-cells-arm64.csv" in capsys.readouterr().err
    assert main(["verify", str(results / "nowhere")]) == 2
    assert "nowhere" in capsys.readouterr().err


def test_a_missing_table_does_not_hide_what_was_checked_before_it(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (results / "matrix-cells-amd64.csv").unlink()
    assert main(["verify", str(results)]) == 2
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "digests: 15 of 16 files are the ones SHA256SUMS lists",
        "  matrix-cells-amd64.csv: listed, and not there",
        ALL_WELL[1],
    ]
    assert "matrix-cells-amd64.csv" in captured.err


# --- agree: a new execution against the published table ------------------------------------------


def cells(path: Path, *rows: Row) -> str:
    """An aggregate of a new execution: 3 clean runs per row, but for what the row states."""
    counts = ("failed_runs", "duplicate_runs", "missing_runs", "belief_mismatch_runs", "duplicates")
    zero = dict.fromkeys(COLUMNS, "") | dict.fromkeys(counts, "0")
    with path.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(zero | {"workload": "w1", "runs": "3"} | row)
    return str(path)


TWICE = {"duplicate_runs": "3", "belief_mismatch_runs": "3", "duplicates": "3"}


def test_a_new_execution_agrees_whatever_its_run_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = {"durability": "sync", "fix": "both", "fault": "T4"}
    new = cells(tmp_path / "cells.csv", T4 | TWICE, clean)
    assert main(["agree", new, str(RESULTS / "matrix-cells-arm64.csv")]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "w1/sync/none/T4: same: a duplicate in 3 of 3 runs here, in 30 of 30 published",
        "w1/sync/both/T4: same: a duplicate in 0 of 3 runs here, in 0 of 30 published",
        "agree: 2 of 2 cells are as published",
    ]


def test_a_cell_that_is_not_as_published_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new = cells(tmp_path / "cells.csv", T4 | TWICE | {"duplicates": "2", "failed_runs": "1"})
    assert main(["agree", new, str(RESULTS / "matrix-cells-arm64.csv")]) == DIFFERENT
    assert capsys.readouterr().out.splitlines() == [
        "w1/sync/none/T4: DIFFERS: failed_runs 1 in 3 runs here, 0 in 30 published;"
        " duplicates 2 in 3 runs here, 30 in 30 published",
        "agree: 0 of 1 cells are as published",
    ]


def test_a_cell_the_published_table_lacks_is_a_difference(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new = cells(tmp_path / "cells.csv", T4 | TWICE)
    other = cells(tmp_path / "other.csv", T4 | {"fault": "none"})
    assert main(["agree", new, other]) == DIFFERENT
    assert "w1/sync/none/T4: DIFFERS: not in the published table" in capsys.readouterr().out


def test_an_aggregate_without_runs_cannot_be_compared(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new = cells(tmp_path / "cells.csv", T4 | {"runs": "0"})
    assert main(["agree", new, str(RESULTS / "matrix-cells-arm64.csv")]) == 2
    assert "cells.csv" in capsys.readouterr().err
