"""One shard of a matrix, run by run, then its aggregate (ticket 3.2, AC4).

`eoa.harness.shard.run_shard` runs exactly the shard's runs through `run_one`, writes the shard's
aggregate with the checker beside the run directories, prints it, and ends with status 1 when a
run of a cell with an expectation shows something else. The stack is `FakeStack`.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

import pytest
from harness_fakes import GIT_SHA, FakeStack

from eoa.checker.aggregate import COLUMNS, aggregate
from eoa.harness import HarnessError
from eoa.harness.matrix import Cell, Matrix, Shard
from eoa.harness.shard import run_shard
from eoa.services import contract

CLEAN = Cell.parse("sync/none/none")
T4 = Cell.parse("sync/none/T4")
VERSIONS: dict[str, Any] = {"launcher": "allinone", "git_sha": GIT_SHA}


def smoke(expect: dict[Cell, int] | None = None, runs: int = 3) -> Matrix:
    return Matrix(
        name="smoke",
        runs=runs,
        shards=1,
        cells=(CLEAN, T4),
        expect_duplicates={CLEAN: 0, T4: 1} if expect is None else expect,
    )


def shard_of(
    root: Path,
    stack: FakeStack,
    matrix: Matrix | None = None,
    shard: str = "1/1",
    cell: Cell | None = None,
) -> tuple[int, str]:
    out = io.StringIO()
    status = run_shard(
        matrix or smoke(), Shard.parse(shard), "p1", root, stack, VERSIONS, cell=cell, out=out
    )
    return status, out.getvalue()


def run_dirs(root: Path) -> list[str]:
    return sorted(path.name for path in (root / contract.RUNS_ROOT).iterdir() if path.is_dir())


def rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def test_a_shard_runs_exactly_its_runs_in_the_matrix_order(
    tmp_path: Path, stack: FakeStack
) -> None:
    matrix = smoke()
    expected = [config.run_id for config in Shard(2, 3).take(matrix.configs("p1"))]
    status, _ = shard_of(tmp_path, stack, shard="2/3")
    assert status == 0
    assert [config.run_id for config in stack.ran] == expected
    assert expected == ["p1-w1-sync-none-none-s001", "p1-w1-sync-none-T4-s001"]
    assert run_dirs(tmp_path) == sorted(expected)


def test_the_shards_of_a_matrix_run_every_run_once(tmp_path: Path) -> None:
    ran: list[str] = []
    for index in (1, 2, 3, 4):
        stack = FakeStack()
        shard_of(tmp_path / str(index), stack, shard=f"{index}/4")
        ran += [config.run_id for config in stack.ran]
    assert sorted(ran) == sorted(config.run_id for config in smoke().configs("p1"))


def test_the_aggregate_is_the_checkers_beside_the_run_directories(
    tmp_path: Path, stack: FakeStack
) -> None:
    status, _ = shard_of(tmp_path, stack)
    runs = tmp_path / contract.RUNS_ROOT
    path = runs / "p1-cells-1of1.csv"
    assert status == 0
    assert path.is_file()
    assert sorted(entry.name for entry in runs.iterdir() if entry.is_file()) == [path.name]
    found = rows(path)
    assert found == aggregate(runs)
    assert [(row["durability"], row["fix"], row["fault"], row["runs"]) for row in found] == [
        ("sync", "none", "none", "3"),
        ("sync", "none", "T4", "3"),
    ]
    assert [row["duplicate_runs"] for row in found] == ["0", "3"]


def test_the_aggregate_of_a_shard_is_named_after_it(tmp_path: Path, stack: FakeStack) -> None:
    shard_of(tmp_path, stack, shard="2/3")
    path = tmp_path / contract.RUNS_ROOT / "p1-cells-2of3.csv"
    assert [row["runs"] for row in rows(path)] == ["1", "1"]


def test_the_shard_prints_each_run_then_its_aggregate(tmp_path: Path, stack: FakeStack) -> None:
    _, text = shard_of(tmp_path, stack)
    lines = text.splitlines()
    assert lines[0] == "matrix smoke shard 1/1: 6 runs under the prefix p1"
    assert lines[1] == (
        "[1/6] p1-w1-sync-none-none-s000 run_complete duplicates=0 missing=0"
        " belief_mismatch=false restarts=0 run_ms=900"
    )
    assert lines[4] == (
        "[4/6] p1-w1-sync-none-T4-s000 run_complete duplicates=1 missing=0"
        " belief_mismatch=true restarts=1 run_ms=900"
    )
    path = tmp_path / contract.RUNS_ROOT / "p1-cells-1of1.csv"
    assert f"aggregate {path}:" in lines
    header = lines.index(",".join(COLUMNS))
    assert lines[header : header + 3] == path.read_text(encoding="utf-8").splitlines()
    assert re.fullmatch(
        r"matrix smoke shard 1/1: 6 runs in \d+\.\d s, every expectation met", lines[-1]
    )


def test_one_cell_runs_its_runs_and_prints_its_aggregate_row(
    tmp_path: Path, stack: FakeStack
) -> None:
    status, text = shard_of(tmp_path, stack, cell=T4)
    assert status == 0
    assert [config.run_id for config in stack.ran] == [
        "p1-w1-sync-none-T4-s000",
        "p1-w1-sync-none-T4-s001",
        "p1-w1-sync-none-T4-s002",
    ]
    assert text.splitlines()[0] == (
        "matrix smoke cell sync/none/T4 shard 1/1: 3 runs under the prefix p1"
    )
    found = rows(tmp_path / contract.RUNS_ROOT / "p1-cells-1of1.csv")
    assert [(row["fault"], row["runs"], row["duplicate_runs"]) for row in found] == [
        ("T4", "3", "3")
    ]
    assert sum(line.startswith("w1,sync,none,T4,3,") for line in text.splitlines()) == 1


# --- Expectations: what a cell's runs must show -------------------------------------------------


def test_a_run_off_its_cells_expectation_ends_the_shard_with_status_1(
    tmp_path: Path, stack: FakeStack
) -> None:
    status, text = shard_of(tmp_path, stack, smoke({CLEAN: 0, T4: 0}))
    assert status == 1
    lines = text.splitlines()
    unexpected = [line for line in lines if line.startswith("UNEXPECTED")]
    assert unexpected == [
        f"UNEXPECTED: {run_id} (sync/none/T4) has 1 duplicates, 0 missing and ended"
        " run_complete; its cell expects 0 duplicates, none missing and run_complete"
        for run_id in (
            "p1-w1-sync-none-T4-s000",
            "p1-w1-sync-none-T4-s001",
            "p1-w1-sync-none-T4-s002",
        )
    ]
    assert lines[-1].endswith("3 runs off their cell's expectation")
    # Every run was still made and aggregated.
    assert len(stack.ran) == 6
    assert (tmp_path / contract.RUNS_ROOT / "p1-cells-1of1.csv").is_file()


def test_a_failed_run_is_off_its_cells_expectation(tmp_path: Path) -> None:
    status, text = shard_of(tmp_path, FakeStack(status="run_failed"), smoke({CLEAN: 0}))
    assert status == 1
    assert text.count("UNEXPECTED") == 3
    assert "ended run_failed" in text


def test_a_cell_without_an_expectation_is_only_recorded(tmp_path: Path) -> None:
    status, text = shard_of(tmp_path, FakeStack(status="run_failed"), smoke({}))
    assert status == 0
    assert "UNEXPECTED" not in text
    assert text.splitlines()[-1].endswith("no expectation to meet")


# --- What stops a shard -----------------------------------------------------------------------


def test_run_directories_already_there_stop_the_shard_before_any_run(
    tmp_path: Path, stack: FakeStack
) -> None:
    (tmp_path / contract.RUNS_ROOT / "older-run").mkdir(parents=True)
    with pytest.raises(HarnessError, match="older-run"):
        shard_of(tmp_path, stack)
    assert stack.calls == []


def test_a_run_that_cannot_be_made_stops_the_shard_without_an_aggregate(tmp_path: Path) -> None:
    stack = FakeStack(fail_at="events")
    with pytest.raises(HarnessError, match="p1-w1-sync-none-none-s000"):
        shard_of(tmp_path, stack)
    assert len(stack.ran) == 1
    assert not list((tmp_path / contract.RUNS_ROOT).glob("*.csv"))


def test_more_shards_than_runs_stop_the_shard(tmp_path: Path, stack: FakeStack) -> None:
    with pytest.raises(ValueError, match="7 shards"):
        shard_of(tmp_path, stack, shard="1/7")
    assert stack.calls == []
